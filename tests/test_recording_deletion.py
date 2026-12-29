"""RD-1 through RD-10. Destructive operations are confined to disposable fixtures."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic
import unittest
from unittest.mock import patch
from uuid import uuid4

import test_authorized_live_integration as authorized
import test_live_loopback as whep
import test_live_transport_comparison as compare
import test_recording_http as historical
from test_retention_planning import AS_OF, CAM1, CAM2, CUTOFF, NOW, SESSION_A, insert_row, _INSERT

from recording import PublishedRecording, RecordingConfig, RecordingLimitReached, RecordingStore, StructuralEvidence, file_snapshot
from recording_catalog import CatalogError, RecordingCatalog
from recording_deletion import DeletionState as DS, RecordingDeletion, TestRetentionPolicy
from recording_index import RecordingIndex, SegmentId, ValidationState
from recording_media import AuthorizationDecision, MediaDeletionReserved, RecordingMediaAccess, RecordingMissing
from retention_planning import Category, DELETION_JOURNAL, QUARANTINE_DIRECTORY, RETENTION_SECONDS, RetentionPlanner


POLICY = TestRetentionPolicy(RETENTION_SECONDS)
CONTEXT = object()


def allow(context, identity):
    return context is CONTEXT


class Interruption(RuntimeError):
    pass


def interrupt_at(name):
    def interrupt(point):
        if point == name:
            raise Interruption(point)
    return interrupt


class DisposableArchive:
    def __init__(self, root, cameras=(CAM1, CAM2)):
        self.root = root
        self.cameras = cameras
        self.config = RecordingConfig(root, 20_000_000, 1)
        for camera in cameras:
            for name in ("finalized", QUARANTINE_DIRECTORY):
                (root / camera / name).mkdir(parents=True)
        self.index = RecordingIndex(root, camera_ids=cameras, timeout_s=0.05, min_free_bytes=0)
        self.catalog = RecordingCatalog(root, camera_ids=cameras)
        self.planner = RetentionPlanner(self.config, cameras=cameras)

    def add(self, camera=None, seq=0, published=CUTOFF, state="valid", data=b"disposable synthetic media"):
        identity = SegmentId(camera or self.cameras[0], SESSION_A, seq)
        path = self.root / identity.relative_path
        path.write_bytes(data)
        with closing(sqlite3.connect(self.index.database_path)) as db, db:
            db.execute(_INSERT, insert_row(identity, path, published, state))
        return identity, path

    def candidate(self, identity):
        return next(item for item in self.planner.plan(AS_OF, active_sessions=frozenset()).candidates
                    if item.identity == identity)

    def delete_component(self, authorize=allow):
        return RecordingDeletion(self.index, self.catalog, authorize=authorize)

    def quarantine(self, camera=None):
        return self.root / (camera or self.cameras[0]) / QUARANTINE_DIRECTORY

    def media(self):
        return RecordingMediaAccess(RecordingCatalog(self.root, camera_ids=self.cameras),
                                    authorize=lambda *_: AuthorizationDecision.ALLOW)

    def row(self, identity):
        return self.catalog._read(lambda db: tuple(self.index._get_row(db, identity)))


@unittest.skipUnless(os.name == "nt", "destructive fixtures require the Windows NTFS backend")
class DeletionTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(prefix="lavn-deletion-")
        self.addCleanup(temporary.cleanup)
        self.parent = Path(temporary.name).resolve()
        self.archive = DisposableArchive(self.parent / "archive")
        self.identity, self.path = self.archive.add()
        self.peer, self.peer_path = self.archive.add(CAM2)
        self.candidate = self.archive.candidate(self.identity)
        self.manager = self.archive.delete_component()

    def delete(self, *, as_of=AS_OF, context=CONTEXT):
        return self.manager.delete(self.candidate, policy=POLICY, as_of=as_of, context=context)

    def recover(self):
        return self.archive.delete_component().recover(self.identity, policy=POLICY, as_of=AS_OF, context=CONTEXT)

    def crash(self, point):
        with patch.object(self.manager, "_checkpoint", side_effect=interrupt_at(point)):
            with self.assertRaises(Interruption):
                self.delete()

    def parked(self):
        path, = self.archive.quarantine().glob("*.mp4")
        return path

    def assert_missing(self):
        self.assertFalse(self.path.exists())
        self.assertEqual(self.archive.index.get_recording(*self.identity.key()).validation_state,
                         ValidationState.MISSING)

    def test_rd1_rd6_rd10_explicit_authorization_and_success(self):
        before = self.archive.row(self.identity)
        peer_row, peer_data = self.archive.row(self.peer), self.peer_path.read_bytes()
        with patch.object(self.manager, "authorize", return_value=False):
            self.assertEqual(self.delete().state, DS.DENIED)
        self.assertEqual(self.delete(context=None).state, DS.DENIED)
        self.assertEqual(self.recover().state, DS.NO_INTENT)
        self.assertTrue(self.path.exists())
        self.assertEqual(list(self.archive.quarantine().iterdir()), [])
        result = self.delete()
        self.assertEqual(result.state, DS.COMPLETED)
        self.assertEqual((result.selected_logical_bytes, result.moved_logical_bytes,
                          result.quarantined_logical_bytes, result.removed_logical_bytes),
                         (self.candidate.logical_bytes, self.candidate.logical_bytes, 0, self.candidate.logical_bytes))
        self.assertGreater(result.volume_free_before, 0)
        self.assertGreater(result.volume_free_after, 0)
        self.assert_missing()
        after = self.archive.row(self.identity)
        self.assertEqual(before[:-2], after[:-2])
        self.assertEqual(before[-1], after[-1])
        self.assertEqual(self.archive.row(self.peer), peer_row)
        self.assertEqual(self.peer_path.read_bytes(), peer_data)
        with self.assertRaises(RecordingMissing):
            self.archive.media().open_recording(self.identity, CONTEXT)
        self.assertEqual(self.delete().state, DS.ALREADY_COMPLETED)
        self.assertEqual(self.recover().removed_logical_bytes, 0)
        # Reconciliation can neither see quarantine as finalized nor restore the missing row.
        with patch.object(self.archive.index, "_probe", return_value=(ValidationState.VALID, 30_000_000)):
            self.archive.index.reconcile()
        self.assert_missing()

    def test_rd1_fresh_cutoff_and_new_publication_evidence(self):
        from datetime import timedelta

        self.assertEqual(self.delete(as_of=AS_OF - timedelta(microseconds=1)).state, DS.INELIGIBLE)
        for column, value in (("published_utc_us", None), ("published_utc_us", NOW + 1)):
            with closing(sqlite3.connect(self.archive.index.database_path)) as db, db:
                db.execute(f"UPDATE recordings SET {column}=? WHERE camera_id=?", (value, CAM1))
            self.assertEqual(self.delete().state, DS.INELIGIBLE)
        with closing(sqlite3.connect(self.archive.index.database_path)) as db, db:
            db.execute("UPDATE recordings SET published_utc_us=?, timestamp_confidence='server_estimated', "
                       "timestamp_source='paced_progress', timestamp_issue=NULL, capture_start_utc_us=?, "
                       "capture_end_utc_us=? WHERE camera_id=?", (CUTOFF, CUTOFF, CUTOFF + 1, CAM1))
        self.assertEqual(self.delete().state, DS.INELIGIBLE)
        self.assertTrue(self.path.exists())
        self.assertEqual(list(self.archive.quarantine().iterdir()), [])

    def test_rd1_rd2_changed_row_changed_file_and_no_snapshot_are_protected(self):
        snapshot = self.archive.row(self.identity)[-1]
        with closing(sqlite3.connect(self.archive.index.database_path)) as db, db:
            db.execute("UPDATE recordings SET file_snapshot=NULL WHERE camera_id=?", (CAM1,))
        self.assertEqual(self.delete().state, DS.STALE)
        with closing(sqlite3.connect(self.archive.index.database_path)) as db, db:
            db.execute("UPDATE recordings SET media_start_us=5, media_end_us=30000005, file_snapshot=? WHERE camera_id=?",
                       (snapshot, CAM1))
        self.assertEqual(self.delete().state, DS.STALE)
        self.candidate = self.archive.candidate(self.identity)
        data = b"x" * self.path.stat().st_size
        replacement = self.path.with_suffix(".replacement")
        replacement.write_bytes(data)
        attributes = self.path.stat()
        os.utime(replacement, ns=(attributes.st_atime_ns, attributes.st_mtime_ns))
        os.replace(replacement, self.path)
        self.assertEqual(self.delete().state, DS.STALE)
        self.assertEqual(self.path.read_bytes(), data)
        self.assertEqual(list(self.archive.quarantine().iterdir()), [])

    def test_rd2_hard_links_are_rejected(self):
        alias = self.path.with_suffix(".alias")
        try:
            os.link(self.path, alias)
        except OSError as error:
            self.skipTest(f"hard-link creation unavailable ({error.winerror})")
        self.assertEqual(self.delete().state, DS.UNSAFE)
        self.assertTrue(alias.exists() and self.path.exists())

    def test_rd2_symbolic_file_links_are_rejected(self):
        target = self.parent / "outside"
        self.path.rename(target)
        try:
            self.path.symlink_to(target)
        except OSError as error:
            self.skipTest(f"symlink creation unavailable ({error.winerror})")
        self.assertEqual(self.delete().state, DS.UNSAFE)
        self.assertTrue(target.exists())

    def test_rd2_quarantine_junction_and_replaced_root_are_refused(self):
        path = self.archive.quarantine()
        path.rmdir()
        target = self.parent / "external fixture"
        target.mkdir()
        sentinel = target / "proof.txt"
        sentinel.write_text("untouched", encoding="ascii")
        outcome = subprocess.run(["cmd", "/d", "/c", "mklink", "/J", str(path), str(target)],
                                 capture_output=True, timeout=5)
        if outcome.returncode:
            self.skipTest("fixture cannot create a junction")
        try:
            self.assertEqual(self.delete().state, DS.UNSAFE)
            self.assertEqual(sentinel.read_text(encoding="ascii"), "untouched")
        finally:
            path.rmdir()
        self.archive.root.rename(self.parent / "original archive")
        self.archive.root.mkdir()
        self.assertEqual(self.delete().state, DS.UNAVAILABLE)

    def test_rd3_active_reader_and_blocked_open_reservation(self):
        media = self.archive.media()
        with media.open_recording(self.identity, CONTEXT) as opened:
            self.assertEqual(self.delete().state, DS.BUSY)
            with opened._borrow_media() as (stream, size):
                self.assertEqual(len(stream.read()), size)
        acquired, resume = Event(), Event()

        def pause(name):
            if name == "after_intent":
                acquired.set()
                if not resume.wait(4):
                    raise TimeoutError("fixture reservation not released")

        with patch.object(self.manager, "_checkpoint", side_effect=pause), ThreadPoolExecutor(1) as executor:
            work = executor.submit(self.delete)
            try:
                self.assertTrue(acquired.wait(3))
                with self.assertRaises(MediaDeletionReserved):
                    self.archive.media().open_recording(self.identity, CONTEXT)
                with media.open_recording(self.peer, CONTEXT) as peer:
                    self.assertEqual(peer.descriptor.identity, self.peer)
            finally:
                resume.set()
            self.assertEqual(work.result(timeout=5).state, DS.COMPLETED)

    def test_rd3_inflight_media_open_has_priority_and_releases_on_exception(self):
        media = self.archive.media()
        entered, resume = Event(), Event()

        def paused(identity):
            entered.set()
            if not resume.wait(4):
                raise TimeoutError
            raise RecordingMissing

        with patch.object(media._catalog, "_lookup_media", side_effect=paused), ThreadPoolExecutor(1) as executor:
            opening = executor.submit(media.open_recording, self.identity, CONTEXT)
            try:
                self.assertTrue(entered.wait(3))
                self.assertEqual(self.delete().state, DS.BUSY)
            finally:
                resume.set()
            with self.assertRaises(RecordingMissing):
                opening.result(timeout=5)
        self.assertEqual(self.delete().state, DS.COMPLETED)

    def test_rd4_every_boundary_can_restart_and_retry(self):
        points = ("before_intent", "after_intent", "after_rename", "after_move", "after_index", "after_remove")
        for camera_seq, point in enumerate(points, 1):
            with self.subTest(point=point):
                self.identity, self.path = self.archive.add(seq=camera_seq)
                self.candidate = self.archive.candidate(self.identity)
                self.crash(point)
                self.manager = self.archive.delete_component()
                if point == "before_intent":
                    self.assertTrue(self.path.exists())
                    self.assertIn(self.recover().state, (DS.NO_INTENT, DS.AMBIGUOUS))
                    resumed = self.delete()
                else:
                    resumed = self.recover()
                self.assertEqual(resumed.state, DS.COMPLETED, point)
                self.assert_missing()
                self.assertEqual(self.recover().state, DS.ALREADY_COMPLETED)

    def test_rd5_quarantine_name_collision_never_overwrites_and_is_bounded(self):
        token = uuid4()
        collision = self.archive.quarantine() / (token.hex + ".mp4")
        def collide(point):
            if point == "before_rename":
                collision.write_bytes(b"unrelated file")
        with patch("recording_deletion.uuid4", return_value=token), patch.object(self.manager, "_checkpoint", collide):
            self.assertEqual(self.delete().state, DS.AMBIGUOUS)
        self.assertEqual(collision.read_bytes(), b"unrelated file")
        self.assertTrue(self.path.exists())
        self.assertEqual(self.recover().state, DS.AMBIGUOUS)

    def test_rd5_replacement_original_and_changed_quarantine_are_preserved(self):
        self.crash("after_move")
        parked = self.parked()
        original = parked.read_bytes()
        self.path.write_bytes(b"new original name")
        self.assertEqual(self.recover().state, DS.AMBIGUOUS)
        self.assertEqual(self.path.read_bytes(), b"new original name")
        self.assertEqual(parked.read_bytes(), original)
        self.path.unlink()
        parked.write_bytes(b"changed quarantined bytes")
        self.assertEqual(self.recover().state, DS.AMBIGUOUS)
        self.assertEqual(parked.read_bytes(), b"changed quarantined bytes")

    def test_rd5_byte_change_after_rename_before_checkpoint_is_ambiguous(self):
        self.crash("after_rename")
        parked = self.parked()
        observed = parked.stat()
        changed = b"x" * observed.st_size
        parked.write_bytes(changed)
        os.utime(parked, ns=(observed.st_atime_ns, observed.st_mtime_ns))
        self.assertEqual(self.recover().state, DS.AMBIGUOUS)
        self.assertEqual(parked.read_bytes(), changed)
        self.assertEqual(self.archive.index.get_recording(*self.identity.key()).validation_state, ValidationState.VALID)

    def test_rd5_torn_journal_preserves_parked_media(self):
        self.crash("after_move")
        parked = self.parked()
        before = parked.read_bytes()
        with (self.archive.quarantine() / DELETION_JOURNAL).open("ab") as journal:
            journal.write(b'"inde')
        self.assertEqual(self.recover().state, DS.AMBIGUOUS)
        self.assertEqual(parked.read_bytes(), before)

    def test_rd5_rd6_index_change_after_commit_blocks_removal(self):
        def rewrite(point):
            if point == "after_index":
                with closing(sqlite3.connect(self.archive.index.database_path)) as db, db:
                    db.execute("UPDATE recordings SET media_start_us=5, media_end_us=30000005 WHERE camera_id=?",
                               (CAM1,))
        with patch.object(self.manager, "_checkpoint", rewrite):
            self.assertEqual(self.delete().state, DS.AMBIGUOUS)
        self.assertTrue(self.parked().is_file())
        self.assertEqual(self.recover().state, DS.AMBIGUOUS)
        self.assertEqual(self.archive.index.get_recording(*self.identity.key()).media_start_us, 5)

    def test_rd6_row_changed_while_persisting_intent_blocks_the_move(self):
        def rewrite(point):
            if point == "after_intent":
                with closing(sqlite3.connect(self.archive.index.database_path)) as db, db:
                    db.execute("UPDATE recordings SET media_start_us=5, media_end_us=30000005 WHERE camera_id=?",
                               (CAM1,))
        with patch.object(self.manager, "_checkpoint", rewrite):
            self.assertEqual(self.delete().state, DS.STALE)
        self.assertTrue(self.path.exists())
        self.assertEqual(list(self.archive.quarantine().glob("*.mp4")), [])
        self.assertEqual(self.recover().state, DS.STALE)

    def test_rd5_rd6_locked_index_and_changed_row_preserve_quarantine(self):
        self.crash("after_move")
        parked = self.parked()
        connection = sqlite3.connect(self.archive.index.database_path, isolation_level=None)
        with closing(connection):
            connection.execute("BEGIN IMMEDIATE")
            started = monotonic()
            self.assertEqual(self.recover().state, DS.BUSY)
            self.assertLess(monotonic() - started, 1)
            self.assertTrue(parked.exists())
            connection.execute("UPDATE recordings SET media_start_us=5, media_end_us=30000005 WHERE camera_id=?", (CAM1,))
            connection.execute("COMMIT")
        self.assertEqual(self.recover().state, DS.AMBIGUOUS)
        self.assertTrue(parked.exists())
        self.assertEqual(self.archive.index.get_recording(*self.identity.key()).media_start_us, 5)

    def test_rd5_rd6_unavailable_or_replaced_index_preserves_quarantine(self):
        self.crash("after_index")
        parked = self.parked()
        database = self.archive.index.database_path
        saved = database.with_suffix(".saved")
        database.rename(saved)
        self.assertEqual(self.recover().state, DS.UNAVAILABLE)
        database.write_bytes(saved.read_bytes())
        self.assertEqual(self.recover().state, DS.UNAVAILABLE)
        self.assertTrue(parked.exists())
        database.unlink()
        saved.rename(database)
        self.assertEqual(self.recover().state, DS.COMPLETED)

    def test_rd6_reconciliation_cannot_resurrect_a_quarantined_original(self):
        self.crash("after_move")
        parked = self.parked()
        peer_row = self.archive.row(self.peer)
        with patch.object(self.archive.index, "_probe", return_value=(ValidationState.VALID, 30_000_000)) as probe:
            self.archive.index.reconcile()
        self.assertEqual([call.args[0] for call in probe.call_args_list], [self.peer_path])
        self.assert_missing()
        self.assertTrue(parked.is_file())
        self.assertEqual(self.archive.row(self.peer), peer_row)
        self.assertEqual(self.recover().state, DS.COMPLETED)
        self.assert_missing()

    def test_rd7_quarantine_and_journal_are_charged_until_removal(self):
        before = self.archive.planner.plan(AS_OF, active_sessions=frozenset())
        self.crash("after_move")
        middle = self.archive.planner.plan(AS_OF, active_sessions=frozenset())
        usage = {item.category: item.logical_bytes for item in middle.cameras[0].categories}
        self.assertEqual(usage[Category.QUARANTINED], self.candidate.logical_bytes)
        self.assertGreater(usage[Category.DELETION_JOURNAL], 0)
        self.assertEqual(middle.observed_recording_bytes, before.observed_recording_bytes
                         + usage[Category.DELETION_JOURNAL])
        store = RecordingStore(RecordingConfig(self.archive.root, 2 * middle.cameras[0].logical_bytes, 1), "ffprobe")
        with self.assertRaises(RecordingLimitReached):
            store.check_capacity(self.archive.root / CAM1)
        self.assertEqual(self.recover().removed_logical_bytes, self.candidate.logical_bytes)
        after = self.archive.planner.plan(AS_OF, active_sessions=frozenset())
        usage = {item.category: item.logical_bytes for item in after.cameras[0].categories}
        self.assertNotIn(Category.QUARANTINED, usage)
        self.assertEqual(after.observed_recording_bytes, before.observed_recording_bytes
                         - self.candidate.logical_bytes + usage[Category.DELETION_JOURNAL])

    def test_rd4_abrupt_subprocess_exit_then_new_component_recovers(self):
        exited = subprocess.run([sys.executable, "-B", __file__, "interrupt", str(self.archive.root)],
                                capture_output=True, text=True, timeout=15)
        self.assertEqual(exited.returncode, 71, exited.stderr)
        self.assertFalse(self.path.exists())
        self.assertTrue(self.parked().exists())
        self.assertEqual(self.recover().state, DS.COMPLETED)
        self.assert_missing()


@unittest.skipUnless(os.environ.get("LAVN_RUN_DELETION_LIVE") == "1" and authorized.ENABLED,
                     "enable LAVN_RUN_DELETION_LIVE and LAVN_RUN_AUTHORIZED_LIVE with the Windows fixture tools")
class LiveDeletionTests(unittest.TestCase):
    def test_rd8_two_recorders_and_authorized_viewers_survive_deletion(self):
        with compare.fixture_for(authorized.AuthorizedFixture) as fixture:
            archive = DisposableArchive(fixture.archive, whep.NAMES)
            first, second = whep.NAMES
            generated = fixture.root / "historical-source.mp4"
            subprocess.run([whep.faults.FFMPEG, "-v", "error", "-f", "lavfi", "-i",
                            "testsrc2=size=160x96:rate=10:duration=2", "-an", "-c:v", "libx264", str(generated)],
                           check=True, capture_output=True, timeout=15)
            sample = generated.read_bytes()

            def publish_old(camera):
                identity = SegmentId(camera, SESSION_A, 900)
                path = fixture.archive / identity.relative_path
                path.write_bytes(sample)
                validation, duration = archive.index._probe(path, len(sample))
                self.assertEqual((validation, duration), (ValidationState.VALID, 2_000_000))
                archive.index.register_publication(PublishedRecording(
                    *identity.key(), identity.relative_path, "segment-000900.mp4,0,2\n", CUTOFF,
                    StructuralEvidence(duration, file_snapshot(path.lstat()))))
                return identity, path

            old, old_path = publish_old(first)
            peer, peer_path = publish_old(second)
            peer_candidate = archive.candidate(peer)
            candidate = archive.candidate(old)
            # The explicit empty staging truth was used only before capture began.
            peer_bytes = peer_path.read_bytes()
            compare.start_sources(fixture)
            fixture.start_recorders()

            def current():
                try:
                    rows = {name: {item.identity for item in archive.catalog.list_recordings(name).items
                                   if item.validation is ValidationState.VALID and item.published_utc_us != CUTOFF}
                            for name in whep.NAMES}
                    return rows if all(rows.values()) else None
                except CatalogError:
                    return None

            fixture.wait_for(current, "both synthetic recording workers indexing")
            with fixture.delivery(archive.catalog, whep.NAMES) as server:
                fixture.viewer_origin = server.origin
                browser = whep.Browser(fixture)
                fixture.open_view(browser)
                fixture.sign_in(browser)
                fixture.wait_for(lambda: fixture.frames(browser), "both authorized live frames")
                started = monotonic()
                before_frames = browser.sample()
                before = fixture.wait_for(current, "initial current recordings")
                launches = fixture.launches()
                stage = [path for name in whep.NAMES for path in (fixture.archive / name / ".staging").iterdir()]
                manifests = {path: path.read_bytes() for session in stage
                             if (path := session / "completed.csv").is_file()}
                self.assertEqual(len(stage), 2)
                self.assertEqual(len(manifests), 2)
                active = archive.planner.plan(AS_OF)
                self.assertFalse(active.complete)
                self.assertEqual(active.candidates, ())

                manager = archive.delete_component()
                with server.media.open_recording(old, server._context):
                    self.assertEqual(manager.delete(candidate, policy=POLICY, as_of=AS_OF, context=CONTEXT).state,
                                     DS.BUSY)
                with closing(sqlite3.connect(archive.index.database_path, isolation_level=None)) as db:
                    db.execute("BEGIN EXCLUSIVE")
                    self.assertEqual(manager.delete(peer_candidate, policy=POLICY, as_of=AS_OF, context=CONTEXT).state,
                                     DS.BUSY)
                self.assertTrue(peer_path.exists())
                result = manager.delete(candidate, policy=POLICY, as_of=AS_OF, context=CONTEXT)
                self.assertEqual(result.state, DS.COMPLETED)
                self.assertFalse(old_path.exists())

                auth = historical.sign_in(server, fixture.token)
                self.assertEqual(historical.request(server, "GET", historical.media_path(old), auth)[0], 404)
                unaffected = [peer, *(min(before[name], key=SegmentId.key) for name in whep.NAMES)]
                for identity in unaffected:
                    status, _, body = historical.request(server, "GET", historical.media_path(identity),
                                                         auth | {"Range": "bytes=0-7"})
                    self.assertEqual((status, body[4:]), (206, b"ftyp"))

                def settled():
                    rows = current()
                    if rows and all(len(rows[name] - before[name]) >= 2 for name in whep.NAMES):
                        return rows

                after = fixture.wait_for(settled, "two additional indexed recordings per camera")
                after_frames = browser.sample()
                for name in whep.NAMES:
                    self.assertGreater(after_frames["feeds"][name]["presented"],
                                       before_frames["feeds"][name]["presented"])
                    self.assertEqual(after_frames["feeds"][name]["retries"], before_frames["feeds"][name]["retries"])
                self.assertEqual(fixture.launches(), launches)
                self.assertEqual(peer_path.read_bytes(), peer_bytes)
                self.assertTrue(all(path.is_dir() for path in stage))
                self.assertTrue(all(path.read_bytes().startswith(prefix) for path, prefix in manifests.items()))
                check = compare.HLSComparisonTests()
                check.audit_hls("deletion-concurrency", fixture, browser)
                check.close_players(browser)
                print(f"RD-8 synthetic run: {monotonic() - started:.3f} s, new indexed recordings "
                      f"{[len(after[name] - before[name]) for name in whep.NAMES]}, "
                      f"removed logical bytes {result.removed_logical_bytes}", flush=True)
            fixture.stop_service(signal.SIGTERM)


if __name__ == "__main__" and len(sys.argv) == 3 and sys.argv[1] == "interrupt":
    root = Path(sys.argv[2])
    catalog = RecordingCatalog(root)
    index = RecordingIndex(root, timeout_s=0.05, min_free_bytes=0)
    planner = RetentionPlanner(RecordingConfig(root, 20_000_000, 1))
    candidate = planner.plan(AS_OF, active_sessions=frozenset()).candidates[0]
    manager = RecordingDeletion(index, catalog, authorize=allow)

    def terminate(point):
        if point == "after_rename":
            os._exit(71)

    with patch.object(manager, "_checkpoint", terminate):
        result = manager.delete(candidate, policy=POLICY, as_of=AS_OF, context=CONTEXT)
    raise SystemExit(f"interruption was not reached ({result.state.value})")
