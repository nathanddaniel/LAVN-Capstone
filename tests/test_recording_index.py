"""Offline catalog checks using disposable archives and generated video."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
import errno
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from threading import Barrier
from types import SimpleNamespace
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

import recording_index
from recording_index import (
    APPLICATION_ID, CAMERAS, SCHEMA_VERSION, UNKNOWN_TIME, FileInfo, IndexSchemaError,
    IndexUnavailable, RecordingConflict, RecordingIndex, SegmentId, UnsafeRecordingPath,
    ValidationState,
)
from recording_metadata import (
    Confidence, ManifestSegment, RecordingSession, RecordingTime, SegmentMetadata, TimingSource,
)


SESSION = "20261225T123456123456Z-" + "1" * 32
DURATION = 2_000_000
PROVISIONAL = RecordingTime(Confidence.SERVER_ESTIMATED, TimingSource.PROVISIONAL_PROGRESS,
                            1_800_000_000_000_000, 1_800_000_002_000_000)
CONFIRMED = RecordingTime(Confidence.SERVER_ESTIMATED, TimingSource.RECONCILED_PROGRESS,
                          PROVISIONAL.start_utc_us, PROVISIONAL.end_utc_us)
FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")


class ArchiveFixture(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        workspace = self.stack.enter_context(tempfile.TemporaryDirectory())
        self.workspace = Path(workspace).resolve()
        self.root = self.workspace / "archive with #"
        self.root.mkdir()
        self.index = RecordingIndex(self.root, timeout_s=1, min_free_bytes=0)
        for camera in CAMERAS:
            (self.root / camera / "finalized").mkdir(parents=True)

    def identity(self, camera=0, seq=0, session=SESSION):
        return SegmentId(CAMERAS[camera], session, seq)

    def make_file(self, identity, contents=b"synthetic MP4 placeholder"):
        path = self.root / identity.relative_path
        path.write_bytes(contents)
        return path

    def metadata(self, identity, timing=UNKNOWN_TIME):
        session = RecordingSession(identity.camera_id, identity.session_id)
        start = identity.segment_seq * DURATION
        return SegmentMetadata(ManifestSegment(session, identity.segment_seq, start, start + DURATION),
                               DURATION, timing)

    def register(self, identity, timing=UNKNOWN_TIME, **file_fields):
        return self.index.register_recording(self.metadata(identity, timing),
                                             FileInfo(identity.relative_path, **file_fields))

    def get(self, identity):
        return self.index.get_recording(*identity.key())


class RecordingIndexTests(ArchiveFixture):
    def setUp(self):
        super().setUp()
        self.probe = self.stack.enter_context(patch.object(self.index, "_probe",
                                                           return_value=(ValidationState.VALID, DURATION)))

    def test_schema_rejects_conflicts_invalid_types_and_inconsistent_utc(self):
        identity = self.identity()
        self.make_file(identity)
        self.register(identity)
        with closing(sqlite3.connect(self.index.database_path)) as db:
            self.assertEqual(db.execute("PRAGMA application_id").fetchone()[0], APPLICATION_ID)
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)
            self.assertEqual(db.execute("PRAGMA journal_mode").fetchone()[0], "delete")
            for sql in (
                "INSERT INTO recordings SELECT * FROM recordings",
                "UPDATE recordings SET segment_seq = 1.25",
                "UPDATE recordings SET media_end_us = NULL",
                "UPDATE recordings SET published_utc_us = 'now'",
                "UPDATE recordings SET capture_start_utc_us = 20",
                "UPDATE recordings SET capture_start_utc_us = 20, capture_end_utc_us = 10, "
                "timestamp_confidence = 'server_estimated', timestamp_source = 'paced_progress', timestamp_issue = NULL",
                "UPDATE recordings SET timestamp_provisional = 1",
                "UPDATE recordings SET validation_state = 'verified'",
            ):
                with self.subTest(sql=sql), self.assertRaises(sqlite3.IntegrityError), db:
                    db.execute(sql)
            with self.assertRaises(sqlite3.IntegrityError), db:
                row = list(db.execute("SELECT * FROM recordings").fetchone())
                row[2] += 1
                db.execute("INSERT INTO recordings VALUES (" + ",".join("?" for _ in row) + ")", row)
            with db:
                db.execute("PRAGMA user_version = 999")
        with self.assertRaises(IndexSchemaError):
            RecordingIndex(self.root)
        with self.assertRaises(IndexSchemaError):
            self.index.list_recordings()

    def test_registration_order_filters_and_restart_preserve_timing(self):
        first, second, third = self.identity(), self.identity(seq=1), self.identity(camera=1)
        fourth = self.identity(session=SESSION[:-1] + "2")
        for identity in (third, second, fourth, first):
            self.make_file(identity)
            self.register(identity, PROVISIONAL if identity == third else UNKNOWN_TIME,
                          published_utc_us=10 if identity == third else None)
        reopened = RecordingIndex(self.root)
        self.assertEqual([record.segment_id for record in reopened.list_recordings()],
                         [first, second, fourth, third])
        self.assertEqual([record.segment_id for record in reopened.list_recordings(CAMERAS[0], SESSION)],
                         [first, second])
        self.assertEqual(len(reopened.list_recordings(session_id=SESSION)), 3)
        self.assertEqual(len(reopened.list_recordings(camera_id=CAMERAS[1])), 1)
        self.assertIsNone(reopened.get_recording(*self.identity(seq=99).key()))
        self.assertEqual(reopened.get_recording(*first.key()).timing, UNKNOWN_TIME)
        known = reopened.get_recording(*third.key())
        self.assertEqual(known.timing, PROVISIONAL)
        self.assertTrue(known.timing.provisional)
        self.assertEqual(known.file.published_utc_us, 10)

    def test_duplicates_conflicts_and_explicit_timing_updates(self):
        identity = self.identity()
        path = self.make_file(identity)
        record = self.register(identity)
        self.assertEqual(self.register(identity), record)
        with self.assertRaises(UnsafeRecordingPath):
            self.index.register_recording(self.metadata(self.identity(seq=1)), FileInfo(identity.relative_path))
        with self.assertRaises(RecordingConflict):
            self.register(identity, size_bytes=1)
        with self.assertRaises(ValueError):
            self.register(identity, published_utc_us=2**63)
        self.assertEqual(self.index.update_recording_timing(identity, PROVISIONAL).timing, PROVISIONAL)
        self.assertEqual(self.register(identity).timing, PROVISIONAL)
        self.assertEqual(self.index.update_recording_timing(identity, CONFIRMED).timing, CONFIRMED)
        with self.assertRaises(KeyError):
            self.index.update_recording_timing(self.identity(seq=99), CONFIRMED)
        path.write_bytes(b"different size")
        with self.assertRaises(RecordingConflict):
            self.register(identity)
        report = self.index.reconcile()
        self.assertEqual((report.conflicts, report.valid), (1, 1))
        self.assertEqual(self.get(identity).timing, UNKNOWN_TIME)
        self.assertEqual(self.get(identity).file.size_bytes, path.stat().st_size)
        self.assertIsNone(self.get(identity).media_start_us)

    def test_in_place_edit_with_same_size_resets_timing_even_if_first_probe_fails(self):
        identity = self.identity()
        path = self.make_file(identity)
        self.register(identity, PROVISIONAL, published_utc_us=10)
        before = path.stat()
        path.write_bytes(b"x" * before.st_size)
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns + 2_000_000_000))
        self.probe.return_value = (ValidationState.UNVERIFIED, None)
        report = self.index.reconcile()
        self.assertEqual((report.conflicts, report.unverified), (1, 1))
        self.assertEqual(self.get(identity).timing, UNKNOWN_TIME)
        self.assertIsNone(self.get(identity).file.published_utc_us)
        manifest = self.root / identity.camera_id / ".staging" / identity.session_id / "completed.csv"
        manifest.parent.mkdir(parents=True)
        manifest.write_bytes(b"segment-000000.mp4,0,2\n")
        self.probe.return_value = (ValidationState.VALID, DURATION)
        report = self.index.reconcile()
        self.assertEqual((report.conflicts, report.valid), (0, 1))
        self.assertIsNone(self.get(identity).media_start_us)
        self.assertEqual(path.read_bytes(), b"x" * before.st_size)

    def test_reconcile_orphans_missing_staging_and_manifest_evidence(self):
        first, missing, staged = self.identity(), self.identity(seq=1), self.identity(seq=2)
        path = self.make_file(first)
        self.make_file(missing)
        self.register(missing, PROVISIONAL)
        temporarily_moved = self.workspace / "temporarily-moved.mp4"
        (self.root / missing.relative_path).rename(temporarily_moved)
        session = self.root / CAMERAS[0] / ".staging" / SESSION
        session.mkdir(parents=True)
        manifest = session / "completed.csv"
        manifest.write_bytes(b"segment-000000.mp4,0,2\r\nsegment-000001.mp4,2,4\npartial")
        (session / f"segment-{staged.segment_seq:06d}.mp4").write_bytes(b"staged")
        duplicate = path.with_name(path.name.replace("-000000.mp4", "-0000000.mp4"))
        duplicate.write_bytes(b"noncanonical duplicate")
        report = self.index.reconcile()
        self.assertEqual(report.scanned_cameras, CAMERAS)
        self.assertEqual((report.valid, report.missing, report.conflicts), (1, 1, 0))
        recovered = self.get(first)
        self.assertEqual((recovered.media_start_us, recovered.media_end_us), (0, DURATION))
        self.assertEqual(recovered.timing, UNKNOWN_TIME)
        self.assertIsNone(recovered.file.published_utc_us)
        self.assertEqual(self.get(missing).validation_state, ValidationState.MISSING)
        self.assertEqual(self.get(missing).timing, PROVISIONAL)
        self.assertIsNone(self.get(staged))
        self.assertTrue(duplicate.is_file())
        self.assertEqual(path.read_bytes(), b"synthetic MP4 placeholder")
        manifest.write_bytes(b"segment-000000.mp4,8,10\n")
        self.index.reconcile()
        self.assertEqual(self.get(first), recovered)
        temporarily_moved.rename(self.root / missing.relative_path)
        self.assertEqual(self.index.reconcile().valid, 2)
        self.assertEqual(self.get(missing).timing, PROVISIONAL)

    def test_inconsistent_manifest_keeps_utc_and_offsets_unknown(self):
        orphan = self.identity()
        self.make_file(orphan)
        session = self.root / CAMERAS[0] / ".staging" / SESSION
        session.mkdir(parents=True)
        (session / "completed.csv").write_bytes(b"segment-000000.mp4,5,6\n")
        self.assertEqual(self.index.reconcile().valid, 1)
        record = self.get(orphan)
        self.assertEqual((record.media_start_us, record.media_end_us, record.media_duration_us),
                         (None, None, DURATION))
        self.assertEqual(record.timing, UNKNOWN_TIME)

    def test_interrupted_insert_is_rolled_back_and_reconciliation_resumes(self):
        first, second = self.identity(), self.identity(camera=1)
        for identity in (first, second):
            self.make_file(identity)
            session = self.root / identity.camera_id / ".staging" / SESSION
            session.mkdir(parents=True)
            (session / "completed.csv").write_bytes(b"segment-000000.mp4,5,7\n")
        upsert = recording_index._upsert

        def interrupt(connection, record):
            upsert(connection, record)
            if record.segment_id == second:
                raise KeyboardInterrupt

        with patch.object(recording_index, "_upsert", side_effect=interrupt), self.assertRaises(KeyboardInterrupt):
            self.index.reconcile()
        reopened = RecordingIndex(self.root)
        self.assertEqual(reopened.get_recording(*first.key()).validation_state, ValidationState.VALID)
        self.assertIsNone(reopened.get_recording(*second.key()))
        self.assertEqual(self.index.reconcile().valid, 2)
        self.assertEqual(len(reopened.list_recordings()), 2)
        self.assertEqual(reopened.get_recording(*second.key()).media_start_us, 5_000_000)

    def test_rewind_and_oversized_manifests_do_not_supply_unsafe_offsets(self):
        for seq in range(3):
            self.make_file(self.identity(seq=seq))
        session = self.root / CAMERAS[0] / ".staging" / SESSION
        session.mkdir(parents=True)
        (session / "completed.csv").write_bytes(
            b"segment-000000.mp4,0,2\nsegment-000001.mp4,2,4\nsegment-000002.mp4,1,3\n"
        )
        other_session = self.root / CAMERAS[1] / ".staging" / SESSION
        other_session.mkdir(parents=True)
        (other_session / "completed.csv").write_bytes(b"segment-000000.mp4,5,7\n" * 32)
        self.make_file(self.identity(camera=1))
        with patch.object(recording_index, "MANIFEST_LIMIT", 100):
            self.assertEqual(self.index.reconcile().valid, 4)
        self.assertEqual(self.get(self.identity(seq=1)).media_start_us, DURATION)
        self.assertIsNone(self.get(self.identity(seq=2)).media_start_us)
        self.assertIsNone(self.get(self.identity(camera=1)).media_start_us)

    def test_process_exit_during_transaction_leaves_an_orphan_for_rebuild(self):
        identity = self.identity()
        self.make_file(identity)
        child = """
import os
from pathlib import Path
import sys
sys.path.insert(0, sys.argv[1])
from recording_index import FileInfo, RecordingIndex, SegmentId, UNKNOWN_TIME, ValidationState
from recording_metadata import ManifestSegment, RecordingSession, SegmentMetadata
import recording_index

index = RecordingIndex(Path(sys.argv[2]))
identity = SegmentId(sys.argv[3], sys.argv[4], 0)
index._probe = lambda *args: (ValidationState.VALID, 2_000_000)
upsert = recording_index._upsert

def crash_after_insert(connection, record):
    upsert(connection, record)
    os._exit(76)

recording_index._upsert = crash_after_insert
segment = ManifestSegment(RecordingSession(*identity.key()[:2]), 0, 0, 2_000_000)
index.register_recording(SegmentMetadata(segment, 2_000_000, UNKNOWN_TIME), FileInfo(identity.relative_path))
"""
        result = subprocess.run(
            [sys.executable, "-B", "-c", child, str(SCRIPTS), str(self.root), identity.camera_id, SESSION],
            capture_output=True, timeout=10,
        )
        self.assertEqual(result.returncode, 76, result.stderr.decode(errors="replace"))
        self.assertIsNone(self.get(identity))
        self.assertEqual(self.index.reconcile().valid, 1)
        self.assertEqual(self.get(identity).validation_state, ValidationState.VALID)

    def test_two_camera_registrations_write_concurrently(self):
        identities = self.identity(), self.identity(camera=1)
        for identity in identities:
            self.make_file(identity)
        barrier = Barrier(2)

        def probe(*_args):
            barrier.wait(timeout=5)
            return ValidationState.VALID, DURATION

        self.probe.side_effect = probe
        with ThreadPoolExecutor(max_workers=2) as executor:
            records = list(executor.map(self.register, identities))
        self.assertEqual(self.index.list_recordings(), records)

    def test_lock_and_storage_errors_preserve_inventory(self):
        identity = self.identity()
        self.make_file(identity)
        contender = RecordingIndex(self.root, timeout_s=0, min_free_bytes=0)
        with closing(sqlite3.connect(self.index.database_path)) as lock:
            lock.execute("BEGIN IMMEDIATE")
            with patch.object(contender, "_probe", return_value=(ValidationState.VALID, DURATION)):
                with self.assertRaisesRegex(sqlite3.OperationalError, "locked"):
                    contender.register_recording(self.metadata(identity), FileInfo(identity.relative_path))
        self.assertIsNone(self.get(identity))
        usage = SimpleNamespace(free=0)
        with patch.object(recording_index.shutil, "disk_usage", return_value=usage), self.assertRaises(IndexUnavailable):
            self.register(identity)
        upsert = recording_index._upsert

        def disk_full(connection, record):
            upsert(connection, record)
            raise OSError(errno.ENOSPC, "injected disk full")

        with patch.object(recording_index, "_upsert", side_effect=disk_full), self.assertRaises(OSError):
            self.register(identity)
        self.assertIsNone(self.get(identity))
        self.assertEqual(self.register(identity).validation_state, ValidationState.VALID)

    def test_sqlite_page_allowance_rejects_growth_and_keeps_committed_rows(self):
        self.index = RecordingIndex(self.root, metadata_allowance_bytes=64 * 1024, min_free_bytes=0)
        committed = []
        with patch.object(self.index, "_probe", return_value=(ValidationState.VALID, DURATION)):
            for seq in range(200):
                identity = self.identity(seq=seq)
                self.make_file(identity)
                try:
                    committed.append(self.register(identity))
                except sqlite3.OperationalError as error:
                    self.assertIn("full", str(error))
                    break
            else:
                self.fail("the index page cap did not reject growth")
        self.assertTrue(committed)
        self.assertEqual(self.index.list_recordings(), committed)
        self.assertLessEqual(self.index.database_path.stat().st_size, 64 * 1024 // 3)

    def test_database_removal_does_not_create_a_fresh_index_in_an_open_instance(self):
        self.index.database_path.rename(self.index.directory / "detached.sqlite3")
        with self.assertRaises(IndexUnavailable):
            self.index.reconcile()
        self.assertFalse(self.index.database_path.exists())

    def test_unavailable_or_replaced_root_and_camera_do_not_mark_missing(self):
        identity = self.identity()
        self.make_file(identity)
        original = self.register(identity)
        parent = (self.root / identity.relative_path).parent
        parent.rename(parent.with_name("temporarily unavailable"))
        self.assertEqual(self.index.reconcile().unavailable_cameras, (CAMERAS[0],))
        self.assertEqual(self.get(identity), original)
        moved = self.root.with_name("detached volume")
        self.root.rename(moved)
        with self.assertRaises(IndexUnavailable):
            self.index.reconcile()
        self.root.mkdir()
        with self.assertRaises(IndexUnavailable):
            self.index.reconcile()
        self.assertFalse((self.root / ".index").exists())
        self.root.rmdir()
        moved.rename(self.root)
        self.assertEqual(self.get(identity), original)

    def test_file_disappearing_during_registration_does_not_commit(self):
        identity = self.identity()
        path = self.make_file(identity)
        upsert = recording_index._upsert

        def disappear(connection, record):
            upsert(connection, record)
            path.unlink()

        with patch.object(recording_index, "_upsert", side_effect=disappear), self.assertRaises(FileNotFoundError):
            self.register(identity)
        self.assertIsNone(self.get(identity))

    def test_file_restored_during_scan_is_not_marked_missing(self):
        identity = self.identity()
        path = self.make_file(identity)
        original = self.register(identity)
        path.unlink()
        mark_missing = self.index._mark_missing

        def restore(*args):
            self.make_file(identity)
            return mark_missing(*args)

        with patch.object(self.index, "_mark_missing", side_effect=restore):
            self.assertEqual(self.index.reconcile().missing, 0)
        self.assertEqual(self.get(identity), original)

    def test_registration_rejects_traversal_and_hard_link(self):
        identity = self.identity()
        for reference in ("../outside.mp4", str(self.root / identity.relative_path),
                          identity.relative_path.replace("/", "\\"), identity.relative_path + ":stream"):
            with self.subTest(reference=reference), self.assertRaises(UnsafeRecordingPath):
                self.index.register_recording(self.metadata(identity), FileInfo(reference))
        outside = self.workspace / "outside.mp4"
        outside.write_bytes(b"outside")
        os.link(outside, self.root / identity.relative_path)
        with self.assertRaises(UnsafeRecordingPath):
            self.register(identity)
        self.assertEqual(self.index.reconcile().unverified, 1)
        self.assertIsNone(self.get(identity))
        self.probe.assert_not_called()

    def test_linked_parent_and_index_directory_are_rejected(self):
        directory = self.root / CAMERAS[0] / "finalized"
        directory.rmdir()
        outside = self.workspace / "outside"
        outside.mkdir()
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(outside), str(directory))
        else:
            directory.symlink_to(outside, target_is_directory=True)
        identity = self.identity()
        self.make_file(identity)
        with self.assertRaises(UnsafeRecordingPath):
            self.register(identity)
        self.assertEqual(self.index.reconcile().unavailable_cameras, (CAMERAS[0],))
        with self.assertRaises(UnsafeRecordingPath):
            RecordingIndex(directory)
        self.probe.assert_not_called()
        self.index.directory.rename(self.root / "old index")
        if os.name == "nt":
            _winapi.CreateJunction(str(outside), str(self.index.directory))
        else:
            self.index.directory.symlink_to(outside, target_is_directory=True)
        with self.assertRaises(UnsafeRecordingPath):
            RecordingIndex(self.root)
        self.assertFalse((outside / "recordings.sqlite3").exists())


class RecordingIndexProbeTests(ArchiveFixture):
    def test_probe_unavailable_leaves_file_unverified(self):
        identity = self.identity()
        self.make_file(identity)
        for error in (PermissionError(), subprocess.TimeoutExpired("ffprobe", 2)):
            with self.subTest(error=type(error)), patch.object(recording_index.subprocess, "run", side_effect=error):
                self.assertEqual(self.index.reconcile().unverified, 1)
        self.assertEqual(self.get(identity).validation_state, ValidationState.UNVERIFIED)
        self.assertEqual(self.get(identity).timing, UNKNOWN_TIME)

    @unittest.skipUnless(FFMPEG and FFPROBE, "FFmpeg and FFprobe are required for generated MP4s")
    def test_real_probe_indexes_playable_mp4_and_flags_truncated_copy(self):
        valid, damaged = self.identity(), self.identity(camera=1)
        path = self.root / valid.relative_path
        subprocess.run(
            [FFMPEG, "-v", "error", "-f", "lavfi", "-i", "color=s=64x64:r=5:d=2",
             "-c:v", "libx264", "-movflags", "+faststart", str(path)],
            check=True, capture_output=True, timeout=15,
        )
        contents = path.read_bytes()
        broken = self.make_file(damaged, contents[:-16])
        report = self.index.reconcile()
        self.assertEqual((report.valid, report.invalid), (1, 1))
        self.assertEqual(self.get(valid).media_duration_us, DURATION)
        self.assertEqual(self.get(valid).timing, UNKNOWN_TIME)
        self.assertEqual(self.get(damaged).validation_state, ValidationState.INVALID)
        self.assertEqual(broken.read_bytes(), contents[:-16])

    @unittest.skipUnless(FFMPEG and FFPROBE, "FFmpeg and FFprobe are required for generated MP4s")
    def test_fresh_index_recovers_independent_offsets_from_real_mp4s(self):
        source = self.root / self.identity().relative_path
        subprocess.run(
            [FFMPEG, "-v", "error", "-f", "lavfi", "-i", "color=s=64x64:r=5:d=2",
             "-c:v", "libx264", str(source)],
            check=True, capture_output=True, timeout=15,
        )
        for seq in range(1, 9):
            shutil.copyfile(source, self.root / self.identity(seq=seq).relative_path)
        session = self.root / CAMERAS[0] / ".staging" / SESSION
        session.mkdir(parents=True)
        (session / "completed.csv").write_bytes(
            b"segment-000000.mp4,0,2\nsegment-000001.mp4,1.950011,3.950011\n"
            b"segment-000002.mp4,4.290922,6.290922\nsegment-000004.mp4,\xff,6\n"
            b"segment-000005.mp4,6.674534,8.674534\nsegment-000006.mp4,8.674534,9.674534\n"
            b"segment-000007.mp4,9.674534,11.674534\nsegment-000007.mp4,9.8,11.8\n"
            b"segment-000008.mp4,11.674534,13.674534"
        )
        self.assertEqual(self.index.list_recordings(), [])
        self.assertEqual(self.index.reconcile().valid, 9)
        records = self.index.list_recordings()
        self.assertEqual([record.segment_id for record in records], [self.identity(seq=i) for i in range(9)])
        self.assertTrue(all(record.media_duration_us == DURATION for record in records))
        self.assertEqual(
            [(record.media_start_us, record.media_end_us) for record in records],
            [(0, 2_000_000), (1_950_011, 3_950_011), (4_290_922, 6_290_922), (None, None), (None, None),
             (6_674_534, 8_674_534), (None, None), (None, None), (None, None)],
        )
        self.assertTrue(all(record.timing == UNKNOWN_TIME and record.file.published_utc_us is None
                            for record in records))
        self.assertEqual(self.index.reconcile().valid, 9)
        self.assertEqual(self.index.list_recordings(), records)

    @unittest.skipUnless(FFMPEG and FFPROBE, "FFmpeg and FFprobe are required for generated MP4s")
    def test_real_same_size_and_duration_replacement_resets_provenance(self):
        identity = self.identity()
        path = self.root / identity.relative_path
        replacement = self.workspace / "replacement.mp4"
        for color, output in (("red", path), ("blue", replacement)):
            subprocess.run(
                [FFMPEG, "-v", "error", "-f", "lavfi", "-i", f"color={color}:s=64x64:r=5:d=2",
                 "-c:v", "libx264", "-movflags", "+faststart", str(output)],
                check=True, capture_output=True, timeout=15,
            )
        size = max(path.stat().st_size, replacement.stat().st_size) + 8
        for output in (path, replacement):
            padding = size - output.stat().st_size
            with output.open("ab") as stream:
                stream.write(padding.to_bytes(4, "big") + b"free" + bytes(padding - 8))
        self.assertEqual(path.stat().st_size, replacement.stat().st_size)
        replacement_bytes = replacement.read_bytes()
        self.assertNotEqual(path.read_bytes(), replacement_bytes)
        manifest = self.root / identity.camera_id / ".staging" / identity.session_id / "completed.csv"
        manifest.parent.mkdir(parents=True)
        manifest.write_bytes(b"segment-000000.mp4,0,2\n")

        original = self.register(identity, PROVISIONAL, published_utc_us=10)
        before = path.stat()
        os.utime(path, ns=(before.st_atime_ns - 2_000_000_000, before.st_mtime_ns))
        self.assertEqual(self.index.reconcile().conflicts, 0)
        self.assertEqual(self.get(identity), original)
        os.utime(replacement, ns=(before.st_atime_ns, before.st_mtime_ns))
        replacement.replace(path)
        self.assertEqual(path.stat().st_mtime_ns, before.st_mtime_ns)

        report = self.index.reconcile()
        self.assertEqual((report.conflicts, report.valid, report.invalid), (1, 1, 0))
        recovered = self.get(identity)
        self.assertEqual(recovered.validation_state, ValidationState.VALID)
        self.assertEqual(recovered.timing, UNKNOWN_TIME)
        self.assertEqual(recovered.media_duration_us, original.media_duration_us)
        self.assertEqual(recovered.file.size_bytes, original.file.size_bytes)
        self.assertIsNone(recovered.file.published_utc_us)
        self.assertIsNone(recovered.media_start_us)
        self.assertIsNone(recovered.media_end_us)
        self.assertEqual(self.index.reconcile().conflicts, 0)
        self.assertEqual(self.get(identity), recovered)
        self.assertEqual(path.read_bytes(), replacement_bytes)
