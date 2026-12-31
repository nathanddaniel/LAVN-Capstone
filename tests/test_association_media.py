"""Bounded marked-media oracle for disposable event association experiments."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, contextmanager
from dataclasses import replace
from fractions import Fraction
import json
import os
from pathlib import Path
import re
from secrets import token_urlsafe
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread
from time import monotonic, perf_counter_ns, process_time_ns, sleep, time_ns
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

import test_capture_timing as timing
import test_detector_input as detector
import test_recording_faults as faults
import test_recording_http as historical
from test_yolox_adapter import distribution
from _recording_media_process import run_media_process
from camera_config import Camera
from experiments.detector_input import DetectorProfile, DetectorReader, InputState, LatestFrame
from experiments.event_association import (
    MAX_DETECTOR_REFERENCES, MAX_FRAMES_PER_SEGMENT, MAX_SEGMENTS, AssociationStatus, Coverage,
    DetectorReference, Presentation, RecordedFrame, RecordingReference, References, SourceFrame,
    SourceScope, associate_event,
)
from experiments.event_confirmation import ClosureReason, EventConfirmation, EventRule, SourceContext
from experiments.event_consumption import Consumption, ConsumptionStatus, consume_event_span
from experiments.event_persistence import EventDelivery, EventStore, StoreOutcome, read_committed_event
from experiments.event_rendering import Rendering, RenderStatus, render_event_span
from experiments.event_retrieval import PLAN_VALIDITY_NS, GapReason, PlanStatus, inspected_media_digest, plan_event_retrieval
from experiments.model_adapter import Finding, FindingKind, ModelSpec, TrustedRegistry
import ingest_cameras as ingest
from live_recording_index import LiveRecordingIndex
import recording
from recording_catalog import PageRequest, RecordingCatalog
from recording_http import DevelopmentGrant
from recording_index import RecordingIndex
from recording_media import AuthorizationDecision, MediaHandleClosed, RecordingMediaAccess


CAMERAS = detector.CAMERAS
WIDTH, HEIGHT, BAND = 320, 180, 4
STRIPE = WIDTH * BAND * 7
_SHOW_FRAME = re.compile(rb"\bn:\s*(\d+)\s+pts:\s*(-?\d+)")
_SHOW_BASE = re.compile(rb"config in time_base: (\d+/\d+)")


def decode_source(data):
    words = []
    cell = WIDTH // 64
    for band in range(7):
        row = (band * BAND + BAND // 2) * WIDTH
        value = 0
        for bit in range(24):
            start = row + (bit * 2 + 4) * cell + cell // 2
            a, b = data[start], data[start + cell]
            if min(a, b) > 65 or max(a, b) < 190:
                raise ValueError("corrupt scoped source marker")
            value |= (a > b) << bit
        words.append(value)
    run = sum(word << (24 * i) for i, word in enumerate(words[:6]))
    camera = words[6] >> 20
    if run >= 2**128 or not 1 <= camera <= len(CAMERAS):
        raise ValueError("malformed scoped source marker")
    return SourceFrame(SourceScope(f"{run:032x}", CAMERAS[camera - 1], (words[6] >> 16) & 15),
                       words[6] & 65535)


def write_source(pipe, profile, scope, stop, references, *, count, paced):
    width, height = profile.width, profile.height
    band_height = height * BAND // HEIGHT
    run = int(scope.fixture_run, 16)
    header = b"".join(bytes(detector.draw_marker(width, (run >> (24 * i)) & 0xffffff)) * band_height
                      for i in range(6))
    code = (CAMERAS.index(scope.camera) + 1) << 20 | scope.publisher_generation << 16
    tail = bytes([110]) * (width * (height - 7 * band_height)) + bytes([128]) * (width * height // 2)
    start = monotonic()
    with pipe:
        for number in range(count):
            if stop.is_set() or (paced and stop.wait(max(0, start + number / profile.rate - monotonic()))):
                return
            references.append(number)
            stripe = bytes(detector.draw_marker(width, code | number)) * band_height
            pipe.write(header + stripe + tail)


def inspect(path, *, deadline, opened=None):
    """Join raw decoded markers to showinfo PTS and a complete FFprobe packet ledger."""
    def run(args, limit):
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise TimeoutError("association inspection budget exceeded")
        return subprocess.run(args, capture_output=True, check=True, timeout=min(remaining, limit))

    maximum = MAX_FRAMES_PER_SEGMENT + 1
    def managed(args, limit, seconds, *, diagnostics=False):
        with opened._borrow_media() as (stream, _):
            return run_media_process(args, stream, min(deadline, monotonic() + seconds), limit=limit,
                                     capture_diagnostics=diagnostics)

    fd = ["-protocol_whitelist", "fd", "-f", "mov", "-enable_drefs", "0", "-use_absolute_path", "0", "-fd", "0"]
    probe = [faults.FFPROBE, "-v", "error", "-select_streams", "v:0", "-read_intervals", f"%+#{maximum}",
             "-show_entries", "stream=time_base,start_pts:packet=pts,dts,duration", "-of", "json"]
    data = json.loads(run(probe + [str(path)], 12).stdout if opened is None else
                      managed(probe + fd + ["fd:"], 256 * 1024, 12))
    stream, = data["streams"]
    time_base = Fraction(stream["time_base"])
    packets = [(int(row["pts"]), int(row["dts"]), int(row["duration"])) for row in data["packets"]]
    if not 0 < len(packets) < maximum or any(a[1] >= b[1] for a, b in zip(packets, packets[1:])):
        raise ValueError("missing or ambiguous packet evidence")
    by_pts = sorted(packets)
    origin = by_pts[0][0] if int(stream["start_pts"]) == by_pts[0][0] else None
    decoder = [faults.FFMPEG, "-nostdin", "-hide_banner", "-v", "info", "-xerror", "-copyts", "-threads", "2"]
    filters = ["-map", "0:v:0", "-an", "-filter_threads", "1", "-vf",
               f"scale={WIDTH}:{HEIGHT}:flags=area,format=gray,crop={WIDTH}:{BAND * 7}:0:0,showinfo",
               "-fps_mode", "passthrough", "-threads", "1", "-frames:v", str(maximum)]
    raw = ["-f", "rawvideo", "pipe:1"]
    if opened is None:
        result = run(decoder + ["-i", str(path)] + filters + raw, 18)
        stripes, diagnostics = result.stdout, result.stderr
    else:
        command = decoder + fd + ["-i", "fd:"] + filters
        stripes = managed(command + raw, maximum * STRIPE, 18)
        diagnostics = managed(command + ["-f", "null", "-"], 512 * 1024, 18, diagnostics=True)
    decoded_bases = _SHOW_BASE.findall(diagnostics)
    rows = _SHOW_FRAME.findall(diagnostics)
    if len(decoded_bases) != 1 or len(rows) != len(packets) or len(stripes) != len(rows) * STRIPE:
        raise ValueError("incomplete decoded presentation evidence")
    decoded_base = Fraction(decoded_bases[0].decode())
    frames = []
    for number, ((index, pts), packet) in enumerate(zip(rows, by_pts)):
        packet_pts, _, duration = packet
        position = packet_pts * time_base
        if (number != int(index) or int(pts) * decoded_base != position or duration <= 0
                or (number and position <= by_pts[number - 1][0] * time_base)):
            raise ValueError("decoded frame does not pair uniquely with packet PTS")
        frame = decode_source(stripes[number * STRIPE:(number + 1) * STRIPE])
        frames.append(RecordedFrame(frame, Presentation(packet_pts, time_base, origin, duration)))
    if len({frame.source for frame in frames}) != len(frames):
        raise ValueError("duplicate decoded source markers")
    return tuple(frames)


@unittest.skipUnless(faults.FFMPEG and faults.FFPROBE, "requires local FFmpeg and FFprobe for generated media")
class GeneratedAssociationMediaTests(unittest.TestCase):
    def test_reordered_packets_and_nonzero_presentation_origin(self):
        scope = SourceScope("1234567890abcdef1122334455667788", CAMERAS[0], 3)
        with TemporaryDirectory(prefix="lavn-association-media-") as root:
            path = Path(root) / "reordered.mp4"
            profile = timing.Profile(1, width=WIDTH, height=HEIGHT, b_frames=2, origin_s=4)
            refs = []
            with subprocess.Popen([faults.FFMPEG, "-nostats", "-v", "error", *profile.encoder_args(),
                                   "-video_track_timescale", "90000", str(path)], stdin=subprocess.PIPE,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as child:
                write_source(child.stdin, profile, scope, Event(), refs, count=30, paced=False)
                self.assertEqual(child.wait(timeout=12), 0)
            frames = inspect(path, deadline=monotonic() + 20)
            self.assertEqual([frame.source for frame in frames], [SourceFrame(scope, n) for n in refs])
            self.assertEqual(frames[0].presentation.origin_pts, 360000)
            self.assertEqual(frames[-1].presentation.pts, 490500)
            rows = subprocess.run([faults.FFPROBE, "-v", "error", "-select_streams", "v:0",
                                   "-show_entries", "packet=pts", "-of", "csv=p=0", str(path)],
                                  capture_output=True, check=True, timeout=8).stdout.splitlines()
            ordered = list(map(int, rows))
            self.assertNotEqual(ordered, sorted(ordered))


@unittest.skipUnless(os.environ.get("LAVN_RUN_EVENT_ASSOCIATION") == "1" and faults.FFMPEG and faults.FFPROBE
                     and faults.MEDIAMTX and detector.psutil, "enable LAVN_RUN_EVENT_ASSOCIATION with local media tools")
class EventAssociationLoopbackTests(unittest.TestCase):
    setUp = detector.DetectorInputLiveTests.setUp
    wait = detector.DetectorInputLiveTests.wait
    listener_ready = detector.DetectorInputLiveTests.listener_ready
    url = detector.DetectorInputLiveTests.url
    archived = detector.DetectorInputLiveTests.archived
    verify_export = detector.DetectorInputLiveTests.verify_export

    def test_scoped_events_resolve_across_segment_boundary_and_reconnect(self):
        self.run_marked_sources()

    @unittest.skipUnless(os.environ.get("LAVN_RUN_EVENT_SEQUENCE") == "1", "enable the sequential Chromium opt-in")
    def test_authorized_sequence_during_recording_indexing_and_inference(self):
        self.run_marked_sources(sequential=True)

    def run_marked_sources(self, *, sequential=False):
        first, second = CAMERAS
        run_id = uuid4().hex
        rule = EventRule(FindingKind.OBJECT, "person")

        class Scripted:
            spec = ModelSpec("association-fixture", "1", "Source marker fixture", DetectorProfile(),
                             frozenset({FindingKind.OBJECT}))

            @staticmethod
            def validate_config(config):
                return {}

            def initialize(self, config, cancel):
                pass

            def reset(self, generation):
                pass

            def process(self, frame, cancel):
                source = decode_source(frame.data)
                start, stop = (500, 770) if frame.camera == first else (80, 160)
                return (Finding(FindingKind.OBJECT, "person", .9),) if start <= source.sequence <= stop else ()

            def close(self):
                pass

        registry = TrustedRegistry((Scripted,), default=Scripted.spec.identifier)
        slots = {camera: LatestFrame(camera, Scripted.spec.profile) for camera in CAMERAS}
        hosts = {camera: registry.host(slot) for camera, slot in slots.items()}
        publishers, scopes, emitted, contexts, readers = {}, {}, {}, {}, {}
        bridges, events = [], []
        stopped_readers = Event()
        lock = Lock()
        children = {camera: [] for camera in CAMERAS}
        archive = self.root / "recordings"
        archive.mkdir()
        event_path = self.root / "events.sqlite3"
        engine = EventConfirmation()
        popen = subprocess.Popen

        def launch(camera, generation, cleanup):
            scope = SourceScope(run_id, camera, generation)
            scopes[camera] = scope
            references = emitted[scope] = []
            profile = timing.Profile(1, width=1920, height=1080)
            process = popen([faults.FFMPEG, "-nostats", "-v", "error", *profile.encoder_args(),
                             "-f", "rtsp", "-rtsp_transport", "tcp", self.url("publisher", camera)],
                            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            stop = Event()

            def write():
                try:
                    write_source(process.stdin, profile, scope, stop, references, count=2800, paced=True)
                except (BrokenPipeError, OSError):
                    pass

            worker = Thread(target=write, daemon=True)
            worker.start()
            publisher = detector.Publisher(process, worker, stop, Event(), generation, references)
            publishers[camera] = publisher
            cleanup.callback(publisher.close)

        def context(camera, generation):
            return SourceContext(camera, Scripted.spec.identifier, Scripted.spec.version,
                                 hosts[camera].activation_id, generation)

        def verify(frame):
            source = decode_source(frame.data)
            return source.scope == scopes[frame.camera] and source.sequence < len(emitted[source.scope])

        def admitted(frame):
            source = decode_source(frame.data)
            reference = DetectorReference(run_id, context(frame.camera, frame.generation), frame.sequence,
                                          frame.observed_ns, source, "detector-admission")
            with lock:
                if len(bridges) < MAX_DETECTOR_REFERENCES:
                    bridges.append(reference)
                else:
                    stopped_readers.set()

        def track(command, *args, **kwargs):
            process = popen(command, *args, **kwargs)
            if "-progress" in command:
                with lock:
                    children[kwargs["cwd"].parents[1].name].append(process)
            return process

        def collect():
            self.assertFalse(stopped_readers.is_set())
            for camera, slot in slots.items():
                state, generation, _, _ = slot.snapshot()
                if state is not InputState.CURRENT:
                    continue
                current = context(camera, generation)
                if contexts.get(camera) != current:
                    batch = engine.register(current, rule)
                    self.assertEqual(batch, ())  # The scripted event clears before reconnect.
                    delivery.deliver(batch)
                    contexts[camera] = current
                result = hosts[camera].take_result()
                if result is not None:
                    self.assertIsNone(result.source_pts)
                    self.assertIsNone(result.source_time_base)
                    batch = engine.observe(result)
                    delivery.deliver(batch)
                    events.extend(batch)
            batch = engine.tick()
            delivery.deliver(batch)
            events.extend(batch)

        def await_collect(predicate, label, timeout):
            def advance():
                collect()
                return predicate()
            return self.wait(advance, label, timeout)

        def closed(camera):
            return [item for item in events if item.context.camera == camera and item.reason is not None]

        store = recording.RecordingStore(recording.RecordingConfig(archive, 256_000_000, 1),
                                         faults.FFPROBE, on_publish=lambda item: indexer.notify(item))
        index = RecordingIndex(archive, camera_ids=CAMERAS, ffprobe=faults.FFPROBE)
        indexer = LiveRecordingIndex(store, CAMERAS)
        with ExitStack() as cleanup:
            database = cleanup.enter_context(EventStore(event_path))
            self.assertIs(database.claim(run_id), StoreOutcome.APPLIED)
            delivery = EventDelivery(database, run_id)
            indexer.start()
            cleanup.callback(indexer.shutdown)
            for camera in CAMERAS:
                launch(camera, 1, cleanup)
            self.wait(lambda: all(len(source.references) >= 15 for source in publishers.values()), "marked publishers")
            stop = Event()
            with patch.object(subprocess, "Popen", track), ThreadPoolExecutor(2) as pool:
                jobs = []
                try:
                    for camera in CAMERAS:
                        jobs.append(pool.submit(ingest.supervise_camera, faults.FFMPEG,
                                                Camera(camera, self.url("recorder", camera)), stop, store=store))
                        reader = DetectorReader(faults.FFMPEG, self.url(camera, camera), slots[camera],
                                                verify=verify, on_admit=admitted)
                        readers[camera] = reader
                        reader.start()
                        cleanup.callback(reader.close)
                        hosts[camera].start()
                        cleanup.callback(hosts[camera].close)
                    await_collect(lambda: closed(first) and closed(second), "first two closed events", 65)
                    generations = {camera: contexts[camera].reader_generation for camera in CAMERAS}
                    publishers[second].close(abrupt=True)
                    self.wait(lambda: slots[second].snapshot()[0] is not InputState.CURRENT, "old publisher invalidation")
                    launch(second, 2, cleanup)
                    await_collect(lambda: len(closed(second)) == 2, "closed event from reconnected publisher", 28)
                    self.assertEqual(contexts[first].reader_generation, generations[first])
                    self.assertGreater(contexts[second].reader_generation, generations[second])
                    await_collect(lambda: all(len(self.archived(index, camera)) >= 2 for camera in CAMERAS)
                                  and len({r.segment_id.session_id for r in self.archived(index, second)}) >= 2,
                                  "finalized cross-boundary and recovered-session recordings", 45)
                    self.assertEqual([len(closed(camera)) for camera in CAMERAS], [1, 2])
                    self.assertTrue(all(item.reason is ClosureReason.CLEARED for camera in CAMERAS for item in closed(camera)))
                    self.assertEqual(len(events), 6)
                    self.verify_associations(archive, event_path, run_id, events, bridges, emitted, index,
                                             readers, hosts, children, lock, sequential=sequential)
                finally:
                    stop.set()
                for job in jobs:
                    job.result(timeout=15)
        self.assertTrue(all(reader.snapshot()[0] is None for reader in readers.values()))
        self.assertTrue(all(child.poll() is not None for group in children.values() for child in group))
        self.assertTrue(all(source.process.poll() is not None for source in publishers.values()))

    def verify_associations(self, archive, event_path, run_id, events, bridges, emitted, index,
                            readers, hosts, children, lock, *, sequential):
        catalog = RecordingCatalog(archive, camera_ids=CAMERAS)
        records = []
        for camera in CAMERAS:
            page = catalog.list_recordings(camera, page=PageRequest(limit=MAX_SEGMENTS))
            self.assertIsNone(page.next_cursor)
            records.extend(item.identity for item in page.items)
        self.assertLessEqual(len(records), MAX_SEGMENTS)
        reader_before = {camera: readers[camera].slot.snapshot()[3]["admitted"] for camera in CAMERAS}
        completed_before = {camera: host.telemetry()[0]["completed"] for camera, host in hosts.items()}
        meter = detector.Resources()
        def sample():
            with lock:
                recorder_pids = [group[-1].pid for group in children.values()]
            meter.sample({"python_fixture": [os.getpid()], "recorders": recorder_pids,
                          "detectors": [reader.snapshot()[0] for reader in readers.values()]})

        start = monotonic()
        sample()
        grant = object()
        operations = []
        def authorize(context, identity, action):
            operations.append((identity, action))
            return AuthorizationDecision.ALLOW if context is grant else AuthorizationDecision.DENY

        access = RecordingMediaAccess(catalog, authorize=authorize)
        oracle = {}
        recordings = []
        covered = {}
        inspections_ns = []
        for identity in records:
            started = perf_counter_ns()
            with access.open_recording(identity, grant) as opened:
                frames = inspect(None, deadline=start + 55, opened=opened)
                digest, _ = inspected_media_digest(opened, deadline=start + 55)
            inspections_ns.append(perf_counter_ns() - started)
            recordings.append(RecordingReference(identity, frames, f"fixture-decode-{len(recordings)}", digest))
            for frame in frames:
                self.assertEqual(frame.source.scope.camera, identity.camera_id)
                self.assertIn(frame.source.scope, emitted)
                self.assertLess(frame.source.sequence, len(emitted[frame.source.scope]))
                self.assertNotIn(frame.source, oracle)
                oracle[frame.source] = identity, frame.presentation
                covered.setdefault(frame.source.scope, []).append(frame.source.sequence)
            sample()
        inspection_seconds = monotonic() - start
        inspection_resources = meter.report(inspection_seconds)
        admissions_during_inspection = {
            camera: readers[camera].slot.snapshot()[3]["admitted"] - reader_before[camera] for camera in CAMERAS
        }
        coverage = []
        for scope, numbers in covered.items():
            numbers.sort()
            # All inspected finalized prefixes are unique, and the producer never repeats a source marker.
            # Certify only the contiguous subranges actually covered by those prefixes.
            first = prior = numbers[0]
            for number in numbers[1:]:
                if number != prior + 1:
                    coverage.append(Coverage(scope, first, prior))
                    first = number
                prior = number
            coverage.append(Coverage(scope, first, prior))
        with lock:
            refs = References(tuple(bridges), tuple(recordings), tuple(coverage))
        self.assertTrue(refs._bounded())

        def snapshot(path, table, columns, limit):
            with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
                return db.execute(f"SELECT {columns} FROM {table} ORDER BY 1,2,3 LIMIT ?", (limit,)).fetchall()

        event_bytes = event_path.read_bytes()
        catalog_before = snapshot(index.database_path, "recordings", "*", MAX_SEGMENTS + 1)
        rows = []
        latencies = []
        for event in (item for item in events if item.reason is not None):
            started = perf_counter_ns()
            read = read_committed_event(event_path, event.event_id)
            association = associate_event(read, refs, catalog)
            latencies.append(perf_counter_ns() - started)
            self.assertEqual(read.event.run_id, run_id)
            self.assertEqual(association.event_status.value, "closed")
            self.assertEqual(len(association.anchors), 3)
            for item in association.anchors:
                self.assertEqual(item.status, AssociationStatus.POSITION_VERIFIED)
                independent, pts = oracle[item.detector.source]
                self.assertEqual(item.segment, independent)
                self.assertEqual(item.presentation, pts)
                self.assertEqual(Fraction(item.segment_offset_us, 1_000_000) + pts.origin_pts * pts.time_base,
                                 pts.pts * pts.time_base)
                self.assertIsNone(item.session_offset_us)
                self.assertIsNone(item.evidence.source_pts)
                self.assertTrue(item.segment.camera_id == event.context.camera == item.detector.source.scope.camera)
            a, b, c = association.anchors
            self.assertEqual(a.segment, b.segment)
            if event.context.camera == CAMERAS[0]:
                self.assertEqual(a.segment.session_id, c.segment.session_id)
                self.assertEqual(c.segment.segment_seq, a.segment.segment_seq + 1)
            else:
                self.assertEqual(a.segment, c.segment)
            rows.append((event, association))
        self.assertEqual(len(rows), 3)
        second_rows = [result for event, result in rows if event.context.camera == CAMERAS[1]]
        old, new = [item.anchors[0] for item in second_rows]
        self.assertEqual((old.detector.source.scope.publisher_generation, new.detector.source.scope.publisher_generation), (1, 2))
        self.assertNotEqual(old.segment.session_id, new.segment.session_id)
        self.assertLess(old.context.reader_generation, new.context.reader_generation)

        read = read_committed_event(event_path, old.event_id)
        # The missing-bridge case needs an empty observation key, including any
        # coincident observation from the other concurrently sampled camera.
        without = tuple(item for item in refs.detector
                        if (item.sequence, item.observed_ns) != (old.detector.sequence, old.detector.observed_ns))
        cases = (
            (replace(refs, detector=without), AssociationStatus.MISSING_BRIDGE),
            (replace(refs, detector=without + (replace(old.detector, context=new.context),)),
             AssociationStatus.WRONG_CONTEXT),
            (replace(refs, detector=without + (replace(old.detector, context=replace(old.context, camera=CAMERAS[0])),)),
             AssociationStatus.WRONG_CAMERA),
            (replace(refs, detector=refs.detector + (old.detector,)), AssociationStatus.AMBIGUOUS_SOURCE),
            (replace(refs, recordings=refs.recordings + (RecordingReference(
                new.segment, (RecordedFrame(old.detector.source, None),), "ambiguous"),)),
             AssociationStatus.MULTIPLE_SEGMENTS),
            (replace(refs, coverage=()), AssociationStatus.INSUFFICIENT_COVERAGE),
        )
        for supplied, expected in cases:
            unresolved = associate_event(read, supplied, catalog).anchors[0]
            self.assertEqual(unresolved.status, expected)
            self.assertIsNone(unresolved.segment_offset_us)
        self.assertEqual(event_path.read_bytes(), event_bytes)
        self.assertEqual(snapshot(index.database_path, "recordings", "*", MAX_SEGMENTS + 1), catalog_before)
        if sequential:
            event, association = next(row for row in rows if row[0].context.camera == CAMERAS[0])
            read = read_committed_event(event_path, event.event_id)
            plan_results = {"sequential_playback": self.verify_sequential_playback(
                read, association, refs, access, grant, index, readers, hosts, children, lock)}
        else:
            plan_results = self.verify_retrieval(event_path, refs, rows, oracle, access, grant, operations, index, readers,
                                                 hosts, children, lock)
        self.assertEqual(event_path.read_bytes(), event_bytes)
        current_rows = snapshot(index.database_path, "recordings", "*", 32)
        self.assertTrue(all(row in current_rows for row in catalog_before))
        for path in (index.database_path, event_path):
            with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
                self.assertEqual(db.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
                self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
        for camera in CAMERAS:
            self.assertGreater(readers[camera].slot.snapshot()[3]["admitted"], reader_before[camera])
            self.assertGreater(hosts[camera].telemetry()[0]["completed"], completed_before[camera])
        self.assertEqual(len(children[CAMERAS[0]]), 1)
        self.assertTrue(all(group[-1].poll() is None for group in children.values()))
        token = token_urlsafe(24)
        with historical.running_server(catalog, DevelopmentGrant(frozenset(CAMERAS)), token) as server:
            headers = historical.sign_in(server, token) | {"Range": "bytes=0-7"}
            for camera in CAMERAS:
                identity = next(item for item in records if item.camera_id == camera)
                path = historical.media_path(identity)
                self.assertEqual(historical.request(server, "GET", path)[0], 401)
                status, _, content = historical.request(server, "GET", path, headers)
                self.assertEqual((status, content[4:8]), (206, b"ftyp"))
        expected_prefix = set(records)
        for camera in CAMERAS:
            self.wait(lambda: any(row.segment_id not in expected_prefix for row in self.archived(index, camera)),
                      "continued publication after association", 40)
        for identity in records:
            indexed = next(row for row in self.archived(index, identity.camera_id) if row.segment_id == identity)
            self.verify_export(archive, indexed)
        print(json.dumps({"resolved_anchors": 9, "unresolved_cases": [status.value for _, status in cases],
                          "association_ms": distribution(latencies), "inspection_ms": distribution(inspections_ns),
                          "recordings": len(records), "recorded_frames": len(oracle), "detector_references": len(refs.detector),
                          "coverage_ranges": len(coverage), "inspection_seconds": inspection_seconds,
                          "inspection_resources": inspection_resources,
                          "max_raw_inspection_bytes": (MAX_FRAMES_PER_SEGMENT + 1) * STRIPE,
                          "fresh_admissions_during_inspection": admissions_during_inspection,
                          "retrieval": plan_results,
                          "anchors": [[item.context.camera, item.context.reader_generation, item.anchor.value,
                                       item.detector.source.scope.publisher_generation, item.detector.source.sequence,
                                       item.segment.session_id, item.segment.segment_seq, item.presentation.pts,
                                       str(item.presentation.time_base), item.presentation.origin_pts, item.segment_offset_us]
                                      for _, result in rows for item in result.anchors],
                          "historical": [401, 206]}), flush=True)

    def verify_retrieval(self, event_path, refs, rows, oracle, access, grant, operations, index, readers,
                         hosts, children, lock):
        operations.clear()
        latencies, expected_plans = [], []
        access_counts = []
        consumption_latencies, digest_latencies, boundary_latencies = [], [], []
        consumed_spans = 0
        managed_opens = []
        original = access.open_recording
        rendered = []
        render_selections = []
        render_handles = []
        event_grant = object()
        process = detector.psutil.Process(os.getpid())

        def track(identity, context):
            opened = original(identity, context)
            managed_opens.append(opened)
            return opened

        consumer_access = SimpleNamespace(open_recording=track)

        def track_render(identity, context):
            handle = original(identity, context)
            render_handles.append(handle)
            return handle

        render_access = SimpleNamespace(open_recording=track_render, _authorize_read=access._authorize_read)
        executables = {"ffprobe": faults.FFPROBE, "ffmpeg": faults.FFMPEG}

        def render_one(plan, span, *, wait_until_delivery=None):
            event_id = plan.window.event_id
            allowed = 0
            publication_error = None

            def event_policy(context, requested, action):
                nonlocal allowed, publication_error
                if (context, requested, action) != (event_grant, event_id, "render_event_footage"):
                    return AuthorizationDecision.DENY
                allowed += 1
                if allowed == 2 and wait_until_delivery is not None:
                    try:
                        wait_until_delivery(None)
                    except AssertionError as error:
                        publication_error = error
                        return AuthorizationDecision.DENY
                return AuthorizationDecision.ALLOW

            rss_before = process.memory_info().rss
            cpu_before = process_time_ns()
            start = perf_counter_ns()
            before = len(render_handles)
            result = render_event_span(event_id, plan, span, render_access, grant, event_policy, event_grant,
                                       **executables)
            elapsed = perf_counter_ns() - start
            cpu = process_time_ns() - cpu_before
            if publication_error is not None:
                raise publication_error
            self.assertEqual(result.status, RenderStatus.RENDERED, result)
            self.assertEqual(allowed, 2)
            self.assertEqual(len(render_handles), before + 1)
            with self.assertRaises(MediaHandleClosed):
                _ = render_handles[-1].descriptor
            artifact = result.artifact
            self.assertEqual((artifact.width, artifact.height), (1920, 1080))
            self.assertEqual(artifact.frame_count, span.last_sequence - span.first_sequence + 1)
            self.assertEqual(artifact.duration_us, span.end_us - span.start_us)
            self.assertEqual(artifact.evidence.gaps, plan.gaps)
            first, last = artifact.evidence.first, artifact.evidence.last
            self.assertEqual(oracle[first.source], (span.identity, first.presentation))
            self.assertEqual(oracle[last.source], (span.identity, last.presentation))
            measure = artifact.measurements
            return {"camera": span.identity.camera_id, "segment": span.identity.segment_seq,
                    "first_sequence": span.first_sequence, "last_sequence": span.last_sequence,
                    "frames": artifact.frame_count, "duration_us": artifact.duration_us, "bytes": len(artifact.data),
                    "total_ms": elapsed / 1_000_000, "source_ms": measure.source_verification_ns / 1_000_000,
                    "encode_ms": measure.encoding_ns / 1_000_000, "verify_ms": measure.output_verification_ns / 1_000_000,
                    "parent_cpu_ms": cpu / 1_000_000, "parent_rss_before": rss_before,
                    "parent_rss_after": process.memory_info().rss}
        for event, association in rows:
            read = read_committed_event(event_path, event.event_id)
            started = perf_counter_ns()
            before = len(operations)
            plan = plan_event_retrieval(read, association, refs, access, grant,
                                        ffprobe=faults.FFPROBE, ffmpeg=faults.FFMPEG)
            latencies.append(perf_counter_ns() - started)
            access_counts.append(len(operations) - before)
            first, last = (anchor.detector.source for anchor in (association.anchors[0], association.anchors[-1]))
            independently_grouped = {}
            for sequence in range(first.sequence, last.sequence + 1):
                identity, stamp = oracle[SourceFrame(first.scope, sequence)]
                independently_grouped.setdefault(identity, []).append((sequence, stamp))
            expected = []
            for identity, seen in independently_grouped.items():
                left, start = seen[0]
                right, end = seen[-1]
                self.assertEqual(sum(stamp.duration_pts for _, stamp in seen), end.pts + end.duration_pts - start.pts)
                expected.append((identity, left, right, (start.pts - start.origin_pts) * start.time_base * 1_000_000,
                                 (end.pts + end.duration_pts - end.origin_pts) * end.time_base * 1_000_000))
            self.assertEqual(plan.status, PlanStatus.SUPPORTED, plan)
            self.assertEqual([(span.identity, span.first_sequence, span.last_sequence, span.start_us, span.end_us)
                              for span in plan.spans], expected)
            self.assertEqual(access_counts[-1], len(expected))
            expected_plans.append([[identity.camera_id, identity.segment_seq, left, right, int(start), int(end)]
                                   for identity, left, right, start, end in expected])
            for span in plan.spans:
                delivered = []
                started = perf_counter_ns()
                result = consume_event_span(plan, span, consumer_access, grant, delivered.append, **executables)
                consumption_latencies.append(perf_counter_ns() - started)
                self.assertEqual(result.status, ConsumptionStatus.CONSUMED, result)
                self.assertEqual(delivered, [result.evidence])
                self.assertIs(result.evidence.span, span)
                for frame, sequence in ((result.evidence.first, span.first_sequence),
                                        (result.evidence.last, span.last_sequence)):
                    self.assertEqual(oracle[SourceFrame(first.scope, sequence)], (span.identity, frame.presentation))
                    self.assertRegex(frame.decoded_sha256, r"^[a-f0-9]{64}$")
                self.assertEqual(result.evidence.gaps, ())
                digest_latencies.append(result.digest_ns)
                boundary_latencies.append(result.boundary_ns)
                self.assertEqual(len(managed_opens), consumed_spans + 1)
                with self.assertRaises(MediaHandleClosed):
                    _ = managed_opens[-1].descriptor
                consumed_spans += 1
            if len(plan.spans) == 2 or not any(span.identity.camera_id == CAMERAS[1]
                                               for _, _, span in render_selections):
                render_selections.append((read, association, plan.spans[-1]))
        self.assertEqual(sorted(len(spans) for spans in expected_plans), [1, 1, 2])

        event, association = next(pair for pair in rows if pair[0].context.camera == CAMERAS[1])
        read = read_committed_event(event_path, event.event_id)
        interior = association.anchors[1].detector.source.sequence + 1
        scope = association.anchors[1].detector.source.scope
        source = SourceFrame(scope, interior)
        shortened = replace(refs, recordings=tuple(replace(row, frames=tuple(frame for frame in row.frames
                                                                            if frame.source != source))
                                                      for row in refs.recordings))
        before = len(operations)
        partial = plan_event_retrieval(read, association, shortened, access, grant,
                                       ffprobe=faults.FFPROBE, ffmpeg=faults.FFMPEG)
        partial_count = len(operations) - before
        self.assertEqual((partial.status, len(partial.spans), partial_count), (PlanStatus.PARTIAL, 2, 1))
        self.assertEqual([(gap.reason, gap.first_sequence, gap.last_sequence) for gap in partial.gaps],
                         [(GapReason.MISSING_SOURCE, interior, interior)])
        gathered = []
        one_span = consume_event_span(partial, partial.spans[0], consumer_access, grant, gathered.append, **executables)
        self.assertEqual(one_span.status, ConsumptionStatus.CONSUMED)
        self.assertEqual(gathered[0].gaps, partial.gaps)
        self.assertEqual(consume_event_span(partial, partial.gaps[0], consumer_access, grant, gathered.append),
                         Consumption(ConsumptionStatus.GAP, gap=partial.gaps[0]))
        self.assertEqual(len(gathered), 1)
        before_denied = len(managed_opens)
        with patch.object(access, "_authorize", return_value=AuthorizationDecision.DENY):
            revoked = consume_event_span(partial, partial.spans[0], consumer_access, grant, gathered.append)
        self.assertEqual(revoked, Consumption(ConsumptionStatus.AUTHORIZATION_DENIED))
        self.assertEqual(len(managed_opens), before_denied)
        ticks = [0]
        expiring = plan_event_retrieval(read, association, refs, access, grant, clock_ns=lambda: ticks[0], **executables)
        ticks[0] = PLAN_VALIDITY_NS
        stale = consume_event_span(expiring, expiring.spans[0], consumer_access, grant, gathered.append)
        self.assertEqual(stale, Consumption(ConsumptionStatus.EXPIRED))
        self.assertEqual(len(managed_opens), before_denied)
        denied = plan_event_retrieval(read, association, refs, access, object())
        self.assertEqual(denied.status, PlanStatus.AUTHORIZATION_DENIED)
        self.assertEqual((denied.window, denied.anchors, denied.spans, denied.gaps), (None, (), (), ()))

        # Exercise index publication during a deliberately held authorized plan handle.
        # This synchronization trial is separate from the three latency samples.
        def approaching_rollovers():
            now = time_ns() // 1000
            ages = [now - max(row.file.published_utc_us for row in self.archived(index, camera)) for camera in CAMERAS]
            # Schedule the held trial using the disposable recorders' 30 s cadence.
            # Actual publication and indexing still have to advance during delivery.
            return all(11_000_000 <= age <= 26_000_000 for age in ages)

        self.wait(approaching_rollovers, "both disposable recorders approaching the next rollover", 38)
        held_partial = plan_event_retrieval(read, association, shortened, access, grant, **executables)
        self.assertEqual(held_partial.status, PlanStatus.PARTIAL)
        baseline = {camera: len(self.archived(index, camera)) for camera in CAMERAS}
        admissions = {camera: readers[camera].slot.snapshot()[3]["admitted"] for camera in CAMERAS}
        held = []
        held_render = []
        blocked_results = []
        clip_trials = []
        started = monotonic()

        def wait_for_publications(_):
            self.wait(lambda: all(len(self.archived(index, camera)) > baseline[camera] for camera in CAMERAS),
                      "both cameras publishing and indexing during verified span consumption", 22)

        @contextmanager
        def hold(identity, context):
            with original(identity, context) as opened:
                held.append(opened)
                if os.environ.get("LAVN_RUN_EVENT_CLIP") == "1":
                    clip_access = SimpleNamespace(open_recording=original, _authorize_read=access._authorize_read,
                                                  _catalog=access._catalog)
                    clip_trials.append(self.verify_logical_clip(render_selections, refs, clip_access, grant,
                                                                wait_for_publications, readers, hosts, index,
                                                                children, lock))
                held_render.append(render_one(held_partial, held_partial.spans[0], wait_until_delivery=wait_for_publications))
                blocked_results.append(consume_event_span(held_partial, held_partial.spans[0], consumer_access, grant,
                                                          wait_for_publications, **executables))
                yield opened

        with patch.object(access, "open_recording", side_effect=hold):
            during = plan_event_retrieval(read, association, refs, access, grant,
                                          ffprobe=faults.FFPROBE, ffmpeg=faults.FFMPEG)
        self.assertEqual(during.status, PlanStatus.SUPPORTED, during)
        self.assertEqual([result.status for result in blocked_results], [ConsumptionStatus.CONSUMED], blocked_results)
        self.assertEqual(len(held), 1)
        with self.assertRaises(MediaHandleClosed):
            _ = held[0].descriptor
        indexed = {camera: len(self.archived(index, camera)) - baseline[camera] for camera in CAMERAS}
        advanced = {camera: readers[camera].slot.snapshot()[3]["admitted"] - admissions[camera] for camera in CAMERAS}
        held_seconds = round(monotonic() - started, 3)
        self.assertTrue(all(value > 0 for value in advanced.values()))
        for opened in managed_opens:
            with self.assertRaises(MediaHandleClosed):
                _ = opened.descriptor
        denied_render = render_event_span(read.event.confirmation.event_id, partial, partial.spans[0], render_access,
                                          grant, lambda *_: AuthorizationDecision.DENY, event_grant, **executables)
        self.assertEqual(denied_render, Rendering(RenderStatus.AUTHORIZATION_DENIED))
        # Keep timed encoding work out of the rollover synchronization trial.
        # Issue each plan again so these measurements use normal plan freshness.
        for read, association, selected in render_selections:
            fresh = plan_event_retrieval(read, association, refs, access, grant, **executables)
            span = next(span for span in fresh.spans if span == selected)
            rendered.append(render_one(fresh, span))
        self.assertEqual(sorted((row["camera"], row["segment"]) for row in rendered),
                         [(CAMERAS[0], 1), (CAMERAS[1], 0)])
        playback = None
        if os.environ.get("LAVN_RUN_EVENT_BROWSER") == "1":
            self.wait(approaching_rollovers, "browser experiment approaching two recorder rollovers", 38)
            playback = self.verify_browser_playback(render_selections, refs, access, grant, index, readers, hosts,
                                                    children, lock)
        return {"planning_ms": distribution(latencies), "managed_opens_and_catalog_lookups": access_counts,
                "spans": expected_plans, "missing_source_sequence": interior,
                "partial_spans": len(partial.spans), "denied": denied.status.value,
                "held_plan_seconds": held_seconds,
                "indexed_during_held_plan": indexed, "admitted_during_held_plan": advanced,
                "browser_playback": playback,
                "logical_clip": clip_trials[0] if clip_trials else None,
                "rendering": {"normal": rendered, "held": held_render, "denied": denied_render.status.value,
                              "closed_source_handles": len(render_handles)},
                "consumption": {"spans": consumed_spans, "latency_ms": distribution(consumption_latencies),
                                "digest_ms": distribution(digest_latencies), "boundaries_ms": distribution(boundary_latencies),
                                "managed_opens_and_closes": len(managed_opens), "revoked": revoked.status.value,
                                "stale": stale.status.value, "gap": partial.gaps[0].reason.value}}

    def verify_sequential_playback(self, read, association, refs, access, grant, index, readers, hosts, children, lock):
        import event_sequence_fixture as sequence
        from experiments import event_clips as clips

        self.assertTrue(sequence.browser.BROWSER_AVAILABLE, "set LAVN_TEST_BROWSER for the isolated browser opt-in")
        source = association.anchors[0].detector.source
        event_id = read.event.confirmation.event_id
        allowed = Event()
        allowed.set()

        def event_policy(_context, requested, action):
            return (AuthorizationDecision.ALLOW if allowed.is_set() and requested == event_id and action in
                    ("read_event_clip", "render_event_footage", "play_event_artifact") else AuthorizationDecision.DENY)

        # Bound the 1080p sample on both sides of the independently inspected cut.
        # Excluded fixture evidence outside the pair remains explicit in the logical clip.
        first, second = sorted((record for record in refs.recordings if record.identity.camera_id == CAMERAS[0]),
                               key=lambda record: record.identity.segment_seq)[:2]
        cut = second.frames[0].source.sequence
        self.assertEqual(first.frames[-1].source.sequence + 1, cut)
        omitted = (SourceFrame(source.scope, cut - 61), SourceFrame(source.scope, cut + 80))
        limited = replace(refs, recordings=tuple(replace(record, frames=tuple(
            frame for frame in record.frames if frame.source not in omitted)) for record in refs.recordings))
        started = perf_counter_ns()
        clip = clips.plan_clip(event_id, read, association, limited, access._catalog, access, grant, event_policy, grant)
        plan_ms = (perf_counter_ns() - started) / 1e6
        self.assertEqual(clip.status, clips.ClipStatus.PARTIAL, clip)
        left = next(unit for unit in clip.units if unit.span.last_sequence == cut - 1)
        right = next(unit for unit in clip.units if unit.span.first_sequence == cut)
        self.assertEqual((left.span.first_sequence, right.span.last_sequence), (cut - 60, cut + 79))
        self.assertEqual(left.end_us, right.start_us)

        def indexes():
            return {camera: self.archived(index, camera) for camera in CAMERAS}

        def recorder_pids():
            with lock:
                return {camera: group[-1].pid for camera, group in children.items()}

        def approaching_publication():
            now = time_ns() // 1000
            return any(22_000_000 <= now - max(row.file.published_utc_us for row in rows) <= 27_000_000
                       for rows in indexes().values())

        original_indexes = indexes()
        original_pids = recorder_pids()
        self.wait(approaching_publication, "a disposable recorder approaching its next publication", 36)
        delivery_indexes = indexes()
        admissions = {cam: readers[cam].slot.snapshot()[3]["admitted"] for cam in CAMERAS}
        inference = {cam: hosts[cam].telemetry()[0]["completed"] for cam in CAMERAS}
        process = detector.psutil.Process(os.getpid())
        baseline_children = {child.pid for child in process.children()}
        stop_sampling = Event()
        memory = {"parent_rss_bytes": 0, "new_native_rss_bytes": 0, "simultaneous_new_native": 0}
        native_pids = set()
        handles = []

        def sample():
            while not stop_sampling.is_set():
                rss = count = 0
                for child in process.children():
                    try:
                        if (child.pid not in baseline_children and child.name().lower().startswith(("ffmpeg", "ffprobe"))):
                            native_pids.add(child.pid)
                            rss += child.memory_info().rss
                            count += 1
                    except detector.psutil.Error:
                        continue
                memory["new_native_rss_bytes"] = max(memory["new_native_rss_bytes"], rss)
                memory["simultaneous_new_native"] = max(memory["simultaneous_new_native"], count)
                memory["parent_rss_bytes"] = max(memory["parent_rss_bytes"], process.memory_info().rss)
                stop_sampling.wait(0.05)

        def revoke():
            self.assertTrue(server.sequence.active.artifact.fresh())
            headers = historical.sign_in(server, token) | {"Range": "bytes=0-7"}
            for unit in (left, right):
                route = historical.media_path(unit.span.identity)
                self.assertEqual(historical.request(server, "GET", route)[0], 401)
                status, _, data = historical.request(server, "GET", route, headers)
                self.assertEqual((status, data[4:8]), (206, b"ftyp"))
            allowed.clear()

        grant = DevelopmentGrant(recordings=frozenset({left.span.identity, right.span.identity}))
        with sequence.presentation(access._catalog, grant, event_id, clip, left, right, event_policy,
                                   ffmpeg=faults.FFMPEG, ffprobe=faults.FFPROBE) as (server, token):
            managed_open = server.media.open_recording

            def observe_handle(*args):
                for prior in handles:
                    with self.assertRaises(MediaHandleClosed):
                        _ = prior.descriptor
                handles.append(managed_open(*args))
                return handles[-1]

            sampler = Thread(target=sample)
            sampler.start()
            try:
                with patch.object(server.media, "open_recording", side_effect=observe_handle):
                    report = sequence.observe_chromium(server, token, source.scope, revoke)
            finally:
                stop_sampling.set()
                sampler.join()
        self.assertIsNone(server.sequence.active)
        self.assertEqual(len(handles), 6)
        for handle in handles:
            with self.assertRaises(MediaHandleClosed):
                _ = handle.descriptor
        self.assertEqual([row["frames"] for row in server.sequence.measurements], [60, 80])
        after = indexes()
        delivery_publications = {cam: len(after[cam]) - len(delivery_indexes[cam]) for cam in CAMERAS}
        self.assertTrue(any(count > 0 for count in delivery_publications.values()), delivery_publications)
        admissions = {cam: readers[cam].slot.snapshot()[3]["admitted"] - admissions[cam] for cam in CAMERAS}
        inference = {cam: hosts[cam].telemetry()[0]["completed"] - inference[cam] for cam in CAMERAS}
        self.assertTrue(all(count > 0 for counters in (admissions, inference) for count in counters.values()))
        self.wait(lambda: all(len(indexes()[cam]) > len(original_indexes[cam]) for cam in CAMERAS),
                  "both recorders continuing to publish across sequential delivery", 30)
        self.assertEqual(recorder_pids(), original_pids)
        self.assertTrue(all(group[-1].poll() is None for group in children.values()))
        final_indexes = indexes()
        indexed = {cam: len(final_indexes[cam]) - len(original_indexes[cam]) for cam in CAMERAS}
        self.assertTrue(native_pids)
        self.assertFalse(native_pids & {child.pid for child in process.children()})
        return report | {"source_cut": cut, "plan_ms": plan_ms, "catalog_lookups": clip.catalog_lookups,
                         "requested_us": clip.request.duration_us, "verified_us": clip.verified_us,
                         "managed_opens": len(handles), "units": server.sequence.measurements, "admissions": admissions,
                         "inference": inference, "indexed_during": delivery_publications, "indexed_across": indexed,
                         "memory": memory,
                         "native_pids_sampled": len(native_pids), "historical": [401, 206]}

    def verify_logical_clip(self, selections, refs, access, grant, wait_for_publications, readers, hosts, index,
                            children, lock):
        import experiments.event_clips as clips

        read, association, _ = next(row for row in selections if row[2].identity.camera_id == CAMERAS[0])
        event_id = read.event.confirmation.event_id
        event_grant = object()
        executables = {"ffprobe": faults.FFPROBE, "ffmpeg": faults.FFMPEG}

        def authorize(context, requested, action):
            return AuthorizationDecision.ALLOW if (context, requested, action) == (
                event_grant, event_id, "read_event_clip",
            ) else AuthorizationDecision.DENY

        def recorders():
            with lock:
                return {camera: group[-1].pid for camera, group in children.items()}

        pids = recorders()
        indexed = {cam: len(self.archived(index, cam)) for cam in CAMERAS}
        admitted = {cam: readers[cam].slot.snapshot()[3]["admitted"] for cam in CAMERAS}
        completed = {cam: hosts[cam].telemetry()[0]["completed"] for cam in CAMERAS}
        process = detector.psutil.Process(os.getpid())
        rss_before = process.memory_info().rss
        started = perf_counter_ns()
        clip = clips.plan_clip(event_id, read, association, refs, access._catalog, access, grant, authorize, event_grant)
        plan_ms = (perf_counter_ns() - started) / 1e6
        rss_after = process.memory_info().rss
        self.assertEqual(clip.status, clips.ClipStatus.PARTIAL, clip)
        self.assertEqual(clip.request.duration_us, 120_000_000)
        self.assertEqual(clip.request.anchor.sequence, 500)
        self.assertTrue(any(gap.reason is clips.MissingPosition.FUTURE for gap in clip.gaps))
        adjacent = next((left, right) for left, right in zip(clip.units, clip.units[1:])
                        if left.span.identity != right.span.identity and left.span.last_sequence + 1 == right.span.first_sequence)
        resolved_times, digest_sizes, evidence = [], [], []
        left_record, right_record = (next(record for record in refs.recordings if record.identity == unit.span.identity)
                                     for unit in adjacent)
        self.assertEqual((adjacent[0].span.last_sequence, adjacent[1].span.first_sequence),
                         (left_record.frames[-1].source.sequence, right_record.frames[0].source.sequence))
        for number, unit in enumerate(adjacent):
            started = perf_counter_ns()
            resolved = clips.resolve_clip_unit(event_id, clip, unit, access, grant, authorize, event_grant, **executables)
            resolved_times.append(round((perf_counter_ns() - started) / 1e6, 3))
            self.assertEqual(resolved.status, clips.UnitStatus.READY, resolved)
            digest_sizes.append(resolved.digest_bytes)

            def sink(item):
                if number == 1:
                    wait_for_publications(item)
                evidence.append([item.first.source.sequence, item.last.source.sequence])

            result = clips.consume_clip_unit(event_id, resolved, access, grant, authorize, event_grant, sink, **executables)
            self.assertEqual(result.status, ConsumptionStatus.CONSUMED, result)
        self.assertEqual(recorders(), pids)
        self.assertTrue(all(group[-1].poll() is None for group in children.values()))
        fresh = {cam: readers[cam].slot.snapshot()[3]["admitted"] - admitted[cam] for cam in CAMERAS}
        inference = {cam: hosts[cam].telemetry()[0]["completed"] - completed[cam] for cam in CAMERAS}
        publications = {cam: len(self.archived(index, cam)) - indexed[cam] for cam in CAMERAS}
        self.assertTrue(all(value > 0 for group in (fresh, inference, publications) for value in group.values()))
        return {"requested_us": clip.request.duration_us, "verified_us": clip.verified_us,
                "units": len(clip.units), "gaps": len(clip.gaps), "lookups": clip.catalog_lookups,
                "plan_ms": round(plan_ms, 3), "plan_parent_rss_before": rss_before, "plan_parent_rss_after": rss_after,
                "unit_resolution_ms": resolved_times, "unit_digest_bytes_per_open": digest_sizes,
                "consumed_units": evidence, "admissions": fresh, "inference": inference, "indexed": publications}

    def verify_browser_playback(self, selections, refs, access, grant, index, readers, hosts, children, lock):
        import event_browser_fixture as browser

        self.assertTrue(browser.BROWSER_AVAILABLE, "set LAVN_TEST_BROWSER for the isolated browser opt-in")
        read, association, chosen = next(row for row in selections if row[2].identity.camera_id == CAMERAS[1])
        source = association.anchors[0].detector.source
        omitted = source.sequence + 70
        limited = replace(refs, recordings=tuple(replace(row, frames=tuple(frame for frame in row.frames
                                                if frame.source != SourceFrame(source.scope, omitted)))
                                                for row in refs.recordings))
        event_id = read.event.confirmation.event_id
        event_grant = object()
        executables = {"ffprobe": faults.FFPROBE, "ffmpeg": faults.FFMPEG}
        allowed = Event()
        allowed.set()

        def event_policy(context, requested, action):
            controlled_render = context is event_grant and action == "render_event_footage"
            authenticated_delivery = action == "play_event_artifact"
            return AuthorizationDecision.ALLOW if (allowed.is_set() and requested == event_id
                and (controlled_render or authenticated_delivery)) else AuthorizationDecision.DENY

        def indexes():
            return {camera: len(self.archived(index, camera)) for camera in CAMERAS}

        def pids():
            with lock:
                return {camera: group[-1].pid for camera, group in children.items()}

        original_counts = indexes()
        original_pids = pids()
        plan = plan_event_retrieval(read, association, limited, access, grant, **executables)
        self.assertEqual(plan.status, PlanStatus.PARTIAL)
        span = plan.spans[0]
        self.assertEqual((span.identity, span.first_sequence, span.last_sequence),
                         (chosen.identity, source.sequence, omitted - 1))
        artifact = browser.prepare(event_id, plan, span, access, grant, event_policy, event_grant, **executables)
        admitted = {camera: readers[camera].slot.snapshot()[3]["admitted"] for camera in CAMERAS}
        completed = {camera: hosts[camera].telemetry()[0]["completed"] for camera in CAMERAS}
        delivery_counts = indexes()

        def revoke():
            def published_during_delivery():
                current = indexes()
                return any(current[cam] > delivery_counts[cam] for cam in CAMERAS)

            wait = min(8, max(0, artifact.lifetime - monotonic() - 1.5))
            self.wait(published_during_delivery, "an indexed publication during authorized artifact delivery", wait)
            self.assertTrue(artifact.fresh(), "revocation must precede artifact expiry")
            allowed.clear()

        with browser.presentation(access._catalog, DevelopmentGrant(recordings=frozenset({span.identity})),
                                  artifact, event_policy) as (server, token):
            report = browser.observe_chromium(server, token, artifact, revoke, wait_for_host=True)
            headers = historical.sign_in(server, token) | {"Range": "bytes=0-7"}
            status, _, data = historical.request(server, "GET", historical.media_path(span.identity), headers)
            self.assertEqual((status, data[4:8]), (206, b"ftyp"))
        self.assertIsNone(server.artifact)
        advanced = indexes()
        during = {camera: advanced[camera] - delivery_counts[camera] for camera in CAMERAS}
        self.assertTrue(any(count > 0 for count in during.values()), during)
        fresh_frames = {camera: readers[camera].slot.snapshot()[3]["admitted"] - admitted[camera] for camera in CAMERAS}
        fresh_results = {camera: hosts[camera].telemetry()[0]["completed"] - completed[camera] for camera in CAMERAS}
        self.assertTrue(all(value > 0 for value in fresh_frames.values()))
        self.assertTrue(all(value > 0 for value in fresh_results.values()))
        self.wait(lambda: all(indexes()[cam] > original_counts[cam] for cam in CAMERAS),
                  "both recorders continuing to publish across the browser experiment", 20)
        self.assertEqual(pids(), original_pids)
        self.assertTrue(all(group[-1].poll() is None for group in children.values()))
        final_counts = indexes()
        return report | {"render_ms": artifact.stages_ns[0] / 1e6, "convert_ms": artifact.stages_ns[1] / 1e6,
                         "verify_ms": artifact.stages_ns[2] / 1e6, "bytes": len(artifact.contents),
                         "indexed_during_delivery": during,
                         "indexed_before_cleanup": {cam: final_counts[cam] - original_counts[cam] for cam in CAMERAS},
                         "fresh_admissions": fresh_frames, "fresh_inference": fresh_results}
