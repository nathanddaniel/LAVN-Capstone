"""Read-only archive inventory and provisional publication-age planning."""

from collections import Counter
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum
from hashlib import sha256
import json
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import stat
import sys
from typing import Callable

from live_recording_index import IndexStatus
from recording import REPO_ROOT, SEGMENT_NAME, RecordingConfig, file_snapshot, is_link
from recording_catalog import CatalogError, RecordingCatalog
from recording_index import (
    CAMERAS, CAMERA_NAME, COLUMNS, INDEX_ALLOWANCE, MIN_FREE_BYTES, RecordingIndex, SegmentId,
    ValidationState, _from_row,
)
from recording_media import RecordingProvenanceUnavailable, _snapshot
from recording_metadata import RecordingSession, TimingIssue, utc_microseconds

if os.name == "nt":
    import msvcrt

    import _recording_media_windows as windows


RETENTION_SECONDS = 7 * 86_400
PAGE_SIZE = 200
MAX_CANDIDATES = 256
MAX_ENTRIES = 250_000
MAX_DEPTH = 12
_DATABASE = "recordings.sqlite3"
_INDEX_FILES = frozenset({_DATABASE, *(_DATABASE + suffix for suffix in ("-journal", "-wal", "-shm")),
                          "reconcile.lock"})
_PAGE_COLUMNS = ", ".join((*COLUMNS, "file_snapshot"))
QUARANTINE_DIRECTORY = ".retention"
DELETION_JOURNAL = "intent.log"
_QUARANTINED_NAME = re.compile(r"[a-f0-9]{32}\.mp4")


class Category(str, Enum):
    INDEXED_FINALIZED = "indexed_finalized"
    UNINDEXED_FINALIZED = "unindexed_finalized"
    UNCONFIRMED_FINALIZED = "unconfirmed_finalized"
    ACTIVE_STAGE = "active_staging"
    ABANDONED_STAGE = "abandoned_staging"
    UNKNOWN_STAGE = "unknown_staging"
    MANIFEST = "manifest"
    INDEX = "index"
    QUARANTINED = "quarantined"
    DELETION_JOURNAL = "deletion_journal"
    UNCLASSIFIED = "unclassified"


class Issue(str, Enum):
    ROOT_UNAVAILABLE = "root_unavailable_or_replaced"
    UNSAFE_PATH = "unsafe_path_or_nested_volume"
    READ_INCOMPLETE = "directory_or_file_observation_incomplete"
    INDEX_UNAVAILABLE = "index_unavailable"
    CHANGED = "archive_changed_during_observation"
    INDEX_NOT_CURRENT = "live_index_not_current"
    STAGING_ACTIVITY_UNKNOWN = "staging_activity_unknown"
    ACTIVE_WRITES = "active_staging_storage_is_changing"
    LIMIT = "scan_limit_reached"
    VOLUME_UNAVAILABLE = "volume_space_unavailable"


class Exclusion(str, Enum):
    MISSING = "missing"
    INVALID = "invalid"
    UNVERIFIED = "unverified"
    UNSAFE = "unsafe_or_ambiguous_file"
    CHANGED = "file_snapshot_changed"
    NO_SNAPSHOT = "no_trusted_file_snapshot"
    PUBLICATION_UNKNOWN = "publication_unknown"
    PUBLICATION_FUTURE = "publication_in_future"
    CLOCK_UNCERTAIN = "publication_clock_evidence_insufficient"
    TIMESTAMP_CONFLICT = "capture_estimate_after_publication"
    TOO_YOUNG = "younger_than_publication_horizon"


class PressureState(str, Enum):
    CLEAR = "clear"
    INDETERMINATE = "indeterminate"
    POTENTIALLY_SUFFICIENT = "sufficient_candidate_logical_bytes_only"
    INSUFFICIENT = "insufficient_reclaimable_capacity"


class RateEvidence(str, Enum):
    ASSUMED = "assumed"
    SYNTHETIC = "synthetic"
    MEASURED = "measured"


@dataclass(frozen=True)
class StreamRate:
    camera_id: str
    bits_per_second: int
    evidence: RateEvidence


@dataclass(frozen=True)
class CapacityAssumptions:
    streams: tuple[StreamRate, ...]
    usable_bytes: int
    overhead_bytes: int


@dataclass(frozen=True)
class CapacityEstimate:
    assumptions: CapacityAssumptions
    retention_seconds: int
    recording_bytes_by_camera: tuple[tuple[str, int], ...]
    index_allowance_bytes: int
    free_floor_bytes: int
    required_bytes: int
    surplus_bytes: int
    shortfall_bytes: int


@dataclass(frozen=True)
class Usage:
    category: Category
    files: int
    logical_bytes: int


@dataclass(frozen=True)
class CameraUsage:
    camera_id: str
    categories: tuple[Usage, ...]
    guard_limit_bytes: int

    @property
    def logical_bytes(self):
        return sum(bucket.logical_bytes for bucket in self.categories)


@dataclass(frozen=True)
class Candidate:
    identity: SegmentId
    published_utc_us: int
    logical_bytes: int
    snapshot: tuple[int, int, int, int, int]
    index_version: str | None = None
    archive_location: tuple[tuple[int, int], ...] | None = None


@dataclass(frozen=True)
class Pressure:
    limit_bytes: int
    bytes_to_relieve: int | None
    candidate_logical_bytes: int | None
    state: PressureState


@dataclass(frozen=True)
class RetentionPlan:
    as_of_utc_us: int
    cutoff_publication_utc_us: int
    retention_seconds: int
    cameras: tuple[CameraUsage, ...]
    shared_usage: tuple[Usage, ...]
    recording_budget_bytes: int
    volume_free_bytes: int | None
    free_floor_bytes: int
    index_allowance_bytes: int
    index_free_floor_bytes: int
    issues: tuple[Issue, ...]
    indexed_states: tuple[tuple[ValidationState, int], ...]
    exclusions: tuple[tuple[Exclusion, int], ...]
    candidates: tuple[Candidate, ...]
    candidate_count: int | None
    candidate_logical_bytes: int | None
    next_candidate_after: SegmentId | None
    camera_pressure: tuple[tuple[str, Pressure], ...]
    volume_pressure: Pressure
    index_volume_pressure: Pressure
    feasibility: CapacityEstimate | None
    feasible_under_limits: bool | None
    entries_examined: int
    index_pages: int
    hard_link_entries: int

    @property
    def complete(self):
        return not self.issues

    @property
    def observed_recording_bytes(self):
        """Logical bytes within configured camera directories, as the guard counts them."""
        return sum(camera.logical_bytes for camera in self.cameras)

    @property
    def observed_index_bytes(self):
        return sum(bucket.logical_bytes for bucket in self.shared_usage if bucket.category is Category.INDEX)

    @property
    def observed_archive_bytes(self):
        return self.observed_recording_bytes + sum(bucket.logical_bytes for bucket in self.shared_usage)


def estimate_capacity(assumptions: CapacityAssumptions, *, retention_seconds=RETENTION_SECONDS,
                      index_allowance_bytes=0, free_floor_bytes=0) -> CapacityEstimate:
    """Size a fixed horizon in bytes. The usable allocation is before these reserves."""
    streams = tuple(assumptions.streams)
    numbers = (assumptions.usable_bytes, assumptions.overhead_bytes, index_allowance_bytes, free_floor_bytes)
    if (type(retention_seconds) is not int or retention_seconds <= 0
            or any(type(number) is not int or number < 0 for number in numbers)
            or not streams or not all(isinstance(stream, StreamRate)
                                      and isinstance(stream.camera_id, str) and CAMERA_NAME.fullmatch(stream.camera_id)
                                      and type(stream.bits_per_second) is int and stream.bits_per_second > 0
                                      and isinstance(stream.evidence, RateEvidence) for stream in streams)
            or len({stream.camera_id.casefold() for stream in streams}) != len(streams)):
        raise ValueError("invalid capacity assumptions")
    streams = tuple(sorted(streams, key=lambda stream: stream.camera_id))
    sizes = tuple((stream.camera_id, (stream.bits_per_second * retention_seconds + 7) // 8) for stream in streams)
    required = sum(size for _, size in sizes) + assumptions.overhead_bytes + index_allowance_bytes + free_floor_bytes
    margin = assumptions.usable_bytes - required
    return CapacityEstimate(CapacityAssumptions(streams, assumptions.usable_bytes, assumptions.overhead_bytes),
                            retention_seconds, sizes, index_allowance_bytes, free_floor_bytes,
                            required, max(margin, 0), max(-margin, 0))


class _Unsafe(OSError):
    pass


class _Limit(Exception):
    pass


def _key(info):
    return info.st_dev, info.st_ino


class _Directory:
    """A directory held through enumeration and relative metadata inspection."""

    def __init__(self, path, fd):
        self.path = path
        self.fd = fd

    def info(self):
        return os.fstat(self.fd)

    def stat(self, name):
        if os.name == "nt":
            parent = msvcrt.get_osfhandle(self.fd)
            try:
                handle = windows.open_child(parent, name, directory=None, metadata_only=True)
                with _windows_fd(handle, directory=None) as (_, info):
                    return info
            except (UnicodeError, windows.UnsafeWindowsPath):
                raise _Unsafe from None
        return os.stat(name, dir_fd=self.fd, follow_symlinks=False)

    @contextmanager
    def entries(self):
        if os.name == "nt":
            try:
                yield windows.directory_names(msvcrt.get_osfhandle(self.fd))
            except windows.UnsafeWindowsPath:
                raise _Unsafe from None
            return
        with os.scandir(self.fd) as entries:
            yield (entry.name for entry in entries)

    def free_bytes(self):
        if os.name == "nt":
            return shutil.disk_usage(self.path).free
        volume = os.fstatvfs(self.fd)
        return volume.f_bavail * volume.f_frsize


@contextmanager
def _windows_fd(handle, *, directory, writable=False):
    try:
        identity = windows.checked_identity(handle, directory=directory)
        fd = windows.to_read_fd(handle, writable=writable)
    except BaseException:
        windows.close_handle(handle)
        raise
    try:
        info = os.fstat(fd)
        if _key(info) != identity:
            raise _Unsafe
        yield fd, info
    finally:
        os.close(fd)


@contextmanager
def _directory(path, parent=None, *, volume=None):
    if os.name == "nt":
        try:
            handle = (windows.open_child(msvcrt.get_osfhandle(parent.fd), path.name, directory=True) if parent
                      else windows.open_drive(path.anchor))
            with _windows_fd(handle, directory=True) as (fd, info):
                if volume is not None and info.st_dev != volume:
                    raise _Unsafe
                yield _Directory(path, fd)
        except (UnicodeError, windows.UnsafeWindowsPath):
            raise _Unsafe from None
        return
    if (os.open not in os.supports_dir_fd or os.scandir not in os.supports_fd
            or not hasattr(os, "O_DIRECTORY") or not hasattr(os, "O_NOFOLLOW")):
        raise _Unsafe
    handle = os.open(path.name if parent else path.anchor, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                     dir_fd=parent.fd if parent else None)
    try:
        if volume is not None and os.fstat(handle).st_dev != volume:
            raise _Unsafe
        yield _Directory(path, handle)
    finally:
        os.close(handle)


@contextmanager
def _archive(path):
    with ExitStack() as held:
        parent = None
        for component in (*reversed(path.parents), path):
            parent = held.enter_context(_directory(component, parent))
        yield parent


def _check_mounts(root):
    # st_dev detects other filesystems. Linux's mount table also detects
    # nested bind mounts of the same filesystem, including mounted files.
    if sys.platform.startswith("linux"):
        with open("/proc/self/mountinfo", encoding="utf-8", errors="surrogateescape") as mounts:
            for entry in mounts:
                escaped = entry.split(maxsplit=5)[4]
                mount = Path(re.sub(r"\\([0-7]{3})", lambda match: chr(int(match[1], 8)), escaped))
                if mount != root and mount.is_relative_to(root):
                    raise _Unsafe


def _observed(directory, name, volume):
    info = directory.stat(name)
    if is_link(info) or info.st_dev != volume or not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
        raise _Unsafe
    return info


def _optional_stat(directory, name, volume):
    try:
        return _observed(directory, name, volume)
    except FileNotFoundError:
        return None


@contextmanager
def _optional_directory(parent, name, volume):
    info = _optional_stat(parent, name, volume)
    if info is None:
        yield None
        return
    if not stat.S_ISDIR(info.st_mode):
        raise _Unsafe
    with _directory(parent.path / name, parent, volume=volume) as child:
        if _key(child.info()) != _key(info):
            raise _Unsafe
        yield child


def _session(camera, name):
    try:
        return RecordingSession(camera, name)
    except ValueError:
        return None


def _canonical_staged(name):
    return SEGMENT_NAME.fullmatch(name) is not None and name == f"segment-{int(name[8:-4]):06d}.mp4"


def _pressure(limit, required, candidate_bytes, complete):
    if required is None:
        state = PressureState.INDETERMINATE
    elif required == 0 and complete:
        state = PressureState.CLEAR
    elif not complete:
        state = PressureState.INDETERMINATE
    elif candidate_bytes < required:
        state = PressureState.INSUFFICIENT
    else:
        state = PressureState.POTENTIALLY_SUFFICIENT
    return Pressure(limit, required, candidate_bytes, state)


def _index_version(row, *, missing=False):
    values = tuple("missing" if missing and name == "validation_state" else row[name]
                   for name in (*COLUMNS, "file_snapshot"))
    return sha256(json.dumps(values, separators=(",", ":")).encode("ascii")).hexdigest()


def _age_exclusion(record, now, cutoff):
    publication = record.file.published_utc_us
    if publication is None:
        return Exclusion.PUBLICATION_UNKNOWN
    if publication > now:
        return Exclusion.PUBLICATION_FUTURE
    if publication <= 0 or record.timing.issue is TimingIssue.CLOCK_JUMP:
        return Exclusion.CLOCK_UNCERTAIN
    if record.timing.end_utc_us is not None and record.timing.end_utc_us > publication:
        return Exclusion.TIMESTAMP_CONFLICT
    return Exclusion.TOO_YOUNG if publication > cutoff else None


def _file_exclusion(record, raw, info):
    if record.validation_state is ValidationState.MISSING or info is None:
        return Exclusion.MISSING
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        return Exclusion.UNSAFE
    if record.validation_state is ValidationState.INVALID:
        return Exclusion.INVALID
    if record.validation_state is ValidationState.UNVERIFIED:
        return Exclusion.UNVERIFIED
    try:
        snapshot = _snapshot(raw, record.file.size_bytes)
    except RecordingProvenanceUnavailable:
        return Exclusion.NO_SNAPSHOT
    observed = file_snapshot(info)
    # Python's Windows path stat can record creation time as ctime.
    if os.name == "nt" and getattr(info, "st_birthtime_ns", None) == snapshot[-1]:
        observed = (*observed[:-1], snapshot[-1])
    return Exclusion.CHANGED if observed != snapshot else None


class _Scan:
    def __init__(self, volume, cameras, active, cutoff, now, after, limit):
        self.volume = volume
        self.active = active
        self.cutoff, self.now = cutoff, now
        self.after, self.limit = after, limit
        self.bytes = {camera: Counter() for camera in (*cameras, None)}
        self.files = {camera: Counter() for camera in self.bytes}
        self.states = Counter()
        self.excluded = Counter()
        self.eligible_bytes = Counter()
        self.eligible_count = 0
        self.candidates = []
        self.more = False
        self.issues = set()
        self.entries = self.rows = self.pages = self.hard_links = 0

    def count(self, camera, kind, size, delta=1):
        self.files[camera][kind] += delta
        self.bytes[camera][kind] += delta * size

    def enumerate(self, directory):
        before = file_snapshot(directory.info())
        with directory.entries() as entries:
            for name in entries:
                self.entries += 1
                if self.entries > MAX_ENTRIES:
                    raise _Limit
                try:
                    info = _observed(directory, name, self.volume)
                except _Unsafe:
                    self.issues.add(Issue.UNSAFE_PATH)
                    continue
                except OSError:
                    self.issues.add(Issue.READ_INCOMPLETE)
                    continue
                if stat.S_ISREG(info.st_mode) and info.st_nlink > 1:
                    self.hard_links += 1
                yield name, info
        if file_snapshot(directory.info()) != before:
            self.issues.add(Issue.CHANGED)

    def extra(self, directory, name, info, camera, depth=1):
        if stat.S_ISREG(info.st_mode):
            self.count(camera, Category.UNCLASSIFIED, info.st_size)
            return
        if depth >= MAX_DEPTH:
            self.issues.add(Issue.LIMIT)
            return
        try:
            with _directory(directory.path / name, directory, volume=self.volume) as child:
                if _key(child.info()) != _key(info):
                    raise _Unsafe
                for entry, observed in self.enumerate(child):
                    self.extra(child, entry, observed, camera, depth + 1)
        except _Unsafe:
            self.issues.add(Issue.UNSAFE_PATH)
        except OSError:
            self.issues.add(Issue.READ_INCOMPLETE)

    def stage(self, directory, camera):
        for name, info in self.enumerate(directory):
            session = _session(camera, name) if stat.S_ISDIR(info.st_mode) else None
            if session is None:
                self.extra(directory, name, info, camera)
                continue
            if self.active is None:
                kind = Category.UNKNOWN_STAGE
                self.issues.add(Issue.STAGING_ACTIVITY_UNKNOWN)
            else:
                kind = Category.ACTIVE_STAGE if session in self.active else Category.ABANDONED_STAGE
            try:
                with _directory(directory.path / name, directory, volume=self.volume) as child:
                    if _key(child.info()) != _key(info):
                        raise _Unsafe
                    for entry, observed in self.enumerate(child):
                        if stat.S_ISREG(observed.st_mode) and entry == "completed.csv":
                            self.count(camera, Category.MANIFEST, observed.st_size)
                        elif stat.S_ISREG(observed.st_mode) and _canonical_staged(entry):
                            self.count(camera, kind, observed.st_size)
                        else:
                            self.extra(child, entry, observed, camera)
            except _Unsafe:
                self.issues.add(Issue.UNSAFE_PATH)
            except OSError:
                self.issues.add(Issue.READ_INCOMPLETE)

    def finalized(self, directory, camera):
        for name, info in self.enumerate(directory):
            if stat.S_ISREG(info.st_mode) and RecordingIndex._filename_identity(camera, name) is not None:
                self.count(camera, Category.UNCONFIRMED_FINALIZED, info.st_size)
            else:
                self.extra(directory, name, info, camera)

    def index_storage(self, directory):
        for name, info in self.enumerate(directory):
            if stat.S_ISREG(info.st_mode) and name in _INDEX_FILES:
                self.count(None, Category.INDEX, info.st_size)
            else:
                self.extra(directory, name, info, None)

    def quarantine_storage(self, directory, camera):
        for name, info in self.enumerate(directory):
            if stat.S_ISREG(info.st_mode) and name == DELETION_JOURNAL:
                self.count(camera, Category.DELETION_JOURNAL, info.st_size)
            elif stat.S_ISREG(info.st_mode) and _QUARANTINED_NAME.fullmatch(name):
                self.count(camera, Category.QUARANTINED, info.st_size)
            else:
                self.extra(directory, name, info, camera)

    def archive_camera(self, root, camera, reader, present):
        with ExitStack() as held:
            if not present and _optional_stat(root, camera, self.volume) is not None:
                raise _Unsafe
            directory = held.enter_context(_optional_directory(root, camera, self.volume)) if present else None
            finalized = None
            if present and directory is None:
                self.issues.add(Issue.CHANGED)
                return
            if directory is not None:
                canonical = set()
                for name, info in self.enumerate(directory):
                    if name in (".staging", "finalized", QUARANTINE_DIRECTORY) and stat.S_ISDIR(info.st_mode):
                        canonical.add(name)
                    else:
                        self.extra(directory, name, info, camera)
                if QUARANTINE_DIRECTORY in canonical:
                    with _optional_directory(directory, QUARANTINE_DIRECTORY, self.volume) as quarantine:
                        if quarantine is None:
                            self.issues.add(Issue.CHANGED)
                        else:
                            self.quarantine_storage(quarantine, camera)
                if ".staging" in canonical:
                    with _optional_directory(directory, ".staging", self.volume) as staging:
                        if staging is None:
                            self.issues.add(Issue.CHANGED)
                        else:
                            self.stage(staging, camera)
                if "finalized" in canonical:
                    finalized = held.enter_context(_optional_directory(directory, "finalized", self.volume))
                    if finalized is None:
                        self.issues.add(Issue.CHANGED)
                    else:
                        self.finalized(finalized, camera)
                elif _optional_stat(directory, "finalized", self.volume) is not None:
                    raise _Unsafe
            unconfirmed = Category.UNCONFIRMED_FINALIZED
            indexed = Category.INDEXED_FINALIZED
            mappings = (self.files[camera], self.bytes[camera])
            try:
                if reader is not None:
                    self.indexed(reader, camera, finalized)
            except (CatalogError, _Limit):
                for mapping in mappings:
                    mapping.pop(indexed, None)
                raise
            if any(mapping[indexed] > mapping[unconfirmed] for mapping in mappings):
                self.issues.add(Issue.CHANGED)
                for mapping in mappings:
                    mapping.pop(indexed, None)
                return
            if reader is not None or Issue.INDEX_UNAVAILABLE not in self.issues:
                for mapping in mappings:
                    mapping[Category.UNINDEXED_FINALIZED] = mapping.pop(unconfirmed, 0) - mapping[indexed]

    def indexed(self, reader, camera, finalized):
        after = None
        while True:
            rows = reader._read(lambda db: _inventory_page(db, camera, after))
            self.pages += 1
            for record, row in rows:
                self.rows += 1
                if self.rows > MAX_ENTRIES:
                    raise _Limit
                self.record(record, row, finalized, reader._location)
            if len(rows) < PAGE_SIZE:
                break
            after = rows[-1][0].segment_id.key()[1:]

    def record(self, record, row, directory, location):
        identity = record.segment_id
        self.states[record.validation_state] += 1
        try:
            info = (_optional_stat(directory, identity.relative_path.rsplit("/", 1)[-1], self.volume)
                    if directory else None)
        except _Unsafe:
            self.issues.add(Issue.UNSAFE_PATH)
            self.excluded[Exclusion.UNSAFE] += 1
            return
        except OSError:
            self.issues.add(Issue.READ_INCOMPLETE)
            return
        if info is not None and stat.S_ISREG(info.st_mode):
            self.count(identity.camera_id, Category.INDEXED_FINALIZED, info.st_size)
        reason = _file_exclusion(record, row["file_snapshot"], info) or _age_exclusion(record, self.now, self.cutoff)
        if reason is not None:
            self.excluded[reason] += 1
            return
        self.eligible_count += 1
        self.eligible_bytes[identity.camera_id] += info.st_size
        if self.after is not None and identity.key() <= self.after.key():
            return
        if len(self.candidates) < self.limit:
            self.candidates.append(Candidate(identity, record.file.published_utc_us, info.st_size,
                                             file_snapshot(info), _index_version(row), location))
        else:
            self.more = True

    def usage(self, camera):
        return tuple(Usage(kind, self.files[camera][kind], self.bytes[camera][kind])
                     for kind in Category if self.files[camera][kind] > 0)


def _inventory_page(db, camera, after):
    query = f"SELECT {_PAGE_COLUMNS} FROM recordings WHERE camera_id = ?"
    args = (camera,)
    if after is not None:
        query += " AND (session_id, segment_seq) > (?, ?)"
        args += after
    query += " ORDER BY session_id, segment_seq LIMIT ?"
    return tuple((_from_row(row), row) for row in db.execute(query, (*args, PAGE_SIZE)))


def _expired_page(db, camera, cutoff, after, limit):
    """Read one oldest-first page of potentially eligible finalized rows."""
    query = (f"SELECT {_PAGE_COLUMNS} FROM recordings WHERE camera_id = ? AND validation_state = 'valid'"
             " AND published_utc_us BETWEEN 1 AND ?")
    args = (camera, cutoff)
    if after is not None:
        query += " AND (published_utc_us, session_id, segment_seq) > (?, ?, ?)"
        args += after
    query += " ORDER BY published_utc_us, session_id, segment_seq LIMIT ?"
    return tuple((_from_row(row), row) for row in db.execute(query, (*args, limit)))


def _finalized_candidate(record, row, directory, location, now, cutoff):
    if _age_exclusion(record, now, cutoff) is not None:
        return None
    identity = record.segment_id
    try:
        info = _optional_stat(directory, identity.relative_path.rsplit("/", 1)[-1], location[0][0])
    except _Unsafe:
        return None
    if _file_exclusion(record, row["file_snapshot"], info) is not None:
        return None
    return Candidate(identity, record.file.published_utc_us, info.st_size, file_snapshot(info),
                     _index_version(row), location)


class RetentionPlanner:
    """Inspect one explicitly configured archive. Plans are never deletion permits."""

    def __init__(self, config: RecordingConfig, *, cameras=CAMERAS, index_allowance_bytes=INDEX_ALLOWANCE,
                 status_provider: Callable[[], IndexStatus | None] | None = None):
        self.root = root = Path(config.root)
        cameras = tuple(cameras)
        if (not root.is_absolute() or root != Path(os.path.abspath(root)) or root.drive.startswith("\\\\")
                or root.is_relative_to(REPO_ROOT) or REPO_ROOT.is_relative_to(root)
                or not 1 <= len(cameras) <= 2
                or any(not isinstance(camera, str) or not CAMERA_NAME.fullmatch(camera)
                       or PureWindowsPath(camera).is_reserved() for camera in cameras)
                or len({camera.casefold() for camera in cameras}) != len(cameras)
                or type(config.max_bytes) is not int or config.max_bytes < 2
                or type(config.min_free_bytes) is not int or config.min_free_bytes <= 0
                or type(index_allowance_bytes) is not int or index_allowance_bytes < 64 * 1024):
            raise ValueError("invalid retention archive configuration")
        self.config = config
        self.cameras = tuple(sorted(cameras))
        self.index_allowance_bytes = index_allowance_bytes
        self.status_provider = status_provider
        try:
            with _archive(root) as directory:
                self._identity = _key(directory.info())
        except OSError:
            self._identity = None

    def plan(self, as_of: datetime, *, retention_seconds=RETENTION_SECONDS, candidate_limit=100,
             candidate_after: SegmentId | None = None, active_sessions: frozenset[RecordingSession] | None = None,
             assumptions: CapacityAssumptions | None = None) -> RetentionPlan:
        now = utc_microseconds(as_of)
        if (as_of.utcoffset() != timedelta(0) or now <= 0
                or type(retention_seconds) is not int or retention_seconds <= 0
                or type(candidate_limit) is not int or not 1 <= candidate_limit <= MAX_CANDIDATES
                or candidate_after is not None and (not isinstance(candidate_after, SegmentId)
                                                     or candidate_after.camera_id not in self.cameras)
                or active_sessions is not None and (not isinstance(active_sessions, frozenset)
                    or any(not isinstance(session, RecordingSession) or session.camera_id not in self.cameras
                           for session in active_sessions))):
            raise ValueError("invalid retention observation policy")
        cutoff = now - retention_seconds * 1_000_000
        scan = _Scan(self._identity[0] if self._identity else None, self.cameras, active_sessions,
                     cutoff, now, candidate_after, candidate_limit)
        if active_sessions:
            scan.issues.add(Issue.ACTIVE_WRITES)
        volume_free = self._collect(scan)
        feasibility = None
        feasible = None
        camera_limit = self.config.max_bytes // 2
        index_floor = max(MIN_FREE_BYTES, self.config.min_free_bytes) + self.index_allowance_bytes
        if assumptions is not None:
            feasibility = estimate_capacity(assumptions, retention_seconds=retention_seconds,
                                            index_allowance_bytes=self.index_allowance_bytes,
                                            free_floor_bytes=max(MIN_FREE_BYTES, self.config.min_free_bytes))
            if tuple(camera for camera, _ in feasibility.recording_bytes_by_camera) != self.cameras:
                raise ValueError("capacity assumptions must cover the configured streams")
            feasible = not feasibility.shortfall_bytes and all(
                size < camera_limit for _, size in feasibility.recording_bytes_by_camera)
        cameras = tuple(CameraUsage(camera, scan.usage(camera), camera_limit) for camera in self.cameras)
        complete = not scan.issues
        candidate_bytes = sum(scan.eligible_bytes.values()) if complete else None
        camera_pressure = tuple((item.camera_id, _pressure(
            camera_limit, max(item.logical_bytes - camera_limit + 1, 0),
            scan.eligible_bytes[item.camera_id] if complete else None, complete)) for item in cameras)
        floor = self.config.min_free_bytes
        def volume_pressure(limit):
            required = None if volume_free is None else max(limit - volume_free + 1, 0)
            return _pressure(limit, required, candidate_bytes, complete)

        return RetentionPlan(
            now, cutoff, retention_seconds, cameras, scan.usage(None), self.config.max_bytes, volume_free,
            floor, self.index_allowance_bytes, index_floor, tuple(sorted(scan.issues)),
            tuple(sorted(scan.states.items())), tuple(sorted(scan.excluded.items())),
            tuple(scan.candidates) if complete else (), scan.eligible_count if complete else None, candidate_bytes,
            scan.candidates[-1].identity if complete and scan.more else None, camera_pressure,
            volume_pressure(floor), volume_pressure(index_floor), feasibility, feasible,
            scan.entries, scan.pages, scan.hard_links,
        )

    def _status(self):
        if self.status_provider is None:
            return None
        try:
            return self.status_provider()
        except Exception:
            return None

    def _signature(self, root, scan):
        result = [file_snapshot(root.info())]
        for name in (*self.cameras, ".index"):
            try:
                with _optional_directory(root, name, scan.volume) as directory:
                    if directory is None:
                        result.append(None)
                        continue
                    group = [file_snapshot(directory.info())]
                    children = (sorted(_INDEX_FILES) if name == ".index"
                                else (".staging", "finalized", QUARANTINE_DIRECTORY))
                    for child in children:
                        info = _optional_stat(directory, child, scan.volume)
                        group.append(None if info is None else file_snapshot(info))
                    result.append(tuple(group))
            except _Unsafe:
                scan.issues.add(Issue.UNSAFE_PATH)
                result.append(Issue.UNSAFE_PATH)
            except OSError:
                scan.issues.add(Issue.READ_INCOMPLETE)
                result.append(Issue.READ_INCOMPLETE)
        return tuple(result)

    def _collect(self, scan):
        if self._identity is None:
            scan.issues.add(Issue.ROOT_UNAVAILABLE)
            return None
        before_status = self._status()
        free = None
        try:
            with _archive(self.root) as root:
                if _key(root.info()) != self._identity:
                    scan.issues.add(Issue.ROOT_UNAVAILABLE)
                    return None
                _check_mounts(self.root)
                try:
                    free = root.free_bytes()
                except OSError:
                    scan.issues.add(Issue.VOLUME_UNAVAILABLE)
                self._inventory(root, scan)
        except _Limit:
            scan.issues.add(Issue.LIMIT)
        except _Unsafe:
            scan.issues.add(Issue.UNSAFE_PATH)
        except OSError:
            scan.issues.add(Issue.READ_INCOMPLETE)
        if self.status_provider is not None:
            after_status = self._status()
            if (not isinstance(before_status, IndexStatus) or before_status != after_status
                    or not before_status.current):
                scan.issues.add(Issue.INDEX_NOT_CURRENT)
        return free

    def _inventory(self, root, scan):
        before = self._signature(root, scan)
        present = set()
        for name, info in scan.enumerate(root):
            if (name in self.cameras or name == ".index") and stat.S_ISDIR(info.st_mode):
                present.add(name)
            else:
                scan.extra(root, name, info, None)
        reader = None
        if ".index" in present:
            try:
                with _optional_directory(root, ".index", scan.volume) as index:
                    if index is None:
                        raise _Unsafe
                    scan.index_storage(index)
                    if _optional_stat(index, _DATABASE, scan.volume) is not None:
                        reader = RecordingCatalog(self.root, camera_ids=self.cameras)
                    else:
                        scan.issues.add(Issue.INDEX_UNAVAILABLE)
            except _Unsafe:
                scan.issues.add(Issue.UNSAFE_PATH)
                scan.issues.add(Issue.INDEX_UNAVAILABLE)
            except (CatalogError, OSError):
                scan.issues.add(Issue.INDEX_UNAVAILABLE)
        else:
            try:
                if _optional_stat(root, ".index", scan.volume) is not None:
                    scan.issues.add(Issue.INDEX_UNAVAILABLE)
            except OSError:
                scan.issues.add(Issue.INDEX_UNAVAILABLE)
        for camera in self.cameras:
            try:
                scan.archive_camera(root, camera, reader, camera in present)
            except CatalogError:
                scan.issues.add(Issue.INDEX_UNAVAILABLE)
            except _Unsafe:
                scan.issues.add(Issue.UNSAFE_PATH)
            except OSError:
                scan.issues.add(Issue.READ_INCOMPLETE)
        if reader is None and any(scan.files[camera][Category.UNINDEXED_FINALIZED] for camera in self.cameras):
            scan.issues.add(Issue.INDEX_UNAVAILABLE)
        with _archive(self.root) as final_root:
            _check_mounts(self.root)
            if before != self._signature(final_root, scan):
                scan.issues.add(Issue.CHANGED)
