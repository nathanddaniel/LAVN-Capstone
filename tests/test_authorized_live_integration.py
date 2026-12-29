"""Opt-in Windows MediaMTX and rendered-browser validation for LA-1 to LA-12."""

from base64 import b64encode
from contextlib import closing
import json
import os
from pathlib import Path
import re
from secrets import token_urlsafe
import signal
import socket
import sqlite3
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request

import test_live_transport_comparison as compare
import test_live_loopback as whep
import test_recording_http as historical
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from experiments.authorized_live.relay import relay_config
from live_hls import LiveHLS
from recording_catalog import RecordingCatalog
from recording_http import DevelopmentGrant


ENABLED = (os.environ.get("LAVN_RUN_AUTHORIZED_LIVE") == "1" and os.name == "nt"
           and whep.BROWSER and whep.NODE and whep.POWERSHELL
           and whep.faults.MEDIAMTX and whep.faults.FFMPEG and whep.faults.FFPROBE)


class AuthorizedFixture(compare.MarkedPublishers, whep.LiveFixture):
    def setUp(self):
        directory = TemporaryDirectory(prefix="lavn-authorized-hls-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.archive = self.root / "archive"
        self.archive.mkdir()
        self.publishers = {}
        self.rtsp_port, self.hls_port = whep.tcp_ports(2)
        self.hls_origin = f"http://127.0.0.1:{self.hls_port}"
        self.publisher_secret, self.recorder_secret, self.hls_secret, self.token = (
            token_urlsafe(32) for _ in range(4))
        config = self.root / "mediamtx.yml"
        config.write_text(relay_config(self.rtsp_port, self.hls_port, whep.NAMES,
                                      publisher=self.publisher_secret, recorder=self.recorder_secret,
                                      hls=self.hls_secret), encoding="ascii")
        self.server = self.spawn([whep.faults.MEDIAMTX, str(config)], "mediamtx.log")
        self.wait_for(lambda: self.listener_ready() and self.tcp_ready(self.hls_port), "both relay listeners")

    def start_recorders(self, *, audit_launches=False):
        self.service_log = "recorders.log"
        self.service = self.spawn(
            [sys.executable, "-B", __file__, "record-audit" if audit_launches else "record",
             str(self.archive), str(self.rtsp_port)],
            self.service_log, control=True,
        )
        # Deliver the fixture credential over the existing private control pipe.
        self.service.stdin.write((self.recorder_secret + "\n").encode("ascii"))
        self.service.stdin.flush()

    def log(self, name):
        value = super().log(name)
        for secret in (self.publisher_secret, self.recorder_secret, self.hls_secret, self.token):
            value = value.replace(secret, "<fixture-credential>")
        return value

    def publisher_url(self, name):
        return f"rtsp://fixture-publisher:{self.publisher_secret}@127.0.0.1:{self.rtsp_port}/{name}"

    def delivery(self, catalog, cameras):
        return historical.running_server(catalog, DevelopmentGrant(frozenset(cameras)), self.token,
                                         live=LiveHLS(self.hls_port, "fixture-hls", self.hls_secret, whep.NAMES))

    def direct_hls(self, path, *, auth=False):
        credential = b64encode(f"fixture-hls:{self.hls_secret}".encode()).decode()
        headers = {"Authorization": f"Basic {credential}"} if auth else {}
        try:
            with compare.local_opener().open(Request(self.hls_origin + path, headers=headers), timeout=8) as response:
                return response.status, response.read(4 * 1024 * 1024 + 1)
        except HTTPError as error:
            error.close()
            return error.code, b""

    def open_view(self, browser):
        browser.command("Page.navigate", url=self.viewer_origin + "/live")

    def sign_in(self, browser):
        self.wait_for(lambda: browser.evaluate(
            "document.querySelector('#live-sign-in')?.hidden === false"), "browser sign-in form")
        started = monotonic()
        browser.evaluate(f"""
            document.querySelector('#live-token').value = {json.dumps(self.token)};
            document.querySelector('#live-sign-in').requestSubmit();
        """)
        self.wait_for(browser.sample, "browser sign-in and authorized camera list")
        return round((monotonic() - started) * 1000)


@unittest.skipUnless(ENABLED, "set LAVN_RUN_AUTHORIZED_LIVE=1 with Windows, Chrome, Node, MediaMTX and FFmpeg")
class AuthorizedLiveIntegration(unittest.TestCase):
    def test_runtime_scope_direct_denials_and_browser_session_invalidation(self):
        with compare.fixture_for(AuthorizedFixture) as fixture:
            compare.start_sources(fixture)
            fixture.start_recorders()
            fixture.wait_for(lambda: fixture.log(fixture.service_log).count("fixture SQLite registration") >= 2,
                             "authenticated recorder registrations")
            catalog = RecordingCatalog(fixture.archive, camera_ids=whep.NAMES)
            with fixture.delivery(catalog, whep.NAMES[:1]) as server:
                auth = historical.sign_in(server, fixture.token)
                name = whep.NAMES[0]
                route = f"/api/live/{name}/"
                direct = f"/{name}/"
                self.assertEqual(fixture.direct_hls(direct + "index.m3u8")[0], 401)
                self.assertEqual(fixture.direct_hls(direct + "index.m3u8?cookieCheck=1")[0], 401)
                # Watching via RTSP also requires reader authentication.
                with socket.create_connection(("127.0.0.1", fixture.rtsp_port), timeout=2) as connection:
                    target = f"rtsp://127.0.0.1:{fixture.rtsp_port}/{name}"
                    connection.sendall(f"DESCRIBE {target} RTSP/1.0\r\nCSeq: 1\r\nAccept: application/sdp\r\n\r\n".encode())
                    with connection.makefile("rb") as response:
                        self.assertTrue(response.readline(1024).startswith(b"RTSP/1.0 401 "))
                status, _, master = historical.request(server, "GET", route + "index.m3u8", auth, timeout=8)
                self.assertEqual(status, 200)
                child = next(line for line in master.decode().splitlines() if line and not line.startswith("#"))
                status, _, playlist = historical.request(server, "GET", route + child, auth, timeout=8)
                self.assertEqual(status, 200)
                text = playlist.decode()
                init = re.search(r'^#EXT-X-MAP:URI="([^"]+)"', text, re.M)[1]
                part = re.search(r'^#EXT-X-PART:.*URI="([^"]+)"', text, re.M)[1]
                segment = next(line for line in text.splitlines() if "_seg" in line and not line.startswith("#"))
                for item in ("index.m3u8", child, init, part, segment):
                    self.assertEqual(historical.request(server, "GET", route + item, auth, timeout=8)[0], 200)
                    self.assertEqual(historical.request(server, "GET", route + item)[0], 401)
                    self.assertEqual(historical.request(server, "GET", f"/api/live/{whep.NAMES[1]}/" + item, auth)[0], 403)
                    self.assertEqual(fixture.direct_hls(direct + item.split("?")[0])[0], 401)
                    self.assertNotEqual(fixture.direct_hls(direct + item)[0], 200, "browser URL worked directly")
                # Delta update and part reload must survive session-reference translation.
                for skip in ("YES", "v2"):
                    self.assertEqual(historical.request(server, "GET", route + child + f"&_HLS_skip={skip}",
                                                        auth)[0], 200)
                private = {upstream for upstream, _ in server.live._sessions.values()}
                for asset in ("/live", "/live-auth.js", "/live-player.js", "/live-runtime.js"):
                    status, _, data = historical.request(server, "GET", asset)
                    self.assertEqual(status, 200)
                    for secret in (*private, fixture.token, fixture.hls_secret, server.live._authorization):
                        self.assertFalse(secret.encode() in data)
                for secret in private:
                    self.assertFalse(secret.encode() in master + playlist)
                fixture.viewer_origin = server.origin
                browser = whep.Browser(fixture)
                fixture.open_view(browser)
                print(json.dumps({"sign_in_to_camera_list_ms": fixture.sign_in(browser)}), flush=True)
                single = fixture.wait_for(lambda: (sample if (sample := browser.sample())
                                                    and sample["feeds"][name]["frames"] else None),
                                          "single authorized feed rendered")
                self.assertEqual(set(single["feeds"]), {name})
                self.assertEqual(browser.evaluate("document.querySelectorAll('video').length"), 1)
                server._session_token = token_urlsafe(32)
                fixture.wait_for(lambda: browser.evaluate("window.liveTrial?.runtime().players === 0"),
                                 "invalidated session stopped all players", 8)
                self.assertTrue(browser.evaluate("!document.querySelector('video')"))
                self.assertTrue(browser.evaluate("!document.querySelector('#live-sign-in').hidden"))
                sleep(2)
                self.assertEqual(browser.evaluate("window.liveTrial.runtime().players"), 0)
                browser.stop_view()
                fixture.open_view(browser)
                fixture.sign_in(browser)
                fixture.wait_for(lambda: (sample if (sample := browser.sample())
                                          and sample["feeds"][name]["frames"] else None), "feed rendered after sign-in")
                identity = catalog.list_recordings(name).items[0].identity
                server.grant = DevelopmentGrant(recordings=frozenset({identity}))
                fixture.wait_for(lambda: browser.evaluate("window.liveTrial?.runtime().players === 0"),
                                 "revoked camera grant stopped the player", 8)
                self.assertTrue(browser.evaluate("!document.querySelector('video')"))
                self.assertEqual(browser.evaluate("document.querySelector('#live-status').textContent"),
                                 "Live access was denied.")
                exact = historical.sign_in(server, fixture.token)
                with patch.object(server.live, "_fetch", wraps=server.live._fetch) as fetch:
                    for item in ("index.m3u8", child, init, part, segment):
                        self.assertEqual(historical.request(server, "GET", route + item, exact)[0], 403)
                        self.assertEqual(historical.request(server, "GET", route + item, auth)[0], 401)
                    self.assertEqual(json.loads(historical.request(server, "GET", "/api/live", exact)[2]),
                                     {"cameras": []})
                    fetch.assert_not_called()
                for path in fixture.root.glob("*.log"):
                    content = path.read_text(encoding="utf-8", errors="replace")
                    self.assertFalse(any(secret in content for secret in (*private, fixture.token, fixture.hls_secret,
                                                                          server.live._authorization)),
                                     "protected credential in fixture logs")

    def test_startup_sustained_recovery_and_socket_boundary(self):
        check = compare.HLSComparisonTests()
        targets = []
        with compare.fixture_for(AuthorizedFixture) as fixture:
            compare.start_sources(fixture)
            fixture.start_recorders()
            fixture.wait_for(lambda: fixture.log(fixture.service_log).count("fixture SQLite registration") >= 2,
                             "initial indexed recordings")
            catalog = RecordingCatalog(fixture.archive, camera_ids=whep.NAMES)
            with fixture.delivery(catalog, whep.NAMES) as server:
                fixture.viewer_origin = server.origin
                browser = whep.Browser(fixture)
                check.audit_hls("authorized/before-player", fixture, browser)
                cookie = historical.sign_in(server, fixture.token)["Cookie"].split("=", 1)[1]
                browser.command("Network.setCookie", name="lavn_development", value=cookie,
                                url=server.origin + "/api/", path="/api/", httpOnly=True, sameSite="Strict")
                results = {"uninitialized": [], "idle": [], "active": []}
                # The first viewer starts fresh on-demand muxers. Ten viewers
                # reuse them, then three start after confirmed idle shutdowns.
                for label in ("uninitialized", *("active",) * 10, *("idle",) * 3):
                    fixture.open_view(browser)
                    result = check.trial_result(fixture, browser, f"authorized-{label}", len(results[label]) + 1)
                    results[label].append(result)
                    targets.append((label, result["both"]))
                    if len(targets) == 1:
                        check.audit_hls("authorized/first-frames", fixture, browser)
                    closed = fixture.log("mediamtx.log").count("not used anymore")
                    check.close_players(browser)
                    if len(targets) >= 11:
                        fixture.wait_for(lambda: fixture.log("mediamtx.log").count("not used anymore") >= closed + 2,
                                         "both idle muxers closed with publishers online", 18)
                print(json.dumps({"authorized_start_min_median_max_ms": {
                    label: {name: compare.stats([trial[name] for trial in trials])
                            for name in (*whep.NAMES, "both")} for label, trials in results.items()}}), flush=True)

                fixture.open_view(browser)
                fixture.wait_for(lambda: fixture.frames(browser), "sustained authorized viewer")
                before = fixture.wait_for(lambda: fixture.inventory(catalog), "index inventory at interval start")
                launches = fixture.launches()
                start = browser.sample()
                workers = {"relay": fixture.server.pid, "recorders": fixture.service.pid, "browser": browser.chrome.pid,
                           "viewer-host": os.getpid(),
                           **{f"{name}-source": child.pid for name, child in fixture.publishers.items()}}
                def sample_workers():
                    return [row for row in whep.process_sample(workers)
                            if row["role"] != "viewer-host" or row["pid"] == os.getpid()]

                baseline = sample_workers()
                started = monotonic()
                ages = []
                audited = False
                while monotonic() - started < 60:
                    sample = browser.sample()
                    self.assertTrue(all(sample["now"] - state["last"] < 2000 and state["retries"] == 0
                                        for state in sample["feeds"].values()))
                    if len(ages) <= (monotonic() - started) / 6:
                        ages.append(compare.source_ages(browser))
                    if not audited and monotonic() - started > 25:
                        check.audit_hls("authorized/sustained", fixture, browser)
                        auth = {"Cookie": "lavn_development=" + cookie}
                        identity = next(iter(before[whep.NAMES[0]]))
                        self.assertEqual(historical.request(server, "GET", historical.sessions_path(whep.NAMES[0]),
                                                            auth)[0], 200)
                        with server.media.open_recording(identity, server._context):
                            status, _, body = historical.request(server, "GET", historical.media_path(identity),
                                                                 auth | {"Range": "bytes=0-7"})
                            self.assertEqual((status, body[4:8]), (206, b"ftyp"))
                        with closing(sqlite3.connect(fixture.archive / ".index" / "recordings.sqlite3",
                                                     timeout=0.2)) as connection:
                            connection.execute("BEGIN EXCLUSIVE")
                        audited = True
                    sleep(0.3)
                end = browser.sample()
                seconds = (end["now"] - start["now"]) / 1000
                rates = compare.frame_rates(start, end)
                after = fixture.wait_for(lambda: fixture.inventory(catalog), "index inventory at interval end")
                intervals = check.shared_checks.assert_interval(before, after)
                whep.report_resources("authorized HLS plus recording", baseline, sample_workers(), seconds)
                self.assertEqual(fixture.launches(), launches)
                self.assertGreaterEqual(seconds, 60)
                self.assertTrue(all(18 <= rate <= 22 for rate in rates.values()), rates)
                self.assertTrue(all(age < 30_000 for pair in ages for age in pair["ages"].values()), ages)
                requests = browser.evaluate(r"""
                  (() => {
                    const entries = performance.getEntriesByType('resource');
                    const media = entries.filter(item => item.name.includes('/api/live/'));
                    const blocking = media.filter(item => new URL(item.name).searchParams.has('_HLS_part'));
                    const parts = media.filter(item => /part[0-9]+\.mp4\?/.test(item.name));
                    return {sameOrigin: entries.every(item => new URL(item.name).origin === location.origin),
                      liveMs: media.map(item => item.duration), blockingMs: blocking.map(item => item.duration),
                      parts: parts.length};
                  })()
                """)
                self.assertTrue(requests["sameOrigin"])
                self.assertGreater(requests["parts"], 0)
                self.assertTrue(requests["blockingMs"])
                print(json.dumps({"authorized_sustained_s": seconds, "presented_fps": rates, "indexed": intervals,
                                  "age_ms": compare.media_timings(ages),
                                  "proxy_browser_round_trip_ms": compare.stats(requests["liveMs"]),
                                  "blocking_reload_ms": compare.stats(requests["blockingMs"]),
                                  "live_requests": len(requests["liveMs"]), "parts": requests["parts"]}), flush=True)
                for name in whep.NAMES:
                    check.shared_checks.recovery(
                        fixture, browser, catalog, name,
                        audit_outage=lambda: check.audit_hls(f"authorized/outage-{name}", fixture, browser),
                    )
                    check.audit_hls(f"authorized/recovered-{name}", fixture, browser)
                closed = fixture.log("mediamtx.log").count("not used anymore")
                check.close_players(browser)
                check.audit_hls("authorized/after-close", fixture, browser)
                fixture.wait_for(lambda: fixture.log("mediamtx.log").count("not used anymore") >= closed + 2,
                                 "both muxers closed", 18)
                fixture.stop_service(signal.SIGTERM)
                children = [fixture.server, fixture.service, browser.chrome, browser.bridge, *fixture.publishers.values()]
                ports = (fixture.rtsp_port, fixture.hls_port, server.server_port, browser.port)
        self.assertTrue(all(child.poll() is not None for child in children))
        self.assertTrue(all(not fixture.tcp_ready(port) for port in ports))
        self.assertFalse(fixture.root.exists())
        self.assertTrue(all(ms <= 5000 for _, ms in targets), targets)


if __name__ == "__main__" and len(sys.argv) == 4 and sys.argv[1] in ("record", "record-audit"):
    root, port = Path(sys.argv[2]), int(sys.argv[3])
    # The recorder runs in a detached fixture process with no repository archive.
    secret = sys.stdin.readline(129).removesuffix("\n")
    if re.fullmatch(r"[A-Za-z0-9_-]{43}", secret) is None:
        raise SystemExit("Invalid recorder fixture credential")
    info = f"fixture-recorder:{secret}@"

    def describe_launch(command, options):
        role = "recorder" if "-progress" in command else "probe"
        environment = options.get("env")
        values = os.environ if environment is None else environment
        print(json.dumps({"credential_launch": role,
                          "recorder_secret_in_args": any(secret in str(arg) for arg in command),
                          "environment": "inherited" if environment is None else "explicit",
                          "recorder_secret_in_env": any(secret in value for value in values.values())}), flush=True)

    observer = describe_launch if sys.argv[1] == "record-audit" else None
    raise SystemExit(whep.faults.run_test_service(root, port, port, 500_000_000, True,
                                                rtsp_userinfo=info, observe_launch=observer))
