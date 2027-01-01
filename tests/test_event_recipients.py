"""RN authorization, durable dispatch and independent local receipt regressions."""

from contextlib import closing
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

from test_event_persistence import IDENTITY, NEXT, RUN, confirmation
from experiments import event_recipients as recipients
from experiments.event_notifications import (
    BACKOFF_NS, DISPATCH_NS, MAX_ATTEMPTS, MAX_BATCH, Notification, NotificationWorker, SinkResult,
)
from experiments.event_persistence import EventSchemaError, EventStore, StoreOutcome
from experiments.event_recipients import DeliveryKey, DeliveryState, Grant, RecipientDelivery, RecipientRegistry, Transport


A, B, C, D = (f"{i:032x}" for i in range(1, 5))
BOTH = frozenset({"camera-1", "camera-2"})
FIRST = Grant(frozenset({"camera-1"}))
SECOND = Grant(frozenset({"camera-2"}))


def configured(root, *, resume=False):
    registry = RecipientRegistry(root / "inboxes", RUN)
    grant = {A: FIRST, B: SECOND, C: Grant(BOTH), D: Grant(BOTH, active=False)}
    contexts = {identity: registry.register(identity, access, resume=resume) for identity, access in grant.items()}
    return registry, contexts


def interrupted(root, phase):
    root = Path(root)
    registry, _ = configured(root, resume=True)

    def wait(*_):
        print(phase, flush=True)
        sys.stdin.readline()
        return Transport.ACCEPTED

    pipeline = RecipientDelivery(root / "delivery.sqlite3", root / "events.sqlite3", registry, utc_ns=lambda: 1000,
                                 after_registration=wait if phase == "fanout_commit" else None,
                                 transport=wait if phase == "reserved" else None,
                                 after_receipt=wait if phase == "receipt_commit" else None)
    if phase == "fanout_before":
        open_ledger = pipeline._open

        def trace(*args, **kwargs):
            db = open_ledger(*args, **kwargs)
            db.set_trace_callback(lambda statement: wait() if statement == "COMMIT" else None)
            return db

        pipeline._open = trace
    if phase == "authorization_retry":
        source = NotificationWorker(pipeline.source, pipeline.register, utc_ns=lambda: 1000)
        with patch.object(registry, "_evaluate", side_effect=RuntimeError("temporary fixture policy outage")):
            if source.dispatch_batch(Event()).results == (SinkResult.RETRY,):
                wait()
    elif phase.startswith("fanout"):
        wall = 1000 + BACKOFF_NS if phase == "fanout_commit" else 1000
        NotificationWorker(pipeline.source, pipeline.register, utc_ns=lambda: wall).dispatch_batch(Event())
    else:
        pipeline.dispatch_batch(Event())


class RecipientTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(prefix="lavn-recipient-test-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source, self.ledger = self.root / "events.sqlite3", self.root / "delivery.sqlite3"
        self.clock = 1000
        self.stop = Event()
        with EventStore(self.source, notifications=True) as store:
            self.assertIs(store.claim(RUN), StoreOutcome.APPLIED)
        self.registry, self.context = configured(self.root)
        self.pipeline = self.worker(create=True)

    def worker(self, **options):
        return RecipientDelivery(self.ledger, self.source, self.registry,
                                 clock_ns=lambda: self.clock, utc_ns=lambda: self.clock, **options)

    def commit(self, identity=IDENTITY, camera="camera-1"):
        with EventStore(self.source) as store:
            self.assertIs(store.apply(RUN, confirmation(identity, camera=camera)), StoreOutcome.APPLIED)
        return Notification(identity)

    def register(self, alert):
        return self.pipeline.register(alert, self.clock + DISPATCH_NS, self.stop)

    def advance(self, steps=1):
        self.clock += steps * BACKOFF_NS

    @staticmethod
    def rows(path, query):
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            return db.execute(query).fetchall()

    def ledger_rows(self):
        return self.rows(self.ledger, "SELECT key, status, attempts FROM delivery ORDER BY key")

    def inbox(self, identity):
        return self.rows(self.registry.root / f"{identity}.sqlite3", "SELECT key,payload FROM receipt ORDER BY key")

    def assert_integrity(self):
        for path in (self.source, self.ledger, *self.registry.root.glob("*.sqlite3")):
            self.assertEqual(self.rows(path, "PRAGMA integrity_check"), [("ok",)])
            self.assertEqual(self.rows(path, "PRAGMA foreign_key_check"), [])

    def test_durable_isolated_fanout_zero_decision_and_restart_binding(self):
        second, denied = "e" * 32, "f" * 32
        self.registry.change(C, Grant(BOTH, excluded=frozenset({second})))
        for alert in (self.commit(), self.commit(second, "camera-2"), self.commit(denied, "camera-3")):
            self.assertIs(self.register(alert), SinkResult.ACCEPTED)
            self.assertIs(self.register(alert), SinkResult.ACCEPTED)
        newcomer = "d" * 32
        self.registry.register(newcomer, Grant(BOTH | {"camera-3"}))
        self.assertIs(self.register(Notification(denied)), SinkResult.ACCEPTED)
        self.assertIs(self.register(Notification(IDENTITY)), SinkResult.ACCEPTED)
        self.assertEqual(self.rows(self.ledger, "SELECT selected FROM expansion ORDER BY selected"), [(0,), (1,), (2,)])
        result = self.pipeline.dispatch_batch(self.stop)
        self.assertEqual(result.outcomes, (DeliveryState.RECEIVED,) * 3)
        self.assertFalse(result.backlog)
        expected = {A: (IDENTITY,), B: (second,), C: (IDENTITY,), D: (), newcomer: ()}
        for identity, event_ids in expected.items():
            self.assertEqual(self.inbox(identity), [(DeliveryKey(event, identity).encode(), Notification(event).encode())
                                                    for event in event_ids])
        value = DeliveryKey(IDENTITY, A).encode()
        for context in (None, object(), self.context[B], self.context[C], self.context[D]):
            self.assertIsNone(self.pipeline.read_receipt(context, value))
        self.assertEqual(self.pipeline.read_receipt(self.context[A], value), Notification(IDENTITY).encode())
        self.assertEqual(self.worker().dispatch_batch(self.stop).outcomes, ())
        with self.assertRaises(EventSchemaError):
            RecipientDelivery(self.root / "new.sqlite3", self.source, self.registry, create=True)
        self.assertFalse((self.root / "new.sqlite3").exists())
        other = self.root / "other.sqlite3"
        with EventStore(other, notifications=True) as store:
            store.claim(RUN)
        with self.assertRaises(EventSchemaError):
            RecipientDelivery(self.ledger, other, self.registry)
        self.assert_integrity()

    def test_policy_errors_invalid_responses_and_malformed_provenance_fail_closed(self):
        self.assertIs(self.register(Notification(IDENTITY)), SinkResult.RETRY)
        self.assertEqual(self.ledger_rows(), [])
        self.commit()
        self.assertIs(self.register(b'{"camera":"camera-1"}'), SinkResult.FAILED)
        for value in ("../path", "a" * 4000, "é" * 32):
            with self.assertRaises(ValueError):
                self.registry.register(value, FIRST)
            self.assertIsNone(self.pipeline.read_receipt(self.context[A], value))
        self.assertIs(self.register(Notification(IDENTITY)), SinkResult.ACCEPTED)
        original = self.registry._evaluate

        def policy(identity, event):
            if identity == A:
                raise RuntimeError("test policy unavailable")
            if identity == C:
                return "allow"
            return original(identity, event)

        with patch.object(self.registry, "_evaluate", side_effect=policy):
            self.assertEqual(self.pipeline.dispatch_batch(self.stop).outcomes, (DeliveryState.RETRY,) * 2)
        self.assertEqual(self.inbox(A), [])
        self.assertEqual(self.inbox(C), [])
        self.advance()
        self.assertEqual(self.pipeline.dispatch_batch(self.stop).outcomes, (DeliveryState.RECEIVED,) * 2)

    def test_initial_fanout_policy_outage_leaves_no_partial_expansion(self):
        alert = self.commit()
        original = self.registry._evaluate

        def policy(identity, event):
            if identity == A:
                raise RuntimeError("temporary fixture policy outage")
            return original(identity, event)

        source = NotificationWorker(self.source, self.pipeline.register, clock_ns=lambda: self.clock,
                                    utc_ns=lambda: self.clock)
        with patch.object(self.registry, "_evaluate", side_effect=policy):
            report = source.dispatch_batch(self.stop)
        self.assertEqual(
            (report.results, self.rows(self.source, "SELECT status, attempts FROM notification_outbox"),
             self.rows(self.ledger, "SELECT selected FROM expansion"), self.ledger_rows()),
            ((SinkResult.RETRY,), [("retry", 1)], [], []),
        )
        self.advance()
        self.assertEqual(source.dispatch_batch(self.stop).results, (SinkResult.ACCEPTED,))
        self.assertIs(self.register(alert), SinkResult.ACCEPTED)
        self.assertEqual(self.rows(self.ledger, "SELECT selected FROM expansion"), [(2,)])
        self.assertEqual(self.pipeline.dispatch_batch(self.stop).outcomes, (DeliveryState.RECEIVED,) * 2)
        for identity in (A, C):
            self.assertEqual(self.inbox(identity), [(DeliveryKey(IDENTITY, identity).encode(), alert.encode())])
        self.assertEqual(self.inbox(B), [])
        self.assertEqual(self.inbox(D), [])

    def test_policy_outage_cannot_resolve_empty_but_definitive_denial_can(self):
        alert = self.commit()
        with patch.object(self.registry, "_evaluate", side_effect=RuntimeError("policy unavailable")):
            self.assertIs(self.register(alert), SinkResult.RETRY)
        self.assertEqual(self.rows(self.ledger, "SELECT selected FROM expansion"), [])
        self.assertEqual(self.ledger_rows(), [])
        self.registry.change(A, SECOND)
        self.registry.change(C, Grant(BOTH, excluded=frozenset({IDENTITY})))
        self.assertIs(self.register(alert), SinkResult.ACCEPTED)
        self.assertEqual(self.rows(self.ledger, "SELECT selected FROM expansion"), [(0,)])
        self.registry.change(A, FIRST)
        self.assertIs(self.register(alert), SinkResult.ACCEPTED)
        self.assertEqual(self.ledger_rows(), [])
        self.assertEqual(self.pipeline.dispatch_batch(self.stop).outcomes, ())

    def test_invalid_fanout_response_after_an_allow_exhausts_budget_without_omission(self):
        self.commit()
        original = self.registry._evaluate
        source = NotificationWorker(self.source, self.pipeline.register, clock_ns=lambda: self.clock,
                                    utc_ns=lambda: self.clock)

        def policy(identity, event):
            # A is allowed first. The accumulated candidate cannot commit if C is unresolved.
            return "allow" if identity == C else original(identity, event)

        with patch.object(self.registry, "_evaluate", side_effect=policy):
            for attempt in range(1, MAX_ATTEMPTS + 1):
                expected = SinkResult.RETRY if attempt < MAX_ATTEMPTS else SinkResult.FAILED
                self.assertEqual(source.dispatch_batch(self.stop).results, (expected,))
                self.assertEqual(self.rows(self.ledger, "SELECT selected FROM expansion"), [])
                self.assertEqual(self.ledger_rows(), [])
                self.advance(attempt)
        self.assertEqual(self.rows(self.source, "SELECT confirmation_id,status,attempts FROM notification_outbox"),
                         [(Notification(IDENTITY).key, "failed", MAX_ATTEMPTS)])
        self.assertEqual(source.dispatch_batch(self.stop).results, ())
        self.assertEqual(self.inbox(A), [])
        self.assertEqual(self.inbox(C), [])

    def test_publication_policy_outage_retries_without_releasing_metadata(self):
        self.assertIs(self.register(self.commit()), SinkResult.ACCEPTED)
        original = self.registry._evaluate
        unavailable = set()
        transported = []

        def transport(key, *_):
            transported.append(key.recipient)
            return Transport.ACCEPTED

        def before_publication(key, *_):
            if key.recipient == A:
                unavailable.add(key.recipient)

        def policy(identity, event):
            if identity in unavailable:
                raise RuntimeError("temporary publication policy outage")
            return original(identity, event)

        worker = self.worker(transport=transport, before_publication=before_publication)
        with patch.object(self.registry, "_evaluate", side_effect=policy):
            self.assertEqual(worker.dispatch_batch(self.stop).outcomes, (DeliveryState.RETRY, DeliveryState.RECEIVED))
            self.assertIsNone(worker.read_receipt(self.context[A], DeliveryKey(IDENTITY, A).encode()))
        self.assertEqual(transported, [A, C])
        self.assertEqual(self.inbox(A), [])
        self.assertEqual(self.ledger_rows()[0], (DeliveryKey(IDENTITY, A).encode(), "retry", 1))
        self.advance()
        self.assertEqual(self.worker(transport=transport).dispatch_batch(self.stop).outcomes, (DeliveryState.RECEIVED,))
        self.assertEqual(transported, [A, C, A])
        self.assertEqual(len(self.inbox(A)), 1)
        with patch.object(self.registry, "_evaluate", side_effect=RuntimeError("policy unavailable")):
            self.assertIsNone(self.pipeline.read_receipt(self.context[A], DeliveryKey(IDENTITY, A).encode()))
        self.assertEqual(len(self.inbox(A)), 1)
        self.assertEqual(self.ledger_rows()[0], (DeliveryKey(IDENTITY, A).encode(), "received", 2))

    def test_permanent_dispatch_policy_unavailability_exhausts_without_transport(self):
        self.registry.change(C, Grant(BOTH, active=False))
        self.assertIs(self.register(self.commit()), SinkResult.ACCEPTED)
        transported = []
        worker = self.worker(transport=lambda key, *_: transported.append(key))
        with patch.object(self.registry, "_evaluate", side_effect=RuntimeError("permanent fixture policy outage")):
            for attempt in range(1, MAX_ATTEMPTS + 1):
                expected = DeliveryState.RETRY if attempt < MAX_ATTEMPTS else DeliveryState.FAILED
                self.assertEqual(worker.dispatch_batch(self.stop).outcomes, (expected,))
                self.advance(attempt)
        self.assertEqual(self.ledger_rows(), [(DeliveryKey(IDENTITY, A).encode(), "failed", MAX_ATTEMPTS)])
        self.assertEqual(transported, [])
        self.assertEqual(self.inbox(A), [])
        self.assertEqual(worker.dispatch_batch(self.stop).outcomes, ())

    def test_final_publication_policy_failure_preserves_unknown_receipt_outcome(self):
        self.registry.change(C, Grant(BOTH, active=False))
        self.assertIs(self.register(self.commit()), SinkResult.ACCEPTED)
        for attempt in range(1, MAX_ATTEMPTS):
            self.assertEqual(self.worker(transport=lambda *_: Transport.RETRY).dispatch_batch(self.stop).outcomes,
                             (DeliveryState.RETRY,))
            self.advance(attempt)
        original = self.pipeline._inspect
        publication = Event()

        def inspect(key):
            if publication.is_set():
                raise sqlite3.OperationalError("fixture cannot observe receipt")
            return original(key)

        def policy(identity, event):
            if publication.is_set():
                return "allow"  # Malformed, even though publication was prepared.
            return True

        worker = self.worker(before_publication=lambda *_: publication.set())
        with (patch.object(worker, "_inspect", side_effect=inspect),
              patch.object(self.registry, "_evaluate", side_effect=policy)):
            self.assertEqual(worker.dispatch_batch(self.stop).outcomes, (DeliveryState.AMBIGUOUS,))
        self.assertEqual(self.ledger_rows(), [(DeliveryKey(IDENTITY, A).encode(), "ambiguous", MAX_ATTEMPTS)])
        self.assertEqual(worker.dispatch_batch(self.stop).outcomes, ())
        self.assertEqual(self.inbox(A), [])

    def test_policy_failure_then_worker_restart_preserves_source_and_recipient_keys(self):
        alert = self.commit()
        self.kill_at("authorization_retry")
        self.assertEqual(self.rows(self.source, "SELECT confirmation_id,status FROM notification_outbox"),
                         [(alert.key, "retry")])
        self.assertEqual(self.rows(self.ledger, "SELECT selected FROM expansion"), [])
        self.advance()
        registry, _ = configured(self.root, resume=True)
        resumed = RecipientDelivery(self.ledger, self.source, registry, clock_ns=lambda: self.clock,
                                    utc_ns=lambda: self.clock)
        source = NotificationWorker(self.source, resumed.register, clock_ns=lambda: self.clock, utc_ns=lambda: self.clock)
        self.assertEqual(source.dispatch_batch(self.stop).results, (SinkResult.ACCEPTED,))
        self.assertEqual(resumed.register(alert, self.clock + DISPATCH_NS, self.stop), SinkResult.ACCEPTED)
        self.assertEqual(self.rows(self.source, "SELECT confirmation_id,status FROM notification_outbox"),
                         [(alert.key, "accepted")])
        self.assertEqual(resumed.dispatch_batch(self.stop).outcomes, (DeliveryState.RECEIVED,) * 2)
        for identity in (A, C):
            self.assertEqual(self.inbox(identity), [(DeliveryKey(IDENTITY, identity).encode(), alert.encode())])
        self.assertEqual(resumed.dispatch_batch(self.stop).outcomes, ())
        self.assert_integrity()

    def test_revocation_before_first_dispatch_and_while_waiting_for_retry(self):
        self.assertIs(self.register(self.commit()), SinkResult.ACCEPTED)
        self.registry.change(A, Grant(FIRST.cameras, active=False))
        transport = []

        def defer(key, *_):
            transport.append(key.recipient)
            return Transport.RETRY

        self.assertEqual(self.worker(transport=defer).dispatch_batch(self.stop).outcomes,
                         (DeliveryState.SUPPRESSED, DeliveryState.RETRY))
        self.assertEqual(transport, [C])
        self.registry.change(A, FIRST)
        self.registry.change(C, Grant(BOTH, excluded=frozenset({IDENTITY})))
        self.advance()
        self.assertEqual(self.worker(transport=defer).dispatch_batch(self.stop).outcomes, (DeliveryState.SUPPRESSED,))
        self.assertEqual(transport, [C])
        self.registry.change(C, Grant(BOTH))
        self.assertEqual(self.worker().dispatch_batch(self.stop).outcomes, ())
        self.assertEqual(self.inbox(A), [])
        self.assertEqual(self.inbox(C), [])

    def test_revocation_after_transport_preparation_is_serialized_with_publication(self):
        self.register(self.commit())
        published = []
        def revoke(key, *_):
            self.assertIn((key.encode(), "accepted", 1), self.ledger_rows())
            if key.recipient == A:
                self.registry.change(A, SECOND)

        worker = self.worker(before_publication=revoke, after_receipt=published.append)
        self.assertEqual(worker.dispatch_batch(self.stop).outcomes, (DeliveryState.SUPPRESSED, DeliveryState.RECEIVED))
        self.assertEqual([key.recipient for key in published], [C])
        self.assertEqual(self.inbox(A), [])
        c_key = DeliveryKey(IDENTITY, C).encode()
        self.assertIsNotNone(self.pipeline.read_receipt(self.context[C], c_key))
        self.registry.change(C, Grant(BOTH, active=False))
        self.assertIsNone(self.pipeline.read_receipt(self.context[C], c_key))
        self.assertEqual(len(self.inbox(C)), 1)
        self.assertEqual(self.worker().dispatch_batch(self.stop).outcomes, ())

    def test_mismatched_inbox_owner_creates_no_receipt(self):
        self.registry.change(C, Grant(BOTH, active=False))
        self.register(self.commit())
        with closing(sqlite3.connect(self.registry.root / f"{A}.sqlite3")) as db, db:
            db.execute("UPDATE binding SET recipient=?", (B,))
        self.assertEqual(self.pipeline.dispatch_batch(self.stop).outcomes, (DeliveryState.RETRY,))
        self.assertIsNone(self.pipeline.read_receipt(self.context[A], DeliveryKey(IDENTITY, A).encode()))
        self.assertEqual(self.inbox(A), [])
        self.assertEqual(self.inbox(B), [])

    def kill_at(self, phase):
        helper = ("import sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); "
                  "from test_event_recipients import interrupted; interrupted(Path(sys.argv[2]), sys.argv[3])")
        with subprocess.Popen([sys.executable, "-B", "-u", "-c", helper,
                               str(Path(__file__).resolve().parent), str(self.root), phase],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as process:
            messages = Queue(1)
            reader = Thread(target=lambda: messages.put(process.stdout.readline()), daemon=True)
            reader.start()
            try:
                self.assertEqual(messages.get(timeout=10).strip(), phase)
                self.assertIsNone(process.poll())
            finally:
                if process.poll() is None:
                    process.kill()
                    self.assertNotEqual(process.wait(timeout=8), 0)
                reader.join(2)

    def test_source_kill_before_and_after_atomic_fanout_commit(self):
        self.commit()
        self.kill_at("fanout_before")
        self.assertEqual(self.ledger_rows(), [])
        self.advance()
        self.kill_at("fanout_commit")
        expected = [DeliveryKey(IDENTITY, identity).encode() for identity in (A, C)]
        self.assertEqual([row[0] for row in self.ledger_rows()], expected)
        self.advance(2)
        worker = NotificationWorker(self.source, self.pipeline.register, clock_ns=lambda: self.clock,
                                    utc_ns=lambda: self.clock)
        self.assertEqual(worker.dispatch_batch(self.stop).results, (SinkResult.ACCEPTED,))
        self.assertEqual(self.pipeline.dispatch_batch(self.stop).outcomes, (DeliveryState.RECEIVED,) * 2)
        self.assertEqual([row[0] for row in self.ledger_rows()], expected)
        self.assert_integrity()

    def test_fanout_insert_failure_is_atomic_and_new_collector_can_use_paired_store(self):
        alert = self.commit()
        open_ledger = self.pipeline._open

        def fail_second(*args, **kwargs):
            db = open_ledger(*args, **kwargs)
            db.execute(f"""
                CREATE TEMP TRIGGER fixture_abort BEFORE INSERT ON main.delivery
                WHEN NEW.recipient = '{C}' BEGIN SELECT RAISE(ABORT, 'fixture'); END
                """)
            return db

        with patch.object(self.pipeline, "_open", side_effect=fail_second):
            self.assertIs(self.register(alert), SinkResult.RETRY)
        self.assertEqual(self.rows(self.ledger, "SELECT confirmation FROM expansion"), [])
        self.assertEqual(self.ledger_rows(), [])
        self.assertIs(self.register(alert), SinkResult.ACCEPTED)
        with EventStore(self.source) as store:
            self.assertIs(store.recover_terminated(RUN).outcome, StoreOutcome.APPLIED)
            self.assertIs(store.claim(NEXT), StoreOutcome.APPLIED)
            self.assertIs(store.apply(NEXT, confirmation("e" * 32, camera="camera-2")), StoreOutcome.APPLIED)
        restarted = self.worker()
        self.assertIs(restarted.register(Notification("e" * 32), self.clock + DISPATCH_NS, self.stop),
                      SinkResult.ACCEPTED)
        self.assertEqual(restarted.dispatch_batch(self.stop).outcomes, (DeliveryState.RECEIVED,) * 4)
        self.assert_integrity()

    def test_idle_workers_wait_without_dispatching(self):
        class Stop:
            def __init__(self):
                self.waits = []

            def is_set(self):
                return len(self.waits) == 3

            def wait(self, seconds):
                self.waits.append(seconds)

        calls = []
        origin = NotificationWorker(self.source, lambda *args: calls.append(args))
        for worker in (origin, self.worker(transport=lambda *args: calls.append(args))):
            stop = Stop()
            self.assertIs(worker.serve(stop), StoreOutcome.APPLIED)
            self.assertEqual(stop.waits, [recipients.POLL_SECONDS] * 3)
        self.assertEqual(calls, [])

    def test_worker_kill_after_reservation_and_after_durable_receipt(self):
        self.register(self.commit())
        self.kill_at("reserved")
        self.assertEqual([row[1] for row in self.ledger_rows()], ["reserved", "pending"])
        # The pending C delivery is selected first by a fresh worker.
        self.kill_at("receipt_commit")
        self.assertEqual([row[1] for row in self.ledger_rows()], ["reserved", "accepted"])
        self.assertEqual(len(self.inbox(C)), 1)
        self.registry.change(C, Grant(BOTH, active=False))
        self.advance()
        seen = []
        def resume(key, *_):
            seen.append(key.recipient)
            return Transport.ACCEPTED
        self.assertEqual(self.worker(transport=resume).dispatch_batch(self.stop).outcomes,
                         (DeliveryState.RECEIVED, DeliveryState.RECEIVED))
        self.assertEqual(seen, [A])
        self.assertEqual(len(self.inbox(C)), 1)
        self.assertIsNone(self.pipeline.read_receipt(self.context[C], DeliveryKey(IDENTITY, C).encode()))
        self.assert_integrity()

    def test_transport_acceptance_without_receipt_and_ambiguous_recovery(self):
        self.registry.change(C, Grant(BOTH, active=False))
        self.register(self.commit())

        def interrupt(_key, _deadline, stop):
            stop.set()

        self.assertEqual(self.worker(before_publication=interrupt).dispatch_batch(self.stop).outcomes, ())
        self.assertEqual(self.ledger_rows()[0][1:], ("accepted", 1))
        self.assertEqual(self.inbox(A), [])
        self.stop.clear()
        self.advance()
        inbox_path = self.registry.root / f"{A}.sqlite3"
        inbox_path.rename(inbox_path.with_suffix(".unavailable"))
        self.registry.change(A, SECOND)
        sends = []
        worker = self.worker(transport=lambda *args: sends.append(args))
        self.assertEqual(worker.dispatch_batch(self.stop).outcomes, (DeliveryState.RETRY,))
        self.advance(2)
        self.assertEqual(worker.dispatch_batch(self.stop).outcomes, (DeliveryState.AMBIGUOUS,))
        self.assertEqual(worker.dispatch_batch(self.stop).outcomes, ())
        self.assertEqual(sends, [])

    def test_exhaustion_and_fairness_with_continuously_admitted_work(self):
        self.registry.change(C, Grant(BOTH, active=False))
        self.register(self.commit())
        visited = []

        def transport(key, *_):
            visited.append(key.event_id)
            if key.event_id == IDENTITY:
                return Transport.RETRY
            self.register(self.commit(f"{100 + len(visited):032x}"))
            return Transport.ACCEPTED

        worker = self.worker(transport=transport)
        self.assertEqual(worker.dispatch_batch(self.stop).outcomes, (DeliveryState.RETRY,))
        self.assertEqual(worker.dispatch_batch(self.stop).outcomes, ())
        for i in range(MAX_BATCH):
            self.register(self.commit(f"{i + 20:032x}"))
        self.advance()
        self.assertEqual(len(worker.dispatch_batch(self.stop).outcomes), MAX_BATCH)
        self.assertIn(IDENTITY, visited[1:3])
        self.advance(2)
        outcomes = worker.dispatch_batch(self.stop).outcomes
        self.assertIn(DeliveryState.FAILED, outcomes)
        self.assertIn(DeliveryState.RECEIVED, outcomes)
        self.assertEqual(visited.count(IDENTITY), 3)

    def test_capacity_deferral_preserves_source_budget_and_sqlite_contention(self):
        self.registry.change(C, Grant(BOTH, active=False))
        self.commit()
        self.commit("e" * 32)
        source = NotificationWorker(self.source, self.pipeline.register, clock_ns=lambda: self.clock,
                                    utc_ns=lambda: self.clock)
        with patch.object(recipients, "MAX_PENDING", 1):
            self.assertEqual(source.dispatch_batch(self.stop).results, (SinkResult.ACCEPTED, SinkResult.DEFERRED))
            for _ in range(4):
                self.advance()
                self.assertEqual(source.dispatch_batch(self.stop).results, (SinkResult.DEFERRED,))
            self.assertEqual(self.rows(self.source, "SELECT status, attempts FROM notification_outbox ORDER BY 1"),
                             [("accepted", 1), ("retry", 0)])
            with closing(sqlite3.connect(self.ledger, isolation_level=None)) as lock:
                lock.execute("BEGIN IMMEDIATE")
                self.assertIs(self.pipeline.dispatch_batch(self.stop).storage, StoreOutcome.BUSY)
                self.assertEqual(self.inbox(A), [])
            self.assertEqual(self.pipeline.dispatch_batch(self.stop).outcomes, (DeliveryState.RECEIVED,))
            self.advance()
            self.assertEqual(source.dispatch_batch(self.stop).results, (SinkResult.ACCEPTED,))
        self.assertEqual(self.pipeline.dispatch_batch(self.stop).outcomes, (DeliveryState.RECEIVED,))
        self.assertEqual(len(self.inbox(A)), 2)

    def test_uncooperative_transport_holds_no_policy_or_database_lock(self):
        self.registry.change(C, Grant(BOTH, active=False))
        self.register(self.commit())
        entered, release = Event(), Event()
        def slow(*_):
            entered.set()
            release.wait(4)
            return Transport.ACCEPTED
        worker = self.worker(transport=slow)
        thread = Thread(target=worker.serve, args=(self.stop,), daemon=True)
        thread.start()
        try:
            self.assertTrue(entered.wait(2))
            self.registry.change(A, SECOND)
            self.assertIs(self.register(self.commit("e" * 32, "camera-2")), SinkResult.ACCEPTED)
            self.assertIs(self.pipeline.dispatch_batch(Event()).storage, StoreOutcome.BUSY)
            start = monotonic()
            self.assertFalse(worker.shutdown(self.stop, thread))
            self.assertLess(monotonic() - start, 1.8)
        finally:
            release.set()
            self.assertTrue(worker.shutdown(self.stop, thread))
        self.advance()
        self.assertEqual(set(self.worker().dispatch_batch(Event()).outcomes),
                         {DeliveryState.RECEIVED, DeliveryState.SUPPRESSED})
        self.assertEqual([DeliveryKey.parse(row[0]).event_id for row in self.inbox(A)], ["e" * 32])
