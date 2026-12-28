"""Identity catalog tests over disposable, metadata-only SQLite archives."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import os
from pathlib import Path
import shutil
import sqlite3
import sys
from tempfile import TemporaryDirectory
from threading import Barrier, Event
from time import monotonic
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from live_recording_index import IndexStatus
import recording_catalog as catalog
from recording_index import CAMERAS, RecordingIndex, SegmentId, ValidationState
from recording_metadata import Confidence, TimingSource


CAM1, CAM2 = CAMERAS
SESSION_A = "20261225T123456123456Z-" + "1" * 32
SESSION_B = "20261225T123456123456Z-" + "2" * 32
INSERT = """
INSERT INTO recordings (
    camera_id, session_id, segment_seq, relative_path, media_start_us,
    media_end_us, media_duration_us, timestamp_confidence, timestamp_source,
    timestamp_issue, timestamp_provisional, codec, size_bytes, validation_state
) VALUES (?, ?, ?, ?, ?, ?, 30000000, 'unknown', 'unavailable', 'insufficient_evidence', 0, 'h264', 100, ?)
"""


def fixture_row(camera, session, seq, *, state="valid", offsets=True):
    identity = SegmentId(camera, session, seq)
    return (*identity.key(), identity.relative_path, seq * 30_000_000 if offsets else None,
            (seq + 1) * 30_000_000 if offsets else None, state)


class RecordingCatalogTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(prefix="lavn-catalog-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve() / "catalog #1"
        self.root.mkdir()
        self.database = RecordingIndex(self.root, min_free_bytes=0).database_path
        self.reader = catalog.RecordingCatalog(self.root)

    def seed(self, *rows):
        with closing(sqlite3.connect(self.database)) as writer, writer:
            writer.executemany(INSERT, rows)

    def test_lookup_preserves_identity_state_and_capture_provenance(self):
        self.seed(fixture_row(CAM1, SESSION_A, 0), fixture_row(CAM1, SESSION_A, 1, state="missing"),
                  fixture_row(CAM1, SESSION_A, 2, state="invalid"), fixture_row(CAM1, SESSION_A, 3, state="unverified"))
        with closing(sqlite3.connect(self.database)) as writer, writer:
            writer.execute(
                "UPDATE recordings SET timestamp_confidence='server_estimated', timestamp_source='provisional_progress',"
                " timestamp_provisional=1, timestamp_issue=NULL, capture_start_utc_us=100, capture_end_utc_us=200,"
                " published_utc_us=250 WHERE segment_seq=0",
            )
            writer.execute("UPDATE recordings SET published_utc_us=300 WHERE segment_seq=1")
        identity = SegmentId(CAM1, SESSION_A, 0)
        result = self.reader.get_recording(identity)
        self.assertEqual(result.evidence.freshness, "unknown")
        self.assertEqual(result.entry.identity, identity)
        self.assertEqual(result.entry.media, catalog.MediaInterval(0, 30_000_000))
        self.assertEqual(result.entry.duration_us, 30_000_000)
        self.assertEqual((result.entry.capture.start_utc_us, result.entry.capture.end_utc_us), (100, 200))
        self.assertEqual(result.entry.capture.provenance, TimingSource.PROVISIONAL_PROGRESS)
        self.assertTrue(result.entry.capture.provisional)
        self.assertEqual(result.entry.published_utc_us, 250)
        self.assertIsNone(self.reader.get_recording(SegmentId(CAM2, SESSION_A, 0)).entry)
        states = self.reader.list_recordings(CAM1).items
        self.assertEqual([item.validation for item in states],
                         [ValidationState.VALID, ValidationState.MISSING, ValidationState.INVALID, ValidationState.UNVERIFIED])
        self.assertEqual(states[1].capture.confidence, Confidence.UNKNOWN)
        self.assertIsNone(states[1].capture.start_utc_us)
        self.assertEqual(states[1].published_utc_us, 300)

    def test_pages_order_sessions_and_numeric_sequences(self):
        self.seed(fixture_row(CAM1, SESSION_B, 1), fixture_row(CAM1, SESSION_A, 12),
                  fixture_row(CAM1, SESSION_A, 2, offsets=False), fixture_row(CAM1, SESSION_A, 1, offsets=False),
                  fixture_row(CAM2, SESSION_A, 0))
        page = self.reader.list_recordings(CAM1, page=catalog.PageRequest(3))
        self.assertEqual([item.identity.segment_seq for item in page.items], [1, 2, 12])
        rest = self.reader.list_recordings(CAM1, page=catalog.PageRequest(1, page.next_cursor))
        self.assertEqual([item.identity.session_id for item in rest.items], [SESSION_B])
        self.assertIsNone(rest.next_cursor)
        first = self.reader.list_sessions(CAM1, page=catalog.PageRequest(1))
        self.assertEqual(first.items, (catalog.SessionRef(CAM1, SESSION_A),))
        self.assertEqual(self.reader.list_sessions(CAM1, page=catalog.PageRequest(1, first.next_cursor)).items,
                         (catalog.SessionRef(CAM1, SESSION_B),))
        session = catalog.SessionRef(CAM1, SESSION_A)
        unknown = self.reader.list_segments(session, page=catalog.PageRequest(1), offsets="unknown")
        self.assertIsNone(unknown.items[0].media)
        later = self.reader.list_segments(session, page=catalog.PageRequest(1, unknown.next_cursor), offsets="unknown")
        self.assertEqual(later.items[0].identity.segment_seq, 2)
        self.assertIsNone(later.next_cursor)

    def test_cursors_reject_wrong_scopes_and_tampering(self):
        self.seed(fixture_row(CAM1, SESSION_A, 1), fixture_row(CAM1, SESSION_A, 2))
        session = catalog.SessionRef(CAM1, SESSION_A)
        page = self.reader.list_segments(session, page=catalog.PageRequest(1))
        saved = catalog.PageRequest(1, page.next_cursor)
        for operation in (
            lambda: self.reader.list_segments(catalog.SessionRef(CAM2, SESSION_A), page=saved),
            lambda: self.reader.list_segments(catalog.SessionRef(CAM1, SESSION_B), page=saved),
            lambda: self.reader.list_segments(session, page=saved, offsets="unknown"),
            lambda: self.reader.list_recordings(CAM1, page=saved),
            lambda: self.reader.list_sessions(CAM1, page=saved),
            lambda: catalog.RecordingCatalog(self.root).list_segments(session, page=saved),
        ):
            with self.assertRaises(catalog.InvalidCursor):
                operation()
        token = page.next_cursor
        changed = ("A" if token[0] != "A" else "B") + token[1:]
        for cursor in ("", 123, "not!base64", "a" * 1025, token + "=", changed):
            with self.subTest(cursor=str(cursor)[:20]), self.assertRaises(catalog.InvalidCursor):
                self.reader.list_segments(session, page=catalog.PageRequest(1, cursor))

    def test_invalid_ids_page_sizes_and_filters(self):
        for limit in (0, -1, 201, True, 1.5, None):
            with self.subTest(limit=limit), self.assertRaises(catalog.InvalidArgument):
                self.reader.list_recordings(CAM1, page=catalog.PageRequest(limit))
        for camera in ("../camera", "not-configured", None):
            with self.subTest(camera=camera), self.assertRaises(catalog.InvalidArgument):
                self.reader.list_sessions(camera)
        with self.assertRaises(catalog.InvalidArgument):
            self.reader.list_segments(catalog.SessionRef(CAM1, "../session"))
        with self.assertRaises(catalog.InvalidArgument):
            self.reader.list_segments(catalog.SessionRef(CAM1, SESSION_A), offsets="estimated")
        with self.assertRaises(catalog.InvalidArgument):
            self.reader.get_recording("camera/session/1")

    def test_database_replacement_and_unavailability(self):
        self.seed(fixture_row(CAM1, SESSION_A, 1), fixture_row(CAM1, SESSION_A, 2))
        page = self.reader.list_recordings(CAM1, page=catalog.PageRequest(1))
        old = self.database.with_name("original.sqlite3")
        self.database.rename(old)
        with self.assertRaises(catalog.CatalogUnavailable):
            self.reader.list_recordings(CAM1)
        shutil.copyfile(old, self.database)
        with self.assertRaises(catalog.CatalogReplaced):
            self.reader.list_recordings(CAM1, page=catalog.PageRequest(1, page.next_cursor))
        reopened = catalog.RecordingCatalog(self.root)
        with self.assertRaises(catalog.InvalidCursor):
            reopened.list_recordings(CAM1, page=catalog.PageRequest(1, page.next_cursor))

    def test_linked_paths_are_unavailable(self):
        directory = self.database.parent
        outside = self.root / "old index"
        directory.rename(outside)
        if os.name == "nt":
            import _winapi

            _winapi.CreateJunction(str(outside), str(directory))
        else:
            directory.symlink_to(outside, target_is_directory=True)
        with self.assertRaises(catalog.CatalogUnavailable):
            self.reader.list_sessions(CAM1)
        with self.assertRaises(catalog.CatalogUnavailable):
            catalog.RecordingCatalog(self.root)

    def test_read_only_reader_does_not_create_or_migrate(self):
        empty = self.root / "empty"
        empty.mkdir()
        with self.assertRaises(catalog.CatalogUnavailable):
            catalog.RecordingCatalog(empty)
        self.assertEqual(list(empty.iterdir()), [])
        with closing(sqlite3.connect(self.database)) as writer, writer:
            writer.execute("PRAGMA user_version = 1")
        before = self.database.read_bytes()
        with self.assertRaises(catalog.CatalogIncompatible):
            catalog.RecordingCatalog(self.root)
        self.assertEqual(self.database.read_bytes(), before)
        self.assertEqual([p.name for p in self.database.parent.iterdir()], [self.database.name])

    def test_wal_header_and_corrupt_database_are_rejected_without_sidecars(self):
        with closing(sqlite3.connect(self.database)) as writer:
            self.assertEqual(writer.execute("PRAGMA journal_mode=WAL").fetchone()[0], "wal")
        for contents in (self.database.read_bytes(), b"corrupt"):
            self.database.write_bytes(contents)
            with self.assertRaises(catalog.CatalogIncompatible):
                catalog.RecordingCatalog(self.root)
            self.assertEqual(list(self.database.parent.iterdir()), [self.database])
            self.assertEqual(self.database.read_bytes(), contents)

    def test_queries_do_not_write_create_files_or_inspect_media(self):
        self.seed(fixture_row(CAM1, SESSION_A, 0))
        before = self.database.read_bytes()
        with (
            patch.object(RecordingIndex, "__init__", side_effect=AssertionError("writer constructor")),
            patch.object(RecordingIndex, "list_recordings", side_effect=AssertionError("unbounded listing")),
            patch.object(RecordingIndex, "reconcile", side_effect=AssertionError("reconciliation")),
            patch.object(RecordingIndex, "_probe", side_effect=AssertionError("media probe")),
            patch.object(Path, "iterdir", side_effect=AssertionError("archive traversal")),
        ):
            reader = catalog.RecordingCatalog(self.root)
            self.assertEqual(reader._read(lambda db: db.execute("PRAGMA query_only").fetchone()[0]), 1)
            with self.assertRaises(catalog.CatalogUnavailable):
                reader._read(lambda db: db.execute("DELETE FROM recordings"))
            self.assertEqual(len(reader.list_sessions(CAM1).items), 1)
            self.assertEqual(len(reader.list_segments(catalog.SessionRef(CAM1, SESSION_A)).items), 1)
            self.assertEqual(len(reader.list_recordings(CAM1).items), 1)
        self.assertEqual(self.database.read_bytes(), before)
        self.assertEqual(list(self.root.rglob("*")), [self.database.parent, self.database])

    def test_lock_contention_is_typed_and_uncommitted_changes_are_invisible(self):
        self.seed(fixture_row(CAM1, SESSION_A, 0), fixture_row(CAM1, SESSION_A, 1))
        with closing(sqlite3.connect(self.database)) as writer:
            writer.execute("BEGIN IMMEDIATE")
            writer.execute("UPDATE recordings SET validation_state='missing',published_utc_us=100")
            observed = self.reader.list_recordings(CAM1)
            self.assertTrue(all(item.validation is ValidationState.VALID and item.published_utc_us is None
                                for item in observed.items))
            writer.commit()
            observed = self.reader.list_recordings(CAM1)
            self.assertTrue(all(item.validation is ValidationState.MISSING and item.published_utc_us == 100
                                for item in observed.items))
            writer.execute("BEGIN EXCLUSIVE")
            start = monotonic()
            with self.assertRaises(catalog.CatalogBusy):
                self.reader.list_recordings(CAM1)
            elapsed = monotonic() - start
            self.assertLess(elapsed, 0.5)
            print(f"Catalog exclusive lock returned CatalogBusy in {elapsed * 1000:.1f} ms")
        self.assertEqual(len(self.reader.list_recordings(CAM1).items), 2)

    def test_reader_limit_and_cooperative_budget_release_all_slots(self):
        entered = Barrier(3)
        resume = Event()

        def hold_read(db):
            entered.wait(3)
            if not resume.wait(3):
                raise AssertionError("fixture failed to release reads")
            return db.execute("SELECT 1").fetchone()[0]

        with patch.object(catalog, "QUERY_BUDGET_S", 5), ThreadPoolExecutor(max_workers=2) as pool:
            first, second = [pool.submit(self.reader._read, hold_read) for _ in range(2)]
            try:
                entered.wait(3)
                with self.assertRaises(catalog.CatalogBusy):
                    self.reader.list_sessions(CAM1)
            finally:
                resume.set()
            self.assertEqual([first.result(3), second.result(3)], [1, 1])
        start = monotonic()
        with self.assertRaises(catalog.QueryBudgetExceeded):
            self.reader._read(lambda db: db.execute(
                "WITH RECURSIVE n(x) AS (VALUES(0) UNION ALL SELECT x+1 FROM n WHERE x<100000000) "
                "SELECT sum(x) FROM n",
            ).fetchone())
        elapsed = monotonic() - start
        self.assertLess(elapsed, 1)
        print(f"Catalog cooperative SQL budget interrupted the query in {elapsed * 1000:.1f} ms")
        self.assertFalse(self.reader.list_sessions(CAM1).items)

    def test_evidence_observes_optional_status_outside_read_slots(self):
        current = IndexStatus(phase="complete")
        pending = IndexStatus(phase="complete", queued=1, in_flight=1)
        with patch.object(self.reader, "_status_provider", side_effect=(current, pending)):
            evidence = self.reader.list_sessions(CAM1).evidence
        self.assertEqual(evidence, catalog.CatalogEvidence("incomplete", "complete", 1, 1))
        with patch.object(self.reader, "_status_provider", return_value=current):
            self.assertEqual(self.reader.list_sessions(CAM1).evidence.freshness, "observed_current")
        with patch.object(self.reader, "_status_provider", side_effect=OSError):
            self.assertEqual(self.reader.list_sessions(CAM1).evidence.freshness, "unknown")

    def test_full_40320_row_traversal_with_bounded_pages_and_index_plans(self):
        with closing(sqlite3.connect(self.database)) as writer, writer:
            writer.executemany(INSERT, (fixture_row(camera, session, seq)
                                        for camera in CAMERAS for session in (SESSION_A, SESSION_B)
                                        for seq in range(10_080)))
        start = monotonic()
        pages = 0
        largest = 0
        for camera in CAMERAS:
            cursor = None
            count = 0
            while True:
                result = self.reader.list_recordings(camera, page=catalog.PageRequest(200, cursor))
                largest = max(largest, len(result.items))
                self.assertLessEqual(len(result.items), 200)
                for entry in result.items:
                    session = SESSION_A if count < 10_080 else SESSION_B
                    self.assertEqual(entry.identity.key(), (camera, session, count % 10_080))
                    count += 1
                pages += 1
                cursor = result.next_cursor
                if cursor is None:
                    break
            self.assertEqual(count, 20_160)
        print(f"Catalog traversed 40320 rows in {pages} pages, max {largest}/page, {monotonic() - start:.3f} s")
        for operation in (
            lambda: self.reader.get_recording(SegmentId(CAM1, SESSION_A, 12)),
            lambda: self.reader.list_recordings(CAM1),
            lambda: self.reader.list_sessions(CAM1),
            lambda: self.reader.list_segments(catalog.SessionRef(CAM1, SESSION_A), offsets="unknown"),
        ):
            statements = []
            read = self.reader._read

            def traced(callback):
                def execute(db):
                    db.set_trace_callback(statements.append)
                    return callback(db)
                return read(execute)

            with patch.object(self.reader, "_read", traced):
                operation()
            select, = [s for s in statements if "FROM recordings" in s]
            with closing(sqlite3.connect(self.database)) as verifier:
                plan = [row[3] for row in verifier.execute("EXPLAIN QUERY PLAN " + select)]
            self.assertTrue(any("SEARCH recordings USING" in row and "INDEX" in row for row in plan), plan)
            self.assertFalse(any("TEMP B-TREE" in row for row in plan), plan)
