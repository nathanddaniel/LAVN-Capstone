"""Loopback HTTP checks using disposable H.264 recordings."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, contextmanager, redirect_stderr
from dataclasses import replace
import gc
from http import client
import io
import json
import os
from pathlib import Path
from secrets import token_urlsafe
import shutil
import socket
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic, sleep
import unittest
from unittest.mock import patch

import test_recording_media as fixtures
from recording import PublishedRecording, StructuralEvidence, file_snapshot
import recording_http as http
from recording_index import SegmentId
from recording_media import OpenedRecording, RecordingChanged


def media_path(identity):
    return "/api/media/" + "/".join(map(str, identity.key()))


@contextmanager
def running_server(catalog, grant, token, **options):
    with http.RecordingHTTPServer(catalog, grant, token, **options) as server:
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
        worker.start()
        try:
            yield server
        finally:
            server.shutdown()
            worker.join()


def request(server, method, path, headers=None, *, timeout=5):
    with closing(client.HTTPConnection(*server.server_address, timeout=timeout)) as connection:
        connection.request(method, path, headers=headers or {})
        response = connection.getresponse()
        return response.status, dict(response.getheaders()), response.read()


def sign_in(server, token):
    status, headers, _ = request(server, "POST", "/api/session",
                                 {"Authorization": f"Bearer {token}", "Origin": server.origin})
    if status != 200:
        raise AssertionError("fixture sign-in failed")
    return {"Cookie": headers["Set-Cookie"].split(";", 1)[0]}


@unittest.skipUnless(fixtures.FFMPEG, "FFmpeg required for the generated MP4 fixture")
class RecordingHTTPTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with TemporaryDirectory(prefix="lavn-http-source-") as root:
            source = Path(root) / "source.mp4"
            subprocess.run([fixtures.FFMPEG, "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=128x96:r=10:d=10",
                            "-an", "-c:v", "libx264", "-g", "10", "-sc_threshold", "0", "-bf", "2", str(source)],
                           check=True, capture_output=True, timeout=20)
            cls.contents = source.read_bytes()

    def setUp(self):
        self.fixture = fixtures.RecordingMediaTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.identity = self.fixture.identity
        self.other = SegmentId(fixtures.CAM2, fixtures.SESSION_A, 0)
        self.token = token_urlsafe(32)
        self.publish(self.identity, self.contents)

    def publish(self, identity, contents):
        path = self.fixture.root / identity.relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(contents)
        self.fixture.index.register_publication(PublishedRecording(
            *identity.key(), identity.relative_path, f"segment-{identity.segment_seq:06d}.mp4,4,14\n", 123,
            StructuralEvidence(10_000_000, file_snapshot(path.lstat())),
        ))

    def server(self, grant=None, **options):
        return running_server(self.fixture.reader, grant or http.DevelopmentGrant(frozenset({fixtures.CAM1})),
                              self.token, **options)

    def wait_for_slots(self, server, count=2):
        deadline = monotonic() + 3
        while monotonic() < deadline:
            acquired = []
            try:
                for _ in range(count):
                    slot = server.media._slots.acquire(blocking=False)
                    if not slot:
                        break
                    acquired.append(slot)
                if len(acquired) == count:
                    return
            finally:
                for _ in acquired:
                    server.media._slots.release()
            sleep(0.02)
        self.fail("media slots did not become available")

    def test_loopback_authentication_origin_and_path_privacy(self):
        with self.server() as server, redirect_stderr(io.StringIO()) as log:
            self.assertEqual(server.server_address[0], "127.0.0.1")
            self.assertEqual(request(server, "GET", "/")[0], 200)
            route = media_path(self.identity)
            missing = media_path(replace(self.identity, segment_seq=50))
            for target in (route, missing, "/api/cameras", f"/api/cameras/{fixtures.CAM1}/recordings"):
                status, headers, body = request(server, "GET", target, {"Range": "bytes=0-1"})
                self.assertEqual((status, json.loads(body)), (401, {"error": "authentication_required"}))
                self.assertNotIn("Content-Range", headers)
            for headers in ({"Authorization": f"Bearer {self.token}"}, {"Origin": server.origin}):
                self.assertIn(request(server, "POST", "/api/session", headers)[0], (401, 403))
            auth = sign_in(server, self.token)
            for origin_headers in ({"Host": "untrusted.invalid"}, {"Origin": "http://127.0.0.1:9"},
                                   {"Sec-Fetch-Site": "same-site"}):
                status, _, body = request(server, "GET", route, auth | origin_headers)
                self.assertEqual((status, json.loads(body)), (403, {"error": "origin_denied"}))
            denied = media_path(self.other)
            self.publish(self.other, self.contents)
            for target in (denied, media_path(replace(self.other, segment_seq=99)),
                           f"/api/cameras/{fixtures.CAM2}/recordings"):
                status, headers, body = request(server, "GET", target, auth)
                self.assertEqual((status, json.loads(body)), (403, {"error": "access_denied"}))
                self.assertNotIn("Access-Control-Allow-Origin", headers)
                self.assertNotIn(str(self.fixture.root).encode(), body)
                self.assertNotIn(self.token.encode(), body)
            self.assertEqual(log.getvalue(), "")

    def test_discovery_pagination_and_restricted_recording_grant(self):
        second = replace(self.identity, segment_seq=1)
        self.publish(second, self.contents)
        route = f"/api/cameras/{fixtures.CAM1}/recordings"
        with self.server() as server:
            auth = sign_in(server, self.token)
            self.assertEqual(json.loads(request(server, "GET", "/api/cameras", auth)[2]),
                             {"cameras": [fixtures.CAM1]})
            _, _, data = request(server, "GET", route + "?limit=1", auth)
            first = json.loads(data)
            from urllib.parse import urlencode
            _, _, data = request(server, "GET", route + "?" + urlencode({"limit": 1, "cursor": first["next_cursor"]}), auth)
            entry, = json.loads(data)["items"]
            self.assertNotEqual(first["items"][0]["identity"], entry["identity"])
            self.assertEqual(entry["capture"], {"confidence": "unknown", "provenance": "unavailable",
                                                "start_utc_us": None, "end_utc_us": None})
            self.assertEqual(entry["published_utc_us"], 123)
            self.assertNotIn("relative_path", entry)
            for suffix in ("?limit=21", "?limit=1&limit=2", "?cursor=bad"):
                self.assertEqual(request(server, "GET", route + suffix, auth)[0], 400)
            self.assertEqual(request(server, "GET", media_path(self.identity) + "0", auth)[0], 400)
        with self.server(http.DevelopmentGrant(recordings=frozenset({second}))) as server:
            auth = sign_in(server, self.token)
            entry, = json.loads(request(server, "GET", route, auth)[2])["items"]
            self.assertEqual(entry["identity"]["segment_seq"], "1")
            for identity in (self.identity, replace(self.identity, segment_seq=99)):
                self.assertEqual(request(server, "GET", media_path(identity), auth)[0], 403)
            self.assertEqual(request(server, "GET", media_path(second), auth)[0], 200)

    def test_full_head_ranges_and_boundary_errors(self):
        with self.server() as server:
            auth = sign_in(server, self.token)
            route, size = media_path(self.identity), len(self.contents)
            status, headers, payload = request(server, "GET", route, auth)
            self.assertEqual((status, payload), (200, self.contents))
            self.assertEqual((headers["Content-Type"], headers["Accept-Ranges"], headers["Content-Length"]),
                             ("video/mp4", "bytes", str(size)))
            self.assertNotIn("Content-Range", headers)
            status, headers, payload = request(server, "HEAD", route, auth | {"Range": "bytes=0-1"})
            self.assertEqual((status, headers["Content-Length"], payload), (200, str(size), b""))
            self.assertNotIn("Content-Range", headers)
            for raw, start, end in (("bytes=6-10", 6, 11), ("bytes=6-", 6, size),
                                    ("bytes=-5", size - 5, size), (f"bytes={size - 1}-{size + 9}", size - 1, size),
                                    (f"bytes=-{size + 1}", 0, size)):
                with self.subTest(raw=raw):
                    status, headers, payload = request(server, "GET", route, auth | {"Range": raw})
                    self.assertEqual((status, payload), (206, self.contents[start:end]))
                    self.assertEqual((headers["Content-Range"], headers["Content-Length"]),
                                     (f"bytes {start}-{end - 1}/{size}", str(end - start)))
            for raw, expected in (("bytes=bad", 400), ("bytes=-", 400), ("bytes=0-1,2-3", 416),
                                  ("items=0-2", 416), (f"bytes={size}-", 416), ("bytes=9-8", 416), ("bytes=-0", 416)):
                status, headers, _ = request(server, "GET", route, auth | {"Range": raw})
                self.assertEqual(status, expected)
                self.assertEqual(headers.get("Content-Range"), f"bytes */{size}" if expected == 416 else None)
            self.assertEqual(request(server, "GET", route, auth | {"If-Range": '"unknown"', "Range": "bytes=0-1"})[0], 200)

    def test_invalid_missing_unverified_and_changed_recordings(self):
        route = media_path(self.identity)
        with self.server() as server:
            auth = sign_in(server, self.token)
            for state, code, label in (("invalid", 409, "recording_invalid"), ("missing", 404, "recording_missing"),
                                       ("unverified", 409, "recording_unverified")):
                self.fixture.set_state(state)
                status, headers, data = request(server, "GET", route, auth | {"Range": "bytes=0-1"})
                self.assertEqual((status, json.loads(data)), (code, {"error": label}))
                self.assertNotIn("Content-Range", headers)
            self.fixture.set_state("valid")
            path = self.fixture.root / self.identity.relative_path
            path.write_bytes(self.contents + b"change")
            status, _, data = request(server, "GET", route, auth)
            self.assertEqual((status, json.loads(data)), (409, {"error": "recording_changed"}))
            self.wait_for_slots(server)

    def test_held_transfer_uses_managed_stream_without_sqlite_or_path_reopen(self):
        ready, release = Event(), Event()
        original_headers, original_open = http._Handler._headers, Path.open

        def pause(handler, status, kind, *args):
            original_headers(handler, status, kind, *args)
            if kind == "video/mp4":
                ready.set()
                release.wait(3)

        def guard(path, *args, **kwargs):
            if path.suffix == ".mp4":
                raise AssertionError("media path reopened")
            return original_open(path, *args, **kwargs)

        with self.server() as server, ThreadPoolExecutor(max_workers=1) as pool:
            auth = sign_in(server, self.token)
            with patch.object(http._Handler, "_headers", pause), patch.object(Path, "open", guard):
                pending = pool.submit(request, server, "GET", media_path(self.identity), auth)
                try:
                    self.assertTrue(ready.wait(3))
                    with closing(sqlite3.connect(self.fixture.index.database_path, timeout=0)) as lock:
                        lock.execute("BEGIN EXCLUSIVE")
                        release.set()
                        self.assertEqual(pending.result(4)[2], self.contents)
                finally:
                    release.set()
            self.wait_for_slots(server)

    def test_disconnect_and_deadline_release_slots(self):
        large = replace(self.identity, segment_seq=1)
        pad = 12 * 1024 * 1024
        self.publish(large, self.contents + pad.to_bytes(4, "big") + b"free" + bytes(pad - 8))
        for disconnect in (True, False):
            with self.subTest(disconnect=disconnect), self.server(request_timeout=0.8) as server:
                auth = sign_in(server, self.token)
                with closing(socket.create_connection(server.server_address, timeout=3)) as conn:
                    conn.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1024)
                    raw = (f"GET {media_path(large)} HTTP/1.1\r\nHost: {server.origin[7:]}\r\n"
                           f"Cookie: {auth['Cookie']}\r\n\r\n").encode("ascii")
                    started = monotonic()
                    conn.sendall(raw)
                    self.assertIn(b"200 OK", conn.recv(64))
                    if disconnect:
                        conn.shutdown(socket.SHUT_RDWR)
                    self.wait_for_slots(server)
                    self.assertLess(monotonic() - started, 2.4)
                self.assertEqual(request(server, "GET", media_path(self.identity), auth)[0], 200)

    def test_http_worker_cap_and_absolute_header_deadline(self):
        with self.server(request_timeout=1.0) as server, ExitStack() as connections:
            started = monotonic()
            for _ in range(http.MAX_REQUESTS):
                conn = connections.enter_context(socket.create_connection(server.server_address, timeout=2))
                conn.sendall(b"GET / HTTP/1.1\r\nHost:")
            deadline = started + 0.7
            while monotonic() < deadline:
                if not server._request_slots.acquire(blocking=False):
                    break
                server._request_slots.release()
                sleep(0.01)
            self.assertEqual(request(server, "GET", "/")[0], 503)
            last = conn
            while monotonic() - started < 1.8:
                try:
                    last.sendall(b"x")
                    sleep(0.03)
                except OSError:
                    break
            last.settimeout(0.4)
            try:
                self.assertEqual(last.recv(16), b"")
            except (ConnectionAbortedError, ConnectionResetError):
                pass
            self.assertEqual(request(server, "GET", "/")[0], 200)

    def test_media_open_cap_and_repeated_http_handle_count(self):
        route = media_path(self.identity)
        with self.server() as server:
            auth = sign_in(server, self.token)
            with server.media.open_recording(self.identity, server._context), server.media.open_recording(
                    self.identity, server._context):
                status, _, data = request(server, "GET", route, auth | {"Range": "bytes=0-3"})
                self.assertEqual((status, json.loads(data)), (503, {"error": "media_busy"}))
            for _ in range(3):
                self.assertEqual(request(server, "GET", route, auth)[0], 200)
            self.wait_for_slots(server)
            gc.collect()
            before = fixtures.process_handles()
            started = monotonic()
            for _ in range(20):
                self.assertEqual(request(server, "GET", route, auth | {"Range": "bytes=0-31"})[2], self.contents[:32])
            elapsed = monotonic() - started
            self.wait_for_slots(server)
            gc.collect()
            after = fixtures.process_handles()
            if before is not None:
                self.assertLessEqual(after, before + 1)
            print(f"20 loopback range transfers in {elapsed:.3f} s; process handles/fds {before} -> {after}")

    def test_post_header_invalidation_terminates_body_and_releases_handle(self):
        original = OpenedRecording._check_open_snapshot
        observations = 0

        def invalidate(handle):
            nonlocal observations
            observations += 1
            if observations == 3:
                raise RecordingChanged("fixture change")
            return original(handle)

        with self.server() as server:
            auth = sign_in(server, self.token)
            with patch.object(OpenedRecording, "_check_open_snapshot", invalidate):
                with self.assertRaises(client.IncompleteRead) as error:
                    request(server, "GET", media_path(self.identity), auth)
                self.assertEqual(error.exception.partial, b"")
            self.wait_for_slots(server)
            self.assertEqual(request(server, "GET", media_path(self.identity), auth)[0], 200)

    @unittest.skipUnless(os.environ.get("LAVN_TEST_BROWSER") and shutil.which("node"),
                         "set LAVN_TEST_BROWSER to a Chromium executable and use Node 22+")
    def test_native_browser_play_pause_seek_and_media_authorization(self):
        with self.server() as server, TemporaryDirectory(prefix="lavn-browser-profile-") as profile:
            browser = subprocess.Popen(
                [os.environ["LAVN_TEST_BROWSER"], "--headless=new", "--remote-debugging-port=0",
                 f"--user-data-dir={profile}", "--no-first-run", "--disable-background-networking",
                 "--disable-component-update", "--disable-sync",
                 "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
                 "--autoplay-policy=no-user-gesture-required", "about:blank"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            try:
                port_file = Path(profile) / "DevToolsActivePort"
                deadline = monotonic() + 10
                while not port_file.is_file() and browser.poll() is None and monotonic() < deadline:
                    sleep(0.05)
                port, *_ = port_file.read_text(encoding="ascii").splitlines()
                result = subprocess.run(
                    ["node", str(Path(__file__).with_name("recording_http_browser.mjs")), port],
                    input=json.dumps({"origin": server.origin, "route": media_path(self.identity), "token": self.token}),
                    text=True, capture_output=True, timeout=35,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                print(result.stdout.strip())
            finally:
                try:
                    browser.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    browser.kill()
                    browser.wait(timeout=10)
