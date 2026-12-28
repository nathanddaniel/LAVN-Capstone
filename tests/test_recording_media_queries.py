"""Session-relative query and coverage tests over disposable SQLite fixtures."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import shutil
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
from threading import Event
from time import perf_counter
import tracemalloc
import unittest
from unittest.mock import patch

from test_recording_catalog import CAM1, CAM2, SESSION_A, SESSION_B

from live_recording_index import IndexStatus
from recording import PublishedRecording, StructuralEvidence, file_snapshot
import recording_catalog as catalog
from recording_index import UNKNOWN_TIME, RecordingIndex, SegmentId, ValidationState


Media = catalog.MediaInterval
Session = catalog.SessionRef
Request = catalog.PageRequest
CURRENT = IndexStatus(phase="complete")
FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")
INSERT = """
INSERT INTO recordings (
    camera_id, session_id, segment_seq, relative_path, media_start_us,
    media_end_us, media_duration_us, timestamp_confidence, timestamp_source,
    timestamp_issue, timestamp_provisional, codec, size_bytes, validation_state, published_utc_us
) VALUES (?, ?, ?, ?, ?, ?, ?, 'unknown', 'unavailable', 'insufficient_evidence', 0, 'h264', 100, ?, 123)
"""


def segment(seq, start, end, *, state="valid", camera=CAM1, session=SESSION_A):
    identity = SegmentId(camera, session, seq)
    return (*identity.key(), identity.relative_path, start, end, end - start if start is not None else 2, state)


def sequences(page):
    return [item.identity.segment_seq for item in page.items]


def spans(page):
    return [(span.media.start_us, span.media.end_us, span.kind, span.candidate_count,
             span.structurally_valid_count) for span in page.spans]


class RecordingMediaQueryTests(unittest.TestCase):
    def setUp(self):
        fixture = TemporaryDirectory(prefix="lavn-media-query-")
        self.addCleanup(fixture.cleanup)
        self.root = Path(fixture.name).resolve()
        self.index = RecordingIndex(self.root, min_free_bytes=0)
        self.session = Session(CAM1, SESSION_A)
        self.reader = catalog.RecordingCatalog(self.root, status_provider=lambda: CURRENT)

    def seed(self, *rows):
        with closing(sqlite3.connect(self.index.database_path)) as writer, writer:
            writer.executemany(INSERT, rows)

    def test_single_hit_and_exact_half_open_adjacency(self):
        self.seed(segment(0, 0, 2_000_000), segment(1, 2_000_000, 4_000_000))
        hit, = self.reader.query_media(self.session, Media(1, 2_000_000)).items
        self.assertEqual(hit.identity, SegmentId(CAM1, SESSION_A, 0))
        self.assertEqual(hit.media, Media(0, 2_000_000))
        self.assertEqual(hit.duration_us, 2_000_000)
        self.assertEqual(hit.capture, UNKNOWN_TIME)
        self.assertEqual(hit.published_utc_us, 123)
        self.assertEqual(sequences(self.reader.query_media(self.session, Media(2_000_000, 2_000_001))), [1])
        self.assertEqual(spans(self.reader.inspect_media_coverage(self.session, Media(1_000_000, 3_000_000))),
                         [(1_000_000, 3_000_000, "reported", 1, 1)])

    def test_frame_scale_and_larger_overlaps_have_no_winner(self):
        for offset, session_id in ((49_989, SESSION_A), (500_000, SESSION_B)):
            with self.subTest(offset=offset):
                start = 2_000_000 - offset
                self.seed(segment(0, 0, 2_000_000, session=session_id),
                          segment(1, start, 4_000_000, session=session_id))
                session, window = Session(CAM1, session_id), Media(start - 1, 2_000_001)
                first = self.reader.query_media(session, window, page=Request(1))
                second = self.reader.query_media(session, window, page=Request(1, first.next_cursor))
                self.assertEqual(sequences(first) + sequences(second), [0, 1])
                self.assertIsNone(second.next_cursor)
                self.assertEqual(spans(self.reader.inspect_media_coverage(session, window)),
                                 [(start - 1, start, "reported", 1, 1),
                                  (start, 2_000_000, "reported", 2, 2),
                                  (2_000_000, 2_000_001, "reported", 1, 1)])

    def test_nested_intervals_include_candidates_earlier_than_nearest_predecessor(self):
        self.seed(segment(0, 0, 10), segment(1, 2, 3), segment(2, 8, 12))
        self.assertEqual(sequences(self.reader.query_media(self.session, Media(9, 10))), [0, 2])
        self.assertEqual(spans(self.reader.inspect_media_coverage(self.session, Media(3, 8))),
                         [(3, 8, "reported", 1, 1)])

    def test_forward_jump_uses_reported_extent_and_freshness(self):
        self.seed(segment(0, 1_000_000, 2_000_000), segment(1, 2_340_911, 3_000_000))
        window = Media(2_000_000, 2_340_911)
        self.assertFalse(self.reader.query_media(self.session, window).items)
        self.assertEqual(spans(self.reader.inspect_media_coverage(self.session, window)),
                         [(2_000_000, 2_340_911, "uncovered_reported", 0, 0)])
        for provider, reason in (
            (None, "index_freshness_unknown"),
            (lambda: IndexStatus(phase="scanning"), "index_incomplete"),
            (lambda: IndexStatus(phase="complete", in_flight=1), "index_incomplete"),
        ):
            reader = catalog.RecordingCatalog(self.root, status_provider=provider)
            span, = reader.inspect_media_coverage(self.session, window).spans
            self.assertEqual((span.kind, span.reasons), ("indeterminate", (reason,)))
        with patch.object(self.reader, "_status_provider", side_effect=(CURRENT, IndexStatus(phase="complete", queued=1))):
            self.assertEqual(self.reader.inspect_media_coverage(self.session, window).spans[0].kind, "indeterminate")
        for outside in (Media(0, 1_000_000), Media(3_000_000, 3_000_001)):
            span, = self.reader.inspect_media_coverage(self.session, outside).spans
            self.assertEqual((span.kind, span.reasons), ("indeterminate", ("outside_reported_extent",)))

    def test_unplaced_rows_and_sequence_holes_are_independent_uncertainties(self):
        self.seed(segment(0, 0, 2), segment(1, None, None), segment(2, 4, 6),
                  segment(0, 0, 2, session=SESSION_B), segment(2, 4, 6, session=SESSION_B))
        window = Media(2, 4)
        for session, unknown, holes, reason in (
            (self.session, 1, False, "unknown_offsets"),
            (Session(CAM1, SESSION_B), 0, True, "sequence_holes"),
        ):
            hits = self.reader.query_media(session, window)
            self.assertFalse(hits.items)
            self.assertEqual((hits.session_evidence.unknown_offset_count, hits.session_evidence.sequence_holes),
                             (unknown, holes))
            span, = self.reader.inspect_media_coverage(session, window).spans
            self.assertEqual((span.kind, span.reasons), ("indeterminate", (reason,)))
        self.assertEqual(sequences(self.reader.list_segments(self.session, offsets="unknown")), [1])
        untouched, = self.reader.inspect_media_coverage(Session(CAM2, SESSION_A), window).spans
        self.assertIn("session_not_indexed", untouched.reasons)

    def test_session_and_camera_boundaries_keep_all_states_distinct(self):
        self.seed(*(segment(seq, 0, 2, state=state)
                    for seq, state in enumerate(("missing", "invalid", "unverified", "valid"))),
                  segment(0, 1, 3, session=SESSION_B), segment(0, 1, 3, camera=CAM2))
        window = Media(1, 2)
        hits = self.reader.query_media(self.session, window).items
        self.assertEqual([item.validation for item in hits],
                         [ValidationState.MISSING, ValidationState.INVALID, ValidationState.UNVERIFIED, ValidationState.VALID])
        self.assertEqual(spans(self.reader.inspect_media_coverage(self.session, window)),
                         [(1, 2, "reported", 4, 1)])
        for scope in (Session(CAM1, SESSION_B), Session(CAM2, SESSION_A)):
            hit, = self.reader.query_media(scope, window).items
            self.assertEqual(hit.identity.key(), (scope.camera_id, scope.session_id, 0))

    def test_empty_and_invalid_windows_never_open_sqlite(self):
        with patch.object(self.reader, "_read", side_effect=AssertionError("unexpected SQLite read")):
            for query, field in ((self.reader.query_media, "items"), (self.reader.inspect_media_coverage, "spans")):
                empty = query(self.session, Media(5, 5))
                self.assertEqual(getattr(empty, field), ())
                self.assertIsNone(empty.session_evidence.present)
                for invalid in (Media(-1, 0), Media(3, 2), Media(0, 2**63), Media(0.0, 1), Media(False, 1), (0, 1)):
                    with self.subTest(invalid=invalid), self.assertRaises(catalog.InvalidArgument):
                        query(self.session, invalid)
                with self.assertRaises(catalog.InvalidArgument):
                    query(self.session, Media(0, 0), page=Request(201))
            span, = self.reader.inspect_media_coverage(self.session, Media(0, catalog.COVERAGE_WINDOW_US + 1)).spans
            self.assertEqual((span.kind, span.reasons), ("indeterminate", ("coverage_window_limit",)))
            self.assertIsNone(span.candidate_count)

    def test_coverage_work_limit_never_reports_partial_absence_or_counts(self):
        self.seed(*(segment(seq, 2, 4) for seq in range(catalog.COVERAGE_CANDIDATE_LIMIT + 1)))
        window = Media(0, 6)
        coverage = self.reader.inspect_media_coverage(self.session, window)
        self.assertEqual(spans(coverage), [(0, 6, "indeterminate", None, None)])
        self.assertEqual(coverage.spans[0].reasons, ("coverage_candidate_limit",))
        self.assertIsNone(coverage.next_cursor)
        hits = self.reader.query_media(self.session, window, page=Request(200))
        self.assertEqual(sequences(hits), list(range(200)))
        self.assertIsNotNone(hits.next_cursor)
        full_window = self.reader.inspect_media_coverage(self.session, Media(0, catalog.COVERAGE_WINDOW_US))
        self.assertEqual(full_window.spans[0].reasons, ("coverage_candidate_limit",))

    def test_coverage_continuation_keeps_active_intervals_and_rejects_wrong_scopes(self):
        self.seed(segment(0, 0, 10), segment(1, 1, 3), segment(2, 3, 4, state="missing"),
                  segment(3, 8, 11))
        window = Media(0, 11)
        complete = self.reader.inspect_media_coverage(self.session, window)
        expected = [(0, 1, "reported", 1, 1), (1, 3, "reported", 2, 2), (3, 4, "reported", 2, 1),
                    (4, 8, "reported", 1, 1), (8, 10, "reported", 2, 2), (10, 11, "reported", 1, 1)]
        self.assertEqual(spans(complete), expected)
        first = self.reader.inspect_media_coverage(self.session, window, page=Request(1))
        result, cursor = spans(first), first.next_cursor
        while cursor:
            part = self.reader.inspect_media_coverage(self.session, window, page=Request(2, cursor))
            result.extend(spans(part))
            cursor = part.next_cursor
        self.assertEqual(result, expected)
        saved = Request(1, first.next_cursor)
        hits = self.reader.query_media(self.session, window, page=Request(1))
        for request in (
            lambda: self.reader.inspect_media_coverage(self.session, Media(0, 12), page=saved),
            lambda: self.reader.inspect_media_coverage(Session(CAM2, SESSION_A), window, page=saved),
            lambda: self.reader.inspect_media_coverage(Session(CAM1, SESSION_B), window, page=saved),
            lambda: self.reader.query_media(self.session, window, page=saved),
            lambda: self.reader.query_media(self.session, Media(1, 11), page=Request(1, hits.next_cursor)),
            lambda: catalog.RecordingCatalog(self.root).inspect_media_coverage(self.session, window, page=saved),
            lambda: self.reader.inspect_media_coverage(
                self.session, window, page=Request(1, ("A" if first.next_cursor[0] != "A" else "B") + first.next_cursor[1:]),
            ),
        ):
            with self.assertRaises(catalog.InvalidCursor):
                request()

    def test_hit_page_and_session_evidence_share_one_snapshot(self):
        self.seed(segment(0, 0, 2))
        ready, release = Event(), Event()
        original = catalog._session_evidence

        def hold(db, session):
            ready.set()
            if not release.wait(3):
                raise AssertionError("fixture did not release reader")
            return original(db, session)

        with (
            patch.object(catalog, "_session_evidence", side_effect=hold),
            patch.object(catalog, "QUERY_BUDGET_S", 4),
            ThreadPoolExecutor(max_workers=1) as pool,
            closing(sqlite3.connect(self.index.database_path, timeout=0)) as writer,
        ):
            pending = pool.submit(self.reader.query_media, self.session, Media(0, 2))
            try:
                self.assertTrue(ready.wait(2))
                writer.execute("UPDATE recordings SET media_start_us=NULL, media_end_us=NULL")
                with self.assertRaisesRegex(sqlite3.OperationalError, "locked"):
                    writer.commit()
            finally:
                release.set()
            snapshot = pending.result(3)
            self.assertEqual(sequences(snapshot), [0])
            self.assertEqual(snapshot.session_evidence.unknown_offset_count, 0)
            writer.commit()
        updated = self.reader.query_media(self.session, Media(0, 2))
        self.assertEqual(updated.items, ())
        self.assertEqual(updated.session_evidence.unknown_offset_count, 1)

    def test_exclusive_lock_does_not_return_empty_success(self):
        with closing(sqlite3.connect(self.index.database_path)) as writer:
            writer.execute("BEGIN EXCLUSIVE")
            for query in (self.reader.query_media, self.reader.inspect_media_coverage):
                start = perf_counter()
                with self.assertRaises(catalog.CatalogBusy):
                    query(self.session, Media(0, 2))
                print(f"{query.__name__} returned CatalogBusy in {(perf_counter() - start) * 1000:.1f} ms")

    @unittest.skipUnless(FFMPEG and FFPROBE, "FFmpeg and FFprobe required for generated MP4s")
    def test_fresh_rebuild_matches_live_relative_hits_and_coverage(self):
        live_root, rebuild_root = self.root / "live", self.root / "rebuilt"
        for root in (live_root, rebuild_root):
            (root / CAM1 / "finalized").mkdir(parents=True)
        live = RecordingIndex(live_root, min_free_bytes=0)
        rebuild = RecordingIndex(rebuild_root, min_free_bytes=0)
        source = self.root / "source.mp4"
        subprocess.run(
            [FFMPEG, "-v", "error", "-f", "lavfi", "-i", "color=s=64x64:r=5:d=2", "-c:v", "libx264", str(source)],
            check=True, capture_output=True, timeout=15,
        )
        manifest = []
        for seq, start, end in ((0, "0", "2"), (1, "1.950011", "3.950011"), (2, "4.290922", "6.290922")):
            identity = SegmentId(CAM1, SESSION_A, seq)
            line = f"segment-{seq:06d}.mp4,{start},{end}\n"
            manifest.append(line)
            shutil.copyfile(source, rebuild_root / identity.relative_path)
            live_path = Path(shutil.copyfile(source, live_root / identity.relative_path))
            live.register_publication(PublishedRecording(
                *identity.key(), identity.relative_path, line, 123,
                StructuralEvidence(2_000_000, file_snapshot(live_path.lstat())),
            ))
        retained = rebuild_root / CAM1 / ".staging" / SESSION_A / "completed.csv"
        retained.parent.mkdir(parents=True)
        retained.write_text("".join(manifest), encoding="ascii")
        self.assertEqual(rebuild.reconcile().valid, 3)
        before = catalog.RecordingCatalog(live_root, status_provider=lambda: CURRENT)
        after = catalog.RecordingCatalog(rebuild_root, status_provider=lambda: CURRENT)
        window = Media(0, 6_290_922)
        live_hits = before.query_media(self.session, window).items
        recovered = after.query_media(self.session, window).items
        self.assertEqual([(item.identity, item.media, item.duration_us) for item in live_hits],
                         [(item.identity, item.media, item.duration_us) for item in recovered])
        self.assertTrue(all(item.capture == UNKNOWN_TIME and item.published_utc_us is None for item in recovered))
        self.assertEqual(before.inspect_media_coverage(self.session, window).spans,
                         after.inspect_media_coverage(self.session, window).spans)

    def test_large_archive_keyset_and_bounded_coverage_projection(self):
        seconds_30 = 30_000_000
        with closing(sqlite3.connect(self.index.database_path)) as writer, writer:
            writer.executemany(INSERT, (segment(seq, seq * seconds_30, (seq + 1) * seconds_30, camera=camera)
                                        for camera in (CAM1, CAM2) for seq in range(20_160)))
        end = 20_160 * seconds_30
        late = Media(end - 201 * seconds_30, end)
        statements = []
        read = self.reader._read

        def traced(callback):
            def execute(db):
                db.set_trace_callback(statements.append)
                return callback(db)
            return read(execute)

        started = perf_counter()
        with patch.object(self.reader, "_read", traced):
            first = self.reader.query_media(self.session, late, page=Request(200))
            final = self.reader.query_media(self.session, late, page=Request(200, first.next_cursor))
        hits_ms = (perf_counter() - started) * 1000
        self.assertEqual(sequences(first) + sequences(final), list(range(19_959, 20_160)))
        self.assertEqual((len(first.items), final.next_cursor), (200, None))
        self.assertTrue(all(" OFFSET " not in sql for sql in statements))

        day = Media(end - catalog.COVERAGE_WINDOW_US, end)
        started = perf_counter()
        with patch.object(self.reader, "_read", traced):
            coverage = self.reader.inspect_media_coverage(self.session, day)
        coverage_ms = (perf_counter() - started) * 1000
        self.assertEqual(spans(coverage), [(day.start_us, end, "reported", 1, 1)])
        self.assertFalse(coverage.next_cursor)
        selects = [sql for sql in statements if "media_start_us <" in sql]
        with closing(sqlite3.connect(self.index.database_path)) as verifier:
            start = perf_counter()
            projected = sum(1 for _ in verifier.execute(selects[-1]))
            projection_ms = (perf_counter() - start) * 1000
            for sql in selects:
                plan = [row[3] for row in verifier.execute("EXPLAIN QUERY PLAN " + sql)]
                self.assertTrue(any("SEARCH recordings USING INDEX" in row and "camera_id=?" in row
                                    and "session_id=?" in row for row in plan), plan)
                self.assertFalse(any("TEMP B-TREE" in row for row in plan), plan)
        self.assertEqual(projected, 2880)

        # Measure only the Python sweep so allocation tracing cannot skew a live SQL deadline.
        interior = [(i * 2, i * 2 + 3, "valid") for i in range(catalog.COVERAGE_CANDIDATE_LIMIT)]
        whole = Media(0, interior[-1][1])
        summary = catalog.SessionEvidence(True, 0, False, whole)
        tracemalloc.start()
        try:
            count = sum(1 for _ in catalog._coverage_spans(whole, interior, summary,
                                                           catalog.CatalogEvidence("observed_current")))
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        self.assertGreater(count, 200)
        self.assertLess(peak, 8 * 1024 * 1024)
        print(f"40320-row media fixture: 201 hits over two pages in {hits_ms:.1f} ms, "
              f"2880 projected rows in {projection_ms:.1f} ms SQL/fetch, coverage in {coverage_ms:.1f} ms end-to-end; "
              f"{peak / 1024:.0f} KiB peak traced allocations in the bounded 4096-candidate sweep")
