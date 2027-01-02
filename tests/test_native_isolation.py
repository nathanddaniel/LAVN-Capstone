"""NI-3 through NI-6: one bounded native trial with synthetic HLS and receipts."""

from contextlib import ExitStack
from http.client import HTTPConnection
import json
import os
from threading import Event
from time import monotonic_ns, sleep
import unittest

import test_application_integration as application
from application_loopback import ApplicationTrial, NOTICE, PAGE, VIDEO, enforce_timing, SYS5_LIMIT_NS, SYS6_LIMIT_NS
from desktop_fixture import desktop_pages, native_window
from experiments.application_http import DIST, Principal, serve_application
from experiments.event_notifications import DISPATCH_NS, Notification, SinkResult
from experiments.event_persistence import EventStore, StoreOutcome
from fixture_sockets import SocketCollector, SocketMonitor
from live_hls import LiveHLS
from recording_catalog import RecordingCatalog
from recording_index import RecordingIndex
from test_application_http import sign_in
from test_event_persistence import IDENTITY, RUN, confirmation
from test_event_recipients import C
from test_live_generation import release_live, run_reconnect_matrix
from test_notification_browser import InboxFixture
from test_recording_http import request


@unittest.skipUnless(os.name == "nt" and os.environ.get("LAVN_RUN_NATIVE_ISOLATION") == "1",
                     "enable LAVN_RUN_NATIVE_ISOLATION with the existing desktop binaries")
class NativeIsolationTrial(InboxFixture, unittest.TestCase):
    wait = application.ApplicationIntegration.wait
    listener_ready = application.ApplicationIntegration.listener_ready
    publisher = application.ApplicationIntegration.publisher
    url = application.ApplicationIntegration.url
    check_cleanup = application.ApplicationIntegration.check_cleanup

    def setUp(self):
        self.assertTrue(application.tools.FFMPEG and application.tools.FFPROBE and application.tools.MEDIAMTX
                        and application.detector.psutil and (DIST / "index.html").is_file())
        self.addCleanup(self.check_cleanup)
        InboxFixture.setUp(self)
        application.detector.DetectorInputLiveTests.setUp(self, with_hls=True, source_generations=True)

    def test_ni_native_lifecycle(self):
        psutil = application.detector.psutil
        collector = SocketCollector(psutil)
        collector.track(os.getpid(), "application-harness")
        collector.track(self.relay, "relay", ports=(self.port, self.hls_port, self.control[0]))
        monitor = SocketMonitor(collector)
        try:
            with monitor:
                try:
                    self.sequence(collector, monitor)
                finally:
                    monitor.mark("fixture-shutdown")
                    application.tools.RecordingFaultTests.reap(self.relay)
                    monitor.checkpoint("after-fixture-shutdown")
                    self.assertEqual([item.role for item in collector.live()], ["application-harness"])
        finally:
            print(json.dumps({"native_isolation": monitor.summary()}), flush=True)
        self.assertEqual(monitor.failures, [])
        self.assertEqual(monitor.violation_count, 0)
        required = {"runtime-initialization", "healthy-playback", "camera-focus", "notification",
                    "route-return", "logout", "window-close", "fresh-relaunch", "ordinary-start",
                    "after-fixture-shutdown"}
        required.update(f"reconnect-{cycle}-{phase}" for cycle in range(1, 4)
                        for phase in ("interruption", "concealed", "recovery"))
        self.assertLessEqual(required, monitor.samples.keys())

    def sequence(self, collector, monitor):
        with ExitStack() as stack:
            cameras = tuple(application.detector.CAMERAS)
            connection = HTTPConnection("127.0.0.1", self.control[0], timeout=2)
            try:
                connection.request("GET", f"/v3/paths/get/{cameras[0]}")
                with connection.getresponse() as response:
                    self.assertEqual(response.status, 401)
            finally:
                connection.close()
            publishers = {camera: self.publisher(camera, tag, stack) for tag, camera in enumerate(cameras, 1)}
            for publisher in publishers.values():
                collector.track(publisher.process, "publisher")
            RecordingIndex(self.root, camera_ids=cameras)
            catalog = RecordingCatalog(self.root, camera_ids=cameras)
            live = LiveHLS(self.hls_port, "fixture-hls", self.secrets["unused-hls"], cameras, control=self.control)
            server = stack.enter_context(serve_application(
                catalog, live, self.pipeline,
                {"both": Principal(live=frozenset(cameras), event_cameras=frozenset(cameras),
                                   recipient=self.contexts[C]),
                 **{camera: Principal(live=frozenset({camera})) for camera in cameras}},
            ))
            stack.callback(lambda: monitor.mark("service-shutdown"))
            collector.track(os.getpid(), "application-harness", ports=(server.server_port,))
            scoped = {camera: sign_in(server, camera)[0] for camera in cameras}
            trial = ApplicationTrial(self, None, collector.psutil, catalog=catalog, publishers=publishers)
            trial.server = server
            monitor.mark("runtime-initialization")
            with desktop_pages(server.origin, socket_collector=collector) as pages:
                trial.pages = pages
                trial.open("/")
                monitor.checkpoint("sign-in")
                trial.submit("both")
                trial.wait_for_frames(monotonic_ns(), cameras)
                monitor.checkpoint("healthy-playback")
                release_live(trial)
                started = monotonic_ns()
                trial.click('a[href="/live"]')
                first, combined = trial.wait_for_frames(started, cameras)
                enforce_timing("SYS-5 / VT-9", first | {"both_advancing": combined}, SYS5_LIMIT_NS)
                monitor.checkpoint("camera-focus")
                trial.click(f'[data-camera-card="{cameras[0]}"] .card-heading button')
                self.wait(lambda: trial.evaluate("document.querySelectorAll('video').length === 1"), "camera focus")
                trial.click(".filters > button")
                trial.wait_for_frames(monotonic_ns(), cameras)
                run_reconnect_matrix(trial, "WebView2-NI", stack, scoped, mark=monitor.checkpoint, collector=collector)
                monitor.checkpoint("notification")
                self.present_notification(trial, cameras)
                release_live(trial)
                monitor.checkpoint("route-return")
                trial.click('a[href="/live"]')
                trial.wait_for_frames(monotonic_ns(), cameras)
                server.set_access("both", Principal(live=frozenset({cameras[1]})))
                self.wait(lambda: [row["id"] for row in trial.evaluate(VIDEO)] == [cameras[1]],
                          "revoked camera removed")
                monitor.checkpoint("logout")
                trial.click(".sign-out")
                self.wait(lambda: trial.evaluate("document.querySelector('#access-key:enabled') !== null"), "logout")
                self.assertEqual(trial.evaluate("document.querySelectorAll('video,[data-notification]').length"), 0)
                monitor.mark("window-close")
            monitor.checkpoint("after-window-close")
            monitor.mark("fresh-relaunch")
            with desktop_pages(server.origin, socket_collector=collector) as pages:
                pages.call("open", page=PAGE, origin=server.origin, path="/")
                self.wait(lambda: pages.evaluate(PAGE, "document.querySelector('#access-key:enabled') !== null"),
                          "fresh profile requires sign-in")
                self.assertEqual(pages.evaluate(PAGE, "document.querySelectorAll('video,[data-notification]').length"), 0)
                monitor.mark("relaunch-close")
            monitor.mark("ordinary-start")
            with native_window(server.origin, debug=False, socket_collector=collector) as ordinary:
                self.wait(ordinary.remember_children, "ordinary WebView2 launched")
                ordinary.audit(debug=False)
                sleep(.5)
                monitor.mark("ordinary-close")

    def present_notification(self, trial, cameras):
        # Publish one generated confirmation into the existing durable recipient fixture.
        trial.click('[aria-label="Notifications"]')
        notice_started = monotonic_ns()
        confirmed = confirmation(IDENTITY, camera=cameras[0], offset=notice_started - 600_000_022)
        with EventStore(self.source) as store:
            self.assertIs(store.apply(RUN, confirmed), StoreOutcome.APPLIED)
        self.assertIs(self.pipeline.register(Notification(IDENTITY), monotonic_ns() + DISPATCH_NS, Event()),
                      SinkResult.ACCEPTED)
        self.deliver()
        key = IDENTITY + ":confirmed"
        self.wait(lambda: any(row[:2] == [key, cameras[0]] for row in trial.evaluate(NOTICE)),
                  "authorized synthetic notification")
        enforce_timing("SYS-6 / VT-7", {key: monotonic_ns() - confirmed.confirmed_ns}, SYS6_LIMIT_NS)
        trial.click('[aria-label="Close notifications"]')
