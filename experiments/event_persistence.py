"""Disposable SQLite storage for committed experimental event transitions."""

from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass, replace
from enum import Enum
from fractions import Fraction
import json
from pathlib import Path
import re
import sqlite3
from time import sleep, time_ns

from .event_confirmation import ClosureReason, Evidence, EventRule, EventTransition, SourceContext
from .model_adapter import FindingKind, MAX_ACTIVE


SCHEMA_VERSION = 1
NOTIFICATION_SCHEMA_VERSION = 2
APPLICATION_ID = 0x4C564E45  # LVNE
BUSY_TIMEOUT_S = .05
MAX_RECOVERY_BATCH = 32
MAX_PENDING = MAX_ACTIVE
MAX_ATTEMPTS = 3
RETRY_DELAY_S = .025
_MAX_INT = 2**63 - 1
_IDENTITY = re.compile(r"[0-9a-f]{32}", re.ASCII)
_SCHEMA = {
    "collector_runs": """CREATE TABLE collector_runs (
        run_id TEXT NOT NULL PRIMARY KEY CHECK(length(run_id) = 32),
        state TEXT NOT NULL CHECK(state IN ('active', 'recovering', 'retired'))
    ) STRICT""",
    "collector_owner": """CREATE UNIQUE INDEX collector_owner ON collector_runs ((1))
        WHERE state IN ('active', 'recovering')""",
    "events": """CREATE TABLE events (
        event_id TEXT NOT NULL PRIMARY KEY CHECK(length(event_id) = 32),
        run_id TEXT NOT NULL REFERENCES collector_runs(run_id),
        camera TEXT NOT NULL CHECK(length(camera) BETWEEN 1 AND 64),
        confirmation_id TEXT NOT NULL UNIQUE CHECK(confirmation_id = event_id || ':confirmed'),
        confirmation TEXT NOT NULL CHECK(length(confirmation) BETWEEN 1 AND 4096),
        terminal_id TEXT UNIQUE CHECK(terminal_id = event_id || ':terminal'),
        terminal TEXT CHECK(length(terminal) BETWEEN 1 AND 1024),
        recovered_utc_ns INTEGER CHECK(recovered_utc_ns >= 0),
        CHECK ((terminal_id IS NULL AND terminal IS NULL AND recovered_utc_ns IS NULL)
            OR (terminal_id IS NOT NULL AND terminal IS NOT NULL AND recovered_utc_ns IS NULL)
            OR (terminal_id IS NOT NULL AND terminal IS NULL AND recovered_utc_ns IS NOT NULL))
    ) STRICT""",
    "event_open_by_run": """CREATE INDEX event_open_by_run ON events (run_id, event_id)
        WHERE terminal_id IS NULL""",
}
_NOTIFICATION_SCHEMA = {
    **_SCHEMA,
    "notification_outbox": """CREATE TABLE notification_outbox (
        confirmation_id TEXT NOT NULL PRIMARY KEY REFERENCES events(confirmation_id),
        status TEXT NOT NULL DEFAULT 'pending'
            CHECK(status IN ('pending','in_flight','retry','accepted','failed')),
        attempts INTEGER NOT NULL DEFAULT 0 CHECK(attempts BETWEEN 0 AND 3),
        due_utc_ns INTEGER NOT NULL DEFAULT 0 CHECK(due_utc_ns >= 0)
    ) STRICT""",
    "notification_dispatch": """CREATE INDEX notification_dispatch ON notification_outbox (due_utc_ns, confirmation_id)
        WHERE status IN ('pending','in_flight','retry')""",
}
_VERSIONS = {SCHEMA_VERSION: _SCHEMA, NOTIFICATION_SCHEMA_VERSION: _NOTIFICATION_SCHEMA}


class StoreOutcome(Enum):
    APPLIED = "applied"
    ALREADY_APPLIED = "already_applied"
    CONFLICT = "conflict"
    INVALID = "invalid_transition"
    BUSY = "busy"
    UNAVAILABLE = "unavailable"


class EventSchemaError(RuntimeError):
    """The selected database cannot be used as an event store."""


class PersistenceHalted(RuntimeError):
    """The collector has retained an unacknowledged delivery and stopped."""

    def __init__(self, outcome):
        self.outcome = outcome
        super().__init__(f"event persistence halted ({outcome.value})")


@dataclass(frozen=True)
class Recovery:
    outcome: StoreOutcome
    recovered: tuple[str, ...] = ()
    more: bool = False


@dataclass(frozen=True)
class StoredEvent:
    run_id: str
    confirmation_id: str
    confirmation: EventTransition
    terminal_id: str | None
    terminal: EventTransition | None
    recovered_utc_ns: int | None

    @property
    def interrupted(self):
        return self.recovered_utc_ns is not None


class EventReadStatus(Enum):
    OPEN = "open"
    CLOSED = "closed"
    RECOVERED = "recovered"
    MISSING = "missing"
    UNAVAILABLE = "unavailable"
    INCOMPATIBLE = "incompatible"
    INVALID = "invalid"


@dataclass(frozen=True)
class EventRead:
    status: EventReadStatus
    event: StoredEvent | None = None


def _identity(value):
    return type(value) is str and len(value) == 32 and _IDENTITY.fullmatch(value) is not None


def _integer(value, minimum=0):
    return type(value) is int and minimum <= value <= _MAX_INT


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _evidence(item):
    if (type(item) is not Evidence or not _integer(item.frame_sequence)
            or not _integer(item.observed_ns) or not _integer(item.completed_ns, item.observed_ns)):
        raise ValueError("invalid event evidence")
    pts, base = item.source_pts, item.source_time_base
    if pts is not None or base is not None:
        if (not _integer(pts, -2**63) or type(base) is not Fraction
                or not _integer(base.numerator, 1) or not _integer(base.denominator, 1)):
            raise ValueError("source timing does not fit the evidence contract")
        base = [base.numerator, base.denominator]
    return [item.frame_sequence, item.observed_ns, item.completed_ns, pts, base]


def _ordered(first, later):
    return (later.frame_sequence > first.frame_sequence and later.observed_ns > first.observed_ns
            and later.completed_ns >= first.completed_ns)


def _encode(item):
    if (type(item) is not EventTransition or not _identity(item.event_id)
            or type(item.context) is not SourceContext or type(item.rule) is not EventRule
            or not _integer(item.context.reader_generation, 1)):
        raise ValueError("invalid event transition identity")
    # Reuse the upstream context and rule contracts at the persistence boundary.
    context, rule = asdict(replace(item.context)), asdict(replace(item.rule))
    rule["kind"] = item.rule.kind.value
    first = _evidence(item.first_qualifying)
    confirmation = _evidence(item.confirmation)
    last = _evidence(item.last_qualifying)
    if (not _ordered(item.first_qualifying, item.confirmation)
            or confirmation[0] - first[0] < item.rule.confirm_count - 1
            or confirmation[1] - first[1] < item.rule.confirm_ns
            or not _integer(item.confirmed_ns, confirmation[2])):
        raise ValueError("invalid confirmation ordering")
    body = _json({"context": context, "rule": rule, "first": first,
                  "confirmation": confirmation, "confirmed_ns": item.confirmed_ns})
    if item.closed_ns is None and item.reason is None and last == confirmation:
        return body, None
    if (type(item.reason) is not ClosureReason
            or not _integer(item.closed_ns, max(item.confirmed_ns, last[2]))
            or (last != confirmation and not _ordered(item.confirmation, item.last_qualifying))):
        raise ValueError("invalid terminal ordering")
    since_qualifying = item.closed_ns - item.last_qualifying.observed_ns
    if ((item.reason is ClosureReason.CLEARED and since_qualifying < item.rule.clear_ns)
            or (item.reason is ClosureReason.EVIDENCE_UNAVAILABLE and since_qualifying <= item.rule.max_gap_ns)):
        raise ValueError("terminal timing is incompatible with its reason")
    return body, _json({"last": last, "closed_ns": item.closed_ns, "reason": item.reason.value})


def _decode_evidence(values):
    sequence, observed, completed, pts, base = values
    return Evidence(sequence, observed, completed, pts, None if base is None else Fraction(*base))


def _storage_outcome(error):
    code = getattr(error, "sqlite_errorcode", 0) & 0xFF
    return StoreOutcome.BUSY if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED) else StoreOutcome.UNAVAILABLE


def _verify_schema(db):
    identity = tuple(db.execute(f"PRAGMA {key}").fetchone()[0] for key in ("application_id", "user_version"))
    application, version = identity
    if application != APPLICATION_ID or version not in _VERSIONS:
        raise EventSchemaError("unsupported event store identity or version")
    schema = _VERSIONS[version]
    rows = db.execute("SELECT name, sql FROM sqlite_schema WHERE sql IS NOT NULL LIMIT ?", (len(schema) + 1,))
    if dict(rows) != schema:
        raise EventSchemaError("incompatible event store schema")
    return version


def _decode_row(event_id, row):
    body = json.loads(row["confirmation"])
    rule = body["rule"]
    rule["kind"] = FindingKind(rule["kind"])
    confirmed = _decode_evidence(body["confirmation"])
    transition = EventTransition(event_id, SourceContext(**body["context"]), EventRule(**rule),
                                 _decode_evidence(body["first"]), confirmed, body["confirmed_ns"], confirmed)
    terminal = None
    if row["terminal"] is not None:
        end = json.loads(row["terminal"])
        terminal = replace(transition, last_qualifying=_decode_evidence(end["last"]),
                           closed_ns=end["closed_ns"], reason=ClosureReason(end["reason"]))
    return StoredEvent(row["run_id"], row["confirmation_id"], transition, row["terminal_id"],
                       terminal, row["recovered_utc_ns"])


def read_committed_event(path, event_id):
    """Read an exact committed event at a trusted local path. Never create or recover a database."""
    if not _identity(event_id):
        return EventRead(EventReadStatus.INVALID)
    try:
        uri = Path(path).resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=BUSY_TIMEOUT_S, isolation_level=None)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA query_only = ON")
            db.execute("BEGIN")
            _verify_schema(db)
            row = db.execute("""
                SELECT e.run_id, e.camera, e.confirmation_id, e.terminal_id, e.recovered_utc_ns, r.state,
                       CASE WHEN length(CAST(e.confirmation AS BLOB)) <= 4096 THEN e.confirmation END AS confirmation,
                       CASE WHEN length(CAST(e.terminal AS BLOB)) <= 1024 THEN e.terminal END AS terminal,
                       e.terminal IS NOT NULL AS has_terminal
                FROM events e LEFT JOIN collector_runs r ON r.run_id=e.run_id WHERE e.event_id=?
                """, (event_id,)).fetchone()
        if row is None:
            return EventRead(EventReadStatus.MISSING)
        item = _decode_row(event_id, row)
        if (not _identity(item.run_id) or item.confirmation_id != event_id + ":confirmed"
                or row["camera"] != item.confirmation.context.camera
                or row["state"] not in ("active", "recovering", "retired")
                or _encode(item.confirmation) != (row["confirmation"], None)
                or row["has_terminal"] != int(item.terminal is not None)
                or item.terminal_id != (event_id + ":terminal" if item.interrupted or item.terminal else None)):
            raise ValueError("incompatible committed event provenance")
        if item.interrupted:
            if item.terminal is not None or row["state"] == "active" or not _integer(item.recovered_utc_ns):
                raise ValueError("invalid recovered event")
            return EventRead(EventReadStatus.RECOVERED, item)
        if item.terminal is not None:
            if _encode(item.terminal) != (row["confirmation"], row["terminal"]):
                raise ValueError("incompatible terminal event")
            return EventRead(EventReadStatus.CLOSED, item)
        if row["state"] == "retired":
            raise ValueError("retired run has an open event")
        return EventRead(EventReadStatus.OPEN, item)
    except (EventSchemaError, TypeError, ValueError, KeyError, OverflowError, RecursionError):
        return EventRead(EventReadStatus.INCOMPATIBLE)
    except sqlite3.Error as error:
        if getattr(error, "sqlite_errorcode", 0) & 0xFF in (sqlite3.SQLITE_NOTADB, sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_SCHEMA):
            return EventRead(EventReadStatus.INCOMPATIBLE)
        return EventRead(EventReadStatus.UNAVAILABLE)
    except OSError:
        return EventRead(EventReadStatus.UNAVAILABLE)


class EventStore:
    """One connection per caller/thread, opened only at a trusted disposable path."""

    def __init__(self, path, *, notifications=False, create=True):
        uri = Path(path).resolve().as_uri() + ("?mode=rwc" if create else "?mode=rw")
        self._db = sqlite3.connect(uri, uri=True, timeout=BUSY_TIMEOUT_S, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        try:
            if self._db.execute("PRAGMA journal_mode").fetchone()[0] != "delete":
                raise EventSchemaError("event store requires DELETE journaling")
            self._db.execute("PRAGMA synchronous = FULL")
            self._db.execute("PRAGMA foreign_keys = ON")
            if create and self._empty():
                with self._transaction():
                    if self._empty():
                        version = NOTIFICATION_SCHEMA_VERSION if notifications else SCHEMA_VERSION
                        for ddl in _VERSIONS[version].values():
                            self._db.execute(ddl)
                        self._db.execute(f"PRAGMA application_id = {APPLICATION_ID}")
                        self._db.execute(f"PRAGMA user_version = {version}")
                    self._version = _verify_schema(self._db)
            else:
                self._version = _verify_schema(self._db)
            if notifications and self._version != NOTIFICATION_SCHEMA_VERSION:
                raise EventSchemaError("notifications require a version 2 disposable event store")
        except BaseException:
            self.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        self._db.close()

    def _schema_identity(self):
        return tuple(self._db.execute(f"PRAGMA {key}").fetchone()[0] for key in ("application_id", "user_version"))

    def _empty(self):
        return (self._schema_identity() == (0, 0)
                and self._db.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchone() is None)

    @contextmanager
    def _transaction(self):
        self._db.execute("BEGIN IMMEDIATE")
        with self._db:
            yield

    def claim(self, run_id):
        """Claim collector ownership explicitly. Reopening a connection does not claim it."""
        if not _identity(run_id):
            return StoreOutcome.INVALID
        try:
            with self._transaction():
                state = self._run_state(run_id)
                if state is not None:
                    return StoreOutcome.ALREADY_APPLIED if state == "active" else StoreOutcome.CONFLICT
                if self._db.execute("SELECT 1 FROM collector_runs WHERE state IN ('active','recovering')").fetchone():
                    return StoreOutcome.CONFLICT
                self._db.execute("INSERT INTO collector_runs VALUES (?, 'active')", (run_id,))
            return StoreOutcome.APPLIED
        except sqlite3.Error as error:
            return _storage_outcome(error)

    def _run_state(self, run_id):
        row = self._db.execute("SELECT state FROM collector_runs WHERE run_id = ?", (run_id,)).fetchone()
        return None if row is None else row["state"]

    def apply(self, run_id, transition):
        if not _identity(run_id):
            return StoreOutcome.INVALID
        try:
            confirmation, terminal = _encode(transition)
        except (TypeError, ValueError, OverflowError):
            return StoreOutcome.INVALID
        identity = transition.event_id
        try:
            with self._transaction():
                row = self._row(identity)
                if row is not None:
                    if row["run_id"] != run_id or row["confirmation"] != confirmation:
                        return StoreOutcome.CONFLICT
                    if terminal is None:
                        return StoreOutcome.ALREADY_APPLIED
                    if row["terminal_id"] is not None:
                        return StoreOutcome.ALREADY_APPLIED if row["terminal"] == terminal else StoreOutcome.CONFLICT
                if self._run_state(run_id) != "active" or (row is None and terminal is not None):
                    return StoreOutcome.CONFLICT
                if row is None:
                    self._db.execute(
                        "INSERT INTO events(event_id,run_id,camera,confirmation_id,confirmation) VALUES (?,?,?,?,?)",
                        (identity, run_id, transition.context.camera, identity + ":confirmed", confirmation))
                    if self._version == NOTIFICATION_SCHEMA_VERSION:
                        self._db.execute("INSERT INTO notification_outbox (confirmation_id) VALUES (?)",
                                         (identity + ":confirmed",))
                else:
                    self._db.execute("UPDATE events SET terminal_id=?, terminal=? WHERE event_id=?",
                                     (identity + ":terminal", terminal, identity))
            return StoreOutcome.APPLIED
        except sqlite3.Error as error:
            return _storage_outcome(error)

    def recover_terminated(self, run_id, *, limit=MAX_RECOVERY_BATCH):
        """Caller certifies termination. Keep ownership fenced until all batches have committed."""
        if not _identity(run_id) or type(limit) is not int or not 1 <= limit <= MAX_RECOVERY_BATCH:
            return Recovery(StoreOutcome.INVALID)
        try:
            with self._transaction():
                state = self._run_state(run_id)
                if state is None:
                    return Recovery(StoreOutcome.CONFLICT)
                if state == "retired":
                    return Recovery(StoreOutcome.ALREADY_APPLIED)
                rows = self._db.execute(
                    "SELECT event_id FROM events WHERE run_id=? AND terminal_id IS NULL ORDER BY event_id LIMIT ?",
                    (run_id, limit + 1)).fetchall()
                recovered = tuple(row["event_id"] for row in rows[:limit])
                more = len(rows) > limit
                self._db.executemany("UPDATE events SET terminal_id=?, recovered_utc_ns=? WHERE event_id=?",
                                     ((identity + ":terminal", time_ns(), identity) for identity in recovered))
                self._db.execute("UPDATE collector_runs SET state=? WHERE run_id=?",
                                 ("recovering" if more else "retired", run_id))
            return Recovery(StoreOutcome.APPLIED, recovered, more)
        except sqlite3.Error as error:
            return Recovery(_storage_outcome(error))

    def _row(self, event_id):
        return self._db.execute("SELECT * FROM events WHERE event_id=?", (event_id,)).fetchone()

    def read(self, event_id):
        if not _identity(event_id):
            raise ValueError("invalid event identity")
        row = self._row(event_id)
        return None if row is None else _decode_row(event_id, row)


class EventDelivery:
    """Bounded synchronous handoff. The caller stops polling on PersistenceHalted."""

    def __init__(self, store, run_id, *, wait=sleep):
        if not _identity(run_id) or not callable(wait):
            raise ValueError("invalid event delivery configuration")
        self._store, self._run_id, self._wait = store, run_id, wait
        self._pending = ()
        self.failure = None

    @property
    def pending(self):
        return self._pending

    def deliver(self, transitions):
        if self.failure is not None:
            raise PersistenceHalted(self.failure)
        if self._pending:
            self.failure = StoreOutcome.UNAVAILABLE
            raise PersistenceHalted(self.failure)
        if (type(transitions) is not tuple or not len(transitions) <= MAX_PENDING
                or any(type(item) is not EventTransition for item in transitions)):
            raise ValueError("event delivery expects a bounded transition tuple")
        self._pending = transitions
        outcomes = []
        while self._pending:
            for attempt in range(MAX_ATTEMPTS):
                outcome = self._store.apply(self._run_id, self._pending[0])
                if outcome not in (StoreOutcome.BUSY, StoreOutcome.UNAVAILABLE):
                    break
                if attempt + 1 < MAX_ATTEMPTS:
                    self._wait(RETRY_DELAY_S)
            if outcome not in (StoreOutcome.APPLIED, StoreOutcome.ALREADY_APPLIED):
                self.failure = outcome
                raise PersistenceHalted(outcome)
            outcomes.append(outcome)
            self._pending = self._pending[1:]
        return tuple(outcomes)
