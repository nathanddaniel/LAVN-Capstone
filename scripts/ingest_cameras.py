"""Continuously ingest two RTSP video feeds and reconnect stalled cameras."""

import argparse
import logging
import shutil
import signal
import subprocess
from concurrent.futures import ThreadPoolExecutor
from threading import Event, Lock, Thread
from time import monotonic

from camera_config import STREAMS, load_cameras


STARTUP_TIMEOUT = 10.0
STALL_TIMEOUT = 4.0
POLL_INTERVAL = 0.25
STABLE_AFTER = 10.0
MAX_RETRY_DELAY = 5.0
HEARTBEAT_INTERVAL = 30.0
CHILD_EXIT_TIMEOUT = 2.0
READER_JOIN_TIMEOUT = 1.0


class WorkerCleanupError(RuntimeError):
    """The worker cannot safely start another FFmpeg process."""


class VideoProgress:
    """The latest advancing video counter, not a queue of frames or messages."""

    def __init__(self):
        self.lock = Lock()
        self.frames = 0
        self.last_frame_at = None

    def read(self, pipe):
        try:
            with pipe:
                for line in pipe:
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


def cleanup_child(process, reader):
    reaped = False
    try:
        # The null sink has no trailer to finalize. Retry the kill once if the
        # child's exit could not be confirmed during the first bounded wait.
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
        if reader is None:
            process.stdout.close()
        else:
            # The reader owns the pipe. Closing it from here could block behind
            # a read even after join has timed out.
            reader.join(timeout=READER_JOIN_TIMEOUT)
            if reader.is_alive() and reaped:
                raise WorkerCleanupError("FFmpeg progress reader did not stop")


def ingest_once(ffmpeg, camera, stop):
    command = [
        ffmpeg, "-nostdin", "-nostats", "-loglevel", "error",
        "-stats_period", "0.5", "-progress", "pipe:1",
        "-rtsp_transport", "tcp", "-i", camera.url,
        "-map", "0:v:0", "-c:v", "copy", "-f", "null", "-",
    ]
    started = monotonic()
    try:
        # FFmpeg diagnostics can contain the credentialed URL.
        process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                   text=True, encoding="ascii", errors="replace")
    except OSError:
        return "could not start FFmpeg", False

    reader = None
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
        while not stop.is_set():
            now = monotonic()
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
        cleanup_child(process, reader)


def supervise_camera(ffmpeg, camera, stop):
    retry_delay = 1.0
    while not stop.is_set():
        reason, stable = ingest_once(ffmpeg, camera, stop)
        if stop.is_set():
            break
        if stable:
            retry_delay = 1.0
        logging.warning("%s unavailable: %s; retrying in %.0fs", camera.name, reason, retry_delay)
        stop.wait(retry_delay)
        retry_delay = min(retry_delay * 2, MAX_RETRY_DELAY)


def run_workers(ffmpeg, cameras):
    stop = Event()
    shutdown_requested = False

    def request_shutdown(_signum, _frame):
        # Avoid interrupting cleanup or taking Event's lock in a signal handler.
        nonlocal shutdown_requested
        shutdown_requested = True

    previous_handlers = {sig: signal.getsignal(sig) for sig in (signal.SIGINT, signal.SIGTERM)}
    try:
        for sig in previous_handlers:
            signal.signal(sig, request_shutdown)
        with ThreadPoolExecutor(max_workers=len(cameras)) as executor:
            workers = {}
            try:
                for camera in cameras:
                    if shutdown_requested:
                        break
                    workers[executor.submit(supervise_camera, ffmpeg, camera, stop)] = camera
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
        for sig, handler in previous_handlers.items():
            signal.signal(sig, handler)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stream", choices=STREAMS, help="Override LAVN_STREAM for this run")
    args = parser.parse_args()
    try:
        stream, cameras = load_cameras(args.stream)
    except ValueError as error:
        parser.error(str(error))
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        parser.error("FFmpeg was not found on PATH")

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.info("Starting two RTSP/TCP /%s workers; discarding video output", stream)
    return run_workers(ffmpeg, cameras)


if __name__ == "__main__":
    raise SystemExit(main())
