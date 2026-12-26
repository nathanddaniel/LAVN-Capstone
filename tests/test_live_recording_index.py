"""Live index failure drills with disposable recordings and bounded synthetic load."""

from contextlib import closing
from dataclasses import replace
import errno
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, perf_counter_ns, sleep
import tracemalloc
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import live_recording_index
from live_recording_index import LiveRecordingIndex
from recording import PublishedRecording, RecordingConfig, RecordingStore, StructuralEvidence, file_snapshot
from recording_index import (
    APPLICATION_ID, CAMERAS, SCHEMA, ReconciliationBusy, RecordingChanged, RecordingConflict, RecordingIndex,
    SegmentId, UnsafeRecordingPath, ValidationState,
)


SESSION = "20261225T123456123456Z-" + "1" * 32
DURATION = 2_000_000
VALID = ValidationState.VALID, DURATION


class LiveRecordingIndexTests(unittest.TestCase):
    def setUp(self):
        archive = TemporaryDirectory(prefix="lavn-live-index-")
        self.addCleanup(archive.cleanup)
        self.root = Path(archive.name).resolve()
        self.store = RecordingStore(RecordingConfig(self.root, 20_000_000, 1), "ffprobe")
        for camera in CAMERAS:
            (self.root / camera / "finalized").mkdir(parents=True)
        self.index = RecordingIndex(self.root, timeout_s=0.05)

    def wait_for(self, condition, timeout=8):
        deadline = monotonic() + timeout
        while monotonic() < deadline:
            if condition():
                return
            sleep(0.005)
        self.fail("timed out waiting for index state")

    def worker(self, *, start=False, **options):
        worker = LiveRecordingIndex(self.store, CAMERAS, retry_s=0.05, **options)
        if start:
            worker.start()
            self.addCleanup(worker.shutdown)
        return worker

    def publication(self, seq=0, camera=0):
        identity = SegmentId(CAMERAS[camera], SESSION, seq)
        path = self.root / identity.relative_path
        path.write_bytes(b"placeholder for injected structural probe")
        return PublishedRecording(
            identity.camera_id, identity.session_id, seq, identity.relative_path,
            f"segment-{seq:06d}.mp4,{2 * seq},{2 * seq + 2}\n",
            1_800_000_000_000_000, StructuralEvidence(DURATION, file_snapshot(path.lstat())),
        )

    def test_trusted_registration_duplicate_and_replacement(self):
        event = self.publication()
        with patch.object(self.index, "_probe", side_effect=AssertionError("unexpected FFprobe")):
            first = self.index.register_publication(event)
            self.assertEqual(self.index.register_publication(event), first)
            self.assertEqual((first.media_start_us, first.media_end_us), (0, DURATION))
            self.assertEqual(first.file.published_utc_us, event.published_utc_us)
            self.assertIsNone(first.timing.start_utc_us)
            self.assertEqual(first.validation_state, ValidationState.VALID)
            with self.assertRaises(UnsafeRecordingPath):
                self.index.register_publication(replace(event, relative_path="../outside.mp4"))
            with self.assertRaises(ValueError):
                self.index.register_publication(replace(event, evidence=StructuralEvidence(DURATION, None)))
            path = self.root / event.relative_path
            substitute = path.with_suffix(".different")
            substitute.write_bytes(b"x" * path.stat().st_size)
            os.replace(substitute, path)
            with self.assertRaises(RecordingChanged):
                self.index.register_publication(event)
            fresh = replace(event, evidence=StructuralEvidence(DURATION, file_snapshot(path.lstat())))
            with self.assertRaises(RecordingConflict):
                self.index.register_publication(fresh)
        self.assertEqual(self.index.list_recordings(), [first])
        with patch.object(self.index, "_probe", return_value=(ValidationState.INVALID, None)) as probe:
            self.index.reconcile()
            probe.assert_called_once()
        self.assertEqual(self.index.list_recordings()[0].validation_state, ValidationState.INVALID)
        self.assertEqual(path.read_bytes(), b"x" * first.file.size_bytes)

    def test_v1_migrates_and_rechecks_unsnapshotted_recordings(self):
        root = self.root / "v1-archive"
        directory = root / ".index"
        directory.mkdir(parents=True)
        database = directory / "recordings.sqlite3"
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute(SCHEMA.replace("    file_snapshot TEXT,\n", ""))
            connection.execute(f"PRAGMA application_id = {APPLICATION_ID}")
            connection.execute("PRAGMA user_version = 1")
            connection.execute(
                "INSERT INTO recordings VALUES (?,?,?,?,NULL,NULL,?,NULL,NULL,'unknown','unavailable',"
                "'insufficient_evidence',0,10,'h264',?, 'valid')",
                (CAMERAS[0], SESSION, 0, SegmentId(CAMERAS[0], SESSION, 0).relative_path, DURATION, 5),
            )
        migrated = RecordingIndex(root)
        first = migrated.list_recordings()[0]
        target = root / first.file.relative_path
        target.parent.mkdir(parents=True)
        target.write_bytes(b"clip!")
        self.assertEqual(migrated.get_recording(CAMERAS[0], SESSION, 0), first)
        with closing(sqlite3.connect(database)) as connection:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 2)
            self.assertIsNone(connection.execute("SELECT file_snapshot FROM recordings").fetchone()[0])
        with patch.object(migrated, "_probe", return_value=VALID) as probe:
            self.finish_scan(migrated.reconciliation_steps(skip_unchanged=True))
            self.finish_scan(migrated.reconciliation_steps(skip_unchanged=True))
            probe.assert_called_once()
        self.assertIsNone(migrated.get_recording(CAMERAS[0], SESSION, 0).file.published_utc_us)

    @staticmethod
    def finish_scan(steps):
        for _ in steps:
            pass

    def test_interrupted_scan_never_marks_missing_and_excludes_another_scanner(self):
        missing = self.publication()
        self.index.register_publication(missing)
        (self.root / missing.relative_path).unlink()
        self.publication(1)
        with patch.object(self.index, "_probe", return_value=VALID):
            scan = self.index.reconciliation_steps(page_size=1)
            next(scan)
            with self.assertRaises(ReconciliationBusy):
                RecordingIndex(self.root).reconcile()
            scan.close()
            self.assertEqual(self.index.get_recording(CAMERAS[0], SESSION, 0).validation_state,
                             ValidationState.VALID)
            report = self.index.reconcile()
        self.assertEqual(report.missing, 1)

    def test_large_archive_yields_to_live_notifications_and_uses_bounded_work(self):
        for seq in range(180):
            self.publication(seq)
        started_probe, release_probe = Event(), Event()
        probe_count = 0

        def historical_probe(*_):
            nonlocal probe_count
            probe_count += 1
            if probe_count == 1:
                started_probe.set()
                release_probe.wait(3)
            else:
                sleep(0.002)
            return VALID

        worker = self.worker(batch_size=4)
        with patch.object(RecordingIndex, "_probe", side_effect=historical_probe):
            started = perf_counter_ns()
            worker.start()
            try:
                startup_ms = (perf_counter_ns() - started) / 1e6
                self.assertTrue(started_probe.wait(3))
                live = self.publication(camera=1)
                queued = perf_counter_ns()
                self.assertTrue(worker.notify(live))
                notify_us = (perf_counter_ns() - queued) / 1e3
                sleep(0.15)  # One historical probe is already in flight.
                release_probe.set()
                self.wait_for(lambda: worker.status.registered == 1)
                lag_ms = (perf_counter_ns() - queued) / 1e6
                self.assertTrue(worker.status.degraded)
                self.assertLess(probe_count, 180)
                self.assertEqual(self.index.get_recording(CAMERAS[1], SESSION, 0).file.relative_path,
                                 live.relative_path)
                self.wait_for(lambda: not worker.status.degraded)
                self.assertEqual(probe_count, 180)
                print(f"Large archive: 180 old rows, batch 4, worker start {startup_ms:.2f} ms, "
                      f"notify {notify_us:.2f} us, live registration {lag_ms:.2f} ms with 150 ms held probe")
            finally:
                release_probe.set()
                worker.shutdown()
        self.assertEqual(len(self.index.list_recordings()), 181)

    def test_saturation_memory_bound_and_recovery(self):
        worker = self.worker(capacity=4)
        events = [self.publication(seq) for seq in range(36)]
        for event in events[:4]:
            self.assertTrue(worker.notify(event))
        tracemalloc.start()
        try:
            for _ in range(10_000):
                self.assertFalse(worker.notify(events[-1]))
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        self.assertLess(peak, 256 * 1024)
        for event in events[4:-1]:
            self.assertFalse(worker.notify(event))
        self.assertTrue(worker.status.degraded)
        self.assertEqual(worker.status.dropped, 10_031)
        with patch.object(RecordingIndex, "_probe", return_value=VALID) as probe:
            worker.start()
            try:
                self.wait_for(lambda: not worker.status.degraded)
            finally:
                worker.shutdown()
            self.assertEqual(probe.call_count, 32)
        self.assertEqual(worker.status.registered, 4)
        self.assertEqual(worker._queue.unfinished_tasks, 0)
        self.assertEqual(len(self.index.list_recordings()), len(events))
        print(f"Queue stress: capacity 4, 10,000 submissions while full, peak traced increment {peak} bytes")

    def test_shutdown_drains_both_cameras_and_recovers_after_injected_full_disk(self):
        worker = self.worker()
        events = [self.publication(camera=0), self.publication(camera=1)]
        for event in events:
            worker.notify(event)
        worker.start()
        worker.shutdown()
        self.assertEqual(worker.status.registered, 2)
        self.assertEqual(len(self.index.list_recordings()), 2)

        orphan = self.publication(seq=1)
        worker = self.worker()
        worker.notify(orphan)
        with (
            patch.object(RecordingIndex, "register_publication", side_effect=OSError(errno.ENOSPC, "injected full")),
            patch.object(RecordingIndex, "_probe", return_value=VALID),
        ):
            worker.start()
            try:
                self.wait_for(lambda: worker.status.errors > 0 and not worker.status.degraded)
            finally:
                worker.shutdown()
        self.assertIsNone(self.index.get_recording(CAMERAS[0], SESSION, 1).file.published_utc_us)

    def test_missing_evidence_is_reported_and_independently_reconciled(self):
        event = self.publication()
        unproven = replace(event, evidence=StructuralEvidence(DURATION, None))
        worker = self.worker()
        worker.notify(unproven)
        with patch.object(RecordingIndex, "_probe", return_value=VALID) as independent:
            worker.start()
            try:
                self.wait_for(lambda: worker.status.errors == 1 and not worker.status.degraded)
            finally:
                worker.shutdown()
            independent.assert_called_once()
        self.assertEqual(worker.status.registered, 0)
        self.assertIsNone(self.index.list_recordings()[0].file.published_utc_us)

    def test_status_tracks_queued_and_in_flight_after_reconciliation(self):
        worker = self.worker()
        worker.start()
        entered, release = Event(), Event()
        original = RecordingIndex.register_publication

        def block_first(index, publication):
            if publication.camera_id == CAMERAS[0]:
                entered.set()
                if not release.wait(5):
                    raise TimeoutError("fixture did not release registration")
            return original(index, publication)

        try:
            self.wait_for(lambda: worker.status.current)
            self.assertEqual((worker.status.queued, worker.status.in_flight), (0, 0))
            with patch.object(RecordingIndex, "register_publication", block_first):
                self.assertTrue(worker.notify(self.publication()))
                self.assertTrue(entered.wait(3))
                active = worker.status
                self.assertEqual((active.phase, active.queued, active.in_flight), ("complete", 0, 1))
                self.assertFalse(active.current)
                self.assertTrue(worker.notify(self.publication(camera=1)))
                queued = worker.status
                self.assertEqual((queued.phase, queued.queued, queued.in_flight), ("complete", 1, 1))
                self.assertFalse(queued.current)
                release.set()
                self.wait_for(lambda: worker.status.current)
                self.assertEqual((worker.status.queued, worker.status.in_flight), (0, 0))
                self.assertEqual(worker.status.registered, 2)
        finally:
            release.set()
            worker.shutdown()

    def test_transient_reconciliation_failures_retry_and_recover(self):
        self.publication()
        worker = self.worker()
        original = RecordingIndex.reconciliation_steps
        failures_left = 3

        def fail_then_scan(index, **options):
            nonlocal failures_left
            if failures_left:
                failures_left -= 1
                raise sqlite3.OperationalError("injected transient database error")
            return (yield from original(index, **options))

        with (
            patch.object(RecordingIndex, "reconciliation_steps", fail_then_scan),
            patch.object(RecordingIndex, "_probe", return_value=VALID),
        ):
            worker.start()
            try:
                self.wait_for(lambda: worker.status.current)
                self.assertEqual(worker.status.errors, 3)
                self.assertIsNone(worker.status.last_error)
                self.assertEqual(len(self.index.list_recordings()), 1)
            finally:
                worker.shutdown()

    def test_persistent_unverified_file_backs_off_to_a_cap_and_recovers(self):
        self.publication()
        recovered = Event()
        attempts = []

        def probe(*_):
            attempts.append(monotonic())
            return VALID if recovered.is_set() else (ValidationState.UNVERIFIED, None)

        worker = self.worker()
        with (
            patch.object(live_recording_index, "MAX_UNVERIFIED_RETRY_SECONDS", 0.2),
            patch.object(RecordingIndex, "_probe", side_effect=probe),
            self.assertLogs(level="WARNING") as logs,
        ):
            worker.start()
            try:
                self.wait_for(lambda: sum("retry in" in line for line in logs.output) >= 4)
                self.assertTrue(worker.status.degraded)
                self.assertEqual(worker.status.last_report.unverified, 1)
                self.assertEqual(worker.status.errors, 0)
                expected_delays = (0.05, 0.1, 0.2, 0.2)
                retry_lines = [line.rsplit("retry in ", 1)[1] for line in logs.output if "retry in" in line]
                self.assertEqual(retry_lines[:4], [f"{delay:g} s" for delay in expected_delays])
                self.assertTrue(worker.notify(self.publication(camera=1)))
                self.wait_for(lambda: worker.status.registered == 1)
                self.assertTrue(worker.status.degraded)
                recovered.set()
                self.wait_for(lambda: worker.status.current)
                for earlier, later, delay in zip(attempts, attempts[1:], expected_delays):
                    self.assertGreaterEqual(later - earlier, delay - 0.005)
                self.assertEqual(len(self.index.list_recordings()), 2)
            finally:
                worker.shutdown()

    def test_shutdown_wakes_worker_waiting_to_retry_unverified_file(self):
        self.publication()
        worker = LiveRecordingIndex(self.store, CAMERAS, retry_s=5)
        with patch.object(RecordingIndex, "_probe", return_value=(ValidationState.UNVERIFIED, None)) as probe:
            worker.start()
            try:
                self.wait_for(lambda: worker.status.last_report is not None)
                self.assertTrue(worker.status.degraded)
            finally:
                worker.shutdown(timeout=0.25)
            self.assertFalse(worker._thread.is_alive())
            probe.assert_called_once()

    def test_process_exit_after_rename_before_enqueue_is_recovered_on_startup(self):
        child = """
import os
from pathlib import Path
import sys
sys.path.insert(0, sys.argv[1])
from recording import RecordingConfig, RecordingStore, StructuralEvidence

def exit_after_rename(publication):
    os._exit(77 if (root / publication.relative_path).is_file() else 78)

root = Path(sys.argv[2])
session = RecordingStore(RecordingConfig(root, 20_000_000, 1), 'unused',
                         on_publish=exit_after_rename).start_session(sys.argv[3])
session._inspect_segment = lambda path: StructuralEvidence(2_000_000, None)
(session.staging / 'segment-000000.mp4').write_bytes(b'synthetic structural probe fixture')
(session.staging / 'completed.csv').write_text('segment-000000.mp4,0,2\\n', encoding='ascii')
session.publish_next(stopped=True)
"""
        result = subprocess.run(
            [sys.executable, "-B", "-c", child, str(SCRIPTS), str(self.root), CAMERAS[0]],
            capture_output=True, timeout=10,
        )
        self.assertEqual(result.returncode, 77, result.stderr.decode(errors="replace"))
        self.assertFalse(self.index.list_recordings())
        with patch.object(RecordingIndex, "_probe", return_value=VALID):
            worker = self.worker(start=True)
            self.wait_for(lambda: not worker.status.degraded)
        record, = self.index.list_recordings()
        self.assertEqual(record.validation_state, ValidationState.VALID)
        self.assertEqual(record.media_end_us, DURATION)
        self.assertIsNone(record.file.published_utc_us)

    def test_shutdown_is_bounded_during_a_slow_scan_and_restart_recovers_orphans(self):
        publication = self.publication()
        started_probe, release_probe = Event(), Event()

        def slow(*_):
            started_probe.set()
            release_probe.wait(3)
            return VALID

        worker = self.worker()
        with patch.object(RecordingIndex, "_probe", side_effect=slow):
            worker.start()
            try:
                self.assertTrue(started_probe.wait(3))
                pending = self.publication(camera=1)
                worker.notify(pending)
                began = monotonic()
                worker.shutdown(timeout=0.06)
                elapsed = monotonic() - began
                self.assertLess(elapsed, 0.75)
                self.assertTrue(worker.status.degraded)
                self.assertEqual(worker.status.registered, 0)
            finally:
                release_probe.set()
                worker.shutdown()
        self.assertEqual(self.index.list_recordings()[0].file.relative_path, publication.relative_path)
        with patch.object(RecordingIndex, "_probe", return_value=VALID):
            replacement = self.worker(start=True)
            self.wait_for(lambda: not replacement.status.degraded)
            self.assertEqual(len(self.index.list_recordings()), 2)
        print(f"Shutdown with held reconciliation and queued MP4: {elapsed * 1_000:.2f} ms for a 60 ms join budget")
