"""Loopback RTSP recording fault drills for SYS-3, NET-3 and STO-1."""

from collections import Counter
import ctypes
import errno
import hashlib
import logging
import os
from pathlib import Path
import select
import shutil
import signal
import socket
import socketserver
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic, sleep
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from camera_config import Camera
import ingest_cameras
import recording


LOOPBACK = "127.0.0.1"
FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")
MEDIAMTX = shutil.which("mediamtx")


class Relay(socketserver.ThreadingTCPServer):
    daemon_threads = True

    def __init__(self, upstream_port):
        self.upstream_port = upstream_port
        self.stall = Event()
        super().__init__((LOOPBACK, 0), RelayConnection)


class RelayConnection(socketserver.BaseRequestHandler):
    def handle(self):
        try:
            with socket.create_connection((LOOPBACK, self.server.upstream_port), timeout=2) as upstream:
                self.request.settimeout(2)
                while True:
                    readable, _, _ = select.select([self.request, upstream], [], [], 0.25)
                    for source in readable:
                        data = source.recv(65536)
                        if not data:
                            return
                        if source is upstream:
                            if not self.server.stall.is_set():
                                self.request.sendall(data)
                        else:
                            upstream.sendall(data)
        except OSError:
            pass


def run_test_service(root, first_port, second_port, budget):
    """Run the real supervisor with injected loopback cameras and a test control pipe."""
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    recording.SEGMENT_SECONDS = 2
    store = recording.RecordingStore(recording.RecordingConfig(root, budget, 1), FFPROBE)
    cameras = [Camera(f"camera-{index}", f"rtsp://{LOOPBACK}:{port}/camera-{index}")
               for index, port in enumerate((first_port, second_port), start=1)]
    children = {}
    popen = subprocess.Popen
    publish_next = recording.RecordingSession.publish_next
    deny_publication = Event()
    if os.name == "nt":
        # The test service has its own console, separate from the caller.
        ctypes.windll.kernel32.SetConsoleCtrlHandler(None, False)

    def track_recorder(command, **kwargs):
        child = popen(command, **kwargs)
        if "-progress" in command:
            name = kwargs["cwd"].parents[1].name
            children[name] = child
            logging.info("fixture recorder started %s %d", name, child.pid)
        return child

    def control():
        for line in sys.stdin:
            operation = line.strip()
            if operation == "kill-camera-1":
                children["camera-1"].kill()
                logging.info("fixture killed camera-1")
            elif operation == "deny-publication":
                deny_publication.set()
            elif operation == "SIGINT" and os.name == "nt":
                if ctypes.windll.kernel32.GenerateConsoleCtrlEvent(0, 0):
                    logging.info("fixture sent Ctrl+C to its private console")
                else:
                    logging.error("fixture could not generate Ctrl+C")
                    signal.raise_signal(signal.SIGINT)
                return
            elif operation in ("SIGINT", "SIGTERM"):
                signal.raise_signal(getattr(signal, operation))
                return
        signal.raise_signal(signal.SIGTERM)

    def simulate_write_failure(session, *, stopped=False):
        if not stopped and session.finalized.parent.name == "camera-1" and deny_publication.is_set():
            deny_publication.clear()
            raise PermissionError(errno.EACCES, "synthetic recording write fault")
        return publish_next(session, stopped=stopped)

    # The parent sends commands only after both recorders have published.
    Thread(target=control, daemon=True).start()
    with patch.object(ingest_cameras.subprocess, "Popen", side_effect=track_recorder), \
            patch.object(recording.RecordingSession, "publish_next", simulate_write_failure):
        return ingest_cameras.run_workers(FFMPEG, cameras, store=store)


@unittest.skipUnless(FFMPEG and FFPROBE and MEDIAMTX, "FFmpeg, FFprobe and MediaMTX must be on PATH")
class RecordingFaultTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(prefix="lavn-rtsp-faults-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.archive = self.root / "archive"
        self.archive.mkdir()
        self.publishers = {}
        with socket.socket() as port:
            port.bind((LOOPBACK, 0))
            self.rtsp_port = port.getsockname()[1]
        config = self.root / "mediamtx.yml"
        config.write_text(
            f"rtspAddress: {LOOPBACK}:{self.rtsp_port}\n"
            "rtspTransports: [tcp]\nrtmp: no\nhls: no\nwebrtc: no\nsrt: no\nmoq: no\n"
            "paths:\n  camera-1:\n  camera-2:\n",
            encoding="ascii",
        )
        self.server = self.spawn([MEDIAMTX, str(config)], "mediamtx.log")
        self.wait_for(self.listener_ready, "RTSP listener")
        self.relay = Relay(self.rtsp_port)
        self.addCleanup(self.relay.server_close)
        thread = Thread(target=self.relay.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.relay.shutdown)
        for name in ("camera-1", "camera-2"):
            self.start_publisher(name)
        self.wait_for(lambda: self.log("mediamtx.log").count("is publishing") >= 2, "both publishers")

    def listener_ready(self):
        try:
            with socket.create_connection((LOOPBACK, self.rtsp_port), timeout=0.2):
                return True
        except OSError:
            return False

    def spawn(self, command, filename, *, control=False):
        options = {}
        if control and os.name == "nt":
            startup = subprocess.STARTUPINFO()
            startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startup.wShowWindow = subprocess.SW_HIDE
            options.update(startupinfo=startup, creationflags=subprocess.CREATE_NEW_CONSOLE)
        with (self.root / filename).open("wb") as output:
            process = subprocess.Popen(command, cwd=self.root, stdout=output, stderr=subprocess.STDOUT,
                                       stdin=subprocess.PIPE if control else subprocess.DEVNULL, **options)
        self.addCleanup(self.reap, process)
        return process

    @staticmethod
    def reap(process):
        if process.poll() is None and process.stdin is not None:
            process.stdin.close()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass
        if process.poll() is None:
            process.kill()
        process.wait(timeout=5)
        if process.stdin is not None and not process.stdin.closed:
            process.stdin.close()

    def start_publisher(self, name):
        self.publishers[name] = self.spawn(
            [FFMPEG, "-nostdin", "-v", "error", "-re", "-f", "lavfi", "-i", "testsrc2=size=160x96:rate=10",
             "-c:v", "libx264", "-threads", "1", "-preset", "ultrafast", "-tune", "zerolatency",
             "-g", "10", "-sc_threshold", "0", "-b:v", "200k", "-maxrate", "200k", "-bufsize", "400k",
             "-f", "rtsp", "-rtsp_transport", "tcp", f"rtsp://{LOOPBACK}:{self.rtsp_port}/{name}"],
            f"{name}-publisher.log",
        )

    def start_service(self, name, budget=20_000_000):
        self.service_log = f"{name}.log"
        self.service = self.spawn(
            [sys.executable, "-B", str(Path(__file__).resolve()), "record", str(self.archive),
             str(self.relay.server_address[1]), str(self.rtsp_port), str(budget)],
            self.service_log, control=True,
        )

    def log(self, name):
        return (self.root / name).read_text(encoding="utf-8", errors="replace")

    def wait_for(self, condition, description, timeout=18):
        deadline = monotonic() + timeout
        while monotonic() < deadline:
            if condition():
                return
            sleep(0.05)
        logs = "".join(f"\n{path.name}:\n{path.read_text(errors='replace')[-3500:]}"
                       for path in sorted(self.root.glob("*.log")))
        self.fail(f"Timed out waiting for {description}.{logs}")

    def send(self, command):
        self.service.stdin.write(f"{command}\n".encode("ascii"))
        self.service.stdin.flush()

    def stop_service(self, signum):
        if os.name == "nt":
            self.send(signum.name)
        else:
            self.service.send_signal(signum)
        self.assertEqual(self.service.wait(timeout=14), 0, self.log(self.service_log))
        self.assertIn("Stopped ingestion", self.log(self.service_log))
        if signum == signal.SIGINT and os.name == "nt":
            self.assertIn("fixture sent Ctrl+C to its private console", self.log(self.service_log))

    def files(self, name):
        return list((self.archive / name / "finalized").glob("*.mp4"))

    def launches(self):
        return Counter(line.split()[3] for line in self.log(self.service_log).splitlines()
                       if line.startswith("fixture recorder started "))

    def assert_playable(self, paths):
        for path in paths:
            subprocess.run([FFMPEG, "-v", "error", "-xerror", "-i", str(path), "-f", "null", "-"],
                           check=True, capture_output=True, timeout=5)

    def test_disconnect_stall_kill_and_application_restart(self):
        self.start_service("first")
        names = ("camera-1", "camera-2")
        self.wait_for(lambda: all(self.files(name) for name in names), "both cameras to publish")
        saved = {path: hashlib.sha256(path.read_bytes()).digest() for name in names for path in self.files(name)}
        outcomes = []

        def expect_peer_progress(previous):
            self.wait_for(lambda: len(self.files("camera-2")) > previous, "healthy peer to publish")
            self.assertEqual(self.launches()["camera-2"], 1)

        before = len(self.files("camera-2"))
        self.reap(self.publishers["camera-1"])
        self.wait_for(lambda: "camera-1 unavailable: FFmpeg exited" in self.log(self.service_log),
                      "publisher disconnect to be detected")
        expect_peer_progress(before)
        before = len(self.files("camera-1"))
        restored = monotonic()
        self.start_publisher("camera-1")
        self.wait_for(lambda: len(self.files("camera-1")) > before, "publication after publisher reconnect")
        outcomes.append(("publisher reconnect to publication", monotonic() - restored))

        before = len(self.files("camera-2"))
        started = monotonic()
        self.relay.stall.set()
        self.wait_for(lambda: "camera-1 unavailable: no video progress" in self.log(self.service_log),
                      "open-socket frame stall to be detected")
        outcomes.append(("stall to retry log", monotonic() - started))
        expect_peer_progress(before)
        before = len(self.files("camera-1"))
        self.relay.stall.clear()
        self.wait_for(lambda: len(self.files("camera-1")) > before, "publication after relay unstall")

        before = len(self.files("camera-2"))
        before_launch = self.launches()["camera-1"]
        self.send("deny-publication")
        self.wait_for(lambda: "camera-1 unavailable: recording storage unavailable" in self.log(self.service_log)
                      and self.launches()["camera-1"] > before_launch, "recovery from a write failure")
        expect_peer_progress(before)
        before = len(self.files("camera-1"))
        self.wait_for(lambda: len(self.files("camera-1")) > before, "publication after the write failure")

        # Kill the recorder after it has closed a segment and opened its successor.
        before = len(self.files("camera-2"))
        before_launch = self.launches()["camera-1"]
        self.send("kill-camera-1")
        self.wait_for(lambda: "fixture killed camera-1" in self.log(self.service_log)
                      and self.launches()["camera-1"] > before_launch, "replacement for killed recorder")
        expect_peer_progress(before)
        self.stop_service(signal.SIGINT)
        previous = {path: hashlib.sha256(path.read_bytes()).digest()
                    for name in names for path in self.files(name)}
        self.assertGreaterEqual(len(previous), len(saved) + 2)
        self.assertTrue(all(previous[path] == digest for path, digest in saved.items()))
        staged = set((self.archive / "camera-1" / ".staging").glob("*/*.mp4"))
        self.assertTrue(staged, "forced termination should leave an unpublished active segment")
        self.assert_playable(previous)

        self.start_service("second")
        self.wait_for(lambda: all(set(self.files(name)) - previous.keys() for name in names),
                      "new recordings after application restart")
        self.stop_service(signal.SIGTERM)
        self.assertTrue(all(hashlib.sha256(path.read_bytes()).digest() == digest
                            for path, digest in previous.items()))
        self.assertTrue(all(path.is_file() for path in staged))
        new_files = {path for name in names for path in self.files(name)} - previous.keys()
        self.assertFalse(any(path.name.startswith(old.parent.name) for old in staged for path in new_files))
        self.assert_playable(new_files)
        print(f"Loopback fault timing (s): {[(label, round(elapsed, 3)) for label, elapsed in outcomes]}; "
              f"{len(previous)} pre-restart and {len(new_files)} post-restart clips decoded")

    def test_budget_overshoot_and_latched_pause(self):
        samples = []
        for attempt, limit in enumerate((30_000, 80_000), start=1):
            self.archive = self.root / f"budget-{attempt}"
            self.archive.mkdir()
            self.start_service(f"budget-{attempt}", 2 * limit)
            self.wait_for(lambda: self.log(self.service_log).count("recording paused until restart") == 2,
                          "both camera budget pauses")
            self.assertIn("camera recording byte budget reached", self.log(self.service_log))
            before = self.launches()
            sleep(5.1)
            self.assertEqual(self.launches(), before)
            self.assertEqual(before, {"camera-1": 1, "camera-2": 1})
            self.stop_service(signal.SIGTERM)
            for name in ("camera-1", "camera-2"):
                size = sum(path.stat().st_size for path in (self.archive / name).rglob("*") if path.is_file())
                self.assertGreaterEqual(size, limit)
                self.assertLessEqual(size - limit, 100_000, "unexpected fixture storage overshoot")
                samples.append((limit, name, size, size - limit))
                self.assertTrue(self.files(name))
                self.assert_playable(self.files(name))
        print(f"Budget samples (limit, camera, final bytes, overshoot): {samples}; "
              f"maximum overshoot {max(sample[3] for sample in samples)} bytes")


if __name__ == "__main__":
    if len(sys.argv) == 6 and sys.argv[1] == "record":
        raise SystemExit(run_test_service(Path(sys.argv[2]), *map(int, sys.argv[3:])))
    unittest.main()
