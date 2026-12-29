"""Authorized access to a selected finalized recording and local seek planning."""

from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
import errno
from enum import Enum
import logging
import os
import stat
from threading import BoundedSemaphore, Lock
from typing import BinaryIO, Callable, Literal
import weakref

from recording import file_snapshot, is_link
from recording_catalog import (
    CatalogBusy, CatalogError, CatalogIncompatible, CatalogReplaced, CatalogUnavailable,
    InvalidArgument, MediaInterval, QueryBudgetExceeded, RecordingCatalog,
)
from recording_index import SegmentId, ValidationState
from recording_metadata import RecordingTime


MAX_OPEN_RECORDINGS = 2
_MAX_POSITION = 2**63 - 1
_VERIFIED_MEDIA = object()
_log = logging.getLogger(__name__)


class MediaAccessError(Exception):
    """Base class for media-access failures."""


class MediaAuthorizationDenied(MediaAccessError):
    """Recording access denied."""


class MediaAuthorizationUnavailable(MediaAccessError):
    """No trusted recording authorization decision is available."""


class InvalidMediaIdentity(MediaAccessError):
    """Invalid recording identity."""


class RecordingNotIndexed(MediaAccessError):
    """The recording is absent from the index."""


class MediaCatalogBusy(MediaAccessError):
    """The recording catalog is busy."""


class MediaCatalogUnavailable(MediaAccessError):
    """The recording catalog is unavailable."""


class MediaCatalogReplaced(MediaAccessError):
    """The recording catalog or its archive was replaced."""


class MediaCatalogIncompatible(MediaAccessError):
    """The recording catalog data or schema is incompatible."""


class MediaCatalogTimeout(MediaAccessError):
    """The recording catalog exceeded its query budget."""


class RecordingMissing(MediaAccessError):
    """The finalized recording is missing."""


class RecordingInvalid(MediaAccessError):
    """The recording is marked structurally invalid."""


class RecordingUnverified(MediaAccessError):
    """The recording has no successful structural validation."""


class RecordingProvenanceUnavailable(MediaAccessError):
    """The recording lacks sufficient file snapshot evidence."""


class RecordingChanged(MediaAccessError):
    """The recording no longer matches its indexed or open-time file snapshot."""


class UnsafeMediaLocation(MediaAccessError):
    """The recording location does not satisfy archive safety checks."""


class MediaOpenUnavailable(MediaAccessError):
    """The recording file could not be accessed."""


class MediaResourceLimit(MediaAccessError):
    """The service has reached its simultaneous media handle limit."""


class MediaDeletionReserved(MediaAccessError):
    """Maintenance has reserved this recording."""


class MediaHandleClosed(MediaAccessError):
    """The recording handle is closed."""


class MediaHandleBusy(MediaAccessError):
    """The recording handle is already borrowed."""


class MediaInternalError(MediaAccessError):
    """An internal media access operation failed."""


class SeekPlanningError(Exception):
    """Base class for invalid or unavailable seek plans."""


class InvalidSeekRequest(SeekPlanningError):
    """Invalid seek request or time domain."""


class SeekSelectionRequired(SeekPlanningError):
    """Select exactly one recording before planning a seek."""


class SeekOffsetsUnknown(SeekPlanningError):
    """The selected recording has no supported session-relative interval."""


class SeekOutOfRange(SeekPlanningError):
    """The requested position is outside the selected half-open interval."""


class SeekPositionUnrepresentable(SeekPlanningError):
    """The session position exceeds the independently supported file duration."""


class SeekMediaUnavailable(SeekPlanningError):
    """The selected descriptor lacks valid media evidence."""


class AuthorizationDecision(Enum):
    ALLOW = "allow"
    DENY = "deny"


AuthorizationPolicy = Callable[[object, SegmentId, Literal["read_recording"]], AuthorizationDecision]


@dataclass(frozen=True)
class MediaDescriptor:
    identity: SegmentId
    media: MediaInterval | None
    duration_us: int
    validation: ValidationState
    capture: RecordingTime
    published_utc_us: int | None


def _close_and_release(stream, release):
    try:
        stream.close()
    finally:
        release()


class OpenedRecording:
    """Own a specific read-only handle. Use a context manager or call close."""

    def __init__(self, descriptor: MediaDescriptor, stream: BinaryIO, release: Callable[[], None],
                 snapshot: tuple[int, ...], *, _verified: object):
        if _verified is not _VERIFIED_MEDIA:
            raise MediaOpenUnavailable("a managed recording must come from the media access service")
        self._descriptor = descriptor
        self._stream = stream
        self._snapshot = snapshot
        self._borrow_lock = Lock()
        self._close = weakref.finalize(self, _close_and_release, stream, release)

    @property
    def descriptor(self) -> MediaDescriptor:
        if not self._close.alive:
            raise MediaHandleClosed(MediaHandleClosed.__doc__)
        return self._descriptor

    def _media_stream(self) -> BinaryIO:
        """Borrow the handle inside trusted local media code for this context only."""
        if not self._close.alive:
            raise MediaHandleClosed(MediaHandleClosed.__doc__)
        return self._stream

    def _check_open_snapshot(self):
        try:
            actual = _checked_file(os.fstat(self._stream.fileno()), self._snapshot[0])
        except UnsafeMediaLocation:
            raise RecordingChanged(RecordingChanged.__doc__) from None
        if actual != self._snapshot:
            raise RecordingChanged(RecordingChanged.__doc__)

    @contextmanager
    def _borrow_media(self):
        """Give one internal operation exclusive use of the stream cursor."""
        if not self._borrow_lock.acquire(blocking=False):
            raise MediaHandleBusy(MediaHandleBusy.__doc__)
        try:
            stream = self._media_stream()
            self._check_open_snapshot()
            position = stream.tell()
            try:
                stream.seek(0)
                yield stream, self._snapshot[2]
            finally:
                stream.seek(position)
                self._check_open_snapshot()
        finally:
            self._borrow_lock.release()

    def close(self) -> None:
        try:
            with self._borrow_lock:
                self._close()
        except OSError:
            raise MediaOpenUnavailable("recording handle cleanup failed") from None

    def __enter__(self) -> "OpenedRecording":
        if not self._close.alive:
            raise MediaHandleClosed(MediaHandleClosed.__doc__)
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()


class SeekDomain(str, Enum):
    SESSION_RELATIVE = "session_relative"
    SEGMENT_RELATIVE = "segment_relative"


@dataclass(frozen=True)
class SeekRequest:
    domain: SeekDomain
    position_us: int


@dataclass(frozen=True)
class SeekPlan:
    """A segment-local media offset. Packet PTS and keyframes are resolved later."""

    identity: SegmentId
    domain: SeekDomain
    requested_position_us: int
    local_position_us: int
    duration_us: int
    session_media: MediaInterval | None
    _descriptor: MediaDescriptor | None = field(default=None, repr=False, compare=False, kw_only=True)


def plan_seek(descriptor: MediaDescriptor, request: SeekRequest) -> SeekPlan:
    if not isinstance(descriptor, MediaDescriptor):
        raise SeekSelectionRequired(SeekSelectionRequired.__doc__)
    if (not isinstance(request, SeekRequest) or not isinstance(request.domain, SeekDomain)
            or type(request.position_us) is not int or not 0 <= request.position_us <= _MAX_POSITION):
        raise InvalidSeekRequest(InvalidSeekRequest.__doc__)
    duration = descriptor.duration_us
    if (descriptor.validation is not ValidationState.VALID or not isinstance(descriptor.identity, SegmentId)
            or type(duration) is not int or not 0 < duration <= _MAX_POSITION):
        raise SeekMediaUnavailable(SeekMediaUnavailable.__doc__)
    local = request.position_us
    media = descriptor.media
    if request.domain is SeekDomain.SESSION_RELATIVE:
        if media is None:
            raise SeekOffsetsUnknown(SeekOffsetsUnknown.__doc__)
        if (not isinstance(media, MediaInterval) or type(media.start_us) is not int or type(media.end_us) is not int
                or not 0 <= media.start_us < media.end_us <= _MAX_POSITION):
            raise SeekMediaUnavailable(SeekMediaUnavailable.__doc__)
        if not media.start_us <= local < media.end_us:
            raise SeekOutOfRange(SeekOutOfRange.__doc__)
        local -= media.start_us
        if local >= duration:
            raise SeekPositionUnrepresentable(SeekPositionUnrepresentable.__doc__)
    elif local >= duration:
        raise SeekOutOfRange(SeekOutOfRange.__doc__)
    return SeekPlan(descriptor.identity, request.domain, request.position_us, local, duration, media,
                    _descriptor=descriptor)


_CATALOG_ERRORS = {
    InvalidArgument: InvalidMediaIdentity,
    CatalogBusy: MediaCatalogBusy,
    CatalogUnavailable: MediaCatalogUnavailable,
    CatalogReplaced: MediaCatalogReplaced,
    CatalogIncompatible: MediaCatalogIncompatible,
    QueryBudgetExceeded: MediaCatalogTimeout,
}
_REJECTED_STATES = {
    ValidationState.MISSING: RecordingMissing,
    ValidationState.INVALID: RecordingInvalid,
    ValidationState.UNVERIFIED: RecordingUnverified,
}


def _snapshot(raw, indexed_size):
    if not isinstance(raw, str) or len(raw) > 256:
        raise RecordingProvenanceUnavailable(RecordingProvenanceUnavailable.__doc__)
    try:
        values = tuple(int(part) for part in raw.split(":"))
    except ValueError:
        raise RecordingProvenanceUnavailable(RecordingProvenanceUnavailable.__doc__) from None
    if (len(values) != 5 or raw != ":".join(map(str, values))
            or values[0] < 0 or values[1] <= 0 or values[2] <= 0 or values[2] != indexed_size):
        raise RecordingProvenanceUnavailable(RecordingProvenanceUnavailable.__doc__)
    return values


def _directory_chain(root, identity, indexed_root):
    camera = root / identity.camera_id
    directories = (*reversed(root.parents), root, camera, camera / "finalized")
    observed = []
    for path in directories:
        try:
            info = path.lstat()
        except (FileNotFoundError, NotADirectoryError):
            raise UnsafeMediaLocation("recording directory is missing or unsafe") from None
        if (is_link(info) or not stat.S_ISDIR(info.st_mode)
                or (path.is_relative_to(root) and info.st_dev != indexed_root[0])):
            raise UnsafeMediaLocation(UnsafeMediaLocation.__doc__)
        key = info.st_dev, info.st_ino
        if path == root and key != indexed_root:
            raise MediaCatalogReplaced(MediaCatalogReplaced.__doc__)
        observed.append((path, key))
    return observed


def _checked_file(info, volume):
    if is_link(info) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_dev != volume:
        raise UnsafeMediaLocation(UnsafeMediaLocation.__doc__)
    return file_snapshot(info)


def _open_anchored(directories, name, held):
    if os.name == "nt":
        from _recording_media_windows import (
            UnsafeWindowsPath, checked_identity, close_handle, open_child, open_drive, to_read_fd,
        )

        parent = None
        try:
            for path, expected in directories:
                try:
                    handle = open_drive(path.anchor) if parent is None else open_child(parent, path.name, directory=True)
                except (FileNotFoundError, NotADirectoryError):
                    raise UnsafeMediaLocation("recording directory changed during opening") from None
                held.callback(close_handle, handle)
                if checked_identity(handle, directory=True) != expected:
                    raise UnsafeMediaLocation("recording directory changed during opening")
                parent = handle
            leaf = open_child(parent, name, directory=False)
            try:
                checked_identity(leaf, directory=False)
                return to_read_fd(leaf)
            except BaseException:
                close_handle(leaf)
                raise
        except UnsafeWindowsPath:
            raise UnsafeMediaLocation(UnsafeMediaLocation.__doc__) from None

    if os.open not in os.supports_dir_fd or not all(
        hasattr(os, flag) for flag in ("O_DIRECTORY", "O_NOFOLLOW", "O_NONBLOCK")
    ):
        raise UnsafeMediaLocation("platform lacks safe relative media opening")
    parent = None
    for path, expected in directories:
        try:
            descriptor = os.open(path.anchor if parent is None else path.name,
                                 os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
        except (FileNotFoundError, NotADirectoryError):
            raise UnsafeMediaLocation("recording directory changed during opening") from None
        held.callback(os.close, descriptor)
        info = os.fstat(descriptor)
        if not stat.S_ISDIR(info.st_mode) or (info.st_dev, info.st_ino) != expected:
            raise UnsafeMediaLocation("recording directory changed during opening")
        parent = descriptor
    return os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)


class _ArchiveReaders:
    def __init__(self):
        self.lock = Lock()
        self.readers = {}
        self.reserved = None

    def admit(self, identity):
        with self.lock:
            if self.reserved == identity:
                raise MediaDeletionReserved(MediaDeletionReserved.__doc__)
            self.readers[identity] = self.readers.get(identity, 0) + 1

    def release(self, identity):
        with self.lock:
            count = self.readers[identity] - 1
            if count:
                self.readers[identity] = count
            else:
                del self.readers[identity]

    @contextmanager
    def reserve(self, identity):
        with self.lock:
            acquired = self.reserved is None and identity not in self.readers
            if acquired:
                self.reserved = identity
        try:
            yield acquired
        finally:
            if acquired:
                with self.lock:
                    self.reserved = None


_archives_lock = Lock()
_archives = weakref.WeakValueDictionary()


def _archive_readers(root_identity):
    with _archives_lock:
        gate = _archives.get(root_identity)
        if gate is None:
            gate = _ArchiveReaders()
            _archives[root_identity] = gate
        return gate


class RecordingMediaAccess:
    """Share one service per catalog with a trusted, host-injected policy."""

    def __init__(self, catalog: RecordingCatalog, *, authorize: AuthorizationPolicy | None = None):
        self._catalog = catalog
        self._authorize = authorize
        self._slots = BoundedSemaphore(MAX_OPEN_RECORDINGS)
        self._readers = _archive_readers(catalog._location[0])

    def _authorize_read(self, identity, context):
        if context is None or self._authorize is None:
            raise MediaAuthorizationUnavailable(MediaAuthorizationUnavailable.__doc__)
        try:
            decision = self._authorize(context, identity, "read_recording")
        except Exception as error:
            _log.warning("Recording authorization policy failed (%s)", type(error).__name__)
            raise MediaAuthorizationUnavailable(MediaAuthorizationUnavailable.__doc__) from None
        if decision is AuthorizationDecision.DENY:
            raise MediaAuthorizationDenied(MediaAuthorizationDenied.__doc__)
        if decision is not AuthorizationDecision.ALLOW:
            raise MediaAuthorizationUnavailable(MediaAuthorizationUnavailable.__doc__)

    def open_recording(self, identity: SegmentId, context: object = None) -> OpenedRecording:
        if type(identity) is not SegmentId:
            raise InvalidMediaIdentity(InvalidMediaIdentity.__doc__)
        try:
            identity = SegmentId(identity.camera_id, identity.session_id, identity.segment_seq)
            self._catalog._check_camera(identity.camera_id)
        except (ValueError, InvalidArgument):
            raise InvalidMediaIdentity(InvalidMediaIdentity.__doc__) from None
        self._authorize_read(identity, context)

        if not self._slots.acquire(blocking=False):
            raise MediaResourceLimit(MediaResourceLimit.__doc__)
        stream = None
        transferred = False
        admitted = False

        def release():
            if admitted:
                self._readers.release(identity)
            self._slots.release()

        try:
            self._readers.admit(identity)
            admitted = True
            entry, snapshot, size = self._catalog._lookup_media(identity)
            if entry is None:
                raise RecordingNotIndexed(RecordingNotIndexed.__doc__)
            if entry.validation in _REJECTED_STATES:
                error = _REJECTED_STATES[entry.validation]
                raise error(error.__doc__)
            expected = _snapshot(snapshot, size)
            if type(entry.duration_us) is not int or not 0 < entry.duration_us <= _MAX_POSITION:
                raise RecordingProvenanceUnavailable(RecordingProvenanceUnavailable.__doc__)

            root = self._catalog._root
            root_key = self._catalog._location[0]
            directories = _directory_chain(root, identity, root_key)
            path = root / identity.relative_path
            observed = _checked_file(path.lstat(), root_key[0])
            # Preserve the index's policy for a ctime-only metadata change.
            # All snapshot fields must stay stable during this individual open.
            if observed[:-1] != expected[:-1]:
                raise RecordingChanged(RecordingChanged.__doc__)
            with ExitStack() as held:
                fd = _open_anchored(directories, path.name, held)
                try:
                    # The child and parent share a kernel offset. Avoid a Python
                    # read buffer that could survive the child's seek operations.
                    stream = os.fdopen(fd, "rb", buffering=0)
                except BaseException:
                    os.close(fd)
                    raise
                opened = _checked_file(os.fstat(fd), root_key[0])
                # Windows Python can report a different ctime via fstat and
                # lstat. Compare identity, size and mtime across APIs and
                # require each API's full snapshot to stay stable separately.
                if opened[:-1] != observed[:-1]:
                    raise RecordingChanged(RecordingChanged.__doc__)
                if _directory_chain(root, identity, root_key) != directories:
                    raise UnsafeMediaLocation("recording directory changed during opening")
                try:
                    self._catalog._check_location()
                except OSError:
                    raise MediaCatalogUnavailable(MediaCatalogUnavailable.__doc__) from None
                if (_checked_file(path.lstat(), root_key[0]) != observed
                        or _checked_file(os.fstat(fd), root_key[0]) != opened):
                    raise RecordingChanged(RecordingChanged.__doc__)
            descriptor = MediaDescriptor(identity, entry.media, entry.duration_us, entry.validation,
                                         entry.capture, entry.published_utc_us)
            handle = OpenedRecording(descriptor, stream, release, opened, _verified=_VERIFIED_MEDIA)
            transferred = True
            return handle
        except CatalogError as error:
            mapped = _CATALOG_ERRORS.get(type(error), MediaCatalogIncompatible)
            raise mapped(mapped.__doc__) from None
        except FileNotFoundError:
            raise RecordingMissing(RecordingMissing.__doc__) from None
        except OSError as error:
            if error.errno in (errno.ELOOP, errno.ENOTDIR):
                raise UnsafeMediaLocation(UnsafeMediaLocation.__doc__) from None
            raise MediaOpenUnavailable(MediaOpenUnavailable.__doc__) from None
        except MediaAccessError:
            raise
        except Exception as error:
            _log.error("Unexpected recording media failure (%s)", type(error).__name__)
            raise MediaInternalError(MediaInternalError.__doc__) from None
        finally:
            if not transferred:
                try:
                    if stream is not None:
                        stream.close()
                except Exception as error:
                    _log.error("Recording media cleanup failed (%s)", type(error).__name__)
                finally:
                    release()
