"""Authorized fan-out and isolated local inboxes for disposable notification trials."""

from contextlib import closing
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
import sqlite3
from threading import RLock
from time import monotonic_ns, time_ns

from .event_notifications import (
    BACKOFF_NS, DISPATCH_NS, MAX_ATTEMPTS, MAX_BATCH, POLL_SECONDS, Notification,
    NotificationWorker, SinkResult, _FairDue, _WorkerBusy, _exclusive_worker,
)
from .event_persistence import (
    BUSY_TIMEOUT_S, NOTIFICATION_SCHEMA_VERSION, EventReadStatus, EventSchemaError,
    StoreOutcome, _identity, _integer, _storage_outcome, _verify_schema, read_committed_event,
)


MAX_RECIPIENTS = 8
MAX_PENDING = 64
MAX_GRANTS = 64
MAX_INBOX_SNAPSHOT = 8
_READY = "status IN ('pending','reserved','retry','accepted')"
_LEDGER = (
    "CREATE TABLE binding (source TEXT, device TEXT, inode TEXT, run TEXT, inbox_root TEXT) STRICT",
    "CREATE TABLE expansion (confirmation TEXT PRIMARY KEY, selected INTEGER NOT NULL CHECK(selected BETWEEN 0 AND 8)) STRICT",
    """CREATE TABLE delivery (
        key TEXT PRIMARY KEY,
        confirmation TEXT NOT NULL REFERENCES expansion(confirmation),
        recipient TEXT NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('pending','reserved','retry','accepted','received','suppressed','failed','ambiguous')),
        attempts INTEGER NOT NULL CHECK(attempts BETWEEN 0 AND 3),
        due_utc_ns INTEGER NOT NULL CHECK(due_utc_ns >= 0),
        UNIQUE(confirmation, recipient)
    ) STRICT""",
    f"CREATE INDEX delivery_due ON delivery (due_utc_ns,key) WHERE {_READY}",
)
_INBOX = (
    "CREATE TABLE binding (recipient TEXT, run TEXT) STRICT",
    "CREATE TABLE receipt (key TEXT PRIMARY KEY, payload BLOB NOT NULL CHECK(length(payload) <= 96)) STRICT",
)


class _EventUnavailable(EventSchemaError):
    pass


class _Authorization(Enum):
    ALLOW = "allow"
    DENY = "deny"
    UNAVAILABLE = "unavailable"
    INVALID = "invalid"


class DeliveryState(Enum):
    PENDING = "pending"
    RESERVED = "reserved"
    RETRY = "retry"
    ACCEPTED = "accepted"
    RECEIVED = "received"
    SUPPRESSED = "suppressed"
    FAILED = "failed"
    AMBIGUOUS = "ambiguous"


class Transport(Enum):
    ACCEPTED = "accepted"
    RETRY = "retry"
    FAILED = "failed"


class InboxStatus(Enum):
    READY = "ready"
    DENIED = "denied"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class InboxSnapshot:
    status: InboxStatus
    items: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class DeliveryKey:
    event_id: str
    recipient: str

    def __post_init__(self):
        if not _identity(self.event_id) or not _identity(self.recipient):
            raise ValueError("invalid delivery identity")

    @property
    def confirmation(self):
        return Notification(self.event_id).key

    def encode(self):
        return self.confirmation + "/" + self.recipient

    @classmethod
    def parse(cls, value):
        if type(value) is not str or len(value) != 75:
            raise ValueError("invalid delivery identity")
        event, delimiter, recipient = value.partition(":confirmed/")
        if not delimiter:
            raise ValueError("invalid delivery identity")
        return cls(event, recipient)


@dataclass(frozen=True)
class Grant:
    cameras: frozenset[str]
    events: frozenset[str] | None = None
    excluded: frozenset[str] = frozenset()
    active: bool = True

    def __post_init__(self):
        if (type(self.active) is not bool or type(self.cameras) is not frozenset
                or len(self.cameras) > MAX_GRANTS
                or any(type(camera) is not str or not 1 <= len(camera) <= 64 for camera in self.cameras)):
            raise ValueError("invalid recipient camera grant")
        for events in (self.events, self.excluded):
            if events is not None and (type(events) is not frozenset or len(events) > MAX_GRANTS
                                       or not all(map(_identity, events))):
                raise ValueError("invalid recipient event grant")
        if self.excluded is None:
            raise ValueError("invalid recipient exclusions")


def _connect(path, mode="rw"):
    db = sqlite3.connect(path.as_uri() + f"?mode={mode}", uri=True, timeout=BUSY_TIMEOUT_S, isolation_level=None)
    db.row_factory = sqlite3.Row
    return db


def _fixture_db(path, ddl, binding, *, create, read_only=False):
    db = _connect(path, "rwc" if create else "ro" if read_only else "rw")
    application = 0x4C565244 if ddl is _LEDGER else 0x4C565249
    try:
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("PRAGMA synchronous = FULL")
        if db.execute("PRAGMA journal_mode").fetchone()[0] != "delete":
            raise EventSchemaError("fixture requires DELETE journaling")
        if create:
            db.execute("BEGIN IMMEDIATE")
            with db:
                for statement in ddl:
                    db.execute(statement)
                binds = ",".join("?" for _ in binding)
                db.execute(f"INSERT INTO binding VALUES ({binds})", binding)
                db.execute(f"PRAGMA application_id = {application}")
                db.execute("PRAGMA user_version = 1")
        identity = tuple(db.execute(f"PRAGMA {key}").fetchone()[0] for key in ("application_id", "user_version"))
        schema = db.execute("SELECT sql FROM sqlite_schema WHERE sql IS NOT NULL LIMIT ?", (len(ddl) + 1,))
        if identity != (application, 1) or {row[0] for row in schema} != set(ddl):
            raise EventSchemaError("incompatible recipient fixture schema")
        if [tuple(row) for row in db.execute("SELECT * FROM binding LIMIT 2")] != [binding]:
            raise EventSchemaError("incompatible fixture binding")
        return db
    except BaseException:
        db.close()
        raise


class RecipientRegistry:
    """Trusts explicit fixture provisioning. Only contexts issued here can read an inbox."""

    def __init__(self, root, run_id):
        if not _identity(run_id):
            raise ValueError("invalid fixture run")
        self.root, self.run_id = Path(root).resolve(), run_id
        self.root.mkdir(exist_ok=True)
        self._lock = RLock()
        self._grants, self._contexts = {}, {}

    def _inbox(self, recipient, *, create=False, read_only=False):
        return _fixture_db(self.root / f"{recipient}.sqlite3", _INBOX, (recipient, self.run_id),
                           create=create, read_only=read_only)

    def register(self, identity, grant, *, resume=False):
        if not _identity(identity) or type(grant) is not Grant:
            raise ValueError("invalid recipient registration")
        with self._lock:
            if identity in self._grants or len(self._grants) >= MAX_RECIPIENTS:
                raise ValueError("recipient already exists or registry is full")
            with closing(self._inbox(identity, create=not resume)):
                pass
            context = object()
            self._grants[identity] = grant
            self._contexts[identity] = context
            return context

    def change(self, identity, grant):
        if type(grant) is not Grant:
            raise ValueError("invalid recipient grant")
        with self._lock:
            if identity not in self._grants:
                raise ValueError("unknown recipient")
            self._grants[identity] = grant

    def _evaluate(self, identity, event):
        grant = self._grants.get(identity)
        return (type(grant) is Grant and grant.active and event.context.camera in grant.cameras
                and (grant.events is None or event.event_id in grant.events) and event.event_id not in grant.excluded)

    def _authorize(self, identity, event):
        try:
            decision = self._evaluate(identity, event)
        except Exception:
            return _Authorization.UNAVAILABLE
        if decision is True:
            return _Authorization.ALLOW
        if decision is False:
            return _Authorization.DENY
        return _Authorization.INVALID


@dataclass(frozen=True)
class RecipientBatch:
    storage: StoreOutcome
    outcomes: tuple[DeliveryState, ...] = ()
    backlog: bool | None = None


class RecipientDelivery:
    """A trusted source sink and separate recipient worker, with one active delivery."""

    def __init__(self, ledger, source, registry, *, create=False, clock_ns=monotonic_ns, utc_ns=time_ns,
                 transport=None, after_registration=None, before_publication=None, after_receipt=None):
        self.ledger, self.source = Path(ledger).resolve(), Path(source).resolve()
        self.registry = registry
        self.clock_ns, self.utc_ns = clock_ns, utc_ns
        self.transport = transport if transport is not None else self._local_transport
        self.after_registration, self.before_publication = after_registration, before_publication
        self.after_receipt = after_receipt
        self._due = _FairDue()
        info = self.source.stat()
        self._identity = info.st_dev, info.st_ino
        self._binding = (str(self.source), str(info.st_dev), str(info.st_ino), registry.run_id, str(registry.root))
        with closing(_connect(self.source, "ro")) as db:
            if _verify_schema(db) != NOTIFICATION_SCHEMA_VERSION:
                raise EventSchemaError("recipient fixture requires a v2 source")
            if not db.execute("SELECT 1 FROM collector_runs WHERE run_id=?", (registry.run_id,)).fetchone():
                raise EventSchemaError("recipient fixture source run differs")
            if create and db.execute("SELECT 1 FROM events LIMIT 1").fetchone():
                raise EventSchemaError("recipient fixture requires a fresh v2 source")
        with closing(self._open(create=create)):
            pass

    @staticmethod
    def _local_transport(_key, _deadline, _stop):
        return Transport.ACCEPTED

    def _open(self, *, create=False):
        return _fixture_db(self.ledger, _LEDGER, self._binding, create=create)

    def _event(self, event_id):
        try:
            info = self.source.stat()
        except OSError:
            return None
        if (info.st_dev, info.st_ino) != self._identity:
            return None
        result = read_committed_event(self.source, event_id)
        if result.status is EventReadStatus.UNAVAILABLE:
            raise _EventUnavailable("paired source is unavailable")
        if result.status not in (EventReadStatus.OPEN, EventReadStatus.CLOSED, EventReadStatus.RECOVERED):
            return None
        if result.event.confirmation_id != Notification(event_id).key:
            return None
        return result.event.confirmation

    def register(self, notification, deadline, stop):
        """Source sink acceptance follows the durable registration, including an empty set."""
        if type(notification) is not Notification or not _identity(getattr(notification, "event_id", None)):
            return SinkResult.FAILED
        try:
            notification.encode()
            if stop.is_set() or self.clock_ns() >= deadline:
                return SinkResult.RETRY
            event = self._event(notification.event_id)
            if event is None:
                return SinkResult.RETRY
            with closing(self._open()) as db:
                db.execute("BEGIN IMMEDIATE")
                with db:
                    if db.execute("SELECT 1 FROM expansion WHERE confirmation=?", (notification.key,)).fetchone():
                        return SinkResult.ACCEPTED
                    recipients = []
                    with self.registry._lock:
                        for identity in sorted(self.registry._grants):
                            decision = self.registry._authorize(identity, event)
                            if decision is _Authorization.ALLOW:
                                recipients.append(identity)
                            elif decision is not _Authorization.DENY:
                                # An unresolved decision cannot freeze the intended recipient set.
                                return SinkResult.RETRY
                    pending = len(db.execute(f"SELECT 1 FROM delivery WHERE {_READY} LIMIT ?", (MAX_PENDING,)).fetchall())
                    if pending + len(recipients) > MAX_PENDING:
                        return SinkResult.DEFERRED
                    if stop.is_set() or self.clock_ns() >= deadline:
                        return SinkResult.RETRY
                    db.execute("INSERT INTO expansion VALUES (?,?)", (notification.key, len(recipients)))
                    db.executemany("INSERT INTO delivery VALUES (?,?,?,'pending',0,0)",
                                   ((DeliveryKey(notification.event_id, recipient).encode(), notification.key, recipient)
                                    for recipient in recipients))
            if self.after_registration is not None:
                self.after_registration(notification.key)
            return SinkResult.ACCEPTED
        except ValueError:
            return SinkResult.FAILED
        except (sqlite3.Error, EventSchemaError, OSError):
            return SinkResult.RETRY

    def _inspect(self, key):
        with closing(self.registry._inbox(key.recipient)) as db:
            row = db.execute("SELECT payload FROM receipt WHERE key=?", (key.encode(),)).fetchone()
        if row is not None:
            if row["payload"] != Notification(key.event_id).encode():
                raise EventSchemaError("invalid local receipt")
            return row["payload"]
        return None

    def read_receipt(self, context, value):
        """Return a receipt only to the currently authorized owning context."""
        try:
            key = DeliveryKey.parse(value)
            with self.registry._lock:
                if context is None or self.registry._contexts.get(key.recipient) is not context:
                    return None
            event = self._event(key.event_id)
            with self.registry._lock:
                if (event is None or self.registry._contexts.get(key.recipient) is not context
                        or self.registry._authorize(key.recipient, event) is not _Authorization.ALLOW):
                    return None
                return self._inspect(key)
        except (ValueError, sqlite3.Error, OSError, EventSchemaError):
            return None

    def browse_inbox(self, context):
        """One read-only newest-receipt page, authorized before leaving the registry."""
        try:
            with self.registry._lock:
                recipient = next((identity for identity, candidate in self.registry._contexts.items()
                                  if candidate is context), None)
                grant = self.registry._grants.get(recipient)
                if type(grant) is not Grant or not grant.active:
                    return InboxSnapshot(InboxStatus.DENIED)
                with closing(self.registry._inbox(recipient, read_only=True)) as db:
                    rows = db.execute("SELECT key,payload FROM receipt ORDER BY rowid DESC LIMIT ?",
                                      (MAX_INBOX_SNAPSHOT,)).fetchall()
                items = []
                for encoded, payload in rows:
                    key = DeliveryKey.parse(encoded)
                    if key.recipient != recipient or payload != Notification(key.event_id).encode():
                        raise EventSchemaError("invalid inbox receipt provenance")
                    event = self._event(key.event_id)
                    if event is None:
                        raise EventSchemaError("missing inbox event provenance")
                    decision = self.registry._authorize(recipient, event)
                    if decision is _Authorization.ALLOW:
                        items.append((key.confirmation, event.context.camera))
                    elif decision is not _Authorization.DENY:
                        return InboxSnapshot(InboxStatus.UNAVAILABLE)
                return InboxSnapshot(InboxStatus.READY, tuple(items))
        except (ValueError, sqlite3.Error, OSError, EventSchemaError):
            return InboxSnapshot(InboxStatus.UNAVAILABLE)

    def _utc(self):
        now = self.utc_ns()
        if not _integer(now) or not _integer(now + MAX_ATTEMPTS * BACKOFF_NS):
            raise EventSchemaError("invalid recipient scheduling clock")
        return now

    def _reserve(self, db):
        now = self._utc()
        row = self._due.take(db, f"SELECT * FROM delivery WHERE {_READY}", "key", now)
        if row is None:
            return None
        key = DeliveryKey.parse(row["key"])
        if (key.confirmation, key.recipient) != (row["confirmation"], row["recipient"]):
            raise EventSchemaError("recipient work provenance differs")
        attempt = row["attempts"]
        if attempt < MAX_ATTEMPTS:
            attempt += 1
            self._update(db, key, DeliveryState.RESERVED, attempt, now + attempt * BACKOFF_NS)
            return key, attempt, True
        return key, attempt, False

    @staticmethod
    def _update(db, key, state, attempt, due=0):
        db.execute("BEGIN IMMEDIATE")
        with db:
            row = db.execute(f"UPDATE delivery SET status=?, attempts=?, due_utc_ns=? WHERE key=? AND {_READY}",
                             (state.value, attempt, due, key.encode()))
            if row.rowcount != 1:
                raise EventSchemaError("recipient attempt lost ownership")

    def _publish(self, key, deadline, stop):
        event = self._event(key.event_id)
        with self.registry._lock:
            decision = _Authorization.DENY if event is None else self.registry._authorize(key.recipient, event)
            if decision is _Authorization.DENY:
                return DeliveryState.SUPPRESSED
            if decision is not _Authorization.ALLOW:
                return DeliveryState.RETRY
            if stop.is_set() or self.clock_ns() >= deadline:
                return DeliveryState.RETRY
            with closing(self.registry._inbox(key.recipient)) as inbox:
                inbox.execute("BEGIN IMMEDIATE")
                with inbox:
                    if stop.is_set() or self.clock_ns() >= deadline:
                        return DeliveryState.RETRY
                    encoded, payload = key.encode(), Notification(key.event_id).encode()
                    inserted = inbox.execute("INSERT INTO receipt VALUES (?,?) ON CONFLICT(key) DO NOTHING",
                                             (encoded, payload))
                    if not inserted.rowcount and inbox.execute("SELECT payload FROM receipt WHERE key=?",
                                                               (encoded,)).fetchone()[0] != payload:
                        raise EventSchemaError("conflicting local receipt")
        return DeliveryState.RECEIVED

    def _deliver(self, db, key, attempt, can_send, stop):
        # Reconcile the isolated inbox before current authorization. This internal read
        # preserves a legitimate historical receipt without publishing any metadata.
        try:
            if self._inspect(key) is not None:
                return DeliveryState.RECEIVED
        except (sqlite3.Error, EventSchemaError, OSError, ValueError):
            return DeliveryState.RETRY if can_send else DeliveryState.AMBIGUOUS
        try:
            event = self._event(key.event_id)
        except _EventUnavailable:
            return DeliveryState.RETRY if can_send else DeliveryState.FAILED
        with self.registry._lock:
            decision = _Authorization.DENY if event is None else self.registry._authorize(key.recipient, event)
        if decision is _Authorization.DENY:
            return DeliveryState.SUPPRESSED
        if not can_send:
            return DeliveryState.FAILED
        if decision is not _Authorization.ALLOW:
            return DeliveryState.RETRY
        deadline = self.clock_ns() + DISPATCH_NS
        if stop.is_set():
            return DeliveryState.RETRY
        try:
            result = self.transport(key, deadline, stop)
        except Exception:
            return DeliveryState.RETRY
        if stop.is_set() or self.clock_ns() >= deadline:
            return DeliveryState.RETRY
        if result is Transport.FAILED:
            return DeliveryState.FAILED
        if result is not Transport.ACCEPTED:
            return DeliveryState.RETRY
        self._update(db, key, DeliveryState.ACCEPTED, attempt, self._utc() + attempt * BACKOFF_NS)
        if self.before_publication is not None:
            try:
                self.before_publication(key, deadline, stop)
            except Exception:
                return DeliveryState.RETRY
        try:
            outcome = self._publish(key, deadline, stop)
        except (sqlite3.Error, OSError, EventSchemaError):
            return DeliveryState.RETRY if attempt < MAX_ATTEMPTS else DeliveryState.AMBIGUOUS
        if outcome is DeliveryState.RECEIVED and self.after_receipt is not None:
            self.after_receipt(key)
        return outcome

    def _batch(self, db, stop):
        outcomes = []
        try:
            for _ in range(MAX_BATCH):
                if stop.is_set() or (item := self._reserve(db)) is None:
                    break
                key, attempt, can_send = item
                outcome = self._deliver(db, key, attempt, can_send, stop)
                if stop.is_set():
                    break
                if outcome is DeliveryState.RETRY and attempt >= MAX_ATTEMPTS:
                    # An unreadable inbox may conceal a previously committed receipt.
                    try:
                        outcome = DeliveryState.RECEIVED if self._inspect(key) is not None else DeliveryState.FAILED
                    except (sqlite3.Error, EventSchemaError, OSError, ValueError):
                        outcome = DeliveryState.AMBIGUOUS
                due = self._utc() + attempt * BACKOFF_NS if outcome is DeliveryState.RETRY else 0
                self._update(db, key, outcome, attempt, due)
                outcomes.append(outcome)
            backlog = db.execute(f"SELECT 1 FROM delivery WHERE {_READY} LIMIT 1").fetchone()
            return RecipientBatch(StoreOutcome.APPLIED, tuple(outcomes), backlog is not None)
        except sqlite3.Error as error:
            return RecipientBatch(_storage_outcome(error), tuple(outcomes))

    def dispatch_batch(self, stop):
        try:
            with closing(self._open()) as db, _exclusive_worker(self.ledger):
                return self._batch(db, stop)
        except _WorkerBusy:
            return RecipientBatch(StoreOutcome.BUSY)
        except sqlite3.Error as error:
            return RecipientBatch(_storage_outcome(error))
        except (OSError, EventSchemaError, ValueError):
            return RecipientBatch(StoreOutcome.UNAVAILABLE)

    def serve(self, stop):
        try:
            with closing(self._open()) as db, _exclusive_worker(self.ledger):
                while not stop.is_set():
                    report = self._batch(db, stop)
                    if report.storage not in (StoreOutcome.APPLIED, StoreOutcome.BUSY):
                        return report.storage
                    stop.wait(POLL_SECONDS)
            return StoreOutcome.APPLIED
        except _WorkerBusy:
            return StoreOutcome.BUSY
        except sqlite3.Error as error:
            return _storage_outcome(error)
        except (OSError, EventSchemaError, ValueError):
            return StoreOutcome.UNAVAILABLE

    shutdown = staticmethod(NotificationWorker.shutdown)
