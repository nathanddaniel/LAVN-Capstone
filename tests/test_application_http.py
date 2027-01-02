"""Application authentication, isolation, and bounded release tests."""

from dataclasses import replace
import json
from queue import Queue
from threading import Event, Thread
from time import monotonic
import unittest
from unittest.mock import patch

from test_notification_browser import InboxFixture, SECOND, keys
from test_event_persistence import IDENTITY
from test_event_recipients import A, C, BOTH
from test_recording_http import media_path, request
import test_recording_media as media_fixture
from experiments.application_http import Principal, SESSION_SECONDS, serve_application
from experiments.event_recipients import InboxSnapshot, InboxStatus
from recording_catalog import RecordingCatalog
from recording_http import DevelopmentGrant

FIRST = frozenset({"camera-1"})


class RelayFixture:
    cameras = BOTH
    generation_enabled = True

    def runtime(self):
        return b""

    def deliver(self, camera, resource, query, deadline, write):
        write("application/vnd.apple.mpegurl", b"#EXTM3U\n")

    def generation(self, camera, deadline):
        return "a" * 32


def sign_in(server, name, previous=None):
    headers = {"Origin": server.origin, "Authorization": "Bearer " + server.tokens[name]}
    if previous:
        headers.update(previous)
    status, response, body = request(server, "POST", "/api/session", headers)
    if status != 200:
        raise AssertionError("fixture sign-in failed")
    return {"Cookie": response["Set-Cookie"].split(";", 1)[0]}, json.loads(body)["view"], response["Set-Cookie"]


class ApplicationHTTPTests(InboxFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.archive = media_fixture.RecordingMediaTests()
        self.archive.setUp()
        self.addCleanup(self.archive.doCleanups)
        self.recording = self.archive.identity
        self.archive.reader = RecordingCatalog(self.archive.root, camera_ids=(self.recording.camera_id, *sorted(BOTH)))
        self.other = replace(self.recording, segment_seq=1)
        self.archive.publish(contents=b"\0\0\0\x18ftyp fixture range")
        self.archive.publish(self.other, start=6)
        self.dist = self.root / "dist"
        (self.dist / "assets").mkdir(parents=True)
        (self.dist / "index.html").write_bytes(b"<!doctype html><title>Build fixture</title>")
        (self.dist / "assets" / "index-ABCDEFGH.js").write_bytes(b"")
        self.clock = 0
        self.relay = RelayFixture()
        self.principals = {
            "both": Principal(live=BOTH, event_cameras=BOTH, recipient=self.contexts[C]),
            "single": Principal(live=FIRST, event_cameras=BOTH, recipient=self.contexts[C]),
            "receipt": Principal(event_cameras=FIRST, recipient=self.contexts[A]),
            "recording": Principal(recordings=DevelopmentGrant(recordings=frozenset({self.recording}))),
            "empty-admin": Principal(inventory_admin=True),
        }

    def server(self):
        return serve_application(self.archive.reader, self.relay, self.pipeline, self.principals,
                                 dist=self.dist, clock=lambda: self.clock,
                                 camera_labels={"camera-1": ("Front Door", "Entry"), "camera-2": ("Driveway", "Exterior")})

    def test_independent_grants_origin_and_managed_range(self):
        self.event()
        self.event(SECOND, "camera-2")
        self.deliver()
        with self.server() as server:
            headers = {name: sign_in(server, name)[0] for name in self.principals}
            self.assertEqual(server.server_address[0], "127.0.0.1")
            for endpoint in ("/api/cameras", "/api/live/cameras", "/api/notification/inbox",
                             "/api/live/camera-1/index.m3u8", media_path(self.recording)):
                self.assertEqual(request(server, "GET", endpoint)[0], 401)
            for name, expected in (("both", sorted(BOTH)), ("single", sorted(FIRST)), ("receipt", []), ("recording", [])):
                status, response, body = request(server, "GET", "/api/live/cameras", headers[name])
                self.assertEqual((status, response["Cache-Control"]), (200, "no-store"))
                payload = json.loads(body)
                self.assertEqual((payload["cameras"], payload["playback"], payload["emptySystem"]), (expected, [], False))
                self.assertEqual(set(payload["labels"]), set(expected))
            self.assertEqual(request(server, "GET", "/api/live/camera-2/index.m3u8", headers["single"])[0], 403)
            self.assertEqual(request(server, "GET", "/api/live/camera-2/index.m3u8", headers["both"])[0], 200)
            self.assertEqual(request(server, "GET", "/api/live/camera-1/index.m3u8", headers["receipt"])[0], 403)
            self.assertEqual(keys(request(server, "GET", "/api/notification/inbox", headers["single"])),
                             {key + ":confirmed" for key in (IDENTITY, SECOND)})
            self.assertEqual(keys(request(server, "GET", "/api/notification/inbox", headers["receipt"])),
                             {IDENTITY + ":confirmed"})
            self.assertEqual(request(server, "GET", "/api/notification/inbox", headers["recording"])[0], 403)
            self.assertEqual(request(server, "GET", "/api/events", headers["both"])[0], 404)
            recording_scope = headers["recording"]
            camera = self.recording.camera_id
            catalog = request(server, "GET", f"/api/cameras/{camera}/recordings", recording_scope)
            self.assertEqual(catalog[0], 200)
            self.assertEqual(len(json.loads(catalog[2])["items"]), 1)
            status, _, data = request(server, "GET", media_path(self.recording),
                                      recording_scope | {"Range": "bytes=0-7"})
            self.assertEqual((status, data[4:8]), (206, b"ftyp"))
            for endpoint, scope in ((media_path(self.other), recording_scope),
                                    (media_path(self.recording), headers["both"])):
                self.assertEqual(request(server, "GET", endpoint, scope)[0], 403)
            self.assertEqual(request(server, "GET", "/api/live/cameras",
                                     headers["both"] | {"Origin": "http://foreign.invalid"})[0], 403)
            self.assertEqual(request(server, "GET", "/api/notification/inbox?recipient=other", headers["both"])[0], 404)
        self.assertEqual(server.socket.fileno(), -1)

    def test_cookie_expiry_switching_revocation_and_inventory_empty(self):
        self.relay.cameras = frozenset()
        with self.server() as server:
            old, view, attributes = sign_in(server, "both")
            self.assertIn("; Path=/api/; HttpOnly; SameSite=Strict;", attributes)
            replacement, _, _ = sign_in(server, "empty-admin", old)
            self.assertEqual(request(server, "GET", "/api/session", old)[0], 401)
            self.assertEqual(request(server, "GET", "/api/session",
                                     replacement | {"X-Application-View": view})[0], 401)
            self.assertTrue(json.loads(request(server, "GET", "/api/live/cameras", replacement)[2])["emptySystem"])
            second, _, _ = sign_in(server, "single")
            self.assertFalse(json.loads(request(server, "GET", "/api/live/cameras", second)[2])["emptySystem"])
            server.set_access("single", None)
            self.assertEqual(request(server, "GET", "/api/session", second)[0], 401)
            self.clock = SESSION_SECONDS
            self.assertEqual(request(server, "GET", "/api/session", replacement)[0], 401)
            current, _, _ = sign_in(server, "both")
            status, headers, _ = request(server, "POST", "/api/session/logout", current | {"Origin": server.origin})
            self.assertEqual(status, 200)
            self.assertIn("Max-Age=0", headers["Set-Cookie"])
            self.assertEqual(request(server, "GET", "/api/session", current)[0], 401)

    def test_sg7_generation_response_rechecks_scope_and_replaced_session(self):
        route = "/api/live/camera-1/generation"
        for change in ("grant", "replace", "expiry", "logout"):
            self.clock = 0
            with self.subTest(change=change), self.server() as server:
                old, view, _ = sign_in(server, "both")
                old["X-Application-View"] = view
                self.assertEqual(request(server, "GET", route)[0], 401)
                self.assertEqual(request(server, "GET", route, old)[0], 200)
                self.assertEqual(request(server, "GET", route + "?camera=2", old)[0], 400)
                entered, release = Event(), Event()
                result = Queue(1)

                def generation(*_):
                    entered.set()
                    release.wait(.75)
                    return "a" * 32

                with patch.object(self.relay, "generation", generation):
                    worker = Thread(target=lambda: result.put(request(server, "GET", route, old)))
                    worker.start()
                    try:
                        self.assertTrue(entered.wait(.5))
                        if change == "grant":
                            server.set_access("both", Principal(live=frozenset({"camera-2"})))
                        elif change == "replace":
                            sign_in(server, "single", old)
                        elif change == "expiry":
                            self.clock = SESSION_SECONDS
                        else:
                            self.assertEqual(request(server, "POST", "/api/session/logout",
                                                     old | {"Origin": server.origin})[0], 200)
                    finally:
                        release.set()
                        worker.join(2)
                    self.assertFalse(worker.is_alive())
                code, _, body = result.get_nowait()
                self.assertEqual(code, 403 if change == "grant" else 401)
                self.assertNotIn("generation", json.loads(body))

    def test_blocked_inbox_cannot_release_old_session_data(self):
        self.event()
        self.deliver()
        with self.server() as server:
            old, _, _ = sign_in(server, "both")
            result = Queue(1)
            entered, release = Event(), Event()
            browse = self.pipeline.browse_inbox

            def gated(context):
                snapshot = browse(context)
                entered.set()
                release.wait(.75)
                return snapshot

            with patch.object(self.pipeline, "browse_inbox", gated):
                worker = Thread(target=lambda: result.put(request(server, "GET", "/api/notification/inbox", old)))
                worker.start()
                try:
                    self.assertTrue(entered.wait(.5))
                    self.assertEqual(request(server, "GET", "/api/notification/inbox", old)[0], 503)
                    new, _, _ = sign_in(server, "recording", old)
                    self.assertEqual(request(server, "GET", "/api/notification/inbox", new)[0], 403)
                finally:
                    release.set()
                    worker.join(2)
            self.assertEqual(result.get_nowait()[0], 401)
            self.assertFalse(worker.is_alive())

    def test_static_build_boundary(self):
        with self.server() as server:
            for path in ("/", "/live", "/events", "/playback", "/cameras", "/settings"):
                status, headers, _ = request(server, "GET", path)
                self.assertEqual(status, 200)
                self.assertIn("font-src 'self'", headers["Content-Security-Policy"])
                self.assertIn("style-src 'self'", headers["Content-Security-Policy"])
                self.assertIn("media-src 'self' blob:", headers["Content-Security-Policy"])
            self.assertEqual(request(server, "GET", "/assets/index-ABCDEFGH.js")[0], 200)
            self.assertEqual(request(server, "GET", "/assets/missing.js")[0], 404)
        (self.dist / "assets" / "unapproved.map").write_bytes(b"")
        with self.assertRaisesRegex(ValueError, "unexpected frontend build output"), self.server():
            self.fail("unapproved build asset served")

    def test_live_blocking_reload_rechecks_grant(self):
        with self.server() as server:
            current, _, _ = sign_in(server, "both")
            result = Queue(1)
            entered, release = Event(), Event()
            deliver = self.relay.deliver

            def gated(*args):
                entered.set()
                release.wait(.75)
                return deliver(*args)

            with patch.object(self.relay, "deliver", gated):
                worker = Thread(target=lambda: result.put(request(
                    server, "GET", "/api/live/camera-1/index.m3u8", current)))
                worker.start()
                try:
                    self.assertTrue(entered.wait(.5))
                    server.set_access("both", replace(self.principals["both"], live=frozenset({"camera-2"})))
                finally:
                    release.set()
                    worker.join(2)
            self.assertEqual(result.get_nowait()[0], 403)
            self.assertFalse(worker.is_alive())

    def test_inbox_connection_deadline_keeps_callback_slot_bounded(self):
        with self.server() as server:
            current, _, _ = sign_in(server, "both")
            entered, release = Event(), Event()

            def blocked(_):
                entered.set()
                release.wait(3)
                return InboxSnapshot(InboxStatus.UNAVAILABLE)

            with patch.object(self.pipeline, "browse_inbox", blocked):
                start = monotonic()
                try:
                    with self.assertRaises(ConnectionError):
                        request(server, "GET", "/api/notification/inbox", current, timeout=2)
                    self.assertTrue(entered.is_set())
                    self.assertLess(monotonic() - start, 1.6)
                    self.assertEqual(request(server, "GET", "/api/notification/inbox", current)[0], 503)
                finally:
                    release.set()
