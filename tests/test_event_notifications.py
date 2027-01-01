"""NT-2 through NT-8 verification on disposable local databases."""

from contextlib import closing
from dataclasses import replace
import json
from pathlib import Path
from queue import Queue
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic
import unittest
from unittest.mock import patch

from test_event_persistence import IDENTITY, NEXT, RUN, confirmation, terminal
from experiments import event_notifications as notifications
from experiments.event_notifications import Notification, NotificationWorker, SinkResult
from experiments.event_persistence import EventSchemaError, EventStore, StoreOutcome, read_committed_event, EventReadStatus


def accept_locally(path, notification):
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("INSERT OR IGNORE INTO accepted VALUES (?,?)", (notification.key, notification.encode()))
    return SinkResult.ACCEPTED


def crash_at(path, sink_path, phase):
    def boundary(label):
        print(label, flush=True)
        sys.stdin.readline()

    if phase in ("before_commit", "after_commit"):
        with EventStore(path) as store:
            if phase == "before_commit":
                store._db.set_trace_callback(lambda sql: boundary(phase) if sql == "COMMIT" else None)
            if store.apply(RUN, confirmation()) is StoreOutcome.APPLIED:
                boundary("after_commit")
    else:
        def interrupted(notification, _deadline, _stop):
            if phase == "accepted":
                accept_locally(sink_path, notification)
            boundary(phase)
            return SinkResult.ACCEPTED

        NotificationWorker(path, interrupted, utc_ns=lambda: 1000).dispatch_batch(Event())


class EventNotificationTests(unittest.TestCase):
    def setUp(self):
        root = TemporaryDirectory(prefix="lavn-notification-test-")
        self.addCleanup(root.cleanup)
        self.path = Path(root.name) / "events.sqlite3"
        self.sink_path = self.path.with_name("sink.sqlite3")
        self.wall = self.tick = 1000
        self.stop = Event()
        with closing(sqlite3.connect(self.sink_path)) as db, db:
            db.execute("CREATE TABLE accepted (key TEXT PRIMARY KEY, payload BLOB) STRICT")
        self.initialize(self.path)

    def initialize(self, path):
        with EventStore(path, notifications=True) as store:
            self.assertIs(store.claim(RUN), StoreOutcome.APPLIED)

    def worker(self, sink=None, path=None):
        return NotificationWorker(path or self.path, sink or self.accept, clock_ns=lambda: self.tick,
                                  utc_ns=lambda: self.wall)

    def accept(self, notification, _deadline, _stop):
        return accept_locally(self.sink_path, notification)

    def rows(self, path=None):
        with closing(sqlite3.connect(path or self.path)) as db:
            return db.execute("SELECT confirmation_id, status, attempts FROM notification_outbox ORDER BY 1").fetchall()

    def accepted(self):
        with closing(sqlite3.connect(self.sink_path)) as db:
            return db.execute("SELECT key,payload FROM accepted ORDER BY key").fetchall()

    def tick_retry(self, attempt=1):
        self.wall += notifications.BACKOFF_NS * attempt

    def integrity(self, path):
        with closing(sqlite3.connect(path)) as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_eligible_retry_progresses_during_continuous_new_admission(self):
        calls = []
        with EventStore(self.path) as store:
            self.assertIs(store.apply(RUN, confirmation()), StoreOutcome.APPLIED)

            def dispatch(item, _deadline, _stop):
                calls.append(item.event_id)
                if len(calls) == 1:
                    return SinkResult.RETRY
                self.assertIs(store.apply(RUN, confirmation(f"{200 + len(calls):032x}")), StoreOutcome.APPLIED)
                return SinkResult.ACCEPTED

            worker = self.worker(dispatch)
            self.assertEqual(worker.dispatch_batch(self.stop).results, (SinkResult.RETRY,))
            self.tick_retry()
            for ordinal in range(100, 108):
                self.assertIs(store.apply(RUN, confirmation(f"{ordinal:032x}")), StoreOutcome.APPLIED)
            for _ in range(3):
                self.assertEqual(len(worker.dispatch_batch(self.stop).results), notifications.MAX_BATCH)
            self.assertIn(IDENTITY, calls[1:3])
            self.assertEqual(calls.count(IDENTITY), 2)
            self.assertTrue(any(identity != IDENTITY for identity in calls[1:]))

    def test_fresh_work_progresses_with_many_due_retries(self):
        calls = []
        fresh = f"{99:032x}"

        def dispatch(item, *_):
            calls.append(item.event_id)
            return SinkResult.ACCEPTED if item.event_id == fresh else SinkResult.RETRY

        with EventStore(self.path) as store:
            for ordinal in range(16):
                self.assertIs(store.apply(RUN, confirmation(f"{ordinal:032x}")), StoreOutcome.APPLIED)
            worker = self.worker(dispatch)
            for _ in range(2):
                self.assertEqual(worker.dispatch_batch(self.stop).results, (SinkResult.RETRY,) * 8)
            self.assertEqual(worker.dispatch_batch(self.stop).results, ())
            self.tick_retry()
            self.assertIs(store.apply(RUN, confirmation(fresh)), StoreOutcome.APPLIED)
            self.assertEqual(len(worker.dispatch_batch(self.stop).results), notifications.MAX_BATCH)
            self.assertIn(fresh, calls[16:18])

    def test_two_cameras_only_register_committed_confirmations_once(self):
        first, second = confirmation(), confirmation("2" * 32, camera="camera-2")
        with EventStore(self.path) as store:
            self.assertIs(store.apply(RUN, terminal(first)), StoreOutcome.CONFLICT)
            self.assertIs(store.apply(RUN, replace(first, confirmed_ns=0)), StoreOutcome.INVALID)
            self.assertIs(store.apply(NEXT, second), StoreOutcome.CONFLICT)
            self.assertEqual(self.rows(), [])
            self.assertIs(store.apply(RUN, first), StoreOutcome.APPLIED)
            self.assertIs(store.apply(RUN, second), StoreOutcome.APPLIED)
            self.assertIs(store.apply(RUN, replace(first, confirmed_ns=first.confirmed_ns + 1)), StoreOutcome.CONFLICT)
            self.assertIs(store.apply(RUN, first), StoreOutcome.ALREADY_APPLIED)
            self.assertIs(store.apply(RUN, terminal(first)), StoreOutcome.APPLIED)
            self.assertIs(store.recover_terminated(RUN).outcome, StoreOutcome.APPLIED)
            self.assertIs(store.apply(RUN, second), StoreOutcome.ALREADY_APPLIED)
        self.assertEqual(self.rows(), [(Notification(item.event_id).key, "pending", 0) for item in (first, second)])
        self.assertIs(read_committed_event(self.path, second.event_id).status, EventReadStatus.RECOVERED)
        # This fixture has no archive, association, recording catalog or retrieval plan.
        self.assertEqual(self.worker().dispatch_batch(self.stop),
                         notifications.Batch(StoreOutcome.APPLIED, (SinkResult.ACCEPTED,) * 2, False))
        self.assertEqual(self.accepted(), [(n.key, n.encode()) for n in map(Notification, (first.event_id, second.event_id))])
        self.integrity(self.path)

    def test_outbox_insert_failure_rolls_back_parent_event(self):
        with EventStore(self.path) as store:
            store._db.execute("""
                CREATE TEMP TRIGGER interrupt_registration BEFORE INSERT ON main.notification_outbox
                BEGIN SELECT RAISE(ABORT, 'fixture'); END
                """)
            self.assertIs(store.apply(RUN, confirmation()), StoreOutcome.UNAVAILABLE)
            self.assertIsNone(store.read(IDENTITY))
            self.assertEqual(self.rows(), [])
        self.assertFalse(self.worker().dispatch_batch(self.stop).backlog)
        self.assertEqual(self.accepted(), [])
        self.integrity(self.path)

    def test_version_one_remains_readable_without_migration_or_backlog(self):
        legacy = self.path.with_name("legacy.sqlite3")
        with EventStore(legacy) as store:
            self.assertIs(store.claim(RUN), StoreOutcome.APPLIED)
            self.assertIs(store.apply(RUN, confirmation()), StoreOutcome.APPLIED)
        before = legacy.read_bytes()
        with self.assertRaises(EventSchemaError):
            EventStore(legacy, notifications=True)
        self.assertIs(read_committed_event(legacy, IDENTITY).status, EventReadStatus.OPEN)
        self.assertIs(self.worker(path=legacy).dispatch_batch(self.stop).storage, StoreOutcome.UNAVAILABLE)
        self.assertEqual(legacy.read_bytes(), before)
        self.assertFalse(legacy.with_name(legacy.name + ".notifications.lock").exists())
        self.integrity(legacy)

    def kill_at(self, path, phase):
        helper = ("import sys; sys.path.insert(0,sys.argv[1]); "
                  "from test_event_notifications import crash_at; crash_at(*sys.argv[2:])")
        with subprocess.Popen([sys.executable, "-B", "-u", "-c", helper,
                               str(Path(__file__).resolve().parent), str(path), str(self.sink_path), phase],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              text=True) as child:
            response = Queue(maxsize=1)
            reader = Thread(target=lambda: response.put(child.stdout.readline()), daemon=True)
            reader.start()
            try:
                self.assertEqual(response.get(timeout=10).strip(), phase)
                self.assertIsNone(child.poll())
                if phase == "before_commit":
                    self.assertIs(read_committed_event(path, IDENTITY).status, EventReadStatus.MISSING)
            finally:
                if child.poll() is None:
                    child.kill()
                self.assertNotEqual(child.wait(timeout=8), 0)
                reader.join(2)

    def test_commit_and_lost_collector_ack_after_abrupt_process_exit(self):
        for phase in ("before_commit", "after_commit"):
            with self.subTest(phase=phase):
                path = self.path.with_name(phase + ".sqlite3")
                self.initialize(path)
                self.kill_at(path, phase)
                committed = phase == "after_commit"
                self.assertEqual(len(self.rows(path)), int(committed))
                with EventStore(path) as store:
                    self.assertEqual(store.read(IDENTITY) is not None, committed)
                    self.assertIs(store.apply(RUN, confirmation()),
                                  StoreOutcome.ALREADY_APPLIED if committed else StoreOutcome.APPLIED)
                report = self.worker(path=path).dispatch_batch(self.stop)
                self.assertEqual(report.results, (SinkResult.ACCEPTED,))
                self.integrity(path)
        self.assertEqual(len(self.accepted()), 1)

    def test_pending_and_ambiguous_acceptance_survive_abrupt_worker_exit(self):
        for phase in ("dispatch", "accepted"):
            with self.subTest(phase=phase):
                with closing(sqlite3.connect(self.sink_path)) as sink_db, sink_db:
                    sink_db.execute("DELETE FROM accepted")
                self.wall = 1000
                path = self.path.with_name(phase + ".sqlite3")
                self.initialize(path)
                with EventStore(path) as store:
                    self.assertIs(store.apply(RUN, confirmation()), StoreOutcome.APPLIED)
                key = Notification(IDENTITY).key
                self.assertEqual(self.rows(path), [(key, "pending", 0)])
                self.kill_at(path, phase)
                self.assertEqual(self.rows(path), [(key, "in_flight", 1)])
                self.assertEqual(len(self.accepted()), int(phase == "accepted"))
                replayed = []

                def sink(item, deadline, stop):
                    replayed.append(item.key)
                    return self.accept(item, deadline, stop)

                restarted = self.worker(sink, path)
                self.assertTrue(restarted.dispatch_batch(self.stop).backlog)
                self.tick_retry()
                self.assertEqual(restarted.dispatch_batch(self.stop).results, (SinkResult.ACCEPTED,))
                self.assertEqual(replayed, [key])
                self.assertEqual(len(self.accepted()), 1)
                self.assertEqual(self.rows(path), [(key, "accepted", 2)])
                self.integrity(path)

    def test_retry_budget_backoff_terminal_and_payload_bounds(self):
        with EventStore(self.path) as store:
            self.assertIs(store.apply(RUN, confirmation()), StoreOutcome.APPLIED)
            other = confirmation("2" * 32)
            self.assertIs(store.apply(RUN, other), StoreOutcome.APPLIED)
            self.assertIs(store.apply(RUN, replace(other, event_id="x" * 4096)), StoreOutcome.INVALID)
        payload = Notification(IDENTITY).encode()
        self.assertLessEqual(len(payload), notifications.MAX_PAYLOAD_BYTES)
        self.assertEqual(set(json.loads(payload)), {"kind", "key"})
        for value in ("../private", "1" * 4096, "é" * 32, b"1" * 32):
            with self.assertRaises(ValueError):
                Notification(value)
        with self.assertRaises(TypeError):
            Notification(IDENTITY, camera="camera-1")

        keys = []
        def fail(item, deadline, _stop):
            self.assertEqual(deadline, self.tick + notifications.DISPATCH_NS)
            keys.append(item.key)
            if item.event_id == other.event_id:
                return SinkResult.FAILED
            raise RuntimeError("fixture")

        worker = self.worker(fail)
        self.assertEqual(worker.dispatch_batch(self.stop).results, (SinkResult.RETRY, SinkResult.FAILED))
        for attempt, expected in ((1, SinkResult.RETRY), (2, SinkResult.FAILED)):
            self.assertEqual(worker.dispatch_batch(self.stop).results, ())
            self.tick_retry(attempt)
            self.assertEqual(worker.dispatch_batch(self.stop).results, (expected,))
        self.assertFalse(worker.dispatch_batch(self.stop).backlog)
        self.assertEqual(keys.count(Notification(IDENTITY).key), notifications.MAX_ATTEMPTS)
        self.assertEqual([entry[1:] for entry in self.rows()], [("failed", 3), ("failed", 1)])

    def test_dispatch_batch_limit_and_deadline_with_deterministic_clock(self):
        with EventStore(self.path) as store:
            for i in range(notifications.MAX_BATCH + 1):
                self.assertIs(store.apply(RUN, confirmation(f"{i:032x}")), StoreOutcome.APPLIED)
        def overrun(_item, deadline, _stop):
            self.tick = deadline
            return SinkResult.ACCEPTED

        first = self.worker(overrun).dispatch_batch(self.stop)
        self.assertEqual(first.results, (SinkResult.RETRY,) * notifications.MAX_BATCH)
        self.assertTrue(first.backlog)
        self.assertEqual(self.worker().dispatch_batch(self.stop).results, (SinkResult.ACCEPTED,))
        self.tick_retry()
        self.assertEqual(self.worker().dispatch_batch(self.stop).results, (SinkResult.ACCEPTED,) * notifications.MAX_BATCH)

    def test_oversized_encoded_payload_never_reaches_sink(self):
        with EventStore(self.path) as store:
            self.assertIs(store.apply(RUN, confirmation()), StoreOutcome.APPLIED)
        calls = []
        with patch.object(notifications, "MAX_PAYLOAD_BYTES", 8):
            report = self.worker(lambda *args: calls.append(args)).dispatch_batch(self.stop)
        self.assertEqual(report.results, (SinkResult.FAILED,))
        self.assertFalse(report.backlog)
        self.assertEqual(calls, [])

    def test_wall_clock_jump_does_not_strand_retry(self):
        with EventStore(self.path) as store:
            self.assertIs(store.apply(RUN, confirmation()), StoreOutcome.APPLIED)
        self.wall = 10_000_000_000
        report = self.worker(lambda *_: SinkResult.RETRY).dispatch_batch(self.stop)
        self.assertTrue(report.backlog)
        self.wall = 5_000_000_000
        self.assertEqual(self.worker().dispatch_batch(self.stop).results, (SinkResult.ACCEPTED,))

    def test_interrupted_last_attempt_is_reported_failed_without_claiming_delivery(self):
        with EventStore(self.path) as store:
            self.assertIs(store.apply(RUN, confirmation()), StoreOutcome.APPLIED)
        failure = self.worker(lambda *_: SinkResult.RETRY)
        for attempt in (1, 2):
            self.assertEqual(failure.dispatch_batch(self.stop).results, (SinkResult.RETRY,))
            self.tick_retry(attempt)

        def interrupted(item, deadline, stop):
            self.accept(item, deadline, stop)
            raise SystemExit

        with self.assertRaises(SystemExit):
            self.worker(interrupted).dispatch_batch(self.stop)
        self.assertEqual(self.rows()[0][1:], ("in_flight", notifications.MAX_ATTEMPTS))
        self.tick_retry(notifications.MAX_ATTEMPTS)
        unexpected_calls = []
        exhausted = self.worker(lambda *args: unexpected_calls.append(args)).dispatch_batch(self.stop)
        self.assertEqual(exhausted.results, (SinkResult.FAILED,))
        self.assertEqual(unexpected_calls, [])
        self.assertFalse(exhausted.backlog)
        self.assertEqual(len(self.accepted()), 1)
        self.assertEqual(self.rows()[0][1:], ("failed", notifications.MAX_ATTEMPTS))

    def test_slow_sink_holds_no_db_transaction_and_shutdown_retains_work(self):
        started, release = Event(), Event()
        with EventStore(self.path) as store:
            self.assertIs(store.apply(RUN, confirmation()), StoreOutcome.APPLIED)
        def slow(_item, _deadline, _stop):
            started.set()
            release.wait(5)
            return SinkResult.ACCEPTED

        worker = self.worker(slow)
        results = Queue()
        thread = Thread(target=lambda: results.put(worker.serve(self.stop)), daemon=True)
        thread.start()
        try:
            self.assertTrue(started.wait(2))
            self.assertIs(self.worker().dispatch_batch(Event()).storage, StoreOutcome.BUSY)
            with EventStore(self.path) as collector:
                self.assertIs(collector.apply(RUN, confirmation("2" * 32, camera="camera-2")), StoreOutcome.APPLIED)
            begin = monotonic()
            self.assertFalse(worker.shutdown(self.stop, thread))
            self.assertLess(monotonic() - begin, notifications.SHUTDOWN_SECONDS + .75)
            self.assertEqual([entry[1] for entry in self.rows()], ["in_flight", "pending"])
        finally:
            release.set()
            self.assertTrue(worker.shutdown(self.stop, thread))
        self.assertIs(results.get_nowait(), StoreOutcome.APPLIED)
        self.tick_retry()
        self.assertEqual(self.worker().dispatch_batch(Event()).results, (SinkResult.ACCEPTED,) * 2)

    def test_sqlite_contention_before_dispatch_and_after_sink_acceptance(self):
        with EventStore(self.path) as store:
            self.assertIs(store.apply(RUN, confirmation()), StoreOutcome.APPLIED)
        with closing(sqlite3.connect(self.path, isolation_level=None)) as blocker:
            blocker.execute("BEGIN IMMEDIATE")
            self.assertIs(self.worker().dispatch_batch(self.stop).storage, StoreOutcome.BUSY)
            self.assertEqual(self.accepted(), [])
            blocker.rollback()

            def accept_then_hold(item, deadline, stop):
                outcome = self.accept(item, deadline, stop)
                blocker.execute("BEGIN IMMEDIATE")
                return outcome

            self.assertIs(self.worker(accept_then_hold).dispatch_batch(self.stop).storage, StoreOutcome.BUSY)
            self.assertEqual(self.rows()[0][1:], ("in_flight", 1))
            blocker.rollback()
        self.tick_retry()
        self.assertEqual(self.worker().dispatch_batch(self.stop).results, (SinkResult.ACCEPTED,))
        self.assertEqual(len(self.accepted()), 1)
        self.integrity(self.path)
