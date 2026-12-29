"""MA-1 through MA-10 using trusted fixtures and disposable local media."""

from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from fractions import Fraction
import json
import os
from secrets import token_urlsafe
import subprocess
from threading import Event, Lock, get_ident
from time import monotonic, monotonic_ns, sleep
import unittest
from unittest.mock import patch

import test_capture_timing as timing
import test_detector_input as detector
import test_recording_faults as faults
import test_recording_http as historical
from camera_config import Camera
import ingest_cameras as ingest
from live_recording_index import LiveRecordingIndex
import recording
from recording_catalog import RecordingCatalog
from recording_http import DevelopmentGrant
from recording_index import RecordingIndex
from experiments.detector_input import DetectorFrame, DetectorReader, LatestFrame
from experiments.model_adapter import (
    Box, Finding, FindingKind, HostState, MAX_FINDINGS, MAX_MEASUREMENTS, ModelResult,
    ResultFailure, SyntheticLabel, SyntheticObject, TrustedRegistry, fixture_registry,
)


class ModelAdapterTests(unittest.TestCase):
    def wait(self, predicate, label):
        deadline = monotonic() + 3
        while monotonic() < deadline:
            value = predicate()
            if value:
                return value
            sleep(0.005)
        self.fail(f"timed out waiting for {label}")

    def slot(self, profile, camera="camera-1", *, clock=monotonic_ns):
        slot = LatestFrame(camera, profile, clock=clock)
        self.addCleanup(slot.close)
        slot.begin()
        return slot

    def frame(self, slot, sequence=0, *, source=False):
        frame = DetectorFrame(slot.camera, slot.snapshot()[1], sequence, slot.image, bytes(slot.image.size),
                              slot.clock(), 123 if source else None, Fraction(1, 90_000) if source else None)
        self.assertTrue(slot.offer(frame))
        return frame

    def host(self, registry, slot, identifier=None, config=None, **kwargs):
        host = registry.host(slot, identifier, config, **kwargs)
        self.addCleanup(host.close)
        return host

    def ready(self, host):
        host.start()
        self.wait(lambda: host.state is HostState.READY, "ready adapter")

    def result(self, host):
        return self.wait(host.take_result, "model result")

    def test_registry_negotiates_default_and_alternative_without_untrusted_loading(self):
        registry = fixture_registry()
        mutable = {"score_percent": 23}
        selected = registry.select(config=mutable)
        mutable["score_percent"] = 85
        self.assertEqual(selected.config["score_percent"], 23)
        with self.assertRaises(TypeError):
            selected.config["score_percent"] = 40
        self.assertEqual((selected.spec.profile.image.pixel_format, selected.spec.profile.rate), ("rgb24", 10))
        alternative = registry.select("fixture-label", {"warm_frames": 1})
        self.assertEqual((alternative.spec.profile.image.pixel_format, alternative.spec.profile.rate), ("gray8", 2))
        self.assertTrue(alternative.spec.temporal_state)
        for key, values in (("run.py", {}), ("fixture-object", {"score_percent": True}),
                            ("fixture-label", {"warm_frames": 99}), ("fixture-label", {"args": []}),
                            ("fixture-label", {"delay_ms": 10})):
            with self.subTest(key=key, values=values), self.assertRaises(ValueError):
                registry.select(key, values)
        slot = self.slot(alternative.spec.profile)
        with self.assertRaises(ValueError):
            registry.host(slot, "fixture-object")
        self.assertEqual(slot.snapshot()[3].get("consumed", 0), 0)

    def test_success_empty_provenance_and_reset_on_reconnect(self):
        registry = fixture_registry()
        a_slot = self.slot(SyntheticObject.spec.profile)
        b_slot = self.slot(SyntheticLabel.spec.profile, "camera-2")
        a = self.host(registry, a_slot, config={"score_percent": 20})
        b = self.host(registry, b_slot, "fixture-label")
        self.assertIs(a.state, HostState.INACTIVE)
        self.assertIsNone(a.take_result())
        self.ready(a)
        first = self.frame(a_slot, source=True)
        result = self.result(a)
        self.assertEqual((result.camera, result.model_id, result.model_version, result.activation_id),
                         (first.camera, SyntheticObject.spec.identifier, SyntheticObject.spec.version, a.activation_id))
        self.assertEqual((result.reader_generation, result.frame_sequence, result.image,
                          result.frame_observed_ns, result.source_pts, result.source_time_base),
                         (first.generation, first.sequence, first.image, first.observed_ns, 123, Fraction(1, 90_000)))
        self.assertLessEqual(result.frame_observed_ns, result.inference_started_ns)
        self.assertLessEqual(result.inference_started_ns, result.inference_completed_ns)
        self.assertIsNone(result.capture_utc)
        self.assertTrue(result.experimental)
        self.assertEqual(result.findings, (Finding(FindingKind.OBJECT, "fixture-object", 0.2, Box(80, 45, 240, 135)),))
        self.ready(b)
        frame = self.frame(b_slot)
        empty = self.result(b)
        self.assertEqual(empty.findings, ())
        self.assertIsNone(empty.failure)
        self.frame(b_slot, 1)
        self.assertEqual(self.result(b).findings, (Finding(FindingKind.LABEL, "fixture-label"),))
        b_slot.invalidate(frame.generation)
        self.assertFalse(b_slot.offer(frame))
        b_slot.begin()
        self.frame(b_slot)
        self.assertEqual(self.result(b).findings, ())
        self.assertEqual(b.telemetry()[0]["resets"], 2)
        self.assertTrue(a.close())
        self.assertTrue(a.close())
        self.assertIs(a.state, HostState.STOPPED)
        self.assertIsNone(a.take_result())
        replacement = self.host(registry, a_slot, config={"score_percent": 90})
        self.ready(replacement)
        self.frame(a_slot, 1)
        new = self.result(replacement)
        self.assertNotEqual(new.activation_id, result.activation_id)
        self.assertEqual(new.findings[0].confidence, 0.9)
        self.assertIsNone(a.take_result())

    def test_partial_initialization_is_closed_without_fallback(self):
        entered, closed = Event(), Event()

        class Broken(SyntheticObject):
            def initialize(self, config, cancel):
                super().initialize(config, cancel)
                entered.set()
                raise RuntimeError("fixture initialization failed")

            def close(self):
                super().close()
                closed.set()

        registry = TrustedRegistry((Broken, SyntheticLabel), default=Broken.spec.identifier)
        slot = self.slot(Broken.spec.profile)
        host = self.host(registry, slot)
        self.frame(slot)
        host.start()
        self.assertTrue(entered.wait(2))
        self.assertTrue(closed.wait(2))
        self.assertIs(host.state, HostState.FAILED)
        self.assertEqual(host.telemetry()[0], {"initialization_failed": 1})
        self.assertIsNone(host.take_result())
        with self.assertRaises(RuntimeError):
            host.start()
        self.assertTrue(host.close())

    def test_reset_failure_closes_the_activation_without_processing(self):
        closed = Event()

        class BrokenReset(SyntheticObject):
            def reset(self, generation):
                raise ValueError("reset failure")

            def close(self):
                closed.set()

        registry = TrustedRegistry((BrokenReset,), default=BrokenReset.spec.identifier)
        slot = self.slot(BrokenReset.spec.profile)
        host = self.host(registry, slot)
        self.ready(host)
        self.frame(slot)
        self.assertTrue(closed.wait(2))
        self.assertIs(host.state, HostState.FAILED)
        self.assertEqual(host.telemetry()[0], {"consumed": 1, "reset_failed": 1})
        self.assertIsNone(host.take_result())

    def test_malformed_results_fail_closed_and_inference_exceptions_are_explicit(self):
        bad = (
            {"camera": "foreign"},
            (Finding(FindingKind.OBJECT, "x"),) * (MAX_FINDINGS + 1),
            (Finding(FindingKind.OBJECT, "x" * 65),),
            (Finding(FindingKind.OBJECT, "\x01"),),
            (Finding(FindingKind.OBJECT, "x", float("nan")),),
            (Finding(FindingKind.OBJECT, "x", 1.1),),
            (Finding(FindingKind.OBJECT, "x", box=Box(-1, 0, 320, 180)),),
            (Finding(FindingKind.OBJECT, "x", box=Box(10, 10, 10, 20)),),
            (Finding(FindingKind.LABEL, "unsupported"),),
        )

        class Malformed(SyntheticObject):
            def process(self, frame, cancel):
                if frame.sequence == len(bad):
                    raise RuntimeError("private fixture exception text")
                return bad[frame.sequence]

        registry = TrustedRegistry((Malformed,), default=Malformed.spec.identifier)
        slot = self.slot(Malformed.spec.profile)
        host = self.host(registry, slot)
        self.ready(host)
        for sequence in range(len(bad)):
            self.frame(slot, sequence)
            result = self.result(host)
            self.assertEqual((result.findings, result.failure, result.camera),
                             ((), ResultFailure.INVALID_OUTPUT, slot.camera))
            self.assertIs(host.state, HostState.READY)
        self.frame(slot, len(bad))
        failure = self.result(host)
        self.assertIs(failure.failure, ResultFailure.INFERENCE)
        self.assertNotIn("private", repr(failure))
        self.assertIs(host.state, HostState.FAILED)
        self.assertEqual(host.telemetry()[0]["invalid_output"], len(bad))

    def test_capacity_and_cached_factory_cannot_share_one_active_instance(self):
        class Cached(SyntheticLabel):
            singleton = None

            def __new__(cls):
                if cls.singleton is None:
                    cls.singleton = super().__new__(cls)
                return cls.singleton

        registry = TrustedRegistry((Cached, SyntheticObject), default=Cached.spec.identifier)
        first = self.host(registry, self.slot(Cached.spec.profile, "camera-1"))
        duplicate = self.host(registry, self.slot(Cached.spec.profile, "camera-1"))
        other = self.host(registry, self.slot(SyntheticObject.spec.profile, "camera-2"), "fixture-object")
        third = self.host(registry, self.slot(Cached.spec.profile, "camera-3"))
        self.ready(first)
        with self.assertRaises(RuntimeError):
            duplicate.start()
        self.ready(other)
        with self.assertRaises(RuntimeError):
            third.start()
        self.assertTrue(other.close())
        third.start()
        self.wait(lambda: third.state is HostState.FAILED, "shared adapter rejection")
        self.assertIs(first.state, HostState.READY)

    def test_slow_adapter_takes_latest_and_discards_invalidated_in_flight_result(self):
        entered, release = Event(), Event()
        invoked = []
        caller = get_ident()

        class Slow(SyntheticObject):
            def process(self, frame, cancel):
                invoked.append((frame.sequence, get_ident()))
                if frame.sequence == 0:
                    entered.set()
                    release.wait(2)
                return super().process(frame, cancel)

        registry = TrustedRegistry((Slow,), default=Slow.spec.identifier)
        slot = self.slot(Slow.spec.profile)
        host = self.host(registry, slot, result_age_s=2)
        self.addCleanup(release.set)
        self.ready(host)
        first = self.frame(slot)
        self.assertTrue(entered.wait(2))
        for seq in range(1, 51):
            self.frame(slot, seq)
        self.assertEqual(slot.snapshot()[2:], (1, {"admitted": 51, "consumed": 1, "replaced": 49}))
        self.assertIsNone(host.take_result())
        slot.invalidate(first.generation)
        slot.begin()
        self.frame(slot, 51)
        release.set()
        result = self.result(host)
        self.assertEqual(result.frame_sequence, 51)
        self.assertNotEqual(result.reader_generation, first.generation)
        self.assertEqual([seq for seq, _ in invoked], [0, 51])
        self.assertTrue(all(worker != caller for _, worker in invoked))
        self.assertEqual(host.telemetry()[0]["discarded_after_inference"], 1)

    def test_age_at_completion_and_retrieval_and_single_pending_result(self):
        clock = [monotonic_ns()]

        class Age(SyntheticObject):
            def process(self, frame, cancel):
                if frame.sequence == 0:
                    clock[0] += 200_000_000
                return super().process(frame, cancel)

        registry = TrustedRegistry((Age,), default=Age.spec.identifier)
        slot = self.slot(Age.spec.profile, clock=lambda: clock[0])
        with patch("experiments.model_adapter.monotonic_ns", lambda: clock[0]):
            host = self.host(registry, slot, result_age_s=0.1)
            self.ready(host)
            self.frame(slot)
            self.wait(lambda: host.telemetry()[0].get("discarded_after_inference"), "aged completion")
            self.assertIsNone(host.take_result())
            for seq in range(1, 4):
                self.frame(slot, seq)
                self.wait(lambda: host.telemetry()[0]["completed"] == seq + 1, "bounded result output")
                self.assertEqual(host.telemetry()[2], 1)
            self.assertEqual(host.telemetry()[0]["replaced_results"], 2)
            clock[0] += 100_000_000
            self.assertIsNone(host.take_result())
            self.assertEqual(host.telemetry()[0]["discarded_before_retrieval"], 1)
            self.assertLessEqual(len(host.telemetry()[1]), MAX_MEASUREMENTS)
            self.assertTrue(host.close())

    def test_shutdown_wait_expiry_does_not_cancel_or_release_busy_adapter(self):
        entered, release, closed = Event(), Event(), Event()

        class Blocking(SyntheticObject):
            def process(self, frame, cancel):
                entered.set()
                release.wait(2)
                return super().process(frame, cancel)

            def close(self):
                super().close()
                closed.set()

        registry = TrustedRegistry((Blocking,), default=Blocking.spec.identifier)
        slot = self.slot(Blocking.spec.profile)
        host = self.host(registry, slot)
        self.addCleanup(release.set)
        self.ready(host)
        self.frame(slot)
        self.assertTrue(entered.wait(2))
        self.assertFalse(host.close(timeout=0))
        self.assertIs(host.state, HostState.STOPPING)
        self.assertFalse(closed.is_set())
        duplicate = self.host(registry, slot)
        with self.assertRaises(RuntimeError):
            duplicate.start()
        release.set()
        self.assertTrue(host.close())
        self.assertTrue(closed.is_set())
        self.assertIsNone(host.take_result())
        self.assertEqual(host.telemetry()[0]["discarded_after_inference"], 1)

    def test_cleanup_failure_keeps_resource_capacity_reserved(self):
        class BrokenClose(SyntheticObject):
            def close(self):
                raise RuntimeError("controlled cleanup fault")

        registry = TrustedRegistry((BrokenClose,), default=BrokenClose.spec.identifier)
        slot = self.slot(BrokenClose.spec.profile)
        host = self.host(registry, slot)
        self.ready(host)
        self.assertFalse(host.close())
        self.assertIs(host.state, HostState.FAILED)
        self.assertEqual(host.telemetry()[0]["cleanup_failed"], 1)
        self.assertFalse(host.close())
        duplicate = self.host(registry, slot)
        with self.assertRaises(RuntimeError):
            duplicate.start()


@unittest.skipUnless(os.environ.get("LAVN_RUN_MODEL_ADAPTER") == "1"
                     and faults.FFMPEG and faults.FFPROBE and faults.MEDIAMTX,
                     "set LAVN_RUN_MODEL_ADAPTER=1 with FFmpeg, FFprobe and MediaMTX")
class ModelAdapterLoopbackTests(unittest.TestCase):
    setUp = detector.DetectorInputLiveTests.setUp
    wait = detector.DetectorInputLiveTests.wait
    listener_ready = detector.DetectorInputLiveTests.listener_ready
    publisher = detector.DetectorInputLiveTests.publisher
    url = detector.DetectorInputLiveTests.url
    archived = detector.DetectorInputLiveTests.archived
    verify_export = detector.DetectorInputLiveTests.verify_export

    def test_concurrent_synthetic_models_keep_sampling_recording_and_access_independent(self):
        first, second = detector.CAMERAS
        registry = fixture_registry()
        slots = {first: LatestFrame(first, registry.select().spec.profile),
                 second: LatestFrame(second, registry.select("fixture-label").spec.profile)}
        hosts = {first: registry.host(slots[first], config={"delay_ms": 240}),
                 second: registry.host(slots[second], "fixture-label", {"fail_on_call": 136})}
        admissions = {camera: deque(maxlen=detector.METRIC_LIMIT) for camera in slots}
        returned = {camera: deque(maxlen=MAX_MEASUREMENTS) for camera in slots}
        last_marker = {}
        readers, publishers = {}, {}
        recorders = {camera: [] for camera in slots}
        lock = Lock()
        stop = Event()
        popen = subprocess.Popen

        def track(command, *args, **kwargs):
            child = popen(command, *args, **kwargs)
            if "-progress" in command:
                with lock:
                    recorders[kwargs["cwd"].parents[1].name].append(child)
            return child

        def verify(frame):
            marker = detector.read_marker(frame.data, frame.image)
            source = publishers[frame.camera]
            if (marker >> 16 != source.tag or (marker & 65535) >= len(source.references)
                    or marker <= last_marker.get(frame.camera, -1)):
                return False
            last_marker[frame.camera] = marker
            return True

        def admitted(frame):
            with lock:
                admissions[frame.camera].append((frame.observed_ns, frame.generation, frame.sequence))

        def collect():
            for camera, host in hosts.items():
                result = host.take_result()
                if result is None:
                    continue
                self.assertIs(type(result), ModelResult)
                self.assertEqual((result.camera, result.activation_id, result.model_id, result.image),
                                 (camera, host.activation_id, host.selection.spec.identifier, slots[camera].image))
                self.assertTrue(result.experimental)
                self.assertIsNone(result.capture_utc)
                self.assertIsNone(result.source_pts)
                self.assertLessEqual(result.frame_observed_ns, result.inference_started_ns)
                self.assertLessEqual(result.inference_started_ns, result.inference_completed_ns)
                returned[camera].append(result)

        def sample_for(seconds, *, consume):
            meter = detector.Resources()
            started = monotonic_ns()
            end = started + int(seconds * 1e9)
            next_sample = started
            while monotonic_ns() < end:
                self.assertLess(monotonic(), self.deadline)
                if consume:
                    collect()
                now = monotonic_ns()
                if now >= next_sample:
                    with lock:
                        recorder_ids = [items[-1].pid for items in recorders.values() if items]
                    meter.sample({"relay": [self.relay.pid],
                                  "publishers": [source.process.pid for source in publishers.values()],
                                  "recorders": recorder_ids,
                                  "detectors": [reader.snapshot()[0] for reader in readers.values()],
                                  "python_hosts_and_fixture": [os.getpid()]})
                    next_sample += 500_000_000
                sleep(0.025)
            return started, end, meter.report(seconds)

        def report_window(start, end, replace_before, consumed_before):
            with lock:
                offered = {camera: tuple(entries) for camera, entries in admissions.items()}
            for camera, host in hosts.items():
                counters, measurements, pending = host.telemetry()
                batch = [item for item in measurements if start <= item.completed_ns < end]
                valid = [item for item in batch if item.disposition == "success"]
                frames = [row for row in offered[camera] if start <= row[0] < end]
                read = [result for result in returned[camera] if start <= result.inference_completed_ns < end]
                replaced = slots[camera].snapshot()[3].get("replaced", 0) - replace_before[camera]
                consumed = counters["consumed"] - consumed_before[camera]
                rate = slots[camera].profile.rate
                self.assertAlmostEqual(len(frames) / 60, rate, delta=0.4)
                self.assertTrue(all(state.frame_sequence < nxt.frame_sequence for state, nxt in zip(read, read[1:])))
                self.assertGreater(len(valid), 95)
                self.assertEqual(len(batch), len(valid), counters)
                self.assertTrue(read and all(item.failure is None for item in read))
                self.assertLessEqual(pending, 1)
                if camera == first:
                    self.assertGreater(replaced, 240)
                    self.assertTrue(all(item.findings and item.findings[0].kind is FindingKind.OBJECT for item in read))
                else:
                    self.assertLessEqual(replaced, 3)
                    self.assertTrue(any(item.findings == (Finding(FindingKind.LABEL, "fixture-label"),)
                                        for item in read))
                print(json.dumps({
                    "camera": camera, "admitted": len(frames), "admitted_fps": len(frames) / 60,
                    "consumed": consumed, "consumed_fps": consumed / 60,
                    "completed_success": len(valid), "completed_fps": len(valid) / 60,
                    "retrieved_completed_in_window": len(read), "replaced_input": replaced,
                    "inference_ms": timing.stats([(r.completed_ns - r.started_ns) / 1000 for r in valid]),
                    "input_age_ms": timing.stats([(r.started_ns - r.observed_ns) / 1000 for r in valid]),
                    "completion_age_ms": timing.stats([(r.completed_ns - r.observed_ns) / 1000 for r in valid]),
                    "counters_since_activation": counters,
                }), flush=True)

        archive = self.root / "model-archive"
        archive.mkdir(exist_ok=True)
        store = recording.RecordingStore(recording.RecordingConfig(archive, 256_000_000, 1),
                                         faults.FFPROBE, on_publish=lambda item: indexer.notify(item))
        index = RecordingIndex(archive, camera_ids=detector.CAMERAS, ffprobe=faults.FFPROBE)
        indexer = LiveRecordingIndex(store, detector.CAMERAS)
        indexer.start()
        with ExitStack() as cleanup:
            cleanup.callback(indexer.shutdown)
            for tag, camera in enumerate(detector.CAMERAS, 1):
                publishers[camera] = self.publisher(camera, tag, cleanup, colored=camera == first)
            self.wait(lambda: all(len(source.references) >= 15 for source in publishers.values()),
                      "both source publishers")
            with patch.object(subprocess, "Popen", track), ThreadPoolExecutor(2) as pool:
                jobs = []
                try:
                    started = monotonic_ns()
                    for camera in slots:
                        jobs.append(pool.submit(ingest.supervise_camera, faults.FFMPEG,
                                                Camera(camera, self.url("recorder", camera)), stop, store=store))
                        reader = DetectorReader(faults.FFMPEG, self.url(camera, camera), slots[camera],
                                                verify=verify, on_admit=admitted)
                        reader.start()
                        cleanup.callback(reader.close)
                        readers[camera] = reader
                    self.wait(lambda: all(admissions[camera] for camera in slots)
                              and monotonic_ns() - started >= 8e9, "warmed sources")
                    _, _, baseline = sample_for(10, consume=False)
                    for host in hosts.values():
                        host.start()
                        cleanup.callback(host.close)
                    self.wait(lambda: all(host.state is HostState.READY for host in hosts.values()),
                              "both model activations")
                    sleep(1)
                    replace_before = {camera: slots[camera].snapshot()[3].get("replaced", 0) for camera in slots}
                    consumed_before = {camera: host.telemetry()[0].get("consumed", 0) for camera, host in hosts.items()}
                    start, end, measured = sample_for(60, consume=True)
                    report_window(start, end, replace_before, consumed_before)
                    print(json.dumps({"model_baseline_s": 10, "model_measurement_s": 60,
                                      "baseline": baseline, "instrumented": measured}), flush=True)
                    self.assertTrue(all(len(children) == 1 for children in recorders.values()))
                    archived = {camera: self.wait(
                        lambda: self.archived(index, camera) if len(self.archived(index, camera)) >= 2 else None,
                        "two finalized recordings per camera") for camera in slots}
                    catalog = RecordingCatalog(archive, camera_ids=detector.CAMERAS)
                    token = token_urlsafe(24)
                    with historical.running_server(catalog, DevelopmentGrant(frozenset(slots)), token) as server:
                        path = historical.media_path(archived[second][0].segment_id)
                        self.assertEqual(historical.request(server, "GET", path)[0], 401)
                        headers = historical.sign_in(server, token) | {"Range": "bytes=0-7"}
                        status, _, body = historical.request(server, "GET", path, headers)
                        self.assertEqual((status, body[4:8]), (206, b"ftyp"))

                    def fault_seen():
                        failed = hosts[second].state is HostState.FAILED
                        collect()
                        return failed

                    self.wait(fault_seen, "one adapter fault", 14)
                    self.assertIs(returned[second][-1].failure, ResultFailure.INFERENCE)
                    self.assertIs(hosts[first].state, HostState.READY)
                    peer_before = len(admissions[second])
                    old_generation = slots[first].snapshot()[1]
                    self.assertTrue(readers[first].interrupt_decoder())

                    def fresh_peer_result():
                        collect()
                        return (returned[first] and returned[first][-1].reader_generation > old_generation
                                and len(admissions[second]) > peer_before)

                    self.wait(fresh_peer_result, "peer decoder reconnect and fresh adapter result")
                    self.assertTrue(all(len(children) == 1 for children in recorders.values()))
                    self.assertEqual(readers[second].snapshot()[1]["launches"], 1)
                    self.assertTrue(all(host.close() for host in hosts.values()))
                    self.assertTrue(all(host.take_result() is None for host in hosts.values()))
                    print(json.dumps({"faulted_model_counts": hosts[second].telemetry()[0],
                                      "peer_model_counts": hosts[first].telemetry()[0],
                                      "peer_reader_generation_after_reconnect": returned[first][-1].reader_generation,
                                      "recorder_launches": {camera: len(children)
                                                            for camera, children in recorders.items()}}), flush=True)
                finally:
                    stop.set()
                for job in jobs:
                    job.result(timeout=15)

            self.assertTrue(all(child.poll() is not None for children in recorders.values() for child in children))
        self.assertTrue(all(reader.snapshot()[0] is None for reader in readers.values()))
        self.assertTrue(all(source.process.poll() is not None and not source.thread.is_alive()
                            for source in publishers.values()))
        for items in archived.values():
            for item in items[:2]:
                self.verify_export(archive, item)
