"""Opt-in RI-2 through RI-5 audit of fixture-owned MediaMTX and child launches."""

from base64 import b64encode
from contextlib import closing
from http.client import HTTPConnection
import json
import os
import re
from secrets import token_urlsafe
import signal
import socket
import subprocess
import unittest
from unittest.mock import patch

import test_authorized_live_integration as authorized
import test_live_loopback as whep
import test_live_transport_comparison as compare
import test_recording_http as historical
from recording_catalog import RecordingCatalog


ENABLED = os.environ.get("LAVN_RUN_RELAY_AUDIT") == "1" and authorized.ENABLED
CAMERAS = whep.NAMES
UNKNOWN = "unapproved"
MASTER = "index.m3u8?cookieCheck=1"
OBJECTS = ("media", "init", "part", "segment")
SDP = (b"v=0\r\no=- 0 0 IN IP4 127.0.0.1\r\ns=Fixture\r\nc=IN IP4 127.0.0.1\r\nt=0 0\r\n"
       b"m=video 0 RTP/AVP 96\r\na=rtpmap:96 H264/90000\r\na=control:trackID=0\r\n")


def basic(username, password):
    return "Basic " + b64encode(f"{username}:{password}".encode("ascii")).decode("ascii")


def hls(port, path, credential=None, *, cookie=None):
    headers = {"Authorization": credential} if credential else {}
    if cookie:
        headers["Cookie"] = cookie
    with closing(HTTPConnection("127.0.0.1", port, timeout=8)) as http:
        http.request("GET", path, headers=headers)
        with http.getresponse() as response:
            return response.status, response.read(4 * 1024 * 1024 + 1)


def rtsp(port, camera, method, credential):
    url = f"rtsp://127.0.0.1:{port}/{camera}"
    headers = f"{method} {url} RTSP/1.0\r\nCSeq: 1\r\n"
    if credential:
        headers += f"Authorization: {credential}\r\n"
    body = SDP if method == "ANNOUNCE" else b""
    if body:
        headers += f"Content-Type: application/sdp\r\nContent-Length: {len(body)}\r\n"
    else:
        headers += "Accept: application/sdp\r\n"
    with socket.create_connection(("127.0.0.1", port), timeout=5) as connection:
        connection.sendall(headers.encode("ascii") + b"\r\n" + body)
        with connection.makefile("rb") as response:
            return int(response.readline(1024).split()[1])


def rtsp_video_packet(port, camera, credential):
    """Confirm a reader can SETUP and PLAY, beyond obtaining the SDP."""
    url = f"rtsp://127.0.0.1:{port}/{camera}"
    with socket.create_connection(("127.0.0.1", port), timeout=5) as connection, connection.makefile("rb") as stream:
        def exchange(method, target, seq, header):
            connection.sendall(f"{method} {target} RTSP/1.0\r\nCSeq: {seq}\r\nAuthorization: {credential}\r\n"
                               f"{header}\r\n\r\n".encode("ascii"))
            status = int(stream.readline(1024).split()[1])
            if status != 200:
                raise AssertionError(f"fixture RTSP {method} returned {status}")
            headers = {}
            for line in iter(lambda: stream.readline(4096), b"\r\n"):
                if not line:
                    raise AssertionError("incomplete fixture RTSP response")
                key, value = line.split(b":", 1)
                headers[key.lower()] = value.strip()
            return headers

        description = exchange("DESCRIBE", url, 1, "Accept: application/sdp")
        sdp = stream.read(int(description[b"content-length"]))
        track = re.search(rb"^a=control:(trackID=[0-9]+)\r?$", sdp, re.M)
        if track is None:
            raise AssertionError("missing fixture RTSP video track")
        setup = exchange("SETUP", f"{url}/{track[1].decode('ascii')}", 2,
                         "Transport: RTP/AVP/TCP;unicast;interleaved=0-1")
        session = setup[b"session"].split(b";", 1)[0].decode("ascii")
        exchange("PLAY", url, 3, f"Session: {session}")
        for _ in range(4):
            frame = stream.read(4)
            if len(frame) != 4 or frame[:1] != b"$":
                return False
            packet = stream.read(int.from_bytes(frame[2:], "big"))
            if frame[1] == 0 and len(packet) >= 12 and packet[0] >> 6 == 2:
                return True
    return False


def media_references(master, playlist):
    return {
        "media": next(line for line in master.splitlines() if line and not line.startswith("#")),
        "init": re.search(r'^#EXT-X-MAP:URI="([^"]+)"', playlist, re.M)[1],
        "part": re.findall(r'^#EXT-X-PART:.*URI="([^"]+)"', playlist, re.M)[-1],
        "segment": next(line for line in reversed(playlist.splitlines()) if "_seg" in line and not line.startswith("#")),
    }


def present(values, secrets):
    """Return role labels only. Credential-bearing inputs never enter test output."""
    return sorted(label for label, secret in secrets.items() if any(secret in value for value in values))


@unittest.skipUnless(ENABLED, "set both LAVN_RUN_RELAY_AUDIT=1 and LAVN_RUN_AUTHORIZED_LIVE=1 with fixture tools")
class RelayIsolationAudit(unittest.TestCase):
    def read_references(self, fixture, camera, credential):
        status, master = hls(fixture.hls_port, f"/{camera}/{MASTER}", credential)
        self.assertEqual(status, 200)
        master = master.decode("ascii")
        child = next(line for line in master.splitlines() if line and not line.startswith("#"))
        status, media = hls(fixture.hls_port, f"/{camera}/{child}", credential)
        self.assertEqual(status, 200)
        return media_references(master, media.decode("ascii"))

    def test_ri2_to_ri5_installed_relay_roles_references_and_process_launches(self):
        fixture = authorized.AuthorizedFixture()
        self.addCleanup(fixture.doCleanups)
        real_launch = subprocess.Popen
        launches = {}
        secrets = {}

        def observe(command, **options):
            # setUp generates the fixture credentials before its first launch.
            if not secrets:
                secrets.update(publisher=fixture.publisher_secret, recorder=fixture.recorder_secret,
                               hls=fixture.hls_secret, login=fixture.token)
            child = real_launch(command, **options)
            supplied = options.get("env")
            launches[child.pid] = {
                "arguments": present(tuple(map(str, command)), secrets),
                "environment": "inherited" if supplied is None else "explicit",
                "env_credentials": present((os.environ if supplied is None else supplied).values(), secrets),
            }
            return child

        # The Node bridge is launched outside the fixture's spawn() helper.
        with patch.object(subprocess, "Popen", side_effect=observe):
            fixture.setUp()
            roles = {"publisher": basic("fixture-publisher", fixture.publisher_secret),
                     "recorder": basic("fixture-recorder", fixture.recorder_secret),
                     "hls": basic("fixture-hls", fixture.hls_secret),
                     "missing": None, "incorrect": basic("fixture-hls", token_urlsafe(32))}
            matrix = {}
            for role, credential in roles.items():
                matrix[role] = {
                    camera: {"publish": rtsp(fixture.rtsp_port, camera, "ANNOUNCE", credential)}
                    for camera in (*CAMERAS, UNKNOWN)
                }
            compare.start_sources(fixture)
            fixture.start_recorders(audit_launches=True)
            fixture.wait_for(lambda: fixture.log(fixture.service_log).count("fixture SQLite registration") >= 2,
                             "both authenticated recorders indexed synthetic footage")
            browser = whep.Browser(fixture)

        references = {camera: self.read_references(fixture, camera, roles["hls"]) for camera in CAMERAS}
        authorized_reads = {}
        for role, credential in roles.items():
            for camera in (*CAMERAS, UNKNOWN):
                names = references.get(camera, references[CAMERAS[0]])
                row = matrix[role][camera]
                row["rtsp_read"] = rtsp(fixture.rtsp_port, camera, "DESCRIBE", credential)
                row["master"] = hls(fixture.hls_port, f"/{camera}/{MASTER}", credential)[0]
                for name, reference in names.items():
                    bare = reference.partition("?")[0]
                    row[name] = hls(fixture.hls_port, f"/{camera}/{bare}", credential)[0]
                if row["master"] == 200:
                    own = self.read_references(fixture, camera, credential)
                    authorized_reads[f"{role}/{camera}"] = {
                        name: hls(fixture.hls_port, f"/{camera}/{resource}", credential)[0]
                        for name, resource in own.items()
                    }
        print(json.dumps({"relay_role_status": matrix}), flush=True)
        print(json.dumps({"relay_reader_with_own_reference": authorized_reads}), flush=True)
        for role, paths in matrix.items():
            for camera, row in paths.items():
                with self.subTest(role=role, path=camera):
                    if camera == UNKNOWN:
                        self.assertEqual(row, dict(publish=400, rtsp_read=400, master=500, **dict.fromkeys(OBJECTS, 401)))
                        continue
                    self.assertEqual(row["publish"], 200 if role == "publisher" else 401)
                    read = 200 if role in ("recorder", "hls") else 401
                    self.assertEqual(row["rtsp_read"], read)
                    self.assertEqual(row["master"], read)
                    for name in OBJECTS:
                        self.assertEqual(row[name], 401, name)
        self.assertEqual(authorized_reads, {f"{role}/{camera}": dict.fromkeys(OBJECTS, 200)
                                           for role in ("recorder", "hls") for camera in CAMERAS})
        for role in ("recorder", "hls"):
            for camera in CAMERAS:
                self.assertTrue(rtsp_video_packet(fixture.rtsp_port, camera, roles[role]),
                                f"{role} did not receive RTSP video on {camera}")

        name, peer = CAMERAS
        references = {camera: self.read_references(fixture, camera, roles["hls"]) for camera in CAMERAS}
        private_refs = {camera: values["media"].partition("?session=")[2]
                        for camera, values in references.items()}
        self.assertTrue(all(private_refs.values()), "relay did not issue fixture references")
        capability = {}
        for kind, resource in references[name].items():
            capability[kind] = {
                "own_path": hls(fixture.hls_port, f"/{name}/{resource}")[0],
                "peer_path": hls(fixture.hls_port, f"/{peer}/{resource}")[0],
                "peer_object": hls(fixture.hls_port, f"/{peer}/" + references[peer][kind].replace(
                    private_refs[peer], private_refs[name]))[0],
            }
        print(json.dumps({"private_reference_status": capability}), flush=True)
        for outcome in capability.values():
            self.assertEqual(outcome["own_path"], 200)
            self.assertEqual(outcome["peer_path"], 401)
            self.assertEqual(outcome["peer_object"], 401)

        catalog = RecordingCatalog(fixture.archive, camera_ids=CAMERAS)
        with fixture.delivery(catalog, CAMERAS) as server:
            fixture.viewer_origin = server.origin
            auth = historical.sign_in(server, fixture.token)
            app_cookie = auth["Cookie"].split("=", 1)[1]
            protected = (*secrets.values(), *roles.values(), *private_refs.values())
            status, _, master = historical.request(server, "GET", f"/api/live/{name}/index.m3u8", auth, timeout=8)
            self.assertEqual(status, 200)
            master = master.decode("ascii")
            child = next(line for line in master.splitlines() if line and not line.startswith("#"))
            status, _, media = historical.request(server, "GET", f"/api/live/{name}/{child}", auth, timeout=8)
            self.assertEqual(status, 200)
            media = media.decode("ascii")
            public = media_references(master, media)
            upstream_private = tuple(value for value, _ in server.live._sessions.values())
            protected += upstream_private
            exposed = [master, media]
            direct_status = {}
            for kind, suffix in {"master": MASTER, **public}.items():
                direct = f"/{name}/{suffix}"
                status = (hls(fixture.hls_port, direct)[0],
                          hls(fixture.hls_port, direct, "Bearer " + fixture.token, cookie=auth["Cookie"])[0])
                direct_status[kind] = status
                self.assertTrue(all(code in (401, 404) for code in status))
            print(json.dumps({"direct_public_reference_status": direct_status}), flush=True)
            for suffix in public.values():
                self.assertEqual(historical.request(server, "GET", f"/api/live/{peer}/{suffix}", auth)[0], 404)
                self.assertEqual(historical.request(server, "GET", f"/api/live/{name}/{suffix}")[0], 401)
            self.assertEqual(rtsp(fixture.rtsp_port, name, "DESCRIBE", "Bearer " + fixture.token), 401)
            for asset in ("/live", "/live-auth.js", "/live-player.js", "/live-runtime.js"):
                status, _, data = historical.request(server, "GET", asset)
                self.assertEqual(status, 200)
                exposed.append(data.decode("utf-8"))
            self.assertFalse(any(secret in data for secret in protected if secret for data in exposed))
            self.assertFalse(any(app_cookie in data for data in exposed))
            fixture.open_view(browser)
            fixture.sign_in(browser)
            fixture.wait_for(lambda: fixture.frames(browser), "two authorized feeds")
            browser.stop_view()
            upstream_private = tuple(value for value, _ in server.live._sessions.values())

        closed = fixture.log("mediamtx.log").count("not used anymore")
        fixture.wait_for(lambda: fixture.log("mediamtx.log").count("not used anymore") >= closed + 2,
                         "both idle muxers closed", 18)
        expired_status = hls(fixture.hls_port, f"/{name}/{references[name]['media']}")[0]
        print(json.dumps({"private_reference_after_muxer_close": expired_status}), flush=True)
        self.assertEqual(expired_status, 404)

        direct_children = {"relay": fixture.server, "supervisor": fixture.service,
                           "chrome": browser.chrome, "bridge": browser.bridge,
                           **{f"publisher-{name}": child for name, child in fixture.publishers.items()}}
        report = {role: launches[child.pid] for role, child in direct_children.items()}
        for role, launch_info in report.items():
            self.assertEqual(launch_info["arguments"], ["publisher"] if role.startswith("publisher-") else [])
            self.assertEqual(launch_info["env_credentials"], [])
            self.assertEqual(launch_info["environment"], "inherited")
        supervisor_log = fixture.log(fixture.service_log)
        descendant_launches = [json.loads(line) for line in supervisor_log.splitlines()
                               if line.startswith('{"credential_launch":')]
        self.assertEqual({entry["credential_launch"] for entry in descendant_launches}, {"probe", "recorder"})
        for entry in descendant_launches:
            self.assertEqual(entry["recorder_secret_in_args"], entry["credential_launch"] == "recorder")
            self.assertEqual(entry["environment"], "inherited")
            self.assertFalse(entry["recorder_secret_in_env"])
        recorder_pids = [int(pid) for pid in re.findall(r"fixture recorder started camera-\d (\d+)", supervisor_log)]
        self.assertEqual(len(recorder_pids), 2)
        ids = {child.pid: role for role, child in direct_children.items()} | dict.fromkeys(recorder_pids, "recorder")
        self.assertTrue(all(child.poll() is None for child in direct_children.values()))
        parents = {child.pid: os.getpid() for child in direct_children.values()}
        parents.update(dict.fromkeys(recorder_pids, fixture.service.pid))
        filters = " OR ".join(f"(ProcessId={pid} AND ParentProcessId={parent})" for pid, parent in parents.items())
        result = subprocess.run(
            [whep.POWERSHELL, "-NoProfile", "-NonInteractive", "-Command",
             f"@(Get-CimInstance Win32_Process -Filter '{filters}' | "
             "Select-Object ProcessId,CommandLine) | ConvertTo-Json -Compress"],
            capture_output=True, text=True, timeout=12,
        )
        self.assertEqual(result.returncode, 0, "fixture-owned process query failed")
        observed = json.loads(result.stdout)
        self.assertEqual({row["ProcessId"] for row in observed}, set(ids))
        for row in observed:
            role = ids[row["ProcessId"]]
            expected = ["publisher"] if role.startswith("publisher-") else ["recorder"] if role == "recorder" else []
            self.assertEqual(present((row["CommandLine"],), secrets), expected, role)
        print(json.dumps({"fixture_launches": report, "supervisor_launches": len(descendant_launches),
                          "verified_owned_command_lines": len(observed)}), flush=True)

        fixture.stop_service(signal.SIGTERM)
        backend = secrets | {f"private_{index}": value for index, value in
                             enumerate((*private_refs.values(), *upstream_private))}
        backend.update({f"{role}_basic": roles[role] for role in ("publisher", "recorder", "hls")})
        found = {}
        for path in fixture.root.rglob("*"):
            if not path.is_file() or "browser-profile" in path.relative_to(fixture.root).parts:
                continue
            value = path.read_bytes()
            labels = sorted(label for label, secret in backend.items() if secret.encode() in value)
            if labels:
                found[path.name] = labels
        print(json.dumps({"fixture_file_credential_categories": found}), flush=True)
        self.assertEqual(found, {"mediamtx.yml": ["hls", "publisher", "recorder"]})
        self.doCleanups()
        self.assertTrue(all(child.poll() is not None for child in direct_children.values()))
        self.assertFalse(fixture.root.exists())
