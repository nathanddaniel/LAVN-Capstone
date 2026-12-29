"""RM-1 through RM-12, using disposable Windows recording fixtures."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import ctypes
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import re
import signal
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
import unittest
from unittest.mock import Mock, patch

import test_authorized_live_integration as authorized
import test_live_loopback as whep
import test_live_transport_comparison as compare
import test_recording_http as historical
from test_recording_deletion import CONTEXT, POLICY, DisposableArchive, Interruption, interrupt_at
from test_retention_planning import AS_OF, CAM1, CAM2, CUTOFF, NOW, SESSION_A

from recording import (
    CameraBudgetReached, PublishedRecording, RecordingConfig, RecordingLimitReached, RecordingStore,
    StructuralEvidence, file_snapshot,
)
from recording_catalog import CatalogError
from recording_deletion import BusyReason, DeletionState as DS, TestRetentionPolicy
from recording_index import INDEX_ALLOWANCE, SegmentId, ValidationState
from recording_metadata import utc_microseconds
from retention_maintenance import CycleState, ExperimentalBudgetRecovery, MaintenanceLimits, RetentionMaintenance


@unittest.skipUnless(os.name == "nt", "maintenance uses the Windows NTFS deletion backend")
class MaintenanceTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(prefix="lavn-maintenance-")
        self.addCleanup(temporary.cleanup)
        self.archive = DisposableArchive(Path(temporary.name).resolve())
        self.manager = self.archive.delete_component()
        self.stop = Event()
        self.reference = AS_OF
        self.clock = 0

    def scheduler(self, *, enable=True, authorization=lambda context: context is CONTEXT,
                  policy=POLICY, context=CONTEXT, **limits):
        return RetentionMaintenance(self.manager, policy=policy, authorize=authorization, context=context,
                                    limits=MaintenanceLimits(enabled=enable, **limits),
                                    reference_clock=lambda: self.reference, scheduling_clock=lambda: self.clock)

    def crash(self, identity):
        with patch.object(self.manager, "_checkpoint", interrupt_at("after_rename")), self.assertRaises(Interruption):
            self.manager.delete(self.archive.candidate(identity), policy=POLICY, as_of=AS_OF, context=CONTEXT)

    def test_rm2_rm12_default_denial_cancellation_and_archive_exclusion(self):
        _, path = self.archive.add()
        with patch.object(self.manager, "_inspect_journal", side_effect=AssertionError):
            self.assertEqual(self.scheduler(enable=False).cycle(self.stop).state, CycleState.DISABLED)
            self.assertEqual(self.scheduler(context=None).cycle(self.stop).state, CycleState.DENIED)
            self.stop.set()
            self.assertEqual(self.scheduler().cycle(self.stop).state, CycleState.CANCELLED)
        self.assertTrue(path.exists())
        self.stop.clear()
        first, other = self.scheduler(interval_s=3600), self.scheduler()
        results = []

        def observe(cycle):
            results.append(cycle)
            self.assertEqual(other.cycle(self.stop).state, CycleState.OCCUPIED)
            self.assertEqual(other.run(self.stop, max_cycles=1, observe=observe), CycleState.OCCUPIED)
            child = subprocess.run(
                [sys.executable, "-B", __file__, "probe-lease", str(self.archive.root)],
                capture_output=True, text=True, check=True, timeout=5)
            self.assertEqual(child.stdout.strip(), CycleState.OCCUPIED.value)
            self.stop.set()

        self.assertEqual(first.run(self.stop, max_cycles=4, observe=observe), CycleState.CANCELLED)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].attempts, 1)
        self.assertEqual(results[0].state, CycleState.RAN)
        self.assertEqual(other.cycle(Event()).attempts, 0)
        self.assertFalse(path.exists())

    def test_rm2_rm5_page_attempt_byte_caps_and_camera_rotation(self):
        _, later = self.archive.add(seq=1)
        _, first = self.archive.add(seq=2, published=CUTOFF - 10, data=b"1" * 12)
        _, tie = self.archive.add(seq=10, published=CUTOFF - 10, data=b"2" * 12)
        _, peer = self.archive.add(CAM2, data=b"3" * 12)
        scheduler = self.scheduler(attempts=1, page_rows=1, logical_bytes=12)
        for camera, removed, survivors in ((CAM1, first, (tie, peer)), (CAM2, peer, (tie,)), (CAM1, tie, ())):
            cycle = scheduler.cycle(self.stop)
            self.assertEqual(cycle.attempts, 1)
            self.assertEqual(cycle.cameras[0].camera_id, camera)
            self.assertEqual(cycle.cameras[0].examined, 1)
            self.assertEqual(cycle.cameras[0].charged_logical_bytes, 12)
            self.assertEqual(cycle.removed_logical_bytes, 12)
            self.assertFalse(removed.exists())
            self.assertTrue(all(path.exists() for path in survivors))
        self.assertEqual(scheduler.cycle(self.stop).attempts, 0)
        self.assertTrue(later.exists(), "an item exceeding the cycle byte cap is preserved")

    def test_rm3_rm6_cutoff_unknown_contradictory_staging_and_backward_clock(self):
        _, cutoff = self.archive.add(seq=0)
        young_id, young = self.archive.add(seq=1, published=CUTOFF + 1)
        _, unknown = self.archive.add(seq=2, published=None)
        _, invalid = self.archive.add(seq=3, state="invalid")
        _, future = self.archive.add(seq=4, published=NOW + 1)
        _, changed = self.archive.add(seq=5)
        changed.write_bytes(b"different data")
        link_id, linked = self.archive.add(seq=6)
        os.link(linked, linked.with_suffix(".other"))
        conflict, contradictory = self.archive.add(seq=7)
        stage = self.archive.root / CAM1 / ".staging" / SESSION_A
        stage.mkdir(parents=True)
        open_tail = stage / "segment-000000.mp4"
        open_tail.write_bytes(b"ongoing write")
        with closing(sqlite3.connect(self.archive.index.database_path)) as db, db:
            db.execute("UPDATE recordings SET capture_start_utc_us = ?, capture_end_utc_us = ?, "
                       "timestamp_confidence = 'server_estimated', timestamp_source = 'paced_progress', "
                       "timestamp_issue = NULL WHERE camera_id = ? AND segment_seq = ?",
                       (NOW - 1, NOW, CAM1, conflict.segment_seq))
        self.assertFalse(self.archive.planner.plan(AS_OF).complete)
        scheduler = self.scheduler()
        cycle = scheduler.cycle(self.stop)
        self.assertEqual(cycle.removed_logical_bytes, len(b"disposable synthetic media"))
        self.assertFalse(cutoff.exists())
        self.reference -= timedelta(seconds=1)
        self.assertEqual(scheduler.cycle(self.stop).state, CycleState.CLOCK_UNCERTAIN)
        self.assertTrue(young.exists())
        self.reference = AS_OF + timedelta(microseconds=1)
        self.assertEqual(scheduler.cycle(self.stop).attempts, 1)
        self.assertFalse(young.exists())
        self.assertTrue(all(path.exists() for path in (unknown, invalid, future, changed, linked, contradictory)))
        self.assertEqual(open_tail.read_bytes(), b"ongoing write")
        self.assertEqual(self.archive.catalog.get_recording(young_id).entry.validation.value, "missing")
        self.assertEqual(self.archive.catalog.get_recording(link_id).entry.validation.value, "valid")

    def test_rm5_held_reader_does_not_monopolize_camera_and_retries(self):
        held, first = self.archive.add(seq=0)
        _, same_camera = self.archive.add(seq=1)
        _, peer = self.archive.add(CAM2)
        scheduler = self.scheduler(retry_initial_s=0.5)
        with self.archive.media().open_recording(held, CONTEXT):
            report = scheduler.cycle(self.stop)
            result = report.cameras[0]
            self.assertEqual(result.busy_reason, BusyReason.READER_OR_RESERVATION)
            self.assertEqual(result.retry_in_s, 0.5)
            self.assertFalse(peer.exists())
            self.assertTrue(first.exists())
            self.assertEqual(scheduler.cycle(self.stop).attempts, 0)
            self.clock += 0.5
            self.assertEqual(scheduler.cycle(self.stop).attempts, 1)
            self.assertFalse(same_camera.exists())
            self.assertTrue(first.exists())
        scheduler.cycle(self.stop)
        self.assertEqual(scheduler.cycle(self.stop).attempts, 1)
        self.assertFalse(first.exists())

    def test_rm5_sqlite_busy_bounded_backoff_and_stale_retry(self):
        _, first = self.archive.add()
        scheduler = self.scheduler(retry_initial_s=0.5, retry_max_s=1)
        with closing(sqlite3.connect(self.archive.index.database_path, isolation_level=None)) as db:
            db.execute("BEGIN EXCLUSIVE")
            for delay in (0.5, 1, 1):
                report = scheduler.cycle(self.stop)
                self.assertEqual(report.attempts, 0)
                self.assertEqual({item.busy_reason for item in report.cameras}, {BusyReason.SQLITE})
                self.assertEqual({item.retry_in_s for item in report.cameras}, {delay})
                self.clock += delay
        delete = self.manager.delete

        def mutate(candidate, **kwargs):
            with closing(sqlite3.connect(self.archive.index.database_path)) as db, db:
                db.execute("UPDATE recordings SET published_utc_us = ?", (CUTOFF - 1,))
            return delete(candidate, **kwargs)

        with patch.object(self.manager, "delete", side_effect=mutate):
            result, = [item for item in scheduler.cycle(self.stop).cameras if item.operation]
            self.assertEqual(result.state, DS.STALE)
        self.assertTrue(first.exists())
        self.assertEqual(scheduler.cycle(self.stop).attempts, 0)
        self.assertEqual(scheduler.cycle(self.stop).attempts, 1)
        self.assertFalse(first.exists())

    def test_rm4_rm9_recovery_precedes_new_work_and_receipts_reclaim_nothing(self):
        identity, _ = self.archive.add(seq=0)
        _, later = self.archive.add(seq=1)
        self.crash(identity)
        scheduler = self.scheduler()
        recovery = scheduler.cycle(self.stop).cameras[0]
        self.assertTrue(recovery.recovery)
        self.assertEqual(recovery.state, DS.COMPLETED)
        self.assertGreater(recovery.operation.removed_logical_bytes, 0)
        self.assertEqual(recovery.operation.moved_logical_bytes, 0)
        self.assertEqual(recovery.operation.quarantined_logical_bytes, 0)
        self.assertTrue(later.exists())
        self.assertEqual(scheduler.cycle(self.stop).attempts, 1)
        self.assertFalse(later.exists())
        for _ in range(3):
            cycle = scheduler.cycle(self.stop)
            self.assertEqual(cycle.removed_logical_bytes, 0)
            self.assertEqual(cycle.attempts, 0)
            self.assertIn(DS.ALREADY_COMPLETED, {item.state for item in cycle.cameras})

    def test_rm4_rm5_torn_journal_policy_mismatch_and_ambiguous_retry_isolation(self):
        identity, _ = self.archive.add(seq=0)
        _, later = self.archive.add(seq=1)
        _, peer = self.archive.add(CAM2)
        self.crash(identity)
        journal = self.archive.quarantine() / "intent.log"
        parked, = self.archive.quarantine().glob("*.mp4")
        original = journal.read_bytes()
        contents = parked.read_bytes()
        early = self.scheduler()
        self.reference -= timedelta(seconds=1)
        self.assertEqual(early.cycle(self.stop).cameras[0].state, DS.INELIGIBLE)
        self.reference = AS_OF
        different = self.scheduler(policy=TestRetentionPolicy(POLICY.retention_seconds + 1))
        self.assertEqual(different.cycle(self.stop).cameras[0].state, DS.INELIGIBLE)
        self.assertEqual(journal.read_bytes(), original)
        self.assertTrue(peer.exists(), "peer's cutoff remains tied to the supplied policy and clock")
        journal.write_bytes(original[:-1])
        scheduler = self.scheduler()
        blocked = scheduler.cycle(self.stop).cameras[0]
        self.assertEqual(blocked.state, DS.AMBIGUOUS)
        self.assertTrue(blocked.operator_action)
        self.assertFalse(peer.exists())
        with patch.object(self.manager, "_inspect_journal", wraps=self.manager._inspect_journal) as inspect:
            for _ in range(4):
                self.assertEqual(scheduler.cycle(self.stop).attempts, 0)
            self.assertEqual([call.args for call in inspect.call_args_list], [(CAM2,)] * 4)
        self.assertEqual(journal.read_bytes(), original[:-1])
        self.assertEqual(parked.read_bytes(), contents)
        self.assertTrue(later.exists())

    def test_rm7_young_usage_remains_charged_and_shared_floor_is_independent(self):
        _, retained = self.archive.add(published=NOW, data=b"x" * 100)
        (self.archive.root / CAM2).mkdir(exist_ok=True)
        config = RecordingConfig(self.archive.root, 200, 100)
        store = RecordingStore(config, "unused")
        with patch("recording.shutil.disk_usage") as usage:
            usage.return_value.free = 1000
            self.assertEqual(self.scheduler().cycle(self.stop).attempts, 0)
            with self.assertRaises(CameraBudgetReached):
                store.check_capacity(retained.parent.parent)
            store.check_capacity(self.archive.root / CAM2)
            usage.return_value.free = 100
            for camera in self.archive.cameras:
                with self.assertRaisesRegex(RecordingLimitReached, "free-space floor"):
                    store.check_capacity(self.archive.root / camera)
        self.assertTrue(retained.exists())
        plan = self.archive.planner.plan(AS_OF, active_sessions=frozenset())
        self.assertEqual(plan.observed_recording_bytes, 100)
        self.assertGreater(plan.observed_index_bytes, 0)


class BudgetRecoveryTests(unittest.TestCase):
    def test_rm8_hysteresis_persistent_pressure_and_cancellation(self):
        store = Mock()
        store.config = RecordingConfig(Path("unused"), 2000, 100)
        store.used_bytes.side_effect = [1000, 800, 800, 800, 800]
        store.check_volume.side_effect = [1000, 200, 100, 200, 200]
        stop = Mock()
        stop.wait.return_value = False
        stop.is_set.return_value = False
        recovery = ExperimentalBudgetRecovery(200, 100, 0.25)
        self.assertTrue(recovery.wait_for_headroom(store, CAM1, stop))
        self.assertEqual(stop.wait.call_count, 5)
        self.assertTrue(all(call.args == (0.25,) for call in stop.wait.call_args_list))
        store.used_bytes.side_effect = None
        store.used_bytes.return_value = 950
        store.check_volume.side_effect = None
        store.check_volume.return_value = 1000
        stop.wait.side_effect = [False] * 4 + [True]
        self.assertFalse(recovery.wait_for_headroom(store, CAM1, stop))


LIVE = os.name == "nt" and os.getenv("LAVN_RUN_RETENTION_MAINTENANCE") == "1"
LIVE_POLICY = TestRetentionPolicy(7 * 24 * 60 * 60)


def _published(archive, camera, seq, publication, sample):
    identity = SegmentId(camera, SESSION_A, seq)
    path = archive.root / identity.relative_path
    path.write_bytes(sample)
    state, duration = archive.index._probe(path, len(sample))
    if state is not ValidationState.VALID:
        raise AssertionError("generated historical MP4 did not validate")
    archive.index.register_publication(PublishedRecording(
        *identity.key(), identity.relative_path, f"segment-{seq:06d}.mp4,0,{duration / 1_000_000}\n",
        publication, StructuralEvidence(duration, file_snapshot(path.lstat()))))
    return identity, path


def _sample_video(root, *, seconds=2, crf=23):
    path = root / f"generated-{seconds}.mp4"
    subprocess.run([whep.faults.FFMPEG, "-v", "error", "-f", "lavfi", "-i",
                    f"testsrc2=size=160x96:rate=10:duration={seconds}", "-an", "-c:v", "libx264",
                    "-preset", "ultrafast", "-crf", str(crf), str(path)],
                   check=True, capture_output=True, timeout=15)
    return path.read_bytes()


def _current(archive):
    try:
        return {name: {entry.identity for entry in archive.catalog.list_recordings(name).items
                       if entry.identity.session_id != SESSION_A and entry.validation is ValidationState.VALID}
                for name in archive.cameras}
    except CatalogError:
        return None


def _utc_now():
    return datetime.now(timezone.utc)


def _live_scheduler(manager, **limits):
    return RetentionMaintenance(manager, policy=LIVE_POLICY, authorize=lambda context: context is CONTEXT,
                                context=CONTEXT, limits=MaintenanceLimits(enabled=True, **limits))


def _windows_handles():
    count = ctypes.c_ulong()
    kernel = ctypes.windll.kernel32
    if not kernel.GetProcessHandleCount(ctypes.c_void_p(-1), ctypes.byref(count)):
        raise ctypes.WinError()
    return count.value


@unittest.skipUnless(LIVE, "enable LAVN_RUN_RETENTION_MAINTENANCE for disposable Windows live trials")
class LiveMaintenanceTests(unittest.TestCase):
    @unittest.skipUnless(authorized.ENABLED, "enable authorized Chromium and MediaMTX fixtures")
    def test_rm3_rm4_rm9_rm10_two_recorders_held_playback_recovery_and_hls(self):
        with compare.fixture_for(authorized.AuthorizedFixture) as fixture:
            archive = DisposableArchive(fixture.archive, whep.NAMES)
            first, second = whep.NAMES
            sample = _sample_video(fixture.root)
            expired = utc_microseconds(_utc_now() - timedelta(days=8))
            retained = utc_microseconds(_utc_now())
            held, held_path = _published(archive, first, 1, expired, sample)
            _, otherwise = _published(archive, first, 2, expired, sample)
            interrupted, interrupted_path = _published(archive, second, 1, expired, sample)
            kept = [_published(archive, name, 3, retained, sample) for name in whep.NAMES]
            manager = archive.delete_component()
            original, = [candidate for candidate in archive.planner.plan(_utc_now()).candidates
                         if candidate.identity == interrupted]
            with patch.object(manager, "_checkpoint", interrupt_at("after_rename")), self.assertRaises(Interruption):
                manager.delete(original, policy=LIVE_POLICY, as_of=_utc_now(), context=CONTEXT)
            self.assertFalse(interrupted_path.exists())
            self.assertEqual(len(list(archive.quarantine(second).glob("*.mp4"))), 1)
            compare.start_sources(fixture)
            fixture.start_recorders()

            def indexed():
                rows = _current(archive)
                return rows if rows and all(rows.values()) else None

            fixture.wait_for(indexed, "valid new rows in both live recorders")
            with fixture.delivery(archive.catalog, whep.NAMES) as server:
                fixture.viewer_origin = server.origin
                browser = whep.Browser(fixture)
                fixture.open_view(browser)
                fixture.sign_in(browser)
                fixture.wait_for(lambda: fixture.frames(browser), "both authorized live feeds")
                auth = historical.sign_in(server, fixture.token)
                before_frames = browser.sample()
                before = fixture.wait_for(indexed, "historical index baseline")
                launches = fixture.launches()
                stages = [path for name in whep.NAMES for path in (fixture.archive / name / ".staging").iterdir()
                          if (path / "completed.csv").is_file()]
                self.assertEqual(len(stages), 2)
                self.assertFalse(archive.planner.plan(_utc_now()).complete)
                stop = Event()
                observations = []
                scheduler = _live_scheduler(manager, interval_s=0.2, retry_initial_s=0.25, page_rows=4)
                started = monotonic()
                with ThreadPoolExecutor(max_workers=1) as pool:
                    try:
                        with server.media.open_recording(held, server._context) as opened:
                            with closing(sqlite3.connect(archive.index.database_path, isolation_level=None)) as db:
                                db.execute("BEGIN EXCLUSIVE")
                                task = pool.submit(scheduler.run, stop, max_cycles=100, observe=observations.append)
                                fixture.wait_for(lambda: any(
                                    item.busy_reason is BusyReason.SQLITE
                                    for cycle in observations for item in cycle.cameras), "SQLite backoff")
                            fixture.wait_for(lambda: not otherwise.exists() and not list(
                                archive.quarantine(second).glob("*.mp4")), "unrelated expiration and recovery")
                            self.assertTrue(held_path.exists())
                            self.assertEqual(opened._media_stream().read(8)[4:], b"ftyp")
                        fixture.wait_for(lambda: not held_path.exists(), "held recording expires after release")
                        fixture.wait_for(lambda: sum(cycle.removed_logical_bytes for cycle in observations)
                                         == 3 * len(sample), "three distinct removals")
                        self.assertEqual(historical.request(server, "GET", historical.media_path(held), auth)[0], 404)
                        for identity, path in kept:
                            self.assertEqual(path.read_bytes(), sample)
                            status, _, body = historical.request(server, "GET", historical.media_path(identity),
                                                                 auth | {"Range": "bytes=0-7"})
                            self.assertEqual((status, body[4:]), (206, b"ftyp"))

                        def advanced():
                            rows = indexed()
                            return rows if rows and all(len(rows[name] - before[name]) >= 2 for name in whep.NAMES) else None

                        after = fixture.wait_for(advanced, "two more valid rows per recorder")
                    finally:
                        stop.set()
                    self.assertEqual(task.result(timeout=5), CycleState.CANCELLED)
                self.assertGreaterEqual(len(observations), 3)
                self.assertTrue(any(item.busy_reason is BusyReason.READER_OR_RESERVATION
                                    for cycle in observations for item in cycle.cameras))
                self.assertTrue(any(item.recovery and item.state is DS.COMPLETED
                                    for cycle in observations for item in cycle.cameras))
                after_frames = browser.sample()
                for name in whep.NAMES:
                    self.assertGreater(after_frames["feeds"][name]["presented"], before_frames["feeds"][name]["presented"])
                    self.assertEqual(after_frames["feeds"][name]["retries"], before_frames["feeds"][name]["retries"])
                self.assertEqual(fixture.launches(), launches)
                self.assertTrue(all(path.is_dir() for path in stages))
                self.assertTrue(all(len(list(archive.quarantine(name).iterdir())) == 1 for name in whep.NAMES))
                store = RecordingStore(RecordingConfig(fixture.archive, 500_000_000, 1), whep.faults.FFPROBE)
                headroom_sample = {}
                for name in whep.NAMES:
                    camera = fixture.archive / name
                    store.check_capacity(camera)
                    headroom_sample[name] = store.used_bytes(camera)
                check = compare.HLSComparisonTests()
                check.audit_hls("retention-maintenance", fixture, browser)
                check.close_players(browser)
                operations = [item.operation for cycle in observations for item in cycle.cameras if item.operation]
                print(f"RM live: {monotonic() - started:.3f}s, {len(observations)} cycles, "
                      f"max cycle {max(cycle.duration_s for cycle in observations):.3f}s, "
                      f"examined {sum(item.examined for cycle in observations for item in cycle.cameras)}, "
                      f"{len(operations)} attempts, removed {sum(item.removed_logical_bytes for item in operations)}, "
                      f"volume samples {[(item.volume_free_before, item.volume_free_after) for item in operations]}, "
                      f"indexed deltas {[len(after[name] - before[name]) for name in whep.NAMES]}, "
                      f"camera bytes after proactive cleanup {list(headroom_sample.values())} / 250000000", flush=True)
            fixture.stop_service(signal.SIGTERM)
            scheduler.cycle(Event())
            handles = _windows_handles()
            for _ in range(40):
                self.assertEqual(scheduler.cycle(Event()).removed_logical_bytes, 0)
            after_handles = _windows_handles()
            self.assertLessEqual(after_handles, handles + 2)
            print(f"RM resource sample: 40 idle cycles, process handles {handles} -> {after_handles}", flush=True)

    @unittest.skipUnless(whep.faults.MEDIAMTX and whep.faults.FFMPEG and whep.faults.FFPROBE, "loopback tools required")
    def test_rm7_rm8_constrained_camera_pause_and_fresh_headroom_resume(self):
        with compare.fixture_for(whep.faults.RecordingFaultTests) as fixture:
            first, second = "camera-1", "camera-2"
            archive = DisposableArchive(fixture.archive, (first, second))
            sample = _sample_video(fixture.root)
            old_media = _sample_video(fixture.root, seconds=10, crf=0)
            expired = utc_microseconds(_utc_now() - timedelta(days=8))
            old, old_path = _published(archive, first, 1, expired, old_media)
            _, young = _published(archive, first, 2, utc_microseconds(_utc_now()), sample)
            # Start 20 kB below the pause guard. Leave more than the prior 99,604 B
            # overshoot before a new session can be admitted after reclamation.
            share = len(old_media) + len(sample) + 20_000
            headroom = 108_000
            self.assertGreater(len(old_media), 2 * headroom)
            store = RecordingStore(RecordingConfig(fixture.archive, 2 * share, 1), whep.faults.FFPROBE)
            scheduler = _live_scheduler(archive.delete_component(), retry_initial_s=0.2)
            samples = []
            started = monotonic()

            def sample_usage():
                sizes = []
                stage_count = 0
                for name in (first, second):
                    camera = fixture.archive / name
                    sizes.append(store.used_bytes(camera))
                    for path in (camera / ".staging").glob("*/*.mp4"):
                        try:
                            stage_count += path.stat().st_size
                        except FileNotFoundError:
                            continue
                samples.append((monotonic() - started, *sizes, stage_count))

            with archive.media().open_recording(old, CONTEXT):
                busy = scheduler.cycle(Event()).cameras[0]
                self.assertEqual(busy.busy_reason, BusyReason.READER_OR_RESERVATION)
                fixture.start_service("maintenance-resume", budget=2 * share, indexing=True, recovery_headroom=headroom)

                def paused():
                    sample_usage()
                    log = fixture.log(fixture.service_log)
                    return "camera-1 recording paused pending fresh capacity" in log

                fixture.wait_for(paused, "only the constrained recorder pauses")
                pause_at = monotonic() - started
                # The paused camera stays stopped while playback prevents reclaiming expired bytes.
                sleep(0.65)
                self.assertEqual(fixture.launches(), dict.fromkeys((first, second), 1))
                self.assertNotIn("camera-2 recording paused", fixture.log(fixture.service_log))
                self.assertEqual(young.read_bytes(), sample)
                peer_before = (_current(archive) or {}).get(second, set())
            sample_usage()
            released = monotonic()
            reclamation = []

            def reclaimed():
                cycle = scheduler.cycle(Event())
                if cycle.removed_logical_bytes:
                    reclamation.append(cycle)
                    return True

            fixture.wait_for(reclaimed, "bounded scheduler rotation revisits released media", timeout=3)
            cycle, = reclamation
            reclaimed_after = monotonic() - released
            self.assertEqual(cycle.removed_logical_bytes, len(old_media))
            self.assertFalse(old_path.exists())

            def resumed():
                current = _current(archive)
                launches = fixture.launches()
                if launches == {first: 2, second: 1} and current and current[second] - peer_before:
                    resumed_session = {item.session_id for item in current[first]}
                    if len(resumed_session) >= 2:
                        return current

            fixture.wait_for(resumed, "new constrained-camera session and continued indexing by the peer")
            log = fixture.log(fixture.service_log)
            capacity = re.findall(r"camera-1 experimental capacity verified: camera bytes (\d+); available volume bytes (\d+)", log)
            self.assertEqual(len(capacity), 1)
            recorded, free = map(int, capacity[0])
            self.assertLessEqual(recorded, share - headroom)
            self.assertGreaterEqual(free, 1 + INDEX_ALLOWANCE + 2 * 1024 * 1024)
            self.assertEqual(fixture.launches(), {first: 2, second: 1})
            self.assertEqual(young.read_bytes(), sample)
            self.assertEqual(log.count("recording paused pending fresh capacity"), 1)
            peak = max(size for _, size, _, _ in samples)
            self.assertGreaterEqual(peak, share)
            self.assertGreater(max(stage for *_, stage in samples), 0)
            print(f"RM pressure: share {share} B, peak {peak} B, overshoot {peak - share} B, "
                  f"peer peak {max(size for _, _, size, _ in samples)} B, "
                  f"peak staged {max(stage for *_, stage in samples)} B, pause at {pause_at:.3f}s, "
                  f"{len(samples)} samples, reclaimed {reclaimed_after:.3f}s after reader release, "
                  f"resumed with {recorded} B used and {free} B volume available, "
                  f"removed {cycle.removed_logical_bytes} B, SQLite {archive.index.database_path.stat().st_size} B",
                  flush=True)
            fixture.stop_service(signal.SIGTERM)


if __name__ == "__main__" and len(sys.argv) == 3 and sys.argv[1] == "probe-lease":
    from recording_catalog import RecordingCatalog
    from recording_deletion import RecordingDeletion
    from recording_index import RecordingIndex

    root = Path(sys.argv[2])
    index = RecordingIndex(root, min_free_bytes=0)
    catalog = RecordingCatalog(root)
    deletion = RecordingDeletion(index, catalog, authorize=lambda *_: True)
    print(_live_scheduler(deletion).cycle(Event()).state.value)
