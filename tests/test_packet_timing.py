"""PT-1 through PT-10. Only generated H.264 and disposable loopback sessions."""

from collections import Counter
from dataclasses import dataclass, replace
from fractions import Fraction
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
from queue import Empty, Full, Queue
import re
import subprocess
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread, Timer
from time import monotonic, perf_counter_ns, process_time_ns
import unittest
from unittest.mock import patch

import test_capture_timing as timing
import test_recording_faults as faults
from recording_metadata import ClockObservation, RecordingSession

try:
    import psutil  # Optional measurements. Packet checks use the standard library.
except ImportError:
    psutil = None


MAX_RECORDS = 4096
MAX_LOG_BYTES = 32 * 1024 * 1024
MAX_LOG_LINES = 400_000
MAX_PACKET_BYTES = 128 * 1024
MAX_FILE_BYTES = 8 * 1024 * 1024
MAX_LINE = 256
QUEUE_LINES = 4096
STATS_FORMAT = "{fidx} {sidx} {n} {tb} {pts} {dts} {size}"
START_CODE = re.compile(rb"\x00\x00(?:\x00)?\x01")
STREAM = re.compile(r"stream #(\d+):")
DUMP_STAMPS = re.compile(r"  dts=(\S+)\s+pts=(\S+)")
DUMP_SIZE = re.compile(r"  size=(\d+)")
HEX_ROW = re.compile(r"^([0-9a-f]{8})  ([0-9a-f ]{47}) (.*)$")


@dataclass(frozen=True)
class Scope:
    session: RecordingSession
    generation: int
    stream: int = 0


@dataclass(frozen=True)
class DemuxDump:
    scope: Scope
    fingerprint: bytes
    # FFmpeg -dump renders decimal seconds with millisecond precision.
    pts_display: Fraction | None
    dts_display: Fraction | None
    diagnostic_receipt: ClockObservation


@dataclass(frozen=True)
class FinalPacket:
    scope: Scope
    fingerprint: bytes
    pts: int
    dts: int
    time_base: Fraction

    @property
    def presentation_us(self):
        return self.pts * self.time_base * 1_000_000


def access_unit_fingerprint(payload, nal_length=None):
    """Hash ordered VCL NAL bytes of an Annex B or length-prefixed access unit."""
    if not payload or len(payload) > MAX_PACKET_BYTES:
        raise ValueError("unsupported packet size")
    if nal_length is None:
        start = START_CODE.match(payload)
        if start is None:
            raise ValueError("missing Annex B prefix")
        units = START_CODE.split(payload)[1:]
    else:
        if nal_length not in (1, 2, 4):
            raise ValueError("unsupported AVC NAL size field")
        units = []
        cursor = 0
        while cursor < len(payload):
            length = int.from_bytes(payload[cursor:cursor + nal_length], "big")
            cursor += nal_length
            if not length or cursor + length > len(payload):
                raise ValueError("invalid AVC NAL extent")
            units.append(payload[cursor:cursor + length])
            cursor += length

    digest = sha256()
    has_slice = False
    for unit in units:
        if not unit or unit[0] & 0x80:
            raise ValueError("invalid NAL header")
        nal_type = unit[0] & 0x1f
        if nal_type in (1, 5):
            # Annex B does not delimit zero padding separately from trailing
            # CABAC zero words. Normalize terminal zeros in both forms.
            unit = unit.rstrip(b"\0")
            if len(unit) < 2:
                raise ValueError("incomplete VCL NAL")
            digest.update(len(unit).to_bytes(4, "big"))
            digest.update(unit)
            has_slice = True
        elif nal_type not in (6, 7, 8, 9, 10, 11, 12):
            raise ValueError("unsupported H.264 NAL type")
    if not has_slice:
        raise ValueError("no VCL NAL")
    return digest.digest()


class DumpParser:
    """Assemble one FFmpeg -dump -hex record with contiguous byte offsets."""

    def __init__(self, scope, nal_length):
        self.scope = scope
        self.nal_length = nal_length
        self.in_packet = False
        self.stamps = self.size = None
        self.payload = bytearray()

    def feed(self, line, received):
        line = line.rstrip("\r\n")
        if stream := STREAM.fullmatch(line):
            if self.in_packet or int(stream[1]) != self.scope.stream:
                raise ValueError("incomplete packet or unexpected stream")
            self.in_packet = True
            self.stamps = self.size = None
            self.payload.clear()
            return None
        if not self.in_packet:
            return None
        if match := DUMP_STAMPS.fullmatch(line):
            if self.stamps is not None or self.size is not None:
                raise ValueError("unexpected timestamp fields")
            self.stamps = tuple(None if stamp == "N/A" else Fraction(stamp) for stamp in match.groups())
        elif size := DUMP_SIZE.fullmatch(line):
            if self.size is not None or self.stamps is None:
                raise ValueError("unexpected packet size")
            self.size = int(size[1])
            if not 0 < self.size <= MAX_PACKET_BYTES:
                raise ValueError("diagnostic packet outside byte limit")
        elif row := HEX_ROW.fullmatch(line):
            if self.size is None or int(row[1], 16) != len(self.payload):
                raise ValueError("noncontiguous diagnostic payload")
            fragment = bytes.fromhex(row[2])
            if len(fragment) != min(16, self.size - len(self.payload)):
                raise ValueError("incomplete diagnostic hex row")
            self.payload.extend(fragment)
            if len(self.payload) == self.size:
                fingerprint = access_unit_fingerprint(bytes(self.payload), self.nal_length)
                dts, pts = self.stamps
                self.in_packet = False
                return DemuxDump(self.scope, fingerprint, pts, dts, received)
        elif not line.startswith(("  keyframe=", "  duration=")):
            raise ValueError("interleaved or malformed diagnostic line")
        return None


class Observer:
    """A drain thread can discard output even after the bounded parser stops."""

    def __init__(self, scope, stderr, *, nal_length=None, max_records=MAX_RECORDS,
                 max_bytes=MAX_LOG_BYTES, queue_lines=QUEUE_LINES):
        self.scope = scope
        self.stderr = stderr
        self.parser = DumpParser(scope, nal_length)
        self.max_records = max_records
        self.max_bytes = max_bytes
        self.queue = Queue(queue_lines)
        self.drained = Event()
        self.invalid = Event()
        self.lock = Lock()
        self.records = []
        self.issue = None
        self.bytes_seen = self.lines_seen = self.peak_queue = self.parse_ns = 0
        self.drain_thread = Thread(target=self.drain, daemon=True)
        self.parse_thread = Thread(target=self.parse, daemon=True)
        self.parse_thread.start()
        self.drain_thread.start()

    def reject(self, issue):
        with self.lock:
            if self.issue is None:
                self.issue = issue
                self.records.clear()
                self.invalid.set()

    def drain(self):
        try:
            with self.stderr:
                while line := self.stderr.readline(MAX_LINE + 1):
                    self.lines_seen += 1
                    self.bytes_seen += len(line)
                    if self.invalid.is_set():
                        continue
                    if self.bytes_seen > self.max_bytes or self.lines_seen > MAX_LOG_LINES:
                        self.reject("diagnostic volume limit")
                    elif len(line) > MAX_LINE:
                        self.reject("diagnostic line limit")
                    else:
                        try:
                            self.queue.put_nowait((line.decode("ascii", errors="replace"), timing.clock()))
                            self.peak_queue = max(self.peak_queue, self.queue.qsize())
                        except Full:
                            self.reject("diagnostic queue full")
        except (OSError, ValueError):
            self.reject("diagnostic read failure")
        finally:
            self.drained.set()

    def parse(self):
        try:
            while not self.invalid.is_set():
                try:
                    line, received = self.queue.get(timeout=0.05)
                except Empty:
                    if self.drained.is_set():
                        if self.parser.in_packet:
                            self.reject("incomplete diagnostic at EOF")
                        return
                    continue
                started = perf_counter_ns()
                record = self.parser.feed(line, received)
                self.parse_ns += perf_counter_ns() - started
                if record:
                    with self.lock:
                        if self.invalid.is_set():
                            return
                        if len(self.records) < self.max_records:
                            self.records.append(record)
                            continue
                    self.reject("observation record limit")
        except Exception:
            # A failed observer abandons evidence. The drainer still consumes stderr.
            self.reject("diagnostic parse failure")

    def snapshot(self):
        with self.lock:
            return self.issue, tuple(self.records)

    def join(self):
        for thread in (self.drain_thread, self.parse_thread):
            thread.join(3)
            if thread.is_alive():
                raise RuntimeError("diagnostic observer did not stop")


def finalized_packets(path, scope):
    result = subprocess.run(
        [faults.FFPROBE, "-v", "error", "-select_streams", "v:0", "-read_intervals",
         f"%+#{timing.MAX_PACKETS + 1}", "-show_entries",
         "stream=index,codec_name,is_avc,nal_length_size,time_base:packet=stream_index,pts,dts,pos,size",
         "-of", "json", str(path)], capture_output=True, check=True, timeout=15,
    )
    metadata = json.loads(result.stdout)
    stream, = metadata["streams"]
    packets = metadata["packets"]
    if (not 0 < len(packets) <= timing.MAX_PACKETS or int(stream["index"]) != scope.stream
            or stream["codec_name"] != "h264" or stream["is_avc"] != "true"):
        raise ValueError("unsupported finalized stream")
    time_base = Fraction(stream["time_base"])
    if time_base <= 0:
        raise ValueError("unsupported finalized time base")
    size = path.stat().st_size
    if size > MAX_FILE_BYTES:
        raise ValueError("fixture file limit exceeded")
    length_field = int(stream["nal_length_size"])
    observations = []
    previous_end = 0
    with path.open("rb") as media:
        for packet in packets:
            offset, length = int(packet["pos"]), int(packet["size"])
            if (int(packet["stream_index"]) != scope.stream or offset < previous_end
                    or not 0 < length <= MAX_PACKET_BYTES or offset + length > size):
                raise ValueError("invalid finalized packet extent")
            media.seek(offset)
            payload = media.read(length)
            if len(payload) != length:
                raise ValueError("missing finalized payload")
            observations.append(FinalPacket(scope, access_unit_fingerprint(payload, length_field),
                                            int(packet["pts"]), int(packet["dts"]), time_base))
            previous_end = offset + length
    return tuple(observations)


def correspond(scope, finalized, observations, source_by_pts, invalid=None):
    """An exact slice join plus an independently decoded source-marker join."""
    if invalid:
        return (), Counter({"observer_invalid": len(finalized)})
    by_digest = {item.fingerprint: item for item in observations if item.scope == scope}
    incoming_counts = Counter(item.fingerprint for item in observations if item.scope == scope)
    outgoing_counts = Counter(item.fingerprint for item in finalized)
    pts_counts = Counter(item.presentation_us for item in finalized)
    accepted = []
    rejected = Counter()
    for packet in finalized:
        digest = packet.fingerprint
        source = source_by_pts.get(packet.presentation_us)
        if packet.scope != scope:
            rejected["scope_mismatch"] += 1
        elif outgoing_counts[digest] != 1 or incoming_counts[digest] > 1 or pts_counts[packet.presentation_us] != 1:
            rejected["ambiguous"] += 1
        elif digest not in by_digest:
            rejected["missing_observation"] += 1
        elif source is None or source.serial >> 16 != scope.generation:
            rejected["missing_source"] += 1
        else:
            accepted.append((source, by_digest[digest], packet))
    return tuple(accepted), rejected


def interval_residuals(triples, published=None):
    source_to_diagnostic = []
    diagnostic_to_publication = []
    rejected = 0
    for source, dump, _ in triples:
        try:
            first = timing.residual(source.clock, dump.diagnostic_receipt)
            second = (timing.residual(dump.diagnostic_receipt, published)
                      if published is not None else None)
        except ValueError:
            rejected += 1
            continue
        source_to_diagnostic.append(first)
        if second is not None:
            diagnostic_to_publication.append(second)
    return source_to_diagnostic, diagnostic_to_publication, rejected


def mux_stats_args(path):
    return ["-stats_mux_pre", str(path), "-stats_mux_pre_fmt", STATS_FORMAT]


def fixture_scope(camera="camera-1", suffix="a", generation=1):
    return Scope(RecordingSession(camera, "20261229T000000000000Z-" + suffix * 32), generation)


def decode_join(evidence, source_frames):
    return {pts: source for (pts, serial), source in zip(evidence, source_frames, strict=True)
            if serial == source.serial}


class PacketTimingUnitTests(unittest.TestCase):
    def test_slice_identity_normalizes_container_and_non_vcl_units(self):
        units = (b"\x67header", b"\x68metadata", b"\x65frame", b"\x65slice")
        annex_b = b"".join(b"\0\0\1" + unit for unit in units)
        avc = b"".join(len(unit).to_bytes(4, "big") + unit for unit in units[2:])
        self.assertEqual(access_unit_fingerprint(annex_b), access_unit_fingerprint(avc, 4))
        self.assertNotEqual(access_unit_fingerprint(annex_b),
                            access_unit_fingerprint(b"\0\0\1\x65slice\0\0\1\x65frame"))
        for bad, length in ((b"\0\0\1\x67head", None), (avc[:-1], 4), (avc, 3),
                            (b"\0\0\1\x74extension", None)):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                access_unit_fingerprint(bad, length)

    def test_join_checks_scope_identity_and_exact_source_pts_without_order_guess(self):
        scope = fixture_scope()
        base = Fraction(1, 90_000)
        packets = (FinalPacket(scope, b"a", 6_000, -3_000, base), FinalPacket(scope, b"b", 3_000, 0, base))
        refs = {packet.presentation_us: timing.SourceFrame(65536 + i, i, ClockObservation(100, 100))
                for i, packet in enumerate(packets)}
        dumps = tuple(DemuxDump(scope, p.fingerprint, Fraction(0), None, ClockObservation(200, 200))
                      for p in packets)
        self.assertEqual(packets[1].presentation_us, Fraction(100000, 3))
        joined, rejected = correspond(scope, packets, dumps[::-1], refs)
        self.assertEqual([dump.fingerprint for _, dump, _ in joined], [b"a", b"b"])
        self.assertFalse(rejected)
        for wrong in (fixture_scope(camera="camera-2"), fixture_scope(suffix="b"),
                      fixture_scope(generation=2), replace(scope, stream=1)):
            with self.subTest(wrong=wrong):
                self.assertEqual(correspond(scope, packets, [replace(d, scope=wrong) for d in dumps], refs),
                                 ((), {"missing_observation": 2}))
                self.assertEqual(correspond(wrong, packets, dumps, refs), ((), {"scope_mismatch": 2}))
        self.assertEqual(correspond(scope, packets, [], refs), ((), {"missing_observation": 2}))
        self.assertEqual(correspond(scope, packets, dumps, {Fraction(0): next(iter(refs.values()))}),
                         ((), {"missing_source": 2}))
        self.assertEqual(correspond(scope, packets, dumps + dumps, refs), ((), {"ambiguous": 2}))
        self.assertEqual(correspond(scope, packets + packets, dumps, refs), ((), {"ambiguous": 4}))
        self.assertEqual(correspond(scope, packets, dumps, refs, "saturated"), ((), {"observer_invalid": 2}))

    def test_drains_after_parse_failure_and_after_observation_overflow(self):
        header = "stream #0:\n  keyframe=1\n  duration=0.050\n  dts=N/A  pts=3.001\n  size=5\n"
        payload = "00000000  " + "00 00 01 65 80".ljust(47) + " .....\n"
        good = header + payload
        cases = [
            (good, {}, None),
            (good + header, {}, "incomplete diagnostic at EOF"),
            (good + header + payload.replace("00000000", "00000010") + good, {}, "diagnostic parse failure"),
            (good + header + "00000000  00 00 Warning inside payload\n" + good, {}, "diagnostic parse failure"),
            (good * 4, {"max_records": 1}, "observation record limit"),
            (good * 4, {"max_bytes": len(good)}, "diagnostic volume limit"),
        ]
        for text, limits, expected in cases:
            with self.subTest(expected=expected):
                observer = Observer(fixture_scope(), BytesIO(text.encode("ascii")), **limits)
                observer.join()
                issue, dumps = observer.snapshot()
                self.assertEqual(issue, expected)
                self.assertEqual(observer.bytes_seen, len(text))
                if expected:
                    self.assertEqual(dumps, ())
                else:
                    self.assertEqual(dumps[0].pts_display, Fraction(3001, 1000))
                    self.assertIsNone(dumps[0].dts_display)

    def test_queue_saturation_drops_evidence_and_drains_remaining_bytes(self):
        slow = Event()
        data = b"diagnostic\n" * 8192
        with patch.object(DumpParser, "feed", side_effect=lambda _line, _clock: slow.wait(2)):
            observer = Observer(fixture_scope(), BytesIO(data), queue_lines=1)
            try:
                self.assertTrue(observer.drained.wait(2))
                self.assertEqual(observer.snapshot(), ("diagnostic queue full", ()))
                self.assertEqual(observer.bytes_seen, len(data))
            finally:
                slow.set()
                observer.join()

    def test_clock_discontinuities_and_late_observation_exclude_intervals(self):
        scope = fixture_scope()
        source = timing.SourceFrame(65536, 0, ClockObservation(1_000_000, 0))
        packet = FinalPacket(scope, b"a", 3, -2, Fraction(1, 90_000))
        dump = DemuxDump(scope, b"a", None, None, ClockObservation(1_100_000, 100_000))
        publication = ClockObservation(1_200_000, 200_000)
        self.assertEqual(interval_residuals([(source, dump, packet)], publication), ([100_000], [100_000], 0))
        for receipt in (ClockObservation(2_100_000, 100_000), ClockObservation(100_000, 100_000),
                        ClockObservation(1_300_000, 300_000)):
            with self.subTest(receipt=receipt):
                self.assertEqual(interval_residuals([(source, replace(dump, diagnostic_receipt=receipt), packet)],
                                                     publication), ([], [], 1))


def runtime_sample(process):
    if psutil is not None:
        try:
            stats = psutil.Process(process.pid)
            cpu = stats.cpu_times()
            return (round((cpu.user + cpu.system) * 1000, 3), stats.memory_info().rss)
        except psutil.Error:
            pass
    return None


@unittest.skipUnless(faults.FFMPEG and faults.FFPROBE, "FFmpeg and FFprobe required")
class PacketTimingGeneratedTests(unittest.TestCase):
    def source(self, root, profile, count=60):
        path = root / "source.mp4"
        references = []
        with subprocess.Popen([faults.FFMPEG, "-v", "error", *profile.encoder_args(), str(path)],
                              stdin=subprocess.PIPE) as process:
            deadline = Timer(15, process.kill)
            deadline.daemon = True
            deadline.start()
            try:
                timing.write_frames(process.stdin, profile, references, Event(), paced=False, count=count)
                self.assertEqual(process.wait(timeout=12), 0)
            finally:
                deadline.cancel()
                if process.poll() is None:
                    process.kill()
                    process.wait(timeout=3)
        return path, references

    def copy(self, root, source, scope, *, instrument=True, paced=False):
        stats_path = root / "mux-stats.txt"
        command = [
            faults.FFMPEG, "-nostdin", "-nostats", "-hide_banner",
            *(["-v", "info", "-dump", "-hex"] if instrument else ["-v", "error"]),
            *(["-re"] if paced else []), "-i", str(source), "-map", "0:v:0", "-c:v", "copy",
            *mux_stats_args(stats_path), "-f", "segment", "-segment_time", "1", "-reset_timestamps", "1",
            str(root / "segment-%06d.mp4"),
        ]
        started = monotonic()
        cpu_start = process_time_ns()
        usage = []
        with subprocess.Popen(command, stderr=subprocess.PIPE if instrument else subprocess.DEVNULL) as process:
            observer = Observer(scope, process.stderr, nal_length=4) if instrument else None
            try:
                while process.poll() is None:
                    if sample := runtime_sample(process):
                        usage.append(sample)
                    try:
                        process.wait(timeout=0.05)
                    except subprocess.TimeoutExpired:
                        if monotonic() - started >= 15:
                            self.fail("generated copy exceeded runtime limit")
                self.assertEqual(process.returncode, 0)
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait(timeout=3)
                if observer:
                    observer.join()
        self.assertFalse(stats_path.exists(), "stream-copy behavior changed on this FFmpeg build")
        return observer, {
            "wall_ms": round((monotonic() - started) * 1000, 3),
            "observer_process_cpu_ms": round((process_time_ns() - cpu_start) / 1e6, 3),
            "child_cpu_ms_last_sample": max((cpu for cpu, _ in usage), default=None),
            "child_peak_sampled_rss_bytes": max((rss for _, rss in usage), default=None),
            "observer_parse_ms": round(observer.parse_ns / 1e6, 3) if observer else 0,
            "diagnostic_bytes": observer.bytes_seen if observer else 0,
            "resource_samples": len(usage),
        }

    def test_a_through_f_reordered_and_rebased_copy_with_exact_slice_and_marker_joins(self):
        for label, profile in (
            ("A", timing.Profile(1)),
            ("B", timing.Profile(1, b_frames=2)),
            ("C", timing.Profile(1, variable=True)),
            ("D", timing.Profile(1, b_frames=2, variable=True)),
            ("E", timing.Profile(1, origin_s=3)),
        ):
            with self.subTest(profile=label), TemporaryDirectory(prefix="lavn-packet-copy-") as directory:
                root = Path(directory)
                scope = fixture_scope()
                source, refs = self.source(root, profile)
                if profile.origin_s:
                    self.assertEqual(timing.inspect_frames(source).frames[0][0], 3_000_000)
                source_packets = finalized_packets(source, scope)
                observer, _ = self.copy(root, source, scope)
                status, dumps = observer.snapshot()
                if status is None:
                    self.assertEqual(Counter(item.fingerprint for item in dumps),
                                     Counter(item.fingerprint for item in source_packets))
                else:
                    self.assertEqual(dumps, ())
                segments = sorted(root.glob("segment-*.mp4"))
                self.assertGreaterEqual(len(segments), 2)  # F, including local reset
                counts = Counter()
                first_pts = []
                observed_reorder = False
                for segment in segments:
                    output = finalized_packets(segment, scope)
                    evidence = timing.inspect_frames(segment)
                    matched = evidence.associate(tag=1, references=refs)
                    self.assertEqual(set(evidence.cadence_residuals(matched)), {0})
                    linked, rejected = correspond(scope, output, source_packets, decode_join(evidence.frames, matched))
                    counts.update(rejected)
                    counts["accepted"] += len(linked)
                    first_pts.append(float(evidence.frames[0][0]))
                    observed_reorder |= any(a.pts > b.pts for a, b in zip(output, output[1:]))
                self.assertEqual(observed_reorder, bool(profile.b_frames))
                self.assertEqual(first_pts[-1], 0)
                self.assertGreater(counts["accepted"], 0)
                self.assertEqual(sum(counts.values()), 48 if profile.variable else 60)
                self.assertEqual(counts["missing_observation"], 0)
                if label in ("A", "E"):
                    self.assertGreater(counts["ambiguous"], 0)
                print(json.dumps({"profile": label, "segments": len(segments), "first_pts_us": first_pts,
                                  "source_packets": len(source_packets), "demux_records": len(dumps),
                                  "diagnostic_issue": status, "results": counts}), flush=True)

    def test_mux_stats_encoding_control_and_paced_copy_resource_comparison(self):
        with TemporaryDirectory(prefix="lavn-packet-control-") as directory:
            root = Path(directory)
            source, _ = self.source(root, timing.Profile(1, width=1920, height=1080), count=80)
            stats_path = root / "encode-stats.txt"
            result = subprocess.run(
                [faults.FFMPEG, "-hide_banner", "-nostdin", "-nostats", "-v", "info", "-debug_ts", "-i",
                 str(source), "-map", "0:v:0", "-c:v", "libx264", "-threads", "2", "-frames:v", "4",
                 *mux_stats_args(stats_path), str(root / "encoded.mp4")],
                capture_output=True, check=True, timeout=15,
            )
            lines = stats_path.read_text(encoding="ascii").splitlines()
            self.assertEqual(len(lines), 4)
            self.assertTrue(all(len(line.split()) == 7 for line in lines))
            self.assertIn(b"demuxer ->", result.stderr)
            self.assertIn(b"muxer <-", result.stderr)
            copy_trace = subprocess.run(
                [faults.FFMPEG, "-hide_banner", "-nostdin", "-nostats", "-v", "info", "-debug_ts", "-i",
                 str(source), "-map", "0:v:0", "-c:v", "copy", "-frames:v", "4", "-f", "null", "-"],
                capture_output=True, check=True, timeout=15,
            ).stderr
            self.assertIn(b"demuxer ->", copy_trace)
            self.assertIn(b"muxer <-", copy_trace)
            for instrument in (False, True):
                output = root / ("observer" if instrument else "baseline")
                output.mkdir()
                observer, resources = self.copy(output, source, fixture_scope(), instrument=instrument, paced=True)
                if observer:
                    self.assertIsNone(observer.snapshot()[0])
                    self.assertEqual(len(observer.snapshot()[1]), 80)
                self.assertEqual(len(list(output.glob("segment-*.mp4"))), 4)
                print(json.dumps({"instrumented": instrument, **resources}), flush=True)


@unittest.skipUnless(os.environ.get("LAVN_RUN_PACKET_TIMING") == "1"
                     and faults.FFMPEG and faults.FFPROBE and faults.MEDIAMTX,
                     "set LAVN_RUN_PACKET_TIMING=1 with FFmpeg, FFprobe and MediaMTX")
class PacketTimingLiveTests(timing.CaptureTimingLiveTests):
    # The base class has a separate opt-in flag.
    __unittest_skip__ = False

    def setUp(self):
        self.deadline = monotonic() + 150
        self.instrumented = {}
        self.assessed = {}
        super().setUp()

    def wait_for(self, condition, description, timeout=18):
        super().wait_for(condition, description, min(timeout, max(0, self.deadline - monotonic())))

    def observe_finalized(self, identity, publication, observed, frames, source_frames):
        session = RecordingSession(identity.camera_id, identity.session_id)
        process, observer, _ = self.instrumented[session]
        scope = observer.scope
        finalized = finalized_packets(self.archive / identity.relative_path, scope)
        status, records = observer.snapshot()
        links, rejected = correspond(scope, finalized, records, decode_join(frames, source_frames), status)
        from_source, to_publication, clock_rejected = interval_residuals(links, observed)
        self.assertEqual(len(links) + sum(rejected.values()), len(finalized))
        if scope.generation == 3:
            self.assertEqual(status, "diagnostic volume limit")
            self.assertFalse(links)
            self.assertEqual(rejected["observer_invalid"], len(finalized))
        elif status:
            # FFmpeg can interleave unrelated log messages inside a hex dump.
            # Subsequent valid lines cannot recover uniqueness for this scope.
            self.assertEqual(status, "diagnostic parse failure")
            self.assertFalse(links)
            self.assertEqual(rejected["observer_invalid"], len(finalized))
        else:
            if identity.segment_seq < 2:
                self.assertGreater(len(links), 0)
                self.assertTrue(from_source)
        if scope.generation == 3 and identity.segment_seq == 0:
            self.assertIsNone(process.poll())
        resource = runtime_sample(process)
        key = (scope.generation, identity.segment_seq)
        self.assessed[key] = observed
        previous = self.assessed.get((scope.generation, identity.segment_seq - 1))
        pts_offsets = [float(packet.presentation_us - dump.pts_display * 1_000_000)
                       for _, dump, packet in links if dump.pts_display is not None]
        print(json.dumps({
            "packet_generation": scope.generation, "segment": identity.segment_seq,
            "accepted": len(links), "rejected": rejected, "clock_rejected": clock_rejected,
            "diagnostic_issue": status, "source_to_diagnostic_receipt": timing.stats(from_source),
            "diagnostic_receipt_to_post_rename": timing.stats(to_publication),
            "final_minus_displayed_demux_pts": timing.stats(pts_offsets),
            "publication_interval_ms": timing.residual(previous, observed) / 1000 if previous else None,
            "recorder_cpu_ms_and_rss_bytes": resource,
        }), flush=True)

    def test_two_recorders_publish_during_capture_and_reconnect_without_utc(self):
        original_popen = subprocess.Popen

        def instrument(command, *args, **kwargs):
            if "-progress" not in command:
                return original_popen(command, *args, **kwargs)
            cwd = kwargs["cwd"]
            camera = cwd.parents[1].name
            scope = Scope(RecordingSession(camera, cwd.name), self.profiles[camera].tag)
            stats_path = self.root / f"{cwd.name}-{camera}-mux.txt"
            before_input = command.index("-i")
            after_copy = command.index("copy") + 1
            command = [*command[:before_input], "-hide_banner", "-loglevel", "info", "-dump", "-hex",
                       *command[before_input:after_copy], *mux_stats_args(stats_path), *command[after_copy:]]
            process = original_popen(command, *args, **dict(kwargs, stderr=subprocess.PIPE))
            byte_limit = 64 if scope.generation == 3 else MAX_LOG_BYTES
            observer = Observer(scope, process.stderr.buffer, max_bytes=byte_limit)
            self.instrumented[scope.session] = process, observer, stats_path
            return process

        try:
            with patch.object(subprocess, "Popen", instrument):
                super().test_two_recorders_publish_during_capture_and_reconnect_without_utc()
        finally:
            for process, observer, stats_path in self.instrumented.values():
                if process.poll() is None:
                    process.kill()
                    process.wait(timeout=5)
                observer.join()
                self.assertFalse(stats_path.exists(), "stream copy unexpectedly produced mux stats")
                print(json.dumps({"observer_generation": observer.scope.generation,
                                  "diagnostic_bytes": observer.bytes_seen,
                                  "diagnostic_lines": observer.lines_seen, "peak_queue_lines": observer.peak_queue,
                                  "observer_parse_ms": round(observer.parse_ns / 1e6, 3),
                                  "retained_records": len(observer.snapshot()[1]),
                                  "diagnostic_issue": observer.snapshot()[0]}), flush=True)
