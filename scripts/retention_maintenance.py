"""Explicit retention maintenance for disposable Windows archive experiments."""

from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
import logging
import os
from threading import Lock
from time import monotonic
from weakref import WeakValueDictionary

from recording import RecordingLimitReached
from recording_catalog import CatalogBusy, CatalogError, CatalogIncompatible, CatalogReplaced
from recording_deletion import (
    MAX_MEDIA_BYTES, BusyReason, DeletionResult, DeletionState, RecordingDeletion, TestRetentionPolicy,
    _Stop, _volume_free,
)
from recording_metadata import utc_microseconds
from retention_planning import _Unsafe, _expired_page, _finalized_candidate

if os.name == "nt":
    from _recording_media_windows import maintenance_mutex


class CycleState(str, Enum):
    RAN = "ran"
    DISABLED = "disabled"
    DENIED = "denied"
    LEASE_UNAVAILABLE = "lease_unavailable"
    OCCUPIED = "occupied"
    CANCELLED = "cancelled"
    CLOCK_UNCERTAIN = "clock_uncertain"


@dataclass(frozen=True)
class MaintenanceLimits:
    enabled: bool = False
    interval_s: float = 1.0
    retry_initial_s: float = 0.5
    retry_max_s: float = 8.0
    page_rows: int = 32
    attempts: int = 2
    logical_bytes: int = MAX_MEDIA_BYTES

    def __post_init__(self):
        if (type(self.enabled) is not bool or not 0.01 <= self.interval_s <= 3600
                or not 0.01 <= self.retry_initial_s <= self.retry_max_s <= 3600
                or any(type(value) is not int or not 1 <= value <= maximum
                       for value, maximum in ((self.page_rows, 128), (self.attempts, 2),
                                              (self.logical_bytes, 2 * MAX_MEDIA_BYTES)))):
            raise ValueError("invalid experimental maintenance limits")


@dataclass(frozen=True)
class CameraCycle:
    camera_id: str
    state: DeletionState
    examined: int = 0
    charged_logical_bytes: int = 0
    operation: DeletionResult | None = None
    recovery: bool = False
    retry_in_s: float = 0
    operator_action: bool = False
    volume_free: int | None = None
    busy_reason: BusyReason | None = None


@dataclass(frozen=True)
class MaintenanceCycle:
    state: CycleState
    duration_s: float
    cameras: tuple[CameraCycle, ...] = ()

    @property
    def attempts(self):
        return sum(camera.operation is not None for camera in self.cameras)

    @property
    def removed_logical_bytes(self):
        return sum(camera.operation.removed_logical_bytes for camera in self.cameras if camera.operation)


@dataclass(frozen=True)
class ExperimentalBudgetRecovery:
    """Fixture-only restart after two spaced samples with camera and volume headroom."""

    camera_headroom_bytes: int
    volume_headroom_bytes: int
    interval_s: float = 1

    def __post_init__(self):
        if (type(self.camera_headroom_bytes) is not int or self.camera_headroom_bytes <= 0
                or type(self.volume_headroom_bytes) is not int or self.volume_headroom_bytes <= 0
                or not 0.1 <= self.interval_s <= 60):
            raise ValueError("invalid experimental capacity recovery limits")

    def wait_for_headroom(self, store, camera_id, stop):
        target = store.config.max_bytes // 2 - self.camera_headroom_bytes
        camera = store.config.root / camera_id
        confirmations = 0
        while not stop.wait(self.interval_s):
            try:
                store.check_directory(camera)
                used = store.used_bytes(camera)
                free = store.check_volume()
                sufficient = used <= target and free >= store.config.min_free_bytes + self.volume_headroom_bytes
            except (OSError, RecordingLimitReached):
                sufficient = False
            confirmations = confirmations + 1 if sufficient else 0
            if confirmations == 2:
                logging.info("%s experimental capacity verified: camera bytes %d; available volume bytes %d",
                             camera_id, used, free)
                return not stop.is_set()
        return False


@dataclass
class _Camera:
    after: tuple[int, str, int] | None = None
    retry_at: float = 0
    retry_delay: float = 0
    transient: DeletionState = DeletionState.BUSY
    blocked: DeletionState | None = None


_registry_lock = Lock()
_archive_leases = WeakValueDictionary()
_OPERATOR = frozenset((DeletionState.AMBIGUOUS, DeletionState.UNSAFE, DeletionState.UNSUPPORTED,
                       DeletionState.DENIED))


class RetentionMaintenance:
    """One loop or direct cycle per archive, with no persistent queue."""

    def __init__(self, deletion: RecordingDeletion, *, policy: TestRetentionPolicy, authorize, context,
                 limits=MaintenanceLimits(), reference_clock=lambda: datetime.now(timezone.utc),
                 scheduling_clock=monotonic):
        cameras = tuple(sorted(deletion.catalog._camera_ids))
        if (type(policy) is not TestRetentionPolicy or not 1 <= len(cameras) <= 2
                or set(cameras) != set(deletion.index.camera_ids)):
            raise ValueError("maintenance requires a matching archive and an explicit test policy")
        self._deletion = deletion
        self._policy = policy
        self._authorize = authorize
        self._context = context
        self.limits = limits
        self._reference = reference_clock
        self._clock = scheduling_clock
        self._cameras = cameras
        self._camera_state = {camera: _Camera() for camera in cameras}
        self._first = 0
        self._latest_utc = 0
        with _registry_lock:
            self._lease = _archive_leases.get(deletion.location[0])
            if self._lease is None:
                self._lease = Lock()
                _archive_leases[deletion.location[0]] = self._lease

    def cycle(self, stop):
        """Run a single maintenance cycle synchronously."""
        if not self.limits.enabled:
            return MaintenanceCycle(CycleState.DISABLED, 0)
        with self._claim() as unavailable:
            return MaintenanceCycle(unavailable, 0) if unavailable else self._cycle(stop)

    def run(self, stop, *, max_cycles, observe):
        """Own the archive until cancellation or the explicit cycle cap."""
        if type(max_cycles) is not int or max_cycles <= 0:
            raise ValueError("periodic maintenance requires a positive cycle cap")
        if not self.limits.enabled:
            return CycleState.DISABLED
        with self._claim() as unavailable:
            if unavailable:
                return unavailable
            for number in range(max_cycles):
                if stop.is_set():
                    return CycleState.CANCELLED
                result = self._cycle(stop)
                observe(result)
                if result.state in (CycleState.DENIED, CycleState.CANCELLED):
                    return result.state
                if number + 1 < max_cycles and stop.wait(self.limits.interval_s):
                    return CycleState.CANCELLED
            return CycleState.CANCELLED if stop.is_set() else CycleState.RAN

    @contextmanager
    def _claim(self):
        if not self._lease.acquire(blocking=False):
            yield CycleState.OCCUPIED
            return
        with ExitStack() as stack:
            stack.callback(self._lease.release)
            unavailable = None
            if os.name == "nt":
                try:
                    if not stack.enter_context(maintenance_mutex(self._deletion.location[0])):
                        unavailable = CycleState.OCCUPIED
                except OSError:
                    unavailable = CycleState.LEASE_UNAVAILABLE
            yield unavailable

    def _cycle(self, stop):
        started = self._clock()
        if stop.is_set():
            return MaintenanceCycle(CycleState.CANCELLED, 0)
        try:
            permitted = self._context is not None and self._authorize(self._context) is True
        except Exception:
            permitted = False
        if not permitted:
            return MaintenanceCycle(CycleState.DENIED, self._clock() - started)
        reference = self._reference()
        try:
            now = utc_microseconds(reference)
            if reference.utcoffset() != timedelta(0) or now <= 0 or now < self._latest_utc:
                raise ValueError
        except (AttributeError, TypeError, ValueError, OverflowError):
            return MaintenanceCycle(CycleState.CLOCK_UNCERTAIN, self._clock() - started)
        self._latest_utc = now
        cameras = self._cameras[self._first:] + self._cameras[:self._first]
        self._first = (self._first + 1) % len(cameras)
        reports = []
        remaining_bytes = self.limits.logical_bytes
        remaining_attempts = self.limits.attempts
        for camera in cameras:
            if stop.is_set() or not remaining_attempts or not remaining_bytes:
                break
            result = self._maintain(camera, reference, now, remaining_bytes, stop)
            reports.append(result)
            remaining_attempts -= result.operation is not None
            remaining_bytes -= result.charged_logical_bytes
        state = CycleState.CANCELLED if stop.is_set() else CycleState.RAN
        return MaintenanceCycle(state, self._clock() - started, tuple(reports))

    def _maintain(self, camera, reference, now, remaining_bytes, stop):
        state = self._camera_state[camera]
        if state.blocked is not None:
            return CameraCycle(camera, state.blocked, operator_action=True)
        clock = self._clock()
        if clock < state.retry_at:
            return CameraCycle(camera, state.transient, retry_in_s=state.retry_at - clock)

        journal = self._deletion._inspect_journal(camera)
        if journal.state is DeletionState.PENDING:
            if journal.logical_bytes > remaining_bytes or stop.is_set():
                return CameraCycle(camera, journal.state, recovery=True,
                                   operator_action=journal.logical_bytes > self.limits.logical_bytes)
            result = self._deletion.recover(journal.pending, policy=self._policy, as_of=reference,
                                            context=self._context)
            return self._record(camera, result.state, charged=journal.logical_bytes, operation=result, recovery=True)
        if journal.state not in (DeletionState.NO_INTENT, DeletionState.ALREADY_COMPLETED):
            return self._record(camera, journal.state)

        cutoff = now - self._policy.retention_seconds * 1_000_000
        examined = 0
        free = None
        candidate = None
        try:
            with self._deletion._camera_directories(camera) as (_, root, finalized, _):
                free = _volume_free(root)
                rows = self._deletion.catalog._read(
                    lambda db: _expired_page(db, camera, cutoff, state.after, self.limits.page_rows))
                # Charge the whole materialized page, including rows after the first match.
                examined = len(rows)
                for record, row in rows:
                    if stop.is_set():
                        break
                    state.after = (row["published_utc_us"], row["session_id"], row["segment_seq"])
                    selected = _finalized_candidate(record, row, finalized, self._deletion.location, now, cutoff)
                    if selected is not None and 0 < selected.logical_bytes <= min(remaining_bytes, MAX_MEDIA_BYTES):
                        candidate = selected
                        break
                else:
                    if len(rows) < self.limits.page_rows:
                        state.after = None
        except CatalogBusy:
            return self._record(camera, DeletionState.BUSY, examined=examined, free=free, busy=BusyReason.SQLITE)
        except _Stop as refusal:
            return self._record(camera, refusal.state, examined=examined, free=free)
        except (_Unsafe, CatalogReplaced, CatalogIncompatible):
            return self._record(camera, DeletionState.UNSAFE, examined=examined, free=free)
        except (OSError, CatalogError):
            return self._record(camera, DeletionState.UNAVAILABLE, examined=examined, free=free)
        if candidate is None or stop.is_set():
            return self._record(camera, journal.state, examined=examined, free=free)
        result = self._deletion.delete(candidate, policy=self._policy, as_of=reference, context=self._context)
        return self._record(camera, result.state, examined=examined, charged=candidate.logical_bytes,
                            operation=result, free=free)

    def _record(self, camera, outcome, *, examined=0, charged=0, operation=None, recovery=False, free=None, busy=None):
        state = self._camera_state[camera]
        blocked = outcome in _OPERATOR or recovery and outcome in (DeletionState.INELIGIBLE, DeletionState.STALE)
        if blocked:
            state.blocked = outcome
        delay = 0
        if outcome in (DeletionState.BUSY, DeletionState.UNAVAILABLE):
            delay = (self.limits.retry_initial_s if not state.retry_delay
                     else min(2 * state.retry_delay, self.limits.retry_max_s))
            state.retry_delay = delay
            state.retry_at = self._clock() + delay
            state.transient = outcome
        else:
            state.retry_at = state.retry_delay = 0
        return CameraCycle(camera, outcome, examined, charged, operation, recovery, delay, blocked, free,
                           operation.busy_reason if operation else busy)
