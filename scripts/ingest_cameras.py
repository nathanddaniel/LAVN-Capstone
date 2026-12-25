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


class VideoProgress:
    """The latest advancing video counter, not a queue of frames or messages."""

    def __init__(self):
        self.lock = Lock()
        self.frames = 0
        self.last_frame_at = None

    def read(self, pipe):
        for line in pipe:
            key, _, value = line.partition("=")
            if key == "frame" and value.strip().isdecimal():
                frames = int(value)
                with self.lock:
                    if frames > self.frames:
                        self.frames = frames
                        self.last_frame_at = monotonic()

    def snapshot(self):
        with self.lock:
            return self.frames, self.last_frame_at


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

    progress = VideoProgress()
    reader = Thread(target=progress.read, args=(process.stdout,))
    reader.start()
    healthy_since = None
    heartbeat_at = None
    last_reported_frames = 0
    try:
        while not stop.is_set():
            now = monotonic()
            frames, last_frame_at = progress.snapshot()
            stable = (healthy_since is not None and last_frame_at is not None
                      and last_frame_at - healthy_since >= STABLE_AFTER)
            if (exit_code := process.poll()) is not None:
                return f"FFmpeg exited ({exit_code})", stable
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
        # Null output has no trailer to preserve. Force termination so a hung
        # socket cannot block retries or shutdown on either Windows or Linux.
        process.kill()
        process.wait()
        reader.join()
        process.stdout.close()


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
    stop = Event()
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    with ThreadPoolExecutor(max_workers=len(cameras)) as executor:
        try:
            workers = [executor.submit(supervise_camera, ffmpeg, camera, stop) for camera in cameras]
            while not stop.wait(POLL_INTERVAL):
                for worker in workers:
                    if worker.done():
                        worker.result()
        except KeyboardInterrupt:
            logging.info("Stopping ingestion")
        finally:
            stop.set()


if __name__ == "__main__":
    main()
