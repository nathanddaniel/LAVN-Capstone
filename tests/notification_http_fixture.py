"""Disposable, loopback-only HTTP adapter for durable notification inboxes."""

from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass, field
from hmac import compare_digest
from http.cookies import CookieError, SimpleCookie
import json
from pathlib import Path
from secrets import token_urlsafe
from threading import BoundedSemaphore, Lock, Thread
from time import monotonic, monotonic_ns

import recording_http as http
from experiments.event_recipients import InboxStatus
from recording_media import AuthorizationDecision


COOKIE = "lavn_fixture_notification"
PREFIX = "/api/notification/"
POLL_MS = 600
REQUEST_SECONDS = 1
SESSION_SECONDS = 180
MAX_RESPONSE = 8192
_ASSET = Path(__file__).with_name("notification_panel.js")


@dataclass(eq=False)
class Session:
    context: object
    expires: float
    view: str
    slot: Lock = field(default_factory=Lock)


class _Handler(http._Handler):
    def _session(self):
        raw = self._header("Cookie") or ""
        try:
            cookies = SimpleCookie(raw) if len(raw) <= 4096 else {}
        except CookieError:
            cookies = {}
        value = cookies[COOKIE].value if COOKIE in cookies else ""
        return self.server.session(value)

    def _dispatch(self):
        self._check_origin()
        if self.command == "POST" and self.path == PREFIX + "session":
            value = self._header("Authorization") or ""
            if not value.startswith("Bearer "):
                raise http._ResponseError(401, "authentication_required")
            token = self.server.login(value[7:])
            cookie = f"{COOKIE}={token}; Path={PREFIX}; HttpOnly; SameSite=Strict"
            return self._json(200, {"authenticated": True}, (("Set-Cookie", cookie),))
        if self.command in ("GET", "HEAD") and self.path in self.server.assets:
            kind, data = self.server.assets[self.path]
            self._headers(200, kind, len(data))
            if self.command == "GET":
                self._write(data)
            return
        if self.command != "GET" or self.path != PREFIX + "inbox":
            raise http._ResponseError(404, "not_found")
        started = monotonic_ns()
        self.server.requests += 1
        session = self._session()
        view = self._header("X-Notification-View")
        if view is not None and view != session.view:
            raise http._ResponseError(401, "authentication_required")
        if not session.slot.acquire(blocking=False):
            raise http._ResponseError(503, "unavailable")
        try:
            # Fault tests can pause a request here. The hook never owns registry or database locks.
            if self.server.before_read is not None:
                self.server.before_read(view is not None)
            if self._session() is not session:
                raise http._ResponseError(401, "authentication_required")
            snapshot = self.server.pipeline.browse_inbox(session.context)
            if self.server.before_release is not None:
                self.server.before_release()
                if self._session() is not session:
                    raise http._ResponseError(401, "authentication_required")
                snapshot = self.server.pipeline.browse_inbox(session.context)
            if self._session() is not session:
                raise http._ResponseError(401, "authentication_required")
            if snapshot.status is not InboxStatus.READY:
                status, error = (403, "access_denied") if snapshot.status is InboxStatus.DENIED else (503, "unavailable")
                raise http._ResponseError(status, error)
            rows = [{"key": key, "camera": camera} for key, camera in snapshot.items]
            data = json.dumps({"view": session.view, "items": rows}, separators=(",", ":")).encode("ascii")
            if len(data) > MAX_RESPONSE:
                raise http._ResponseError(503, "unavailable")
            release = monotonic_ns()
            self._headers(200, "application/json", len(data))
            self._write(data)
            self.server.responses.append((session.context, view is not None, release,
                                          tuple(key for key, _ in snapshot.items), release - started, len(data)))
        finally:
            session.slot.release()


class _Server(http.RecordingHTTPServer):
    def __init__(self, pipeline, context_by_name, clock):
        # Reuse the bounded listener and deadline handling without constructing recording access.
        self._request_slots = BoundedSemaphore(http.MAX_REQUESTS)
        self._request_timeout = REQUEST_SECONDS
        http.ThreadingHTTPServer.__init__(self, (http.LOOPBACK, 0), _Handler)
        self.origin = f"http://{http.LOOPBACK}:{self.server_port}"
        self.assets = {
            "/notifications": ("text/html; charset=utf-8", b"""<!doctype html>
<title>Notifications</title><main><h1>Notifications</h1>
<p id="status" role="status">Checking notifications</p><ul id="notifications" hidden></ul>
</main><script src="/notification-panel.js"></script>"""),
            "/notification-panel.js": ("text/javascript; charset=utf-8", _ASSET.read_bytes()),
        }
        self.pipeline, self.clock = pipeline, clock
        self.before_read = None
        self.before_release = None
        self.lock = Lock()
        self.tokens = {name: token_urlsafe(32) for name in context_by_name}
        self.contexts = dict(context_by_name)
        self.sessions = {}
        self.requests = 0
        self.responses = deque(maxlen=1024)

    def _authorize(self, *_):
        return AuthorizationDecision.DENY

    def login(self, token):
        if not http._TOKEN.fullmatch(token):
            raise http._ResponseError(401, "authentication_required")
        name = next((name for name, expected in self.tokens.items() if compare_digest(expected, token)), None)
        if name is None:
            raise http._ResponseError(401, "authentication_required")
        cookie = token_urlsafe(32)
        context = self.contexts[name]
        with self.lock:
            self.sessions = {key: session for key, session in self.sessions.items()
                             if session.expires > self.clock() and session.context is not context}
            self.sessions[cookie] = Session(context, self.clock() + SESSION_SECONDS, token_urlsafe(16))
        return cookie

    def session(self, token):
        with self.lock:
            session = self.sessions.get(token) if http._TOKEN.fullmatch(token) else None
            if session is None or self.clock() >= session.expires:
                raise http._ResponseError(401, "authentication_required")
            return session

    def invalidate(self, token):
        with self.lock:
            self.sessions.pop(token, None)


@contextmanager
def serve_notifications(pipeline, contexts, *, clock=monotonic):
    if not 1 <= len(contexts) <= 8:
        raise ValueError("invalid notification session configuration")
    with _Server(pipeline, contexts, clock) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": .02}, name="fixture-notification-http")
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join(2)
            if thread.is_alive():
                raise RuntimeError("notification HTTP listener did not stop")
