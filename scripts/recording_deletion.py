"""Explicit Windows NTFS deletion experiment for disposable archives."""

from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum
from hashlib import sha256
import json
import os
import re
import sqlite3
from uuid import uuid4

from recording import file_snapshot
from recording_catalog import CatalogBusy, CatalogError, RecordingCatalog
from recording_index import KEY_WHERE, IndexSchemaError, RecordingIndex, SegmentId, _from_row
from recording_media import _archive_readers
from recording_metadata import utc_microseconds
from retention_planning import (
    Candidate, DELETION_JOURNAL, QUARANTINE_DIRECTORY, _age_exclusion, _archive, _file_exclusion,
    _index_version, _key, _optional_directory, _optional_stat, _Unsafe, _windows_fd,
)

if os.name == "nt":
    import msvcrt

    import _recording_media_windows as native


JOURNAL_LIMIT = 4096
MAX_MEDIA_BYTES = 256 * 1024**2
_HEX = re.compile(r"[a-f0-9]{64}")
_OPERATION = re.compile(r"[a-f0-9]{32}")


@dataclass(frozen=True)
class TestRetentionPolicy:
    """A host-supplied publication-age policy for the disposable experiment."""

    retention_seconds: int

    def __post_init__(self):
        if type(self.retention_seconds) is not int or not 0 < self.retention_seconds < 2**40:
            raise ValueError("invalid test retention horizon")


class DeletionState(str, Enum):
    PENDING = "pending"
    COMPLETED = "completed"
    ALREADY_COMPLETED = "already_completed"
    NO_INTENT = "no_intent"
    DENIED = "denied"
    UNSUPPORTED = "unsupported"
    BUSY = "busy"
    INELIGIBLE = "ineligible"
    STALE = "stale_candidate"
    UNSAFE = "unsafe_location"
    UNAVAILABLE = "unavailable"
    AMBIGUOUS = "ambiguous"


class BusyReason(str, Enum):
    READER_OR_RESERVATION = "reader_or_reservation"
    SQLITE = "sqlite"
    FILE_SHARING = "file_sharing"


@dataclass(frozen=True)
class DeletionResult:
    state: DeletionState
    selected_logical_bytes: int = 0
    moved_logical_bytes: int = 0
    quarantined_logical_bytes: int | None = None
    removed_logical_bytes: int = 0
    volume_free_before: int | None = None
    volume_free_after: int | None = None
    busy_reason: BusyReason | None = None


@dataclass(frozen=True)
class JournalStatus:
    state: DeletionState
    pending: SegmentId | None = None
    logical_bytes: int = 0


class _Stop(Exception):
    def __init__(self, state):
        self.state = state


def _integers(values, count):
    if not isinstance(values, (tuple, list)) or len(values) != count or any(type(item) is not int for item in values):
        raise ValueError
    return tuple(values)


@dataclass(frozen=True)
class _Intent:
    token: str
    candidate: Candidate
    missing_version: str
    content_digest: str
    finalized: tuple[int, int]
    quarantine: tuple[int, int]
    birth_ns: int
    reference_us: int
    horizon_seconds: int

    @property
    def filename(self):
        return self.token + ".mp4"

    def encode(self):
        candidate = self.candidate
        return [1, self.token, candidate.identity.key(), candidate.published_utc_us, candidate.logical_bytes,
                candidate.snapshot, candidate.index_version, candidate.archive_location, self.missing_version,
                self.content_digest,
                self.finalized, self.quarantine, self.birth_ns, self.reference_us, self.horizon_seconds]

    @classmethod
    def decode(cls, data):
        (version, token, key, publication, size, snapshot, original, location, missing,
         content_digest, final, quarantine, birth, now, horizon) = data
        if (version != 1 or not _OPERATION.fullmatch(token)
                or not all(_HEX.fullmatch(s) for s in (original, missing, content_digest))):
            raise ValueError
        if (any(type(number) is not int or number <= 0 for number in (publication, size, birth, now, horizon))
                or len(location) != 3 or horizon >= 2**40 or now >= 2**63 or size > MAX_MEDIA_BYTES):
            raise ValueError
        snapshot = _integers(snapshot, 5)
        if snapshot[1] <= 0 or snapshot[2] != size:
            raise ValueError
        candidate = Candidate(SegmentId(*key), publication, size, snapshot, original,
                              tuple(_integers(identity, 2) for identity in location))
        return cls(token, candidate, missing, content_digest, _integers(final, 2),
                   _integers(quarantine, 2), birth, now, horizon)


def _handle(directory):
    return msvcrt.get_osfhandle(directory.fd)


@contextmanager
def _file(directory, name, *, journal=False, create=False):
    handle = native.open_maintenance_file(_handle(directory), name, journal=journal, create=create)
    with _windows_fd(handle, directory=False, writable=journal) as (fd, info):
        if info.st_dev != directory.info().st_dev or info.st_nlink != 1:
            raise _Unsafe
        yield fd, handle, info


def _read_intent(fd):
    contents = os.read(fd, JOURNAL_LIMIT + 1)
    if len(contents) > JOURNAL_LIMIT or not contents.endswith(b"\n"):
        raise _Stop(DeletionState.AMBIGUOUS)
    try:
        records = [json.loads(line) for line in contents.splitlines()]
        intent = _Intent.decode(records[0])
        phases = records[1:]
        moved = _integers(phases[0], 5) if phases else None
        if (moved is not None and moved[:-1] != intent.candidate.snapshot[:-1]
                or phases[1:] not in ([], ["indexed"], ["indexed", "complete"])):
            raise ValueError
        return intent, moved, len(phases) >= 2, len(phases) == 3
    except (ValueError, TypeError, IndexError):
        raise _Stop(DeletionState.AMBIGUOUS) from None


def _append(fd, value):
    data = json.dumps(value, separators=(",", ":")).encode("ascii") + b"\n"
    if os.lseek(fd, 0, os.SEEK_END) + len(data) > JOURNAL_LIMIT:
        raise _Stop(DeletionState.AMBIGUOUS)
    if os.write(fd, data) != len(data):
        raise OSError("short deletion journal write")
    os.fsync(fd)


def _content_digest(fd, size):
    """Bind interrupted moves to the selected bytes without buffering media."""
    if not 0 < size <= MAX_MEDIA_BYTES:
        raise _Stop(DeletionState.INELIGIBLE)
    digest = sha256()
    os.lseek(fd, 0, os.SEEK_SET)
    remaining = size
    while remaining:
        data = os.read(fd, min(remaining, 1024 * 1024))
        if not data:
            raise _Stop(DeletionState.AMBIGUOUS)
        digest.update(data)
        remaining -= len(data)
    if os.read(fd, 1):
        raise _Stop(DeletionState.AMBIGUOUS)
    return digest.hexdigest()


def _required_directory(held, parent, name, volume):
    child = held.enter_context(_optional_directory(parent, name, volume))
    if child is None:
        raise _Stop(DeletionState.UNAVAILABLE)
    return child


def _volume_free(root):
    try:
        return root.free_bytes()
    except OSError:
        return None


class _Progress:
    selected = moved = removed = 0
    quarantined = free_before = free_after = None

    def result(self, state, busy_reason=None):
        return DeletionResult(state, self.selected, self.moved, self.quarantined, self.removed,
                              self.free_before, self.free_after, busy_reason)


class RecordingDeletion:
    """An explicit fixture-only operation. No startup, CLI or worker invokes it."""

    def __init__(self, index: RecordingIndex, catalog: RecordingCatalog, *, authorize):
        location = catalog._location
        if (index.root != catalog._root or not 0 <= index.timeout_s <= 0.25
                or (index._root_identity, index._index_identity, index._database_identity) != location):
            raise ValueError("deletion requires matching archive handles and a bounded index timeout")
        self.index = index
        self.catalog = catalog
        self.location = location
        self.readers = _archive_readers(location[0])
        self.authorize = authorize

    def delete(self, candidate: Candidate, *, policy: TestRetentionPolicy, as_of: datetime, context=None):
        if type(candidate) is not Candidate:
            return DeletionResult(DeletionState.INELIGIBLE)
        return self._run(candidate.identity, candidate, policy, as_of, context)

    def recover(self, identity: SegmentId, *, policy: TestRetentionPolicy, as_of: datetime, context=None):
        """Retry an explicitly named identity using its durable journal evidence."""
        return self._run(identity, None, policy, as_of, context)

    def _inspect_journal(self, camera_id):
        """Read a fixture journal under pinned directories without moving media."""
        if camera_id not in self.index.camera_ids or camera_id not in self.catalog._camera_ids:
            return JournalStatus(DeletionState.INELIGIBLE)
        if os.name != "nt":
            return JournalStatus(DeletionState.UNSUPPORTED)
        try:
            with self._camera_directories(camera_id) as (_, _, final, quarantine):
                try:
                    handle = native.open_child(_handle(quarantine), DELETION_JOURNAL, directory=False)
                except FileNotFoundError:
                    self._inventory(quarantine)
                    return JournalStatus(DeletionState.NO_INTENT)
                with _windows_fd(handle, directory=False) as (fd, info):
                    if info.st_dev != self.location[0][0] or info.st_nlink != 1:
                        raise _Unsafe
                    intent, _, _, complete = _read_intent(fd)
                    self._check_location(intent, final, quarantine)
                    if intent.candidate.identity.camera_id != camera_id:
                        raise _Stop(DeletionState.AMBIGUOUS)
                    if complete:
                        self._inventory(quarantine, DELETION_JOURNAL)
                        return JournalStatus(DeletionState.ALREADY_COMPLETED)
                    self._inventory(quarantine, DELETION_JOURNAL, intent.filename)
                    return JournalStatus(DeletionState.PENDING, intent.candidate.identity,
                                         intent.candidate.logical_bytes)
        except _Stop as refusal:
            return JournalStatus(refusal.state)
        except (_Unsafe, native.UnsafeWindowsPath):
            return JournalStatus(DeletionState.UNSAFE)
        except OSError as error:
            return JournalStatus(DeletionState.BUSY if getattr(error, "winerror", None) in (32, 33)
                                 else DeletionState.UNAVAILABLE)

    def _checkpoint(self, name):
        """Fault injection boundary for disposable tests."""

    def _run(self, identity, candidate, policy, as_of, context):
        progress = _Progress()
        try:
            if (type(identity) is not SegmentId or identity.camera_id not in self.index.camera_ids
                    or identity.camera_id not in self.catalog._camera_ids or type(policy) is not TestRetentionPolicy):
                return progress.result(DeletionState.INELIGIBLE)
            now = utc_microseconds(as_of)
            if as_of.utcoffset() != timedelta(0) or now <= 0:
                return progress.result(DeletionState.INELIGIBLE)
        except (TypeError, ValueError):
            return progress.result(DeletionState.INELIGIBLE)
        try:
            authorized = context is not None and self.authorize is not None and self.authorize(context, identity) is True
        except Exception:
            authorized = False
        if not authorized:
            return progress.result(DeletionState.DENIED)
        if os.name != "nt":
            return progress.result(DeletionState.UNSUPPORTED)
        with self.readers.reserve(identity) as acquired:
            if not acquired:
                return progress.result(DeletionState.BUSY, BusyReason.READER_OR_RESERVATION)
            busy_reason = None
            try:
                state = self._execute(identity, candidate, policy, now, progress)
            except _Stop as refusal:
                state = refusal.state
            except (_Unsafe, native.UnsafeWindowsPath):
                state = DeletionState.UNSAFE
            except CatalogBusy:
                state = DeletionState.BUSY
                busy_reason = BusyReason.SQLITE
            except sqlite3.Error as error:
                code = getattr(error, "sqlite_errorcode", 0) & 0xff
                state = (DeletionState.BUSY if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
                         or str(error) in ("database is locked", "database table is locked")
                         else DeletionState.UNAVAILABLE)
                if state is DeletionState.BUSY:
                    busy_reason = BusyReason.SQLITE
            except OSError as error:
                code = getattr(error, "winerror", None)
                state = (DeletionState.BUSY if code in (32, 33) else DeletionState.AMBIGUOUS if code in (80, 183)
                         else DeletionState.UNAVAILABLE)
                if state is DeletionState.BUSY:
                    busy_reason = BusyReason.FILE_SHARING
            except (CatalogError, IndexSchemaError, ValueError):
                state = DeletionState.UNAVAILABLE
            return progress.result(state, busy_reason)

    @contextmanager
    def _camera_directories(self, camera_id):
        with ExitStack() as held:
            root = held.enter_context(_archive(self.catalog._root))
            if _key(root.info()) != self.location[0]:
                raise _Stop(DeletionState.UNAVAILABLE)
            if not native.is_ntfs(_handle(root)):
                raise _Stop(DeletionState.UNSUPPORTED)
            volume = self.location[0][0]
            camera = _required_directory(held, root, camera_id, volume)
            final = _required_directory(held, camera, "finalized", volume)
            quarantine = _required_directory(held, camera, QUARANTINE_DIRECTORY, volume)
            yield held, root, final, quarantine

    def _execute(self, identity, candidate, policy, now, progress):
        with self._camera_directories(identity.camera_id) as (held, root, final, quarantine):
            volume = self.location[0][0]
            index = _required_directory(held, root, ".index", volume)
            db = native.open_child(_handle(index), self.index.database_path.name, directory=False,
                                   metadata_only=True, pin=True)
            _, info = held.enter_context(_windows_fd(db, directory=False))
            if (_key(index.info()), _key(info)) != self.location[1:] or info.st_nlink != 1:
                raise _Stop(DeletionState.UNAVAILABLE)
            self.catalog._check_location()
            self.catalog._check_header()
            progress.free_before = _volume_free(root)
            try:
                return self._operate(identity, candidate, policy, now, final, quarantine, progress)
            finally:
                progress.free_after = _volume_free(root)

    def _operate(self, identity, candidate, policy, now, final, quarantine, progress):
        with ExitStack() as journal:
            try:
                fd, handle, _ = journal.enter_context(_file(quarantine, DELETION_JOURNAL, journal=True))
            except FileNotFoundError:
                self._inventory(quarantine)
                if candidate is None:
                    return DeletionState.NO_INTENT
                return self._start(candidate, policy, now, final, quarantine, progress)
            else:
                intent, moved, indexed, complete = _read_intent(fd)
                self._check_location(intent, final, quarantine)
                if intent.candidate.identity == identity:
                    if candidate is not None and candidate != intent.candidate:
                        raise _Stop(DeletionState.STALE)
                    if intent.horizon_seconds != policy.retention_seconds or now < intent.reference_us:
                        raise _Stop(DeletionState.INELIGIBLE)
                    if complete:
                        self._inventory(quarantine, DELETION_JOURNAL)
                        progress.selected = intent.candidate.logical_bytes
                        progress.quarantined = 0
                        return DeletionState.ALREADY_COMPLETED
                    return self._resume(intent, moved, indexed, fd, now, final, quarantine, progress)
                if candidate is None or not complete:
                    raise _Stop(DeletionState.AMBIGUOUS)
                self._inventory(quarantine, DELETION_JOURNAL)
                return self._start(candidate, policy, now, final, quarantine, progress,
                                   receipt=(journal, handle))

    @staticmethod
    def _inventory(directory, *expected):
        with directory.entries() as entries:
            if any(name not in expected for name in entries):
                raise _Stop(DeletionState.AMBIGUOUS)

    def _check_location(self, intent, final, quarantine):
        if (intent.candidate.archive_location != self.location or intent.finalized != _key(final.info())
                or intent.quarantine != _key(quarantine.info())):
            raise _Stop(DeletionState.AMBIGUOUS)

    def _read_row(self, identity):
        return self.catalog._read(lambda db: self.index._get_row(db, identity))

    @staticmethod
    def _check_age(row, now, horizon):
        if _age_exclusion(_from_row(row), now, now - horizon * 1_000_000) is not None:
            raise _Stop(DeletionState.INELIGIBLE)

    def _validate_original(self, candidate, info, row, now, horizon):
        if row is None or row["validation_state"] != "valid":
            raise _Stop(DeletionState.INELIGIBLE)
        self._check_age(row, now, horizon)
        if (candidate.archive_location != self.location or candidate.index_version != _index_version(row)
                or candidate.published_utc_us != row["published_utc_us"] or candidate.logical_bytes != info.st_size
                or candidate.snapshot != file_snapshot(info)
                or _file_exclusion(_from_row(row), row["file_snapshot"], info) is not None):
            raise _Stop(DeletionState.STALE)

    def _start(self, candidate, policy, now, final, quarantine, progress, *, receipt=None):
        if candidate.archive_location != self.location:
            raise _Stop(DeletionState.STALE)
        name = candidate.identity.relative_path.rsplit("/", 1)[-1]
        with ExitStack() as source:
            try:
                target_fd, handle, info = source.enter_context(_file(final, name))
            except FileNotFoundError:
                raise _Stop(DeletionState.INELIGIBLE) from None
            row = self._read_row(candidate.identity)
            self._validate_original(candidate, info, row, now, policy.retention_seconds)
            birth = getattr(info, "st_birthtime_ns", None)
            if not birth:
                raise _Stop(DeletionState.UNSUPPORTED)
            digest = _content_digest(target_fd, info.st_size)
            intent = _Intent(uuid4().hex, candidate, _index_version(row, missing=True), digest, _key(final.info()),
                             _key(quarantine.info()), birth, now, policy.retention_seconds)
            progress.selected = candidate.logical_bytes
            progress.quarantined = 0
            self._checkpoint("before_intent")
            row = self._read_row(candidate.identity)
            self._validate_original(candidate, os.fstat(target_fd), row, now, policy.retention_seconds)
            if receipt is not None:
                previous, previous_handle = receipt
                native.remove_on_close(previous_handle)
                previous.close()
            with _file(quarantine, DELETION_JOURNAL, journal=True, create=True) as (fd, _, _):
                _append(fd, intent.encode())
                self._checkpoint("after_intent")
                self._move(intent, handle, target_fd, fd, quarantine, now, progress)
                self._finish(intent, source, handle, target_fd, fd, now, final, quarantine, progress,
                             indexed=False, moved=file_snapshot(os.fstat(target_fd)))
            return DeletionState.COMPLETED

    @staticmethod
    def _original_name(intent):
        return intent.candidate.identity.relative_path.rsplit("/", 1)[-1]

    def _move(self, intent, handle, target_fd, journal_fd, quarantine, now, progress):
        self._inventory(quarantine, DELETION_JOURNAL)
        self._validated_parked(intent, target_fd, intent.candidate.snapshot)
        self._checkpoint("before_rename")
        row = self._read_row(intent.candidate.identity)
        self._validate_original(intent.candidate, os.fstat(target_fd), row, now, intent.horizon_seconds)
        native.rename_to_directory(handle, _handle(quarantine), intent.filename)
        progress.moved = progress.quarantined = intent.candidate.logical_bytes
        self._checkpoint("after_rename")
        moved = file_snapshot(os.fstat(target_fd))
        if moved[:-1] != intent.candidate.snapshot[:-1]:
            raise _Stop(DeletionState.AMBIGUOUS)
        _append(journal_fd, moved)
        self._checkpoint("after_move")

    def _resume(self, intent, moved, indexed, journal_fd, now, final, quarantine, progress):
        self._inventory(quarantine, DELETION_JOURNAL, intent.filename)
        volume = self.location[0][0]
        name = self._original_name(intent)
        origin = _optional_stat(final, name, volume)
        parked = _optional_stat(quarantine, intent.filename, volume)
        progress.selected = intent.candidate.logical_bytes
        if parked is None:
            progress.quarantined = 0
        if origin is not None and parked is not None:
            raise _Stop(DeletionState.AMBIGUOUS)
        if origin is None and parked is None:
            row = self._read_row(intent.candidate.identity)
            if not indexed or row is None or _index_version(row) != intent.missing_version:
                raise _Stop(DeletionState.AMBIGUOUS)
            self._check_age(row, now, intent.horizon_seconds)
            _append(journal_fd, "complete")
            return DeletionState.COMPLETED
        with ExitStack() as source:
            if origin is not None:
                if moved is not None:
                    raise _Stop(DeletionState.AMBIGUOUS)
                target_fd, handle, info = source.enter_context(_file(final, name))
                row = self._read_row(intent.candidate.identity)
                self._validate_original(intent.candidate, info, row, now, intent.horizon_seconds)
                if _content_digest(target_fd, info.st_size) != intent.content_digest:
                    raise _Stop(DeletionState.AMBIGUOUS)
                self._move(intent, handle, target_fd, journal_fd, quarantine, now, progress)
                moved = file_snapshot(os.fstat(target_fd))
            else:
                target_fd, handle, info = source.enter_context(_file(quarantine, intent.filename))
                observed = self._validated_parked(intent, target_fd, moved)
                progress.quarantined = info.st_size
                if _content_digest(target_fd, info.st_size) != intent.content_digest:
                    raise _Stop(DeletionState.AMBIGUOUS)
                if moved is None:
                    moved = observed
                    _append(journal_fd, moved)
            self._finish(intent, source, handle, target_fd, journal_fd, now, final, quarantine, progress,
                         indexed=indexed, moved=moved)
        return DeletionState.COMPLETED

    @staticmethod
    def _validated_parked(intent, fd, moved):
        info = os.fstat(fd)
        snap = file_snapshot(info)
        if (info.st_nlink != 1 or getattr(info, "st_birthtime_ns", None) != intent.birth_ns
                or snap[:-1] != intent.candidate.snapshot[:-1] or moved is not None and snap != moved):
            raise _Stop(DeletionState.AMBIGUOUS)
        return snap

    def _require_absent_original(self, intent, final):
        if _optional_stat(final, self._original_name(intent), self.location[0][0]) is not None:
            raise _Stop(DeletionState.AMBIGUOUS)

    def _finish(self, intent, source, handle, target_fd, journal_fd, now, final, quarantine, progress, *, indexed, moved):
        identity = intent.candidate.identity
        self._require_absent_original(intent, final)
        self._validated_parked(intent, target_fd, moved)
        with self.index._connection(write=True) as db:
            row = self.index._get_row(db, identity)
            if row is None:
                raise _Stop(DeletionState.AMBIGUOUS)
            version = _index_version(row)
            self._check_age(row, now, intent.horizon_seconds)
            if version == intent.candidate.index_version and not indexed:
                changed = db.execute(f"UPDATE recordings SET validation_state = 'missing' WHERE {KEY_WHERE}",
                                     identity.key()).rowcount
                if changed != 1:
                    raise _Stop(DeletionState.AMBIGUOUS)
            elif version != intent.missing_version:
                raise _Stop(DeletionState.AMBIGUOUS)
        self._checkpoint("after_index")
        if not indexed:
            _append(journal_fd, "indexed")
        # The first commit is durable. A second short writer transaction
        # prevents competing index changes during this one native disposition.
        with self.index._connection(write=True) as db:
            row = self.index._get_row(db, identity)
            if row is None or _index_version(row) != intent.missing_version:
                raise _Stop(DeletionState.AMBIGUOUS)
            self._require_absent_original(intent, final)
            self._validated_parked(intent, target_fd, moved)
            native.remove_on_close(handle)
            source.close()
            if _optional_stat(quarantine, intent.filename, self.location[0][0]) is not None:
                raise _Stop(DeletionState.AMBIGUOUS)
            progress.removed = intent.candidate.logical_bytes
            progress.quarantined = 0
        self._checkpoint("after_remove")
        _append(journal_fd, "complete")
