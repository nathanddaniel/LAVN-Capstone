"""Loopback RTSP recording fault drills for SYS-3, NET-3 and STO-1."""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import ctypes
import errno
import hashlib
import logging
import os
from pathlib import Path
from secrets import token_urlsafe
import select
import shutil
import signal
import socket
import socketserver
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic, perf_counter_ns, sleep
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from camera_config import Camera
import ingest_cameras
from live_recording_index import LiveRecordingIndex
import recording
from recording_catalog import CatalogBusy, QueryBudgetExceeded, RecordingCatalog
from recording_decoder import verify_decoded_target
from recording_index import INDEX_ALLOWANCE, RecordingIndex, ValidationState
import recording_http
from recording_http import DevelopmentGrant, _Handler
from recording_media import AuthorizationDecision, RecordingMediaAccess, SeekDomain, SeekRequest, plan_seek
from recording_packet_seek import resolve_packet_seek
from test_recording_http import media_path, request, running_server, sign_in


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


def run_test_service(root, first_port, second_port, budget, indexing=False, *, rtsp_userinfo="", observe_launch=None,
                     experimental_recovery=None):
    """Run the real supervisor with injected loopback cameras and a test control pipe."""
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    recording.SEGMENT_SECONDS = 2
    store = recording.RecordingStore(recording.RecordingConfig(root, budget, 1), FFPROBE)
    cameras = [Camera(f"camera-{index}", f"rtsp://{rtsp_userinfo}{LOOPBACK}:{port}/camera-{index}")
               for index, port in enumerate((first_port, second_port), start=1)]
    children = {}
    popen = subprocess.Popen
    publish_next = recording.RecordingSession.publish_next
    deny_publication = Event()
    release_recovery = Event()
    if os.name == "nt":
        # The test service has its own console, separate from the caller.
        ctypes.windll.kernel32.SetConsoleCtrlHandler(None, False)

    def track_recorder(command, **kwargs):
        if observe_launch is not None:
            observe_launch(command, kwargs)
        child = popen(command, **kwargs)
        if "-progress" in command:
            name = kwargs["cwd"].parents[1].name
            children[name] = child
            logging.info("fixture recorder started %s %d", name, child.pid)
        elif indexing and "-show_packets" in command:
            kind = "recovery" if "-enable_drefs" in command else "publication"
            path = Path(command[-1])
            name = path.name if kind == "recovery" else f"{path.parent.name}-{path.name}"
            logging.info("fixture %s probe %s", kind, name)
        return child

    def control():
        for line in sys.stdin:
            operation = line.strip()
            if operation == "kill-camera-1":
                children["camera-1"].kill()
                logging.info("fixture killed camera-1")
            elif operation == "deny-publication":
                deny_publication.set()
            elif operation == "release-recovery":
                release_recovery.set()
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
    options = {"capacity": 2} if indexing == 2 else {}
    index_worker = (LiveRecordingIndex(store, [camera.name for camera in cameras], retry_s=0.2, **options)
                    if indexing else None)
    original_register = RecordingIndex.register_publication
    original_probe = RecordingIndex._probe
    held_probe = False

    def time_registration(index, publication):
        started = perf_counter_ns()
        result = original_register(index, publication)
        logging.info("fixture SQLite registration %.3f", (perf_counter_ns() - started) / 1e6)
        return result

    def hold_first_recovery_probe(index, path, size):
        nonlocal held_probe
        if indexing == 2 and not held_probe:
            held_probe = True
            started = monotonic()
            logging.info("fixture historical probe held")
            if not release_recovery.wait(20):
                raise TimeoutError("fixture did not release historical probe")
            logging.info("fixture historical probe released %.3f", monotonic() - started)
        return original_probe(index, path, size)

    with patch.object(ingest_cameras.subprocess, "Popen", side_effect=track_recorder), \
            patch.object(recording.RecordingSession, "publish_next", simulate_write_failure), \
            patch.object(RecordingIndex, "register_publication", time_registration), \
            patch.object(RecordingIndex, "_probe", hold_first_recovery_probe):
        return ingest_cameras.run_workers(FFMPEG, cameras, store=store, index_worker=index_worker,
                                          experimental_recovery=experimental_recovery)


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

    def spawn(self, command, filename, *, control=False, env=None):
        options = {"env": env}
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

    def start_service(self, name, budget=20_000_000, *, indexing=False, recovery_headroom=None):
        self.service_log = f"{name}.log"
        self.service = self.spawn(
            [sys.executable, "-B", str(Path(__file__).resolve()), "record", str(self.archive),
             str(self.relay.server_address[1]), str(self.rtsp_port), str(budget), str(int(indexing)),
             *([] if recovery_headroom is None else [str(recovery_headroom)])],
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
        self.assertFalse((self.archive / ".index").exists())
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

    def test_live_index_survives_corruption_lock_and_camera_reconnect(self):
        names = ("camera-1", "camera-2")
        database = self.archive / ".index" / "recordings.sqlite3"
        database.parent.mkdir()
        database.write_bytes(b"synthetic corrupt SQLite file")
        self.start_service("corrupt-index", indexing=True)
        self.wait_for(lambda: "Recording index degraded (open:" in self.log(self.service_log),
                      "visible corrupt database failure")
        self.wait_for(lambda: all(self.files(name) for name in names), "both cameras publish with a corrupt index")
        self.assertEqual(self.launches(), dict.fromkeys(names, 1))
        started = monotonic()
        self.stop_service(signal.SIGTERM)
        corrupt_shutdown = monotonic() - started
        self.assertIn("Recording index incomplete at shutdown", self.log(self.service_log))
        recovered_paths = {path.relative_to(self.archive).as_posix() for name in names for path in self.files(name)}
        self.assertEqual(database.read_bytes(), b"synthetic corrupt SQLite file")
        database.unlink()

        def catalog():
            try:
                with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=0)) as db:
                    return {row[0]: row[1:] for row in db.execute(
                        "SELECT relative_path, session_id, published_utc_us, capture_start_utc_us, "
                        "timestamp_confidence, validation_state FROM recordings"
                    )}
            except sqlite3.OperationalError:
                return {}

        self.start_service("live-index", indexing=2)
        self.wait_for(lambda: "fixture historical probe held" in self.log(self.service_log),
                      "historical probe to be held")
        self.wait_for(lambda: all(sum(path.relative_to(self.archive).as_posix() not in recovered_paths
                                      for path in self.files(name)) >= 2 for name in names),
                      "both cameras to publish twice during slow reconciliation")
        self.assertNotIn("fixture historical probe released", self.log(self.service_log))
        self.assertEqual(self.launches(), dict.fromkeys(names, 1))
        self.send("release-recovery")
        self.wait_for(lambda: "queue full; dropped notifications will be reconciled" in self.log(self.service_log),
                      "visible live queue overflow")
        self.wait_for(lambda: recovered_paths <= catalog().keys(), "restart recovers missed recordings")
        self.wait_for(lambda: "Recording index reconciliation finished" in self.log(self.service_log),
                      "overflow recovery to finish before testing a live registration lock")
        self.wait_for(lambda: any(row[1] is not None for row in catalog().values()), "live SQLite registration")
        self.assertTrue(all(row[2:] == (None, "unknown", "valid") for row in catalog().values()))
        for name in names:
            self.wait_for(lambda: any(path.startswith(name + "/") and row[1] is not None
                                      for path, row in catalog().items()), f"{name} live registration")
            live_path = next(path for path, row in catalog().items()
                             if path.startswith(name + "/") and row[1] is not None)
            basename = Path(live_path).name
            history = self.log(self.service_log)
            self.assertIn(f"fixture publication probe {basename}", history)
            self.assertNotIn(f"fixture recovery probe {Path(live_path).name}", history)

        with closing(sqlite3.connect(database)) as lock:
            lock.execute("BEGIN IMMEDIATE")
            before = {path.relative_to(self.archive).as_posix() for name in names for path in self.files(name)}
            held_at = monotonic()
            self.wait_for(lambda: "degraded (registration:" in self.log(self.service_log), "visible SQLite lock error")
            self.wait_for(lambda: all(any(path.relative_to(self.archive).as_posix() not in before
                                          for path in self.files(name)) for name in names),
                          "both cameras publish under SQLite lock")
            self.assertEqual(self.launches(), dict.fromkeys(names, 1))
            missed = {path.relative_to(self.archive).as_posix() for name in names for path in self.files(name)} - before
            self.assertTrue(missed - catalog().keys())
        unlocked = monotonic()
        self.wait_for(lambda: missed <= catalog().keys(), "catch-up after unlocking")
        catch_up = monotonic() - unlocked
        sessions = {row[0] for path, row in catalog().items() if path.startswith("camera-1/")}
        self.reap(self.publishers["camera-1"])
        self.wait_for(lambda: "camera-1 unavailable:" in self.log(self.service_log), "camera-1 retry")
        self.start_publisher("camera-1")
        self.wait_for(lambda: any(row[0] not in sessions and row[1] is not None for path, row in catalog().items()
                                  if path.startswith("camera-1/")), "indexed reconnect session")
        self.assertEqual(self.launches()["camera-2"], 1)

        self.reap(self.publishers["camera-1"])
        self.wait_for(lambda: self.log(self.service_log).count("camera-1 unavailable:") >= 2,
                      "camera-1 retry at shutdown")
        before_shutdown = {path.relative_to(self.archive).as_posix() for name in names for path in self.files(name)}
        with closing(sqlite3.connect(database)) as lock:
            lock.execute("BEGIN IMMEDIATE")
            started = monotonic()
            self.stop_service(signal.SIGTERM)
            locked_shutdown = monotonic() - started
            self.assertLess(locked_shutdown, 8)
        self.assertTrue(all((self.archive / path).is_file() for path in before_shutdown))
        service_log = self.log(self.service_log).splitlines()
        durations = [float(line.rsplit(" ", 1)[-1]) for line in service_log
                     if line.startswith("fixture SQLite registration ")]
        held = next(float(line.rsplit(" ", 1)[-1]) for line in service_log
                    if line.startswith("fixture historical probe released "))
        self.assertGreaterEqual(len(durations), 3)
        print(f"Indexed RTSP: corrupt-index shutdown {corrupt_shutdown:.3f} s; "
              f"lock held {unlocked - held_at:.3f} s with {len(missed)} new MP4s, catch-up {catch_up:.3f} s; "
              f"locked shutdown during camera retry {locked_shutdown:.3f} s; "
              f"two recordings per camera during a {held:.3f} s held probe with queue capacity 2; "
              f"{len(durations)} successful registration calls {min(durations):.3f}–{max(durations):.3f} ms")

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

    def test_slow_catalog_read_does_not_block_either_camera(self):
        names = ("camera-1", "camera-2")
        self.start_service("slow-catalog", indexing=True)
        self.wait_for(lambda: all(self.files(name) for name in names), "both cameras to publish")
        self.wait_for(lambda: self.log(self.service_log).count("fixture SQLite registration") >= 2,
                      "initial index commits")
        catalog = RecordingCatalog(self.archive, camera_ids=names)
        snapshot_open, release = Event(), Event()

        def hold_snapshot(db):
            db.execute("SELECT count(*) FROM recordings").fetchone()
            snapshot_open.set()
            if not release.wait(12):
                raise AssertionError("fixture did not release the catalog snapshot")

        with ThreadPoolExecutor(max_workers=1) as pool:
            held = pool.submit(catalog._read, hold_snapshot)
            try:
                self.assertTrue(snapshot_open.wait(3))
                started = monotonic()
                before = {name: set(self.files(name)) for name in names}
                self.wait_for(lambda: all(set(self.files(name)) - before[name] for name in names),
                              "both cameras to publish during a held SQLite read", timeout=8)
                elapsed = monotonic() - started
                self.assertFalse(held.done())
                self.assertEqual(self.launches(), dict.fromkeys(names, 1))
                new = {path.relative_to(self.archive).as_posix() for name in names
                       for path in set(self.files(name)) - before[name]}
            finally:
                release.set()
            with self.assertRaises(QueryBudgetExceeded):
                held.result(timeout=3)
        def caught_up():
            try:
                indexed = {item.identity.relative_path for name in names
                           for item in catalog.list_recordings(name).items}
            except CatalogBusy:
                return False
            return new <= indexed

        self.wait_for(caught_up, "the index to catch up after release")
        self.stop_service(signal.SIGTERM)
        print(f"Catalog held an open read snapshot for {elapsed:.3f} s while both loopback cameras published")

    def test_packet_inspection_does_not_block_either_camera_or_indexer(self):
        def operation(opened):
            plan = plan_seek(opened.descriptor, SeekRequest(SeekDomain.SEGMENT_RELATIVE, 0))
            return lambda: resolve_packet_seek(opened, plan, ffprobe=FFPROBE)

        self.check_media_isolation(operation, "packet inspections")

    def test_decoder_verification_does_not_block_either_camera_or_indexer(self):
        def operation(opened):
            plan = plan_seek(opened.descriptor, SeekRequest(SeekDomain.SEGMENT_RELATIVE, 200_000))
            resolution = resolve_packet_seek(opened, plan, ffprobe=FFPROBE)

            def decode():
                result = verify_decoded_target(opened, resolution, ffmpeg=FFMPEG)
                self.assertEqual(result.actual_target_pts, resolution.target_pts)
                return result

            return decode

        self.check_media_isolation(operation, "target decodes")

    def test_http_delivery_does_not_block_either_camera_or_indexer(self):
        names = ("camera-1", "camera-2")
        self.start_service("http-media", indexing=True)
        self.wait_for(lambda: self.log(self.service_log).count("fixture SQLite registration") >= 2,
                      "initial index commits")
        catalog = RecordingCatalog(self.archive, camera_ids=names)

        def inventory():
            try:
                return {name: {entry.identity for entry in catalog.list_recordings(name).items
                               if entry.validation is ValidationState.VALID} for name in names}
            except CatalogBusy:
                return {}

        initial = {}

        def ready_inventory():
            initial.update(inventory())
            return all(initial.get(name) for name in names)

        self.wait_for(ready_inventory, "an indexed recording from each camera")
        selected = min(initial[names[0]], key=lambda identity: (identity.session_id, identity.segment_seq))
        ready, release = Event(), Event()
        original_write = _Handler._write

        def pause(handler, data):
            original_write(handler, data)
            if not ready.is_set():
                ready.set()
                release.wait(9)

        token = token_urlsafe(32)
        grant = DevelopmentGrant(recordings=frozenset({selected}))
        with running_server(catalog, grant, token) as server, ThreadPoolExecutor(max_workers=1) as pool:
            auth = sign_in(server, token)
            with patch.object(_Handler, "_write", pause), patch.object(recording_http, "CHUNK_BYTES", 4096):
                delivery = pool.submit(request, server, "GET", media_path(selected), auth, timeout=12)
                try:
                    self.assertTrue(ready.wait(3))
                    started = monotonic()
                    before = inventory()
                    self.assertTrue(all(before.get(name) for name in names))

                    def published():
                        current = inventory()
                        return all(current.get(name, set()) - before[name] for name in names)

                    self.wait_for(published, "both cameras to finalize and index during the HTTP response", timeout=8)
                    elapsed = monotonic() - started
                    self.assertFalse(delivery.done())
                    self.assertEqual(self.launches(), dict.fromkeys(names, 1))
                finally:
                    release.set()
                status, headers, body = delivery.result(6)
                self.assertEqual((status, headers["Content-Type"], body[4:8]), (200, "video/mp4", b"ftyp"))
                self.assertEqual(int(headers["Content-Length"]), len(body))
                self.assertGreater(len(body), 4096)
        self.stop_service(signal.SIGTERM)
        print(f"Both loopback cameras finalized and indexed in {elapsed:.3f} s during a held HTTP MP4 response")

    def check_media_isolation(self, operation, label):
        names = ("camera-1", "camera-2")
        self.start_service("held-media", indexing=True)
        self.wait_for(lambda: self.log(self.service_log).count("fixture SQLite registration") >= 2,
                      "initial index commits")
        catalog = RecordingCatalog(self.archive, camera_ids=names)

        def valid_identities(name):
            try:
                return {item.identity for item in catalog.list_recordings(name).items
                        if item.validation is ValidationState.VALID}
            except CatalogBusy:
                return set()

        before = {}

        def initial_records():
            before.update((name, valid_identities(name)) for name in names)
            return all(before.values())

        self.wait_for(initial_records, "a valid indexed recording from each camera")
        access = RecordingMediaAccess(catalog, authorize=lambda *_: AuthorizationDecision.ALLOW)
        selected = min(before[names[0]], key=lambda identity: (identity.session_id, identity.segment_seq))
        inspecting, stop = Event(), Event()
        samples = []

        def inspect(opened):
            run = operation(opened)
            while not stop.is_set():
                samples.append(run())
                inspecting.set()

        with access.open_recording(selected, object()) as opened, ThreadPoolExecutor(max_workers=1) as pool:
            task = pool.submit(inspect, opened)
            started = monotonic()
            try:
                self.wait_for(lambda: inspecting.is_set() or task.done(), f"the first of the {label}", timeout=6)
                if task.done():
                    task.result()
                self.wait_for(initial_records, "a fresh index baseline during inspection", timeout=3)
                self.wait_for(lambda: task.done() or all(valid_identities(name) - before[name] for name in names),
                              f"both cameras to finalize and index during {label}", timeout=8)
                self.assertFalse(task.done())
            finally:
                stop.set()
                task.result(timeout=6)
            elapsed = monotonic() - started
            self.assertEqual(self.launches(), dict.fromkeys(names, 1))
            self.assertEqual(opened._media_stream().read(8)[4:8], b"ftyp")
            self.assertGreaterEqual(len(samples), 2)
            self.assertTrue(all(sample.identity == selected for sample in samples))
        self.stop_service(signal.SIGTERM)
        print(f"Both loopback cameras finalized and indexed new segments in {elapsed:.3f} s "
              f"during {len(samples)} {label} of an older MP4")


if __name__ == "__main__":
    if len(sys.argv) in (7, 8) and sys.argv[1] == "record":
        recovery = None
        if len(sys.argv) == 8:
            from retention_maintenance import ExperimentalBudgetRecovery

            recovery = ExperimentalBudgetRecovery(int(sys.argv[7]), INDEX_ALLOWANCE + 2 * 1024 * 1024, 0.25)
        raise SystemExit(run_test_service(Path(sys.argv[2]), *map(int, sys.argv[3:7]), experimental_recovery=recovery))
    unittest.main()
