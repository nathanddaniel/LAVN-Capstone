"""Loopback application adapter for disposable LAVN fixtures."""

from contextlib import contextmanager
from dataclasses import dataclass, field
from hmac import compare_digest
from http.cookies import CookieError, SimpleCookie
import json
from pathlib import Path
import re
from secrets import token_urlsafe
from stat import FILE_ATTRIBUTE_REPARSE_POINT
from threading import Lock, Thread, Timer
from time import monotonic

import recording_http as http
from recording_media import AuthorizationDecision, RecordingMediaAccess
from experiments.event_recipients import InboxStatus


COOKIE = "lavn_application"
ROUTES = ("/", "/live", "/events", "/playback", "/cameras", "/settings")
DIST = Path(__file__).resolve().parents[1] / "frontend" / "dist"
SESSION_SECONDS = 180
MAX_SESSIONS = 16
MAX_INBOX_BYTES = 8192
INBOX_SECONDS = 1
ASSET_NAME = re.compile(r"[A-Za-z0-9_-]{1,120}-[A-Za-z0-9_-]{8,16}\.(js|css|woff2|woff)")
CONTENT_TYPES = {"js": "text/javascript; charset=utf-8", "css": "text/css; charset=utf-8",
                 "woff2": "font/woff2", "woff": "font/woff"}


@dataclass(frozen=True)
class Principal:
    live: frozenset[str] = frozenset()
    recordings: http.DevelopmentGrant = http.DevelopmentGrant()
    event_cameras: frozenset[str] = frozenset()
    recipient: object = None
    inventory_admin: bool = False


@dataclass(frozen=True)
class Access:
    principal: Principal
    recordings: http.RecordingScope


@dataclass(eq=False, frozen=True)
class Session:
    name: str
    expires: float
    view: str
    inbox_slot: Lock = field(default_factory=Lock)


def _linked(path):
    return path.is_symlink() or bool(getattr(path.lstat(), "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT)


def _build_assets(dist):
    index, directory = dist / "index.html", dist / "assets"
    if any(_linked(path) for path in (dist, index, directory)):
        raise ValueError("linked frontend build output")
    if not index.is_file() or index.stat().st_size > 32_768:
        raise ValueError("invalid frontend index")
    html = index.read_bytes()
    assets = {route: ("text/html; charset=utf-8", html) for route in ROUTES}
    files = sorted(directory.iterdir())
    if not 1 <= len(files) <= 64:
        raise ValueError("invalid frontend asset count")
    for file in files:
        match = ASSET_NAME.fullmatch(file.name)
        if (not match or _linked(file) or not file.is_file() or file.stat().st_size > 2_000_000):
            raise ValueError("unexpected frontend build output")
        assets["/assets/" + file.name] = (CONTENT_TYPES[match[1]], file.read_bytes())
    return assets


class ApplicationServer(http.RecordingHTTPServer):
    def __init__(self, catalog, live, pipeline, principals, *, dist, clock, camera_labels):
        if not 1 <= len(principals) <= 8:
            raise ValueError("invalid application principal count")
        self.catalog, self.live, self.pipeline, self.clock = catalog, live, pipeline, clock
        self.camera_labels = {}
        for camera, (label, zone) in (camera_labels or {}).items():
            catalog._check_camera(camera)
            if any(not isinstance(value, str) or not 1 <= len(value) <= 64 for value in (label, zone)):
                raise ValueError("invalid fixture camera label")
            self.camera_labels[camera] = (label, zone)
        self.lock = Lock()
        self.tokens = {name: token_urlsafe(32) for name in principals}
        self.sessions = {}
        self.access = {}
        for name, principal in principals.items():
            self.set_access(name, principal)
        if live is not None:
            for camera in live.cameras:
                catalog._check_camera(camera)
        self.media = RecordingMediaAccess(catalog, authorize=self._authorize)
        self.assets = _build_assets(dist)
        if live is not None and live.cameras:
            self.assets["/live-runtime.js"] = ("text/javascript; charset=utf-8", live.runtime())
        self._bind_loopback(_Handler, 0, http._REQUEST_TIMEOUT)

    def set_access(self, name, principal):
        """Replace fixture policy. Protected reads resolve it again on release."""
        if name not in self.tokens:
            raise ValueError("unknown fixture principal")
        if principal is not None:
            principal = Principal(frozenset(principal.live), principal.recordings,
                                  frozenset(principal.event_cameras), principal.recipient, principal.inventory_admin)
            for camera in principal.live | principal.event_cameras:
                self.catalog._check_camera(camera)
            scope = http.RecordingScope(self.catalog, principal.recordings)
        with self.lock:
            if principal is None:
                self.access.pop(name, None)
                self.sessions = {key: item for key, item in self.sessions.items() if item.name != name}
            else:
                self.access[name] = Access(principal, scope)

    def login(self, authorization, previous):
        token = authorization.removeprefix("Bearer ")
        if not authorization.startswith("Bearer ") or not http._TOKEN.fullmatch(token):
            raise http._ResponseError(401, "authentication_required")
        name = next((name for name, expected in self.tokens.items() if compare_digest(expected, token)), None)
        with self.lock:
            if name not in self.access:
                raise http._ResponseError(401, "authentication_required")
            now = self.clock()
            self.sessions = {key: item for key, item in self.sessions.items() if item.expires > now and key != previous}
            if len(self.sessions) >= MAX_SESSIONS:
                raise http._ResponseError(503, "session_capacity")
            cookie = token_urlsafe(32)
            session = Session(name, now + SESSION_SECONDS, token_urlsafe(16))
            self.sessions[cookie] = session
            return cookie, session

    def invalidate(self, cookie):
        with self.lock:
            self.sessions.pop(cookie, None)

    def resolve(self, cookie, expected=None):
        with self.lock:
            session = self.sessions.get(cookie)
            if (session is None or self.clock() >= session.expires
                    or expected is not None and session is not expected or session.name not in self.access):
                raise http._ResponseError(401, "authentication_required")
            return session, self.access[session.name]

    def _authorize(self, context, identity, operation):
        try:
            cookie, session = context
            _, access = self.resolve(cookie, session)
        except (TypeError, ValueError, http._ResponseError):
            return AuthorizationDecision.DENY
        if operation == "read_recording" and access.recordings.grant.permits(identity):
            return AuthorizationDecision.ALLOW
        return AuthorizationDecision.DENY


class _Handler(http._Handler):
    require_live_generation = True

    def _content_policy(self, live_page):
        policy = super()._content_policy(live_page)
        if live_page:
            return policy.replace("style-src 'unsafe-inline'", "style-src 'self' 'unsafe-inline'") + "; font-src 'self'"
        return policy

    def _cookie(self):
        raw = self._header("Cookie") or ""
        try:
            cookies = SimpleCookie(raw) if len(raw) <= 4096 else {}
        except CookieError:
            cookies = {}
        token = cookies[COOKIE].value if COOKIE in cookies else ""
        return token if http._TOKEN.fullmatch(token) else ""

    def _login(self):
        token, session = self.server.login(self._header("Authorization") or "", self._cookie())
        cookie = f"{COOKIE}={token}; Path=/api/; HttpOnly; SameSite=Strict; Max-Age={SESSION_SECONDS}"
        self._json(200, {"view": session.view}, (("Set-Cookie", cookie),))

    def _authenticated_context(self):
        token = self._cookie()
        session, _ = self.server.resolve(token)
        view = self._header("X-Application-View")
        if view is not None and session.view != view:
            raise http._ResponseError(401, "authentication_required")
        return token, session

    def _access(self, context):
        return self.server.resolve(*context)[1]

    def _recording_scope(self, context):
        return self._access(context).recordings

    def _require_recording_grant(self, context, identity):
        if not self._recording_scope(context).grant.permits(identity):
            raise http._ResponseError(403, "access_denied")

    def _require_live_grant(self, context, camera):
        if camera not in self._access(context).principal.live:
            raise http._ResponseError(403, "access_denied")

    def _inventory(self, context):
        access = self._access(context)
        principal = access.principal
        live = self.server.live
        if live is None:
            raise http._ResponseError(503, "live_unavailable")
        cameras = sorted(principal.live.intersection(live.cameras))
        labels = {}
        for camera in cameras:
            label, zone = self.server.camera_labels.get(camera, (camera, "Other"))
            labels[camera] = {"label": label, "zone": zone}
        if self._access(context) is not access:
            raise http._ResponseError(403, "access_denied")
        self._json(200, {"cameras": cameras, "playback": sorted(set(cameras).intersection(access.recordings.camera_ids)),
                         "labels": labels,
                         "emptySystem": bool(principal.inventory_admin and not live.cameras)})

    def _inbox(self, context):
        access = self._access(context)
        principal = access.principal
        if principal.recipient is None:
            raise http._ResponseError(403, "access_denied")
        session = context[1]
        if self.server.pipeline is None or not session.inbox_slot.acquire(blocking=False):
            raise http._ResponseError(503, "inbox_unavailable")
        self._deadline -= self.server._request_timeout - INBOX_SECONDS
        timer = Timer(max(0, self._deadline - monotonic()), http._disconnect, (self.connection,))
        timer.daemon = True
        try:
            timer.start()
            snapshot = self.server.pipeline.browse_inbox(principal.recipient)
            if self._access(context) is not access or snapshot.status is InboxStatus.DENIED:
                raise http._ResponseError(403, "access_denied")
            if snapshot.status is not InboxStatus.READY:
                raise http._ResponseError(503, "inbox_unavailable")
            items = [{"key": key, "camera": camera, "label": self.server.camera_labels.get(camera, (camera, "Other"))[0]}
                     for key, camera in snapshot.items
                     if camera in principal.event_cameras]
            payload = json.dumps({"view": session.view, "items": items}, separators=(",", ":")).encode("ascii")
            if len(payload) > MAX_INBOX_BYTES:
                raise http._ResponseError(503, "inbox_unavailable")
            if self._access(context) is not access:
                raise http._ResponseError(403, "access_denied")
            self._headers(200, "application/json", len(payload))
            self._write(payload)
        finally:
            timer.cancel()
            if timer.ident is not None:
                timer.join()
            session.inbox_slot.release()

    def _dispatch(self):
        self._check_origin()
        if (not self.path.startswith("/") or self.path.startswith("//") or "#" in self.path
                or len(self.path) > 2048 or not self.path.isascii()):
            raise http._ResponseError(400, "invalid_request")
        if self.command == "POST":
            if self.path == "/api/session":
                return self._login()
            if self.path == "/api/session/logout":
                self.server.invalidate(self._cookie())
                cookie = f"{COOKIE}=; Path=/api/; HttpOnly; SameSite=Strict; Max-Age=0"
                return self._json(200, {"authenticated": False}, (("Set-Cookie", cookie),))
            raise http._ResponseError(404, "not_found")
        if self.path in self.server.assets:
            kind, data = self.server.assets[self.path]
            self._headers(200, kind, len(data), live_page=self.path in ROUTES)
            if self.command == "GET":
                self._write(data)
            return
        if self.path.startswith("/assets/"):
            raise http._ResponseError(404, "not_found")
        if self.path == "/api/session":
            return self._json(200, {"view": self._authenticated_context()[1].view})
        if self.path == "/api/live/cameras":
            return self._inventory(self._authenticated_context())
        if self.path == "/api/notification/inbox" and self.command == "GET":
            return self._inbox(self._authenticated_context())
        if self.path.split("?", 1)[0] in ("/api/live", "/api/live/"):
            raise http._ResponseError(404, "not_found")
        return super()._dispatch()


@contextmanager
def serve_application(catalog, live, pipeline, principals, *, dist=DIST, clock=monotonic, camera_labels=None):
    with ApplicationServer(catalog, live, pipeline, principals, dist=dist, clock=clock,
                           camera_labels=camera_labels) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": .02}, name="fixture-application-http")
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join(2)
            if thread.is_alive():
                raise RuntimeError("application HTTP listener did not stop")
