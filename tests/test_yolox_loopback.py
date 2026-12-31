"""RMOD-6 and RMOD-8/9 opt-in Windows loopback with two actual YOLOX hosts."""

from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import json
import os
from pathlib import Path
from secrets import token_urlsafe
import subprocess
from threading import Event, Lock
from time import monotonic, monotonic_ns, sleep
import unittest
from unittest.mock import patch

import test_detector_input as detector
import test_recording_faults as faults
import test_recording_http as historical
from test_yolox_adapter import POSITIVES, TrialTimings, delivered, distribution, local_runtime, stages, trial_backend
from camera_config import Camera
from experiments.detector_input import DetectorReader, InputState, LatestFrame
from experiments.model_adapter import HostState, MAX_MEASUREMENTS, TrustedRegistry
from experiments.model_selection import experimental_registry
from experiments import nanodet_adapter as nano
from experiments import yolox_adapter as yolox
import ingest_cameras as ingest
from live_recording_index import LiveRecordingIndex
import recording
from recording_catalog import RecordingCatalog
from recording_http import DevelopmentGrant
from recording_index import RecordingIndex


MARKED_SECONDS = 72


@unittest.skipUnless(os.environ.get("LAVN_RUN_YOLOX_LIVE") == "1"
                     and faults.FFMPEG and faults.FFPROBE and faults.MEDIAMTX,
                     "set LAVN_RUN_YOLOX_LIVE=1 with isolated runtime, FFmpeg, FFprobe and MediaMTX")
class YoloxLoopbackTests(unittest.TestCase):
    setUp = detector.DetectorInputLiveTests.setUp
    wait = detector.DetectorInputLiveTests.wait
    listener_ready = detector.DetectorInputLiveTests.listener_ready
    url = detector.DetectorInputLiveTests.url
    archived = detector.DetectorInputLiveTests.archived
    verify_export = detector.DetectorInputLiveTests.verify_export

    def build_clip(self, cv, np, directory, name, *, marked=False):
        rgb = delivered(cv, np, directory, name)
        filters = []
        if marked:
            width = rgb.shape[1]
            cell = width // 64
            rgb[:20] = np.frombuffer(detector.draw_marker(width, 0), dtype=np.uint8)[None, :, None]
            for bit in range((MARKED_SECONDS * 20 - 1).bit_length()):
                x = (bit * 2 + 4) * cell
                for offset, color in ((0, "0xebebeb"), (cell, "0x101010")):
                    filters.append(f"drawbox=x={x + offset}:y=0:w={cell}:h=20:color={color}:t=fill:"
                                   f"enable='bitand(n,{1 << bit})'")
        filters.extend(("scale=1920:1080", "format=yuv420p"))
        still = self.root / f"{name}.png"
        self.assertTrue(cv.imwrite(str(still), cv.cvtColor(rgb, cv.COLOR_RGB2BGR)))
        clip = still.with_suffix(".mp4")
        subprocess.run([faults.FFMPEG, "-nostdin", "-v", "error", "-loop", "1", "-framerate", "20",
                        "-i", str(still), "-vf", ",".join(filters), "-filter_threads", "1",
                        "-t", str(MARKED_SECONDS if marked else 2), "-c:v", "libx264", "-threads:v", "2", "-preset", "veryfast",
                        "-tune", "zerolatency", "-g", "20", "-sc_threshold", "0", str(clip)],
                       check=True, timeout=45 if marked else 20, capture_output=True)
        return clip

    def test_two_real_models_with_recording_index_and_authorized_ranges(self):
        self.run_live((yolox.SPEC.identifier,) * 2, trial_backend())

    @unittest.skipUnless(os.environ.get("LAVN_NANODET_DIR"), "requires pinned NanoDet fixtures")
    def test_two_nanodet_models_with_recording_index_and_authorized_ranges(self):
        self.run_live((nano.SPEC.identifier,) * 2, yolox.ONNX_RUNTIME)

    @unittest.skipUnless(os.environ.get("LAVN_NANODET_DIR"), "requires pinned NanoDet fixtures")
    def test_mixed_models_with_recording_index_and_authorized_ranges(self):
        self.run_live((nano.SPEC.identifier, yolox.SPEC.identifier), yolox.ONNX_RUNTIME)

    @unittest.skipUnless(os.environ.get("LAVN_RUN_OPERATING_PROFILES") == "1", "enable marked operating-profile trials")
    def test_operating_profile_five_fps(self):
        results = self.run_live((None, None), yolox.ONNX_RUNTIME, rates=(None, None))
        for camera, count in results.items():
            self.assertGreaterEqual(count, 300, f"{camera} fell short of the five-fps current-result target")

    @unittest.skipUnless(os.environ.get("LAVN_RUN_OPERATING_PROFILES") == "1", "enable marked operating-profile trials")
    def test_operating_profile_ten_fps(self):
        self.run_live((None, nano.SPEC.identifier), yolox.ONNX_RUNTIME, rates=(10, 10))

    @unittest.skipUnless(os.environ.get("LAVN_RUN_OPERATING_PROFILES") == "1", "enable marked operating-profile trials")
    def test_operating_profile_mixed_rates(self):
        self.run_live((nano.SPEC.identifier, yolox.SPEC.identifier), yolox.ONNX_RUNTIME,
                      rates=(10, 2), restart_detector=True)

    def run_live(self, model_ids, backend, *, rates=None, restart_detector=False):
        self.assertIsNotNone(detector.psutil)
        cv, np, directory = local_runtime()
        cameras = detector.CAMERAS
        marked = rates is not None
        if marked:
            self.deadline += 60
        clips = {camera: self.build_clip(cv, np, directory, name, marked=marked)
                 for camera, name in zip(cameras, POSITIVES)}
        timed = TrialTimings()
        factories = [yolox.bind_yolox(directory / yolox.ARTIFACT_NAME, timing=timed.record)]
        if marked:
            registry = experimental_registry(os.environ["LAVN_NANODET_DIR"], directory, timing=timed.record)
        elif nano.SPEC.identifier in model_ids:
            factories.append(nano.bind_nanodet(Path(os.environ["LAVN_NANODET_DIR"]) / nano.ARTIFACT_NAME,
                                               timing=timed.record))
        if not marked:
            registry = TrustedRegistry(tuple(factories), default=yolox.SPEC.identifier)
        config = {"backend": backend}
        assignments = dict(zip(cameras, model_ids))
        requested = dict(zip(cameras, rates if marked else (None, None)))
        slots = {camera: LatestFrame(camera, registry.select(model_id, config, rate=requested[camera]).profile)
                 for camera, model_id in assignments.items()}
        hosts = {camera: registry.host(slot, assignments[camera], config, rate=requested[camera])
                 for camera, slot in slots.items()}
        self.assertEqual(len({host.activation_id for host in hosts.values()}), len(hosts))
        publications = {camera: deque(maxlen=64) for camera in cameras}
        stop = Event()
        lock = Lock()
        children = {camera: [] for camera in cameras}
        readers, sources = {}, {}
        live_people, live_current = {}, {}
        markers = {camera: deque(maxlen=2048) for camera in cameras}
        popen = subprocess.Popen
        archive = self.root / "archive"
        archive.mkdir()

        def mark(frame):
            try:
                serial = detector.read_marker(frame.data, frame.image)
            except ValueError:
                serial = None
            with lock:
                markers[frame.camera].append((frame.observed_ns, frame.generation, frame.sequence, serial))

        def start_reader(camera, cleanup):
            reader = DetectorReader(faults.FFMPEG, self.url(camera, camera), slots[camera],
                                    on_admit=mark if marked else None)
            self.assertEqual(reader.profile, hosts[camera].selection.profile)
            reader.start()
            readers[camera] = reader
            cleanup.callback(reader.close)

        def provenance(host):
            selection = host.selection
            return {"camera": host.camera, "activation_id": host.activation_id, "model": selection.spec.identifier,
                    "version": selection.spec.version, "config": dict(selection.config),
                    "artifact_sha256": selection.spec.artifact_sha256, "default_selection": selection.is_default,
                    "requested_fps": selection.requested_rate, "effective_fps": selection.profile.rate,
                    "detector_freshness_s": selection.profile.freshness_s, "stall_s": selection.profile.stall_s}

        def published(item):
            with lock:
                publications[item.camera_id].append((monotonic_ns(), item.relative_path))
            indexer.notify(item)

        def track(command, *args, **kwargs):
            child = popen(command, *args, **kwargs)
            if "-progress" in command:
                with lock:
                    children[kwargs["cwd"].parents[1].name].append(child)
            return child

        def publish(camera, cleanup):
            process = popen([faults.FFMPEG, "-nostdin", "-v", "error", "-re", "-stream_loop", "-1",
                             "-i", str(clips[camera]), "-map", "0:v:0", "-c:v", "copy", "-f", "rtsp",
                             "-rtsp_transport", "tcp", self.url("publisher", camera)],
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            cleanup.callback(faults.RecordingFaultTests.reap, process)
            sources[camera] = process

        def collect(camera, shape, previous):
            host = hosts[camera]
            result = host.take_result()
            if result is None:
                return None
            self.assertIsNone(result.failure)
            actual = result.camera, result.model_id, result.model_version, result.activation_id, result.image
            spec = host.selection.spec
            self.assertEqual(actual, (camera, spec.identifier, spec.version, host.activation_id, shape))
            self.assertIsNone(result.capture_utc)
            self.assertIsNone(result.source_pts)
            self.assertIsNone(result.source_time_base)
            identity = result.reader_generation, result.frame_sequence
            self.assertGreater(identity, previous.get(camera, (0, -1)))
            previous[camera] = identity
            self.assertLessEqual(result.frame_observed_ns, result.inference_started_ns)
            self.assertLessEqual(result.inference_started_ns, result.inference_completed_ns)
            return result

        def measure(active):
            counters = {camera: Counter(slot.snapshot()[3]) for camera, slot in slots.items()}
            prior_hosts = {c: Counter(h.telemetry()[0]) for c, h in hosts.items()}
            retrieved = {camera: deque(maxlen=MAX_MEASUREMENTS) for camera in cameras}
            previous = {}
            meter = detector.Resources()
            start = next_sample = monotonic_ns()
            end = start + 60_000_000_000
            while (now := monotonic_ns()) < end:
                self.assertLess(monotonic(), self.deadline)
                for camera, slot in slots.items():
                    if active:
                        result = collect(camera, slot.image, previous)
                        taken = monotonic_ns()
                        if result is not None and start <= result.inference_completed_ns <= taken < end:
                            retrieved[camera].append((result, taken - result.frame_observed_ns))
                    else:
                        slot.take()
                if now >= next_sample:
                    with lock:
                        recorder_pids = [ps[-1].pid for ps in children.values() if ps]
                    meter.sample({"hosts_and_fixture": [os.getpid()], "relay": [self.relay.pid],
                                  "publishers": [p.pid for p in sources.values()], "recorders": recorder_pids,
                                  "detectors": [r.snapshot()[0] for r in readers.values()]})
                    next_sample += 500_000_000
                sleep(.005)
            print(json.dumps({"backend": backend, "phase": "inference" if active else "baseline", "seconds": 60,
                              "resources": meter.report(60)}), flush=True)
            archives = {}
            validation = []
            for camera, slot in slots.items():
                _, _, pending_input, counts = slot.snapshot()
                delta = Counter(counts) - counters[camera]
                host_counts, window, pending_output = hosts[camera].telemetry()
                completed = [item for item in window if start <= item.completed_ns < end]
                with lock:
                    published_at = [ts for ts, _ in publications[camera] if start <= ts < end]
                    published_paths = {path for ts, path in publications[camera] if start <= ts < end}
                self.assertGreaterEqual(len(published_paths), 2)

                def indexed_publications():
                    matching = [record for record in self.archived(index, camera)
                                if record.segment_id.relative_path in published_paths]
                    return matching if len(matching) == len(published_paths) else None

                indexed = self.wait(indexed_publications, "indexed publications in steady window")
                self.assertLessEqual(max(b - a for a, b in zip(published_at, published_at[1:])), 34e9)
                if slot.profile.rate == 5:
                    self.assertTrue(4 <= delta["admitted"] / 60 <= 6)
                else:
                    self.assertAlmostEqual(delta["admitted"] / 60, slot.profile.rate,
                                           delta=min(1, slot.profile.rate / 4))
                self.assertLessEqual(max(pending_input, pending_output), 1)
                self.assertLessEqual(len(window), MAX_MEASUREMENTS)
                rows = retrieved[camera]
                marker_report = {}
                if marked:
                    with lock:
                        evidence = tuple(markers[camera])
                    serials = [serial for at, _, _, serial in evidence if start <= at < end]
                    self.assertTrue(all(type(s) is int and 0 <= s < MARKED_SECONDS * 20 for s in serials))
                    self.assertEqual(len(set(serials)), len(serials))
                    self.assertLessEqual(abs(len(serials) - delta["admitted"]), 2)
                    serial_by_frame = {(gen, seq): serial for _, gen, seq, serial in evidence}
                    result_serials = [serial_by_frame[(r.reader_generation, r.frame_sequence)] for r, _ in rows]
                    self.assertNotIn(None, result_serials)
                    self.assertEqual(len(set(result_serials)), len(rows))
                    marker_report = {"distinct_admission_markers": len(serials),
                                     "distinct_current_markers": len(result_serials)}
                person_count = sum(any(f.label == "person" for f in result.findings) for result, _ in rows)
                print(json.dumps({"camera": camera, "configured_fps": slot.profile.rate,
                                  "cold_ms": timed.cold_ms.get(camera),
                                  "admitted": delta["admitted"],
                                  "admitted_fps": delta["admitted"] / 60,
                                  "consumed_fps": delta["consumed"] / 60,
                                  "completed": len(completed), "current": len(rows),
                                  "completed_fps": len(completed) / 60, "current_result_fps": len(rows) / 60,
                                  "meets_live_target": len(rows) >= 5 * 60 if active else None,
                                  "person_results": person_count, "replaced_input": delta["replaced"],
                                  "empty_results": sum(not result.findings for result, _ in rows),
                                  "expired_before_retrieval": host_counts.get("discarded_before_retrieval", 0) -
                                  prior_hosts[camera]["discarded_before_retrieval"],
                                  "host_counters": Counter(host_counts) - prior_hosts[camera],
                                  "completion_dispositions": Counter(item.disposition for item in completed),
                                  "service_ms": distribution(m.completed_ns - m.started_ns for m in completed),
                                  "completion_age_ms": distribution(m.completed_ns - m.observed_ns for m in completed),
                                  "retrieved_age_ms": distribution(age for _, age in rows),
                                  "stages_ms": stages(tuple(timed.stages[camera]), start, end),
                                  "publication_offsets_s": [(ts - start) / 1e9 for ts in published_at],
                                  "publication_intervals_s": [(b - a) / 1e9 for a, b in
                                                              zip(published_at, published_at[1:])],
                                  "indexed": len(indexed), **marker_report}), flush=True)
                archives[camera] = indexed
                validation.append((camera, len(completed)))
                if active:
                    live_people[camera] = person_count
                    live_current[camera] = len(rows)
            if active:
                for camera, completed in validation:
                    self.assertGreaterEqual(completed, 20, camera)
                    self.assertIs(hosts[camera].state, HostState.READY)
            return archives

        store = recording.RecordingStore(recording.RecordingConfig(archive, 256_000_000, 1),
                                         faults.FFPROBE, on_publish=published)
        index = RecordingIndex(archive, camera_ids=cameras, ffprobe=faults.FFPROBE)
        indexer = LiveRecordingIndex(store, cameras)
        with ExitStack() as cleanup:
            indexer.start()
            cleanup.callback(indexer.shutdown)
            for camera in cameras:
                publish(camera, cleanup)
            sleep(2)
            with patch.object(subprocess, "Popen", track), ThreadPoolExecutor(2) as pool:
                jobs = []
                try:
                    for camera, slot in slots.items():
                        jobs.append(pool.submit(ingest.supervise_camera, faults.FFMPEG,
                                                Camera(camera, self.url("recorder", camera)), stop, store=store))
                        start_reader(camera, cleanup)
                    self.wait(lambda: all(s.snapshot()[3].get("admitted", 0) >= 20 for s in slots.values()),
                              "both sources and four seconds of detector samples")
                    sleep(3)
                    baseline = measure(False)
                    for host in hosts.values():
                        host.start()
                        cleanup.callback(host.close)
                    self.wait(lambda: all(h.state is HostState.READY for h in hosts.values()), "both hosts ready")
                    print(json.dumps({"activations": [provenance(h) for h in hosts.values()]}), flush=True)
                    sleep(8)
                    self.assertTrue(all(h.telemetry()[0].get("completed", 0) >= 3 for h in hosts.values()))
                    print(json.dumps({"warmup_s_after_ready": 8,
                                      "warmup_completions": {c: h.telemetry()[0]["completed"]
                                                             for c, h in hosts.items()}}), flush=True)
                    for host in hosts.values():
                        host.take_result()
                    real = measure(True)
                    self.assertTrue(all(len(procs) == 1 for procs in children.values()))
                    catalog = RecordingCatalog(archive, camera_ids=cameras)
                    token = token_urlsafe(24)
                    with historical.running_server(catalog, DevelopmentGrant(frozenset(cameras)), token) as server:
                        headers = historical.sign_in(server, token) | {"Range": "bytes=0-7"}
                        for camera in cameras:
                            path = historical.media_path(real[camera][0].segment_id)
                            self.assertEqual(historical.request(server, "GET", path)[0], 401)
                            status, _, data = historical.request(server, "GET", path, headers)
                            self.assertEqual((status, data[4:8]), (206, b"ftyp"))
                    first, second = cameras
                    if restart_detector:
                        old_host = hosts[first]
                        old_generation = slots[first].snapshot()[1]
                        peer_generation = slots[second].snapshot()[1]
                        peer_activation = hosts[second].activation_id
                        with lock:
                            recorder_pids = {camera: children[camera][-1].pid for camera in cameras}
                            prior_paths = {camera: {path for _, path in publications[camera]} for camera in cameras}
                        actual = readers[first]
                        with self.assertRaises(ValueError):
                            registry.host(slots[first], assignments[first], config, rate=3)
                        self.assertIs(hosts[first], old_host)
                        self.assertIs(readers[first], actual)
                        self.wait(lambda: old_host.telemetry()[2], "pending result on the old activation")
                        actual.close()
                        self.assertTrue(old_host.close())
                        self.assertIsNone(old_host.take_result())
                        requested[first] = 5
                        selection = registry.select(assignments[first], config, rate=requested[first])
                        slots[first] = LatestFrame(first, selection.profile)
                        hosts[first] = registry.host(slots[first], assignments[first], config, rate=requested[first])
                        hosts[first].start()
                        cleanup.callback(hosts[first].close)
                        start_reader(first, cleanup)
                        new_result = self.wait(lambda: collect(first, slots[first].image, {}),
                                               "current result after detection restart", 15)
                        self.assertNotEqual(new_result.activation_id, old_host.activation_id)
                        self.assertGreater(new_result.reader_generation, old_generation)
                        self.assertIsNone(old_host.take_result())
                        self.assertEqual(slots[second].snapshot()[1], peer_generation)
                        self.assertEqual(hosts[second].activation_id, peer_activation)

                        def indexed_after_restart():
                            return all(any(item.segment_id.relative_path not in prior_paths[camera]
                                           for item in self.archived(index, camera)) for camera in cameras)

                        self.wait(indexed_after_restart, "both recorders index a new segment after detection restart", 35)
                        with lock:
                            self.assertTrue(all(len(children[camera]) == 1 and children[camera][0].poll() is None
                                                and children[camera][0].pid == recorder_pids[camera]
                                                for camera in cameras))
                        print(json.dumps({"restart": provenance(hosts[first]), "previous_activation":
                                          old_host.activation_id, "generation_before": old_generation,
                                          "generation_after": new_result.reader_generation,
                                          "peer_activation": peer_activation, "same_recorders_indexed": True}), flush=True)
                    old_generation = slots[first].snapshot()[1]
                    had_pending_result = bool(hosts[first].telemetry()[2])
                    faults.RecordingFaultTests.reap(sources[first])
                    self.wait(lambda: slots[first].snapshot()[0] is not InputState.CURRENT,
                              "unavailable detector after stopping one publisher")
                    self.assertIsNone(hosts[first].take_result())
                    peer_generation = slots[second].snapshot()[1]
                    peer_before = hosts[second].telemetry()[0]["completed"]
                    publish(first, cleanup)

                    def reconnected_and_inferred():
                        result = collect(first, slots[first].image, {})
                        if result:
                            self.assertGreater(result.reader_generation, old_generation)
                        state, generation, _, _ = slots[first].snapshot()
                        if (state is InputState.CURRENT and generation > old_generation
                                and hosts[first].telemetry()[0]["resets"] >= 2):
                            return generation, result

                    generation, fresh = self.wait(reconnected_and_inferred, "reconnected publisher activation", 25)
                    first_before = hosts[first].telemetry()[0]["completed"]
                    self.wait(lambda: hosts[first].telemetry()[0]["completed"] > first_before,
                              "completed forward after source reconnect")
                    self.assertEqual(slots[second].snapshot()[1], peer_generation)
                    self.assertGreater(hosts[second].telemetry()[0]["completed"], peer_before)
                    print(json.dumps({"generation_before": old_generation,
                                      "generation_after": generation,
                                      "pending_before_fault": had_pending_result,
                                      "current_at_reconnect_check": fresh is not None,
                                      "peer_generation": peer_generation, "historical_statuses": [401, 206]}),
                          flush=True)
                    for host in hosts.values():
                        self.assertTrue(host.close())
                        self.assertIs(host.state, HostState.STOPPED)
                        self.assertIsNone(host.take_result())
                finally:
                    stop.set()
                for job in jobs:
                    job.result(timeout=15)
            for window in (baseline, real):
                for items in window.values():
                    for item in items:
                        self.verify_export(archive, item)
        self.assertTrue(all(r.snapshot()[0] is None for r in readers.values()))
        self.assertTrue(all(p.poll() is not None for p in sources.values()))
        self.assertTrue(all(p.poll() is not None for procs in children.values() for p in procs))
        for camera, count in live_people.items():
            self.assertGreater(count, 0, f"{camera} produced no current person finding at the 800 ms limit")
        return live_current
