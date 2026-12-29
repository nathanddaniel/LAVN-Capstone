"""Continuously ingest two RTSP video feeds and reconnect stalled cameras."""

import argparse
import logging
import shutil
import signal
import subprocess
from concurrent.futures import ThreadPoolExecutor
from functools import partial
import os
from threading import Event, Lock, Thread
from time import monotonic

from camera_config import STREAMS, load_cameras, load_environment
from recording import CameraBudgetReached, RecordingLimitReached, RecordingStore, is_disk_full, load_recording_config


STARTUP_TIMEOUT = 10.0
STALL_TIMEOUT = 4.0
POLL_INTERVAL = 0.25
STABLE_AFTER = 10.0
MAX_RETRY_DELAY = 5.0
HEARTBEAT_INTERVAL = 30.0
CHILD_EXIT_TIMEOUT = 2.0
READER_JOIN_TIMEOUT = 1.0
RECORDING_GRACE_TIMEOUT = 2.0
CAPACITY_CHECK_INTERVAL = 1.0


class WorkerCleanupError(RuntimeError):
    """The worker cannot safely start another FFmpeg process."""


class VideoProgress:
    """The latest advancing video counter, not a queue of frames or messages."""

    def __init__(self):
        self.lock = Lock()
        self.frames = 0
        self.last_frame_at = None
        self.disk_full = Event()

    def read(self, pipe):
        try:
            with pipe:
                for line in pipe:
                    diagnostic = line.casefold()
                    if any(message in diagnostic for message in (
                        "no space left on device", "disk quota exceeded", "not enough space on the disk",
                    )):
                        self.disk_full.set()
                    key, _, value = line.partition("=")
                    if key == "frame" and value.strip().isdecimal():
                        frames = int(value)
                        with self.lock:
                            if frames > self.frames:
                                self.frames = frames
                                self.last_frame_at = monotonic()
        except (OSError, ValueError):
            # The worker detects that the reader stopped and retries this camera.
            return

    def snapshot(self):
        with self.lock:
            return self.frames, self.last_frame_at


def request_recording_exit(process):
    try:
        if process.poll() is None:
            process.stdin.write("q\n")
            process.stdin.flush()
        process.wait(timeout=RECORDING_GRACE_TIMEOUT)
        return True
    except (OSError, subprocess.TimeoutExpired):
        return False


def cleanup_child(process, reader, *, recording=False):
    reaped = False
    try:
        if recording and request_recording_exit(process):
            reaped = True
            return
        # Retry the kill once if the first bounded wait cannot confirm exit.
        for _ in range(2):
            try:
                process.kill()
            except OSError:
                # The child may have exited already. Still wait to reap it.
                pass
            try:
                process.wait(timeout=CHILD_EXIT_TIMEOUT)
                reaped = True
                break
            except subprocess.TimeoutExpired:
                continue
            except OSError:
                raise WorkerCleanupError("could not reap FFmpeg") from None
        else:
            raise WorkerCleanupError("FFmpeg did not exit after termination") from None
    finally:
        if recording:
            try:
                process.stdin.close()
            except OSError:
                pass
        if reader is None:
            process.stdout.close()
        else:
            # The reader owns the pipe. Closing it from here could block behind
            # a read even after join has timed out.
            reader.join(timeout=READER_JOIN_TIMEOUT)
            if reader.is_alive() and reaped:
                raise WorkerCleanupError("FFmpeg progress reader did not stop")


def ingest_once(ffmpeg, camera, stop, *, session=None):
    command = [
        ffmpeg, "-stdin" if session else "-nostdin", "-nostats", "-loglevel", "error",
        "-stats_period", "0.5", "-progress", "pipe:1",
        "-rtsp_transport", "tcp", "-i", camera.url,
        "-map", "0:v:0", "-c:v", "copy",
    ]
    child_options = {}
    if session:
        command.extend(session.output_args())
        child_options.update(stdin=subprocess.PIPE, cwd=session.staging)
        if os.name == "nt":
            child_options["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            child_options["start_new_session"] = True
    else:
        command.extend(["-f", "null", "-"])
    started = monotonic()
    try:
        # Read recording diagnostics only to classify storage exhaustion.
        # Raw FFmpeg text can contain the credentialed URL.
        stderr = subprocess.STDOUT if session else subprocess.DEVNULL
        process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=stderr,
                                   text=True, encoding="ascii", errors="replace", **child_options)
    except OSError as error:
        if session:
            session.remove_empty_staging()
            if is_disk_full(error):
                raise
        return "could not start FFmpeg", False

    reader = None
    progress = None
    try:
        try:
            progress = VideoProgress()
            progress_reader = Thread(target=progress.read, args=(process.stdout,), daemon=True)
            progress_reader.start()
            reader = progress_reader
        except (OSError, RuntimeError):
            return "could not start FFmpeg progress reader", False

        healthy_since = None
        heartbeat_at = None
        last_reported_frames = 0
        capacity_check_at = started
        while not stop.is_set():
            now = monotonic()
            if session:
                if progress.disk_full.is_set():
                    raise RecordingLimitReached("FFmpeg reported a full disk or quota")
                if now >= capacity_check_at:
                    session.check_capacity()
                    capacity_check_at = now + CAPACITY_CHECK_INTERVAL
                session.publish_next()
            frames, last_frame_at = progress.snapshot()
            stable = (healthy_since is not None and last_frame_at is not None
                      and last_frame_at - healthy_since >= STABLE_AFTER)
            if (exit_code := process.poll()) is not None:
                return f"FFmpeg exited ({exit_code})", stable
            if not reader.is_alive():
                return "FFmpeg progress reader stopped", stable
            if last_frame_at is None:
                if now - started >= STARTUP_TIMEOUT:
                    return "no initial video progress", False
            elif now - last_frame_at >= STALL_TIMEOUT:
                return f"no video progress for {now - last_frame_at:.1f}s", stable
            elif healthy_since is None:
                healthy_since = last_frame_at
                heartbeat_at = now + HEARTBEAT_INTERVAL
                last_reported_frames = frames
                logging.info("%s streaming (first video progress after %.1fs)",
                             camera.name, last_frame_at - started)
            elif now >= heartbeat_at and frames > last_reported_frames:
                logging.info("%s streaming (%d video frames this connection)", camera.name, frames)
                heartbeat_at = now + HEARTBEAT_INTERVAL
                last_reported_frames = frames
            stop.wait(POLL_INTERVAL)
        return "stopped", False
    finally:
        cleanup_child(process, reader, recording=session is not None)
        if session:
            # Normally one open segment remains at shutdown. Bound final probe
            # work if more completed entries are still in the manifest.
            for _ in range(2):
                try:
                    if not session.publish_next(stopped=True):
                        break
                except OSError as error:
                    if is_disk_full(error):
                        raise
                    logging.warning("%s could not publish remaining recording segments", camera.name)
                    break
            session.remove_empty_staging()
            if progress is not None and progress.disk_full.is_set():
                raise RecordingLimitReached("FFmpeg reported a full disk or quota")


def supervise_camera(ffmpeg, camera, stop, *, store=None, experimental_recovery=None):
    retry_delay = 1.0
    while not stop.is_set():
        try:
            if store is None:
                reason, stable = ingest_once(ffmpeg, camera, stop)
            else:
                session = store.start_session(camera.name)
                reason, stable = ingest_once(ffmpeg, camera, stop, session=session)
        except RecordingLimitReached as error:
            if isinstance(error, CameraBudgetReached) and experimental_recovery is not None:
                logging.warning("%s recording paused pending fresh capacity: %s", camera.name, error)
                if experimental_recovery.wait_for_headroom(store, camera.name, stop):
                    retry_delay = 1.0
                    continue
                return
            logging.warning("%s recording paused until restart: %s", camera.name, error)
            stop.wait()
            return
        except OSError as error:
            if store is None:
                raise
            if is_disk_full(error):
                logging.warning("%s recording paused until restart: filesystem full or quota exceeded", camera.name)
                stop.wait()
                return
            reason, stable = "recording storage unavailable", False
        if stop.is_set():
            break
        if stable:
            retry_delay = 1.0
        logging.warning("%s unavailable: %s; retrying in %.0fs", camera.name, reason, retry_delay)
        stop.wait(retry_delay)
        retry_delay = min(retry_delay * 2, MAX_RETRY_DELAY)


def run_workers(ffmpeg, cameras, *, store=None, index_worker=None, experimental_recovery=None):
    stop = Event()
    shutdown_requested = False

    def request_shutdown(_signum, _frame):
        # Avoid interrupting cleanup or taking Event's lock in a signal handler.
        nonlocal shutdown_requested
        shutdown_requested = True

    previous_handlers = {sig: signal.getsignal(sig) for sig in (signal.SIGINT, signal.SIGTERM)}
    index_started = False
    try:
        for sig in previous_handlers:
            signal.signal(sig, request_shutdown)
        if index_worker is not None:
            try:
                index_worker.start()
                index_started = True
                store.on_publish = index_worker.notify
            except (OSError, RuntimeError):
                logging.warning("Recording index worker could not start; reconciliation is needed")
        worker_target = partial(supervise_camera, store=store) if store else supervise_camera
        if store and experimental_recovery is not None:
            worker_target = partial(worker_target, experimental_recovery=experimental_recovery)
        with ThreadPoolExecutor(max_workers=len(cameras)) as executor:
            workers = {}
            try:
                for camera in cameras:
                    if shutdown_requested:
                        break
                    workers[executor.submit(worker_target, ffmpeg, camera, stop)] = camera
                while not shutdown_requested and not any(worker.done() for worker in workers):
                    stop.wait(POLL_INTERVAL)
            finally:
                stop.set()

        failed = False
        for worker, camera in workers.items():
            error = worker.exception()
            if isinstance(error, WorkerCleanupError):
                logging.error("%s worker cleanup failed: %s", camera.name, error)
            elif error is not None:
                # Exception details can contain credentialed process arguments.
                logging.error("%s worker failed unexpectedly", camera.name)
            else:
                continue
            failed = True
        if failed:
            return 1
        if not shutdown_requested:
            logging.error("A camera worker stopped unexpectedly")
            return 1
        logging.info("Stopped ingestion")
        return 0
    finally:
        if index_started:
            # Camera workers are already joined, including their final publication attempts.
            store.on_publish = None
            try:
                index_worker.shutdown()
            except (OSError, RuntimeError):
                logging.warning("Recording index shutdown incomplete; reconciliation is needed")
        for sig, handler in previous_handlers.items():
            signal.signal(sig, handler)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stream", choices=STREAMS, help="Override LAVN_STREAM for this run")
    parser.add_argument("--no-recording-index", action="store_true", help="Disable SQLite indexing and recovery for this run")
    args = parser.parse_args()
    try:
        config = load_environment()
        stream, cameras = load_cameras(args.stream, config=config)
        recording = load_recording_config(config)
    except ValueError as error:
        parser.error(str(error))
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        parser.error("FFmpeg was not found on PATH")
    ffmpeg = os.path.abspath(ffmpeg)
    store = None
    if recording:
        ffprobe = shutil.which("ffprobe")
        if not ffprobe:
            parser.error("FFprobe is required for recording mode")
        try:
            store = RecordingStore(recording, os.path.abspath(ffprobe))
        except OSError:
            parser.error("Could not open the recording root")

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.info("Starting two RTSP/TCP /%s workers in %s mode", stream,
                 "recording" if store else "null-sink")
    index_worker = None
    if store and not args.no_recording_index:
        try:
            from live_recording_index import LiveRecordingIndex

            index_worker = LiveRecordingIndex(store, [camera.name for camera in cameras])
        except (ImportError, OSError, RuntimeError):
            logging.warning("Recording index unavailable; recording will continue")
    return run_workers(ffmpeg, cameras, store=store, index_worker=index_worker)


if __name__ == "__main__":
    raise SystemExit(main())
