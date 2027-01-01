"""Receipt oracle and measurements for the disposable two-camera test."""

from collections import defaultdict
from contextlib import closing
import os
import sqlite3
from threading import Event, Thread
from time import monotonic_ns

from test_yolox_adapter import distribution
from experiments.event_notifications import DISPATCH_NS, Notification, NotificationWorker
from experiments.event_persistence import EventReadStatus, StoreOutcome, read_committed_event
from experiments.event_recipients import DeliveryKey, Grant, RecipientDelivery, RecipientRegistry, Transport


_A, _B, _C, _D = (f"{i:032x}" for i in range(1, 5))
_NAMES = {_A: "A", _B: "B", _C: "C", _D: "D"}


def _rows(path, query, parameters=()):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=.05)) as db:
        return db.execute(query, parameters).fetchall()


class RecipientTrial:
    def __init__(self, case, root, source, run, cameras, archive, psutil, *, steady=False):
        self.case, self.source = case, source
        self.first, self.second = cameras
        self.archive, self.process = archive, psutil.Process(os.getpid())
        self.steady = steady
        first_pairs = ((_A, _C),) * 4 if steady else ((_A, _C), (_A,), (_C,), (_A, _C))
        self.expected = {self.first: first_pairs, self.second: ((_B, _C),)}
        self.seen = defaultdict(list)
        self.events, self.outbox, self.fanout = {}, {}, {}
        self.dispatches, self.transport_accepted, self.receipts = defaultdict(list), {}, {}
        self.resources = []
        self.excluded = frozenset()
        self.registry = RecipientRegistry(root / "recipient-inboxes", run)
        self.both = frozenset(cameras)
        self.first_only = Grant(frozenset({self.first}))
        self.contexts = {identity: self.registry.register(identity, grant) for identity, grant in (
            (_A, self.first_only), (_B, Grant(frozenset({self.second}))),
            (_C, Grant(self.both)), (_D, Grant(self.both, active=False)),
        )}
        self.pipeline = RecipientDelivery(root / "recipient-ledger.sqlite3", source, self.registry, create=True,
                                          transport=self._transport, after_registration=self._registered,
                                          before_publication=self._accepted, after_receipt=self._observe)

    def expect(self, event):
        camera = event.context.camera
        ordinal = len(self.seen[camera])
        self.case.assertLess(ordinal, len(self.expected[camera]))
        if not self.steady and camera == self.first and ordinal == 1:
            self.excluded = frozenset({event.event_id})
            self.registry.change(_C, Grant(self.both, excluded=self.excluded))
        if not self.steady and camera == self.first and ordinal == 3:
            prior = DeliveryKey(self.seen[camera][2], _A).encode()
            self.case.wait(lambda: _rows(self.pipeline.ledger, "SELECT status FROM delivery WHERE key=?", (prior,))
                           == [("suppressed",)], "camera-specific revocation settled", 5)
            self.registry.change(_A, self.first_only)
        self.seen[camera].append(event.event_id)
        self.events[event.event_id] = camera, ordinal, event.confirmed_ns

    def committed(self, event):
        self.outbox[event.event_id] = monotonic_ns()

    def _registered(self, confirmation):
        self.fanout[confirmation] = monotonic_ns()
        pending = _rows(self.pipeline.ledger, """
            SELECT count(*) FROM delivery WHERE status IN ('pending','reserved','retry','accepted')
            """)[0][0]
        self.resources.append((pending, self.process.memory_info().rss, self.process.num_threads()))

    def _transport(self, key, deadline, _stop):
        self.dispatches[key].append(deadline - DISPATCH_NS)
        if self.steady:
            return Transport.ACCEPTED
        camera, ordinal, _ = self.events[key.event_id]
        if (camera, ordinal, key.recipient) == (self.first, 0, _A) and len(self.dispatches[key]) == 1:
            return Transport.RETRY
        return Transport.ACCEPTED

    def _accepted(self, key, _deadline, _stop):
        self.transport_accepted[key] = monotonic_ns()
        if self.steady:
            return
        camera, ordinal, _ = self.events[key.event_id]
        if (camera, ordinal, key.recipient) == (self.first, 2, _A):
            self.registry.change(_A, Grant(frozenset()))

    def _observe(self, key):
        path = self.registry.root / f"{key.recipient}.sqlite3"
        if _rows(path, "SELECT payload FROM receipt WHERE key=?", (key.encode(),)) != [
                (Notification(key.event_id).encode(),)]:
            return
        now = monotonic_ns()
        camera = self.events[key.event_id][0]
        observed = read_committed_event(self.source, key.event_id)
        has_finalized = next((self.archive / camera / "finalized").glob("*.mp4"), None) is not None
        self.receipts[key] = now, observed.status, has_finalized

    def start(self, cleanup):
        origin = NotificationWorker(self.source, self.pipeline.register)
        for worker, name in ((self.pipeline, "recipient"), (origin, "outbox")):
            stop, outcome = Event(), []

            def run(worker=worker, stop=stop, outcome=outcome):
                outcome.append(worker.serve(stop))

            thread = Thread(target=run, name=f"fixture-{name}", daemon=True)
            thread.start()

            def close(worker=worker, stop=stop, thread=thread, outcome=outcome):
                self.case.assertTrue(worker.shutdown(stop, thread))
                self.case.assertEqual(outcome, [StoreOutcome.APPLIED])

            cleanup.callback(close)

    def verify(self, index_path):
        expected = {DeliveryKey(event, recipient)
                    for event, (camera, ordinal, _) in self.events.items() for recipient in self.expected[camera][ordinal]}
        revoked = None if self.steady else DeliveryKey(self.seen[self.first][2], _A)
        retried = None if self.steady else DeliveryKey(self.seen[self.first][0], _A)
        suppressed = int(revoked is not None)
        self.case.assertEqual([len(self.seen[c]) for c in (self.first, self.second)], [4, 1])
        self.case.wait(lambda: len(self.receipts) >= len(expected) and len(self._terminal()) == len(expected) + suppressed
                       and len(_rows(self.source, "SELECT 1 FROM notification_outbox WHERE status='accepted'")) == 5,
                       "independent inbox and ledger commits", 8)
        actual = set()
        for recipient in self.contexts:
            for encoded, payload in _rows(self.registry.root / f"{recipient}.sqlite3", "SELECT key,payload FROM receipt"):
                key = DeliveryKey.parse(encoded)
                self.case.assertEqual(key.recipient, recipient)
                self.case.assertEqual(payload, Notification(key.event_id).encode())
                self.case.assertNotIn(key, actual)
                actual.add(key)
        self.case.assertEqual(actual, expected)
        self.case.assertEqual(set(self.receipts), expected)
        states = {DeliveryKey.parse(key): (status, attempts) for key, status, attempts in self._terminal()}
        expected_states = {key: ("received", 2 if key == retried else 1) for key in expected}
        if revoked is not None:
            expected_states[revoked] = ("suppressed", 1)
        self.case.assertEqual(states, expected_states)
        self.case.assertIsNone(self.pipeline.read_receipt(self.contexts[_D], next(iter(actual)).encode()))
        self.case.assertEqual(set(self.fanout), {Notification(event).key for event in self.events})
        self.case.assertEqual(sum(selected for selected, in _rows(self.pipeline.ledger, "SELECT selected FROM expansion")),
                              len(expected_states))
        samples, per_pair = defaultdict(list), defaultdict(list)
        early = set()
        for key, (when, state, finalized) in self.receipts.items():
            camera, _, confirmed = self.events[key.event_id]
            self.case.assertLessEqual(when - confirmed, 30_000_000_000)
            self.case.assertLessEqual(confirmed, self.outbox[key.event_id])
            self.case.assertLessEqual(confirmed, self.fanout[key.confirmation])
            self.case.assertLessEqual(confirmed, self.dispatches[key][-1])
            self.case.assertLessEqual(self.dispatches[key][-1], self.transport_accepted[key])
            self.case.assertLessEqual(self.transport_accepted[key], when)
            samples["dispatch"].append(self.dispatches[key][-1] - confirmed)
            samples["transport_acceptance"].append(self.transport_accepted[key] - confirmed)
            samples["receipt"].append(when - confirmed)
            if key != retried:
                samples["healthy_receipt"].append(when - confirmed)
            per_pair[f"{_NAMES[key.recipient]}/{camera}"].append(when - confirmed)
            if state is EventReadStatus.OPEN and not finalized:
                early.add(camera)
        samples["outbox"] = [self.outbox[event] - confirmed for event, (_, _, confirmed) in self.events.items()]
        samples["fanout"] = [self.fanout[Notification(event).key] - confirmed
                             for event, (_, _, confirmed) in self.events.items()]
        self.case.assertEqual(early, {self.first, self.second})
        paths = (self.source, self.pipeline.ledger, index_path, *self.registry.root.glob("*.sqlite3"))
        for path in paths:
            self.case.assertEqual(_rows(path, "PRAGMA integrity_check"), [("ok",)])
            self.case.assertEqual(_rows(path, "PRAGMA foreign_key_check"), [])
        pending, rss, threads = zip(*self.resources)
        return {"stages_ms": {label: distribution(values) for label, values in samples.items()},
                "per_recipient_camera_ms": {label: distribution(values) for label, values in per_pair.items()},
                "receipt_matrix": {camera: [sorted(_NAMES[key.recipient] for key in actual if key.event_id == event)
                                            for event in self.seen[camera]] for camera in self.expected},
                "accepted_open_before_finalization": sorted(early), "registered": len(self.fanout),
                "received": len(actual), "suppressed": suppressed, "retried": int(retried is not None),
                "retry_dispatch_interval_ms": ((self.dispatches[retried][1] - self.dispatches[retried][0]) / 1e6
                                               if retried is not None else None),
                "retried_receipt_ms": ((self.receipts[retried][0] - self.events[retried.event_id][2]) / 1e6
                                       if retried is not None else None),
                "sampled_pending_peak": max(pending), "shared_process_rss_bytes": max(rss),
                "shared_process_threads": max(threads), "db_integrity_checks": len(paths)}

    def _terminal(self):
        return _rows(self.pipeline.ledger, "SELECT key,status,attempts FROM delivery WHERE status IN ('suppressed','received')")
