"""Fixed marked-source recovery matrix using the real Chromium and WebView2 clients."""

from contextlib import ExitStack
import json
import os
from time import monotonic, monotonic_ns, sleep
import unittest
from http.client import HTTPConnection

import test_application_integration as application
from application_loopback import ApplicationTrial, PAGE, VIDEO
from desktop_fixture import desktop_pages
from experiments.application_http import DIST, Principal, serve_application
from test_application_http import RelayFixture, sign_in
from test_notification_browser import wait_for
from live_hls import LiveError
from live_hls import LiveHLS
from recording_catalog import RecordingCatalog
from recording_index import RecordingIndex
from test_recording_http import request


# Target camera index and controlled relaunch offset after concealment.
MATRIX = ((0, 0), (1, .4), (0, .15))
MONITOR = """
(() => {
  const sample = () => """ + VIDEO.strip() + """;
  const rows = [];
  let marking = true, occupied = false, overflow = false;
  let timer;
  const frameCallbacks = new Map();
  const collect = () => {
    if (!marking || occupied) return;
    occupied = true;
    queueMicrotask(() => {
      occupied = false;
      if (!marking) return;
      if (rows.length >= 1600) { overflow = true; return; }
      rows.push([performance.now(), sample()]);
    });
  };
  for (const video of document.querySelectorAll('[data-camera-card] video')) {
    const frame = () => {
      collect();
      if (marking) frameCallbacks.set(video, video.requestVideoFrameCallback(frame));
    };
    frameCallbacks.set(video, video.requestVideoFrameCallback(frame));
  }
  const states = new MutationObserver(collect);
  for (const root of document.querySelectorAll(".video-frame")) {
    states.observe(root, {attributes: true, attributeFilter: ["data-state"]});
  }
  // Observe the paint following a state transition even with no new decoded frame.
  timer = requestAnimationFrame(collect);
  window.sourceObservation = {
    current: (target, peer, replacement) => {
      const hide = rows.find(([, frames]) => frames.some(row => row.id === target && !row.visible))?.[0];
      const old = [], fresh = [], peerFrames = new Map();
      let lastFresh;
      for (const [time, frames] of rows) {
        for (const row of frames) {
          if (!row.visible || row.serial === null) continue;
          if (row.id === peer && !peerFrames.has(row.serial)) peerFrames.set(row.serial, time);
          if (row.id !== target || hide == null || time < hide) continue;
          if ((row.serial >> 16) !== replacement) old.push([time, row.serial]);
          if ((row.serial >> 16) === replacement && (lastFresh == null || row.serial > lastFresh)) {
            lastFresh = row.serial;
            fresh.push([time, row.serial]);
          }
        }
      }
      const peerTimes = [...peerFrames.values()];
      return {hide, oldCount: old.length, oldDistinct: new Set(old.map(([, serial]) => serial)).size,
        firstOld: old[0]?.[0], lastOld: old.at(-1)?.[0],
        oldAfterFresh: old.some(([time]) => fresh.length && time >= fresh[0][0]),
        fresh: fresh.length, first: fresh[0]?.[0], last: fresh.at(-1)?.[0],
        peerDistinct: peerTimes.length, peerMaxGap: Math.max(0, ...peerTimes.slice(1).map((t, i) => t - peerTimes[i])),
        samples: rows.length, overflow};
    },
    stop: () => {
      marking = false;
      states.disconnect();
      cancelAnimationFrame(timer);
      for (const [video, callback] of frameCallbacks) video.cancelVideoFrameCallback(callback);
    }
  };
  return performance.now();
})()
"""


def run_reconnect_matrix(trial, runtime, stack, scoped, *, audit=False, mark=None, collector=None):
    case, cameras, publishers = trial.case, trial.cameras, trial.publishers
    results = []
    socket_failures = []
    for cycle, (target_index, offset) in enumerate(MATRIX, 1):
        target, peer = cameras[target_index], cameras[1 - target_index]
        old = publishers[target]
        replacement = cycle + 2
        query = f"sourceObservation.current({json.dumps(target)}, {json.dumps(peer)}, {replacement})"
        if mark:
            mark(f"reconnect-{cycle}-interruption")
        trial.evaluate(MONITOR)
        started = monotonic()
        browser_started = trial.evaluate("performance.now()")
        old.close(abrupt=True)
        concealed = case.wait(lambda: (sample if "hide" in (sample := trial.evaluate(query)) else None),
                              "camera concealment", 14)
        if mark:
            mark(f"reconnect-{cycle}-concealed")
        sleep(offset)
        if mark:
            mark(f"reconnect-{cycle}-recovery")
        browser_relaunch = trial.evaluate("performance.now()")
        relaunch = monotonic()
        publishers[target] = case.publisher(target, replacement, stack)
        if collector:
            collector.track(publishers[target].process, "publisher")
        try:
            case.assertEqual(request(trial.server, "GET", f"/api/live/{target}/generation", scoped[peer])[0], 403)
            case.assertEqual(request(trial.server, "GET", f"/api/live/{peer}/generation", scoped[peer])[0], 200)
            case.wait(lambda: trial.evaluate(query)["fresh"] >= 12, "sustained replacement presentation", 24)
        finally:
            trial.evaluate("sourceObservation.stop(); true")
            sample = trial.evaluate(query)
            result = dict(runtime=runtime, cycle=cycle, camera=target, old_tag=old.tag, new_tag=replacement,
                          interruption_ms=0, conceal_ms=round(concealed["hide"] - browser_started),
                          relaunch_ms=round((relaunch - started) * 1000),
                          fresh_after_relaunch_ms=(round(sample["first"] - browser_relaunch) if sample["fresh"] else None),
                          sustained_after_interruption_ms=(round(sample["last"] - browser_started) if sample["fresh"] else None),
                          **sample)
            print(json.dumps({"source_reconnect": result}), flush=True)
            results.append(result)
        case.assertFalse(sample["overflow"])
        case.assertGreater(sample["peerDistinct"], 15)
        case.assertLess(sample["peerMaxGap"], 2000)
        case.assertEqual(request(trial.server, "GET", f"/api/live/{target}/index.m3u8")[0], 401)
        if audit:
            try:
                sockets = trial.audit_sockets({}, {})
            except AssertionError:
                socket_failures.append(cycle)
            else:
                print(json.dumps({"source_reconnect_sockets": sockets, "runtime": runtime, "cycle": cycle}),
                      flush=True)
    case.assertEqual([result["oldCount"] for result in results], [0] * len(MATRIX))
    case.assertFalse(any(result["oldAfterFresh"] for result in results))
    if audit:
        release_live(trial)
    case.assertEqual(socket_failures, [], "strict socket audit failed during reconnect matrix")
    return results


def release_live(trial):
    trial.evaluate("window.released = [...document.querySelectorAll('video')]; true")
    trial.click('a[href="/settings"]')
    trial.expect(lambda: trial.evaluate("""
        location.pathname === '/settings' && released.length === 2 && released.every(video =>
            !video.isConnected && !video.hasAttribute('src') && !video.srcObject &&
            !video.querySelector('source') && video.paused && video.readyState === 0 &&
            video.buffered.length === 0)
    """), "released media inputs and buffers")


@unittest.skipUnless(os.environ.get("LAVN_RUN_SOURCE_GENERATION") == "corrected", "enable LAVN_RUN_SOURCE_GENERATION")
class SourceReconnectTests(unittest.TestCase):
    wait = application.ApplicationIntegration.wait
    listener_ready = application.ApplicationIntegration.listener_ready
    publisher = application.ApplicationIntegration.publisher
    url = application.ApplicationIntegration.url
    check_cleanup = application.ApplicationIntegration.check_cleanup

    def setUp(self):
        self.assertTrue(application.tools.FFMPEG and application.tools.FFPROBE and application.tools.MEDIAMTX)
        self.addCleanup(self.check_cleanup)
        application.detector.DetectorInputLiveTests.setUp(self, with_hls=True, source_generations=True)

    def exercise(self, runtime, open_pages):
        with ExitStack() as stack:
            cameras = tuple(application.detector.CAMERAS)
            control = HTTPConnection("127.0.0.1", self.control[0], timeout=2)
            try:
                control.request("GET", f"/v3/paths/get/{cameras[0]}")
                with control.getresponse() as denied:
                    self.assertEqual(denied.status, 401)
            finally:
                control.close()
            publishers = {camera: self.publisher(camera, tag, stack) for tag, camera in enumerate(cameras, 1)}
            live = LiveHLS(self.hls_port, "fixture-hls", self.secrets["unused-hls"], cameras, control=self.control)
            RecordingIndex(self.root, camera_ids=cameras)
            server = stack.enter_context(serve_application(
                RecordingCatalog(self.root, camera_ids=cameras), live, None,
                {"both": Principal(live=frozenset(cameras)),
                 **{camera: Principal(live=frozenset({camera})) for camera in cameras}}, dist=DIST,
            ))
            scoped = {camera: sign_in(server, camera)[0] for camera in cameras}
            pages = stack.enter_context(open_pages(server.origin))
            psutil = application.detector.psutil
            trial = ApplicationTrial(self, None, psutil, catalog=None, publishers=publishers)
            trial.server, trial.pages = server, pages
            trial.browser = psutil.Process(pages.browser_pid)
            trial.open("/")
            trial.submit("both")
            trial.wait_for_frames(monotonic_ns(), cameras)
            run_reconnect_matrix(trial, runtime, stack, scoped, audit=True)

    def test_chromium_reconnect_matrix(self):
        self.exercise("Chromium", lambda _: application.browser.browser_pages(loopback_media=True))

    def test_webview2_reconnect_matrix(self):
        self.exercise("WebView2", desktop_pages)


PLAYER_FAULTS = """
(() => {
  const callbacks = new WeakMap();
  const players = [];
  let ticks = 0;
  HTMLVideoElement.prototype.requestVideoFrameCallback = function(callback) {
    callbacks.set(this, callback);
    return ++ticks;
  };
  // Retain callbacks even after cancellation to inject a late native callback.
  HTMLVideoElement.prototype.cancelVideoFrameCallback = () => {};
  window.Hls = class {
    static isSupported() { return true; }
    static Events = {ERROR: "error"};
    constructor() { players.push(this); }
    loadSource(url) { this.url = url; }
    attachMedia(video) { this.video = video; }
    destroy() { this.destroyed = true; }
    on(_name, callback) { this.emitError = callback; }
  };
  const frame = number => ({mediaTime: number / 20, presentedFrames: number});
  window.playerFaults = {
    players,
    callback: () => callbacks.get(players.at(-1).video),
    frame: number => callbacks.get(players.at(-1).video)(performance.now(), frame(number)),
    late: (callback, number) => callback(performance.now(), frame(number)),
  };
  return true;
})()
"""


class ControlledRelay(RelayFixture):
    cameras = ("camera-1",)

    def __init__(self):
        self.value = "a" * 32

    def generation(self, camera, deadline):
        if self.value is None:
            raise LiveError(503, "live_generation_unavailable")
        return self.value


@unittest.skipUnless(application.browser.BROWSER_AVAILABLE, "set LAVN_TEST_BROWSER and build the React frontend")
class SourcePlayerFaultTests(unittest.TestCase):
    @staticmethod
    def wait(predicate, label, timeout=5):
        return wait_for(predicate, label, seconds=timeout)

    def test_sg3_sg7_late_frames_uncertainty_and_route_teardown(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path

        relay = ControlledRelay()
        with TemporaryDirectory(prefix="lavn-source-player-") as path, ExitStack() as stack:
            root = Path(path)
            RecordingIndex(root, camera_ids=relay.cameras)
            server = stack.enter_context(serve_application(
                RecordingCatalog(root, camera_ids=relay.cameras), relay, None,
                {"both": Principal(live=frozenset(relay.cameras))}, dist=DIST,
            ))
            pages = stack.enter_context(application.browser.browser_pages())
            trial = ApplicationTrial(self, None, None, catalog=None, publishers={})
            trial.server, trial.pages = server, pages
            trial.open("/")
            self.assertTrue(trial.evaluate(PLAYER_FAULTS))
            trial.submit("both")
            state = "document.querySelector('.video-frame')?.dataset.state"

            def installed(count):
                wait_for(lambda: trial.evaluate(f"playerFaults.players.length === {count}"), "player instance")

            installed(1)
            trial.evaluate("window.oldFrame = playerFaults.callback(); playerFaults.frame(1); true")
            self.assertNotEqual(trial.evaluate(state), "Live")
            trial.evaluate("playerFaults.frame(2); true")
            wait_for(lambda: trial.evaluate(state) == "Live", "advancing presentation")
            relay.value = None
            wait_for(lambda: trial.evaluate("playerFaults.players[0].destroyed === true"), "uncertain source invalidation")
            self.assertNotEqual(trial.evaluate(state), "Live")
            trial.evaluate("playerFaults.late(oldFrame, 3); playerFaults.late(oldFrame, 4); true")
            self.assertNotEqual(trial.evaluate(state), "Live")
            relay.value = "b" * 32
            installed(2)
            trial.evaluate("playerFaults.late(oldFrame, 5); playerFaults.frame(1); true")
            self.assertNotEqual(trial.evaluate(state), "Live")
            trial.evaluate("playerFaults.frame(2); true")
            wait_for(lambda: trial.evaluate(state) == "Live", "replacement advances")

            # Hold a successful status reply in the browser across route teardown.
            self.assertTrue(trial.evaluate("""
                (() => {
                  const ordinary = window.fetch;
                  window.sourceHeld = false;
                  const untilReleased = new Promise(resolve => { window.releaseSource = resolve; });
                  window.fetch = async (path, options) => {
                    const response = await ordinary(path, options);
                    if (typeof path === "string" && path.endsWith("/generation")) {
                      window.sourceHeld = true;
                      await untilReleased;
                    }
                    return response;
                  };
                  return true;
                })()
            """))
            relay.value = "c" * 32
            wait_for(lambda: trial.evaluate("sourceHeld"), "staged generation response")
            trial.click('a[href="/settings"]')
            wait_for(lambda: trial.evaluate("playerFaults.players[1].destroyed === true"), "route destroys replacement")
            trial.evaluate("releaseSource(); true")
            self.assertTrue(trial.evaluate("""
                new Promise(resolve => setTimeout(() => resolve(playerFaults.players.length === 2 &&
                    !document.querySelector('video')), 150))
            """))

            # A fresh route may reconnect. Revocation of that attempt blocks its callbacks.
            trial.click('a[href="/live"]')
            installed(3)
            trial.evaluate("window.revokedFrame = playerFaults.callback(); true")
            server.set_access("both", Principal())
            wait_for(lambda: trial.evaluate("playerFaults.players[2].destroyed === true"), "revocation destroys pending player")
            trial.evaluate("playerFaults.late(revokedFrame, 1); playerFaults.late(revokedFrame, 2); true")
            self.assertNotEqual(trial.evaluate(state), "Live")
