"""RT-1 through RT-10. Every archive and every recording is disposable."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
import unittest
from unittest.mock import patch

import test_recording_catalog as fixtures
import test_recording_faults as faults
from live_recording_index import LiveRecordingIndex
from recording import PublishedRecording, RecordingConfig, RecordingLimitReached, RecordingStore, StructuralEvidence, file_snapshot
from recording_index import INDEX_ALLOWANCE, MIN_FREE_BYTES, RecordingIndex, SegmentId, ValidationState
from recording_catalog import CatalogError, RecordingCatalog
from recording_metadata import RecordingSession, utc_microseconds
import retention_planning as rt


CAM1, CAM2 = fixtures.CAM1, fixtures.CAM2
SESSION_A, SESSION_B = fixtures.SESSION_A, fixtures.SESSION_B
AS_OF = datetime(2027, 1, 2, tzinfo=timezone.utc)
NOW = utc_microseconds(AS_OF)
CUTOFF = NOW - rt.RETENTION_SECONDS * 1_000_000
_INSERT = fixtures.INSERT.replace("size_bytes, validation_state", "size_bytes, validation_state, "
                                 "published_utc_us, file_snapshot").replace("100, ?)", "?, ?, ?, ?)")


def insert_row(identity, path, publication, state="valid"):
    info = path.lstat() if path is not None else None
    base = fixtures.fixture_row(*identity.key(), state=state)
    return (*base[:-1], info.st_size if info else 100, state, publication,
            ":".join(map(str, file_snapshot(info))) if info else None)


def bucket(usage, kind):
    return next((item.logical_bytes for item in usage if item.category is kind), 0)


class RetentionTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(prefix="lavn-retention-")
        self.addCleanup(temporary.cleanup)
        self.parent = Path(temporary.name).resolve()
        self.root = self.parent / "recording fixture #1"
        self.root.mkdir()

    def planner(self, cameras=(CAM1, CAM2), *, budget=2_000_000, floor=1, **options):
        return rt.RetentionPlanner(RecordingConfig(self.root, budget, floor), cameras=cameras, **options)

    def build_index(self, cameras=(CAM1, CAM2)):
        return RecordingIndex(self.root, camera_ids=cameras, min_free_bytes=0)

    def file(self, camera=CAM1, sequence=0, session=SESSION_A, data=b"synthetic"):
        identity = SegmentId(camera, session, sequence)
        path = self.root / identity.relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return identity, path

    def seed(self, index, *rows):
        with closing(sqlite3.connect(index.database_path)) as db, db:
            db.executemany(_INSERT, rows)

    def snapshot(self):
        return {
            str(path.relative_to(self.root)): (file_snapshot(path.stat()), hashlib.sha256(path.read_bytes()).digest())
            for path in self.root.rglob("*") if path.is_file()
        }

    def test_rt1_empty_archive_and_explicit_root_requirements(self):
        plan = self.planner().plan(AS_OF)
        self.assertTrue(plan.complete, plan.issues)
        self.assertEqual(plan.observed_archive_bytes, 0)
        self.assertEqual(plan.candidate_count, 0)
        self.assertEqual(plan.recording_budget_bytes, 2_000_000)
        self.assertEqual(plan.free_floor_bytes, 1)
        self.assertEqual(plan.index_allowance_bytes, INDEX_ALLOWANCE)
        self.assertEqual(plan.index_free_floor_bytes, MIN_FREE_BYTES + INDEX_ALLOWANCE)
        self.assertGreater(plan.volume_free_bytes, 0)
        self.assertEqual(list(self.root.iterdir()), [])
        for invalid in (Path("relative"), Path(__file__).parent, self.root / ".." / self.root.name):
            with self.assertRaises(ValueError):
                rt.RetentionPlanner(RecordingConfig(invalid, 100, 1))
        with self.assertRaises(ValueError):
            self.planner().plan(AS_OF.replace(tzinfo=None))

    def test_rt1_rt2_rt9_exact_bytes_two_cameras_staging_metadata_index_and_unknowns(self):
        index = self.build_index()
        one, first = self.file(data=b"a" * 19)
        two, second = self.file(CAM2, data=b"b" * 23)
        self.file(CAM1, 2, data=b"c" * 29)
        self.seed(index, insert_row(one, first, CUTOFF), insert_row(two, second, CUTOFF))
        for session, media_size, manifest_size in ((SESSION_A, 11, 7), (SESSION_B, 13, 5)):
            stage = self.root / CAM1 / ".staging" / session
            stage.mkdir(parents=True)
            (stage / "segment-000000.mp4").write_bytes(b"s" * media_size)
            (stage / "completed.csv").write_bytes(b"m" * manifest_size)
        (first.parent / "not-a-recording.mp4").write_bytes(b"u" * 17)
        (self.root / "miscellaneous.mp4").write_bytes(b"u" * 3)
        expected_index_bytes = index.database_path.stat().st_size
        before = self.snapshot()
        planner = self.planner()

        unknown = planner.plan(AS_OF)
        self.assertIn(rt.Issue.STAGING_ACTIVITY_UNKNOWN, unknown.issues)
        self.assertEqual(bucket(unknown.cameras[0].categories, rt.Category.UNKNOWN_STAGE), 24)
        self.assertEqual(unknown.candidates, ())
        active = planner.plan(AS_OF, active_sessions=frozenset({RecordingSession(CAM1, SESSION_A)}))
        self.assertIn(rt.Issue.ACTIVE_WRITES, active.issues)
        by_camera = {camera.camera_id: camera for camera in active.cameras}
        camera_usage = by_camera[CAM1].categories
        amounts = {item.category: item.logical_bytes for item in camera_usage}
        self.assertEqual(amounts, {rt.Category.INDEXED_FINALIZED: 19, rt.Category.UNINDEXED_FINALIZED: 29,
                                   rt.Category.ACTIVE_STAGE: 11, rt.Category.ABANDONED_STAGE: 13,
                                   rt.Category.MANIFEST: 12, rt.Category.UNCLASSIFIED: 17})
        self.assertEqual(by_camera[CAM2].logical_bytes, 23)
        self.assertEqual(active.observed_recording_bytes, sum(amounts.values()) + 23)
        self.assertEqual(active.observed_index_bytes, expected_index_bytes)
        self.assertEqual(active.observed_archive_bytes, active.observed_recording_bytes + expected_index_bytes + 3)
        self.assertEqual(active.candidates, ())
        offline = planner.plan(AS_OF, active_sessions=frozenset())
        self.assertTrue(offline.complete, offline.issues)
        self.assertEqual(bucket(offline.cameras[0].categories, rt.Category.ABANDONED_STAGE), 24)
        self.assertEqual(tuple(item.identity for item in offline.candidates), (one, two))
        self.assertEqual(self.snapshot(), before)

    def test_rt3_rt4_publication_boundary_unknown_future_clock_and_observed_conflict(self):
        index = self.build_index((CAM1,))
        times = (CUTOFF - 1, CUTOFF, CUTOFF + 1, None, NOW + 1, CUTOFF, CUTOFF, -1)
        rows = []
        for number, publication in enumerate(times):
            identity, path = self.file(sequence=number)
            # A deliberately distant filesystem time must have no age-policy role.
            os.utime(path, (2, 2))
            rows.append(insert_row(identity, path, publication))
        self.seed(index, *rows)
        with closing(sqlite3.connect(index.database_path)) as db, db:
            db.execute("UPDATE recordings SET timestamp_confidence='server_estimated', "
                       "timestamp_source='paced_progress', timestamp_issue=NULL, capture_start_utc_us=?, "
                       "capture_end_utc_us=? WHERE segment_seq=5", (CUTOFF - 8, CUTOFF + 2))
            db.execute("UPDATE recordings SET timestamp_issue='utc_clock_discontinuity' WHERE segment_seq=6")
        plan = self.planner((CAM1,)).plan(AS_OF)
        self.assertTrue(plan.complete, plan.issues)
        self.assertEqual(plan.cutoff_publication_utc_us, CUTOFF)
        self.assertEqual([candidate.published_utc_us for candidate in plan.candidates], [CUTOFF - 1, CUTOFF])
        self.assertEqual(dict(plan.exclusions), {rt.Exclusion.TOO_YOUNG: 1, rt.Exclusion.PUBLICATION_UNKNOWN: 1,
                         rt.Exclusion.PUBLICATION_FUTURE: 1, rt.Exclusion.TIMESTAMP_CONFLICT: 1,
                         rt.Exclusion.CLOCK_UNCERTAIN: 2})

    def test_rt5_missing_invalid_unverified_unindexed_and_changed_files_are_protected(self):
        index = self.build_index((CAM1,))
        rows = []
        originals = []
        for number, state in enumerate(("valid", "invalid", "unverified", "valid", "valid", "valid")):
            identity, path = self.file(sequence=number)
            originals.append(path)
            rows.append(insert_row(identity, path, CUTOFF, state))
        self.seed(index, *rows)
        originals[0].unlink()
        replacement = originals[3].with_suffix(".tmp")
        replacement.write_bytes(b"replacing")
        os.replace(replacement, originals[3])
        with closing(sqlite3.connect(index.database_path)) as db, db:
            db.execute("UPDATE recordings SET file_snapshot=NULL WHERE segment_seq=4")
        self.file(sequence=99, data=b"unindexed")
        plan = self.planner((CAM1,)).plan(AS_OF)
        self.assertTrue(plan.complete, plan.issues)
        self.assertEqual(dict(plan.exclusions), {rt.Exclusion.MISSING: 1, rt.Exclusion.INVALID: 1,
                         rt.Exclusion.UNVERIFIED: 1, rt.Exclusion.CHANGED: 1, rt.Exclusion.NO_SNAPSHOT: 1})
        self.assertEqual(dict(plan.indexed_states), {ValidationState.VALID: 4,
                         ValidationState.INVALID: 1, ValidationState.UNVERIFIED: 1})
        self.assertEqual([item.identity.segment_seq for item in plan.candidates], [5])
        self.assertEqual(bucket(plan.cameras[0].categories, rt.Category.UNINDEXED_FINALIZED), 9)

    def test_rt5_hard_link_is_counted_by_name_but_never_eligible(self):
        index = self.build_index((CAM1,))
        identity, path = self.file()
        alias = path.with_suffix(".alias")
        try:
            os.link(path, alias)
        except (OSError, NotImplementedError) as error:
            self.skipTest(f"fixture volume cannot create a hard link ({type(error).__name__})")
        self.seed(index, insert_row(identity, path, CUTOFF))
        plan = self.planner((CAM1,)).plan(AS_OF)
        self.assertEqual(plan.hard_link_entries, 2)
        self.assertEqual(plan.observed_recording_bytes, 18)
        self.assertEqual(dict(plan.exclusions), {rt.Exclusion.UNSAFE: 1})
        self.assertEqual(plan.candidate_count, 0)

    def check_link(self, alias):
        peer = self.root / CAM2
        peer.mkdir()
        (peer / "unknown.bin").write_bytes(b"safe")
        plan = self.planner().plan(AS_OF)
        self.assertIn(rt.Issue.UNSAFE_PATH, plan.issues)
        self.assertFalse(plan.complete)
        self.assertEqual(plan.cameras[1].logical_bytes, 4)
        self.assertEqual(plan.cameras[0].logical_bytes, 0)
        self.assertTrue(alias.exists())
        self.assertEqual(plan.candidates, ())

    def test_rt5_symlinked_camera_is_never_walked(self):
        target = self.parent / "external"
        target.mkdir()
        (target / "external.bin").write_bytes(b"x" * 200)
        alias = self.root / CAM1
        try:
            alias.symlink_to(target, target_is_directory=True)
        except (OSError, NotImplementedError) as error:
            self.skipTest(f"fixture cannot create directory symlinks ({type(error).__name__})")
        self.check_link(alias)

    @unittest.skipUnless(os.name == "nt", "junction checks require Windows")
    def test_rt5_windows_junction_is_never_walked(self):
        target = self.parent / "junction external"
        target.mkdir()
        (target / "external.bin").write_bytes(b"x" * 200)
        alias = self.root / CAM1
        result = subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(alias), str(target)],
                                capture_output=True, timeout=5)
        if result.returncode:
            self.skipTest(f"fixture cannot create a Windows junction (exit {result.returncode})")
        try:
            self.check_link(alias)
        finally:
            alias.rmdir()

    def test_rt5_replaced_root_and_unavailable_index_do_not_claim_empty(self):
        index = self.build_index((CAM1,))
        identity, path = self.file()
        self.seed(index, insert_row(identity, path, CUTOFF))
        planner = self.planner((CAM1,))
        index.database_path.unlink()
        unavailable = planner.plan(AS_OF)
        self.assertIn(rt.Issue.INDEX_UNAVAILABLE, unavailable.issues)
        self.assertEqual(bucket(unavailable.cameras[0].categories, rt.Category.UNCONFIRMED_FINALIZED), 9)
        self.assertIsNone(unavailable.candidate_count)
        self.root.rename(self.parent / "old")
        self.root.mkdir()
        replacement = planner.plan(AS_OF)
        self.assertIn(rt.Issue.ROOT_UNAVAILABLE, replacement.issues)
        self.assertIsNone(replacement.volume_free_bytes)

    def test_rt5_unavailable_camera_and_nested_volume_block_planning(self):
        index = self.build_index()
        identity, path = self.file()
        self.seed(index, insert_row(identity, path, CUTOFF))
        _, peer = self.file(CAM2)
        original = rt._Directory.entries
        def deny(directory):
            if directory.path == path.parent:
                raise PermissionError("fixture unavailable")
            return original(directory)
        with patch.object(rt._Directory, "entries", deny):
            incomplete = self.planner().plan(AS_OF)
        self.assertIn(rt.Issue.READ_INCOMPLETE, incomplete.issues)
        self.assertEqual(incomplete.cameras[1].logical_bytes, peer.stat().st_size)
        self.assertNotIn(rt.Exclusion.MISSING, dict(incomplete.exclusions))
        with patch.object(rt, "_check_mounts", side_effect=rt._Unsafe):
            nested = self.planner().plan(AS_OF)
        self.assertIn(rt.Issue.UNSAFE_PATH, nested.issues)
        self.assertFalse(nested.complete)
        self.assertEqual(nested.candidates, ())

    def test_rt6_capacity_pressure_keeps_the_retention_horizon_and_matches_guard(self):
        index = self.build_index((CAM1,))
        old, file = self.file(data=b"x" * 12)
        young, peer = self.file(sequence=1, data=b"y" * 28)
        self.seed(index, insert_row(old, file, CUTOFF), insert_row(young, peer, NOW))
        planner = self.planner((CAM1,), budget=70, floor=100)
        with patch.object(rt._Directory, "free_bytes", return_value=96):
            plan = planner.plan(AS_OF)
        self.assertTrue(plan.complete, plan.issues)
        self.assertEqual(plan.camera_pressure[0][1].bytes_to_relieve, 6)
        self.assertEqual(plan.camera_pressure[0][1].state, rt.PressureState.POTENTIALLY_SUFFICIENT)
        self.assertEqual(plan.volume_pressure.bytes_to_relieve, 5)
        self.assertEqual(plan.volume_pressure.state, rt.PressureState.POTENTIALLY_SUFFICIENT)
        self.assertEqual(plan.index_volume_pressure.state, rt.PressureState.INSUFFICIENT)
        self.assertEqual(plan.candidate_logical_bytes, 12)
        self.assertEqual([value.identity for value in plan.candidates], [old])
        store = RecordingStore(planner.config, "ffprobe")
        self.assertEqual(store.used_bytes(self.root / CAM1), plan.observed_recording_bytes)
        with self.assertRaises(RecordingLimitReached):
            store.check_capacity(self.root / CAM1)
        with closing(sqlite3.connect(index.database_path)) as db, db:
            db.execute("UPDATE recordings SET published_utc_us = ?", (NOW,))
        with patch.object(rt._Directory, "free_bytes", return_value=96):
            still_full = planner.plan(AS_OF)
        self.assertEqual(still_full.camera_pressure[0][1].state, rt.PressureState.INSUFFICIENT)
        self.assertEqual(still_full.volume_pressure.state, rt.PressureState.INSUFFICIENT)
        self.assertEqual(still_full.candidate_count, 0)
        self.assertEqual(still_full.cutoff_publication_utc_us, CUTOFF)

    def test_rt6_capacity_math_retains_bitrate_evidence_and_separate_reserves(self):
        rates = (rt.StreamRate(CAM2, 2_000_000, rt.RateEvidence.ASSUMED),
                 rt.StreamRate(CAM1, 2_000_000, rt.RateEvidence.SYNTHETIC))
        assumptions = rt.CapacityAssumptions(rates, 303_000_000_000, 100_000_000)
        estimate = rt.estimate_capacity(assumptions, index_allowance_bytes=96 * 1024**2,
                                        free_floor_bytes=64 * 1024**2)
        self.assertEqual(estimate.recording_bytes_by_camera, ((CAM1, 151_200_000_000), (CAM2, 151_200_000_000)))
        self.assertEqual(estimate.required_bytes, 302_400_000_000 + 100_000_000 + 160 * 1024**2)
        self.assertEqual(estimate.surplus_bytes, assumptions.usable_bytes - estimate.required_bytes)
        self.assertEqual(estimate.assumptions.streams[0].evidence, rt.RateEvidence.SYNTHETIC)
        plan = self.planner(budget=300_000_000_000).plan(AS_OF, assumptions=assumptions)
        self.assertFalse(plan.feasible_under_limits)
        fitting = self.planner(budget=400_000_000_000).plan(AS_OF, assumptions=assumptions)
        self.assertTrue(fitting.feasible_under_limits)
        eight_days = rt.estimate_capacity(assumptions, retention_seconds=8 * 86_400)
        self.assertEqual(eight_days.shortfall_bytes, 42_700_000_000)
        tiny = rt.estimate_capacity(rt.CapacityAssumptions((rt.StreamRate(CAM1, 9, rt.RateEvidence.MEASURED),),
                                                         1, 0), retention_seconds=1)
        self.assertEqual(tiny.shortfall_bytes, 1)

    def test_rt7_candidate_pages_keep_canonical_order_and_total_counts(self):
        index = self.build_index()
        ids = []
        for camera in (CAM1, CAM2):
            for seq in (1_000_000, 4, 999_999):
                identity, path = self.file(camera, sequence=seq)
                self.seed(index, insert_row(identity, path, CUTOFF))
                ids.append(identity)
        planner = self.planner(cameras=(CAM2, CAM1))
        seen = []
        after = None
        for _ in range(3):
            plan = planner.plan(AS_OF, candidate_limit=2, candidate_after=after)
            self.assertTrue(plan.complete, plan.issues)
            self.assertEqual(plan.candidate_count, 6)
            self.assertEqual(plan.candidate_logical_bytes, 54)
            seen.extend(candidate.identity for candidate in plan.candidates)
            after = plan.next_candidate_after
        self.assertEqual(seen, sorted(ids, key=SegmentId.key))
        self.assertIsNone(after)

    def test_rt7_40320_files_and_index_rows_have_bounded_candidate_and_catalog_pages(self):
        index = self.build_index()
        def rows():
            for camera in (CAM1, CAM2):
                for session in (SESSION_A, SESSION_B):
                    for sequence in range(10_080):
                        identity, path = self.file(camera, sequence, session, b"synthetic")
                        yield insert_row(identity, path, CUTOFF)
        with closing(sqlite3.connect(index.database_path)) as db, db:
            db.executemany(_INSERT, rows())
        before = hashlib.sha256(index.database_path.read_bytes()).digest()
        planner = self.planner()
        peak_page = 0
        original = rt._inventory_page
        def observe(db, camera, after):
            nonlocal peak_page
            result = original(db, camera, after)
            peak_page = max(peak_page, len(result))
            return result
        started = monotonic()
        with patch.object(rt, "_inventory_page", observe):
            plan = planner.plan(AS_OF, candidate_limit=12)
        elapsed = monotonic() - started
        self.assertTrue(plan.complete, plan.issues)
        self.assertEqual(plan.candidate_count, 40_320)
        self.assertEqual(plan.candidate_logical_bytes, 9 * 40_320)
        self.assertEqual(plan.observed_recording_bytes, 9 * 40_320)
        self.assertEqual((len(plan.candidates), peak_page, plan.index_pages), (12, 200, 202))
        self.assertEqual(plan.next_candidate_after, SegmentId(CAM1, SESSION_A, 11))
        self.assertEqual(hashlib.sha256(index.database_path.read_bytes()).digest(), before)
        print(f"Retention inventory observed 40,320 files and rows, {plan.index_pages} pages with "
              f"at most {peak_page} rows and {len(plan.candidates)} returned candidates in {elapsed:.3f} s")

    def test_rt8_concurrent_publication_and_live_registration_mark_observation_incomplete(self):
        index = self.build_index()
        original, path = self.file()
        self.seed(index, insert_row(original, path, CUTOFF))
        (self.root / CAM2 / "finalized").mkdir(parents=True)
        store = RecordingStore(RecordingConfig(self.root, 10_000_000, 1), "ffprobe")
        live = LiveRecordingIndex(store, (CAM1, CAM2), retry_s=0.03)
        entered, resume = Event(), Event()
        actual = rt._Scan.finalized

        def pause(scan, directory, camera):
            actual(scan, directory, camera)
            if camera == CAM1:
                entered.set()
                if not resume.wait(6):
                    raise TimeoutError("inventory was not released")

        def wait_for(condition):
            end = monotonic() + 4
            while monotonic() < end:
                if condition():
                    return
                sleep(0.01)
            self.fail("live index did not progress")

        with patch.object(RecordingIndex, "_probe", side_effect=AssertionError("unexpected probe")):
            live.start()
            try:
                wait_for(lambda: live.status.current)
                planner = self.planner(status_provider=lambda: live.status)
                with patch.object(rt._Scan, "finalized", pause), ThreadPoolExecutor(1) as executor:
                    pending = executor.submit(planner.plan, AS_OF)
                    try:
                        self.assertTrue(entered.wait(3))
                        identity = SegmentId(CAM1, SESSION_A, 8)
                        target = self.root / identity.relative_path
                        source = self.root / CAM1 / "fixture-stage"
                        source.write_bytes(b"synthetic")
                        source.rename(target)
                        live.notify(PublishedRecording(*identity.key(), identity.relative_path,
                                                        "segment-000008.mp4,0,30\n", NOW,
                                                        StructuralEvidence(30_000_000, file_snapshot(target.lstat()))))
                        wait_for(lambda: live.status.registered == 1)
                    finally:
                        resume.set()
                    changed = pending.result(timeout=7)
                self.assertIn(rt.Issue.CHANGED, changed.issues)
                self.assertIn(rt.Issue.INDEX_NOT_CURRENT, changed.issues)
                self.assertEqual(changed.candidates, ())
                self.assertIsNone(changed.candidate_count)
                settled = planner.plan(AS_OF)
                self.assertTrue(settled.complete, settled.issues)
                self.assertEqual([candidate.identity for candidate in settled.candidates], [original])
                self.assertEqual(index.get_recording(*identity.key()).validation_state, ValidationState.VALID)
            finally:
                live.shutdown()


@unittest.skipUnless(os.environ.get("LAVN_RUN_RETENTION_LIVE") == "1" and faults.FFMPEG and faults.FFPROBE
                     and faults.MEDIAMTX, "set LAVN_RUN_RETENTION_LIVE=1 with FFmpeg, FFprobe and MediaMTX")
class LiveRetentionTests(unittest.TestCase):
    def test_rt8_inventory_during_two_real_synthetic_recorders(self):
        fixture = faults.RecordingFaultTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        cameras = ("camera-1", "camera-2")
        fixture.start_service("retention", indexing=True)
        fixture.wait_for(lambda: fixture.log(fixture.service_log).count("fixture SQLite registration") >= 2,
                         "two initial index registrations")
        catalog = RecordingCatalog(fixture.archive, camera_ids=cameras)
        planner = rt.RetentionPlanner(RecordingConfig(fixture.archive, 20_000_000, 1), cameras=cameras)
        def found():
            try:
                return {camera: {item.identity for item in catalog.list_recordings(camera).items
                                 if item.validation is ValidationState.VALID} for camera in cameras}
            except CatalogError:
                return None
        inventory = {}
        def capture(predicate):
            sample = found()
            if sample is None or not predicate(sample):
                return False
            inventory.update(sample)
            return True
        fixture.wait_for(lambda: capture(lambda sample: all(sample.values())), "both indexed cameras")
        before = inventory.copy()
        launches = fixture.launches()
        started = monotonic()
        iterations = 0
        while monotonic() - started < 7:
            plan = planner.plan(datetime.now(timezone.utc))
            self.assertFalse(plan.complete, "a running archive lacks a complete staging activity snapshot")
            self.assertIn(rt.Issue.STAGING_ACTIVITY_UNKNOWN, plan.issues)
            self.assertEqual(plan.candidates, ())
            self.assertIsNone(plan.candidate_logical_bytes)
            iterations += 1
            sleep(0.15)
        fixture.wait_for(lambda: capture(lambda sample: all(len(sample[camera] - before[camera]) >= 2
                                                           for camera in cameras)),
                         "two added recordings per camera")
        after = inventory.copy()
        self.assertEqual(fixture.launches(), launches)
        fixture.stop_service(signal.SIGTERM)
        settled = planner.plan(datetime.now(timezone.utc), active_sessions=frozenset())
        self.assertTrue(settled.complete, settled.issues)
        self.assertEqual(settled.candidate_count, 0)
        print(f"RT-8 synthetic loopback: {iterations} observations over {monotonic() - started:.3f} s, "
              f"new indexed files {[len(after[camera] - before[camera]) for camera in cameras]}")
