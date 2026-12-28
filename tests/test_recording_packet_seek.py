"""Packet seek resolution using deterministic evidence and disposable H.264 media."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import FrozenInstanceError, replace
from fractions import Fraction
import gc
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from threading import Event
from time import monotonic
import unittest
from unittest.mock import patch

import test_recording_media as fixtures
from recording_index import SegmentId, UNKNOWN_TIME
from recording_media import MediaHandleBusy, MediaHandleClosed, MediaResourceLimit, RecordingChanged
from recording_media import SeekDomain, SeekRequest, plan_seek
import recording_packet_seek as packet


PLAN = packet.SeekPlan(SegmentId(fixtures.CAM1, fixtures.SESSION_A, 0), SeekDomain.SEGMENT_RELATIVE,
                       0, 0, 2_000_000, None)


def evidence(timestamps=((100, -2, 2, True), (106, 0, 1, None), (102, 2, 4, True),
                         (107, 4, 1, True), (109, 6, 2, None)), duration=11):
    rows = [
        dict(stream_index=0, pts=pts, dts=dts, duration=length, flags="K__" if key else "___",
             pos=20 + order * 5, size=5)
        for order, (pts, dts, length, key) in enumerate(timestamps)
    ]
    return {"streams": [dict(index=0, codec_name="h264", time_base="1/90000", start_pts=100,
                             duration_ts=duration, nb_frames=len(rows))], "packets": rows}


class PacketEvidenceTests(unittest.TestCase):
    def resolve(self, us, data=None, edit=None):
        data = evidence() if data is None else data
        return packet._resolve(json.dumps(data), replace(PLAN, local_position_us=us), (20, 200), edit,
                               len(data["packets"]), monotonic() + 2)

    def test_exact_rational_conversion_and_half_open_bounds(self):
        first = self.resolve(0)
        self.assertEqual((first.origin_pts, first.time_base, first.target_pts), (100, Fraction(1, 90000), 100))
        self.assertEqual(first.difference_us, 0)
        between = self.resolve(23)
        self.assertEqual((between.target_pts, between.target_dts), (102, 2))
        self.assertEqual(between.difference_us, Fraction(-7, 9))
        self.assertEqual(self.resolve(122).target_pts, 109)
        with self.assertRaises(packet.PacketPositionUnrepresentable):
            self.resolve(123)
        exact = evidence()
        exact["streams"][0]["time_base"] = "1/1000000"
        self.assertEqual(self.resolve(2, exact).target_pts, 102)
        with self.assertRaises(packet.PacketPositionUnrepresentable):
            self.resolve(11, exact)

    def test_reordering_and_multiple_keyframes_select_by_pts_and_decode_order(self):
        # The 102 keyframe appears after the 106 target in decode order.
        before = self.resolve(71)
        self.assertEqual((before.target_pts, before.keyframe_pts, before.keyframe_dts), (106, 100, -2))
        after = self.resolve(101)
        self.assertEqual((after.target_pts, after.keyframe_pts, after.keyframe_dts), (109, 107, 4))
        source = evidence()
        for row in source["packets"]:
            row["flags"] = "___"
        with self.assertRaises(packet.NoEligibleKeyframe):
            self.resolve(0, source)

    def test_gap_overlapping_packets_and_edit_evidence(self):
        with self.assertRaises(packet.PacketPositionUnrepresentable):
            self.resolve(95)
        overlap = evidence()
        overlap["packets"][0]["duration"] = 3
        with self.assertRaises(packet.PresentationMappingUnavailable):
            self.resolve(0, overlap)
        with self.assertRaises(packet.PresentationMappingUnavailable):
            self.resolve(0, edit=(Fraction(2), Fraction(2), Fraction(1, 1000)))

    def test_malformed_incomplete_and_unsupported_evidence(self):
        for field, value in (("pts", None), ("dts", "N/A"), ("duration", 0), ("flags", "_D_"),
                             ("pos", 0), ("size", 1000), ("stream_index", 1)):
            with self.subTest(field=field), self.assertRaises(packet.UnsupportedPacketEvidence):
                source = evidence()
                source["packets"][0][field] = value
                self.resolve(0, source)
        for field, value in (("codec_name", "hevc"), ("time_base", "1/0"), ("nb_frames", 6)):
            with self.subTest(field=field), self.assertRaises(packet.UnsupportedPacketEvidence):
                source = evidence()
                source["streams"][0][field] = value
                self.resolve(0, source)
        source = evidence()
        source["streams"][0]["nb_frames"] = packet._MAX_PACKETS + 1
        with self.assertRaises(packet.PacketInspectionLimit):
            self.resolve(0, source)


class PacketAccessTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.RecordingMediaTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)

    def open(self, identity=None):
        return self.fixture.service.open_recording(identity or self.fixture.identity, fixtures.CONTEXT)

    def plan(self, opened, us=0, domain=SeekDomain.SEGMENT_RELATIVE):
        return plan_seek(opened.descriptor, SeekRequest(domain, us))

    def test_closed_handle_incompatible_plan_and_existing_resource_limit(self):
        self.fixture.publish()
        other = replace(self.fixture.identity, segment_seq=1)
        self.fixture.publish(other)
        with self.open() as first, self.open(other) as second:
            selected = self.plan(first)
            for data in (replace(self.plan(second), duration_us=1),
                         replace(selected, local_position_us=1), self.plan(second)):
                with self.assertRaises(packet.SeekPlanMismatch):
                    packet.resolve_packet_seek(first, data)
            with self.assertRaises(MediaResourceLimit):
                self.open()
            with self.assertRaises(packet.PacketMediaUnavailable):
                packet.resolve_packet_seek("path.mp4", selected)
        with self.assertRaises(MediaHandleClosed):
            packet.resolve_packet_seek(first, selected)
        with self.open() as reopened:
            self.assertEqual(self.plan(reopened), selected)
            with self.assertRaises(packet.SeekPlanMismatch):
                packet.resolve_packet_seek(reopened, selected)

    def test_borrow_is_exclusive_and_restores_position_on_error(self):
        self.fixture.publish()
        entering, release = Event(), Event()

        def borrow(opened):
            with opened._borrow_media() as (stream, _):
                stream.read(4)
                entering.set()
                if not release.wait(5):
                    raise AssertionError("fixture borrow was not released")
                raise RuntimeError("fixture failure")

        with self.open() as opened, ThreadPoolExecutor(max_workers=1) as pool:
            opened._media_stream().seek(2)
            task = pool.submit(borrow, opened)
            try:
                self.assertTrue(entering.wait(3))
                with self.assertRaises(MediaHandleBusy):
                    packet.resolve_packet_seek(opened, self.plan(opened))
            finally:
                release.set()
            with self.assertRaisesRegex(RuntimeError, "fixture failure"):
                task.result(5)
            self.assertEqual(opened._media_stream().tell(), 2)

    def test_subprocess_output_and_timeout_limits_release_stream(self):
        self.fixture.publish()
        native = packet._probe_output
        for code, error in (("import time; time.sleep(10)", packet.PacketInspectionTimeout),
                            ("import sys; sys.stdout.buffer.write(bytes(65536))", packet.PacketInspectionLimit),
                            ("raise SystemExit(2)", packet.PacketProbeUnavailable)):
            with self.subTest(error=error), self.open() as opened:
                opened._media_stream().seek(3)
                limit = 0.5 if error is packet.PacketInspectionTimeout else 4
                with patch.object(packet, "_MAX_OUTPUT", 1024), self.assertRaises(error):
                    with opened._borrow_media() as (stream, _):
                        started = monotonic()
                        native([sys.executable, "-c", code], stream, started + limit)
                self.assertEqual(opened._media_stream().tell(), 3)
                self.assertLess(monotonic() - started, limit + 2)

    def test_malformed_container_fails_before_spawn(self):
        self.fixture.publish()
        with self.open() as opened, patch.object(packet, "_probe_output") as probe:
            opened._media_stream().seek(2)
            with self.assertRaises(packet.UnsupportedPacketEvidence):
                packet.resolve_packet_seek(opened, self.plan(opened))
            probe.assert_not_called()
            self.assertEqual(opened._media_stream().tell(), 2)

    @unittest.skipIf(os.name == "nt", "Windows prevents a concurrent writer through handle sharing")
    def test_changed_open_file_invalidates_evidence(self):
        path = self.fixture.publish()
        with self.open() as opened:
            with path.open("ab") as writer:
                writer.write(b"x")
            with self.assertRaises(RecordingChanged):
                packet.resolve_packet_seek(opened, self.plan(opened))

    def generate(self, name, options):
        path = self.fixture.root / f"{name}.mp4"
        subprocess.run([fixtures.FFMPEG, "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=96x64:r=5:d=2",
                        "-c:v", "libx264", "-g", "5", "-sc_threshold", "0", *options, str(path)],
                       check=True, capture_output=True, timeout=15)
        return path

    def independent_probe(self, path):
        result = subprocess.run([fixtures.FFPROBE, "-v", "error", "-select_streams", "v:0",
                                 "-show_packets", "-show_streams", "-of", "json", str(path)],
                                check=True, capture_output=True, timeout=15)
        return json.loads(result.stdout)

    def frame_hashes(self, path, *options):
        data = subprocess.run([fixtures.FFMPEG, "-v", "error", *options, "-i", str(path),
                               "-map", "0:v:0", "-f", "framehash", "-"],
                              check=True, capture_output=True, timeout=15).stdout
        return [line.rsplit(b",", 1)[-1].strip() for line in data.splitlines() if not line.startswith(b"#")]

    @unittest.skipUnless(fixtures.FFMPEG and fixtures.FFPROBE, "FFmpeg and FFprobe required")
    def test_real_h264_origins_reordering_moov_layouts_and_anchor_decode(self):
        examples = (
            ("fast", ["-bf", "0", "-movflags", "+faststart"], 0, False, True),
            ("tail", ["-bf", "2"], 0, True, False),
            ("offset", ["-bf", "2", "-output_ts_offset", "2"], 20480, True, False),
        )
        for seq, (name, options, origin, reordered, fast) in enumerate(examples):
            with self.subTest(name=name):
                path = self.generate(name, options)
                contents = path.read_bytes()
                self.assertEqual(contents.index(b"moov") < contents.index(b"mdat"), fast)
                identity = replace(self.fixture.identity, segment_seq=seq)
                self.fixture.publish(identity, contents=contents)
                evidence = self.independent_probe(path)
                rows = evidence["packets"]
                self.assertEqual(int(evidence["streams"][0]["start_pts"]), origin)
                self.assertEqual(any(x["pts"] > y["pts"] for x, y in zip(rows, rows[1:])), reordered)
                with self.open(identity) as opened:
                    plan = self.plan(opened, 5_450_000, SeekDomain.SESSION_RELATIVE)
                    opened._media_stream().seek(17)
                    started = monotonic()
                    result = packet.resolve_packet_seek(opened, plan, ffprobe=fixtures.FFPROBE)
                    elapsed = monotonic() - started
                    self.assertEqual(opened._media_stream().tell(), 17)
                    self.assertEqual(opened.descriptor.capture, UNKNOWN_TIME)
                    with self.assertRaises(FrozenInstanceError):
                        result.origin_pts = 999
                target = next(row for row in rows if row["pts"] == origin + 14336)
                anchor = next(row for row in rows if row["pts"] == origin + 10240 and "K" in row["flags"])
                self.assertEqual((result.target_pts, result.target_dts), (target["pts"], target["dts"]))
                self.assertEqual((result.keyframe_pts, result.keyframe_dts), (anchor["pts"], anchor["dts"]))
                self.assertEqual(result.difference_us, -50_000)
                if reordered:
                    self.assertEqual(self.frame_hashes(path, "-ss", "1")[0], self.frame_hashes(path)[5])
                print(f"Packet MP4 {name}: request 1450000 us, base {result.time_base}, origin {result.origin_pts}, "
                      f"target {result.target_pts}, key {result.keyframe_pts}, {elapsed * 1000:.2f} ms")

    @unittest.skipUnless(fixtures.FFMPEG and fixtures.FFPROBE, "FFmpeg and FFprobe required")
    def test_repeated_fd_only_inspection_and_no_held_sqlite_read(self):
        path = self.generate("repeat", ["-bf", "0"])
        self.fixture.publish(contents=path.read_bytes())
        original = packet._probe_output

        def inspect(args, stream, deadline):
            self.assertEqual(args[args.index("-protocol_whitelist") + 1], "fd")
            self.assertEqual(args[args.index("-enable_drefs") + 1], "0")
            self.assertEqual(args[-3:], ["-fd", "0", "fd:"])
            self.assertEqual(stream.fileno(), opened._media_stream().fileno())
            with closing(sqlite3.connect(self.fixture.index.database_path, timeout=0)) as lock:
                lock.execute("BEGIN EXCLUSIVE")
                return original(args, stream, deadline)

        with self.open() as opened, patch.object(packet, "_probe_output", inspect):
            plan = self.plan(opened)
            opened._media_stream().seek(7)
            packet.resolve_packet_seek(opened, plan, ffprobe=fixtures.FFPROBE)
            gc.collect()
            before = fixtures.process_handles()
            started = monotonic()
            with patch.object(Path, "open", side_effect=AssertionError("recording path reopened")):
                for _ in range(16):
                    self.assertEqual(packet.resolve_packet_seek(opened, plan, ffprobe=fixtures.FFPROBE).target_pts, 0)
            elapsed = monotonic() - started
            gc.collect()
            after = fixtures.process_handles()
            self.assertEqual(opened._media_stream().tell(), 7)
            if before is not None:
                self.assertEqual(before, after)
            print(f"16 descriptor-only FFprobe inspections in {elapsed:.3f} s; process handles/fds {before} -> {after}")

    @unittest.skipUnless(fixtures.FFMPEG and fixtures.FFPROBE, "FFmpeg and FFprobe required")
    def test_generated_variable_packet_spacing_uses_reported_duration(self):
        path = self.generate("vfr", ["-bf", "0", "-vf", r"select=not(eq(n\,2))", "-fps_mode", "vfr"])
        self.fixture.publish(contents=path.read_bytes())
        rows = self.independent_probe(path)["packets"]
        self.assertGreater(len({row["duration"] for row in rows}), 1)
        with self.open() as opened:
            result = packet.resolve_packet_seek(opened, self.plan(opened, 500_000), ffprobe=fixtures.FFPROBE)
        self.assertEqual((result.target_pts, result.keyframe_pts, result.difference_us),
                         (rows[1]["pts"], rows[0]["pts"], -300_000))

    @unittest.skipUnless(fixtures.FFMPEG and fixtures.FFPROBE, "FFmpeg and FFprobe required")
    def test_unsupported_edit_in_generated_mp4_and_missing_executable(self):
        path = self.generate("edited", ["-bf", "2"])
        contents = bytearray(path.read_bytes())
        rate = contents.index(b"elst") + 20
        self.assertEqual(contents[rate:rate + 4], b"\0\1\0\0")
        contents[rate:rate + 4] = b"\0\0\0\0"
        self.fixture.publish(contents=contents)
        with self.open() as opened, self.assertRaises(packet.UnsupportedPacketEvidence):
            packet.resolve_packet_seek(opened, self.plan(opened))
        other = replace(self.fixture.identity, segment_seq=1)
        self.fixture.publish(other, contents=path.read_bytes())
        with self.open(other) as opened:
            opened._media_stream().seek(12)
            missing = str(self.fixture.root / "missing-ffprobe")
            with self.assertRaises(packet.PacketProbeUnavailable) as error:
                packet.resolve_packet_seek(opened, self.plan(opened), ffprobe=missing)
            self.assertNotIn(missing, str(error.exception))
            self.assertEqual(opened._media_stream().tell(), 12)
