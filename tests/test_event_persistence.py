"""EP-1 through EP-8, including controlled abrupt process termination."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from fractions import Fraction
from pathlib import Path
from queue import Queue
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Barrier, Thread
from time import perf_counter
import unittest

from experiments.detector_input import ImageFormat
from experiments.event_confirmation import (
    ClosureReason, EventConfirmation, Evidence, EventRule, EventTransition, SourceContext,
)
from experiments.event_persistence import EventDelivery, EventSchemaError, EventStore, PersistenceHalted, StoreOutcome
from experiments.model_adapter import Finding, FindingKind, ModelResult


RUN = "a" * 32
NEXT = "b" * 32
IDENTITY = "1" * 32


def confirmation(identity=IDENTITY, *, camera="camera-1", offset=10_000_000_000):
    first = Evidence(0, offset, offset + 1, -1, Fraction(1001, 30000))
    final = Evidence(3, offset + 600_000_000, offset + 600_000_010, 18, Fraction(1001, 30000))
    return EventTransition(identity, SourceContext(camera, "fixture", "1", "active", 1),
                           EventRule(FindingKind.OBJECT, "person", .8),
                           first, final, final.completed_ns + 12, final)


def terminal(opened):
    last = replace(opened.confirmation, frame_sequence=5, observed_ns=opened.confirmed_ns + 30,
                   completed_ns=opened.confirmed_ns + 40)
    return replace(opened, last_qualifying=last, closed_ns=last.completed_ns + 1_000_000_001,
                   reason=ClosureReason.CLEARED)


def crash_worker(path, phase):
    with EventStore(path) as store:
        def before_commit(statement):
            if statement == "COMMIT":
                print("before-commit", flush=True)
                sys.stdin.readline()

        if phase != "after-confirmation":
            store._db.set_trace_callback(before_commit)
        item = terminal(confirmation()) if phase == "before-terminal" else confirmation()
        result = store.apply(RUN, item)
        if phase == "after-confirmation" and result is StoreOutcome.APPLIED:
            print("committed-before-delivery-ack", flush=True)
            sys.stdin.readline()


class EventPersistenceTests(unittest.TestCase):
    def setUp(self):
        root = TemporaryDirectory(prefix="lavn-event-store-")
        self.addCleanup(root.cleanup)
        self.path = Path(root.name) / "events.sqlite3"

    def store(self):
        store = EventStore(self.path)
        self.addCleanup(store.close)
        self.assertIs(store.claim(RUN), StoreOutcome.APPLIED)
        return store

    def integrity(self, path=None):
        with closing(sqlite3.connect(path or self.path)) as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_confirmation_and_terminal_exact_replay_across_reopen(self):
        opened = confirmation()
        closed = terminal(opened)
        with EventStore(self.path) as store:
            self.assertIs(store.claim(RUN), StoreOutcome.APPLIED)
            self.assertIs(store.apply(RUN, opened), StoreOutcome.APPLIED)
            self.assertIs(store.apply(RUN, opened), StoreOutcome.ALREADY_APPLIED)
            self.assertIs(store.apply(RUN, closed), StoreOutcome.APPLIED)
            self.assertIs(store.apply(RUN, closed), StoreOutcome.ALREADY_APPLIED)
        with EventStore(self.path) as store:
            self.assertIs(store.apply(RUN, opened), StoreOutcome.ALREADY_APPLIED)
            self.assertIs(store.apply(RUN, closed), StoreOutcome.ALREADY_APPLIED)
            row = store.read(opened.event_id)
            self.assertEqual((row.confirmation, row.terminal), (opened, closed))
            self.assertEqual((row.confirmation_id, row.terminal_id),
                             (opened.event_id + ":confirmed", opened.event_id + ":terminal"))
            self.assertEqual(row.confirmation.first_qualifying.source_time_base, Fraction(1001, 30000))
            self.assertIsNone(row.confirmation.capture_utc)
            self.assertIsNone(row.recovered_utc_ns)
            self.assertEqual(store._db.execute("SELECT count(*) FROM events").fetchone()[0], 1)
        self.integrity()

    def test_orphan_conflicting_payload_and_immutable_fields(self):
        store = self.store()
        opened = confirmation()
        closed = terminal(opened)
        self.assertIs(store.apply(RUN, closed), StoreOutcome.CONFLICT)
        self.assertIsNone(store.read(IDENTITY))
        self.assertIs(store.apply(RUN, opened), StoreOutcome.APPLIED)
        foreign = replace(opened, context=replace(opened.context, camera="camera-2"))
        self.assertIs(store.apply(RUN, foreign), StoreOutcome.CONFLICT)
        self.assertIs(store.apply(RUN, terminal(foreign)), StoreOutcome.CONFLICT)
        self.assertIs(store.apply(NEXT, opened), StoreOutcome.CONFLICT)
        self.assertIs(store.apply(RUN, closed), StoreOutcome.APPLIED)
        self.assertIs(store.apply(RUN, replace(closed, closed_ns=closed.closed_ns + 1)), StoreOutcome.CONFLICT)
        self.assertIs(store.apply(RUN, opened), StoreOutcome.ALREADY_APPLIED)
        self.assertEqual(store.read(IDENTITY).terminal, closed)

    def test_malformed_provenance_timing_and_integer_ranges(self):
        store = self.store()
        opened = confirmation()
        first = opened.first_qualifying
        for item in (replace(opened, event_id="invalid"), replace(opened, context=replace(opened.context,
                     reader_generation=2**63)), replace(opened, first_qualifying=replace(first, source_pts=2**63)),
                     replace(opened, first_qualifying=replace(first, source_time_base=Fraction(1, 2**64))),
                     replace(opened, first_qualifying=replace(first, source_time_base=None)),
                     replace(opened, first_qualifying=replace(first, completed_ns=-1)),
                     replace(opened, confirmed_ns=opened.confirmation.observed_ns),
                     replace(opened, confirmation=first), replace(opened, last_qualifying=first),
                     replace(opened, reason=ClosureReason.CLEARED),
                     replace(opened, closed_ns=opened.confirmed_ns, reason=ClosureReason.CLEARED),
                     replace(opened, closed_ns=opened.confirmed_ns, reason=ClosureReason.EVIDENCE_UNAVAILABLE),
                     replace(terminal(opened), closed_ns=opened.confirmed_ns - 1)):
            with self.subTest(item=item):
                self.assertIs(store.apply(RUN, item), StoreOutcome.INVALID)
        self.assertIsNone(store.read(IDENTITY))
        self.assertIs(store.claim("bad-run"), StoreOutcome.INVALID)
        self.assertIs(store.recover_terminated(RUN, limit=0).outcome, StoreOutcome.INVALID)

    def test_rollback_of_confirmation_and_terminal_on_injected_commit_failure(self):
        store = self.store()
        opened = confirmation()
        closed = terminal(opened)

        def deny_commit(action, operation, *_):
            if action == sqlite3.SQLITE_TRANSACTION and operation == "COMMIT":
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        for item in (opened, closed):
            store._db.set_authorizer(deny_commit)
            self.assertIs(store.apply(RUN, item), StoreOutcome.UNAVAILABLE)
            self.assertFalse(store._db.in_transaction)
            store._db.set_authorizer(None)
            row = store.read(IDENTITY)
            self.assertIsNone(row if item is opened else row.terminal_id)
            self.assertIs(store.apply(RUN, item), StoreOutcome.APPLIED)
        self.integrity()

    def test_recovery_batches_fence_owner_and_keep_separate_clock_domains(self):
        store = self.store()
        first, second = confirmation(), confirmation("2" * 32, camera="camera-2")
        for opened in (first, second):
            self.assertIs(store.apply(RUN, opened), StoreOutcome.APPLIED)
        with EventStore(self.path) as reader:
            self.assertIsNone(reader.read(IDENTITY).terminal_id)
            self.assertIs(reader.claim(NEXT), StoreOutcome.CONFLICT)
        partial = store.recover_terminated(RUN, limit=1)
        self.assertEqual((partial.outcome, partial.recovered, partial.more), (StoreOutcome.APPLIED, (IDENTITY,), True))
        self.assertIs(store.claim(NEXT), StoreOutcome.CONFLICT)
        self.assertIs(store.apply(RUN, terminal(second)), StoreOutcome.CONFLICT)
        self.assertIs(store.apply(RUN, confirmation("3" * 32)), StoreOutcome.CONFLICT)
        done = store.recover_terminated(RUN, limit=1)
        self.assertEqual((done.recovered, done.more), ((second.event_id,), False))
        recovered = store.read(IDENTITY)
        self.assertEqual(recovered.confirmation, first)
        self.assertTrue(recovered.interrupted)
        self.assertIsNone(recovered.terminal)
        self.assertIsNotNone(recovered.recovered_utc_ns)
        self.assertIs(store.recover_terminated(RUN).outcome, StoreOutcome.ALREADY_APPLIED)
        self.assertEqual(store.read(IDENTITY), recovered)
        self.assertIs(store.apply(RUN, terminal(first)), StoreOutcome.CONFLICT)
        self.assertIs(store.apply(RUN, first), StoreOutcome.ALREADY_APPLIED)
        self.assertIs(store.claim(NEXT), StoreOutcome.APPLIED)
        now = 0
        engine = EventConfirmation(clock=lambda: now)
        context = replace(first.context, activation_id="new-run-activation")
        engine.register(context, first.rule)

        def positive(sequence):
            return ModelResult(context.camera, context.model_id, context.model_version, context.activation_id,
                               context.reader_generation, sequence, ImageFormat(320, 180), now, now, now,
                               None, None, (Finding(FindingKind.OBJECT, "person", .9),))

        self.assertEqual(engine.observe(positive(0)), ())
        now = 500_000_000
        later, = engine.observe(positive(1))
        self.assertNotIn(later.event_id, (first.event_id, second.event_id))
        self.assertLess(later.confirmed_ns, first.confirmed_ns)
        self.assertIs(store.apply(NEXT, later), StoreOutcome.APPLIED)
        self.assertEqual(store.read(later.event_id).run_id, NEXT)
        self.integrity()

    def test_incompatible_schema_rejected_and_foreign_db_preserved(self):
        self.store().close()
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("PRAGMA user_version=2")
        with self.assertRaises(EventSchemaError):
            EventStore(self.path)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("PRAGMA user_version=1")
            db.execute("CREATE TABLE incompatible(example)")
        with self.assertRaises(EventSchemaError):
            EventStore(self.path)
        foreign = self.path.with_name("other.sqlite3")
        with closing(sqlite3.connect(foreign)) as db:
            db.execute("CREATE TABLE recordings(keep)")
            db.execute("PRAGMA application_id=10")
        with self.assertRaises(EventSchemaError):
            EventStore(foreign)
        with closing(sqlite3.connect(foreign)) as db:
            self.assertEqual(db.execute("PRAGMA application_id").fetchone()[0], 10)
            self.assertEqual(db.execute("SELECT name FROM sqlite_schema WHERE type='table'").fetchall(),
                             [("recordings",)])

    def test_simultaneous_same_identity_writers_dedupe_confirmation_and_terminal(self):
        store = self.store()
        for item in (confirmation(), terminal(confirmation())):
            barrier = Barrier(2)
            def send():
                with EventStore(self.path) as connection:
                    barrier.wait(5)
                    return EventDelivery(connection, RUN).deliver((item,))[0]
            with ThreadPoolExecutor(2) as pool:
                jobs = [pool.submit(send) for _ in range(2)]
                self.assertCountEqual([job.result(5) for job in jobs],
                                      [StoreOutcome.APPLIED, StoreOutcome.ALREADY_APPLIED])
        self.assertEqual(store._db.execute("SELECT count(*), count(terminal_id) FROM events").fetchone()[:], (1, 1))
        self.integrity()

    def test_bounded_contention_retry_and_halt_retains_original_pending(self):
        store = self.store()
        opened = confirmation()
        with closing(sqlite3.connect(self.path, isolation_level=None)) as lock:
            lock.execute("BEGIN IMMEDIATE")
            retries = []
            def release(delay):
                retries.append(delay)
                lock.rollback()
            delivery = EventDelivery(store, RUN, wait=release)
            started = perf_counter()
            self.assertEqual(delivery.deliver((opened,)), (StoreOutcome.APPLIED,))
            transient_ms = (perf_counter() - started) * 1000
            self.assertEqual(retries, [.025])
            self.assertEqual(delivery.pending, ())
            lock.execute("BEGIN IMMEDIATE")
            halted = EventDelivery(store, RUN, wait=retries.append)
            closed = terminal(opened)
            started = perf_counter()
            with self.assertRaises(PersistenceHalted) as failed:
                halted.deliver((closed, confirmation("2" * 32)))
            exhausted_ms = (perf_counter() - started) * 1000
            self.assertIs(failed.exception.outcome, StoreOutcome.BUSY)
            self.assertIs(halted.pending[0], closed)
            self.assertEqual(len(halted.pending), 2)
            self.assertEqual(retries, [.025, .025, .025])
            lock.rollback()
            self.assertIsNone(store.read(opened.event_id).terminal_id)
            with self.assertRaises(PersistenceHalted):
                halted.deliver((opened,))
            self.assertIs(halted.pending[0], closed)
            self.assertLess(exhausted_ms, 2000)
            print(f"Event contention fixture: transient {transient_ms:.1f} ms, exhaustion {exhausted_ms:.1f} ms")

    def test_delivery_retries_the_same_transition_after_commit_ack_is_lost(self):
        store = self.store()
        opened = confirmation()
        attempts = []

        class LostAcknowledgment:
            def apply(self, run_id, item):
                attempts.append(item)
                outcome = store.apply(run_id, item)
                return StoreOutcome.UNAVAILABLE if len(attempts) == 1 else outcome

        delivery = EventDelivery(LostAcknowledgment(), RUN, wait=lambda _: None)
        self.assertEqual(delivery.deliver((opened,)), (StoreOutcome.ALREADY_APPLIED,))
        self.assertEqual(len(attempts), 2)
        self.assertTrue(all(item is opened for item in attempts))
        self.assertEqual(store.read(IDENTITY).confirmation, opened)
        self.assertEqual(delivery.pending, ())

    def test_abrupt_process_termination_and_missing_ack(self):
        for phase, boundary in (("before-confirmation", "before-commit"),
                                ("after-confirmation", "committed-before-delivery-ack"),
                                ("before-terminal", "before-commit")):
            with self.subTest(phase=phase):
                path = self.path.with_name(phase + ".sqlite3")
                opened = confirmation()
                with EventStore(path) as store:
                    self.assertIs(store.claim(RUN), StoreOutcome.APPLIED)
                    if phase == "before-terminal":
                        self.assertIs(store.apply(RUN, opened), StoreOutcome.APPLIED)
                helper = ("import sys; sys.path.insert(0,sys.argv[1]); "
                          "from test_event_persistence import crash_worker; crash_worker(*sys.argv[2:])")
                with subprocess.Popen([sys.executable, "-B", "-u", "-c", helper,
                                       str(Path(__file__).resolve().parent), str(path), phase],
                                      stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                      text=True) as child:
                    response = Queue(maxsize=1)
                    reader = Thread(target=lambda: response.put(child.stdout.readline()), daemon=True)
                    reader.start()
                    try:
                        self.assertEqual(response.get(timeout=10).strip(), boundary)
                        self.assertIsNone(child.poll())
                    finally:
                        if child.poll() is None:
                            child.kill()
                        self.assertNotEqual(child.wait(timeout=8), 0)
                        reader.join(2)
                self.integrity(path)
                with EventStore(path) as store:
                    row = store.read(IDENTITY)
                    if phase == "before-confirmation":
                        self.assertIsNone(row)
                        self.assertIs(store.apply(RUN, opened), StoreOutcome.APPLIED)
                    else:
                        self.assertEqual(row.confirmation, opened)
                        self.assertIsNone(row.terminal_id)
                        self.assertIs(store.apply(RUN, opened), StoreOutcome.ALREADY_APPLIED)
                    if phase == "after-confirmation":
                        self.assertIs(store.claim(NEXT), StoreOutcome.CONFLICT)
                        self.assertEqual(store.recover_terminated(RUN).recovered, (IDENTITY,))
                        recovered = store.read(IDENTITY)
                        self.assertTrue(recovered.interrupted)
                        self.assertIsNone(recovered.terminal)
                        self.assertIs(store.claim(NEXT), StoreOutcome.APPLIED)
                    if phase == "before-terminal":
                        self.assertIs(store.apply(RUN, terminal(opened)), StoreOutcome.APPLIED)
                self.integrity(path)
