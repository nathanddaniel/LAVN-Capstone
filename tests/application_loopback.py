"""Independent Chromium evidence for the real disposable application trial."""

from dataclasses import replace
import json
import os
from pathlib import Path
from threading import Event, Lock, Thread
from time import monotonic, monotonic_ns, sleep

from event_recipient_loopback import _A, _B, _C
from experiments.application_http import Principal, serve_application
from experiments.event_recipients import DeliveryKey
from live_hls import LiveHLS
from notification_browser_fixture import browser_pages
from recording_http import DevelopmentGrant
from test_application_http import sign_in
from test_recording_http import media_path, request
from fixture_sockets import SocketCollector, report_violations, summarize


PAGE = "application"
SYS5_LIMIT_NS = 5_000_000_000
SYS6_LIMIT_NS = 30_000_000_000


def enforce_timing(requirement, observations_ns, limit_ns):
    report = {"requirement": requirement, "limit_ns": limit_ns, "observations_ns": observations_ns}
    print(json.dumps({"application_timing_gate": report}), flush=True)
    violations = {key: elapsed for key, elapsed in observations_ns.items() if not 0 <= elapsed <= limit_ns}
    if not observations_ns or violations:
        raise AssertionError(f"{requirement} timing gate failed at {limit_ns} ns: {violations or 'no observations'}")


def milliseconds(observations_ns):
    return {key: round(value / 1_000_000) for key, value in observations_ns.items()}


VIDEO = """
Array.from(document.querySelectorAll("[data-camera-card]"), card => {
  const video = card.querySelector("video"), label = card.querySelector(".video-frame");
  const box = video.getBoundingClientRect();
  const visible = label.dataset.state === "Live" && !label.querySelector(".video-status")
    && getComputedStyle(video).visibility === "visible" && box.width > 0 && box.height > 0
    && box.top < innerHeight && box.bottom > 0 && document.visibilityState === "visible";
  let serial = null;
  if (visible && video.readyState >= 2 && video.videoWidth) {
    const canvas = document.createElement("canvas");
    canvas.width = video.videoWidth; canvas.height = 1;
    const ctx = canvas.getContext("2d", {willReadFrequently: true});
    ctx.drawImage(video, 0, Math.floor(video.videoHeight / 40), video.videoWidth, 1, 0, 0, canvas.width, 1);
    const row = ctx.getImageData(0, 0, canvas.width, 1).data, cell = Math.floor(canvas.width / 64);
    let value = 0, valid = true;
    for (let bit = 0; bit < 24; ++bit) {
      const pos = ((bit * 2 + 4) * cell + Math.floor(cell / 2)) * 4;
      const a = row[pos], b = row[pos + cell * 4];
      if (Math.min(a,b) > 65 || Math.max(a,b) < 190) valid = false;
      if (a > b) value |= 1 << bit;
    }
    if (valid) serial = value;
  }
  return {id: card.dataset.cameraCard, state: label.dataset.state, visible, serial, attached: Boolean(video.currentSrc),
    w: video.videoWidth, h: video.videoHeight, frames: video.getVideoPlaybackQuality().totalVideoFrames,
    ratio: box.width / box.height};
})
"""
NOTICE = """
(() => Array.from(document.querySelectorAll("[data-notification]")).filter(row => {
  const box = row.getBoundingClientRect(), style = getComputedStyle(row);
  return document.visibilityState === "visible" && style.visibility === "visible" && Number(style.opacity) > 0
    && box.width > 0 && box.height > 0 && box.top < innerHeight && box.bottom > 0;
}).map(row => [row.dataset.notification, row.dataset.camera, row.innerText]))()
"""
START_OBSERVING = """
(() => {
  performance.setResourceTimingBufferSize(6000);
  window.applicationSampleStart = performance.now();
  window.noticeAdditions = {};
  const count = node => {
    if (node.dataset?.notification) {
      const key = node.dataset.notification;
      window.noticeAdditions[key] = (window.noticeAdditions[key] ?? 0) + 1;
    }
    node.querySelectorAll?.("[data-notification]").forEach(count);
  };
  new MutationObserver(changes => {
    for (const change of changes) change.addedNodes.forEach(count);
  }).observe(document.querySelector(".recent"), {childList: true, subtree: true});
  return true;
})()
"""


class ApplicationTrial:
    def __init__(self, case, recipients, psutil, *, catalog, publishers):
        self.case, self.trial, self.catalog, self.psutil = case, recipients, catalog, psutil
        self.publishers = publishers
        self.cameras = tuple(publishers)
        self.lock = Lock()
        self.stop = Event()
        self.samples = 0
        self.observed = {}
        self.errors = []
        self.resources = []
        self.timings = {}
        self.layouts = []

    def evaluate(self, expression):
        with self.lock:
            return self.pages.evaluate(PAGE, expression)

    def expect(self, predicate, label, timeout=12):
        return self.case.wait(predicate, label, timeout)

    def open(self, path):
        self.pages.call("open", page=PAGE, origin=self.server.origin, path=path)

    def click(self, selector):
        self.case.assertTrue(self.evaluate(
            f"(() => {{ const node = document.querySelector({json.dumps(selector)}); if (!node) return false; "
            "node.click(); return true; })()"))

    def viewport(self, width, height, *, reduced=False):
        features = ([{"name": "prefers-reduced-motion", "value": "reduce"},
                     {"name": "prefers-reduced-transparency", "value": "reduce"}] if reduced else [])
        self.pages.call("viewport", page=PAGE, width=width, height=height, features=features)

    def submit(self, name):
        self.expect(lambda: self.evaluate("Boolean(document.querySelector('#access-key'))"), "sign-in form")
        self.evaluate(f"""
            (() => {{
              const field = document.querySelector("#access-key");
              field.value = {json.dumps(self.server.tokens[name])};
              field.form.requestSubmit();
              return true;
            }})()
        """)

    def wait_for_frames(self, start_ns, cameras, previous_source=None):
        observed = {}
        first_serial = {}
        states = {}

        def sample():
            frames = self.evaluate(VIDEO)
            elapsed = monotonic_ns() - start_ns
            advancing = set()
            for row in frames:
                camera, serial = row["id"], row["serial"]
                state = (camera, row["state"], row["visible"], serial is not None)
                states[state] = states.get(state, 0) + 1
                if row["state"] != "Live" or not row["visible"] or serial is None or camera not in cameras:
                    continue
                if previous_source == (camera, serial >> 16):
                    self.recovery_buffer_samples += 1
                    continue
                self.case.assertEqual((row["w"], row["h"]), (1920, 1080))
                self.case.assertEqual(serial >> 16, self.publishers[camera].tag)
                self.case.assertGreater(row["frames"], 0)
                if camera not in observed:
                    observed[camera] = elapsed
                    first_serial[camera] = serial
                elif serial > first_serial[camera]:
                    advancing.add(camera)
            if advancing == set(cameras):
                return observed, elapsed
            return None
        try:
            return self.expect(sample, "independently advancing rendered markers", 16)
        except AssertionError:
            details = self.evaluate("""
              ({ hls: window.Hls?.version, supported: window.Hls?.isSupported(),
                heading: document.querySelector("h1")?.textContent,
                app: document.querySelector(".workspace")?.innerText.slice(0, 600),
                requests: performance.getEntriesByType("resource").slice(-25).map(entry =>
                  [new URL(entry.name).pathname, entry.responseStatus, Math.round(entry.duration)])
              })
            """)
            print(json.dumps({"frame_observations": self.evaluate(VIDEO), "startup_ns": observed,
                              "samples": [(*key, count) for key, count in states.items()], "details": details}),
                  flush=True)
            raise

    def start(self, cleanup):
        both = frozenset(self.cameras)
        self.both = Principal(live=both, recordings=DevelopmentGrant(cameras=both), event_cameras=both,
                              recipient=self.trial.contexts[_C])
        self.single = Principal(live=frozenset({self.cameras[0]}), event_cameras=frozenset({self.cameras[1]}),
                                recipient=self.trial.contexts[_B])
        self.live = LiveHLS(self.case.hls_port, "fixture-hls", self.case.secrets["unused-hls"], self.cameras,
                            control=self.case.control)
        cleanup.callback(lambda: self.case.assertEqual(self.server.socket.fileno(), -1))
        started = monotonic()
        self.server = cleanup.enter_context(serve_application(self.catalog, self.live, self.trial.pipeline, {
            "both": self.both, "single": self.single,
            "receipt": Principal(event_cameras=frozenset({self.cameras[0]}), recipient=self.trial.contexts[_A]),
            "recording": Principal(),
        }, camera_labels={self.cameras[0]: ("Front Door", "Entry"), self.cameras[1]: ("Driveway", "Driveway")}))
        self.timings["adapter_start_ms"] = round((monotonic() - started) * 1000)
        cleanup.callback(self.check_browser_shutdown)
        native_pages = getattr(self.case, "open_desktop_pages", None)
        self.pages = cleanup.enter_context(native_pages(self.server.origin) if native_pages
                                           else browser_pages(loopback_media=True))
        self.browser = self.psutil.Process(self.pages.browser_pid)
        cleanup.callback(self._stop_observing)
        started = monotonic()
        self.open("/")
        if not native_pages:
            self.viewport(1440, 900)
        self.expect(lambda: self.evaluate("Boolean(document.querySelector('#access-key:enabled'))"), "ready sign-in")
        self.timings["navigation_to_sign_in_ms"] = round((monotonic() - started) * 1000)
        if native_pages:
            self.timings["native_process_to_sign_in_ms"] = round((monotonic() - self.pages.native.started) * 1000)
        started_ns = monotonic_ns()
        self.submit("both")
        self.expect(lambda: self.evaluate("Boolean(document.querySelector('.server-state')?.textContent.includes('active'))"),
                    "signed-in shell")
        self.timings["submit_to_active_session_ms"] = round((monotonic_ns() - started_ns) / 1_000_000)
        first, combined = self.wait_for_frames(started_ns, both)
        self.timings["cold_hls_first_frame_ms"] = milliseconds(first)
        self.timings["cold_hls_both_advancing_ms"] = round(combined / 1_000_000)

    def warm(self):
        # Healthy sample: already authenticated, both publishers/recorders/readers running,
        # both muxers recently active, navigate back before the ten-second relay idle cutoff.
        self.click('a[href="/settings"]')
        self.expect(lambda: not self.evaluate("document.querySelectorAll('video').length"), "route releases videos")
        started_ns = monotonic_ns()
        self.click('a[href="/live"]')
        first, combined = self.wait_for_frames(started_ns, self.cameras)
        self.timings["healthy_route_first_frame_ms"] = milliseconds(first)
        self.timings["healthy_route_both_advancing_ms"] = round(combined / 1_000_000)
        print(json.dumps({"application_startup_ms": self.timings}), flush=True)
        with self.case.subTest(requirement="SYS-5 / VT-9"):
            enforce_timing("SYS-5 / VT-9", first | {"both_advancing": combined}, SYS5_LIMIT_NS)
        self.uses_notification_panel = (
            hasattr(self.pages, "native") and self.evaluate("!document.querySelector('.recent').getClientRects().length")
        )
        if self.uses_notification_panel:
            self.click('[aria-label="Notifications"]')
            self.expect(lambda: self.evaluate("Boolean(document.querySelector('.notification-dialog'))"),
                        "native notification panel")
        observer_script = (START_OBSERVING.replace('".recent"', '".notification-dialog"')
                           if self.uses_notification_panel else START_OBSERVING)
        self.case.assertTrue(self.evaluate(observer_script))
        self.observer = Thread(target=self.observe, name="application-chromium-observer")
        self.observer.start()

    def _stop_observing(self):
        self.stop.set()
        if hasattr(self, "observer"):
            self.observer.join(6)
            self.case.assertFalse(self.observer.is_alive())

    def check_browser_shutdown(self):
        owned = getattr(self, "browser_processes", [])
        _, alive = self.psutil.wait_procs(owned, timeout=5)
        self.case.assertFalse(alive, "observed Chromium processes must be reaped")

    def audit_sockets(self, readers, recorders):
        self.browser_processes = [self.browser, *self.browser.children(recursive=True)]
        collector = SocketCollector(self.psutil)
        native = getattr(self.pages, "native", None)
        collector.track(native.process if native else self.browser, "tauri" if native else "chromium",
                        descendants="webview2" if native else "chromium-child")
        collector.track(self.pages.driver, "cdp-observer")
        for source in self.publishers.values():
            collector.track(source.process, "publisher")
        for reader in readers.values():
            if pid := reader.snapshot()[0]:
                collector.track(pid, "detector-reader")
        for items in recorders.values():
            collector.track(items[-1], "recorder")
        collector.track(os.getpid(), "application", ports=(self.server.server_port,))
        relay_ports = (self.case.port, self.case.hls_port)
        if self.case.control:
            relay_ports += (self.case.control[0],)
        collector.track(self.case.relay, "relay", ports=relay_ports)
        timestamp, records = collector.sample()
        self.case.assertFalse(report_violations(timestamp, records, "application-audit"))
        sockets = summarize(records)
        self.case.assertEqual(sum(row["count"] for row in sockets if row["state"] == "LISTENING"
                                  and row["role"] == "relay"), 3 if self.case.control else 2)
        self.case.assertTrue(any(row["state"] == "LISTENING" and row["role"] == "application" for row in sockets))
        return sockets

    def observe(self):
        try:
            while not self.stop.is_set():
                rows = self.evaluate(NOTICE)
                now = monotonic_ns()
                for key, camera, text in rows:
                    self.case.assertIn(camera, self.cameras)
                    self.case.assertIn("Event confirmed", text)
                    self.observed.setdefault(key, (camera, now))
                self.samples += 1
                if self.samples % 10 == 1:
                    processes = [self.browser, *self.browser.children(recursive=True)]
                    rss, cpu, handles = 0, 0.0, 0
                    for process in processes:
                        try:
                            rss += process.memory_info().rss
                            times = process.cpu_times()
                            cpu += times.user + times.system
                            handles += process.num_handles()
                        except self.psutil.NoSuchProcess:
                            pass
                    self.resources.append((now, rss, cpu, handles, len(processes)))
                self.stop.wait(.08)
        except Exception as error:
            self.errors.append(error)

    def recovery(self, cleanup, readers, recorders):
        if self.uses_notification_panel:
            expected = {event + ":confirmed" for event in self.trial.events}
            self.expect(lambda: self.errors or expected <= self.observed.keys(), "native receipt presentations", 10)
            self.click('[aria-label="Close notifications"]')
        target, peer = self.cameras
        self.wait_for_frames(monotonic_ns(), self.cameras)
        target_generation = readers[target].slot.snapshot()[1]
        peer_launches = readers[peer].snapshot()[1]["launches"]
        peer_recorder = recorders[peer][-1]
        target_recorder = recorders[target][-1]
        previous_source = (target, self.publishers[target].tag)
        self.recovery_buffer_samples = 0
        peer_at_start = next(row["frames"] for row in self.evaluate(VIDEO) if row["id"] == peer)
        started = monotonic()
        self.publishers[target].close(abrupt=True)

        def recovering():
            rows = {row["id"]: row for row in self.evaluate(VIDEO)}
            self.case.assertNotIn(rows[peer]["state"], ("Reconnecting", "Offline"))
            return rows[target]["state"] in ("Buffering", "Reconnecting", "Offline") and not rows[target]["visible"]

        self.expect(recovering, "RTSP outage clears affected camera live state", 14)
        self.timings["interruption_to_hidden_ms"] = round((monotonic() - started) * 1000)
        restored_ns = monotonic_ns()
        self.publishers[target] = self.case.publisher(target, 3, cleanup)
        first, _ = self.wait_for_frames(restored_ns, self.cameras, previous_source)
        self.timings["publisher_restart_first_frame_ms"] = milliseconds(first)
        admitted = readers[target].slot.snapshot()[3].get("admitted", 0)
        self.expect(lambda: readers[target].slot.snapshot()[1] > target_generation
                    and readers[target].slot.snapshot()[3].get("admitted", 0) > admitted,
                    "replacement RTSP source admits detector frames")
        self.expect(lambda: recorders[target][-1] is not target_recorder and recorders[target][-1].poll() is None,
                    "affected recorder independently resumes")
        peer_after = next(row["frames"] for row in self.evaluate(VIDEO) if row["id"] == peer)
        self.case.assertGreater(peer_after, peer_at_start + 10)
        self.case.assertEqual(readers[peer].snapshot()[1]["launches"], peer_launches)
        self.case.assertIs(recorders[peer][-1], peer_recorder)
        self.case.assertIsNone(peer_recorder.poll())
        with self.case.subTest(requirement="SG-3 / DT-8"):
            self.case.assertEqual(self.recovery_buffer_samples, 0,
                                  "previous-source Live observations after relaunch")

    def verify(self, archived, readers, recorders):
        targets = {event + ":confirmed": (camera, confirmed)
                   for event, (camera, _, confirmed) in self.trial.events.items()}
        try:
            self.expect(lambda: self.errors or targets.keys() <= self.observed.keys(), "all durable receipts rendered", 10)
        finally:
            self._stop_observing()
            elapsed_ns = {key: self.observed[key][1] - confirmed for key, (_, confirmed) in targets.items()
                          if key in self.observed}
            print(json.dumps({"notification_observations_ns": elapsed_ns,
                              "missing_notifications": sorted(targets.keys() - self.observed.keys())}), flush=True)
        if self.errors:
            raise self.errors[0]
        self.case.assertEqual(self.observed.keys(), targets.keys())
        with self.case.subTest(requirement="SYS-6 / VT-7"):
            enforce_timing("SYS-6 / VT-7", elapsed_ns, SYS6_LIMIT_NS)
        present = {}
        durable = {}
        for key, (camera, confirmed) in targets.items():
            actual, seen = self.observed[key]
            self.case.assertEqual(actual, camera)
            self.case.assertGreaterEqual(seen, confirmed)
            present.setdefault(camera, []).append(round((seen - confirmed) / 1_000_000))
            if hasattr(self.pages, "native"):
                receipt = self.trial.receipts[DeliveryKey(key.removesuffix(":confirmed"), _C)][0]
                durable.setdefault(camera, []).append(round((receipt - confirmed) / 1_000_000))
        self.case.assertEqual(self.evaluate("Object.values(window.noticeAdditions).sort()"), [1] * len(targets))
        active_requests = self._polling_metrics()
        sockets = self.audit_sockets(readers, recorders)
        self._visual()
        lifecycle = self._lifecycle()
        identity = archived[self.cameras[0]][0].segment_id
        self.server.set_access("recording", Principal(recordings=DevelopmentGrant(recordings=frozenset({identity}))))
        self._http_matrix(identity, archived[self.cameras[1]][0].segment_id)
        first, last = self.resources[0], self.resources[-1]
        seconds = (last[0] - first[0]) / 1_000_000_000
        return {"timing_ms": self.timings, "notifications_ms": present, "samples": self.samples,
                **({"durable_receipts_ms": durable} if hasattr(self.pages, "native") else {}),
                "browser_process_tree": {"sample_seconds": round(seconds, 2),
                    "peak_mib": round(max(row[1] for row in self.resources) / 1048576, 1),
                    "average_one_core_pct": round((last[2] - first[2]) / seconds * 100, 1),
                    "peak_handles": max(row[3] for row in self.resources),
                    "peak_processes": max(row[4] for row in self.resources)},
                "layouts": self.layouts, "lifecycle": lifecycle, "polling": active_requests, "sockets": sockets,
                "pre_restart_marker_samples_after_restart": self.recovery_buffer_samples}

    def _polling_metrics(self):
        if hasattr(self.pages, "native"):
            self.case.assertTrue(self.evaluate("""
                performance.getEntriesByType("resource").every(entry => {
                    const url = new URL(entry.name);
                    return url.origin === location.origin && !url.username && !url.password;
                })
            """))
        result = self.evaluate(r"""
            (() => {
                const entries = performance.getEntriesByType("resource").filter(
                  e => e.startTime >= window.applicationSampleStart &&
                    /\/api\/(session$|notification\/inbox$|live\/cameras$)/.test(e.name)
                );
                const count = path => entries.filter(e => new URL(e.name).pathname === path).length;
                const overlap = entries.map(row => entries.filter(
                  other => other.startTime <= row.startTime && row.startTime < other.responseEnd
                ).length);
                return {peak_concurrent_control_reads: Math.max(0, ...overlap),
                  session_requests: count("/api/session"), inbox_requests: count("/api/notification/inbox"),
                  observation_ms: Math.round(Math.max(...entries.map(e => e.responseEnd)) -
                    Math.min(...entries.map(e => e.startTime)))};
            })()
        """)
        self.case.assertGreater(result["session_requests"], 0)
        self.case.assertLessEqual(result["peak_concurrent_control_reads"], 1)
        return result

    def _visual(self):
        output = os.environ.get("LAVN_APPLICATION_EVIDENCE")
        directory = Path(output).resolve() if output else None
        if directory:
            directory.mkdir(parents=True, exist_ok=True)
        for width, height in ((1440, 900), (1366, 768), (960, 760), (390, 844)):
            self.viewport(width, height, reduced=width == 390)
            layout = self.evaluate("""
                (() => {
                  const box = node => node.getBoundingClientRect();
                  const cards = [...document.querySelectorAll(".video-frame")];
                  const controls = Array.from(document.querySelectorAll("a,button"))
                    .filter(node => node.getClientRects().length && !node.classList.contains("skip-link"));
                  return {overflow: document.documentElement.scrollWidth > innerWidth,
                    drawer: getComputedStyle(document.querySelector(".recent")).display !== "none",
                    sideBySide: box(cards[0]).top === box(cards[1]).top,
                    ratios: cards.map(node => box(node).width / box(node).height),
                    controlsFit: controls.every(node => box(node).left >= 0 && box(node).right <= innerWidth),
                    videoFilter: getComputedStyle(cards[0]).backdropFilter,
                    motion: getComputedStyle(document.querySelector("nav a")).transitionDuration,
                    glass: getComputedStyle(document.querySelector(".rail")).backdropFilter};
                })()
            """)
            self.case.assertFalse(layout["overflow"])
            self.case.assertTrue(layout["controlsFit"])
            self.case.assertEqual(layout["videoFilter"], "none")
            self.case.assertEqual(layout["drawer"], width >= 1366)
            self.case.assertEqual(layout["sideBySide"], width > 570)
            self.case.assertTrue(all(abs(ratio - 16 / 9) < .02 for ratio in layout["ratios"]))
            if width == 390:
                self.case.assertEqual((layout["motion"], layout["glass"]), ("0s", "none"))
            if directory:
                self.pages.call("screenshot", page=PAGE, path=str(directory / f"live-{width}x{height}.png"))
            self.layouts.append({"width": width, "height": height, **layout})
        if hasattr(self.pages, "native"):
            self.pages.call("reset-viewport", page=PAGE)
        else:
            self.viewport(1440, 900)

    def _lifecycle(self):
        focus = '[aria-label="Focus Front Door"]'
        self.click(focus)
        self.expect(lambda: self.evaluate("document.querySelectorAll('video').length === 1"), "focus releases second player")
        self.expect(lambda: self.evaluate("document.activeElement === document.querySelector('.filters > button')"),
                    "keyboard focus moves to Back to grid")
        self.click(".filters > button")
        self.expect(lambda: self.evaluate("document.querySelectorAll('video').length === 2"), "grid restores both camera cards")
        self.expect(lambda: self.evaluate("document.activeElement?.getAttribute('aria-label') === 'Focus Front Door'"),
                    "keyboard focus returns to camera control")
        self.click('.zone-filters button:nth-child(2)')
        self.click(focus)
        self.click(".filters > button")
        self.case.assertEqual(self.evaluate("document.querySelector('.zone-filters [aria-pressed=true]').textContent"), "Entry")
        self.click(".zone-filters button:first-child")
        self.evaluate("window.releasedPlayers = [...document.querySelectorAll('video')]; true")
        self.click('a[href="/events"]')
        self.expect(lambda: not self.evaluate("document.querySelectorAll('video').length"), "route closes both players")
        released = """
            window.releasedPlayers.map(video => ({source: video.hasAttribute("src"), object: Boolean(video.srcObject),
              child: Boolean(video.querySelector("source")), paused: video.paused, ready: video.readyState,
              buffered: video.buffered.length}))
        """
        empty = {"source": False, "object": False, "child": False, "paused": True, "ready": 0, "buffered": 0}
        self.expect(lambda: self.evaluate(released) == [empty, empty], "route clears both media inputs and buffers")
        sleep(.25)
        self.evaluate("performance.clearResourceTimings(); true")
        sleep(.9)
        self.case.assertEqual(self.evaluate(r"""
            performance.getEntriesByType("resource").filter(entry => /\/api\/(notification|live)\//.test(entry.name)).length
        """), 0)
        self.click('[aria-label="Notifications"]')
        self.expect(lambda: len(self.evaluate(NOTICE)) == 5, "global panel shows authorized receipts off Live")
        self.click('[aria-label="Close notifications"]')
        return {"peak_live_players": 2, "focus_players": 1, "nonlive_players": 0,
                "nonlive_live_or_inbox_polls": 0}

    def _http_matrix(self, identity, peer):
        full, _, _ = sign_in(self.server, "both")
        one, _, _ = sign_in(self.server, "single")
        exact, _, _ = sign_in(self.server, "recording")
        first, second = self.cameras
        other_feed = f"/api/live/{second}/index.m3u8"
        self.case.assertEqual(request(self.server, "GET", other_feed, one)[0], 403)
        self.case.assertEqual(request(self.server, "GET", "/api/cameras", one)[0], 200)
        self.case.assertEqual(json.loads(request(self.server, "GET", "/api/cameras", one)[2])["cameras"], [])
        self.case.assertEqual(json.loads(request(self.server, "GET", "/api/live/cameras", exact)[2])["cameras"], [])
        self.case.assertEqual(request(self.server, "GET", f"/api/live/{first}/index.m3u8", exact)[0], 403)
        status, _, catalog = request(self.server, "GET", f"/api/cameras/{first}/recordings", exact)
        self.case.assertEqual((status, len(json.loads(catalog)["items"])), (200, 1))
        status, _, payload = request(self.server, "GET", media_path(identity), exact | {"Range": "bytes=0-7"})
        self.case.assertEqual((status, payload[4:8]), (206, b"ftyp"))
        self.case.assertEqual(request(self.server, "GET", media_path(peer), exact)[0], 403)
        self.case.assertEqual(request(self.server, "GET", media_path(identity), one)[0], 403)
        self.case.assertEqual(request(self.server, "GET", media_path(identity), full | {"Range": "bytes=0-7"})[0], 206)
        self.case.assertEqual(request(self.server, "GET", other_feed)[0], 401)
        if hasattr(self.pages, "native"):
            historical_fetch = (f"fetch({json.dumps(media_path(identity))}, "
                                "{headers: {Range: 'bytes=0-7'}}).then(response => response.status)")
            self.case.assertEqual(self.evaluate(historical_fetch), 206)
        self.click(".sign-out")
        self.expect(lambda: self.evaluate("Boolean(document.querySelector('#access-key:enabled'))"), "logout")
        self.case.assertEqual(self.evaluate("document.querySelectorAll('video,[data-notification]').length"), 0)
        self.submit("single")
        self.wait_for_frames(monotonic_ns(), {first})
        self.case.assertEqual([row["id"] for row in self.evaluate(VIDEO)], [first])
        if hasattr(self.pages, "native"):
            self.case.assertEqual(self.evaluate(historical_fetch), 403)
        if self.uses_notification_panel:
            self.click('[aria-label="Notifications"]')
        self.expect(lambda: len(self.evaluate(NOTICE)) == 1, "mismatched event scope shows peer receipt")
        self.case.assertEqual([row[1] for row in self.evaluate(NOTICE)], [second])
        started = monotonic()
        self.server.set_access("single", replace(self.single, live=frozenset(), event_cameras=frozenset()))
        self.expect(lambda: self.evaluate("document.querySelectorAll('video,[data-notification]').length === 0"),
                    "revocation removes video and notifications")
        self.timings["scope_revocation_removal_ms"] = round((monotonic() - started) * 1000)
        self.server.set_access("single", None)
        self.expect(lambda: self.evaluate("Boolean(document.querySelector('#access-key:enabled'))"), "invalidated session")
        self.case.assertEqual(request(self.server, "GET", "/api/session", one)[0], 401)
