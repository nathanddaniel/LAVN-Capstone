"""LA-1 through LA-6 and LA-9: deterministic HTTP relay boundary checks."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, redirect_stderr
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
from secrets import token_urlsafe
import socket
from threading import Event, Thread
from time import monotonic, sleep
import unittest
from unittest.mock import patch

import test_recording_media as fixtures
from test_recording_http import media_path, request, running_server, sessions_path, sign_in
import live_hls
from recording_http import DevelopmentGrant


CAMERAS = (fixtures.CAM1, fixtures.CAM2)
RELAY_SESSION = "01234567-89ab-4567-89ab-0123456789ab"
INIT = "0123456789ab_video1_init.mp4"
PART = "0123456789ab_video1_part8.mp4"
SEG = "0123456789ab_video1_seg7.mp4"
MEDIA = "video1_stream.m3u8"
MASTER = "index.m3u8"
MASTER_BODY = f"#EXTM3U\n#EXT-X-VERSION:10\n{MEDIA}?session={RELAY_SESSION}\n"
MEDIA_BODY = (f'#EXTM3U\n#EXT-X-MAP:URI="{INIT}?session={RELAY_SESSION}"\n'
              f'#EXT-X-PART:DURATION=0.20000,URI="{PART}?session={RELAY_SESSION}"\n'
              f'#EXTINF:1.00000,\n{SEG}?session={RELAY_SESSION}\n'
              f'#EXT-X-PRELOAD-HINT:TYPE=PART,URI="{PART}?session={RELAY_SESSION}"\n')


class FakeRelay(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        self.server.calls.append((self.path, self.headers))
        path = self.path.partition("?")[0]
        resource = path if path in self.server.responses else path.rsplit("/", 1)[-1]
        status, kind, body = self.server.responses[resource]
        if callable(body):
            try:
                body(self)
            except OSError:
                pass
            return
        if isinstance(body, Event):
            self.server.waiting.set()
            body.wait(3)
            body = b""
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("WWW-Authenticate", 'Basic realm="internal"')
        self.send_header("Set-Cookie", "relay-cookie=internal")
        self.send_header("Location", "http://127.0.0.1:1/external")
        if isinstance(body, bytes):
            self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body if isinstance(body, bytes) else body.encode())
        except OSError:
            pass


@contextmanager
def upstream():
    with ThreadingHTTPServer(("127.0.0.1", 0), FakeRelay) as relay:
        relay.responses = {
            MASTER: (200, live_hls._PLAYLIST_TYPE, MASTER_BODY.encode()),
            MEDIA: (200, live_hls._PLAYLIST_TYPE, MEDIA_BODY.encode()),
            **{item: (200, "video/mp4", b"synthetic bytes") for item in (INIT, PART, SEG)},
        }
        relay.calls = []
        relay.waiting = Event()
        worker = Thread(target=relay.serve_forever, kwargs={"poll_interval": 0.02})
        worker.start()
        try:
            yield relay
        finally:
            relay.shutdown()
            worker.join()


class LiveHTTPTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.RecordingMediaTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.token, self.password = token_urlsafe(32), token_urlsafe(32)

    @contextmanager
    def delivery(self, relay, grant, *, control=None):
        delivery = live_hls.LiveHLS(relay.server_port, "fixture", self.password, CAMERAS, control=control)
        with patch.object(delivery, "runtime", return_value=b"Hls"), redirect_stderr(io.StringIO()) as log:
            with running_server(self.fixture.reader, grant, self.token, live=delivery) as server:
                yield server, sign_in(server, self.token)
            for secret in (self.token, self.password, RELAY_SESSION, delivery._authorization):
                self.assertFalse(secret in log.getvalue(), "secret in server logs")

    def get(self, server, camera, resource, auth=None):
        return request(server, "GET", f"/api/live/{camera}/{resource}", auth)

    def test_sg2_sg3_obsolete_blocked_playlist_and_muxer_are_rejected(self):
        camera, peer = CAMERAS
        first_ready = "2027-01-01T12:00:01.000000123Z"
        first_muxer = "2027-01-01T12:00:02Z"
        path = f"/v3/paths/get/{camera}"
        muxer = f"/v3/hls/muxers/get/{camera}"

        def metadata(relay, ready, created, *, online=True):
            for key, value in ((path, {"name": camera, "available": True, "online": online, "availableTime": ready,
                                      "onlineTime": ready, "source": {"type": "rtspSession", "id": RELAY_SESSION}}),
                               (muxer, {"path": camera, "created": created})):
                relay.responses[key] = 200, "application/json", json.dumps(value).encode("ascii")

        with upstream() as relay, upstream() as control, self.delivery(
                relay, DevelopmentGrant(frozenset(CAMERAS)),
                control=(control.server_port, "source-control", token_urlsafe(24))) as (server, auth):
            metadata(control, first_ready, first_muxer)
            original = server.live.generation(camera, monotonic() + 2)
            self.assertEqual(self.get(server, camera, MASTER, auth)[0], 400)
            master = f"{MASTER}?generation={original}"
            self.assertEqual(self.get(server, camera, master)[0], 401)
            status, _, body = self.get(server, camera, master, auth)
            self.assertEqual(status, 200)
            child = body.decode().splitlines()[-1]
            self.assertNotIn(RELAY_SESSION, child)
            self.assertEqual(self.get(server, peer, child, auth)[0], 503)

            replacement_ready = "2027-01-01T12:00:03Z"
            release = Event()

            def blocked(handler):
                relay.waiting.set()
                if release.wait(2):
                    handler.send_response(200)
                    handler.send_header("Content-Type", live_hls._PLAYLIST_TYPE)
                    handler.end_headers()
                    handler.wfile.write(MEDIA_BODY.encode())

            relay.responses[MEDIA] = 200, live_hls._PLAYLIST_TYPE, blocked
            with ThreadPoolExecutor(1) as pool:
                pending = pool.submit(self.get, server, camera, child, auth)
                try:
                    self.assertTrue(relay.waiting.wait(1))
                    metadata(control, replacement_ready, first_muxer)
                finally:
                    release.set()
                status, _, body = pending.result(timeout=3)
            self.assertEqual((status, json.loads(body)), (409, {"error": "live_generation_changed"}))
            replacement = server.live.generation(camera, monotonic() + 2)
            self.assertNotEqual(replacement, original)
            self.assertEqual(self.get(server, camera, child, auth)[0], 409)
            self.assertEqual(self.get(server, camera, master, auth)[0], 409)
            next_master = f"{MASTER}?generation={replacement}"
            self.assertEqual(self.get(server, camera, next_master, auth)[0], 409)
            metadata(control, replacement_ready, "2027-01-01T12:00:04Z")
            self.assertEqual(self.get(server, camera, next_master, auth)[0], 200)
            metadata(control, replacement_ready, "2027-01-01T12:00:04Z", online=False)
            self.assertEqual(self.get(server, camera, next_master, auth)[0], 503)
            metadata(control, "2027-01-01T12:00:05Z", "2027-01-01T12:00:06Z")
            self.assertEqual(self.get(server, camera, next_master, auth)[0], 409)
            metadata(control, first_ready, first_muxer)
            self.assertEqual(self.get(server, camera, master, auth)[0], 503)

    def test_sg3_generation_checks_share_the_existing_hls_fetch_deadline(self):
        delivery = live_hls.LiveHLS(1, "fixture", self.password, CAMERAS, control=(2, "api", self.password))
        callback = Event().set
        generation = "a" * 32
        with patch.object(live_hls, "monotonic", return_value=100.0), \
                patch.object(delivery, "_deliver_generation") as guarded:
            delivery.deliver(CAMERAS[0], MASTER, f"generation={generation}", 120, callback)
            guarded.assert_called_once_with(CAMERAS[0], MASTER, {}, 108, callback, generation)

    def test_ri6_inflight_reload_rechecks_session_and_grant_before_output(self):
        grant = DevelopmentGrant(frozenset(CAMERAS))
        for change, expected in (("session", 401), ("grant", 403)):
            with self.subTest(change=change), upstream() as relay, self.delivery(relay, grant) as (server, auth):
                status, _, master = self.get(server, CAMERAS[0], MASTER, auth)
                self.assertEqual(status, 200)
                resource = master.decode().splitlines()[-1] + "&_HLS_msn=10&_HLS_part=0"
                release = Event()

                def respond(handler):
                    relay.waiting.set()
                    if release.wait(2):
                        handler.send_response(200)
                        handler.send_header("Content-Type", live_hls._PLAYLIST_TYPE)
                        handler.send_header("Content-Length", str(len(MEDIA_BODY)))
                        handler.end_headers()
                        handler.wfile.write(MEDIA_BODY.encode())

                relay.responses[MEDIA] = 200, live_hls._PLAYLIST_TYPE, respond
                with ThreadPoolExecutor(1) as pool:
                    pending = pool.submit(self.get, server, CAMERAS[0], resource, auth)
                    try:
                        self.assertTrue(relay.waiting.wait(1))
                        if change == "session":
                            server._session_token = token_urlsafe(32)
                        else:
                            server.grant = DevelopmentGrant(frozenset(CAMERAS[1:]))
                    finally:
                        release.set()
                    status, headers, body = pending.result(timeout=3)
                self.assertEqual(status, expected)
                self.assertEqual(headers["Content-Type"], "application/json")
                self.assertEqual(json.loads(body)["error"],
                                 "authentication_required" if expected == 401 else "access_denied")
                count = len(relay.calls)
                self.assertEqual(self.get(server, CAMERAS[0], resource, auth)[0], expected)
                self.assertEqual(len(relay.calls), count)

    def test_ri4_session_idle_refresh_expiration_and_capacity(self):
        delivery = live_hls.LiveHLS(1, "fixture", self.password, CAMERAS)
        first, second = (token_urlsafe(24) for _ in range(2))
        camera, peer = CAMERAS
        with patch.object(live_hls, "monotonic", return_value=100.0) as clock:
            delivery._session(camera, first, RELAY_SESSION)
            with self.assertRaises(live_hls.LiveError) as denied:
                delivery._session(peer, first)
            self.assertEqual(denied.exception.status, 404)
            clock.return_value += live_hls.SESSION_IDLE - 1
            self.assertTrue(delivery._session(camera, first) == RELAY_SESSION)
            clock.return_value += live_hls.SESSION_IDLE
            with self.assertRaises(live_hls.LiveError) as expired:
                delivery._session(camera, first)
            self.assertEqual(expired.exception.status, 404)
            delivery._session(camera, first, RELAY_SESSION)
            delivery._session(camera, second, RELAY_SESSION)
            delivery._session(camera, first)
            for _ in range(live_hls.SESSION_LIMIT - 1):
                delivery._session(camera, token_urlsafe(24), RELAY_SESSION)
            self.assertEqual(len(delivery._sessions), live_hls.SESSION_LIMIT)
            self.assertTrue(delivery._session(camera, first) == RELAY_SESSION)
            with self.assertRaises(live_hls.LiveError) as evicted:
                delivery._session(camera, second)
            self.assertEqual(evicted.exception.status, 404)

    def test_camera_scope_every_resource_and_header_privacy(self):
        with upstream() as relay, self.delivery(relay, DevelopmentGrant(frozenset({CAMERAS[0]}))) as (server, auth):
            status, headers, body = self.get(server, CAMERAS[0], MASTER, auth)
            self.assertEqual(status, 200)
            exported = body.decode().split("session=")[1].strip()
            resources = (MASTER, *(f"{item}?session={exported}" for item in (MEDIA, INIT, PART, SEG)))
            for item in resources:
                with self.subTest(category=item.split("?")[0]):
                    status, headers, body = self.get(server, CAMERAS[0], item,
                                                     auth | {"Authorization": "Bearer ignored"})
                    self.assertEqual(status, 200)
                    self.assertEqual(headers["Cache-Control"], "no-store")
                    self.assertTrue({"Location", "Set-Cookie", "WWW-Authenticate"}.isdisjoint(headers))
                    self.assertFalse(RELAY_SESSION.encode() in body)
                    forwarded = relay.calls[-1][1]
                    self.assertIsNone(forwarded.get("Cookie"))
                    self.assertTrue(forwarded.get("Authorization") == server.live._authorization)
                    count = len(relay.calls)
                    self.assertEqual(self.get(server, CAMERAS[0], item)[0], 401)
                    self.assertEqual(self.get(server, CAMERAS[0], item, {"Cookie": "lavn_development=expired"})[0], 401)
                    self.assertEqual(self.get(server, CAMERAS[1], item, auth)[0], 403)
                    self.assertEqual(len(relay.calls), count)
            self.assertEqual(json.loads(request(server, "GET", "/api/live", auth)[2]), {"cameras": [CAMERAS[0]]})
            self.assertEqual(self.get(server, CAMERAS[0], resources[1] + "&_HLS_msn=10&_HLS_part=0&_HLS_skip=YES",
                                      auth)[0], 200)
            self.assertTrue(relay.calls[-1][0].endswith("&_HLS_msn=10&_HLS_part=0&_HLS_skip=YES"))
            server._session_token = token_urlsafe(32)
            count = len(relay.calls)
            for item in resources:
                self.assertEqual(self.get(server, CAMERAS[0], item, auth)[0], 401)
            self.assertEqual(len(relay.calls), count)
            for asset in ("/live", "/live-runtime.js", "/live-player.js", "/live-auth.js"):
                status, headers, body = request(server, "GET", asset)
                self.assertEqual(status, 200)
                self.assertEqual("blob:" in headers["Content-Security-Policy"], asset == "/live")
                for secret in (self.password, self.token, RELAY_SESSION):
                    self.assertFalse(secret.encode() in body)
        with upstream() as relay, self.delivery(relay, DevelopmentGrant(
                recordings=frozenset({self.fixture.identity}))) as (server, auth):
            for item in resources:
                self.assertEqual(self.get(server, CAMERAS[0], item, auth)[0], 403)
            self.assertEqual(json.loads(request(server, "GET", "/api/live", auth)[2]), {"cameras": []})
            self.assertFalse(relay.calls)

    def test_malformed_targets_origins_methods_and_reload_arguments(self):
        with upstream() as relay, self.delivery(relay, DevelopmentGrant(frozenset(CAMERAS))) as (server, auth):
            public = "a" * 32
            prefix = f"/api/live/{CAMERAS[0]}"
            for target in ("/../index.m3u8", "/nested/index.m3u8", "/%2findex.m3u8", "/%5Cindex.m3u8",
                           "/https://127.0.0.1/index.m3u8", "/index.m3u8?uri=http://external/", "/index.m3u8?",
                           "/index.m3u8?cookieCheck=1",
                           f"/{MEDIA}?session={public}&session={public}", f"/{MEDIA}?session={public}&_HLS_part=0",
                           f"/{MEDIA}?session={public}&_HLS_msn=10000000000",
                           f"/{MEDIA}?session={public}&_HLS_msn=-1", f"/{MEDIA}?session={public}&_HLS_msn=%31",
                           f"/{MEDIA}?session={public}&_HLS_skip=", f"/{PART}?session={public}&_HLS_msn=1"):
                self.assertEqual(request(server, "GET", prefix + target, auth)[0], 400)
            for path in (prefix + "%2f/index.m3u8", "/" + prefix + "/index.m3u8",
                         "http://127.0.0.1" + prefix + "/index.m3u8"):
                self.assertEqual(request(server, "GET", path,
                                         auth | {"Host": server.origin.removeprefix("http://")})[0], 400)
            path = prefix + "/index.m3u8"
            self.assertEqual(request(server, "GET", path, auth | {"Origin": "http://outside.invalid"})[0], 403)
            self.assertEqual(request(server, "HEAD", path, auth)[0], 405)
            self.assertEqual(request(server, "GET", path, auth | {"Range": "bytes=0-7"})[0], 400)
            self.assertFalse(relay.calls)
            body = request(server, "GET", path, auth)[2]
            child = body.decode().splitlines()[-1]
            count = len(relay.calls)
            self.assertEqual(self.get(server, CAMERAS[1], child, auth)[0], 404)
            self.assertEqual(len(relay.calls), count)

    def test_unsafe_playlists_redirect_size_deadline_and_recovery(self):
        grant = DevelopmentGrant(frozenset(CAMERAS))
        with upstream() as relay, self.delivery(relay, grant) as (server, auth):
            def get(item):
                return self.get(server, CAMERAS[0], item, auth)

            child = get(MASTER)[2].decode().splitlines()[-1]
            public = child.split("=")[1]
            for reference in ("../outside.mp4", f"../{CAMERAS[1]}/{INIT}", "//127.0.0.1/init.mp4",
                              "https://outside.invalid/init.mp4", f"{INIT}%2f", f"{INIT}?credential=internal"):
                for contents in (f'#EXTM3U\n#EXT-X-MAP:URI="{reference}"\n',
                                 MEDIA_BODY + f'#EXT-X-KEY:METHOD=AES-128,URI="{reference}"\n',
                                 f"#EXTM3U\n{reference}\n"):
                    relay.responses[MEDIA] = 200, live_hls._PLAYLIST_TYPE, contents.encode()
                    self.assertEqual(get(child)[0], 502)
            for code, kind, body in ((302, "video/mp4", b"internal redirect"),
                                     (401, "video/mp4", b"internal auth failure"),
                                     (200, "text/html", b"internal response"),
                                     (200, "video/mp4", b"x" * (live_hls.MEDIA_LIMIT + 1)),
                                     (200, "video/mp4", "x" * (live_hls.MEDIA_LIMIT + 1))):
                relay.responses[PART] = code, kind, body
                status, headers, response = get(f"{PART}?session={public}")
                self.assertEqual(status, 502)
                self.assertFalse(b"internal" in response)
                self.assertTrue({"Location", "WWW-Authenticate"}.isdisjoint(headers))
            gate = Event()
            relay.responses[MEDIA] = 200, live_hls._PLAYLIST_TYPE, gate
            with patch.object(live_hls, "FETCH_TIMEOUT", 0.25):
                started = monotonic()
                self.assertEqual(get(child)[0], 504)
                self.assertLess(monotonic() - started, 1)
            gate.set()
            relay.responses[MEDIA] = 200, live_hls._PLAYLIST_TYPE, MEDIA_BODY.encode()
            self.assertEqual(get(child)[0], 200)

    def test_saturated_live_keeps_historical_workers_and_media_slots(self):
        self.fixture.publish()
        grant = DevelopmentGrant(frozenset(CAMERAS))
        with upstream() as relay, self.delivery(relay, grant) as (server, auth), ThreadPoolExecutor(4) as pool:
            reloads = {}
            for camera in CAMERAS:
                status, _, master = self.get(server, camera, MASTER, auth)
                self.assertEqual(status, 200)
                reloads[camera] = master.decode().splitlines()[-1] + "&_HLS_msn=10&_HLS_part=0"
            relay.calls.clear()
            gate = Event()
            relay.responses[MEDIA] = 200, live_hls._PLAYLIST_TYPE, gate
            pending = [pool.submit(self.get, server, camera, reloads[camera], auth)
                       for camera in CAMERAS for _ in range(2)]
            try:
                self.assertTrue(relay.waiting.wait(2))
                until = monotonic() + 2
                while len(relay.calls) < 4 and monotonic() < until:
                    Event().wait(0.01)
                self.assertEqual(len(relay.calls), 4)
                self.assertEqual(self.get(server, CAMERAS[0], MASTER, auth)[0], 503)
                self.assertEqual(request(server, "GET", sessions_path(CAMERAS[0]), auth)[0], 200)
                with server.media.open_recording(self.fixture.identity, server._context):
                    self.assertEqual(request(server, "GET", media_path(self.fixture.identity),
                                             auth | {"Range": "bytes=0-7"})[0], 206)
            finally:
                gate.set()
            self.assertEqual([job.result()[0] for job in pending], [502] * 4)
            relay.responses[MEDIA] = 200, live_hls._PLAYLIST_TYPE, MEDIA_BODY.encode()
            self.assertEqual(self.get(server, CAMERAS[0], reloads[CAMERAS[0]], auth)[0], 200)

    def test_absolute_deadline_and_disconnects_release_live_capacity(self):
        def trickle(handler):
            handler.send_response(200)
            handler.send_header("Content-Type", live_hls._PLAYLIST_TYPE)
            handler.end_headers()
            for byte in MASTER_BODY.encode():
                handler.wfile.write(bytes([byte]))
                sleep(0.03)

        with upstream() as relay, self.delivery(relay, DevelopmentGrant(frozenset(CAMERAS))) as (server, auth):
            relay.responses[MASTER] = 200, live_hls._PLAYLIST_TYPE, trickle
            with patch.object(live_hls, "FETCH_TIMEOUT", 0.3), patch.object(live_hls, "READ_TIMEOUT", 0.18):
                started = monotonic()
                self.assertEqual(self.get(server, CAMERAS[0], MASTER, auth)[0], 504)
                self.assertLess(monotonic() - started, 1)
                path = f"/api/live/{CAMERAS[0]}/{MASTER}"
                host = server.origin.removeprefix("http://")
                for _ in range(3):
                    count = len(relay.calls)
                    with socket.create_connection(server.server_address, timeout=1) as browser:
                        browser.sendall(f"GET {path} HTTP/1.1\r\nHost: {host}\r\nCookie: {auth['Cookie']}\r\n\r\n".encode())
                        until = monotonic() + 1
                        while len(relay.calls) == count and monotonic() < until:
                            sleep(0.01)
                        self.assertEqual(len(relay.calls), count + 1)
                    until = monotonic() + 1
                    camera_slots = server.live._camera_slots[CAMERAS[0]]
                    while monotonic() < until:
                        with camera_slots:
                            if camera_slots.acquire(blocking=False):
                                camera_slots.release()
                                break
                        sleep(0.01)
                    else:
                        self.fail("disconnect left a live camera slot occupied")
            relay.responses[MASTER] = 200, live_hls._PLAYLIST_TYPE, MASTER_BODY.encode()
            self.assertEqual(self.get(server, CAMERAS[0], MASTER, auth)[0], 200)
