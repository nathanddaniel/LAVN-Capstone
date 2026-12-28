"""Bounded managed-handle verification against continuous synthetic decoding."""

from contextlib import closing
from dataclasses import FrozenInstanceError, replace
from fractions import Fraction
import gc
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from time import monotonic
import unittest
from unittest.mock import patch

import test_recording_media as media_fixtures
import test_recording_packet_seek as packet_fixtures

import recording_decoder as decoder
from recording import PublishedRecording, StructuralEvidence, file_snapshot
from recording_index import UNKNOWN_TIME
from recording_media import MediaHandleClosed, RecordingChanged
from recording_packet_seek import PacketSeekResolution, resolve_packet_seek


_DIGEST = b"a" * 64
_HEADER = b"#format: frame checksums\n#hash: SHA256\n#tb 0: 1/90000\n"


def _row(pts, digest=_DIGEST):
    return f"0,{pts},{pts},3003,256,".encode() + digest + b"\n"


def _resolution(identity=None):
    return PacketSeekResolution(identity or packet_fixtures.PLAN.identity, 240_000, 0, Fraction(1, 90_000),
                                6_006, 90_000, 27_027, 21_021, 24_024, 18_018, Fraction(-644, 9))


class DecoderEvidenceTests(unittest.TestCase):
    def test_seek_argument_subtracts_origin_and_floors_fractional_microseconds(self):
        resolution = _resolution()
        self.assertEqual(decoder._seek_argument(resolution), (200_200, "0.200200"))
        fractional = replace(resolution, keyframe_pts=24_025)
        self.assertEqual(decoder._seek_argument(fractional), (200_211, "0.200211"))
        self.assertEqual(decoder._seek_argument(replace(resolution, keyframe_pts=6006)), (0, "0.000000"))
        with self.assertRaises(decoder.DecoderTimestampError):
            decoder._seek_argument(replace(resolution, keyframe_pts=6005))

    def test_affirmative_exact_target_is_required(self):
        resolution = _resolution()
        with self.assertRaises(decoder.DecoderNoFrames):
            decoder._frame_evidence(_HEADER, resolution)
        with self.assertRaises(decoder.DecoderTargetNotReached):
            decoder._frame_evidence(_HEADER + _row(24_024) + _row(30_030), resolution)
        data = _HEADER + _row(24_024, b"c" * 64) + _row(27_027)
        self.assertEqual(decoder._frame_evidence(data, resolution), (27_027, _DIGEST.decode(), 2))
        with patch.object(decoder, "_MAX_FRAMES", 1), self.assertRaises(decoder.DecoderResourceLimit):
            decoder._frame_evidence(data, resolution)

    def test_malformed_or_unexpected_frame_timestamps_fail_closed(self):
        resolution = _resolution()
        for data in (_HEADER + _row(24_024, b"not-a-hash"),
                     _HEADER + b"#tb 0: 1/90000\n" + _row(24_024),
                     _HEADER.replace(b"SHA256", b"MD5") + _row(24_024)):
            with self.assertRaises(decoder.DecoderOutputInvalid):
                decoder._frame_evidence(data, resolution)
        for data in (_HEADER + _row(27_027),
                     _HEADER + _row(24_024) + _row(24_024),
                     _HEADER + _row(24_024) + _row(27_027) + _row(30_030),
                     _HEADER.replace(b"90000", b"1000") + _row(24_024)):
            with self.assertRaises(decoder.DecoderTimestampError):
                decoder._frame_evidence(data, resolution)


class DecoderAccessTests(unittest.TestCase):
    def setUp(self):
        self.media = packet_fixtures.PacketAccessTests()
        self.media.setUp()
        self.addCleanup(self.media.doCleanups)
        self.fixture = self.media.fixture

    def _mock_resolution(self, opened):
        result = _resolution(opened.descriptor.identity)
        object.__setattr__(result, "_descriptor", opened.descriptor)
        return result

    def test_only_evidence_issued_for_the_current_open_is_accepted(self):
        self.fixture.publish()
        with self.media.open() as opened:
            resolution = self._mock_resolution(opened)
            for unissued in (_resolution(), replace(resolution), replace(resolution, target_pts=30_030)):
                with self.assertRaises(decoder.DecoderResolutionMismatch):
                    decoder.verify_decoded_target(opened, unissued)
            with self.assertRaises(decoder.DecoderMediaUnavailable):
                decoder.verify_decoded_target("fixture.mp4", resolution)
        with self.assertRaises(MediaHandleClosed):
            decoder.verify_decoded_target(opened, resolution)
        with self.media.open() as reopened, self.assertRaises(decoder.DecoderResolutionMismatch):
            decoder.verify_decoded_target(reopened, resolution)

    def test_success_and_subprocess_failures_restore_cursor(self):
        self.fixture.publish()
        success = _HEADER + _row(24_024) + _row(27_027)
        cases = (
            (f"import sys; sys.stdout.buffer.write({success!r})", None),
            (f"import sys; sys.stdout.buffer.write({_HEADER!r})", decoder.DecoderNoFrames),
            ("import time; time.sleep(10)", decoder.DecoderTimeout),
            ("import sys; sys.stdout.buffer.write(bytes(300000))", decoder.DecoderResourceLimit),
            ("import sys; sys.exit(2)", decoder.DecoderFailed),
            ("import sys; sys.exit('Protocol not found: sample private URL')", decoder.DecoderRuntimeUnsupported),
        )
        with self.media.open() as opened:
            resolution = self._mock_resolution(opened)
            for code, error in cases:
                with self.subTest(error=error):
                    opened._media_stream().seek(3)
                    started = monotonic()
                    timeout = 0.5 if error is decoder.DecoderTimeout else 4
                    with patch.object(decoder, "_decode_command", return_value=[sys.executable, "-c", code]), \
                            patch.object(decoder, "_TIMEOUT", timeout):
                        if error is None:
                            self.assertEqual(decoder.verify_decoded_target(opened, resolution).actual_target_pts, 27_027)
                        else:
                            with self.assertRaises(error) as raised:
                                decoder.verify_decoded_target(opened, resolution)
                            self.assertNotIn("private URL", str(raised.exception))
                    self.assertEqual(opened._media_stream().tell(), 3)
                    self.assertLess(monotonic() - started, timeout + 2)

    @unittest.skipIf(os.name == "nt", "Windows prevents a concurrent writer through handle sharing")
    def test_snapshot_is_checked_after_successful_child_output(self):
        path = self.fixture.publish()
        with self.media.open() as opened:
            resolution = self._mock_resolution(opened)

            def change_file(*_):
                with path.open("ab") as stream:
                    stream.write(b"x")
                return _HEADER + _row(24_024) + _row(27_027)

            with patch.object(decoder, "_decode_output", side_effect=change_file), self.assertRaises(RecordingChanged):
                decoder.verify_decoded_target(opened, resolution)

    def publish(self, path, seq=0, duration_us=2_000_000):
        identity = replace(self.fixture.identity, segment_seq=seq)
        finalized = self.fixture.root / identity.relative_path
        finalized.parent.mkdir(parents=True, exist_ok=True)
        finalized.write_bytes(path.read_bytes())
        end = f"{duration_us // 1_000_000}.{duration_us % 1_000_000:06d}"
        manifest = f"segment-{seq:06d}.mp4,0,{end}\n"
        self.fixture.index.register_publication(PublishedRecording(
            *identity.key(), identity.relative_path, manifest, 123,
            StructuralEvidence(duration_us, file_snapshot(finalized.lstat())),
        ))
        return identity

    def continuous(self, path):
        result = subprocess.run(
            [media_fixtures.FFMPEG, "-v", "error", "-copyts", "-i", str(path), "-map", "0:v:0",
             "-fps_mode", "passthrough", "-enc_time_base", "demux", "-c:v", "rawvideo",
             "-threads:v", "1", "-avoid_negative_ts", "disabled", "-f", "framehash", "-hash", "sha256", "pipe:1"],
            check=True, capture_output=True, timeout=20,
        )
        rows = [line.split(b",") for line in result.stdout.splitlines() if not line.startswith(b"#")]
        return {int(row[2]): row[-1].strip().decode("ascii") for row in rows}

    def resolved(self, opened, us):
        return resolve_packet_seek(opened, self.media.plan(opened, us), ffprobe=media_fixtures.FFPROBE)

    def assert_target(self, opened, resolution, reference):
        result = decoder.verify_decoded_target(opened, resolution, ffmpeg=media_fixtures.FFMPEG)
        self.assertEqual(result.actual_target_pts, resolution.target_pts)
        self.assertEqual(result.target_frame_sha256, reference[resolution.target_pts])
        self.assertEqual(result.keyframe_pts, resolution.keyframe_pts)
        self.assertGreater(result.frames_inspected, 0)
        return result

    @unittest.skipUnless(media_fixtures.FFMPEG and media_fixtures.FFPROBE, "FFmpeg and FFprobe required")
    def test_generated_origins_b_frames_variable_spacing_and_moov_layout(self):
        examples = (
            ("fast", ["-bf", "0", "-movflags", "+faststart"], 1_450_000, 0, 14_336, 10_240, 3, True),
            ("tail", ["-bf", "2"], 1_450_000, 0, 14_336, 10_240, 3, False),
            ("offset", ["-bf", "2", "-output_ts_offset", "2"], 1_450_000, 20_480, 34_816, 30_720, 3, False),
            ("vfr", ["-bf", "0", "-vf", r"select=not(eq(n\,2))", "-fps_mode", "vfr"],
             500_000, 0, 2048, 0, 2, False),
        )
        for seq, (name, options, us, origin, target, anchor, frames, fast) in enumerate(examples):
            with self.subTest(name=name):
                path = self.media.generate(name, options)
                data = path.read_bytes()
                self.assertEqual(data.index(b"moov") < data.index(b"mdat"), fast)
                identity = self.publish(path, seq)
                reference = self.continuous(path)
                with self.media.open(identity) as opened:
                    resolution = self.resolved(opened, us)
                    opened._media_stream().seek(17)
                    started = monotonic()
                    result = self.assert_target(opened, resolution, reference)
                    elapsed = monotonic() - started
                    self.assertEqual(opened._media_stream().tell(), 17)
                    self.assertEqual(opened.descriptor.capture, UNKNOWN_TIME)
                with self.assertRaises(FrozenInstanceError):
                    result.actual_target_pts = 0
                self.assertEqual((result.origin_pts, result.actual_target_pts, result.keyframe_pts,
                                  result.frames_inspected), (origin, target, anchor, frames))
                print(f"Decoder {name}: requested {us} us, anchor {anchor}, target {target}, "
                      f"{frames} output frames, {elapsed * 1000:.2f} ms, continuous hash matched")

    @unittest.skipUnless(media_fixtures.FFMPEG and media_fixtures.FFPROBE, "FFmpeg and FFprobe required")
    def test_absolute_nonzero_origin_seek_exits_zero_without_frames(self):
        path = self.media.generate("absolute", ["-bf", "2", "-output_ts_offset", "2"])
        self.publish(path)
        with self.media.open() as opened:
            resolution = self.resolved(opened, 1_450_000)
            self.assertEqual((resolution.origin_pts, resolution.keyframe_pts, resolution.target_pts),
                             (20_480, 30_720, 34_816))
            opened._media_stream().seek(13)
            wrong = decoder._decode_command(media_fixtures.FFMPEG, "3.000000", resolution.target_pts)
            wrong[wrong.index("-seek_timestamp") + 1] = "1"
            with patch.object(decoder, "_decode_command", return_value=wrong), self.assertRaises(decoder.DecoderNoFrames):
                decoder.verify_decoded_target(opened, resolution, ffmpeg=media_fixtures.FFMPEG)
            self.assertEqual(opened._media_stream().tell(), 13)
            corrected = self.assert_target(opened, resolution, self.continuous(path))
            self.assertEqual(corrected.seek_argument_us, 1_000_000)

    @unittest.skipUnless(media_fixtures.FFMPEG and media_fixtures.FFPROBE, "FFmpeg and FFprobe required")
    def test_stream_copy_segments_at_90000_ticks(self):
        root = self.fixture.root
        source = root / "source.mp4"
        subprocess.run([media_fixtures.FFMPEG, "-v", "error", "-f", "lavfi", "-i",
                        "testsrc2=s=96x64:r=30000/1001:d=62", "-an", "-c:v", "libx264",
                        "-g", "60", "-sc_threshold", "0", "-bf", "2", "-video_track_timescale", "90000", str(source)],
                       check=True, capture_output=True, timeout=20)
        subprocess.run([media_fixtures.FFMPEG, "-v", "error", "-i", str(source), "-map", "0:v:0",
                        "-c", "copy", "-f", "segment", "-segment_time", "30", "-reset_timestamps", "1",
                        "-segment_format_options", "video_track_timescale=90000", str(root / "part-%03d.mp4")],
                       check=True, capture_output=True, timeout=20)
        for seq, (origin, anchor, target) in enumerate(((6006, 186186, 195195), (0, 180180, 189189))):
            with self.subTest(seq=seq):
                path = root / f"part-{seq:03d}.mp4"
                stream, = self.media.independent_probe(path)["streams"]
                self.assertEqual((stream["time_base"], stream["duration_ts"], int(stream["nb_frames"])),
                                 ("1/90000", 2_702_700, 900))
                identity = self.publish(path, seq, 30_030_000)
                with self.media.open(identity) as opened:
                    resolution = self.resolved(opened, 2_110_000)
                    result = self.assert_target(opened, resolution, self.continuous(path))
                self.assertEqual((result.origin_pts, result.keyframe_pts, result.actual_target_pts,
                                  result.frames_inspected), (origin, anchor, target, 4))
                print(f"Decoder 30.030 s stream-copy segment {seq}: origin {origin}, anchor {anchor}, "
                      f"target {target}, continuous hash matched")

    @unittest.skipUnless(media_fixtures.FFMPEG and media_fixtures.FFPROBE, "FFmpeg and FFprobe required")
    def test_generated_fractional_microsecond_anchor(self):
        path = self.fixture.root / "fractional.mp4"
        subprocess.run([media_fixtures.FFMPEG, "-v", "error", "-f", "lavfi", "-i",
                        "testsrc2=s=96x64:r=30000/1001", "-frames:v", "60",
                        "-c:v", "libx264", "-g", "17", "-sc_threshold", "0", "-bf", "2",
                        "-video_track_timescale", "90000", str(path)],
                       check=True, capture_output=True, timeout=20)
        self.publish(path, duration_us=2_002_000)
        with self.media.open() as opened:
            resolution = self.resolved(opened, 640_000)
            result = self.assert_target(opened, resolution, self.continuous(path))
            with patch.object(decoder, "_MAX_PIXELS", 1), self.assertRaises(decoder.DecoderResourceLimit):
                decoder.verify_decoded_target(opened, resolution, ffmpeg=media_fixtures.FFMPEG)
        self.assertEqual((result.keyframe_pts, result.actual_target_pts, result.seek_argument_us),
                         (51_051, 57_057, 567_233))

    @unittest.skipUnless(media_fixtures.FFMPEG and media_fixtures.FFPROBE, "FFmpeg and FFprobe required")
    def test_repeated_decoding_uses_only_the_descriptor_and_no_sqlite_transaction(self):
        path = self.media.generate("repeat", ["-bf", "2"])
        self.publish(path)
        original = decoder._decode_output

        def inspect(args, stream, deadline):
            self.assertEqual(stream.fileno(), opened._media_stream().fileno())
            self.assertEqual(args[args.index("-protocol_whitelist") + 1], "fd")
            self.assertEqual(args[args.index("-enable_drefs") + 1], "0")
            self.assertEqual(args[args.index("-i") - 2:args.index("-i") + 2], ["-fd", "0", "-i", "fd:"])
            self.assertNotIn(str(self.fixture.root), " ".join(args))
            with closing(sqlite3.connect(self.fixture.index.database_path, timeout=0)) as lock:
                lock.execute("BEGIN EXCLUSIVE")
                return original(args, stream, deadline)

        reference = self.continuous(path)
        with self.media.open() as opened, patch.object(decoder, "_decode_output", side_effect=inspect):
            resolution = self.resolved(opened, 1_450_000)
            opened._media_stream().seek(5)
            self.assert_target(opened, resolution, reference)
            gc.collect()
            before = media_fixtures.process_handles()
            started = monotonic()
            with patch.object(Path, "open", side_effect=AssertionError("recording path reopened")):
                for _ in range(16):
                    self.assert_target(opened, resolution, reference)
            elapsed = monotonic() - started
            gc.collect()
            after = media_fixtures.process_handles()
            self.assertEqual(opened._media_stream().tell(), 5)
            if before is not None:
                self.assertEqual(before, after)
            print(f"16 descriptor-only target decodes in {elapsed:.3f} s; process handles/fds {before} -> {after}")
