"""Local SQLite inventory and incremental reconciliation of finalized recordings."""

from contextlib import closing, contextmanager
from dataclasses import dataclass, replace
from enum import Enum
import math
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import sqlite3
import stat
import subprocess

from recording import (
    PACKET_PROBE_ARGS, PROBE_TIMEOUT, REPO_ROOT, PublishedRecording, StructuralEvidence,
    duration_microseconds, file_snapshot, is_link, structural_duration,
)
from recording_metadata import (
    Confidence, RecordingSession, RecordingTime, SegmentMetadata, TimingIssue,
    TimingSource, parse_manifest_row, recover_manifest_rows,
)


SCHEMA_VERSION = 2
APPLICATION_ID = 0x4C41564E
CAMERAS = ("LAVN-Camera-01", "LAVN-Camera-02")
INDEX_ALLOWANCE = 96 * 1024**2
MIN_FREE_BYTES = 64 * 1024**2
MANIFEST_LIMIT = 4 * 1024**2
MEDIA_TOLERANCE_US = 10_000
CAMERA_NAME = re.compile(r"[A-Za-z0-9_-]+")
FINALIZED_NAME = re.compile(r"(.+)-segment-([0-9]{6,18})\.mp4")
UNKNOWN_TIME = RecordingTime(Confidence.UNKNOWN, TimingSource.UNAVAILABLE, issue=TimingIssue.INSUFFICIENT)

TIMING_ISSUES = ", ".join(f"'{issue.value}'" for issue in TimingIssue)
SCHEMA = f"""
CREATE TABLE recordings (
    camera_id TEXT NOT NULL,
    session_id TEXT NOT NULL,
    segment_seq INTEGER NOT NULL CHECK(typeof(segment_seq) = 'integer' AND segment_seq BETWEEN 0 AND 999999999999999999),
    relative_path TEXT NOT NULL UNIQUE,
    media_start_us INTEGER,
    media_end_us INTEGER,
    media_duration_us INTEGER CHECK(media_duration_us IS NULL OR
                                     (typeof(media_duration_us) = 'integer' AND media_duration_us > 0)),
    capture_start_utc_us INTEGER,
    capture_end_utc_us INTEGER,
    timestamp_confidence TEXT NOT NULL,
    timestamp_source TEXT NOT NULL,
    timestamp_issue TEXT CHECK(timestamp_issue IS NULL OR timestamp_issue IN ({TIMING_ISSUES})),
    timestamp_provisional INTEGER NOT NULL CHECK(timestamp_provisional IN (0, 1)),
    published_utc_us INTEGER CHECK(published_utc_us IS NULL OR typeof(published_utc_us) = 'integer'),
    codec TEXT,
    size_bytes INTEGER CHECK(size_bytes IS NULL OR (typeof(size_bytes) = 'integer' AND size_bytes >= 0)),
    validation_state TEXT NOT NULL CHECK(validation_state IN ('valid', 'missing', 'invalid', 'unverified')),
    file_snapshot TEXT,
    PRIMARY KEY(camera_id, session_id, segment_seq),
    CHECK((media_start_us IS NULL AND media_end_us IS NULL) OR
          (typeof(media_start_us) = 'integer' AND typeof(media_end_us) = 'integer' AND
           media_start_us >= 0 AND media_end_us > media_start_us)),
    CHECK((timestamp_confidence = 'unknown' AND timestamp_source = 'unavailable' AND
           timestamp_issue IS NOT NULL AND capture_start_utc_us IS NULL AND capture_end_utc_us IS NULL) OR
          (((timestamp_confidence = 'legacy_estimated' AND timestamp_source = 'session_creation') OR
            (timestamp_confidence = 'server_estimated' AND
             timestamp_source IN ('paced_progress', 'provisional_progress', 'reconciled_progress'))) AND
           timestamp_issue IS NULL AND typeof(capture_start_utc_us) = 'integer' AND
           typeof(capture_end_utc_us) = 'integer' AND capture_end_utc_us > capture_start_utc_us)),
    CHECK(timestamp_provisional = (timestamp_source = 'provisional_progress')),
    CHECK(validation_state != 'valid' OR
          (codec IS NOT NULL AND codec = 'h264' AND media_duration_us IS NOT NULL AND
           size_bytes IS NOT NULL AND size_bytes > 0))
)
"""
COLUMNS = (
    "camera_id", "session_id", "segment_seq", "relative_path", "media_start_us", "media_end_us",
    "media_duration_us", "capture_start_utc_us", "capture_end_utc_us", "timestamp_confidence",
    "timestamp_source", "timestamp_issue", "timestamp_provisional", "published_utc_us", "codec",
    "size_bytes", "validation_state",
)
KEY_WHERE = "camera_id = ? AND session_id = ? AND segment_seq = ?"
UPSERT = (
    f"INSERT INTO recordings ({', '.join(COLUMNS)}) VALUES ({', '.join('?' for _ in COLUMNS)}) "
    "ON CONFLICT(camera_id, session_id, segment_seq) DO UPDATE SET "
    + ", ".join(f"{column} = excluded.{column}" for column in COLUMNS[4:])
)


class UnsafeRecordingPath(ValueError):
    """The supplied path does not belong to the trusted local archive."""


class RecordingConflict(ValueError):
    """A segment identity conflicts with previously observed archive facts."""


class IndexSchemaError(RuntimeError):
    """A foreign database or a schema requiring an explicit migration."""


class IndexUnavailable(OSError):
    """The expected archive volume or index storage is unavailable."""


class ReconciliationBusy(IndexUnavailable):
    """Another offline or live indexer is scanning this archive."""


class RecordingChanged(IndexUnavailable):
    """A candidate was replaced while it was being inspected."""


class ValidationState(str, Enum):
    """VALID records passed structural packet-table checks."""
    VALID = "valid"
    MISSING = "missing"
    INVALID = "invalid"
    UNVERIFIED = "unverified"


@dataclass(frozen=True)
class SegmentId:
    camera_id: str
    session_id: str
    segment_seq: int

    def __post_init__(self):
        RecordingSession(self.camera_id, self.session_id)
        if type(self.segment_seq) is not int or not 0 <= self.segment_seq < 10**18:
            raise ValueError("invalid segment sequence")

    @property
    def relative_path(self) -> str:
        return f"{self.camera_id}/finalized/{self.session_id}-segment-{self.segment_seq:06d}.mp4"

    def key(self):
        return self.camera_id, self.session_id, self.segment_seq


@dataclass(frozen=True)
class FileInfo:
    relative_path: str
    codec: str | None = None
    size_bytes: int | None = None
    published_utc_us: int | None = None

    def __post_init__(self):
        if not isinstance(self.relative_path, str) or self.codec not in (None, "h264"):
            raise ValueError("invalid recording file metadata")
        if self.size_bytes is not None and (type(self.size_bytes) is not int or self.size_bytes < 0):
            raise ValueError("invalid file size")
        if self.published_utc_us is not None and type(self.published_utc_us) is not int:
            raise ValueError("invalid publication time")


@dataclass(frozen=True)
class RecordingRecord:
    segment_id: SegmentId
    file: FileInfo
    media_start_us: int | None
    media_end_us: int | None
    media_duration_us: int | None
    timing: RecordingTime
    validation_state: ValidationState


@dataclass(frozen=True)
class ReconciliationReport:
    scanned_cameras: tuple[str, ...]
    unavailable_cameras: tuple[str, ...]
    valid: int
    invalid: int
    unverified: int
    missing: int
    conflicts: int


def _from_row(row: sqlite3.Row | None) -> RecordingRecord | None:
    if row is None:
        return None
    identity = SegmentId(row["camera_id"], row["session_id"], row["segment_seq"])
    if row["relative_path"] != identity.relative_path:
        raise RecordingConflict("stored path disagrees with segment identity")
    return RecordingRecord(
        identity, FileInfo(row["relative_path"], row["codec"], row["size_bytes"], row["published_utc_us"]),
        row["media_start_us"], row["media_end_us"], row["media_duration_us"],
        RecordingTime(Confidence(row["timestamp_confidence"]), TimingSource(row["timestamp_source"]),
                      row["capture_start_utc_us"], row["capture_end_utc_us"],
                      TimingIssue(row["timestamp_issue"]) if row["timestamp_issue"] else None),
        ValidationState(row["validation_state"]),
    )


def _upsert(connection, record):
    timing, file = record.timing, record.file
    connection.execute(UPSERT, (
        *record.segment_id.key(), file.relative_path, record.media_start_us, record.media_end_us,
        record.media_duration_us, timing.start_utc_us, timing.end_utc_us, timing.confidence.value,
        timing.provenance.value, timing.issue.value if timing.issue else None, timing.provisional,
        file.published_utc_us, file.codec, file.size_bytes, record.validation_state.value,
    ))


def _file_identity(info):
    return info.st_dev, info.st_ino


def _snapshot_key(snapshot):
    return ":".join(map(str, snapshot))


def _supported_offsets(row, duration):
    if row and (row.media_end_us < 2**63
                and abs(row.media_end_us - row.media_start_us - duration) <= MEDIA_TOLERANCE_US):
        return row.media_start_us, row.media_end_us
    return None, None


def _check_integer_range(*values):
    if any(value is not None and not -(2**63) <= value < 2**63 for value in values):
        raise ValueError("recording metadata exceeds SQLite integer range")


class RecordingIndex:
    """One local database, with a fresh connection per operation and no background work."""

    def __init__(self, root: Path, *, camera_ids=CAMERAS, ffprobe="ffprobe", timeout_s=0.25,
                 metadata_allowance_bytes=INDEX_ALLOWANCE, min_free_bytes=MIN_FREE_BYTES):
        root = Path(root)
        if (not root.is_absolute() or root.drive.startswith("\\\\")
                or root.is_relative_to(REPO_ROOT) or REPO_ROOT.is_relative_to(root)):
            raise UnsafeRecordingPath("recording root must be a canonical local directory outside Git")
        self.root = root
        try:
            if root.resolve(strict=True) != root or any(is_link(part.lstat()) for part in root.parents):
                raise UnsafeRecordingPath("linked or noncanonical recording root")
            self._root_identity = _file_identity(self._directory(root))
        except OSError:
            raise IndexUnavailable("recording root unavailable") from None
        self.camera_ids = tuple(camera_ids)
        if (not self.camera_ids or any(not isinstance(name, str) or not CAMERA_NAME.fullmatch(name)
                                       or PureWindowsPath(name).is_reserved()
                                       for name in self.camera_ids)
                or len({name.casefold() for name in self.camera_ids}) != len(self.camera_ids)):
            raise ValueError("invalid or duplicate camera directories")
        if (type(metadata_allowance_bytes) is not int or metadata_allowance_bytes < 64 * 1024
                or type(min_free_bytes) is not int or min_free_bytes < 0
                or not math.isfinite(timeout_s) or timeout_s < 0):
            raise ValueError("invalid index storage or timeout policy")
        self.ffprobe = ffprobe
        self.timeout_s = timeout_s
        self.metadata_allowance_bytes = metadata_allowance_bytes
        self.min_free_bytes = min_free_bytes

        self._check_root()
        self.directory = root / ".index"
        self.directory.mkdir(mode=0o700, exist_ok=True)
        self._index_identity = _file_identity(self._directory(self.directory))
        self.database_path = self.directory / "recordings.sqlite3"
        with self._connection(write=True, initialize=True) as connection:
            if self._schema_identity(connection) == (0, 0) and not connection.execute(
                "SELECT 1 FROM sqlite_schema LIMIT 1"
            ).fetchone():
                connection.execute(SCHEMA)
                connection.execute(f"PRAGMA application_id = {APPLICATION_ID}")
                connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            elif self._schema_identity(connection) == (1, APPLICATION_ID):
                connection.execute("ALTER TABLE recordings ADD COLUMN file_snapshot TEXT")
                connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            else:
                self._check_schema(connection)
        self._database_identity = _file_identity(self._safe_file(".index/recordings.sqlite3")[1])

    @staticmethod
    def _schema_identity(connection):
        return tuple(connection.execute(f"PRAGMA {name}").fetchone()[0]
                     for name in ("user_version", "application_id"))

    def _check_schema(self, connection):
        if self._schema_identity(connection) != (SCHEMA_VERSION, APPLICATION_ID):
            raise IndexSchemaError("unsupported recording index schema; explicit migration required")

    def _directory(self, path):
        info = path.lstat()
        if is_link(info) or not stat.S_ISDIR(info.st_mode):
            raise UnsafeRecordingPath("linked or non-directory archive component")
        if path != self.root and info.st_dev != self._root_identity[0]:
            raise UnsafeRecordingPath("nested archive volume")
        return info

    def _check_root(self):
        try:
            present = _file_identity(self._directory(self.root))
            linked_ancestor = any(is_link(part.lstat()) for part in self.root.parents)
        except (OSError, UnsafeRecordingPath):
            raise IndexUnavailable("recording root unavailable") from None
        if present != self._root_identity or linked_ancestor:
            raise IndexUnavailable("recording root replaced")

    def _safe_file(self, relative_path):
        self._check_root()
        parts = relative_path.split("/")
        if any(part in ("", ".", "..") or "\\" in part or ":" in part for part in parts):
            raise UnsafeRecordingPath("unsafe root-relative path")
        base = self.root
        for component in parts[:-1]:
            base /= component
            self._directory(base)
        path = base / parts[-1]
        info = path.lstat()
        if (is_link(info) or not stat.S_ISREG(info.st_mode) or info.st_dev != self._root_identity[0]
                or info.st_nlink != 1):
            raise UnsafeRecordingPath("unsafe archive file")
        return path, info

    def _check_index_location(self, *, initialize):
        self._check_root()
        if _file_identity(self._directory(self.directory)) != self._index_identity:
            raise IndexUnavailable("index directory replaced")
        for suffix in ("", "-journal", "-wal", "-shm"):
            try:
                _, info = self._safe_file(f".index/{self.database_path.name}{suffix}")
            except FileNotFoundError:
                if suffix == "" and not initialize:
                    raise IndexUnavailable("recording index database unavailable") from None
                continue
            if suffix == "" and not initialize and _file_identity(info) != self._database_identity:
                raise IndexUnavailable("recording index database replaced")
            if suffix in ("-wal", "-shm"):
                raise IndexSchemaError("recording index requires rollback journaling")

    @contextmanager
    def _connection(self, *, write=False, initialize=False):
        self._check_index_location(initialize=initialize)
        if write and shutil.disk_usage(self.root).free <= self.min_free_bytes + self.metadata_allowance_bytes:
            raise IndexUnavailable("insufficient free space for index writes")
        uri = f"{self.database_path.as_uri()}?mode={'rwc' if initialize else 'rw'}"
        with closing(sqlite3.connect(uri, uri=True, timeout=self.timeout_s, isolation_level=None)) as connection:
            connection.row_factory = sqlite3.Row
            if write:
                if connection.execute("PRAGMA journal_mode").fetchone()[0] != "delete":
                    raise IndexSchemaError("recording index requires DELETE journal mode")
                page_size = connection.execute("PRAGMA page_size").fetchone()[0]
                maximum = self.metadata_allowance_bytes // (3 * page_size)
                if connection.execute(f"PRAGMA max_page_count = {maximum}").fetchone()[0] > maximum:
                    raise IndexUnavailable("recording index exceeds its page allowance")
                connection.execute("PRAGMA synchronous = FULL")
                connection.execute("BEGIN IMMEDIATE")
            else:
                connection.execute("PRAGMA query_only = ON")
            with connection:
                if not initialize:
                    self._check_schema(connection)
                yield connection
                self._check_index_location(initialize=initialize)

    def _check_camera(self, camera_id):
        if camera_id not in self.camera_ids:
            raise ValueError("unknown recording camera")

    @staticmethod
    def _get(connection, identity):
        return _from_row(RecordingIndex._get_row(connection, identity))

    @staticmethod
    def _get_row(connection, identity):
        return connection.execute(f"SELECT * FROM recordings WHERE {KEY_WHERE}", identity.key()).fetchone()

    def get_recording(self, camera_id, session_id, segment_seq) -> RecordingRecord | None:
        self._check_camera(camera_id)
        with self._connection() as connection:
            return self._get(connection, SegmentId(camera_id, session_id, segment_seq))

    def list_recordings(self, camera_id=None, session_id=None) -> list[RecordingRecord]:
        filters, values = [], []
        if camera_id is not None:
            self._check_camera(camera_id)
            filters.append("camera_id = ?")
            values.append(camera_id)
        if session_id is not None:
            RecordingSession(self.camera_ids[0], session_id)
            filters.append("session_id = ?")
            values.append(session_id)
        where = f" WHERE {' AND '.join(filters)}" if filters else ""
        with self._connection() as connection:
            rows = connection.execute(
                f"SELECT * FROM recordings{where} ORDER BY camera_id, session_id, segment_seq", values,
            )
            return [_from_row(row) for row in rows]

    def _probe(self, path, size) -> tuple[ValidationState, int | None]:
        """Check the same H.264 packet invariants as the recorder, with local input only."""
        try:
            with path.open("rb") as stream:
                stream.read(1)
            result = subprocess.run(
                [self.ffprobe, "-v", "error", "-protocol_whitelist", "file", "-f", "mov",
                 "-enable_drefs", "0", *PACKET_PROBE_ARGS, str(path)],
                capture_output=True, timeout=PROBE_TIMEOUT,
            )
        except (OSError, subprocess.TimeoutExpired):
            return ValidationState.UNVERIFIED, None
        duration = structural_duration(result, size)
        if duration is not None and (microseconds := duration_microseconds(duration)) is not None:
            return ValidationState.VALID, microseconds
        return ValidationState.INVALID, None

    def _verify_snapshot(self, relative_path, expected):
        if file_snapshot(self._safe_file(relative_path)[1]) != expected:
            raise RecordingChanged("recording changed during inspection")

    @staticmethod
    def _merge(previous, candidate):
        if previous is None:
            return candidate
        fields = ("media_start_us", "media_end_us", "media_duration_us")
        original = tuple(getattr(previous, field) for field in fields)
        observed = tuple(getattr(candidate, field) for field in fields)
        old_file, new_file = previous.file, candidate.file
        if previous.validation_state is not ValidationState.VALID and old_file.codec is None:
            old_file = replace(old_file, size_bytes=None)
        old_facts = (*original, old_file.codec, old_file.size_bytes, old_file.published_utc_us)
        new_facts = (*observed, new_file.codec, new_file.size_bytes, new_file.published_utc_us)
        if any(old is not None and new is not None and old != new for old, new in zip(old_facts, new_facts)):
            raise RecordingConflict("recording facts conflict with an existing segment")
        merged = [old if old is not None else new for old, new in zip(old_facts, new_facts)]
        return replace(previous, file=FileInfo(candidate.file.relative_path, *merged[3:]),
                       media_start_us=merged[0], media_end_us=merged[1], media_duration_us=merged[2],
                       validation_state=ValidationState.VALID)

    def register_recording(self, metadata: SegmentMetadata, file_info: FileInfo) -> RecordingRecord:
        """Validate a finalized file and insert inventory. Use the timing API to revise an existing row."""
        if not isinstance(metadata, SegmentMetadata) or not isinstance(file_info, FileInfo):
            raise ValueError("invalid recording registration")
        segment = metadata.segment
        _check_integer_range(segment.media_start_us, segment.media_end_us, metadata.media_duration_us,
                             metadata.recording_time.start_utc_us, metadata.recording_time.end_utc_us,
                             file_info.published_utc_us, file_info.size_bytes)
        identity = SegmentId(segment.session.camera_id, segment.session.session_id, segment.sequence)
        self._check_camera(identity.camera_id)
        if file_info.relative_path != identity.relative_path:
            raise UnsafeRecordingPath("recording path does not match its finalized segment identity")
        path, info = self._safe_file(identity.relative_path)
        expected = file_snapshot(info)
        state, duration = self._probe(path, info.st_size)
        self._verify_snapshot(identity.relative_path, expected)
        if state is not ValidationState.VALID:
            raise ValueError("recording did not pass structural validation")
        if duration != metadata.media_duration_us or file_info.size_bytes not in (None, info.st_size):
            raise RecordingConflict("file contents disagree with registration metadata")
        candidate = RecordingRecord(
            identity, replace(file_info, codec="h264", size_bytes=info.st_size),
            segment.media_start_us, segment.media_end_us, duration, metadata.recording_time, state,
        )
        return self._save_candidate(candidate, expected, reconcile=False)

    def register_publication(self, publication: PublishedRecording) -> RecordingRecord:
        """Register evidence from this recorder's post-rename notification, without probing."""
        if not isinstance(publication, PublishedRecording):
            raise ValueError("expected a recorder publication")
        identity = SegmentId(publication.camera_id, publication.session_id, publication.segment_seq)
        self._check_camera(identity.camera_id)
        if publication.relative_path != identity.relative_path:
            raise UnsafeRecordingPath("publication path disagrees with segment identity")
        evidence = publication.evidence
        if (not isinstance(evidence, StructuralEvidence) or type(evidence.duration_us) is not int
                or not 0 < evidence.duration_us < 2**63 or not isinstance(evidence.snapshot, tuple)
                or len(evidence.snapshot) != 5 or any(type(value) is not int for value in evidence.snapshot)
                or evidence.snapshot[2] <= 0 or type(publication.published_utc_us) is not int):
            raise ValueError("publication lacks trusted structural evidence")
        _check_integer_range(publication.published_utc_us, evidence.snapshot[2])
        self._verify_snapshot(identity.relative_path, evidence.snapshot)
        try:
            row = parse_manifest_row(RecordingSession(identity.camera_id, identity.session_id),
                                     publication.manifest_line)
        except (AttributeError, ValueError):
            row = None
        start, end = _supported_offsets(
            row if row and row.sequence == identity.segment_seq else None, evidence.duration_us,
        )
        candidate = RecordingRecord(
            identity, FileInfo(identity.relative_path, "h264", evidence.snapshot[2], publication.published_utc_us),
            start, end, evidence.duration_us, UNKNOWN_TIME, ValidationState.VALID,
        )
        return self._save_candidate(candidate, evidence.snapshot, reconcile=False)

    def update_recording_timing(self, segment_id: SegmentId, timing: RecordingTime) -> RecordingRecord:
        if not isinstance(segment_id, SegmentId) or not isinstance(timing, RecordingTime):
            raise ValueError("invalid recording timing update")
        _check_integer_range(timing.start_utc_us, timing.end_utc_us)
        self._check_camera(segment_id.camera_id)
        with self._connection(write=True) as connection:
            previous = self._get(connection, segment_id)
            if previous is None:
                raise KeyError("recording is not indexed")
            updated = replace(previous, timing=timing)
            _upsert(connection, updated)
            return updated

    def _save_candidate(self, candidate, expected, *, reconcile):
        with self._connection(write=True) as connection:
            row = self._get_row(connection, candidate.segment_id)
            previous = _from_row(row)
            if expected is None and previous is None:
                # Report an unsafe or inaccessible directory entry without creating a row for it.
                return candidate, False
            baseline = row["file_snapshot"] if row is not None else None
            observed = _snapshot_key(expected) if expected is not None else None
            # A ctime-only change can be a metadata operation. Identity, size,
            # and mtime must still agree to carry forward the original timing.
            conflict = (baseline is not None and observed is not None
                        and baseline.rsplit(":", 1)[0] != observed.rsplit(":", 1)[0])
            unanchored = (baseline is None and observed is not None
                          and previous is not None and previous.file.codec is not None)
            key = baseline
            if conflict or unanchored:
                if reconcile:
                    # A retained CSV describes the original recording, even
                    # when its duration happens to match the replacement.
                    record = replace(candidate, media_start_us=None, media_end_us=None)
                elif conflict:
                    raise RecordingConflict("file snapshot conflicts with the indexed recording")
                else:
                    record = candidate
                key = observed
            elif candidate.validation_state is ValidationState.VALID:
                if reconcile and baseline is not None:
                    # Historical CSV offsets can be attached on first discovery.
                    # A known path may already have had its association reset.
                    candidate = replace(candidate, media_start_us=None, media_end_us=None)
                try:
                    record = self._merge(previous, candidate)
                except RecordingConflict:
                    if not reconcile:
                        raise
                    record = replace(previous, validation_state=ValidationState.INVALID)
                    conflict = True
                else:
                    key = observed
            else:
                record = replace(previous, validation_state=candidate.validation_state) if previous else candidate
            if record != previous:
                _upsert(connection, record)
            if expected is not None:
                self._verify_snapshot(candidate.file.relative_path, expected)
            connection.execute(f"UPDATE recordings SET file_snapshot = ? WHERE {KEY_WHERE} AND file_snapshot IS NOT ?",
                               (key, *record.segment_id.key(), key))
            return (record, conflict) if reconcile else record

    def _manifest(self, identity, cache):
        key = identity.camera_id, identity.session_id
        if key not in cache:
            session = RecordingSession(*key)
            relative = f"{identity.camera_id}/.staging/{identity.session_id}/completed.csv"
            try:
                path, info = self._safe_file(relative)
                if info.st_size > MANIFEST_LIMIT:
                    raise ValueError("manifest exceeds inspection limit")
                with path.open("r", encoding="ascii", errors="replace", newline="\n") as stream:
                    contents = stream.read(MANIFEST_LIMIT + 1)
                if len(contents) > MANIFEST_LIMIT:
                    raise ValueError("manifest exceeds inspection limit")
                self._verify_snapshot(relative, file_snapshot(info))
            except (OSError, ValueError):
                contents = None
            cache.clear()
            cache[key] = recover_manifest_rows(session, contents)
        return cache[key].rows.get(identity.segment_seq)

    def _candidate(self, identity, manifest_cache, *, skip_unchanged):
        try:
            path, info = self._safe_file(identity.relative_path)
        except (OSError, UnsafeRecordingPath):
            self._check_root()
            return RecordingRecord(identity, FileInfo(identity.relative_path), None, None, None,
                                   UNKNOWN_TIME, ValidationState.UNVERIFIED), None
        expected = file_snapshot(info)
        if skip_unchanged:
            with self._connection() as connection:
                if connection.execute(
                    f"SELECT 1 FROM recordings WHERE {KEY_WHERE} AND validation_state = 'valid' AND file_snapshot = ?",
                    (*identity.key(), _snapshot_key(expected)),
                ).fetchone():
                    return None, expected
        state, duration = self._probe(path, info.st_size)
        row = self._manifest(identity, manifest_cache) if state is ValidationState.VALID and duration is not None else None
        start, end = _supported_offsets(row, duration)
        return RecordingRecord(
            identity, FileInfo(identity.relative_path, "h264" if duration is not None else None, info.st_size),
            start, end, duration, UNKNOWN_TIME, state,
        ), expected

    def _mark_missing(self, previous, directory, directory_identity):
        with self._connection(write=True) as connection:
            if self._get(connection, previous.segment_id) != previous:
                return False
            try:
                self._safe_file(previous.file.relative_path)
            except FileNotFoundError:
                self._check_scan_directory(directory, directory_identity)
            except (OSError, UnsafeRecordingPath):
                self._check_root()
                return False
            else:
                return False
            _upsert(connection, replace(previous, validation_state=ValidationState.MISSING))
            return True

    def _check_scan_directory(self, directory, expected):
        self._check_root()
        try:
            self._directory(directory.parent)
            if _file_identity(self._directory(directory)) == expected:
                return
        except (OSError, UnsafeRecordingPath):
            pass
        raise IndexUnavailable("finalized directory changed during scan")

    def reconcile(self) -> ReconciliationReport:
        """Reinspect finalized files only. Each row commits independently for restartability."""
        steps = self.reconciliation_steps()
        while True:
            try:
                next(steps)
            except StopIteration as finished:
                return finished.value

    def reconciliation_steps(self, *, page_size=32, skip_unchanged=False):
        """Yield after each directory entry or catalog row. Close to abandon the scan."""
        if type(page_size) is not int or page_size < 1:
            raise ValueError("reconciliation page size must be positive")
        with self._reconciliation_lock():
            return (yield from self._scan(page_size, skip_unchanged))

    @contextmanager
    def _reconciliation_lock(self):
        self._check_index_location(initialize=False)
        path = self.directory / "reconcile.lock"
        try:
            self._safe_file(".index/reconcile.lock")
        except FileNotFoundError:
            pass
        fd = os.open(path, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
        try:
            _, info = self._safe_file(".index/reconcile.lock")
            if _file_identity(info) != _file_identity(os.fstat(fd)):
                raise IndexUnavailable("reconciliation lock replaced")
            try:
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise ReconciliationBusy("archive reconciliation already running") from None
            yield
        finally:
            os.close(fd)

    def _scan(self, page_size, skip_unchanged):
        scanned, unavailable = [], []
        counts = {state: 0 for state in ValidationState}
        conflicts = 0
        manifest_cache = {}
        for camera in self.camera_ids:
            directory = self.root / camera / "finalized"
            try:
                self._directory(directory.parent)
                directory_identity = _file_identity(self._directory(directory))
                entries = os.scandir(directory)
            except (OSError, UnsafeRecordingPath):
                self._check_root()
                unavailable.append(camera)
                yield
                continue
            with entries:
                for entry in entries:
                    self._check_scan_directory(directory, directory_identity)
                    identity = self._filename_identity(camera, entry.name)
                    if identity is not None:
                        try:
                            candidate, expected = self._candidate(identity, manifest_cache,
                                                                  skip_unchanged=skip_unchanged)
                            self._check_scan_directory(directory, directory_identity)
                            if candidate is None:
                                self._verify_snapshot(identity.relative_path, expected)
                                counts[ValidationState.VALID] += 1
                            else:
                                record, collision = self._save_candidate(candidate, expected, reconcile=True)
                                counts[record.validation_state] += 1
                                conflicts += int(collision)
                        except (FileNotFoundError, UnsafeRecordingPath, RecordingChanged):
                            self._check_root()
                            counts[ValidationState.UNVERIFIED] += 1
                    yield
            self._check_scan_directory(directory, directory_identity)
            scanned.append(camera)
            # Missing checks begin only after this camera's enumeration completed.
            # Keyset pagination keeps archive size out of the live worker's memory budget.
            cursor = ("", -1)
            while True:
                with self._connection() as connection:
                    page = connection.execute(
                        "SELECT * FROM recordings WHERE camera_id = ? AND (session_id, segment_seq) > (?, ?) "
                        "ORDER BY session_id, segment_seq LIMIT ?", (camera, *cursor, page_size),
                    ).fetchall()
                if not page:
                    break
                for row in page:
                    previous = _from_row(row)
                    cursor = previous.segment_id.session_id, previous.segment_id.segment_seq
                    if previous.validation_state is not ValidationState.MISSING:
                        try:
                            self._safe_file(previous.file.relative_path)
                        except FileNotFoundError:
                            counts[ValidationState.MISSING] += self._mark_missing(
                                previous, directory, directory_identity,
                            )
                        except UnsafeRecordingPath:
                            pass
                    yield
        self._check_root()
        return ReconciliationReport(tuple(scanned), tuple(unavailable), counts[ValidationState.VALID],
                                    counts[ValidationState.INVALID], counts[ValidationState.UNVERIFIED],
                                    counts[ValidationState.MISSING], conflicts)

    @staticmethod
    def _filename_identity(camera, name):
        match = FINALIZED_NAME.fullmatch(name)
        if match is None:
            return None
        try:
            identity = SegmentId(camera, match[1], int(match[2]))
        except ValueError:
            return None
        return identity if identity.relative_path == f"{camera}/finalized/{name}" else None
