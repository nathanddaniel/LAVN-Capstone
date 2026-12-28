"""P2 timing-model checks for the CLP-1 / STO-1 recording foundation."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from fractions import Fraction
import json
from pathlib import Path
from queue import Queue
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic, monotonic_ns, time_ns
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from recording import RecordingConfig, RecordingSession as RecorderSession, RecordingStore, SEGMENT_SECONDS
from recording_metadata import (
    ClockObservation, ClockPolicy, Confidence, ManifestSegment, PresentationMatch, ProgressSample,
    PublishedSegment, RecordingSession, RecordingTime, TerminalEvidence, TimingIssue, TimingSource,
    estimate_finalized_segment, estimate_legacy_segment, estimate_session, parse_manifest,
    parse_manifest_prefix, parse_manifest_row, parse_progress_record, recover_manifest_rows, utc_microseconds,
)


def session(number):
    return RecordingSession("camera-01", f"20261225T120000000000Z-{number:032x}")


class RecordingMetadataTests(unittest.TestCase):
    def setUp(self):
        self.session = session(1)
        self.rows = parse_manifest(self.session, "segment-000000.mp4,0,1.500000\n"
                                   "segment-000001.mp4,1.500000,3.000000\n")
        self.durations = (1_500_000, 1_500_000)
        self.origin = self.session.created_utc_us + 10_000_000
        self.samples = tuple(ProgressSample(self.session, ClockObservation(self.origin + stamp, stamp),
                                            stamp // 100_000, stamp, stamp == 3_000_000)
                             for stamp in (500_000, 1_500_000, 3_000_000))
        self.policy = ClockPolicy(1_000_000, 5_000, 10_000, 50_000)

    def assert_unknown(self, samples, issue, *, rows=None, durations=None):
        result = estimate_session(rows or self.rows, durations or self.durations, samples, self.policy)
        self.assertTrue(result)
        for item in result:
            self.assertIs(item.recording_time.confidence, Confidence.UNKNOWN)
            self.assertIs(item.recording_time.issue, issue)
            self.assertIsNone(item.recording_time.start_utc_us)
            self.assertIsNone(item.recording_time.end_utc_us)
            self.assertIsNone(item.recording_time.uncertainty_us)

    def test_csv_preserves_exact_offsets_and_variable_lengths(self):
        rows = parse_manifest(self.session, '"segment-000000.mp4",0.010001,2.100002\r\n'
                              "segment-000001.mp4,2.100002,2.200007\r\n")
        self.assertEqual([(row.media_start_us, row.media_end_us) for row in rows],
                         [(10_001, 2_100_002), (2_100_002, 2_200_007)])

    def test_invalid_or_incomplete_csv_rows(self):
        for line in (
            "segment-000000.mp4,0,2", "segment-000000.mp4,0,2,extra\n", "segment-000000.mp4,0,\n",
            "segment-000000.mp4,-1,2\n", "segment-000000.mp4,0,NaN\n", "segment-000000.mp4,0,inf\n",
            "segment-000000.mp4,2,2\n", "segment-000000.mp4,3,2\n", "segment-000000.mp4,0,0.0000001\n",
            '"segment-000000.mp4,0,2\n', '"segment-000000.mp4"junk,0,2\n',
        ):
            with self.subTest(line=line), self.assertRaises(ValueError):
                parse_manifest_row(self.session, line)

    def test_invalid_identity_and_noncanonical_filenames(self):
        for camera, identifier in (("../camera", self.session.session_id), ("cam", "../session"),
                                   ("cam", "20260230T000000000000Z-" + "a" * 32)):
            with self.subTest(camera=camera, identifier=identifier), self.assertRaises(ValueError):
                RecordingSession(camera, identifier)
        for name in ("../segment-000000.mp4", "segment-0000000.mp4", "segment-000000.mkv", "segment--00001.mp4"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                parse_manifest_row(self.session, f"{name},0,1\n")
        for sequence in (-1, True, 1.0, 10**18):
            with self.subTest(sequence=sequence), self.assertRaises(ValueError):
                ManifestSegment(self.session, sequence, 0, 1)

    def test_manifest_rejects_duplicate_missing_and_reset_rows(self):
        for sequence, start in ((0, 2), (2, 2), (1, 0), (1, 1)):
            with self.subTest(sequence=sequence, start=start), self.assertRaises(ValueError):
                parse_manifest(self.session, "segment-000000.mp4,0,2\n"
                               f"segment-{sequence:06d}.mp4,{start},3\n")
        self.assert_unknown(self.samples, TimingIssue.MANIFEST_TIMELINE,
                            rows=(self.rows[0], replace(self.rows[1], media_start_us=0)))

    def test_progress_requires_complete_blocks_and_handles_unavailable_time(self):
        clock = self.samples[0].clock
        block = ["frame=5\n", "out_time_us=500000\n", "progress=continue\n"]
        self.assertEqual(parse_progress_record(self.session, block, clock), self.samples[0])
        self.assertIsNone(parse_progress_record(self.session, ["frame=0\n", "out_time_us=N/A\n",
                                                              "progress=continue\n"], clock).out_time_us)
        for partial in (block[:-1], block[1:], block + block, block[:2] + [block[0], block[2]],
                        block[:2] + ["progress=continue"],
                        [block[0], "out_time_us=oops", block[2]]):
            with self.subTest(block=partial), self.assertRaises(ValueError):
                parse_progress_record(self.session, partial, clock)

    def test_utc_normalization_requires_timezone_and_preserves_microseconds(self):
        local = datetime(2026, 12, 25, 7, 0, 0, 123, tzinfo=timezone(-timedelta(hours=5)))
        self.assertEqual(utc_microseconds(local), self.session.created_utc_us + 123)
        with self.assertRaises(ValueError):
            utc_microseconds(local.replace(tzinfo=None))

    def test_anchored_estimates_keep_provenance_and_unbounded_uncertainty(self):
        metadata = estimate_session(self.rows, self.durations, self.samples, self.policy)
        self.assertEqual([row.media_duration_us for row in metadata], list(self.durations))
        for row, source in zip(metadata, self.rows):
            time = row.recording_time
            self.assertIs(time.confidence, Confidence.SERVER_ESTIMATED)
            self.assertIs(time.provenance, TimingSource.PACED_PROGRESS)
            self.assertEqual((time.start_utc_us, time.end_utc_us),
                             (self.origin + source.media_start_us, self.origin + source.media_end_us))
            self.assertIsNone(time.uncertainty_us)

    def test_missing_timing_or_terminal_evidence_is_unknown(self):
        for samples in ((), self.samples[:2], self.samples[:2] + (replace(self.samples[-1], terminal=False),),
                        (replace(self.samples[0], out_time_us=None),) + self.samples[1:]):
            self.assert_unknown(samples, TimingIssue.INSUFFICIENT)

    def test_inconsistent_media_duration_and_terminal_progress_are_rejected(self):
        self.assert_unknown(self.samples, TimingIssue.MEDIA_MISMATCH, durations=(1_200_000, 1_500_000))
        self.assert_unknown(self.samples[:2] + (replace(self.samples[-1], out_time_us=2_800_000),),
                            TimingIssue.MEDIA_MISMATCH)

    def test_clock_jump_and_nonpaced_progress_are_rejected(self):
        middle = self.samples[1]
        wall_jump = replace(middle.clock, utc_us=middle.clock.utc_us + 1_000_000)
        self.assert_unknown((self.samples[0], replace(middle, clock=wall_jump), self.samples[-1]),
                            TimingIssue.CLOCK_JUMP)
        self.assert_unknown((self.samples[0], replace(middle, out_time_us=800_000), self.samples[-1]),
                            TimingIssue.NOT_PACED)
        burst = tuple(replace(sample, clock=ClockObservation(self.origin + step, step))
                      for step, sample in enumerate(self.samples))
        self.assert_unknown(burst, TimingIssue.NOT_PACED)

    def test_progress_reset_is_rejected_instead_of_splicing_epochs(self):
        self.assert_unknown((self.samples[0], replace(self.samples[1], out_time_us=100_000), self.samples[-1]),
                            TimingIssue.TIMELINE_RESET)
        self.assert_unknown((self.samples[0], replace(self.samples[1], frame_count=1), self.samples[-1]),
                            TimingIssue.TIMELINE_RESET)

    def test_reconnect_needs_observations_from_the_new_session(self):
        second = session(2)
        rows = tuple(replace(row, session=second) for row in self.rows)
        self.assert_unknown(self.samples, TimingIssue.SESSION_MISMATCH, rows=rows)
        fresh = tuple(replace(sample, session=second) for sample in self.samples)
        results = estimate_session(rows, self.durations, fresh, self.policy)
        self.assertTrue(all(row.recording_time.confidence is Confidence.SERVER_ESTIMATED for row in results))

    def test_legacy_is_explicit_and_does_not_claim_known_uncertainty(self):
        metadata = estimate_legacy_segment(self.rows[1], self.durations[1], media_tolerance_us=5_000)
        self.assertIs(metadata.recording_time.confidence, Confidence.LEGACY_ESTIMATED)
        self.assertEqual(metadata.recording_time.start_utc_us, self.session.created_utc_us + 1_500_000)
        self.assertIsNone(metadata.recording_time.uncertainty_us)
        invalid = estimate_legacy_segment(self.rows[1], 100_000, media_tolerance_us=5_000)
        self.assertIs(invalid.recording_time.confidence, Confidence.UNKNOWN)

    def test_model_rejects_unsupported_capture_precision(self):
        with self.assertRaises(TypeError):
            RecordingTime(Confidence.SERVER_ESTIMATED, TimingSource.PACED_PROGRESS,
                          100, 200, uncertainty_us=10)
        with self.assertRaises(ValueError):
            RecordingTime("verified_capture", TimingSource.PACED_PROGRESS, 100, 200)
        with self.assertRaises(ValueError):
            RecordingTime(Confidence.UNKNOWN, TimingSource.UNAVAILABLE, 100, 200, TimingIssue.INSUFFICIENT)


class ManifestRecoveryTests(unittest.TestCase):
    def test_recovery_keeps_exact_offsets_across_ordinary_overlaps_and_jumps(self):
        identity = session(1)
        for start, end, strict in (
            ("2", "4", True),
            ("1.950011", "3.950011", False),
            ("0.500000", "2.500000", False),
            ("2.340911", "4.340911", True),
            ("2.383612", "4.383612", True),
        ):
            with self.subTest(start=start):
                first = "segment-000000.mp4,0,2\n"
                second = f"segment-000001.mp4,{start},{end}\n"
                recovered = recover_manifest_rows(identity, first + second)
                self.assertEqual(recovered.rows, {0: parse_manifest_row(identity, first),
                                                  1: parse_manifest_row(identity, second)})
                self.assertIsNone(recovered.reset_from_sequence)
                if strict:
                    self.assertEqual(parse_manifest(identity, first + second), tuple(recovered.rows.values()))
                else:
                    for parser in (parse_manifest, parse_manifest_prefix):
                        with self.assertRaisesRegex(ValueError, "overlaps or resets"):
                            parser(identity, first + second)

    def test_malformed_missing_and_unfinished_rows_leave_other_sequences_intact(self):
        identity = session(1)
        text = ('segment-000000.mp4,0,2\r\n"segment-000001.mp4",8,2\n'
                'segment-000003.mp4,bad,8\n../segment-000004.mp4,8,10\n'
                'segment-000005.mp4,10,12\nsegment-000005.mp4,10,99')
        recovered = recover_manifest_rows(identity, text)
        self.assertEqual(set(recovered.rows), {0, 5})
        self.assertEqual(recovered.rows[5].media_end_us, 12_000_000)
        self.assertEqual(recovered.rejected_rows, 3)
        self.assertTrue(recovered.incomplete_tail)
        self.assertFalse(recovered.ambiguous_sequences)
        self.assertTrue(recovered.available)
        self.assertFalse(recover_manifest_rows(identity, None).available)
        with self.assertRaises(ValueError):
            recover_manifest_rows("wrong session", text)

    def test_duplicate_claims_are_ambiguous_even_if_identical_or_malformed(self):
        identity = session(1)
        text = ('segment-000000.mp4,0,2\nsegment-000000.mp4,0,2\n'
                'segment-000001.mp4,2,4\n"segment-000001.mp4","unterminated\n'
                'segment-000002.mp4,4,6\nsegment-000002.mp4,4.5,6.5\n'
                'segment-000004.mp4,8,10\n')
        recovered = recover_manifest_rows(identity, text)
        self.assertEqual(recovered.ambiguous_sequences, {0, 1, 2})
        self.assertEqual(recovered.rejected_rows, 1)
        self.assertEqual(set(recovered.rows), {4})

    def test_rewind_withholds_suffix_even_after_offsets_catch_up(self):
        identity = session(1)
        text = ("segment-000000.mp4,0,2\nsegment-000001.mp4,2,4\n"
                "segment-000003.mp4,0,2\nsegment-000004.mp4,6,8\n")
        recovered = recover_manifest_rows(identity, text)
        self.assertEqual(set(recovered.rows), {0, 1})
        self.assertEqual(recovered.reset_from_sequence, 3)
        with self.assertRaisesRegex(ValueError, "overlaps or resets"):
            parse_manifest_prefix(identity, text.replace("000003", "000002").replace("000004", "000003"))


class ActiveRecordingMetadataTests(unittest.TestCase):
    def setUp(self):
        self.identity = session(1)
        self.origin = self.identity.created_utc_us + 10_000_000
        self.policy = ClockPolicy(1_000_000, 5_000, 10_000, 100_000)

    def sample(self, offset, *, terminal=False, identity=None):
        return ProgressSample(identity or self.identity, ClockObservation(self.origin + offset, offset),
                              offset // 100_000, offset, terminal)

    def published(self, sequence=0, *, duration=2_000_000, identity=None):
        start = 1_000_000 + sequence * 2_000_000
        return PublishedSegment(ManifestSegment(identity or self.identity, sequence, start, start + 2_000_000),
                                duration)

    def estimate(self, published, samples, *, match=None, terminal=None):
        return estimate_finalized_segment(published, samples, self.policy, max_observation_gap_us=750_000,
                                          match=match, terminal=terminal)

    def window(self, published):
        row = published.segment
        return [self.sample(offset, identity=row.session)
                for offset in range(row.media_start_us, row.media_end_us + 1, 500_000)]

    @staticmethod
    def match(samples):
        return PresentationMatch(samples[1], samples[1].out_time_us)

    def test_live_manifest_prefix_preserves_complete_rows_and_requires_publication(self):
        first = "segment-000000.mp4,0,1.5\r\n"
        partial = first + "segment-000001.mp4,1.5,"
        rows = parse_manifest_prefix(self.identity, partial)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows, parse_manifest(self.identity, first))
        self.assertEqual(parse_manifest_prefix(self.identity, "segment-000000.mp4"), ())
        with self.assertRaises(ValueError):
            parse_manifest_prefix(self.identity, partial + "\n")
        with self.assertRaisesRegex(ValueError, "publication evidence"):
            self.estimate(rows[0], [])

    def test_missing_and_late_progress_keep_identity_until_reevaluation(self):
        published = self.published()
        samples = self.window(published)
        unavailable = self.estimate(published, samples[:-1], match=self.match(samples))
        self.assertIs(unavailable.recording_time.confidence, Confidence.UNKNOWN)
        self.assertIsNone(unavailable.recording_time.start_utc_us)
        self.assertEqual(unavailable.segment, published.segment)
        self.assertEqual(unavailable.media_duration_us, published.media_duration_us)
        self.assertIs(self.estimate(published, samples).recording_time.confidence, Confidence.UNKNOWN)

        result = self.estimate(published, samples, match=self.match(samples))
        self.assertEqual(result.segment, unavailable.segment)
        self.assertIs(result.recording_time.confidence, Confidence.SERVER_ESTIMATED)
        self.assertTrue(result.recording_time.provisional)
        self.assertIsNone(result.recording_time.uncertainty_us)
        self.assertEqual(result.recording_time.start_utc_us, self.origin + published.segment.media_start_us)

    def test_long_session_registers_multiple_segments_without_end_marker(self):
        for sequence in (0, 1, 100, 1999):
            with self.subTest(sequence=sequence):
                published = self.published(sequence)
                samples = self.window(published)
                result = self.estimate(published, samples, match=self.match(samples))
                self.assertTrue(result.recording_time.provisional)
                self.assertEqual(result.segment.sequence, sequence)

    def test_disconnect_and_reconnect_preserve_rows_with_independent_evidence(self):
        first, pending = self.published(), self.published(1)
        samples = self.window(first)
        self.assertTrue(self.estimate(first, samples, match=self.match(samples)).recording_time.provisional)
        # The input stops supplying progress. A published record can still be inventoried.
        pending_result = self.estimate(pending, samples, match=self.match(samples))
        self.assertEqual(pending_result.segment, pending.segment)
        self.assertIs(pending_result.recording_time.confidence, Confidence.UNKNOWN)

        restarted = self.published(identity=session(2))
        rejected = self.estimate(restarted, samples, match=self.match(samples))
        self.assertIs(rejected.recording_time.issue, TimingIssue.SESSION_MISMATCH)
        fresh = self.window(restarted)
        self.assertTrue(self.estimate(restarted, fresh, match=self.match(fresh)).recording_time.provisional)

    def test_connected_terminal_evidence_confirms_or_invalidates_provisional_estimate(self):
        published, last = self.published(), self.published(1)
        samples = self.window(published) + self.window(last)[1:-1]
        match = self.match(samples)
        provisional = self.estimate(published, samples, match=match)
        self.assertTrue(provisional.recording_time.provisional)
        terminal = TerminalEvidence(last, self.sample(5_000_000, terminal=True))
        confirmed = self.estimate(published, samples, match=match, terminal=terminal)
        self.assertEqual(confirmed.segment, provisional.segment)
        self.assertEqual(confirmed.recording_time.start_utc_us, provisional.recording_time.start_utc_us)
        self.assertIs(confirmed.recording_time.provenance, TimingSource.RECONCILED_PROGRESS)
        self.assertIsNone(confirmed.recording_time.uncertainty_us)
        wrong = TerminalEvidence(last, self.sample(4_950_000, terminal=True))
        rejected = self.estimate(published, samples, match=match, terminal=wrong)
        self.assertIs(rejected.recording_time.issue, TimingIssue.MEDIA_MISMATCH)
        self.assertIsNone(rejected.recording_time.end_utc_us)

    def test_terminal_after_an_observation_gap_leaves_local_estimate_provisional(self):
        published, last = self.published(), self.published(1)
        samples = self.window(published)
        terminal = TerminalEvidence(last, self.sample(4_950_000, terminal=True))
        self.assertTrue(self.estimate(published, samples, match=self.match(samples),
                                     terminal=terminal).recording_time.provisional)

    def test_clock_jump_after_segment_prevents_terminal_reconciliation_only(self):
        published, last = self.published(), self.published(1)
        local = self.window(published)
        continuation = self.window(last)[1:-1]
        terminal = self.sample(5_000_000, terminal=True)

        def shifted(sample):
            return replace(sample, clock=replace(sample.clock, utc_us=sample.clock.utc_us + 1_000_000))

        result = self.estimate(published, local + [shifted(sample) for sample in continuation],
                               match=self.match(local), terminal=TerminalEvidence(last, shifted(terminal)))
        self.assertTrue(result.recording_time.provisional)

    def test_isolated_media_disagreement_does_not_invalidate_other_segments(self):
        first, invalid, later = self.published(), self.published(1, duration=1_800_000), self.published(2)
        for published in (first, later):
            samples = self.window(published)
            self.assertTrue(self.estimate(published, samples, match=self.match(samples)).recording_time.provisional)
        rejected = self.estimate(invalid, self.window(invalid))
        self.assertIs(rejected.recording_time.issue, TimingIssue.MEDIA_MISMATCH)
        self.assertEqual(rejected.media_duration_us, 1_800_000)
        samples = self.window(first)
        reordered = PresentationMatch(samples[1], samples[1].out_time_us + 200_000)
        self.assertIs(self.estimate(first, samples, match=reordered).recording_time.issue, TimingIssue.MEDIA_MISMATCH)

    def test_utc_jumps_timeline_resets_and_out_of_order_progress_are_local(self):
        published = self.published()
        samples = self.window(published)
        original = self.estimate(published, samples, match=self.match(samples))
        clock = samples[2].clock
        for altered, issue in (
            (replace(samples[2], clock=replace(clock, utc_us=clock.utc_us + 1_000_000)), TimingIssue.CLOCK_JUMP),
            (replace(samples[2], out_time_us=100_000), TimingIssue.TIMELINE_RESET),
            (replace(samples[2], clock=samples[0].clock), TimingIssue.TIMELINE_RESET),
        ):
            with self.subTest(issue=issue):
                updated = samples[:2] + [altered] + samples[3:]
                self.assertIs(self.estimate(published, updated, match=self.match(samples)).recording_time.issue, issue)
        # A bad report beyond the local window does not rewrite earlier timing.
        after = samples + [self.sample(100_000)]
        self.assertEqual(self.estimate(published, after, match=self.match(samples)), original)


FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")


@unittest.skipUnless(FFMPEG and FFPROBE, "FFmpeg and FFprobe must be on PATH")
class SyntheticRecordingClockTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(prefix="lavn-metadata-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        # Fixture tolerances only. They are not camera timing or uncertainty bounds.
        self.policy = ClockPolicy(1_000_000, 10_000, 50_000, 250_000)

    def make_source(self, seconds, *, gop, b_frames=0):
        path = self.root / f"source-{seconds}-{gop}-{b_frames}.mp4"
        subprocess.run(
            [FFMPEG, "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=96x64:rate=10",
             "-t", str(seconds), "-c:v", "libx264", "-threads", "1", "-g", str(gop),
             "-bf", str(b_frames), "-b_strategy", "0", "-sc_threshold", "0", str(path)],
            check=True, capture_output=True, timeout=15,
        )
        return path

    def record(self, source, identity, *, paced, segment_seconds, stop_at_us=None, on_progress=None):
        directory = self.root / identity.session_id
        directory.mkdir()
        command = [
            FFMPEG, "-stdin", "-nostats", "-loglevel", "error", "-stats_period", "0.5",
            "-progress", "pipe:1", *(["-re"] if paced else []), "-i", str(source), "-map", "0:v:0",
            "-c:v", "copy", "-f", "segment", "-segment_format", "mp4", "-segment_time", str(segment_seconds),
            "-reset_timestamps", "1", "-segment_list", "completed.csv", "-segment_list_type", "csv",
            "segment-%06d.mp4",
        ]
        records = Queue()

        def read_blocks(pipe):
            block = []
            for line in pipe:
                block.append(line)
                if line.startswith("progress="):
                    records.put((block, ClockObservation(time_ns() // 1000, monotonic_ns() // 1000)))
                    block = []
            records.put(None)

        samples = []
        requested_quit = False
        interrupted = False
        started = monotonic()
        with (directory / "ffmpeg.log").open("w+") as diagnostics:
            with subprocess.Popen(command, cwd=directory, text=True, stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=diagnostics) as child:
                reader = Thread(target=read_blocks, args=(child.stdout,), daemon=True)
                reader.start()
                try:
                    deadline = started + 20
                    while (record := records.get(timeout=max(0, deadline - monotonic()))) is not None:
                        sample = parse_progress_record(identity, *record)
                        samples.append(sample)
                        if (stop_at_us is not None and not requested_quit and not sample.terminal
                                and sample.out_time_us is not None and sample.out_time_us >= stop_at_us):
                            child.stdin.write("q\n")
                            child.stdin.flush()
                            requested_quit = True
                        if on_progress and not interrupted and not sample.terminal:
                            interrupted = on_progress(directory, samples, child)
                            if interrupted:
                                child.kill()
                    code = child.wait(timeout=3)
                    elapsed = monotonic() - started
                finally:
                    if child.poll() is None:
                        child.kill()
                        child.wait(timeout=3)
                    reader.join(timeout=2)
            diagnostics.seek(0)
            if interrupted:
                self.assertNotEqual(code, 0)
            else:
                self.assertEqual(code, 0, diagnostics.read())
        if stop_at_us is not None:
            self.assertTrue(requested_quit)
        self.assertEqual(samples[-1].terminal, not interrupted)

        manifest = parse_manifest(identity, (directory / "completed.csv").read_text(encoding="ascii"))
        durations = []
        first_packets = []
        time_bases = []
        for entry in manifest:
            filename = f"segment-{entry.sequence:06d}.mp4"
            path = directory / filename
            if not path.exists():
                path = directory / "finalized" / f"{identity.session_id}-{filename}"
            data = self.probe_packets(path)
            durations.append(int(Decimal(data["streams"][0]["duration"]) * 1_000_000))
            time_bases.append(data["streams"][0]["time_base"])
            first_packets.append(tuple(int(data["packets"][0][field]) for field in ("pts", "dts")))
        print(f"Clock fixture paced={paced} elapsed={elapsed:.3f}s "
              f"progress={samples[0].out_time_us}..{samples[-1].out_time_us}us ({len(samples)} blocks) "
              f"first_utc_us={samples[0].clock.utc_us} wall_span_us={samples[-1].clock.utc_us - samples[0].clock.utc_us} "
              f"monotonic_span_us={samples[-1].clock.monotonic_us - samples[0].clock.monotonic_us} "
              f"csv={[(row.media_start_us, row.media_end_us) for row in manifest]} "
              f"durations_us={durations} time_bases={time_bases} first_pts_dts_ticks={first_packets}", flush=True)
        return manifest, tuple(durations), samples, first_packets, elapsed

    @staticmethod
    def probe_packets(path):
        probe = subprocess.run(
            [FFPROBE, "-v", "error", "-select_streams", "v:0", "-show_packets",
             "-show_entries", "stream=duration,time_base:packet=pts,dts,duration", "-of", "json", str(path)],
            check=True, capture_output=True, timeout=5,
        )
        return json.loads(probe.stdout)

    def observe_active_publication(self, *, interrupt):
        identity = session(7)
        observed = {}

        def on_progress(directory, samples, child):
            if observed or samples[-1].out_time_us is None or samples[-1].out_time_us < 4_500_000:
                return False
            self.assertIsNone(child.poll())
            output = directory / "finalized"
            output.mkdir()
            store = RecordingStore(RecordingConfig(self.root, 50_000_000, 1), FFPROBE)
            gate = RecorderSession(store, directory, output)
            for _ in range(2):
                self.assertTrue(gate.publish_next())
            rows = parse_manifest_prefix(identity, (directory / "completed.csv").read_text(encoding="ascii"))
            prior, current = [self.probe_packets(path) for path in sorted(output.glob("*.mp4"))]
            segment = PublishedSegment(rows[1], int(Decimal(current["streams"][0]["duration"]) * 1_000_000))
            # The no-B-frame, drop-free fixture has exactly one packet per output frame.
            count_before = len(prior["packets"])
            match_sample = next(sample for sample in samples
                                if count_before < sample.frame_count <= count_before + len(current["packets"]))
            packet = current["packets"][match_sample.frame_count - count_before - 1]
            self.assertEqual(packet["pts"], packet["dts"])
            packet_end = (int(packet["pts"]) + int(packet["duration"])) * Fraction(current["streams"][0]["time_base"])
            match = PresentationMatch(match_sample, rows[1].media_start_us + int(packet_end * 1_000_000))
            start = max(index for index, sample in enumerate(samples)
                        if sample.out_time_us is not None and sample.out_time_us <= rows[1].media_start_us)
            provisional = estimate_finalized_segment(segment, samples[start:], self.policy,
                                                     max_observation_gap_us=1_000_000, match=match)
            self.assertTrue(provisional.recording_time.provisional, provisional)
            observed.update(gate=gate, segment=segment, match=match, start=start, provisional=provisional)
            print(f"Published segment {rows[1].sequence} with FFmpeg still running at "
                  f"{samples[-1].out_time_us} us; matched endpoint {match.presentation_end_us} us", flush=True)
            return interrupt

        result = self.record(self.make_source(6.3, gop=15), identity, paced=True,
                             segment_seconds=2, on_progress=on_progress)
        self.assertTrue(observed)
        return observed, result

    def test_ffmpeg_publishes_during_capture_and_terminal_evidence_confirms(self):
        observed, (rows, durations, samples, _, _) = self.observe_active_publication(interrupt=False)
        while observed["gate"].publish_next(stopped=True):
            pass
        self.assertTrue(list(observed["gate"].finalized.glob("*segment-000003.mp4")))
        terminal = TerminalEvidence(PublishedSegment(rows[-1], durations[-1]), samples[-1])
        final = estimate_finalized_segment(observed["segment"], samples[observed["start"]:-1], self.policy,
                                          max_observation_gap_us=1_000_000, match=observed["match"],
                                          terminal=terminal)
        self.assertIs(final.recording_time.provenance, TimingSource.RECONCILED_PROGRESS)
        self.assertEqual(final.recording_time.start_utc_us, observed["provisional"].recording_time.start_utc_us)

    def test_unexpected_ffmpeg_exit_preserves_published_segments_without_terminal_progress(self):
        observed, (rows, _, samples, _, _) = self.observe_active_publication(interrupt=True)
        self.assertFalse(any(sample.terminal for sample in samples))
        self.assertEqual(len(rows), 2)
        self.assertEqual(len(list(observed["gate"].finalized.glob("*.mp4"))), 2)
        self.assertFalse(observed["gate"].publish_next(stopped=True))
        self.assertTrue((observed["gate"].staging / "segment-000002.mp4").is_file())
        result = estimate_finalized_segment(observed["segment"], samples[observed["start"]:], self.policy,
                                           max_observation_gap_us=1_000_000, match=observed["match"])
        self.assertEqual(result, observed["provisional"])

    def test_offline_30_second_target_has_variable_lengths_and_resets_local_timestamps(self):
        source = self.make_source(66, gop=16)
        rows, durations, samples, packets, elapsed = self.record(
            source, session(1), paced=False, segment_seconds=SEGMENT_SECONDS,
        )
        self.assertEqual(durations, (30_400_000, 30_400_000, 5_200_000))
        self.assertEqual(samples[-1].out_time_us, rows[-1].media_end_us)
        self.assertEqual(packets, [(0, 0)] * 3)
        self.assertGreater(rows[1].media_start_us, 0)
        self.assertLess(elapsed, 10)
        result = estimate_session(rows, durations, samples, self.policy)
        self.assertTrue(all(item.recording_time.confidence is Confidence.UNKNOWN for item in result))

    def test_paced_session_and_reconnect_with_graceful_short_tail(self):
        source = self.make_source(6.3, gop=15)
        first = self.record(source, session(1), paced=True, segment_seconds=2)
        second = self.record(source, session(2), paced=True, segment_seconds=2, stop_at_us=3_500_000)
        for rows, durations, samples, packets, elapsed in (first, second):
            self.assertEqual(rows[0].media_start_us, 0)
            self.assertEqual(samples[-1].out_time_us, rows[-1].media_end_us)
            self.assertEqual(packets, [(0, 0)] * len(rows))
            self.assertGreater(elapsed, 3)
            metadata = estimate_session(rows, durations, samples, self.policy)
            self.assertTrue(all(item.recording_time.confidence is Confidence.SERVER_ESTIMATED for item in metadata))
        self.assertEqual(first[1], (3_000_000, 1_500_000, 1_500_000, 300_000))
        self.assertEqual(len(second[0]), 2)
        self.assertLess(second[1][-1], 1_500_000)
        self.assertLess(second[0][-1].media_end_us, first[0][-1].media_end_us)
        rejected = estimate_session(second[0], second[1], first[2], self.policy)
        self.assertIs(rejected[0].recording_time.issue, TimingIssue.SESSION_MISMATCH)

    def test_paced_b_frames_do_not_share_the_csv_end_clock(self):
        source = self.make_source(6.3, gop=15, b_frames=2)
        rows, durations, samples, _, _ = self.record(source, session(1), paced=True, segment_seconds=2)
        self.assertGreater(abs(rows[-1].media_end_us - samples[-1].out_time_us), self.policy.media_tolerance_us)
        results = estimate_session(rows, durations, samples, self.policy)
        self.assertTrue(all(item.recording_time.issue is TimingIssue.MEDIA_MISMATCH for item in results))


if __name__ == "__main__":
    unittest.main()
