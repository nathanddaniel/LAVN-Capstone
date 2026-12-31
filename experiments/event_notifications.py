"""Local-only consumer for the disposable event store's confirmation outbox."""

from contextlib import contextmanager
from dataclasses import dataclass
from enum import Enum
import os
from pathlib import Path
import sqlite3
from time import monotonic_ns, time_ns

from .event_persistence import EventSchemaError, EventStore, StoreOutcome, _identity, _integer, _storage_outcome


MAX_BATCH = 8
MAX_ATTEMPTS = 3
MAX_PAYLOAD_BYTES = 96
DISPATCH_NS = 500_000_000
BACKOFF_NS = 100_000_000
POLL_SECONDS = .05
SHUTDOWN_SECONDS = 1
_PENDING = "status IN ('pending','in_flight','retry')"


class SinkResult(Enum):
    ACCEPTED = "accepted"
    RETRY = "retry"
    FAILED = "failed"


class _WorkerBusy(RuntimeError):
    pass


@dataclass(frozen=True)
class Notification:
    event_id: str

    def __post_init__(self):
        if not _identity(self.event_id):
            raise ValueError("invalid notification event identity")

    @property
    def key(self):
        return self.event_id + ":confirmed"

    def encode(self):
        payload = f'{{"kind":"event_confirmed","key":"{self.key}"}}'.encode("ascii")
        if len(payload) > MAX_PAYLOAD_BYTES:
            raise ValueError("notification payload exceeds its limit")
        return payload


@dataclass(frozen=True)
class Batch:
    storage: StoreOutcome
    results: tuple[SinkResult, ...] = ()
    backlog: bool | None = None


@contextmanager
def _exclusive_worker(path):
    # The database and its sibling lock live in the same trusted fixture directory.
    # Keep the empty lock file in place so concurrent opens lock the same object.
    fd = os.open(path.with_name(path.name + ".notifications.lock"),
                 os.O_CREAT | os.O_RDWR | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise _WorkerBusy from None
        yield
    finally:
        os.close(fd)


class NotificationWorker:
    """One sink call at a time, with no SQLite transaction held during the call.

    The injected sink takes (notification, monotonic deadline in ns, stop event).
    It must cooperate with deadline and shutdown. Callers run serve on a dedicated
    thread and can use shutdown to report a sink that has not returned in time.
    """

    def __init__(self, path, sink, *, clock_ns=monotonic_ns, utc_ns=time_ns):
        if not all(callable(value) for value in (sink, clock_ns, utc_ns)):
            raise ValueError("invalid worker configuration")
        self.path = Path(path).resolve()
        self.sink = sink
        self.clock_ns = clock_ns
        self.utc_ns = utc_ns

    @staticmethod
    def shutdown(stop, thread):
        stop.set()
        thread.join(SHUTDOWN_SECONDS)
        return not thread.is_alive()

    def serve(self, stop):
        """Poll in the worker thread. Leave unfinished attempts durable on shutdown."""
        try:
            with EventStore(self.path, notifications=True, create=False) as store, _exclusive_worker(self.path):
                while not stop.is_set():
                    report = self._batch(store, stop)
                    if report.storage not in (StoreOutcome.APPLIED, StoreOutcome.BUSY):
                        return report.storage
                    stop.wait(POLL_SECONDS)
            return StoreOutcome.APPLIED
        except _WorkerBusy:
            return StoreOutcome.BUSY
        except sqlite3.Error as error:
            return _storage_outcome(error)
        except (OSError, EventSchemaError):
            return StoreOutcome.UNAVAILABLE

    def dispatch_batch(self, stop):
        """Process at most one bounded batch, useful for a controlled caller."""
        try:
            with EventStore(self.path, notifications=True, create=False) as store, _exclusive_worker(self.path):
                return self._batch(store, stop)
        except _WorkerBusy:
            return Batch(StoreOutcome.BUSY)
        except sqlite3.Error as error:
            return Batch(_storage_outcome(error))
        except (OSError, EventSchemaError):
            return Batch(StoreOutcome.UNAVAILABLE)

    def _utc(self):
        now = self.utc_ns()
        if not _integer(now) or not _integer(now + MAX_ATTEMPTS * BACKOFF_NS):
            raise EventSchemaError("invalid notification scheduling clock")
        return now

    def _reserve(self, store):
        now = self._utc()
        row = store._db.execute(f"""
            SELECT confirmation_id, attempts, due_utc_ns FROM notification_outbox
            WHERE {_PENDING} ORDER BY due_utc_ns, confirmation_id LIMIT 1
            """).fetchone()
        if row is None:
            return None
        key, attempts, due = row
        # A deadline farther away than any issued backoff indicates a wall-clock jump.
        if 0 < due - now <= MAX_ATTEMPTS * BACKOFF_NS:
            return None
        if not key.endswith(":confirmed") or not _identity(event_id := key.removesuffix(":confirmed")):
            raise EventSchemaError("invalid outbox identity")
        notification = Notification(event_id)
        # The worker lock owns delivery state. Other connections only insert new rows.
        with store._transaction():
            if attempts == MAX_ATTEMPTS:
                store._db.execute("UPDATE notification_outbox SET status='failed' WHERE confirmation_id=?", (key,))
                return notification, None
            attempt = attempts + 1
            store._db.execute("""
                UPDATE notification_outbox SET status='in_flight', attempts=?, due_utc_ns=? WHERE confirmation_id=?
                """, (attempt, now + attempt * BACKOFF_NS, key))
            return notification, attempt

    def _finish(self, store, key, attempt, outcome):
        due = self._utc() + attempt * BACKOFF_NS if outcome is SinkResult.RETRY else 0
        with store._transaction():
            changed = store._db.execute("""
                UPDATE notification_outbox SET status=?, due_utc_ns=?
                WHERE confirmation_id=? AND status='in_flight' AND attempts=?
                """, (outcome.value, due, key, attempt))
            if changed.rowcount != 1:
                raise EventSchemaError("notification attempt lost ownership")

    def _batch(self, store, stop):
        completed = []
        try:
            for _ in range(MAX_BATCH):
                if stop.is_set() or (reserved := self._reserve(store)) is None:
                    break
                notification, attempt = reserved
                if attempt is None:
                    completed.append(SinkResult.FAILED)
                    continue
                if stop.is_set():
                    break
                deadline = self.clock_ns() + DISPATCH_NS
                try:
                    notification.encode()
                except ValueError:
                    outcome = SinkResult.FAILED
                else:
                    try:
                        outcome = self.sink(notification, deadline, stop)
                    except Exception:
                        outcome = SinkResult.RETRY
                    if type(outcome) is not SinkResult or self.clock_ns() >= deadline:
                        outcome = SinkResult.RETRY
                if stop.is_set():
                    break
                if outcome is SinkResult.RETRY and attempt == MAX_ATTEMPTS:
                    outcome = SinkResult.FAILED
                self._finish(store, notification.key, attempt, outcome)
                completed.append(outcome)
            backlog = store._db.execute(f"SELECT 1 FROM notification_outbox WHERE {_PENDING} LIMIT 1").fetchone()
            return Batch(StoreOutcome.APPLIED, tuple(completed), backlog is not None)
        except sqlite3.Error as error:
            return Batch(_storage_outcome(error), tuple(completed))
