"""CT-2 through CT-9 evidence from disposable marked media and loopback RTSP."""

from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import dataclass
from fractions import Fraction
import json
import os
from pathlib import Path
import re
from secrets import token_urlsafe
import sqlite3
from statistics import median
import subprocess
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread, local
from time import monotonic, monotonic_ns, perf_counter_ns, time_ns
import unittest
from unittest.mock import patch

import test_recording_faults as faults
import test_recording_http as historical
from camera_config import Camera
import ingest_cameras as ingest
from live_recording_index import LiveRecordingIndex
import recording
from recording_catalog import MediaInterval, RecordingCatalog, SessionRef
from recording_index import RecordingIndex, SegmentId
from recording_http import DevelopmentGrant
from recording_metadata import (
    ClockObservation, ClockPolicy, Confidence, PublishedSegment, RecordingSession,
    TerminalEvidence, estimate_finalized_segment, estimate_session, parse_manifest_row, parse_progress_record,
)


MARK_WIDTH = 192
MARK_HEIGHT = 8
MAX_SOURCE_FRAMES = 4096
MAX_PACKETS = 1024
MAX_REPORTS = 256
MEDIA_TOLERANCE_US = 1000
POLICY = ClockPolicy(1_000_000, 10_000, 50_000, 250_000)


def clock():
    before = monotonic_ns()
    utc = time_ns()
    after = monotonic_ns()
    return ClockObservation(utc // 1000, (before + after) // 2000)


class ProgressReceipt(ingest.VideoProgress):
    """Feed the unchanged watchdog while observing complete blocks in the test."""

    def __init__(self, session):
        super().__init__()
        self.session = session
        self.samples = deque(maxlen=MAX_REPORTS)
        self.capture_ns = 0
        self.captured = 0
        self.started = clock()

    def read(self, pipe):
        def observe():
            block = []
            for line in pipe:
                block.append(line)
                if line.startswith("progress="):
                    started = perf_counter_ns()
                    try:
                        sample = parse_progress_record(self.session, block, clock())
                        with self.lock:
                            self.samples.append(sample)
                            self.captured += 1
                    except ValueError:
                        pass
                    self.capture_ns += perf_counter_ns() - started
                    block.clear()
                elif len(block) >= 32:
                    # Discard through the next terminator, never accept a truncated prefix.
                    block[:] = ["invalid\n"]
                yield line

        class ObservedLines(closing):
            def __iter__(self):
                return self.thing

        with pipe:
            super().read(ObservedLines(observe()))

    def complete_samples(self):
        with self.lock:
            return tuple(self.samples)


@dataclass(frozen=True)
class SourceFrame:
    serial: int
    media_us: int
    clock: ClockObservation


@dataclass(frozen=True)
class Profile:
    tag: int
    width: int = 192
    height: int = 96
    rate: int = 20
    b_frames: int = 0
    variable: bool = False
    origin_s: int = 0
    delay_s: float = 0

    def encoder_args(self):
        filters = []
        if self.variable:
            filters.append(r"select=not(eq(mod(n\,5)\,2))")
        if self.origin_s:
            filters.append(f"setpts=PTS+{self.origin_s}/TB")
        return [
            "-f", "rawvideo", "-pixel_format", "yuv420p",
            "-video_size", f"{self.width}x{self.height}", "-framerate", str(self.rate), "-i", "pipe:0",
            *(['-vf', ','.join(filters)] if filters else []),
            "-an", "-fps_mode", "passthrough", "-c:v", "libx264", "-preset", "ultrafast",
            "-threads", "2", "-bf", str(self.b_frames),
            *([] if self.b_frames else ["-tune", "zerolatency"]),
            "-g", str(self.rate), "-x264-params", "scenecut=0:b-adapt=0",
        ]


def marker(serial):
    """Black/white cells and their complements, preserved across lossy H.264."""
    cells = [(235, 16) if serial & (1 << bit) else (16, 235) for bit in range(24)]
    return bytes(value for pair in cells for level in pair for value in [level] * 4)


def read_marker(row):
    if len(row) != MARK_WIDTH:
        raise ValueError("incomplete source marker")
    serial = 0
    for bit in range(24):
        black_or_white = row[8 * bit + 2], row[8 * bit + 6]
        low, high = sorted(black_or_white)
        if low > 64 or high < 192:
            raise ValueError("corrupt source marker")
        serial |= (black_or_white[0] > black_or_white[1]) << bit
    return serial


def write_frames(pipe, profile, references, stop, *, paced, count):
    pixels = profile.width * profile.height
    background = bytes([100]) * (pixels - profile.width * MARK_HEIGHT)
    chroma = bytes([128]) * (pixels // 2)
    padding = bytes([100]) * (profile.width - MARK_WIDTH)
    started = monotonic()
    with pipe:
        for n in range(count):
            delay = profile.delay_s if n >= 12 * profile.rate else 0
            if paced and stop.wait(max(0, started + n / profile.rate + delay - monotonic())):
                return
            serial = profile.tag << 16 | n
            observation = clock()
            data = (marker(serial) + padding) * MARK_HEIGHT + background + chroma
            references.append(SourceFrame(serial, 1_000_000 * n // profile.rate, observation))
            pipe.write(data)


def media_us(ticks, time_base):
    return Fraction(int(ticks)) * Fraction(time_base) * 1_000_000


@dataclass(frozen=True)
class Packet:
    pts: Fraction
    dts: Fraction
    duration: Fraction


@dataclass(frozen=True)
class SegmentFrames:
    packets: tuple[Packet, ...]
    frames: tuple[tuple[Fraction, int], ...]

    def associate(self, *, tag, references):
        """Join decoded markers to packet PTS and independently observed source frames."""
        if not 0 < len(self.packets) == len(self.frames) <= MAX_PACKETS:
            raise ValueError("unpaired packet and decoded frame counts")
        if any(a.dts >= b.dts for a, b in zip(self.packets, self.packets[1:])):
            raise ValueError("invalid decode order")
        presentation = sorted(self.packets, key=lambda packet: packet.pts)
        source_by_id = {ref.serial: ref for ref in references}
        matched = []
        for packet, (pts, serial) in zip(presentation, self.frames):
            source = source_by_id.get(serial)
            if (source is None or serial >> 16 != tag or pts != packet.pts or packet.duration <= 0
                    or (matched and (serial <= matched[-1].serial or pts <= previous_pts))):
                raise ValueError("unpaired or ambiguous source presentation")
            matched.append(source)
            previous_pts = pts
        return tuple(matched)

    def cadence_residuals(self, matched):
        origin = self.frames[0][0] - matched[0].media_us
        return [float(pts - source.media_us - origin) for (pts, _), source in zip(self.frames, matched)]

    @property
    def duration(self):
        return max(packet.pts + packet.duration for packet in self.packets) - min(
            packet.pts for packet in self.packets)


def inspect_frames(path):
    packet_json = subprocess.run(
        [faults.FFPROBE, "-v", "error", "-select_streams", "v:0", "-read_intervals",
         f"%+#{MAX_PACKETS + 1}", "-show_entries", "stream=time_base:packet=pts,dts,duration",
         "-of", "json", str(path)], capture_output=True, check=True, timeout=15,
    )
    summary = json.loads(packet_json.stdout)
    raw_packets = summary["packets"]
    if len(raw_packets) > MAX_PACKETS:
        raise ValueError("fixture packet limit exceeded")
    base = summary["streams"][0]["time_base"]
    packets = tuple(Packet(*(media_us(p[field], base) for field in ("pts", "dts", "duration")))
                    for p in raw_packets)
    result = subprocess.run(
        [faults.FFMPEG, "-nostdin", "-hide_banner", "-v", "info", "-xerror", "-copyts",
         "-threads", "2", "-i", str(path), "-map", "0:v:0", "-an", "-filter_threads", "1",
         "-vf", f"crop={MARK_WIDTH}:{MARK_HEIGHT}:0:0,format=gray,showinfo",
         "-fps_mode", "passthrough", "-threads", "1", "-frames:v", str(MAX_PACKETS + 1),
         "-f", "rawvideo", "pipe:1"], capture_output=True, check=True, timeout=25,
    )
    base = re.search(rb"config in time_base: (\d+/\d+)", result.stderr)[1].decode()
    pts = re.findall(rb"\bn:\s+\d+\s+pts:\s*(-?\d+)", result.stderr)
    stride = MARK_WIDTH * MARK_HEIGHT
    if len(result.stdout) != len(pts) * stride:
        raise ValueError("decoded marker count disagrees with decoder timestamps")
    frames = tuple((media_us(ticks, base), read_marker(result.stdout[i * stride:i * stride + MARK_WIDTH]))
                   for i, ticks in enumerate(pts))
    return SegmentFrames(packets, frames)


def residual(start, end):
    elapsed = end.monotonic_us - start.monotonic_us
    if elapsed < 0 or abs(end.utc_us - start.utc_us - elapsed) > POLICY.wall_tolerance_us:
        raise ValueError("discontinuous clock observations")
    return elapsed


def stats(values):
    if not values:
        return {"n": 0}
    return {"n": len(values), "min_ms": round(min(values) / 1000, 3),
            "median_ms": round(median(values) / 1000, 3), "max_ms": round(max(values) / 1000, 3)}


class CaptureTimingUnitTests(unittest.TestCase):
    def test_timebase_reordering_nonzero_origin_and_rejected_marker_or_timestamp(self):
        self.assertEqual(media_us(-3, "1/90000"), Fraction(-100, 3))
        self.assertEqual(media_us(90_000, "1/90000"), 1_000_000)
        refs = tuple(SourceFrame(65536 + i, t, ClockObservation(t, t))
                     for i, t in enumerate((0, 50_000, 150_000)))
        frames = tuple((2_000_000 + ref.media_us, ref.serial) for ref in refs)
        packets = (Packet(frames[0][0], -10, 50_000), Packet(frames[2][0], 0, 50_000),
                   Packet(frames[1][0], 10, 100_000))
        self.assertEqual(SegmentFrames(packets, frames).associate(tag=1, references=refs), refs)
        for bad in ((frames[0], frames[0], frames[2]), (*frames[:2], (frames[2][0], 22)),
                    (*frames[:2], (frames[2][0] - 1, frames[2][1]))):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                SegmentFrames(packets, bad).associate(tag=1, references=refs)
        with self.assertRaises(ValueError):
            SegmentFrames(packets, frames).associate(tag=2, references=refs)
        with self.assertRaises(ValueError):
            read_marker(bytes(MARK_WIDTH))

    def test_progress_ring_drops_old_and_incomplete_blocks(self):
        from io import StringIO

        self.assertEqual(read_marker(marker(0x02000F)), 0x02000F)
        session = RecordingSession("camera-1", "20261229T000000000000Z-" + "a" * 32)
        receiver = ProgressReceipt(session)
        source = "".join(f"frame={i}\nout_time_us={i}\nprogress=continue\n" for i in range(300))
        receiver.read(StringIO(source + "frame=300\nprogress=continue\nframe=301\n"))
        self.assertEqual(len(receiver.samples), MAX_REPORTS)
        self.assertEqual(receiver.samples[0].frame_count, 44)
        self.assertEqual(receiver.samples[-1].frame_count, 299)
        self.assertEqual(receiver.snapshot()[0], 301)

    def test_elapsed_time_rejects_forward_and_backward_utc_steps(self):
        start = ClockObservation(2_000_000, 0)
        self.assertEqual(residual(start, ClockObservation(3_000_000, 1_000_000)), 1_000_000)
        for jump in (-1_000_000, 1_000_000):
            with self.subTest(jump=jump), self.assertRaises(ValueError):
                residual(start, ClockObservation(3_000_000 + jump, 1_000_000))


@unittest.skipUnless(faults.FFMPEG and faults.FFPROBE, "FFmpeg and FFprobe required")
class CaptureTimingGeneratedMediaTests(unittest.TestCase):
    def test_markers_match_reordered_variable_spacing_at_nonzero_origin(self):
        profile = Profile(1, b_frames=2, variable=True, origin_s=3)
        refs = deque(maxlen=MAX_SOURCE_FRAMES)
        with TemporaryDirectory(prefix="lavn-timing-media-") as directory:
            path = Path(directory) / "source.mp4"
            with subprocess.Popen([faults.FFMPEG, "-v", "error", *profile.encoder_args(), str(path)],
                                  stdin=subprocess.PIPE) as publisher:
                write_frames(publisher.stdin, profile, refs, Event(), paced=False, count=60)
                self.assertEqual(publisher.wait(timeout=10), 0)
            evidence = inspect_frames(path)
        matched = evidence.associate(tag=profile.tag, references=refs)
        self.assertEqual(len(matched), 48)
        self.assertEqual(evidence.frames[0][0], 3_000_000)
        pts = [packet.pts for packet in evidence.packets]
        self.assertNotEqual(pts, sorted(pts))
        self.assertEqual({b.media_us - a.media_us for a, b in zip(matched, matched[1:])},
                         {50_000, 100_000})
        self.assertEqual(set(evidence.cadence_residuals(matched)), {0})
        self.assertLess(residual(matched[0].clock, matched[-1].clock), evidence.duration)


@unittest.skipUnless(os.environ.get("LAVN_RUN_CAPTURE_TIMING") == "1"
                     and faults.FFMPEG and faults.FFPROBE and faults.MEDIAMTX,
                     "set LAVN_RUN_CAPTURE_TIMING=1 with FFmpeg, FFprobe and MediaMTX")
class CaptureTimingLiveTests(unittest.TestCase):
    spawn = faults.RecordingFaultTests.spawn
    reap = staticmethod(faults.RecordingFaultTests.reap)
    listener_ready = faults.RecordingFaultTests.listener_ready
    wait_for = faults.RecordingFaultTests.wait_for
    log = faults.RecordingFaultTests.log

    def setUp(self):
        self.profiles = {
            "camera-1": Profile(1, b_frames=2, variable=True, origin_s=3, delay_s=0.65),
            "camera-2": Profile(2, width=1920, height=1080),
        }
        self.references = {}
        self.source_stops = {}
        self.source_writers = {}
        faults.RecordingFaultTests.setUp(self)

    def start_publisher(self, name):
        profile = self.profiles[name]
        references = self.references[profile.tag] = deque(maxlen=MAX_SOURCE_FRAMES)
        stop = self.source_stops[name] = Event()
        log = self.root / f"source-{profile.tag}.log"
        with log.open("wb") as diagnostics:
            publisher = self.publishers[name] = subprocess.Popen(
                [faults.FFMPEG, "-v", "error", *profile.encoder_args(),
                 "-f", "rtsp", "-rtsp_transport", "tcp", self.url(name)],
                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=diagnostics,
            )
        self.addCleanup(self.stop_publisher, name, publisher, stop)

        def stream():
            try:
                write_frames(publisher.stdin, profile, references, stop, paced=True, count=3600)
            except BrokenPipeError:
                if not stop.is_set():
                    raise

        self.source_writers[name] = Thread(target=stream, daemon=True)
        self.source_writers[name].start()

    def stop_publisher(self, name, publisher, stop, *, abrupt=False):
        stop.set()
        if abrupt and publisher.poll() is None:
            publisher.kill()
        try:
            publisher.wait(timeout=5)
        except subprocess.TimeoutExpired:
            publisher.kill()
            publisher.wait(timeout=5)
        self.source_writers[name].join(timeout=5)
        self.assertFalse(self.source_writers[name].is_alive())

    def url(self, name):
        return f"rtsp://{faults.LOOPBACK}:{self.rtsp_port}/{name}"

    def observe_finalized(self, identity, publication, observed, frames, source_frames):
        """Optional experiment hook, called by the test after finalized-file inspection."""

    def test_two_recorders_publish_during_capture_and_reconnect_without_utc(self):
        started = monotonic()
        names = tuple(self.profiles)
        launches = {}
        receipts = {}
        publications = {}
        guard = Lock()
        current = local()
        stop = Event()
        real_ingest = ingest.ingest_once
        popen = subprocess.Popen

        def record(ffmpeg, camera, shutdown, *, session):
            current.session = RecordingSession(camera.name, session.staging.name)
            return real_ingest(ffmpeg, camera, shutdown, session=session)

        def track_launch(command, *args, **kwargs):
            child = popen(command, *args, **kwargs)
            if "-progress" in command:
                with guard:
                    launches[current.session] = child
            return child

        def track_progress():
            receipt = ProgressReceipt(current.session)
            with guard:
                receipts[current.session] = receipt
            return receipt

        def on_publish(publication):
            observation = clock()
            indexer.notify(publication)
            segment_id = SegmentId(publication.camera_id, publication.session_id, publication.segment_seq)
            with guard:
                publications[segment_id] = publication, observation

        def available(name, session=None):
            with guard:
                return sorted((identity for identity in publications if identity.camera_id == name
                               and (session is None or identity.session_id == session)), key=SegmentId.key)

        def assess(identity, tag, *, terminal=None):
            sampled_at = perf_counter_ns()
            publication, observed = publications[identity]
            session = RecordingSession(identity.camera_id, identity.session_id)
            row = parse_manifest_row(session, publication.manifest_line)
            self.assertEqual(identity.segment_seq, row.sequence)
            self.assertEqual(identity.relative_path, publication.relative_path)
            evidence = inspect_frames(self.archive / identity.relative_path)
            matched = evidence.associate(tag=tag, references=tuple(self.references[tag].copy()))
            published = PublishedSegment(row, publication.evidence.duration_us)
            cadence = evidence.cadence_residuals(matched)
            samples = tuple(s for s in receipts[session].complete_samples() if not s.terminal)
            result = estimate_finalized_segment(published, samples, POLICY, max_observation_gap_us=1_000_000,
                                                terminal=terminal)
            self.assertIs(result.recording_time.confidence, Confidence.UNKNOWN)
            self.assertIsNone(result.recording_time.uncertainty_us)
            self.assertLess(abs(observed.utc_us - publication.published_utc_us), 50_000)
            document = {
                "camera": identity.camera_id, "source_tag": tag, "segment": row.sequence,
                "manifest_us": [row.media_start_us, row.media_end_us], "frame_count": len(matched),
                "source_frame_ids": [matched[0].serial, matched[-1].serial],
                "source_media_start_us": matched[0].media_us,
                "manifest_minus_source_origin_us": row.media_start_us - matched[0].media_us,
                "source_span_ms": residual(matched[0].clock, matched[-1].clock) / 1000,
                "source_frame_spacing": stats([residual(a.clock, b.clock)
                                               for a, b in zip(matched, matched[1:])]),
                "local_pts_us": [float(evidence.frames[0][0]), float(evidence.frames[-1][0])],
                "first_dts_us": float(evidence.packets[0].dts), "packet_duration_us": float(evidence.duration),
                "probed_duration_us": published.media_duration_us,
                "presentation_minus_source_cadence": stats(cadence),
                "source_cadence_within_1ms": max(map(abs, cadence)) <= MEDIA_TOLERANCE_US,
                "reordered": any(a.pts > b.pts for a, b in zip(evidence.packets, evidence.packets[1:])),
                "source_to_publish_mono": stats([residual(ref.clock, observed) for ref in matched]),
                "source_to_publish_utc": stats([publication.published_utc_us - ref.clock.utc_us for ref in matched]),
                "probe_and_decode_ms": round((perf_counter_ns() - sampled_at) / 1e6, 3),
                "progress_match": "unsupported", "estimate": result.recording_time.issue.value,
            }
            print(json.dumps(document), flush=True)
            self.observe_finalized(identity, publication, observed, evidence.frames, matched)
            return document

        def check_catalog(identity):
            self.wait_for(lambda: index.get_recording(*identity.key()) is not None, "live index registration")
            item = index.get_recording(*identity.key())
            self.assertIs(item.timing.confidence, Confidence.UNKNOWN)
            self.assertIsNone(item.timing.start_utc_us)
            self.assertEqual(item.file.published_utc_us, publications[identity][0].published_utc_us)
            return item

        store = recording.RecordingStore(recording.RecordingConfig(self.archive, 128_000_000, 1),
                                         faults.FFPROBE, on_publish=on_publish)
        index = RecordingIndex(self.archive, camera_ids=names, ffprobe=faults.FFPROBE)
        indexer = LiveRecordingIndex(store, names)
        indexer.start()
        self.addCleanup(indexer.shutdown)
        with patch.object(ingest, "ingest_once", record), patch.object(ingest, "VideoProgress", track_progress), \
                patch.object(ingest.subprocess, "Popen", track_launch), ThreadPoolExecutor(2) as workers:
            jobs = [workers.submit(ingest.supervise_camera, faults.FFMPEG, Camera(name, self.url(name)), stop,
                                   store=store) for name in names]
            try:
                self.wait_for(lambda: all(len(available(name)) >= 2 for name in names),
                              "two active publications per camera", timeout=85)
                first, peer = (available(name) for name in names)
                for ids, tag in ((first[:2], 1), (peer[:2], 2)):
                    identity = ids[0]
                    session = RecordingSession(identity.camera_id, identity.session_id)
                    self.assertTrue(all(item.session_id == identity.session_id for item in ids))
                    self.assertIsNone(launches[session].poll())
                    self.assertFalse(any(sample.terminal for sample in receipts[session].complete_samples()))
                    documents = [assess(item, tag) for item in ids]
                    self.assertTrue(all(item["reordered"] == (tag == 1) for item in documents))
                    if tag == 1:
                        self.assertGreater(documents[0]["source_frame_spacing"]["max_ms"], 500)
                    for item in ids:
                        check_catalog(item)

                # Startup can yield a nonzero local PTS and a manifest span
                # larger than the packet interval, even with no B-frames.
                peer_item = next(item for identity in peer if (item := check_catalog(identity)).media_start_us
                                 is not None)
                peer_id = peer_item.segment_id
                catalog = RecordingCatalog(self.archive, camera_ids=names)
                session_ref = SessionRef(peer_id.camera_id, peer_id.session_id)
                hits = catalog.query_media(session_ref, MediaInterval(peer_item.media_start_us, peer_item.media_end_us))
                self.assertIn(peer_id, [item.identity for item in hits.items])
                token = token_urlsafe(32)
                with historical.running_server(catalog, DevelopmentGrant(frozenset(names)), token) as server:
                    path = historical.media_path(peer_id)
                    self.assertEqual(historical.request(server, "GET", path)[0], 401)
                    headers = historical.sign_in(server, token) | {"Range": "bytes=0-7"}
                    status, _, body = historical.request(server, "GET", path, headers)
                    self.assertEqual((status, body[4:8]), (206, b"ftyp"))
                with closing(sqlite3.connect(index.database_path, timeout=2)) as connection:
                    connection.execute("BEGIN EXCLUSIVE")

                old = RecordingSession(first[0].camera_id, first[0].session_id)
                # Kill both endpoints for the abrupt/no-terminal variant. Normal source EOF may
                # let FFmpeg write a terminal block, so source loss alone is a different case.
                launches[old].kill()
                self.stop_publisher(names[0], self.publishers[names[0]], self.source_stops[names[0]], abrupt=True)
                self.profiles[names[0]] = Profile(3, rate=10)
                self.start_publisher(names[0])
                self.wait_for(lambda: any(item.session_id != old.session_id for item in available(names[0])),
                              "reconnected recorder publication", timeout=55)
                refreshed = next(item for item in available(names[0]) if item.session_id != old.session_id)
                self.assertEqual(refreshed.segment_seq, 0)
                self.assertFalse(any(sample.terminal for sample in receipts[old].complete_samples()))
                self.assertTrue(any(item.segment_seq > peer[1].segment_seq and item.session_id == peer[0].session_id
                                    for item in available(names[1])))
                self.assertEqual(assess(refreshed, 3)["manifest_us"][0], 0)
                check_catalog(refreshed)
            finally:
                stop.set()
            for job in jobs:
                job.result(timeout=15)

        for name, tag in ((names[0], 3), (names[1], 2)):
            last = available(name)[-1]
            session = RecordingSession(name, last.session_id)
            receipt = receipts[session]
            samples = receipt.complete_samples()
            self.assertTrue(samples[-1].terminal)
            publication = publications[last][0]
            last_row = parse_manifest_row(session, publication.manifest_line)
            terminal = TerminalEvidence(PublishedSegment(last_row, publication.evidence.duration_us), samples[-1])
            assess(last, tag, terminal=terminal)
            check_catalog(last)
            rows = [publications[item][0] for item in available(name, last.session_id)]
            manifest = [parse_manifest_row(session, row.manifest_line) for row in rows]
            durations = [row.evidence.duration_us for row in rows]
            diagnostic = estimate_session(manifest, durations, samples, POLICY)[0].recording_time
            print(json.dumps({"camera": name, "source_tag": tag, "terminal_progress_us": samples[-1].out_time_us,
                              "manifest_end_us": last_row.media_end_us,
                              "closed_estimator_diagnostic": diagnostic.provenance.value,
                              "closed_estimator_issue": diagnostic.issue.value if diagnostic.issue else None,
                              "capture_uncertainty_us": diagnostic.uncertainty_us}), flush=True)

        for session, receipt in receipts.items():
            samples = [sample for sample in receipt.complete_samples() if sample.out_time_us is not None]
            if len(samples) < 2:
                continue
            pace = [current.out_time_us - previous.out_time_us - residual(previous.clock, current.clock)
                    for previous, current in zip(samples, samples[1:])]
            wall = [current.clock.utc_us - previous.clock.utc_us -
                    (current.clock.monotonic_us - previous.clock.monotonic_us)
                    for previous, current in zip(samples, samples[1:])]
            print(json.dumps({"camera": session.camera_id, "session": session.session_id,
                              "first_progress_after_reader_ms": residual(receipt.started, samples[0].clock) / 1000,
                              "progress_pace_residual": stats(pace), "wall_minus_monotonic": stats(wall),
                              "retained_reports": len(samples), "parsed_blocks": receipt.captured,
                              "block_parse_and_capture_ms": round(receipt.capture_ns / 1e6, 3),
                              "terminal": samples[-1].terminal}), flush=True)
        print(json.dumps({"elapsed_s": round(monotonic() - started, 3),
                          "retained_source_frames": {tag: len(refs) for tag, refs in self.references.items()}}),
              flush=True)
