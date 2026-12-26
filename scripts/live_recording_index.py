"""Best-effort indexing owned by the ingestion service, outside camera workers."""

from dataclasses import dataclass, replace
import errno
import logging
from queue import Empty, Full, Queue
import sqlite3
from threading import Event, Lock, Thread
from time import monotonic

from recording import RecordingLimitReached
from recording_index import (
    MIN_FREE_BYTES, IndexUnavailable, ReconciliationReport, RecordingChanged, RecordingIndex,
)


QUEUE_CAPACITY = 64
RECONCILIATION_BATCH = 8
RETRY_SECONDS = 5.0
MAX_UNVERIFIED_RETRY_SECONDS = 300.0
SHUTDOWN_SECONDS = 2.5


@dataclass(frozen=True)
class IndexStatus:
    phase: str = "pending"
    registered: int = 0
    dropped: int = 0
    errors: int = 0
    last_error: str | None = None
    last_report: ReconciliationReport | None = None
    queued: int = 0
    in_flight: int = 0

    @property
    def degraded(self):
        return self.phase != "complete"

    @property
    def current(self):
        return not (self.degraded or self.queued or self.in_flight)


class LiveRecordingIndex:
    """One daemon consumes live events first and advances at most one scan unit at a time."""

    def __init__(self, store, camera_ids, *, capacity=QUEUE_CAPACITY, batch_size=RECONCILIATION_BATCH,
                 retry_s=RETRY_SECONDS):
        if capacity < 1 or batch_size < 1 or retry_s <= 0:
            raise ValueError("live index requires positive queue, batch and retry limits")
        self.store = store
        self.camera_ids = tuple(camera_ids)
        self._queue = Queue(maxsize=capacity)
        self._wake = Event()
        self._closing = Event()
        self._deadline = None
        self._lock = Lock()
        self._status = IndexStatus()
        self._batch_size = batch_size
        self._retry_s = retry_s
        self._thread = Thread(target=self._run, name="recording-index", daemon=True)

    @property
    def status(self):
        with self._lock:
            return replace(self._status, queued=self._queue.qsize())

    def notify(self, publication):
        """Enqueue one post-publication event or drop it for reconciliation."""
        with self._lock:
            try:
                self._queue.put_nowait(publication)
                accepted = True
            except Full:
                self._status = replace(self._status, phase="incomplete", dropped=self._status.dropped + 1)
                accepted = False
        self._wake.set()
        return accepted

    def _take_publication(self):
        with self._lock:
            publication = self._queue.get_nowait()
            self._status = replace(self._status, in_flight=1)
            return publication

    def start(self):
        self._thread.start()

    def shutdown(self, timeout=SHUTDOWN_SECONDS):
        """Stop historical work and allow queued publications to drain until the deadline."""
        self._deadline = monotonic() + timeout
        self._closing.set()
        self._wake.set()
        self._thread.join(timeout)
        alive = self._thread.is_alive()
        if alive or not self._queue.empty():
            with self._lock:
                self._status = replace(self._status, phase="incomplete")
        status = self.status
        if not status.current:
            logging.warning("Recording index incomplete at shutdown; recovery will run at next startup "
                            "(%d queued, %d in flight, %d dropped, %d failed)",
                            status.queued, status.in_flight, status.dropped, status.errors)

    def _open_index(self):
        self.store.check_volume()
        return RecordingIndex(self.store.config.root, camera_ids=self.camera_ids, ffprobe=self.store.ffprobe,
                              min_free_bytes=max(MIN_FREE_BYTES, self.store.config.min_free_bytes))

    def _failure(self, operation, error):
        category = getattr(error, "sqlite_errorname", None) or errno.errorcode.get(
            getattr(error, "errno", None), type(error).__name__,
        )
        label = f"{operation}: {category}"
        with self._lock:
            previous = self._status
            self._status = replace(previous, phase="incomplete", errors=previous.errors + 1, last_error=label)
        if previous.last_error != label:
            logging.warning("Recording index degraded (%s); finalized files remain available", label)

    def _scan_finished(self, report, generation, unverified_delay):
        with self._lock:
            status = self._status
            transient = bool(report.unavailable_cameras or status.dropped + status.errors != generation)
            complete = not (transient or report.unverified)
            file_only = bool(report.unverified and not transient)
            delay = unverified_delay if file_only else self._retry_s if transient else 0
            self._status = replace(status, phase="complete" if complete else "incomplete",
                                   last_error=None if complete else status.last_error, last_report=report)
        if complete:
            logging.info("Recording index reconciliation finished (%d valid, %d invalid, %d missing, %d conflicts)",
                         report.valid, report.invalid, report.missing, report.conflicts)
        else:
            logging.warning("Recording index reconciliation incomplete (%d unavailable cameras, %d unverified, "
                            "%d notifications dropped); retry in %g s",
                            len(report.unavailable_cameras), report.unverified, status.dropped, delay)
        return delay, file_only

    def _run(self):
        index = scan = None
        scan_after = open_after = 0
        logged_drops = 0
        steps = generation = 0
        unverified_delay = self._retry_s
        unverified_limit = max(self._retry_s, MAX_UNVERIFIED_RETRY_SECONDS)
        try:
            while not self._closing.is_set() or monotonic() < self._deadline:
                if self._closing.is_set() and self._queue.empty():
                    break
                self._wake.clear()
                status = self.status
                if status.dropped > logged_drops:
                    if not logged_drops:
                        logging.warning("Recording index queue full; dropped notifications will be reconciled")
                    logged_drops = status.dropped
                now = monotonic()
                if index is None:
                    if now < open_after:
                        if self._closing.is_set():
                            break
                        self._wake.wait(min(open_after - now, 0.1))
                        continue
                    try:
                        index = self._open_index()
                    except (OSError, ValueError, RuntimeError, sqlite3.Error, RecordingLimitReached) as error:
                        self._failure("open", error)
                        open_after = monotonic() + self._retry_s
                        continue
                try:
                    publication = self._take_publication()
                except Empty:
                    if self._closing.is_set():
                        break
                else:
                    try:
                        index.register_publication(publication)
                    except (OSError, ValueError, RuntimeError, sqlite3.Error) as error:
                        self._failure("registration", error)
                        if isinstance(error, IndexUnavailable) and not isinstance(error, RecordingChanged):
                            if scan is not None:
                                scan.close()
                                scan = None
                            index = None
                            open_after = monotonic() + self._retry_s
                    else:
                        with self._lock:
                            self._status = replace(self._status, registered=self._status.registered + 1)
                    finally:
                        with self._lock:
                            self._queue.task_done()
                            self._status = replace(self._status, in_flight=0)
                    continue

                if scan is None and status.dropped + status.errors != generation:
                    # New work lost during a slow file retry deserves the normal short delay.
                    scan_after = min(scan_after, now + self._retry_s)
                if scan is None and status.degraded and now >= scan_after:
                    generation = status.dropped + status.errors
                    scan = index.reconciliation_steps(page_size=self._batch_size, skip_unchanged=True)
                    with self._lock:
                        self._status = replace(self._status, phase="scanning")
                if scan is None:
                    self._wake.wait(max(0, scan_after - monotonic()) if status.degraded else None)
                    continue
                try:
                    next(scan)
                except StopIteration as finished:
                    scan = None
                    delay, file_only = self._scan_finished(finished.value, generation, unverified_delay)
                    scan_after = monotonic() + delay
                    unverified_delay = min(delay * 2, unverified_limit) if file_only else self._retry_s
                except (OSError, ValueError, RuntimeError, sqlite3.Error) as error:
                    self._failure("reconciliation", error)
                    scan.close()
                    scan = None
                    scan_after = monotonic() + self._retry_s
                    unverified_delay = self._retry_s
                    # Verify the volume and database again after a failed pass.
                    index = None
                    open_after = scan_after
                else:
                    steps += 1
                    if steps == self._batch_size:
                        steps = 0
                        self._wake.wait(0.01)
        except Exception as error:
            self._failure("worker stopped", error)
        finally:
            if scan is not None:
                scan.close()
            with self._lock:
                if self._status.phase == "scanning" or not self._queue.empty():
                    self._status = replace(self._status, phase="incomplete")
