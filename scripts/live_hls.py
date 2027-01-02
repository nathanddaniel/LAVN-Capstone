"""Bounded delivery adapter for the MediaMTX 1.23.0 H.264 LL-HLS profile."""

from base64 import b64encode
from collections import OrderedDict
from datetime import datetime
from hashlib import blake2s, sha256
from functools import partial
from http.client import HTTPConnection, HTTPException, HTTPResponse
from io import BufferedReader, RawIOBase
import json
import re
from secrets import token_bytes, token_urlsafe
from threading import BoundedSemaphore, Lock
from time import monotonic


LOOPBACK = "127.0.0.1"
MAX_LIVE_REQUESTS = 4
MAX_CAMERA_REQUESTS = 2
CONNECT_TIMEOUT = 0.5
READ_TIMEOUT = 7.0
FETCH_TIMEOUT = 8.0
PLAYLIST_LIMIT = 64 * 1024
MEDIA_LIMIT = 4 * 1024 * 1024
SESSION_LIMIT = 64
SESSION_IDLE = 120
CONTROL_TIMEOUT = 0.5
CONTROL_LIMIT = 32 * 1024

_MASTER = "index.m3u8"
_MEDIA = "video1_stream.m3u8"
_OBJECT = r"[0-9a-f]{12}_video1_"
_NUMBER = r"(?:0|[1-9][0-9]{0,9})"
_INIT = _OBJECT + r"init\.mp4"
_PART = _OBJECT + rf"part{_NUMBER}\.mp4"
_SEGMENT = _OBJECT + rf"seg{_NUMBER}\.mp4"
_OBJECT_NAME = re.compile(rf"{_INIT}|{_PART}|{_SEGMENT}")
_PUBLIC_SESSION = re.compile(r"[A-Za-z0-9_-]{32}")
_GENERATION = re.compile(r"[0-9a-f]{32}")
_RELAY_SESSION = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
_RELAY_TIME = re.compile(r"([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2})"
                         r"(?:\.([0-9]{1,9}))?(Z|[+-][0-9]{2}:[0-9]{2})")
_RELOAD = {"_HLS_msn": re.compile(_NUMBER), "_HLS_part": re.compile(r"0|[1-9][0-9]{0,2}"),
           "_HLS_skip": re.compile("YES|v2")}
_PLAYLIST_TYPE = "application/vnd.apple.mpegurl"
_RUNTIME_HASH = "99a4302fc2142d36c221ab34a88a0804efe1f4670b4420da8e2a712f4f77d85a"


class LiveError(Exception):
    def __init__(self, status, code):
        super().__init__(code)
        self.status, self.code = status, code


def _request_parameters(resource, query):
    if resource in (_MASTER, "gap.mp4") and not query:
        return {}
    if len(query) > 128 or not (resource == _MEDIA or _OBJECT_NAME.fullmatch(resource)):
        raise LiveError(400, "invalid_live_request")
    params = {}
    for field in query.split("&"):
        key, separator, value = field.partition("=")
        pattern = _PUBLIC_SESSION if key == "session" else _RELOAD.get(key) if resource == _MEDIA else None
        if not separator or key in params or pattern is None or not pattern.fullmatch(value):
            raise LiveError(400, "invalid_live_request")
        params[key] = value
    if "session" not in params or "_HLS_part" in params and "_HLS_msn" not in params:
        raise LiveError(400, "invalid_live_request")
    return params


# Only the tags and attribute layouts emitted for this single-track profile
# are accepted. URI captures are replaced before any playlist reaches a client.
_DEC = r"[0-9]{1,10}(?:\.[0-9]{1,8})?"
_MASTER_LINES = (
    r"#EXTM3U", r"#EXT-X-VERSION:10", r"#EXT-X-INDEPENDENT-SEGMENTS",
    rf'#EXT-X-STREAM-INF:BANDWIDTH={_NUMBER},AVERAGE-BANDWIDTH={_NUMBER},'
    rf'CODECS="avc1\.[0-9a-fA-F]{{6}}",RESOLUTION=[0-9]{{1,5}}x[0-9]{{1,5}},FRAME-RATE={_DEC}',
    rf"{re.escape(_MEDIA)}\?session=(?P<session>{_RELAY_SESSION})",
)
_CHILD_LINES = (
    r"#EXTM3U", r"#EXT-X-VERSION:10", rf"#EXT-X-TARGETDURATION:{_NUMBER}",
    rf"#EXT-X-SERVER-CONTROL:CAN-BLOCK-RELOAD=YES,PART-HOLD-BACK={_DEC},CAN-SKIP-UNTIL={_DEC}",
    rf"#EXT-X-PART-INF:PART-TARGET={_DEC}", rf"#EXT-X-MEDIA-SEQUENCE:{_NUMBER}",
    rf'#EXT-X-MAP:URI="{_INIT}\?session=(?P<session>{_RELAY_SESSION})"',
    r"#EXT-X-GAP", r"gap\.mp4", rf"#EXTINF:{_DEC},",
    r"#EXT-X-PROGRAM-DATE-TIME:[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:\.[0-9]{1,9})?(?:Z|[+-][0-9]{2}:[0-9]{2})",
    rf'#EXT-X-PART:DURATION={_DEC},URI="{_PART}\?session=(?P<session>{_RELAY_SESSION})"(?:,INDEPENDENT=YES)?',
    rf"{_SEGMENT}\?session=(?P<session>{_RELAY_SESSION})",
    rf'#EXT-X-PRELOAD-HINT:TYPE=PART,URI="{_PART}\?session=(?P<session>{_RELAY_SESSION})"',
    rf"#EXT-X-SKIP:SKIPPED-SEGMENTS={_NUMBER}",
)
_TAGS = {name: tuple(map(re.compile, lines)) for name, lines in
         ((_MASTER, _MASTER_LINES), (_MEDIA, _CHILD_LINES))}


def _playlist(resource, body, expected_session, public_session):
    lines = body.decode("ascii").replace("\r\n", "\n").split("\n")
    if lines[0] != "#EXTM3U":
        raise LiveError(502, "invalid_live_response")
    found = None
    for index, line in enumerate(lines):
        if not line:
            continue
        match = next((match for pattern in _TAGS[resource] if (match := pattern.fullmatch(line))), None)
        if match is None:
            raise LiveError(502, "invalid_live_response")
        candidate = match.groupdict().get("session")
        if candidate is not None:
            if (expected_session is not None and candidate != expected_session
                    or found is not None and candidate != found):
                raise LiveError(502, "invalid_live_response")
            found = candidate
            start, end = match.span("session")
            lines[index] = line[:start] + public_session + line[end:]
    if found is None:
        raise LiveError(502, "invalid_live_response")
    return "\n".join(lines).encode("ascii"), found


class _DeadlineReader(RawIOBase):
    """Reapply the total budget at every socket read, including header parsing."""

    def __init__(self, socket, deadline):
        self.socket, self.deadline = socket, deadline

    def readable(self):
        return True

    def makefile(self, _mode):
        return BufferedReader(self)

    def readinto(self, buffer):
        remaining = self.deadline - monotonic()
        if remaining <= 0:
            raise TimeoutError
        self.socket.settimeout(min(READ_TIMEOUT, remaining))
        return self.socket.recv_into(buffer)


class _RelayResponse(HTTPResponse):
    def __init__(self, socket, *, method, deadline):
        # HTTPResponse uses makefile only. The connection retains socket
        # ownership until the bounded response has finished or failed.
        super().__init__(_DeadlineReader(socket, deadline), method=method)

    def begin(self):
        super().begin()
        self.will_close = False


class LiveHLS:
    """Optional local relay configuration and bounded per-server live state."""

    def __init__(self, port, username, password, cameras, *, control=None):
        if (type(port) is not int or not 1 <= port <= 65535
                or not all(re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value) for value in (username, password))):
            raise ValueError("invalid local live relay settings")
        self.cameras = frozenset(cameras)
        if not self.cameras or any(not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", name) for name in self.cameras):
            raise ValueError("invalid live camera settings")
        self._port = port
        self._authorization = "Basic " + b64encode(f"{username}:{password}".encode("ascii")).decode("ascii")
        self._slots = BoundedSemaphore(MAX_LIVE_REQUESTS)
        self._camera_slots = {name: BoundedSemaphore(MAX_CAMERA_REQUESTS) for name in self.cameras}
        self._sessions = OrderedDict()
        self._session_lock = Lock()
        self._control = control
        self.generation_enabled = control is not None
        if control is not None:
            control_port, user, secret = control
            if (type(control_port) is not int or not 1 <= control_port <= 65535 or control_port == port
                    or not all(re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value) for value in (user, secret))):
                raise ValueError("invalid loopback relay control settings")
            self._control = control_port, "Basic " + b64encode(f"{user}:{secret}".encode("ascii")).decode("ascii")
            self._generation_key = token_bytes(32)
            self._generation_locks = {camera: Lock() for camera in self.cameras}
            self._source_epochs = {}

    def _control_document(self, path, deadline, *, missing=False):
        if self._control is None:
            raise LiveError(503, "live_generation_unavailable")
        port, authorization = self._control
        try:
            _, body = self._fetch(path, ("application/json", "application/json; charset=utf-8"), CONTROL_LIMIT,
                                  min(deadline, monotonic() + CONTROL_TIMEOUT), endpoint=(port, authorization))
            value = json.loads(body)
            if isinstance(value, dict):
                return value
        except LiveError as error:
            if missing and error.status == 404:
                return None
        except (UnicodeError, ValueError, RecursionError):
            pass
        raise LiveError(503, "live_generation_unavailable")

    @staticmethod
    def _relay_time(value):
        if isinstance(value, str) and (match := _RELAY_TIME.fullmatch(value)):
            whole, fraction, zone = match.groups()
            try:
                micros = (fraction or "").ljust(6, "0")[:6]
                return datetime.fromisoformat(f"{whole}.{micros}{'+00:00' if zone == 'Z' else zone}")
            except ValueError:
                pass
        raise LiveError(503, "live_generation_unavailable")

    def _source(self, camera, deadline):
        details = self._control_document(f"/v3/paths/get/{camera}", deadline)
        source = details.get("source")
        if (details.get("name") != camera or details.get("available") is not True
                or details.get("online") is not True or not isinstance(source, dict)
                or source.get("type") not in ("rtspSession", "rtspSource")
                or not isinstance(source.get("id"), str) or len(source["id"]) > 64
                or (source["type"] == "rtspSession" and not re.fullmatch(_RELAY_SESSION, source["id"]))):
            raise LiveError(503, "live_generation_unavailable")
        available, online = details.get("availableTime"), details.get("onlineTime")
        ready = max(self._relay_time(available), self._relay_time(online))
        identity = json.dumps((camera, source["type"], source["id"], available, online)).encode("ascii")
        generation = blake2s(identity, key=self._generation_key, digest_size=16).hexdigest()
        previous = self._source_epochs.get(camera)
        # A clock step cannot make a previous muxer eligible for a replacement.
        if previous is not None and generation != previous[0] and ready <= previous[1]:
            raise LiveError(503, "live_generation_unavailable")
        self._source_epochs[camera] = generation, ready
        return generation, ready

    def _lock_generation(self, camera, deadline):
        lock = self._generation_locks[camera]
        if not lock.acquire(timeout=max(0, min(CONTROL_TIMEOUT, deadline - monotonic()))):
            raise LiveError(503, "live_generation_unavailable")
        return lock

    def _observe_source(self, camera, deadline):
        lock = self._lock_generation(camera, deadline)
        try:
            return self._source(camera, deadline)
        finally:
            lock.release()

    def generation(self, camera, deadline):
        if camera not in self.cameras:
            raise LiveError(404, "live_unavailable")
        if not self.generation_enabled:
            raise LiveError(503, "live_generation_unavailable")
        return self._observe_source(camera, deadline)[0]

    def _muxer(self, camera, ready, deadline):
        details = self._control_document(f"/v3/hls/muxers/get/{camera}", deadline, missing=True)
        if details is None:
            return None
        created = details.get("created")
        if details.get("path") != camera or self._relay_time(created) <= ready:
            raise LiveError(409, "live_generation_changed")
        return created

    def runtime(self):
        camera = min(self.cameras)
        kinds = ("application/javascript", "text/javascript")
        _, body = self._fetch(f"/{camera}/hls.min.js", kinds, 1_000_000, monotonic() + FETCH_TIMEOUT)
        if sha256(body).hexdigest() != _RUNTIME_HASH:
            raise ValueError("unexpected local hls.js asset")
        return body

    def _session(self, camera, public, upstream=None, *, generation=None):
        key = (camera, public)
        now = monotonic()
        with self._session_lock:
            if upstream is None:
                entry = self._sessions.pop(key, None)
                if entry is None or entry[1] <= now:
                    raise LiveError(404, "live_unavailable")
                upstream = entry[0]
                if entry[2] != generation:
                    raise LiveError(409, "live_generation_changed")
            self._sessions[key] = upstream, now + SESSION_IDLE, generation
            while len(self._sessions) > SESSION_LIMIT:
                self._sessions.popitem(last=False)
        return upstream

    def deliver(self, camera, resource, query, deadline, write):
        expected = None
        if self.generation_enabled and resource == _MASTER:
            key, separator, expected = query.partition("=")
            if key != "generation" or not separator or not _GENERATION.fullmatch(expected):
                raise LiveError(400, "invalid_live_request")
            query = ""
        params = _request_parameters(resource, query)
        if camera not in self.cameras or resource == "gap.mp4":
            raise LiveError(404, "live_unavailable")
        camera_slots = self._camera_slots[camera]
        if not camera_slots.acquire(blocking=False):
            raise LiveError(503, "live_busy")
        try:
            if not self._slots.acquire(blocking=False):
                raise LiveError(503, "live_busy")
            try:
                if self.generation_enabled:
                    budget = min(deadline, monotonic() + FETCH_TIMEOUT)
                    self._deliver_generation(camera, resource, params, budget, write, expected)
                else:
                    write(*self._resource(camera, resource, params, deadline))
            finally:
                self._slots.release()
        finally:
            camera_slots.release()

    def _deliver_generation(self, camera, resource, params, deadline, write, expected):
        generation, ready = self._observe_source(camera, deadline)
        if expected is not None and expected != generation:
            raise LiveError(409, "live_generation_changed")
        muxer = None
        if resource == _MASTER:
            muxer = self._muxer(camera, ready, deadline)
            if muxer is None:
                # The first on-demand request starts a muxer. Discard its bytes and
                # admit a second master only within the verified muxer's lifetime.
                self._fetch(f"/{camera}/{_MASTER}?cookieCheck=1", (_PLAYLIST_TYPE,), PLAYLIST_LIMIT, deadline)
                muxer = self._muxer(camera, ready, deadline)
                if muxer is None:
                    raise LiveError(503, "live_generation_unavailable")
        result = self._resource(camera, resource, params, deadline, generation=generation)
        lock = self._lock_generation(camera, deadline)
        try:
            if muxer is not None and self._muxer(camera, ready, deadline) != muxer:
                raise LiveError(409, "live_generation_changed")
            if self._source(camera, deadline)[0] != generation:
                raise LiveError(409, "live_generation_changed")
            write(*result)
        finally:
            lock.release()

    def _resource(self, camera, resource, params, deadline, *, generation=None):
        public = params.get("session")
        upstream = self._session(camera, public, generation=generation) if public else None
        if upstream:
            params["session"] = upstream
        elif resource == _MASTER:
            # The relay's cookie-free bootstrap emits a session in each child
            # URI. Enter it directly so no upstream redirect or cookie is used.
            params["cookieCheck"] = "1"
        suffix = "?" + "&".join(f"{key}={value}" for key, value in params.items()) if params else ""
        playlist = resource in _TAGS
        kind = _PLAYLIST_TYPE if playlist else "video/mp4"
        content_type, body = self._fetch(f"/{camera}/{resource}{suffix}", (kind,),
                                         PLAYLIST_LIMIT if playlist else MEDIA_LIMIT, deadline)
        if playlist:
            public = public or token_urlsafe(24)
            try:
                body, relay_session = _playlist(resource, body, upstream, public)
            except UnicodeError:
                raise LiveError(502, "invalid_live_response") from None
            if resource == _MASTER:
                self._session(camera, public, relay_session, generation=generation)
        return content_type, body

    def _fetch(self, path, kinds, limit, deadline, *, endpoint=None):
        deadline = min(deadline, monotonic() + FETCH_TIMEOUT)
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise LiveError(504, "live_timeout")
        port, authorization = endpoint or (self._port, self._authorization)
        connection = HTTPConnection(LOOPBACK, port, timeout=min(CONNECT_TIMEOUT, remaining))
        connection.response_class = partial(_RelayResponse, deadline=deadline)
        try:
            connection.connect()
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise TimeoutError
            connection.sock.settimeout(min(CONNECT_TIMEOUT, remaining))
            connection.request("GET", path, headers={"Authorization": authorization, "Connection": "close"})
            with connection.getresponse() as response:
                if response.status in (400, 404):
                    raise LiveError(response.status, "live_unavailable")
                content_type = response.getheader("Content-Type", "")
                if (response.status != 200 or content_type not in kinds
                        or response.getheader("Content-Encoding") not in (None, "identity")
                        or response.length is not None and response.length > limit):
                    raise LiveError(502, "invalid_live_response")
                body = response.read(limit + 1)
                if not body or len(body) > limit or response.length not in (None, 0):
                    raise LiveError(502, "invalid_live_response")
            if monotonic() >= deadline:
                raise LiveError(504, "live_timeout")
            return content_type, body
        except (OSError, HTTPException) as error:
            if monotonic() >= deadline or isinstance(error, TimeoutError):
                raise LiveError(504, "live_timeout") from None
            raise LiveError(502, "live_unavailable") from None
        finally:
            connection.close()
