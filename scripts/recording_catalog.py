"""Read-only identity and session-relative queries for a local recording index."""

from base64 import b64decode, urlsafe_b64encode
from contextlib import closing
from dataclasses import dataclass
import hmac
from itertools import islice
import json
import os
from pathlib import Path, PureWindowsPath
from secrets import token_bytes
import sqlite3
import stat
from threading import BoundedSemaphore
from time import monotonic
from typing import Callable, Generic, Literal, TypeVar

from live_recording_index import IndexStatus
from recording import REPO_ROOT, is_link
from recording_index import (
    APPLICATION_ID, CAMERAS, CAMERA_NAME, COLUMNS, KEY_WHERE, SCHEMA_VERSION, RecordingConflict,
    SegmentId, ValidationState, _from_row,
)
from recording_metadata import RecordingSession, RecordingTime


BUSY_TIMEOUT_S = 0.050
QUERY_BUDGET_S = 0.150
MAX_READERS = 2
MAX_PAGE_SIZE = 200
MAX_CURSOR_LENGTH = 1024
COVERAGE_WINDOW_US = 24 * 60 * 60 * 1_000_000
COVERAGE_CANDIDATE_LIMIT = 4096
ENTRY_COLUMNS = ", ".join(COLUMNS)
SESSION_WHERE = "camera_id = ? AND session_id = ?"
MEDIA_INTERSECTS = "media_start_us < ? AND media_end_us > ?"
T = TypeVar("T")


class CatalogError(Exception):
    """Base class for failures at the catalog boundary."""


class InvalidArgument(CatalogError):
    """A camera, identity, filter, or page request is invalid."""


class InvalidCursor(CatalogError):
    """A continuation is malformed, expired, or belongs to another query."""


class CatalogBusy(CatalogError):
    """The reader limit or a SQLite lock prevented the read."""


class CatalogUnavailable(CatalogError):
    """The expected local index cannot be accessed safely."""


class CatalogReplaced(CatalogError):
    """Reopen the catalog after an archive, directory, or database replacement."""


class CatalogIncompatible(CatalogError):
    """The index format, schema, or returned data could not be validated."""


class QueryBudgetExceeded(CatalogError):
    """The read exceeded its cooperative execution budget."""


@dataclass(frozen=True)
class PageRequest:
    limit: int = 100
    cursor: str | None = None


@dataclass(frozen=True)
class SessionRef:
    camera_id: str
    session_id: str


@dataclass(frozen=True)
class MediaInterval:
    start_us: int
    end_us: int


@dataclass(frozen=True)
class CatalogEntry:
    identity: SegmentId
    media: MediaInterval | None
    duration_us: int | None
    validation: ValidationState
    capture: RecordingTime
    published_utc_us: int | None


@dataclass(frozen=True)
class CatalogEvidence:
    freshness: Literal["observed_current", "incomplete", "unknown"]
    phase: str | None = None
    queued: int | None = None
    in_flight: int | None = None


@dataclass(frozen=True)
class Page(Generic[T]):
    items: tuple[T, ...]
    next_cursor: str | None
    evidence: CatalogEvidence


@dataclass(frozen=True)
class Lookup:
    entry: CatalogEntry | None
    evidence: CatalogEvidence


@dataclass(frozen=True)
class SessionEvidence:
    present: bool | None = None
    unknown_offset_count: int | None = None
    sequence_holes: bool | None = None
    reported_extent: MediaInterval | None = None


@dataclass(frozen=True)
class MediaHits(Page[CatalogEntry]):
    session: SessionRef
    window: MediaInterval
    session_evidence: SessionEvidence


@dataclass(frozen=True)
class CoverageSpan:
    media: MediaInterval
    kind: Literal["reported", "uncovered_reported", "indeterminate"]
    candidate_count: int | None
    structurally_valid_count: int | None
    reasons: tuple[str, ...] = ()


@dataclass(frozen=True)
class CoveragePage:
    spans: tuple[CoverageSpan, ...]
    next_cursor: str | None
    evidence: CatalogEvidence
    session: SessionRef
    window: MediaInterval
    session_evidence: SessionEvidence


def _check_window(window):
    if (not isinstance(window, MediaInterval) or type(window.start_us) is not int
            or type(window.end_us) is not int or not 0 <= window.start_us <= window.end_us < 2**63):
        raise InvalidArgument("media window must be an ordered pair of nonnegative integer microseconds")


def _session_evidence(db, session):
    total, known, last, start, end = db.execute(
        "SELECT count(*), count(media_start_us), max(segment_seq), min(media_start_us), max(media_end_us)"
        f" FROM recordings WHERE {SESSION_WHERE}", (session.camera_id, session.session_id),
    ).fetchone()
    return SessionEvidence(bool(total), total - known, bool(total and last + 1 != total),
                           MediaInterval(start, end) if known else None)


def _coverage_spans(window, rows, summary, evidence):
    events = {window.start_us: [0, 0], window.end_us: [0, 0]}
    extent = summary.reported_extent
    if extent is not None:
        for boundary in (extent.start_us, extent.end_us):
            if window.start_us < boundary < window.end_us:
                events.setdefault(boundary, [0, 0])
    for start, end, state in rows:
        valid = int(state == ValidationState.VALID.value)
        first = events.setdefault(max(start, window.start_us), [0, 0])
        last = events.setdefault(min(end, window.end_us), [0, 0])
        first[0] += 1
        first[1] += valid
        last[0] -= 1
        last[1] -= valid

    uncertainty = []
    if not summary.present:
        uncertainty.append("session_not_indexed")
    if summary.unknown_offset_count:
        uncertainty.append("unknown_offsets")
    if summary.sequence_holes:
        uncertainty.append("sequence_holes")
    if evidence.freshness != "observed_current":
        uncertainty.append("index_incomplete" if evidence.freshness == "incomplete" else "index_freshness_unknown")

    boundaries = sorted(events)
    count = valid_count = 0
    span_start = boundaries[0]
    previous = None
    for start, end in zip(boundaries, boundaries[1:]):
        count += events[start][0]
        valid_count += events[start][1]
        reasons = ()
        if count:
            kind = "reported"
        else:
            reasons = tuple(uncertainty)
            if extent is None or start < extent.start_us or end > extent.end_us:
                reasons += ("outside_reported_extent",)
            kind = "indeterminate" if reasons else "uncovered_reported"
        current = kind, count, valid_count, reasons
        if previous is not None and current != previous:
            yield CoverageSpan(MediaInterval(span_start, start), *previous)
            span_start = start
        previous = current
    if previous is not None:
        yield CoverageSpan(MediaInterval(span_start, boundaries[-1]), *previous)


def _identity(info):
    return info.st_dev, info.st_ino


def _directory_info(path):
    info = path.lstat()
    if is_link(info) or not stat.S_ISDIR(info.st_mode):
        raise CatalogUnavailable("unsafe catalog directory")
    return info


def _regular_file_info(path, volume):
    info = path.lstat()
    if (is_link(info) or not stat.S_ISREG(info.st_mode)
            or info.st_dev != volume or info.st_nlink != 1):
        raise CatalogUnavailable("unsafe catalog file")
    return info


def _entry(row):
    item = _from_row(row)
    if item is None:
        return None
    media = None
    if item.media_start_us is not None:
        media = MediaInterval(item.media_start_us, item.media_end_us)
    return CatalogEntry(item.segment_id, media, item.media_duration_us, item.validation_state,
                        item.timing, item.file.published_utc_us)


class RecordingCatalog:
    """Share one instance per service. A page observes one SQLite snapshot."""

    def __init__(
        self, root: Path, *, camera_ids=CAMERAS,
        status_provider: Callable[[], IndexStatus | None] | None = None,
    ):
        root = Path(root)
        if (not root.is_absolute() or root.drive.startswith("\\\\")
                or root.is_relative_to(REPO_ROOT) or REPO_ROOT.is_relative_to(root)):
            raise InvalidArgument("catalog root must be an absolute local directory outside Git")
        names = tuple(camera_ids)
        if (not names or any(not isinstance(name, str) or not CAMERA_NAME.fullmatch(name)
                             or PureWindowsPath(name).is_reserved() for name in names)
                or len({name.casefold() for name in names}) != len(names)):
            raise InvalidArgument("invalid configured camera identities")
        self._root = root
        self._directory = root / ".index"
        self._database = self._directory / "recordings.sqlite3"
        self._camera_ids = frozenset(names)
        self._status_provider = status_provider
        self._read_slots = BoundedSemaphore(MAX_READERS)
        # A reader's cursors are authenticated for this pinned database and
        # expire when the reader is reopened, even for the same archive.
        self._cursor_key = token_bytes(32)
        try:
            if root.resolve(strict=True) != root:
                raise CatalogUnavailable("catalog root must be canonical")
            self._location = self._location_identity()
        except OSError:
            raise CatalogUnavailable("catalog storage unavailable") from None
        self._read(lambda db: db.execute(f"SELECT {ENTRY_COLUMNS}, file_snapshot FROM recordings LIMIT 0").close())

    def _location_identity(self):
        for parent in self._root.parents:
            _directory_info(parent)
        root = _directory_info(self._root)
        directory = _directory_info(self._directory)
        if directory.st_dev != root.st_dev:
            raise CatalogUnavailable("catalog directory is on a different volume")
        file = _regular_file_info(self._database, root.st_dev)
        return _identity(root), _identity(directory), _identity(file)

    def _check_location(self):
        if self._location_identity() != self._location:
            raise CatalogReplaced("catalog archive or database was replaced")
        for suffix in ("-journal", "-wal", "-shm"):
            try:
                _regular_file_info(self._database.with_name(self._database.name + suffix), self._location[0][0])
            except FileNotFoundError:
                continue
            if suffix != "-journal":
                raise CatalogIncompatible("catalog requires SQLite rollback journaling")

    def _check_header(self):
        # A read-only WAL connection can create auxiliary files. Reject WAL
        # before opening SQLite, even when there are no WAL sidecars yet.
        with self._database.open("rb") as stream:
            if _identity(os.fstat(stream.fileno())) != self._location[2]:
                raise CatalogReplaced("catalog database was replaced")
            header = stream.read(100)
        if (len(header) != 100 or header[:16] != b"SQLite format 3\0"
                or header[18:20] != b"\x01\x01"):
            raise CatalogIncompatible("catalog requires a SQLite rollback database")

    def _read(self, operation: Callable[[sqlite3.Connection], T]) -> T:
        if not self._read_slots.acquire(blocking=False):
            raise CatalogBusy("catalog read slots are busy")
        deadline = monotonic() + QUERY_BUDGET_S
        try:
            self._check_location()
            self._check_header()
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise QueryBudgetExceeded("catalog query exceeded its budget")
            uri = self._database.as_uri() + "?mode=ro"
            with closing(sqlite3.connect(uri, uri=True, timeout=min(BUSY_TIMEOUT_S, remaining),
                                         isolation_level=None)) as db:
                db.row_factory = sqlite3.Row
                db.set_progress_handler(lambda: int(monotonic() >= deadline), 1000)
                db.execute("PRAGMA query_only = ON")
                db.execute("PRAGMA temp_store = MEMORY")
                db.execute("BEGIN")
                if (db.execute("PRAGMA application_id").fetchone()[0] != APPLICATION_ID
                        or db.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION):
                    raise CatalogIncompatible("unsupported recording index application or schema")
                result = operation(db)
            self._check_location()
            if monotonic() >= deadline:
                raise QueryBudgetExceeded("catalog query exceeded its budget")
            return result
        except sqlite3.Error as error:
            code = getattr(error, "sqlite_errorcode", 0) & 0xff
            interrupted = code == sqlite3.SQLITE_INTERRUPT if code else str(error) == "interrupted"
            if interrupted and monotonic() >= deadline:
                raise QueryBudgetExceeded("catalog query exceeded its budget") from None
            # Python 3.10 SQLite exceptions lack sqlite_errorcode.
            if (code and code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)) or (
                not code and str(error) in ("database is locked", "database table is locked")
            ):
                raise CatalogBusy("catalog database is locked") from None
            if (code and code in (sqlite3.SQLITE_CANTOPEN, sqlite3.SQLITE_IOERR,
                                  sqlite3.SQLITE_READONLY, sqlite3.SQLITE_PERM)) or (
                not code and str(error) in ("unable to open database file", "disk I/O error",
                                           "attempt to write a readonly database")
            ):
                raise CatalogUnavailable("catalog storage unavailable") from None
            raise CatalogIncompatible("catalog database could not be read") from None
        except OSError:
            raise CatalogUnavailable("catalog storage unavailable") from None
        except (ValueError, TypeError, IndexError, RecordingConflict):
            raise CatalogIncompatible("catalog contains invalid recording data") from None
        finally:
            self._read_slots.release()

    def _sample_status(self):
        try:
            return self._status_provider() if self._status_provider else None
        except Exception:
            return None

    def _observe(self, operation: Callable[[sqlite3.Connection], T]) -> tuple[T, CatalogEvidence]:
        before = self._sample_status()
        result = self._read(operation)
        after = self._sample_status()
        if before is None or after is None:
            return result, CatalogEvidence("unknown")
        freshness = "observed_current" if before == after and after.current else "incomplete"
        return result, CatalogEvidence(freshness, after.phase, after.queued, after.in_flight)

    def _check_camera(self, camera_id):
        if not isinstance(camera_id, str) or camera_id not in self._camera_ids:
            raise InvalidArgument("unknown recording camera")

    def _check_session(self, session):
        if not isinstance(session, SessionRef):
            raise InvalidArgument("expected a recording session reference")
        self._check_camera(session.camera_id)
        try:
            RecordingSession(session.camera_id, session.session_id)
        except ValueError:
            raise InvalidArgument("invalid recording session") from None

    def _encode_cursor(self, scope, position):
        payload = json.dumps([scope, position], separators=(",", ":")).encode("ascii")
        tag = hmac.digest(self._cursor_key, payload, "sha256")
        return urlsafe_b64encode(tag + payload).decode("ascii").rstrip("=")

    def _continuation(self, page, scope):
        if not isinstance(page, PageRequest) or type(page.limit) is not int or not 1 <= page.limit <= MAX_PAGE_SIZE:
            raise InvalidArgument("page size must be an integer from 1 through 200")
        cursor = page.cursor
        if cursor is None:
            return ()
        if not isinstance(cursor, str) or not 1 <= len(cursor) <= MAX_CURSOR_LENGTH or not cursor.isascii():
            raise InvalidCursor("invalid catalog cursor")
        try:
            raw = b64decode(cursor + "=" * (-len(cursor) % 4), altchars=b"-_", validate=True)
            tag, payload = raw[:32], raw[32:]
            if (urlsafe_b64encode(raw).decode("ascii").rstrip("=") != cursor
                    or not hmac.compare_digest(tag, hmac.digest(self._cursor_key, payload, "sha256"))):
                raise ValueError
            saved_scope, position = json.loads(payload)
            if saved_scope != list(scope):
                raise ValueError
        except ValueError:
            raise InvalidCursor("invalid or out-of-scope catalog cursor") from None
        return tuple(position)

    def _page_query(self, page, scope, query, parameters, order, convert):
        position = self._continuation(page, scope)
        columns = ", ".join(order)
        if position:
            if len(order) == 1:
                query += f" AND {columns} > ?"
            else:
                query += f" AND ({columns}) > ({', '.join('?' for _ in order)})"
        query += f" ORDER BY {columns} LIMIT ?"

        def execute(db):
            rows = db.execute(query, (*parameters, *position, page.limit + 1)).fetchall()
            items = tuple(convert(row) for row in rows[:page.limit])
            next_cursor = None
            if len(rows) > page.limit:
                next_cursor = self._encode_cursor(scope, [rows[page.limit - 1][column] for column in order])
            return items, next_cursor

        return execute

    def _page(self, page, scope, query, parameters, order, convert):
        (items, cursor), evidence = self._observe(self._page_query(page, scope, query, parameters, order, convert))
        return Page(items, cursor, evidence)

    def get_recording(self, identity: SegmentId) -> Lookup:
        if not isinstance(identity, SegmentId):
            raise InvalidArgument("expected a recording segment identity")
        self._check_camera(identity.camera_id)
        entry, evidence = self._observe(
            lambda db: _entry(db.execute(f"SELECT {ENTRY_COLUMNS} FROM recordings WHERE {KEY_WHERE}",
                                         identity.key()).fetchone()),
        )
        return Lookup(entry, evidence)

    def _lookup_media(self, identity: SegmentId) -> tuple[CatalogEntry | None, str | None, int | None]:
        """Read catalog metadata and private opening evidence in one snapshot."""
        self._check_camera(identity.camera_id)

        def execute(db):
            row = db.execute(f"SELECT {ENTRY_COLUMNS}, file_snapshot FROM recordings WHERE {KEY_WHERE}",
                             identity.key()).fetchone()
            if row is None:
                return None, None, None
            return _entry(row), row["file_snapshot"], row["size_bytes"]

        return self._read(execute)

    def list_recordings(self, camera_id: str, *, page: PageRequest = PageRequest()) -> Page[CatalogEntry]:
        self._check_camera(camera_id)
        return self._page(page, ("recordings", camera_id), f"SELECT {ENTRY_COLUMNS} FROM recordings WHERE camera_id = ?",
                          (camera_id,), ("session_id", "segment_seq"), _entry)

    def list_sessions(self, camera_id: str, *, page: PageRequest = PageRequest()) -> Page[SessionRef]:
        self._check_camera(camera_id)

        def session_ref(row):
            session = RecordingSession(camera_id, row["session_id"])
            return SessionRef(camera_id, session.session_id)

        return self._page(page, ("sessions", camera_id), "SELECT DISTINCT session_id FROM recordings WHERE camera_id = ?",
                          (camera_id,), ("session_id",), session_ref)

    def list_segments(
        self, session: SessionRef, *, page: PageRequest = PageRequest(),
        offsets: Literal["all", "unknown"] = "all",
    ) -> Page[CatalogEntry]:
        self._check_session(session)
        if offsets not in ("all", "unknown"):
            raise InvalidArgument("offset filter must be all or unknown")
        query = f"SELECT {ENTRY_COLUMNS} FROM recordings WHERE camera_id = ? AND session_id = ?"
        if offsets == "unknown":
            query += " AND media_start_us IS NULL"
        scope = ("segments", session.camera_id, session.session_id, offsets)
        return self._page(page, scope, query, (session.camera_id, session.session_id), ("segment_seq",), _entry)

    def query_media(
        self, session: SessionRef, window: MediaInterval, *, page: PageRequest = PageRequest(),
    ) -> MediaHits:
        """Return every known interval intersecting the window, in sequence order."""
        self._check_session(session)
        _check_window(window)
        scope = ("media_hits", session.camera_id, session.session_id, window.start_us, window.end_us)
        parameters = session.camera_id, session.session_id, window.end_us, window.start_us
        fetch = self._page_query(page, scope,
                                 f"SELECT {ENTRY_COLUMNS} FROM recordings WHERE {SESSION_WHERE} AND {MEDIA_INTERSECTS}",
                                 parameters, ("segment_seq",), _entry)
        if window.start_us == window.end_us:
            return MediaHits((), None, CatalogEvidence("unknown"), session, window, SessionEvidence())

        def execute(db):
            return fetch(db), _session_evidence(db, session)

        ((items, cursor), summary), evidence = self._observe(execute)
        return MediaHits(items, cursor, evidence, session, window, summary)

    def inspect_media_coverage(
        self, session: SessionRef, window: MediaInterval, *, page: PageRequest = PageRequest(),
    ) -> CoveragePage:
        """Describe reported interval coverage independently of any hit page."""
        self._check_session(session)
        _check_window(window)
        scope = ("coverage", session.camera_id, session.session_id, window.start_us, window.end_us)
        position = self._continuation(page, scope)
        after = window.start_us
        if position:
            if len(position) != 1 or type(position[0]) is not int or not window.start_us < position[0] < window.end_us:
                raise InvalidCursor("invalid coverage continuation")
            after = position[0]
        no_evidence = CatalogEvidence("unknown")
        if window.start_us == window.end_us:
            return CoveragePage((), None, no_evidence, session, window, SessionEvidence())
        if window.end_us - window.start_us > COVERAGE_WINDOW_US:
            span = CoverageSpan(window, "indeterminate", None, None, ("coverage_window_limit",))
            return CoveragePage((span,), None, no_evidence, session, window, SessionEvidence())

        def execute(db):
            rows = db.execute(
                "SELECT media_start_us, media_end_us, validation_state "
                f"FROM recordings WHERE {SESSION_WHERE} AND {MEDIA_INTERSECTS} LIMIT ?",
                (session.camera_id, session.session_id, window.end_us, window.start_us, COVERAGE_CANDIDATE_LIMIT + 1),
            ).fetchall()
            return rows, _session_evidence(db, session)

        (rows, summary), evidence = self._observe(execute)
        if len(rows) > COVERAGE_CANDIDATE_LIMIT:
            span = CoverageSpan(MediaInterval(after, window.end_us), "indeterminate", None, None,
                                ("coverage_candidate_limit",))
            return CoveragePage((span,), None, evidence, session, window, summary)

        spans = (
            CoverageSpan(MediaInterval(max(after, span.media.start_us), span.media.end_us), span.kind,
                         span.candidate_count, span.structurally_valid_count, span.reasons)
            for span in _coverage_spans(window, rows, summary, evidence) if span.media.end_us > after
        )
        result = tuple(islice(spans, page.limit + 1))
        cursor = self._encode_cursor(scope, [result[page.limit - 1].media.end_us]) if len(result) > page.limit else None
        return CoveragePage(result[:page.limit], cursor, evidence, session, window, summary)
