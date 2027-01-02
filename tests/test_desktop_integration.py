"""DT-1 through DT-10 experiments against the compiled Windows WebView2 shell."""

import json
import os
from pathlib import Path
import socket
from threading import Event
from time import monotonic, monotonic_ns
from unittest.mock import patch

from test_application_http import sign_in
from desktop_fixture import DESKTOP_ENABLED, desktop_pages, native_window, wait_for
from experiments import application_http
from experiments.application_http import COOKIE, DIST, SESSION_SECONDS
from experiments.event_notifications import BACKOFF_NS
import test_application_integration as application
import test_application_notifications as notifications
from test_event_persistence import IDENTITY
from test_event_recipients import C
from test_recording_http import media_path, request


def save_native_window(pages, filename):
    if output := os.environ.get("LAVN_DESKTOP_EVIDENCE"):
        folder = Path(output)
        folder.mkdir(parents=True, exist_ok=True)
        pages.native.capture(folder / filename)


class DesktopNotifications(notifications.ApplicationNotifications):
    __unittest_skip__ = not DESKTOP_ENABLED
    __unittest_skip_why__ = "enable LAVN_RUN_DESKTOP with a compiled Tauri fixture"
    open_pages = staticmethod(desktop_pages)

    def test_dt3_native_controls_navigation_and_socket_boundary(self):
        with self.workspace(panel=False):
            window = self.pages.native
            self.assertEqual(len(window.windows()), 1)
            self.click(".sign-out")
            wait_for(lambda: self.evaluate("Boolean(document.querySelector('#access-key:enabled'))"),
                     "sign-in form after native logout")
            self.evaluate("new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
            save_native_window(self.pages, "native-window.png")
            self.login("both")
            window.command(0xF020, lambda: window.user.IsIconic(window.hwnd))
            window.command(0xF120, lambda: not window.user.IsIconic(window.hwnd))
            restored_width = self.evaluate("innerWidth")
            window.command(0xF030, lambda: window.user.IsZoomed(window.hwnd))
            wait_for(lambda: self.evaluate("innerWidth") >= restored_width, "maximized WebView2 viewport")
            window.command(0xF120, lambda: not window.user.IsZoomed(window.hwnd))
            wait_for(lambda: self.evaluate("innerWidth") == restored_width, "restored WebView2 viewport")
            before = self.evaluate("location.href")
            for destination in (self.server.origin + "/settings", "https://example.invalid/"):
                self.assertTrue(self.evaluate(f"window.open({json.dumps(destination)}) === null"))
            self.evaluate("location.assign('http://127.0.0.1:1/'); true")
            self.evaluate("location.assign('https://example.invalid/'); true")
            self.assertEqual(self.evaluate("location.href"), before)
            self.assertTrue(self.evaluate("window.__TAURI__ === undefined"))
            self.assertTrue(self.evaluate("""(async () => {
                const invoke = window.__TAURI_INTERNALS__?.invoke;
                if (!invoke) return true;
                return invoke('plugin:window|set_title', {label: 'main', value: 'Unauthorized'})
                    .then(() => false, () => true);
            })()"""))
            self.assertEqual(len(window.windows()), 1)
            automated = window.audit(debug=True)
            self.assertGreater(automated[0], 0)
            window.close()
            with native_window(self.server.origin, debug=False) as ordinary:
                wait_for(lambda: ordinary.remember_children(), "ordinary WebView2 children were not started")
                normal = ordinary.audit(debug=False)
                self.assertGreater(normal[0], 0)
            print(json.dumps({"native_socket_samples": {"automation": automated, "ordinary": normal},
                              "fields": ["owned_children", "loopback_listeners"]}), flush=True)

    def test_dt8_unavailable_backend_displays_native_failure(self):
        with socket.socket() as reserved:
            reserved.bind(("127.0.0.1", 0))
            port = reserved.getsockname()[1]
            with native_window(f"http://127.0.0.1:{port}", debug=False, expected_exit=1) as window:
                self.assertTrue(window.unavailable_dialog())
                self.assertEqual(window.remember_children(), set())

    def test_dt4_cookie_attributes_and_server_expiry(self):
        self.event()
        self.deliver()
        start = monotonic()
        offset = 0
        with self.workspace(clock=lambda: monotonic() - start + offset):
            self.expect_keys(IDENTITY)
            self.assertEqual(self.pages.call("cookie-attributes"), [
                {"name": COOKIE, "httpOnly": True, "sameSite": "Strict", "path": "/api/"},
            ])
            self.assertTrue(self.evaluate(f"""(() => {{
                const original = location.href;
                const state = history.state;
                try {{
                    history.replaceState(state, "", "/api/session");
                    return !document.cookie.includes({json.dumps(COOKIE)});
                }} finally {{
                    history.replaceState(state, "", original);
                }}
            }})()"""))
            self.assertEqual(self.evaluate("fetch('/api/session').then(response => response.status)"), 200)
            offset = SESSION_SECONDS + 1
            wait_for(lambda: self.evaluate("Boolean(document.querySelector('#access-key:enabled'))"), "session expiry")
            self.assertTrue(self.evaluate("!document.querySelector('video,[data-notification]')"))
            self.assertEqual(self.evaluate("fetch('/api/session').then(response => response.status)"), 401)
            self.assert_durable(C, IDENTITY)
        with patch.object(application_http, "SESSION_SECONDS", 3), self.workspace(panel=False):
            self.assertEqual(len(self.pages.call("cookie-attributes")), 1)
            wait_for(lambda: self.pages.call("cookie-attributes") == [], "WebView2 cookie Max-Age expiry")
            wait_for(lambda: self.evaluate("Boolean(document.querySelector('#access-key:enabled'))"),
                     "sign-in after WebView2 cookie expiry")

    def test_dt6_transport_acceptance_requires_a_durable_receipt(self):
        self.event()
        stop = Event()
        receiver = self.worker(before_publication=lambda _, __, cancelled: cancelled.set())
        self.assertEqual(receiver.dispatch_batch(stop).outcomes, ())
        with self.workspace():
            self.expect_keys()
            self.assert_durable(C)
            self.wall += BACKOFF_NS
            self.deliver()
            self.expect_keys(IDENTITY)
            self.assert_durable(C, IDENTITY)


class DesktopIntegration(application.ApplicationIntegration):
    __unittest_skip__ = not DESKTOP_ENABLED
    __unittest_skip_why__ = "enable LAVN_RUN_DESKTOP with a compiled Tauri fixture"
    open_desktop_pages = staticmethod(desktop_pages)

    def setUp(self):
        self.assertTrue(application.tools.FFMPEG and application.tools.FFPROBE and application.tools.MEDIAMTX
                        and application.detector.psutil, "configure the existing Windows media prerequisites")
        self.assertTrue((DIST / "index.html").is_file(), "build the React frontend first")
        self.addCleanup(self.check_cleanup)
        application.detector.DetectorInputLiveTests.setUp(self, with_hls=True, source_generations=True)

    def verify_after_desktop_close(self, trial, index, hosts, recorders, confirm_after_close):
        cameras = trial.cameras
        trial.submit("both")
        trial.wait_for_frames(monotonic_ns(), cameras)
        save_native_window(trial.pages, "native-live.png")
        cadence = trial.evaluate("""Promise.all([...document.querySelectorAll('video')].map(video =>
            new Promise(resolve => {
                const deadline = setTimeout(() => resolve(null), 3500);
                video.requestVideoFrameCallback((start, first) => {
                    const observe = (now, last) => {
                        if (now - start < 2000) {
                            video.requestVideoFrameCallback(observe);
                            return;
                        }
                        clearTimeout(deadline);
                        resolve({seconds: (now - start) / 1000,
                            presentedFrames: last.presentedFrames - first.presentedFrames,
                            width: video.videoWidth, height: video.videoHeight});
                    };
                    video.requestVideoFrameCallback(observe);
                });
            })
        ))""")
        self.assertEqual(len(cadence), 2)
        for sample in cadence:
            self.assertIsNotNone(sample)
            self.assertEqual((sample["width"], sample["height"]), (1920, 1080))
            self.assertGreater(sample["presentedFrames"], 0)
            sample["presentedFps"] = round(sample["presentedFrames"] / sample["seconds"], 2)
        window = trial.pages.native
        window.command(0xF020, lambda: window.user.IsIconic(window.hwnd))
        window.command(0xF120, lambda: not window.user.IsIconic(window.hwnd))
        trial.wait_for_frames(monotonic_ns(), cameras)
        processes = {camera: recorders[camera][-1] for camera in cameras}
        started = monotonic()
        window.close()
        close_ms = round((monotonic() - started) * 1000)
        before = {camera: {item.segment_id for item in self.archived(index, camera)} for camera in cameras}
        completed = {camera: hosts[camera].telemetry()[0]["completed"] for camera in cameras}
        receipt_ms = confirm_after_close()
        with desktop_pages(trial.server.origin) as relaunched:
            relaunched.call("open", page="app", origin=trial.server.origin, path="/")
            wait_for(lambda: relaunched.evaluate("app", "Boolean(document.querySelector('#access-key:enabled'))"),
                     "fresh WebView2 profile requires sign-in")
            self.assertEqual(relaunched.evaluate("app", "document.querySelectorAll('video,[data-notification]').length"), 0)
        def indexed_after_close():
            new = {camera: [item.segment_id for item in self.archived(index, camera)
                            if item.segment_id not in before[camera]] for camera in cameras}
            return new if all(new.values()) else None

        new = wait_for(indexed_after_close, "recording and indexing continue without the window", 42)
        for camera in cameras:
            self.assertIs(recorders[camera][-1], processes[camera])
            self.assertIsNone(processes[camera].poll())
            self.assertGreater(hosts[camera].telemetry()[0]["completed"], completed[camera])
        grant, _, _ = sign_in(trial.server, "both")
        identity = new[cameras[0]][0]
        status, _, body = request(trial.server, "GET", media_path(identity), grant | {"Range": "bytes=0-7"})
        self.assertEqual((status, body[4:8]), (206, b"ftyp"))
        return {"close_ms": close_ms, "post_close_confirmation_to_receipt_ms": receipt_ms,
                "presentation_cadence": dict(zip(cameras, cadence)), "indexed_after_close": {
            camera: len(new[camera]) for camera in cameras
        }, "inferences_after_close": {
            camera: hosts[camera].telemetry()[0]["completed"] - completed[camera] for camera in cameras
        }, "historical_range_status": status}
