"""Opt-in Windows MediaMTX/WHEP feasibility test using only synthetic sources."""

from contextlib import contextmanager
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
from queue import Empty, Queue
from secrets import token_urlsafe
import shutil
import signal
import socket
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic, sleep, time
import unittest

import test_recording_faults as faults
from recording_catalog import CatalogBusy, PageRequest, RecordingCatalog
from recording_http import DevelopmentGrant
from recording_index import ValidationState
from test_recording_http import media_path, request, running_server, sign_in


ASSETS = Path(__file__).resolve().parents[1] / "experiments" / "live_loopback"
NAMES = ("camera-1", "camera-2")
ORIGINAL = dict(zip(NAMES, ("red", "blue")))
RESTORED = dict(zip(NAMES, ("green", "yellow")))
BROWSER = os.environ.get("LAVN_TEST_BROWSER")
NODE = shutil.which("node")
POWERSHELL = shutil.which("powershell")


def epoch_ms():
    return time() * 1000


def tcp_ports(count):
    sockets = [socket.socket() for _ in range(count)]
    try:
        for listener in sockets:
            listener.bind((faults.LOOPBACK, 0))
        return [listener.getsockname()[1] for listener in sockets]
    finally:
        for listener in sockets:
            listener.close()


def relay_config(rtsp, whep, ice, viewer_origin):
    return (
        f"rtspAddress: 127.0.0.1:{rtsp}\nrtspTransports: [tcp]\n"
        "rtspEncryption: 'no'\nrtmp: no\nhls: no\nsrt: no\nmoq: no\n"
        "ui: no\napi: no\nmetrics: no\npprof: no\nplayback: no\n"
        f"webrtc: yes\nwebrtcAddress: 127.0.0.1:{whep}\n"
        "webrtcLocalUDPAddress: ''\n"
        f"webrtcLocalTCPAddress: 127.0.0.1:{ice}\n"
        f'webrtcAllowOrigins: ["{viewer_origin}"]\n'
        "webrtcIPsFromInterfaces: no\nwebrtcAdditionalHosts: [127.0.0.1]\nwebrtcICEServers2: []\n"
        "webrtcHandshakeTimeout: 3s\nwebrtcTrackGatherTimeout: 2s\n"
        "authInternalUsers:\n  - user: any\n    ips: [127.0.0.1]\n    permissions:\n"
        "      - action: publish\n        path: camera-1\n      - action: publish\n        path: camera-2\n"
        "      - action: read\n        path: camera-1\n      - action: read\n        path: camera-2\n"
        "paths:\n  camera-1:\n  camera-2:\n"
    )


class ViewerHandler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        if self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}":
            self.send_error(403)
            return
        asset = self.server.assets.get(self.path)
        if asset is None:
            self.send_error(404)
            return
        content_type, body = asset
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy",
                         f"default-src 'none'; script-src 'self'; style-src 'unsafe-inline'; "
                         f"connect-src {self.server.whep_origin}; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(body)


class Browser:
    def __init__(self, fixture):
        profile = fixture.root / "browser-profile"
        preferences = profile / "Default" / "Preferences"
        preferences.parent.mkdir(parents=True)
        preferences.write_text('{"webrtc":{"ip_handling_policy":"disable_non_proxied_udp"}}', encoding="ascii")
        self.chrome = fixture.spawn(
            [BROWSER, "--headless=new", "--remote-debugging-port=0", f"--user-data-dir={profile}",
             "--no-first-run", "--disable-background-networking", "--disable-component-update", "--disable-sync",
             "--disable-background-timer-throttling", "--disable-backgrounding-occluded-windows",
             "--no-proxy-server", "--allow-loopback-in-peer-connection",
             "--webrtc-ip-handling-policy=disable_non_proxied_udp", "--disable-quic",
             "--disable-features=MediaRouter,DialMediaRouteProvider,WebRtcHideLocalIpsWithMdns",
             "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
             "--window-size=1280,850", "about:blank"],
            "browser.log",
        )
        port_file = profile / "DevToolsActivePort"
        self.port = int(fixture.wait_for(lambda: port_file.read_text(encoding="ascii").splitlines()[0]
                                        if port_file.is_file() else None, "DevTools port", 10))
        self.bridge = subprocess.Popen([NODE, str(ASSETS / "devtools.mjs"), str(self.port)],
                                       stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                       text=True, encoding="utf-8")
        self.messages = Queue()
        self.reader = Thread(target=self._drain, daemon=True)
        self.reader.start()
        fixture.addCleanup(self.close)
        if self._receive() != {"ready": True}:
            raise AssertionError("local DevTools bridge did not start")

    def _drain(self):
        for line in self.bridge.stdout:
            self.messages.put(json.loads(line))

    def _receive(self):
        try:
            return self.messages.get(timeout=8)
        except Empty:
            raise AssertionError("local DevTools bridge did not answer") from None

    def command(self, method, **params):
        self.bridge.stdin.write(json.dumps({"method": method, "params": params}) + "\n")
        self.bridge.stdin.flush()
        response = self._receive()
        if "error" in response:
            raise AssertionError(f"DevTools command {method} failed")
        return response["result"]

    def evaluate(self, expression):
        try:
            result = self.command("Runtime.evaluate", expression=expression, awaitPromise=True, returnByValue=True)
        except AssertionError:
            # A document replacement may invalidate the context between polls.
            if expression == "window.liveTrial?.sample()":
                return None
            raise
        if "exceptionDetails" in result:
            raise AssertionError("viewer script failed")
        return result["result"].get("value")

    def sample(self):
        return self.evaluate("window.liveTrial?.sample()")

    def stop_view(self):
        self.evaluate("window.liveTrial?.stop().then(() => true)")
        self.command("Page.navigate", url="about:blank")
        # Wait for the old JavaScript realm to disappear before the next trial.
        end = monotonic() + 4
        while self.sample() is not None:
            if monotonic() >= end:
                raise AssertionError("previous viewer document remained active")
            sleep(0.04)

    def close(self):
        if self.bridge.poll() is None:
            try:
                self.bridge.stdin.write('{"method":"Browser.close","params":{}}\n')
                self.bridge.stdin.flush()
            except OSError:
                pass
        self.bridge.stdin.close()
        try:
            self.bridge.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.bridge.kill()
            self.bridge.wait(timeout=5)
        self.reader.join(timeout=5)
        self.bridge.stdout.close()
        try:
            self.chrome.wait(timeout=4)
        except subprocess.TimeoutExpired:
            self.chrome.kill()
            self.chrome.wait(timeout=5)


class LiveFixture:
    """Use the existing disposable process and archive helpers, without its setup."""

    spawn = faults.RecordingFaultTests.spawn
    reap = staticmethod(faults.RecordingFaultTests.reap)
    log = faults.RecordingFaultTests.log
    listener_ready = faults.RecordingFaultTests.listener_ready
    launches = faults.RecordingFaultTests.launches
    send = faults.RecordingFaultTests.send
    stop_service = faults.RecordingFaultTests.stop_service
    assert_playable = faults.RecordingFaultTests.assert_playable

    def __init__(self):
        helper = unittest.TestCase()
        self.addCleanup = helper.addCleanup
        self.doCleanups = helper.doCleanups
        self.fail = helper.fail
        self.assertEqual = helper.assertEqual
        self.assertIn = helper.assertIn

    def setUp(self):
        self.temporaries = TemporaryDirectory(prefix="lavn-whep-")
        self.addCleanup(self.temporaries.cleanup)
        self.root = Path(self.temporaries.name).resolve()
        self.archive = self.root / "archive"
        self.archive.mkdir()
        self.publishers = {}
        self.rtsp_port, self.whep_port, self.ice_port = tcp_ports(3)
        self.viewer = ThreadingHTTPServer((faults.LOOPBACK, 0), ViewerHandler)
        self.viewer_origin = f"http://127.0.0.1:{self.viewer.server_port}"
        self.viewer.whep_origin = f"http://127.0.0.1:{self.whep_port}"
        self.viewer.assets = {
            "/": ("text/html", (ASSETS / "index.html").read_bytes()),
            "/viewer.js": ("text/javascript", (ASSETS / "viewer.js").read_bytes()),
            "/config.js": ("text/javascript",
                           f"window.experimentOrigin = {json.dumps(self.viewer.whep_origin)};".encode("ascii")),
        }
        self.viewer_thread = Thread(target=self.viewer.serve_forever, kwargs={"poll_interval": 0.05})
        self.viewer_thread.start()
        self.addCleanup(self.close_viewer)
        config = self.root / "mediamtx.yml"
        config.write_text(relay_config(self.rtsp_port, self.whep_port, self.ice_port, self.viewer_origin), encoding="ascii")
        started = monotonic()
        self.server = self.spawn([faults.MEDIAMTX, str(config)], "mediamtx.log")
        self.wait_for(lambda: self.listener_ready() and self.tcp_ready(self.whep_port), "WHEP and RTSP listeners", 8)
        self.relay_ms = round((monotonic() - started) * 1000)

    def close_viewer(self):
        self.viewer.shutdown()
        self.viewer_thread.join()
        self.viewer.server_close()

    @staticmethod
    def tcp_ready(port):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                return True
        except OSError:
            return False

    def wait_for(self, condition, description, timeout=12):
        deadline = monotonic() + timeout
        while monotonic() < deadline:
            result = condition()
            if result:
                return result
            sleep(0.05)
        logs = "\n".join(f"{path.name}: {self.log(path.name)[-6000:]}"
                         for path in sorted(self.root.glob("*.log")))
        self.fail(f"Timed out waiting for {description}.\n{logs.replace(str(self.root), '<fixture>')}")

    def start_publisher(self, name, restored=False):
        color = (RESTORED if restored else ORIGINAL)[name]
        if color == "green":
            color = "lime"
        self.publishers[name] = self.spawn(
            [faults.FFMPEG, "-nostdin", "-v", "error", "-re", "-f", "lavfi", "-i",
             "testsrc2=size=1920x1080:rate=20", "-vf", f"drawbox=x=0:y=0:w=160:h=160:color={color}:t=fill",
             "-an", "-c:v", "libx264", "-threads", "2", "-preset", "ultrafast", "-tune", "zerolatency",
             "-profile:v", "baseline", "-pix_fmt", "yuv420p", "-bf", "0", "-g", "20", "-keyint_min", "20",
             "-sc_threshold", "0", "-b:v", "2M", "-maxrate", "2M", "-bufsize", "2M",
             "-f", "rtsp", "-rtsp_transport", "tcp", f"rtsp://127.0.0.1:{self.rtsp_port}/{name}"],
            f"{name}-publisher-{'restored' if restored else 'initial'}.log",
        )

    def start_recorders(self):
        self.service_log = "recorders.log"
        self.service = self.spawn(
            [sys.executable, "-B", faults.__file__, "record", str(self.archive),
             str(self.rtsp_port), str(self.rtsp_port), "500000000", "1"], self.service_log, control=True,
        )

    def publisher_count(self, name):
        return self.log("mediamtx.log").count(f"is publishing to path '{name}'")

    def open_view(self, browser):
        browser.command("Page.navigate", url=self.viewer_origin + "/")

    def frames(self, browser):
        sample = browser.sample()
        if sample and all(state["frames"] for state in sample["feeds"].values()):
            return sample
        return None

    def inventory(self, catalog):
        try:
            return {name: {entry.identity: entry for entry in
                           catalog.list_recordings(name, page=PageRequest(200)).items} for name in NAMES}
        except CatalogBusy:
            return None


@contextmanager
def live_fixture():
    temporary = LiveFixture()
    try:
        temporary.setUp()
        yield temporary
    finally:
        temporary.doCleanups()


def process_sample(roots):
    assignments = ";".join(f"'{name}'={pid}" for name, pid in roots.items())
    script = r"""
$parents = Get-CimInstance Win32_Process -Property ProcessId,ParentProcessId
$observed = foreach ($entry in $roots.GetEnumerator()) {
    $ids = @([int]$entry.Value)
    do {
        $children = @($parents | Where-Object {
            $ids -contains $_.ParentProcessId -and $ids -notcontains $_.ProcessId
        } | ForEach-Object { [int]$_.ProcessId })
        $ids += $children
    } while ($children.Count -gt 0)
    foreach ($process in (Get-Process -Id $ids -ErrorAction SilentlyContinue)) {
        [pscustomobject]@{role=$entry.Key; pid=$process.Id; cpu=$process.CPU;
                          working_mib=[math]::Round($process.WorkingSet64 / 1MB, 2); handles=$process.HandleCount}
    }
}
@($observed) | ConvertTo-Json -Compress
"""
    result = subprocess.run([POWERSHELL, "-NoProfile", "-NonInteractive", "-Command",
                             "$roots=@{" + assignments + "}\n" + script],
                            capture_output=True, text=True, check=True, timeout=12)
    rows = json.loads(result.stdout)
    return rows if isinstance(rows, list) else [rows]


def local_listeners(rows, fixture, browser):
    roles = {row["pid"]: row["role"] for row in rows} | {os.getpid(): "viewer"}
    result = subprocess.run(["netstat", "-ano"], capture_output=True, text=True, check=True, timeout=10)
    listeners = []
    browser_nonloopback_udp = []
    for line in result.stdout.splitlines():
        fields = line.split()
        if len(fields) < 4 or not fields[-1].isdigit() or int(fields[-1]) not in roles:
            continue
        if fields[0] == "UDP" or fields[0] == "TCP" and fields[-2] == "LISTENING":
            host, port = fields[1].rsplit(":", 1)
            pid = int(fields[-1])
            if fields[0] == "UDP" and roles[pid] == "browser":
                if host not in ("127.0.0.1", "[::1]"):
                    browser_nonloopback_udp.append(int(port))
                continue
            if host not in ("127.0.0.1", "[::1]"):
                raise AssertionError(f"fixture process used a non-loopback {fields[0]} listener")
            listeners.append((fields[0], int(port), pid))
    expected = {("TCP", port, fixture.server.pid) for port in (fixture.rtsp_port, fixture.whep_port, fixture.ice_port)}
    expected |= {("TCP", fixture.viewer.server_port, os.getpid()), ("TCP", browser.port, browser.chrome.pid)}
    if not expected <= set(listeners) or any(mode == "UDP" for mode, _, _ in listeners):
        raise AssertionError("fixture listener ownership or transport differed from configuration")
    return listeners, browser_nonloopback_udp


def verify_negotiated_routes(fixture):
    lines = [line for line in fixture.log("mediamtx.log").splitlines()
             if "peer connection established, local candidate:" in line]
    if len(lines) < 2 or any(
        "local candidate: host/tcp/127.0.0.1/" not in line
        or "/tcp/127.0.0.1/" not in line.partition("remote candidate:")[2]
        for line in lines
    ):
        raise AssertionError("WHEP did not use exclusively loopback TCP candidate pairs")
    return len(lines)


def report_resources(label, start, end, seconds):
    previous = {(row["role"], row["pid"]): row["cpu"] for row in start}
    roles = {}
    processes = []
    for row in end:
        role = roles.setdefault(row["role"], {"processes": 0, "working_mib": 0, "handles": 0, "core_pct": 0})
        role["processes"] += 1
        role["working_mib"] += row["working_mib"]
        role["handles"] += row["handles"]
        earlier = previous.get((row["role"], row["pid"]))
        utilization = None if earlier is None or row["cpu"] is None else 100 * (row["cpu"] - earlier) / seconds
        if utilization is not None:
            role["core_pct"] += utilization
        processes.append({**row, "core_pct": None if utilization is None else round(utilization, 1)})
    for role in roles.values():
        role["working_mib"] = round(role["working_mib"], 1)
        role["core_pct"] = round(role["core_pct"], 1)
    total = {key: round(sum(role[key] for role in roles.values()), 1) for key in next(iter(roles.values()))}
    print(json.dumps({"resources": label, "seconds": round(seconds, 2), "roles": roles, "total": total,
                      "processes": processes}), flush=True)


class LoopbackConfigurationTests(unittest.TestCase):
    def test_explicit_loopback_listeners_and_no_stun_or_auxiliary_services(self):
        config = relay_config(10001, 10002, 10003, "http://127.0.0.1:10004").splitlines()
        for line in (
            "rtspAddress: 127.0.0.1:10001", "rtspTransports: [tcp]",
            "webrtcAddress: 127.0.0.1:10002", "webrtcLocalTCPAddress: 127.0.0.1:10003",
            "webrtcLocalUDPAddress: ''", "webrtcIPsFromInterfaces: no",
            'webrtcAllowOrigins: ["http://127.0.0.1:10004"]', "webrtcICEServers2: []",
        ):
            self.assertIn(line, config)
        for service in ("ui", "api", "metrics", "pprof", "playback", "hls", "rtmp", "srt", "moq"):
            self.assertIn(f"{service}: no", config)


@unittest.skipUnless(
    os.environ.get("LAVN_RUN_LIVE") == "1" and os.name == "nt" and BROWSER and NODE and POWERSHELL
    and faults.FFMPEG and faults.FFPROBE and faults.MEDIAMTX,
    "opt-in Windows experiment: set LAVN_RUN_LIVE=1 and LAVN_TEST_BROWSER, with Node, FFmpeg, FFprobe and MediaMTX on PATH",
)
class LiveLoopbackTests(unittest.TestCase):
    def frame_timing(self, sample):
        timing = {}
        for name, state in sample["feeds"].items():
            self.assertEqual((state["width"], state["height"], state["marker"]), (1920, 1080, ORIGINAL[name]))
            timing[name] = round(state["first"])
        timing["both"] = max(timing.values())
        return timing

    def test_cold_start_three_independent_relays_and_publishers(self):
        results = []
        for trial in range(1, 4):
            with live_fixture() as fixture:
                browser = Browser(fixture)
                fixture.open_view(browser)
                fixture.wait_for(browser.sample, "viewer initialized with no publishers")
                self.assertTrue(all(not fixture.publisher_count(name) for name in NAMES))
                started = epoch_ms()
                for name in NAMES:
                    fixture.start_publisher(name)
                online = {}

                def all_online():
                    for name in NAMES:
                        if name not in online and fixture.publisher_count(name):
                            online[name] = round(epoch_ms() - started)
                    return len(online) == 2

                fixture.wait_for(all_online, "both cold sources announced")
                sample = fixture.wait_for(lambda: fixture.frames(browser), "both cold feeds rendered", 15)
                timing = self.frame_timing(sample)
                result = {"cold_trial": trial, "relay_ready_ms": fixture.relay_ms, "publisher_online_ms": online,
                          "viewer_to_frame_ms": timing, "viewer_to_publish_launch_ms": round(started - sample["timeOrigin"])}
                results.append(result)
                print(json.dumps(result), flush=True)
                browser.stop_view()
                self.require_sessions_closed(fixture)
                verify_negotiated_routes(fixture)
        self.assertEqual(len(results), 3)

    def test_strict_browser_udp_listener_boundary(self):
        with live_fixture() as fixture:
            for name in NAMES:
                fixture.start_publisher(name)
            browser = Browser(fixture)
            fixture.open_view(browser)
            fixture.wait_for(lambda: fixture.frames(browser), "frames for browser socket audit")
            rows = process_sample({"relay": fixture.server.pid, "browser": browser.chrome.pid})
            listeners, browser_udp = local_listeners(rows, fixture, browser)
            self.assertEqual(verify_negotiated_routes(fixture), 2)
            print(json.dumps({"verified_loopback_listeners": listeners, "browser_nonloopback_udp": len(browser_udp)}),
                  flush=True)
            browser.stop_view()
            self.require_sessions_closed(fixture)
            self.assertFalse(browser_udp, "Chromium opened auxiliary UDP sockets outside loopback")

    @staticmethod
    def require_sessions_closed(fixture):
        import re

        def closed():
            log = fixture.log("mediamtx.log")
            created = re.findall(r"\[WebRTC\] \[session ([\da-f]+)\] created", log)
            stopped = re.findall(r"\[WebRTC\] \[session ([\da-f]+)\] closed:", log)
            return len(created) if created and set(created) <= set(stopped) else None

        return fixture.wait_for(closed, "all negotiated WHEP sessions closed", 6)

    def assert_interval(self, before, after):
        counts = {}
        for name in NAMES:
            added = after[name].keys() - before[name].keys()
            self.assertGreaterEqual(len(added), 27)
            self.assertTrue(all(after[name][identity].validation is ValidationState.VALID for identity in added))
            counts[name] = len(added)
        return counts

    def recovery(self, fixture, browser, catalog, affected, *, audit_outage=None):
        peer, = set(NAMES) - {affected}

        def pre_outage_inventory():
            current = fixture.inventory(catalog)
            return current if current and all(current.values()) else None

        previous = fixture.wait_for(pre_outage_inventory, "both pre-outage inventories")
        old_sessions = {identity.session_id for identity in previous[affected]}
        original = browser.sample()
        interrupted = epoch_ms()
        source = fixture.publishers[affected]
        source.kill()
        source.wait(timeout=5)
        peer_launches = fixture.launches()[peer]
        peer_frames = original["feeds"][peer]["frames"]
        largest_peer_age = 0

        def observe():
            nonlocal largest_peer_age
            sample = browser.sample()
            unaffected = sample["feeds"][peer]
            largest_peer_age = max(largest_peer_age, sample["now"] - unaffected["last"])
            self.assertLess(largest_peer_age, 1500, "unaffected live feed stopped rendering")
            return sample

        def detect():
            sample = observe()
            return next((round(sample["timeOrigin"] + event["at"] - interrupted)
                         for event in sample["feeds"][affected]["transitions"]
                         if event["event"] == "Reconnecting"
                         and sample["timeOrigin"] + event["at"] >= interrupted), None)

        detection = fixture.wait_for(detect, "browser noticed the affected source outage", 6)
        if audit_outage is not None:
            audit_outage()
        held_at = monotonic()
        while monotonic() - held_at < 2:
            observe()
            sleep(0.10)
        restored = epoch_ms()
        fixture.start_publisher(affected, restored=True)
        fixture.wait_for(lambda: fixture.publisher_count(affected) == 2, "restored source announcement", 12)
        announced = round(epoch_ms() - restored)

        def recovered():
            sample = observe()
            for event in sample["feeds"][affected]["transitions"]:
                if event["event"] == RESTORED[affected]:
                    return round(sample["timeOrigin"] + event["at"] - restored), sample
            return None

        recovery_ms, final = fixture.wait_for(recovered, "first new source marker rendered", 30)
        self.assertGreaterEqual(recovery_ms, 0)
        self.assertLessEqual(recovery_ms, 30_000)
        self.assertGreater(final["feeds"][peer]["frames"] - peer_frames, 20)
        self.assertEqual(final["feeds"][peer]["retries"], original["feeds"][peer]["retries"])
        def recording_recovered():
            self.assertEqual(observe()["feeds"][peer]["retries"], original["feeds"][peer]["retries"])
            current = fixture.inventory(catalog)
            if not current:
                return False
            new_sessions = Counter(identity.session_id for identity, entry in current[affected].items()
                                   if identity.session_id not in old_sessions
                                   and entry.validation is ValidationState.VALID)
            return max(new_sessions.values(), default=0) >= 2 and bool(current[peer].keys() - previous[peer].keys())

        # Do not start the other outage as soon as WebRTC recovers. The
        # recorder has its own backoff and must be publishing again first.
        fixture.wait_for(recording_recovered, "two checked recordings in the recovered session", 15)
        self.assertEqual(fixture.launches()[peer], peer_launches)
        result = {"recovery": affected, "outage_detection_ms": detection,
                  "source_down_ms": round(restored - interrupted), "source_announcement_ms": announced,
                  "first_new_frame_ms": recovery_ms, "recording_recovered_ms": round(epoch_ms() - restored),
                  "unaffected_frames": final["feeds"][peer]["frames"] - peer_frames,
                  "unaffected_max_sampled_age_ms": round(largest_peer_age)}
        print(json.dumps(result), flush=True)
        return result

    def test_warm_latency_recovery_and_sustained_recorder_isolation(self):
        with live_fixture() as fixture:
            for name in NAMES:
                fixture.start_publisher(name)
            fixture.wait_for(lambda: all(fixture.publisher_count(name) for name in NAMES), "both warm publishers")
            fixture.start_recorders()
            fixture.wait_for(lambda: fixture.log(fixture.service_log).count("fixture SQLite registration") >= 2,
                             "both recorder streams indexed")
            catalog = RecordingCatalog(fixture.archive, camera_ids=NAMES)
            fixture.wait_for(lambda: all((fixture.inventory(catalog) or {}).get(name) for name in NAMES),
                             "initial valid records")
            browser = Browser(fixture)
            roots = {"relay": fixture.server.pid, "recorders": fixture.service.pid, "browser": browser.chrome.pid,
                     **{f"{name}-source": fixture.publishers[name].pid for name in NAMES}}
            launches = fixture.launches()
            base = fixture.wait_for(lambda: fixture.inventory(catalog), "baseline inventory")
            resources_before = process_sample(roots)
            started = monotonic()
            sleep(60)
            resources_after = process_sample(roots)
            baseline_ended = monotonic()
            report_resources("recording only", resources_before, resources_after, baseline_ended - started)
            baseline = self.assert_interval(base, fixture.wait_for(lambda: fixture.inventory(catalog), "baseline end"))

            trials = []
            for trial in range(1, 11):
                fixture.open_view(browser)
                sample = fixture.wait_for(lambda: fixture.frames(browser), "both warm feeds rendered", 8)
                timing = self.frame_timing(sample)
                trials.append(timing)
                print(json.dumps({"warm_trial": trial, **timing}), flush=True)
                browser.stop_view()
            summary = {key: [min(values), median(values), max(values)]
                       for key in (*NAMES, "both") if (values := [item[key] for item in trials])}
            print(json.dumps({"warm_min_median_max_ms": summary}), flush=True)
            sessions_closed = self.require_sessions_closed(fixture)
            idle_after_trials = process_sample(roots)
            report_resources("after ten connections", resources_after, idle_after_trials, monotonic() - baseline_ended)
            self.assertEqual(fixture.launches(), launches)

            fixture.open_view(browser)
            fixture.wait_for(lambda: fixture.frames(browser), "sustained viewer rendered")
            start_resources = process_sample(roots)
            listeners, browser_udp = local_listeners(start_resources, fixture, browser)
            print(json.dumps({"verified_loopback_listeners": listeners, "whep_sessions_closed": sessions_closed,
                              "browser_nonloopback_udp": len(browser_udp)}), flush=True)
            base = fixture.wait_for(lambda: fixture.inventory(catalog), "active inventory start")
            start_view = browser.sample()
            start_resources = process_sample(roots)
            started = monotonic()
            while monotonic() - started < 60:
                sample = browser.sample()
                self.assertTrue(all(sample["now"] - state["last"] < 1500 and state["retries"] == 0
                                    for state in sample["feeds"].values()))
                sleep(0.30)
            end_view = browser.sample()
            viewed_elapsed = monotonic() - started
            end_resources = process_sample(roots)
            report_resources("both feeds with recording", start_resources, end_resources, monotonic() - started)
            current = fixture.wait_for(lambda: fixture.inventory(catalog), "active inventory end")
            active = self.assert_interval(base, current)
            interval_s = (end_view["now"] - start_view["now"]) / 1000
            rates = {metric: {name: round((end_view["feeds"][name][metric] - start_view["feeds"][name][metric])
                                         / interval_s, 2) for name in NAMES}
                     for metric in ("frames", "presented")}
            print(json.dumps({"baseline_recordings": baseline, "viewing_recordings": active,
                              "callbacks_per_s": rates["frames"], "presented_fps": rates["presented"],
                              "sustained_s": round(viewed_elapsed, 2)}), flush=True)
            self.assertTrue(all(abs(active[name] - baseline[name]) <= 2 for name in NAMES))
            self.assertEqual(fixture.launches(), launches)
            for name in NAMES:
                identity = min(current[name], key=lambda item: (item.session_id, item.segment_seq))
                file = fixture.archive / identity.relative_path
                stream = json.loads(subprocess.check_output(
                    [faults.FFPROBE, "-v", "error", "-select_streams", "v:0", "-show_streams", "-of", "json", str(file)],
                    timeout=6))["streams"][0]
                self.assertEqual((stream["codec_name"], stream["width"], stream["height"], stream["avg_frame_rate"],
                                  stream["has_b_frames"]), ("h264", 1920, 1080, "20/1", 0))
                print(json.dumps({"recorded_stream": name, "profile": stream["profile"],
                                  "bitrate": stream.get("bit_rate"), "fps": stream["avg_frame_rate"],
                                  "dimensions": [stream["width"], stream["height"]]}), flush=True)
                fixture.assert_playable([file])
            token = token_urlsafe(32)
            with running_server(catalog, DevelopmentGrant(frozenset(NAMES)), token) as historical:
                auth = sign_in(historical, token)
                for name in NAMES:
                    identity = next(iter(current[name]))
                    with historical.media.open_recording(identity, historical._context):
                        status, _, data = request(historical, "GET", media_path(identity), auth | {"Range": "bytes=0-7"})
                        self.assertEqual((status, data[4:8]), (206, b"ftyp"))
            for name in NAMES:
                self.recovery(fixture, browser, catalog, name)
            browser.stop_view()
            print(json.dumps({"closed_whep_sessions": self.require_sessions_closed(fixture),
                              "negotiated_loopback_tcp_pairs": verify_negotiated_routes(fixture)}), flush=True)
            fixture.stop_service(signal.SIGTERM)
            self.assertTrue(all(item["both"] <= 5000 for item in trials), "a warm startup missed five seconds")
            self.assertTrue(all(18 <= fps <= 22 for fps in rates["presented"].values()), rates)
