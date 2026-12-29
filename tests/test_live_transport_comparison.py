"""Opt-in Windows socket controls and disposable transport comparison."""

from collections import Counter
from contextlib import closing, contextmanager
from http.cookiejar import CookieJar
from http.server import ThreadingHTTPServer
from ipaddress import ip_address
import json
import os
from pathlib import Path
from secrets import token_urlsafe
import signal
import sqlite3
from statistics import median
import subprocess
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic, sleep
import unittest
from urllib.error import HTTPError
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPCookieProcessor, HTTPRedirectHandler, ProxyHandler, build_opener

import test_live_loopback as whep
import test_recording_http as historical
from recording_catalog import RecordingCatalog
from recording_http import DevelopmentGrant


HLS_ASSETS = whep.ASSETS.parent / "live_hls"
ENABLED = (os.environ.get("LAVN_RUN_COMPARE") == "1" and os.name == "nt"
           and whep.BROWSER and whep.NODE and whep.POWERSHELL
           and whep.faults.MEDIAMTX and whep.faults.FFMPEG and whep.faults.FFPROBE)


def address_class(endpoint):
    host = endpoint.rsplit(":", 1)[0].strip("[]").split("%", 1)[0]
    if host == "*":
        return "unreported"
    address = ip_address(host)
    address = getattr(address, "ipv4_mapped", None) or address
    if address.is_unspecified:
        return "wildcard"
    return "loopback" if address.is_loopback else "nonloopback"


def parse_sockets(output, roles):
    sockets = Counter()
    for line in output.splitlines():
        fields = line.split()
        if len(fields) < 4 or fields[0] not in ("TCP", "UDP") or not fields[-1].isdigit():
            continue
        pid = int(fields[-1])
        if pid in roles:
            protocol, local, remote = fields[:3]
            state = fields[3] if protocol == "TCP" else "BOUND"
            sockets[(roles[pid], protocol, state, address_class(local), address_class(remote))] += 1
    return [{"role": role, "transport": transport, "state": state, "local": local, "remote": remote, "count": count}
            for (role, transport, state, local, remote), count in sorted(sockets.items())]


def audit_sockets(browser, **roots):
    processes = whep.process_sample({"chromium": browser.chrome.pid, **roots})
    browser_ids = [str(row["pid"]) for row in processes if row["role"] == "chromium"]
    command = (
        "$filter='" + " OR ".join("ProcessId=" + pid for pid in browser_ids) + "';"
        "Get-CimInstance Win32_Process -Filter $filter | ForEach-Object {"
        "if ($_.CommandLine -like '*network.mojom.NetworkService*') { $_.ProcessId } }"
    )
    result = subprocess.run([whep.POWERSHELL, "-NoProfile", "-NonInteractive", "-Command", command],
                            capture_output=True, text=True, check=True, timeout=10)
    network_ids = {int(line.strip()) for line in result.stdout.splitlines() if line.strip().isdigit()}
    roles = {row["pid"]: row["role"] for row in processes}
    for pid in roles:
        if roles[pid] == "chromium":
            roles[pid] = ("chromium-root" if pid == browser.chrome.pid
                          else "chromium-network" if pid in network_ids else "chromium-child")
    roles[os.getpid()] = "viewer-host"
    result = subprocess.run(["netstat", "-ano"], capture_output=True, text=True, check=True, timeout=10)
    return parse_sockets(result.stdout, roles)


def nonlocal_bound(rows):
    return [row for row in rows if row["local"] != "loopback"
            and (row["transport"] == "UDP" or row["state"] == "LISTENING")]


def note_audit(label, browser, **roots):
    rows = audit_sockets(browser, **roots)
    print(json.dumps({"audit": label, "sockets": rows, "nonlocal_bound": nonlocal_bound(rows)}), flush=True)
    return rows


@contextmanager
def historical_control():
    case = historical.RecordingHTTPTests()
    case.setUpClass()
    try:
        case.setUp()
        with case.server(DevelopmentGrant(frozenset({case.identity.camera_id}))) as server:
            cookie = historical.sign_in(server, case.token)["Cookie"]
            yield server, historical.media_path(case.identity), cookie
    finally:
        case.doCleanups()
        case.tearDownClass()


class LocalRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        old, new = urlsplit(req.full_url), urlsplit(newurl)
        if (old.scheme, old.netloc) != (new.scheme, new.netloc):
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def local_opener():
    return build_opener(ProxyHandler({}), LocalRedirect(), HTTPCookieProcessor(CookieJar()))


def local_get(url, limit, timeout=4, *, opener=None):
    destination = urlsplit(url)
    if destination.scheme != "http" or destination.hostname != "127.0.0.1":
        raise ValueError("fixture HTTP target must be IPv4 loopback")
    with (opener or local_opener()).open(url, timeout=timeout) as response:
        data = response.read(limit + 1)
        if len(data) > limit:
            raise ValueError("fixture HTTP response exceeded the byte limit")
        return data, response.headers.get_content_type()


def hls_config(rtsp, hls, origin):
    common, _, tail = whep.relay_config(rtsp, hls, 0, origin).partition("webrtc: yes\n")
    _, _, permissions = tail.partition("authInternalUsers:\n")
    return common.replace("hls: no\n", "hls: yes\n") + (
        "webrtc: no\n"
        f"hlsAddress: 127.0.0.1:{hls}\nhlsAllowOrigins: [{json.dumps(origin)}]\n"
        "hlsVariant: lowLatency\nhlsAlwaysRemux: no\nhlsSegmentCount: 7\n"
        "hlsSegmentDuration: 1s\nhlsPartDuration: 200ms\nhlsMuxerCloseAfter: 10s\n"
        "authInternalUsers:\n" + permissions
    )


class HLSViewerHandler(whep.ViewerHandler):
    def send_header(self, keyword, value):
        if keyword == "Content-Security-Policy":
            value += "; media-src blob:; worker-src blob:"
        super().send_header(keyword, value)


class MarkedPublishers:
    """Same encoder settings, with a pre-encode host-clock barcode."""

    def publisher_url(self, name):
        return f"rtsp://127.0.0.1:{self.rtsp_port}/{name}"

    def start_publisher(self, name, restored=False):
        color = (whep.RESTORED if restored else whep.ORIGINAL)[name]
        color = "lime" if color == "green" else color
        marks = [f"drawbox=x=0:y=0:w=160:h=160:color={color}:t=fill",
                 "drawbox=x=200:y=20:w=192:h=16:color=black:t=fill"]
        for bit in range(12):
            # Gray code changes only one bit per 100 ms, including at rollover.
            quarter = f"mod(floor(mod(floor(time(0)*10),4096)/{1 << bit}),4)"
            marks.append(f"drawbox=x={200 + bit * 16}:y=20:w=16:h=16:color=white:t=fill:"
                         f"enable='between({quarter},1,2)'")
        self.publishers[name] = self.spawn(
            [whep.faults.FFMPEG, "-nostdin", "-v", "error", "-re", "-f", "lavfi", "-i",
             "testsrc2=size=1920x1080:rate=20", "-vf", ",".join(marks),
             "-an", "-c:v", "libx264", "-threads", "2", "-preset", "ultrafast", "-tune", "zerolatency",
             "-profile:v", "baseline", "-pix_fmt", "yuv420p", "-bf", "0", "-g", "20", "-keyint_min", "20",
             "-sc_threshold", "0", "-b:v", "2M", "-maxrate", "2M", "-bufsize", "2M",
             "-f", "rtsp", "-rtsp_transport", "tcp", self.publisher_url(name)],
            f"{name}-publisher-{'restored' if restored else 'initial'}.log",
        )


class MarkedWhepFixture(MarkedPublishers, whep.LiveFixture):
    pass


class HLSFixture(MarkedPublishers, whep.LiveFixture):
    def setUp(self):
        temporary = TemporaryDirectory(prefix="lavn-low-latency-hls-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.archive = self.root / "archive"
        self.archive.mkdir()
        self.publishers = {}
        self.rtsp_port, self.hls_port = whep.tcp_ports(2)
        self.viewer = ThreadingHTTPServer((whep.faults.LOOPBACK, 0), HLSViewerHandler)
        self.viewer_origin = f"http://127.0.0.1:{self.viewer.server_port}"
        self.hls_origin = self.viewer.whep_origin = f"http://127.0.0.1:{self.hls_port}"
        self.viewer.assets = {
            "/": ("text/html", (HLS_ASSETS / "index.html").read_bytes()),
            "/viewer.js": ("text/javascript", (HLS_ASSETS / "viewer.js").read_bytes()),
            "/config.js": ("text/javascript",
                           f"window.experimentOrigin = {json.dumps(self.hls_origin)};".encode("ascii")),
        }
        self.viewer_thread = Thread(target=self.viewer.serve_forever, kwargs={"poll_interval": 0.05})
        self.viewer_thread.start()
        self.addCleanup(self.close_viewer)
        config = self.root / "mediamtx.yml"
        config.write_text(hls_config(self.rtsp_port, self.hls_port, self.viewer_origin), encoding="ascii")
        started = monotonic()
        self.server = self.spawn([whep.faults.MEDIAMTX, str(config)], "mediamtx.log")
        self.wait_for(lambda: self.listener_ready() and self.tcp_ready(self.hls_port), "HLS and RTSP listeners", 8)
        self.relay_ms = round((monotonic() - started) * 1000)
        try:
            data, content_type = local_get(self.hls_origin + "/camera-1/hls.min.js", 2_000_000)
        except (HTTPError, OSError, ValueError):
            raise AssertionError("installed MediaMTX does not provide a usable local hls.js asset") from None
        if content_type not in ("text/javascript", "application/javascript") or b"Hls" not in data:
            raise AssertionError("installed MediaMTX did not serve a compatible HLS player")
        self.viewer.assets["/runtime.js"] = ("text/javascript", data)

    def check_playlist(self):
        target = self.hls_origin + "/camera-1/index.m3u8"
        opener = local_opener()
        master, _ = local_get(target, 65_536, opener=opener)
        uri = next(line for line in master.decode("utf-8").splitlines() if line and not line.startswith("#"))
        child_url = urljoin(target, uri)
        if urlsplit(child_url).netloc != urlsplit(self.hls_origin).netloc:
            raise AssertionError("HLS playlist referred outside the local HLS listener")
        child, _ = local_get(child_url, 131_072, opener=opener)
        lines = child.decode("utf-8").splitlines()
        tags = [line for line in lines if line.startswith(("#EXT-X-PART-INF:", "#EXT-X-SERVER-CONTROL:",
                                                          "#EXT-X-TARGETDURATION:"))]
        if not any(line.startswith("#EXT-X-PART:") for line in lines):
            raise AssertionError("installed relay playlist did not contain low-latency parts")
        return tags


@contextmanager
def fixture_for(kind):
    fixture = kind()
    try:
        fixture.setUp()
        yield fixture
    finally:
        fixture.doCleanups()


def source_ages(browser):
    stamps = browser.evaluate("""
      (() => {
        if (!window.stampCanvas) {
          window.stampCanvas = document.createElement("canvas");
          window.stampCanvas.width = 12;
          window.stampCanvas.height = 1;
        }
        const context = window.stampCanvas.getContext("2d", {willReadFrequently:true});
        const ages = {};
        const ahead = {};
        for (const name of ["camera-1", "camera-2"]) {
          const video = document.querySelector("#" + name + " video");
          context.drawImage(video, 200, 24, 192, 8, 0, 0, 12, 1);
          const strip = context.getImageData(0, 0, 12, 1).data;
          let gray = 0;
          for (let bit = 0; bit < 12; bit++) if (strip[bit * 4] > 128) gray += 1 << bit;
          let ticks = 0;
          for (; gray; gray >>= 1) ticks ^= gray;
          const cycle = 409600;
          ages[name] = (Date.now() % cycle - ticks * 100 + cycle) % cycle;
          ahead[name] = 0;
          for (let i = 0; i < video.buffered.length; i++) {
            if (video.buffered.start(i) <= video.currentTime && video.currentTime <= video.buffered.end(i)) {
              ahead[name] = Math.round((video.buffered.end(i) - video.currentTime) * 1000);
            }
          }
        }
        return {ages, ahead};
      })()
    """)
    return stamps


def media_timings(samples):
    return {key: {name: stats([sample[key][name] for sample in samples]) for name in whep.NAMES}
            for key in ("ages", "ahead")}


def stats(values):
    return [min(values), median(values), max(values)]


def frame_rates(before, after):
    seconds = (after["now"] - before["now"]) / 1000
    return {name: round((after["feeds"][name]["presented"] - before["feeds"][name]["presented"])
                        / seconds, 2) for name in whep.NAMES}


def start_sources(fixture):
    for name in whep.NAMES:
        fixture.start_publisher(name)
    fixture.wait_for(lambda: all(fixture.publisher_count(name) for name in whep.NAMES), "both publishers")


class SocketClassificationTests(unittest.TestCase):
    def test_socket_audit_redacts_addresses_and_distinguishes_bound_udp_from_tcp(self):
        example = """
        TCP 127.0.0.1:123 [::1]:45 ESTABLISHED 1
        UDP 0.0.0.0:55 *:* 2
        TCP [::]:8080 [::]:0 LISTENING 3
        TCP 192.0.2.17:456 203.0.113.2:443 ESTABLISHED 3
        UDP 127.0.0.1:75 *:* 4
        """
        rows = parse_sockets(example, {1: "browser", 2: "network", 3: "relay"})
        self.assertEqual([(row["role"], row["local"], row["remote"]) for row in nonlocal_bound(rows)],
                         [("network", "wildcard", "unreported"), ("relay", "wildcard", "wildcard")])
        self.assertNotIn("203.0.113", json.dumps(rows))

    def test_hls_configuration_disables_unneeded_listeners(self):
        settings = hls_config(10000, 10001, "http://127.0.0.1:10002").splitlines()
        for line in ("rtspAddress: 127.0.0.1:10000", "hlsAddress: 127.0.0.1:10001", "hls: yes",
                     "hlsVariant: lowLatency", "hlsSegmentDuration: 1s", "hlsPartDuration: 200ms",
                     "rtspTransports: [tcp]", "webrtc: no", "rtmp: no", "srt: no", "moq: no", "api: no"):
            self.assertIn(line, settings)


@unittest.skipUnless(ENABLED, "opt-in Windows transport comparison: LAVN_RUN_COMPARE=1 and browser/media tools")
class NetworkBaselineTests(unittest.TestCase):
    def test_network_baselines(self):
        with whep.live_fixture() as fixture:
            browser = whep.Browser(fixture)
            note_audit("blank/start", browser, relay=fixture.server.pid)
            sleep(2)
            note_audit("blank/idle", browser, relay=fixture.server.pid)
        with whep.live_fixture() as fixture:
            fixture.viewer.assets["/control"] = ("text/html", b"<!doctype html><title>Static loopback control</title>")
            browser = whep.Browser(fixture)
            browser.command("Page.navigate", url=fixture.viewer_origin + "/control")
            fixture.wait_for(lambda: browser.evaluate("document.title === 'Static loopback control'"), "static page")
            note_audit("static/start", browser, relay=fixture.server.pid)
            sleep(2)
            note_audit("static/idle", browser, relay=fixture.server.pid)
        with whep.live_fixture() as fixture, historical_control() as (server, route, cookie):
            browser = whep.Browser(fixture)
            name, _, value = cookie.partition("=")
            browser.command("Network.setCookie", name=name, value=value, url=server.origin + "/api/",
                            path="/api/", httpOnly=True, sameSite="Strict")
            browser.command("Page.navigate", url=server.origin + "/")
            fixture.wait_for(lambda: browser.evaluate("document.querySelector('#library')?.hidden === false"),
                             "authorized historical page")
            note_audit("historical/before-player", browser, relay=fixture.server.pid)
            browser.evaluate(
                "(() => {const v = document.createElement('video'); v.muted = v.autoplay = v.loop = true;"
                "v.width = 640; document.body.replaceChildren(v); window.controlFrames = 0;"
                "const frame = () => { window.controlFrames++; v.requestVideoFrameCallback(frame); };"
                f"v.requestVideoFrameCallback(frame); v.src = {json.dumps(route)}; }})()")
            fixture.wait_for(lambda: browser.evaluate("window.controlFrames > 0"), "rendered historical frame")
            note_audit("historical/first-frame", browser, relay=fixture.server.pid)
            sleep(2)
            self.assertGreater(browser.evaluate("window.controlFrames"), 10)
            note_audit("historical/sustained", browser, relay=fixture.server.pid)
            browser.command("Page.navigate", url="about:blank")
            sleep(2)
            note_audit("historical/after-close", browser, relay=fixture.server.pid)
        with whep.live_fixture() as fixture:
            for name in whep.NAMES:
                fixture.start_publisher(name)
            fixture.wait_for(lambda: all(fixture.publisher_count(name) for name in whep.NAMES), "live publishers")
            browser = whep.Browser(fixture)
            note_audit("whep/before-player", browser, relay=fixture.server.pid)
            fixture.open_view(browser)
            fixture.wait_for(lambda: fixture.frames(browser), "rendered WHEP frames")
            note_audit("whep/first-frame", browser, relay=fixture.server.pid)
            sleep(6)
            note_audit("whep/sustained", browser, relay=fixture.server.pid)
            browser.stop_view()
            self.assertEqual(whep.LiveLoopbackTests.require_sessions_closed(fixture), 2)
            self.assertEqual(whep.verify_negotiated_routes(fixture), 2)
            note_audit("whep/after-close", browser, relay=fixture.server.pid)
            sleep(3)
            note_audit("whep/idle-after-close", browser, relay=fixture.server.pid)

    def test_whep_marked_source_freshness_control(self):
        with fixture_for(MarkedWhepFixture) as fixture:
            start_sources(fixture)
            browser = whep.Browser(fixture)
            fixture.open_view(browser)
            fixture.wait_for(lambda: fixture.frames(browser), "marked WHEP frames")
            measurements = []
            for _ in range(6):
                sleep(1.5)
                measurements.append(source_ages(browser))
            print(json.dumps({"whep_media_timings_ms": media_timings(measurements), "samples": measurements}),
                  flush=True)
            self.assertTrue(all(age < 30_000 for pair in measurements for age in pair["ages"].values()), measurements)
            browser.stop_view()
            whep.LiveLoopbackTests.require_sessions_closed(fixture)
            self.assertEqual(whep.verify_negotiated_routes(fixture), 2)


@unittest.skipUnless(ENABLED, "opt-in Windows transport comparison: LAVN_RUN_COMPARE=1 and browser/media tools")
class HLSComparisonTests(unittest.TestCase):
    def __init__(self, methodName="runTest"):
        super().__init__(methodName)
        self.shared_checks = whep.LiveLoopbackTests()

    def trial_result(self, fixture, browser, label, trial, *, published_at=None):
        first = fixture.wait_for(lambda: fixture.frames(browser), f"both {label} HLS frames", 15)
        timing = self.shared_checks.frame_timing(first)
        sleep(1.5)
        rates = frame_rates(first, browser.sample())
        result = {"hls_trial": label, "sample": trial, **timing, "rendered_dimensions": [1920, 1080],
                  "presented_fps_sample": rates}
        if published_at is not None:
            result.update(relay_ready_ms=fixture.relay_ms,
                          viewer_to_publish_launch_ms=round(published_at - first["timeOrigin"]))
        print(json.dumps(result), flush=True)
        return result

    def close_players(self, browser):
        self.assertTrue(browser.evaluate("window.liveTrial.stop().then(() => window.liveTrial.runtime().players === 0)"))
        browser.stop_view()

    def audit_hls(self, phase, fixture, browser):
        rows = note_audit(f"hls/{phase}", browser, relay=fixture.server.pid, recorders=fixture.service.pid,
                          **{f"{name}-source": child.pid for name, child in fixture.publishers.items()})
        listeners = {row["role"]: row["count"] for row in rows
                     if row["state"] == "LISTENING" and row["local"] == "loopback"}
        self.assertEqual(listeners, {"chromium-root": 1, "relay": 2, "viewer-host": 1})
        self.assertFalse(nonlocal_bound(rows), "strict HLS socket audit failed")
        self.assertFalse(any(row["transport"] == "UDP" and not row["role"].startswith("chromium-")
                             for row in rows))
        self.assertFalse(any(row["state"] == "ESTABLISHED" and
                             (row["local"] != "loopback" or row["remote"] != "loopback") for row in rows))

    def test_three_cold_starts_and_runtime_capabilities(self):
        results = []
        for trial in range(1, 4):
            with fixture_for(HLSFixture) as fixture:
                browser = whep.Browser(fixture)
                fixture.open_view(browser)
                fixture.wait_for(browser.sample, "HLS viewer ready before publishers")
                runtime = browser.evaluate("window.liveTrial.runtime()")
                self.assertTrue(runtime["supported"], "Chromium could not use bundled hls.js through MSE")
                self.assertTrue(runtime["version"])
                self.assertFalse(any(fixture.publisher_count(name) for name in whep.NAMES))
                started = whep.epoch_ms()
                for name in whep.NAMES:
                    fixture.start_publisher(name)
                online = {}

                def all_online():
                    for name in whep.NAMES:
                        if name not in online and fixture.publisher_count(name):
                            online[name] = round(whep.epoch_ms() - started)
                    return len(online) == 2

                fixture.wait_for(all_online, "cold HLS source announcements")
                results.append(self.trial_result(fixture, browser, "cold", trial, published_at=started))
                print(json.dumps({"hls_cold_sample": trial, "publisher_online_ms": online,
                                  "runtime": runtime, "playlist": fixture.check_playlist()}), flush=True)
                self.close_players(browser)
        print(json.dumps({"hls_cold_min_median_max_ms": {
            key: stats([result[key] for result in results]) for key in (*whep.NAMES, "both")}}), flush=True)

    def test_ten_warm_sustained_recording_socket_boundary_and_recovery(self):
        with fixture_for(HLSFixture) as fixture:
            start_sources(fixture)
            fixture.start_recorders()
            fixture.wait_for(lambda: fixture.log(fixture.service_log).count("fixture SQLite registration") >= 2,
                             "initial indexed recordings")
            catalog = RecordingCatalog(fixture.archive, camera_ids=whep.NAMES)
            fixture.wait_for(lambda: all((fixture.inventory(catalog) or {}).get(name) for name in whep.NAMES),
                             "both inventories")
            browser = whep.Browser(fixture)
            workers = {"relay": fixture.server.pid, "recorders": fixture.service.pid}
            resources = {**workers, "browser": browser.chrome.pid,
                         **{f"{name}-source": fixture.publishers[name].pid for name in whep.NAMES}}
            self.audit_hls("before-player", fixture, browser)
            baseline_before = fixture.wait_for(lambda: fixture.inventory(catalog), "recording-only inventory")
            launch_counts = fixture.launches()
            baseline_resources = whep.process_sample(resources)
            started = monotonic()
            sleep(60)
            recording_resources = whep.process_sample(resources)
            recording_end = monotonic()
            baseline_after = fixture.wait_for(lambda: fixture.inventory(catalog), "recording-only window end")
            baseline = self.shared_checks.assert_interval(baseline_before, baseline_after)
            whep.report_resources("HLS study recording only", baseline_resources, recording_resources, recording_end - started)
            trials = []
            for trial in range(1, 11):
                fixture.open_view(browser)
                trials.append(self.trial_result(fixture, browser, "warm", trial))
                if trial == 1:
                    self.audit_hls("first-frame", fixture, browser)
                self.close_players(browser)
            print(json.dumps({"hls_warm_min_median_max_ms": {
                key: stats([value[key] for value in trials]) for key in (*whep.NAMES, "both")}}), flush=True)
            after_repeats = whep.process_sample(resources)
            whep.report_resources("HLS study after ten connections", recording_resources, after_repeats,
                                  monotonic() - recording_end)
            self.assertEqual(fixture.launches(), launch_counts)

            fixture.open_view(browser)
            fixture.wait_for(lambda: fixture.frames(browser), "sustained HLS viewer")
            active_before = fixture.wait_for(lambda: fixture.inventory(catalog), "HLS interval start")
            active_resources = whep.process_sample(resources)
            start_view = browser.sample()
            started = monotonic()
            ages = []
            sampled_boundaries = False
            while monotonic() - started < 60:
                sample = browser.sample()
                self.assertTrue(all(sample["now"] - state["last"] < 2000 and state["retries"] == 0
                                    for state in sample["feeds"].values()))
                if len(ages) <= (monotonic() - started) / 6:
                    ages.append(source_ages(browser))
                if not sampled_boundaries and monotonic() - started > 25:
                    self.audit_hls("sustained", fixture, browser)
                    sampled_boundaries = True
                sleep(0.30)
            end_view = browser.sample()
            elapsed = monotonic() - started
            active_after = fixture.wait_for(lambda: fixture.inventory(catalog), "HLS interval end")
            active = self.shared_checks.assert_interval(active_before, active_after)
            after_resources = whep.process_sample(resources)
            whep.report_resources("HLS study simultaneous recording and viewing", active_resources, after_resources,
                                  monotonic() - started)
            rates = frame_rates(start_view, end_view)
            print(json.dumps({"hls_recording_only": baseline, "hls_recording_and_viewing": active,
                              "hls_presented_fps": rates, "sustained_s": round(elapsed, 2),
                              "hls_media_timings_ms": media_timings(ages), "media_samples": ages}), flush=True)
            self.assertTrue(all(age < 30_000 for pair in ages for age in pair["ages"].values()), ages)
            self.assertTrue(all(abs(active[name] - baseline[name]) <= 2 for name in whep.NAMES))
            self.assertEqual(fixture.launches(), launch_counts)
            self.assertTrue(all(18 <= rate <= 22 for rate in rates.values()))
            requests = browser.evaluate("""
                (() => {
                  const urls = performance.getEntriesByType('resource').map(r => new URL(r.name));
                  return { local: urls.every(url => url.hostname === '127.0.0.1'),
                    blockingReloads: urls.filter(url => url.searchParams.has('_HLS_part')).length,
                    parts: urls.filter(url => /part.*\\.mp4$/.test(url.pathname)).length };
                })()
            """)
            print(json.dumps({"hls_browser_requests": requests}), flush=True)
            self.assertTrue(requests["local"])
            self.assertGreater(requests["blockingReloads"], 0)
            self.assertGreater(requests["parts"], 0)
            fixture.check_playlist()

            token = token_urlsafe(32)
            with historical.running_server(catalog, DevelopmentGrant(frozenset(whep.NAMES)), token) as playback:
                auth = historical.sign_in(playback, token)
                identity = next(iter(active_after[whep.NAMES[0]]))
                with playback.media.open_recording(identity, playback._context):
                    status, _, body = historical.request(playback, "GET", historical.media_path(identity),
                                                         auth | {"Range": "bytes=0-7"})
                    self.assertEqual((status, body[4:8]), (206, b"ftyp"))

            def no_pinned_sqlite_reader():
                with closing(sqlite3.connect(fixture.archive / ".index" / "recordings.sqlite3", timeout=0)) as connection:
                    try:
                        connection.execute("BEGIN EXCLUSIVE")
                    except sqlite3.OperationalError:
                        return False
                return True

            fixture.wait_for(no_pinned_sqlite_reader, "brief exclusive SQLite lock under live playback")
            for name in whep.NAMES:
                self.shared_checks.recovery(fixture, browser, catalog, name)

            destroyed = fixture.log("mediamtx.log").count("not used anymore")
            self.close_players(browser)
            self.audit_hls("after-close", fixture, browser)
            fixture.wait_for(lambda: fixture.log("mediamtx.log").count("not used anymore") >= destroyed + 2,
                             "both idle HLS muxers closed", 18)
            self.assertEqual(fixture.publisher_count(whep.NAMES[0]), 2)
            self.assertEqual(fixture.publisher_count(whep.NAMES[1]), 2)
            fixture.stop_service(signal.SIGTERM)
            children = [fixture.server, fixture.service, browser.chrome, browser.bridge, *fixture.publishers.values()]
            fixture_ports = (fixture.rtsp_port, fixture.hls_port, fixture.viewer.server_port, browser.port)
        self.assertTrue(all(child.poll() is not None for child in children))
        self.assertTrue(all(not whep.LiveFixture.tcp_ready(port) for port in fixture_ports))
        self.assertFalse(fixture.root.exists())
        print(json.dumps({"closed_hls_muxers": 2, "confirmed_exited_root_processes": len(children),
                          "confirmed_closed_listener_ports": len(fixture_ports)}), flush=True)
        self.assertTrue(all(trial["both"] <= 5000 for trial in trials), "an HLS warm startup exceeded five seconds")
