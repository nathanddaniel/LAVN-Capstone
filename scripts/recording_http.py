"""Loopback development browsing, recording delivery, and optional live HLS."""

import argparse
from base64 import b64decode, urlsafe_b64encode
from dataclasses import dataclass
from getpass import GetPassWarning, getpass
from hmac import compare_digest, digest
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
from secrets import token_bytes, token_urlsafe
from socket import SHUT_RDWR
from threading import BoundedSemaphore, Timer
from time import monotonic
from urllib.parse import parse_qs, urlsplit
import warnings

from live_hls import LiveError
import recording_catalog as catalog
import recording_media as media
from recording_index import SegmentId
from recording_metadata import RecordingSession


LOOPBACK = "127.0.0.1"
MAX_REQUESTS = 8
MAX_PAGE = 20
CHUNK_BYTES = 64 * 1024
_IDLE_TIMEOUT = 3.0
_REQUEST_TIMEOUT = 20.0
_COOKIE = "lavn_development"
_TOKEN = re.compile(r"[A-Za-z0-9_-]{32,128}")
_DECIMAL = re.compile(r"0|[1-9][0-9]{0,17}")
_RANGE = re.compile(r"bytes=([0-9]{0,20})-([0-9]{0,20})", re.ASCII | re.IGNORECASE)
_LIVE_CAMERA = re.compile(r"[A-Za-z0-9_-]{1,128}")
_CSP = ("default-src 'none'; script-src 'self'; style-src 'unsafe-inline'; connect-src 'self'; "
        "media-src 'self'{media}; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")


@dataclass(frozen=True)
class DevelopmentGrant:
    """Grant whole cameras, exact recordings, or both through trusted configuration."""
    cameras: frozenset[str] = frozenset()
    recordings: frozenset[SegmentId] = frozenset()

    def permits(self, identity):
        return identity.camera_id in self.cameras or identity in self.recordings

    def permits_live(self, camera):
        return camera in self.cameras


class _ResponseError(Exception):
    def __init__(self, status, code, headers=()):
        super().__init__(code)
        self.status, self.code, self.headers = status, code, headers


def _single_range(value, size):
    if value is None:
        return 0, size, False
    unavailable = (("Content-Range", f"bytes */{size}"),)
    if "," in value:
        raise _ResponseError(416, "multiple_ranges_unsupported", unavailable)
    if "=" in value and not value.lower().startswith("bytes="):
        raise _ResponseError(416, "range_unit_unsupported", unavailable)
    match = _RANGE.fullmatch(value)
    if not match or not any(match.groups()):
        raise _ResponseError(400, "malformed_range")
    first, last = match.groups()
    if first:
        start, end = int(first), int(last) + 1 if last else size
    else:
        start, end = max(0, size - int(last)), size
    end = min(end, size)
    if start >= end:
        raise _ResponseError(416, "range_unsatisfiable", unavailable)
    return start, end, True


def _public_entry(item):
    identity, interval, capture = item.identity, item.media, item.capture
    return {
        "identity": {"camera_id": identity.camera_id, "session_id": identity.session_id,
                     "segment_seq": str(identity.segment_seq)},
        "duration_us": item.duration_us,
        "session_media": None if interval is None else {"start_us": interval.start_us, "end_us": interval.end_us},
        "validation": item.validation.value,
        "capture": {"confidence": capture.confidence.value, "provenance": capture.provenance.value,
                    "start_utc_us": capture.start_utc_us, "end_utc_us": capture.end_utc_us},
        "published_utc_us": item.published_utc_us,
    }


def _public_session(session):
    return {"camera_id": session.camera_id, "session_id": session.session_id}


def _page_parameters(query):
    parameters = parse_qs(query, keep_blank_values=True, strict_parsing=True, max_num_fields=2)
    if any(key not in ("limit", "cursor") or len(values) != 1 for key, values in parameters.items()):
        raise _ResponseError(400, "invalid_request")
    limit, = parameters.get("limit", [str(MAX_PAGE)])
    cursor, = parameters.get("cursor", [None])
    if not _DECIMAL.fullmatch(limit) or not 1 <= int(limit) <= MAX_PAGE:
        raise _ResponseError(400, "invalid_page_limit")
    return int(limit), cursor


_ERRORS = {
    catalog.InvalidArgument: (400, "invalid_request"),
    catalog.InvalidCursor: (400, "invalid_cursor"),
    media.InvalidMediaIdentity: (400, "invalid_identity"),
    media.MediaAuthorizationDenied: (403, "access_denied"),
    media.MediaAuthorizationUnavailable: (401, "authentication_required"),
    media.RecordingNotIndexed: (404, "recording_not_indexed"),
    media.RecordingMissing: (404, "recording_missing"),
    media.RecordingInvalid: (409, "recording_invalid"),
    media.RecordingUnverified: (409, "recording_unverified"),
    media.RecordingChanged: (409, "recording_changed"),
    media.RecordingProvenanceUnavailable: (409, "recording_provenance_unavailable"),
    media.UnsafeMediaLocation: (409, "unsafe_recording_location"),
    media.MediaResourceLimit: (503, "media_busy"),
    media.MediaDeletionReserved: (503, "media_busy"),
    catalog.CatalogBusy: (503, "catalog_busy"),
    media.MediaCatalogBusy: (503, "catalog_busy"),
    catalog.QueryBudgetExceeded: (503, "catalog_timeout"),
    media.MediaCatalogTimeout: (503, "catalog_timeout"),
}


def _disconnect(connection):
    try:
        connection.shutdown(SHUT_RDWR)
    except OSError:
        pass


class RecordingScope:
    """Bounded catalog discovery for one trusted set of recording grants."""

    def __init__(self, recording_catalog, grant):
        self.catalog = recording_catalog
        self.grant = DevelopmentGrant(frozenset(grant.cameras), frozenset(grant.recordings))
        self.camera_ids = tuple(sorted(self.grant.cameras | {identity.camera_id for identity in self.grant.recordings}))
        for camera in self.camera_ids:
            self.catalog._check_camera(camera)
        self.restricted = {
            camera: tuple(sorted((item for item in self.grant.recordings if item.camera_id == camera),
                                 key=lambda item: (item.session_id, item.segment_seq), reverse=True))
            for camera in self.camera_ids if camera not in self.grant.cameras
        }
        self.restricted_sessions = {}
        for camera, identities in self.restricted.items():
            sessions = {}
            for identity in identities:
                sessions.setdefault(identity.session_id, []).append(identity)
            self.restricted_sessions[camera] = sessions
        self._restricted_session_ids = {camera: tuple(sessions) for camera, sessions in self.restricted_sessions.items()}
        self._cursor_key = token_bytes(32)

    def encode_cursor(self, scope, position):
        payload = json.dumps([scope, position], separators=(",", ":")).encode("ascii")
        tag = digest(self._cursor_key, payload, "sha256")
        return urlsafe_b64encode(tag + payload).decode("ascii").rstrip("=")

    def decode_cursor(self, scope, cursor):
        if cursor is None:
            return None
        if not 1 <= len(cursor) <= 1600 or not cursor.isascii():
            raise _ResponseError(400, "invalid_cursor")
        try:
            raw = b64decode(cursor + "=" * (-len(cursor) % 4), altchars=b"-_", validate=True)
            tag, payload = raw[:32], raw[32:]
            if (urlsafe_b64encode(raw).decode("ascii").rstrip("=") != cursor
                    or not compare_digest(tag, digest(self._cursor_key, payload, "sha256"))):
                raise ValueError
            saved_scope, position = json.loads(payload)
            if saved_scope != scope:
                raise ValueError
        except ValueError:
            raise _ResponseError(400, "invalid_cursor") from None
        return position

    def restricted_session_page(self, camera, limit, position):
        """Check only approved identities, with at most one page of row lookups."""
        groups = self.restricted_sessions[camera]
        sessions = self._restricted_session_ids[camera]
        group, member = position if position is not None else (0, 0)
        items = []
        for _ in range(MAX_PAGE):
            if group == len(sessions) or len(items) == limit:
                break
            session = sessions[group]
            identities = groups[session]
            present = self.catalog.get_recording(identities[member]).entry is not None
            if present:
                items.append(catalog.SessionRef(camera, session))
            member += 1
            if present or member == len(identities):
                group, member = group + 1, 0
        return items, [group, member] if group < len(sessions) else None


class RecordingHTTPServer(ThreadingHTTPServer, RecordingScope):
    """Development adapter. The host supplies the catalog, grants, and token."""

    request_queue_size = MAX_REQUESTS
    daemon_threads = False

    def __init__(self, recording_catalog, grant, token, *, port=0, request_timeout=_REQUEST_TIMEOUT, live=None):
        if (not isinstance(grant, DevelopmentGrant) or not isinstance(token, str)
                or not _TOKEN.fullmatch(token) or not 0 < request_timeout <= _REQUEST_TIMEOUT):
            raise ValueError("invalid local development settings")
        RecordingScope.__init__(self, recording_catalog, grant)
        if not self.camera_ids:
            raise ValueError("at least one camera or recording grant is required")
        self._login_token = token
        self._session_token = token_urlsafe(32)
        self._context = object()
        self.media = media.RecordingMediaAccess(recording_catalog, authorize=self._authorize)
        assets = Path(__file__).with_name("recording_http_ui")
        self.assets = {"/": ("text/html; charset=utf-8", (assets / "index.html").read_bytes()),
                       "/playback.js": ("text/javascript; charset=utf-8", (assets / "playback.js").read_bytes())}
        self.live = live
        if live is not None:
            for camera in live.cameras:
                self.catalog._check_camera(camera)
            experiment = Path(__file__).resolve().parents[1] / "experiments"
            authorized = experiment / "authorized_live"
            self.assets.update({
                "/live": ("text/html; charset=utf-8", (authorized / "index.html").read_bytes()),
                "/live-auth.js": ("text/javascript; charset=utf-8", (authorized / "auth.js").read_bytes()),
                "/live-player.js": ("text/javascript; charset=utf-8",
                                    (experiment / "live_hls" / "viewer.js").read_bytes()),
                "/live-runtime.js": ("text/javascript; charset=utf-8", live.runtime()),
            })
        self._bind_loopback(_Handler, port, request_timeout)

    def _bind_loopback(self, handler, port, request_timeout):
        self._request_slots = BoundedSemaphore(MAX_REQUESTS)
        self._request_timeout = request_timeout
        ThreadingHTTPServer.__init__(self, (LOOPBACK, port), handler)
        self.origin = f"http://{LOOPBACK}:{self.server_port}"

    def _authorize(self, context, identity, operation):
        if context is self._context and operation == "read_recording" and self.grant.permits(identity):
            return media.AuthorizationDecision.ALLOW
        return media.AuthorizationDecision.DENY

    def process_request(self, request, client_address):
        if not self._request_slots.acquire(blocking=False):
            try:
                request.settimeout(0.1)
                # Consume the first buffered bytes so an ordinary request
                # does not lose its overload response to a TCP reset on close.
                request.recv(4096)
                request.sendall(b"HTTP/1.0 503 Service Unavailable\r\nConnection: close\r\nContent-Length: 0\r\n\r\n")
            except OSError:
                pass
            finally:
                self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._request_slots.release()
            raise

    def process_request_thread(self, request, client_address):
        timer = Timer(self._request_timeout, _disconnect, (request,))
        timer.daemon = True
        try:
            timer.start()
            request.settimeout(_IDLE_TIMEOUT)
            super().process_request_thread(request, client_address)
        finally:
            timer.cancel()
            if timer.ident is not None:
                timer.join()
            self._request_slots.release()

    def handle_error(self, request, client_address):
        # Base socketserver tracebacks can include sensitive request data.
        pass


class _Handler(BaseHTTPRequestHandler):
    server_version = "LAVN"
    sys_version = ""
    require_live_generation = False

    def setup(self):
        super().setup()
        self._committed = False
        self._deadline = monotonic() + self.server._request_timeout

    def log_message(self, *_):
        pass

    def send_error(self, code, message=None, explain=None):
        self._json(code, {"error": "invalid_http_request"} if code < 500 else {"error": "request_failed"})

    def _limit_write(self):
        remaining = self._deadline - monotonic()
        if remaining <= 0:
            raise TimeoutError
        self.connection.settimeout(min(_IDLE_TIMEOUT, remaining))

    def _write(self, data):
        self._limit_write()
        self.wfile.write(data)

    def _headers(self, status, kind, size, extra=(), *, live_page=False):
        self._limit_write()
        self._committed = True
        self.close_connection = True
        self.send_response(status)
        for name, value in (
            ("Content-Type", kind), ("Content-Length", str(size)), ("Cache-Control", "no-store"),
            ("Connection", "close"), ("X-Content-Type-Options", "nosniff"),
            ("Cross-Origin-Resource-Policy", "same-origin"), ("Referrer-Policy", "no-referrer"),
            ("Content-Security-Policy", self._content_policy(live_page)),
            *extra,
        ):
            self.send_header(name, value)
        self.end_headers()

    def _content_policy(self, live_page):
        return _CSP.format(media=" blob:" if live_page else "")

    def _json(self, status, value, extra=()):
        data = json.dumps(value, separators=(",", ":")).encode("ascii")
        self._headers(status, "application/json", len(data), extra)
        if self.command != "HEAD":
            self._write(data)

    def _header(self, name):
        values = self.headers.get_all(name, ())
        if len(values) > 1:
            raise _ResponseError(400, "invalid_request")
        return values[0] if values else None

    def _check_origin(self):
        origin = self._header("Origin")
        if (self._header("Host") != self.server.origin.removeprefix("http://")
                or origin not in (None, self.server.origin)
                or self._header("Sec-Fetch-Site") not in (None, "none", "same-origin")
                or self.command == "POST" and origin != self.server.origin):
            raise _ResponseError(403, "origin_denied")
        if self._header("Transfer-Encoding") is not None or self._header("Content-Length") not in (None, "0"):
            raise _ResponseError(400, "unexpected_request_body")

    def _login(self):
        authorization = self._header("Authorization") or ""
        token = authorization.removeprefix("Bearer ")
        if (not authorization.startswith("Bearer ") or not _TOKEN.fullmatch(token)
                or not compare_digest(token, self.server._login_token)):
            raise _ResponseError(401, "authentication_required")
        value = f"{_COOKIE}={self.server._session_token}; Path=/api/; HttpOnly; SameSite=Strict"
        self._json(200, {"authenticated": True}, (("Set-Cookie", value),))

    def _authenticated_context(self):
        raw = self._header("Cookie") or ""
        try:
            cookies = SimpleCookie(raw) if len(raw) <= 4096 else {}
        except CookieError:
            cookies = {}
        value = cookies[_COOKIE].value if _COOKIE in cookies else ""
        if not _TOKEN.fullmatch(value) or not compare_digest(value, self.server._session_token):
            raise _ResponseError(401, "authentication_required")
        return self.server._context

    def _recording_scope(self, context):
        return self.server

    def _list(self, operation, camera, query, context, session_id=None):
        recordings = self._recording_scope(context)
        if camera not in recordings.camera_ids:
            raise _ResponseError(403, "access_denied")
        whole_camera = camera in recordings.grant.cameras
        if session_id is not None:
            try:
                RecordingSession(camera, session_id)
            except ValueError:
                raise _ResponseError(400, "invalid_identity") from None
            if not whole_camera and session_id not in recordings.restricted_sessions[camera]:
                raise _ResponseError(403, "access_denied")
        limit, cursor = _page_parameters(query)
        scope = [operation, camera, session_id, whole_camera]
        position = recordings.decode_cursor(scope, cursor)
        if whole_camera:
            options = catalog.PageRequest(limit, position)
            if operation == "sessions":
                page = self.server.catalog.list_sessions(camera, page=options)
            elif operation == "segments":
                page = self.server.catalog.list_segments(catalog.SessionRef(camera, session_id), page=options)
            else:
                page = self.server.catalog.list_recordings(camera, page=options)
            entries, continuation = page.items, page.next_cursor
        elif operation == "sessions":
            entries, continuation = recordings.restricted_session_page(camera, limit, position)
        else:
            allowed = (recordings.restricted[camera] if session_id is None
                       else recordings.restricted_sessions[camera][session_id])
            start = position if position is not None else 0
            end = start + limit
            entries = (self.server.catalog.get_recording(identity).entry for identity in allowed[start:end])
            continuation = end if end < len(allowed) else None
        next_cursor = None if continuation is None else recordings.encode_cursor(scope, continuation)
        serialize = _public_session if operation == "sessions" else _public_entry
        items = [serialize(item) for item in entries if item is not None]
        if self._recording_scope(context) is not recordings:
            raise _ResponseError(403, "access_denied")
        self._json(200, {"items": items, "next_cursor": next_cursor})

    def _deliver(self, parts, context):
        camera, session, sequence = parts
        if camera not in self._recording_scope(context).camera_ids:
            raise _ResponseError(403, "access_denied")
        if not _DECIMAL.fullmatch(sequence):
            raise _ResponseError(400, "invalid_identity")
        try:
            identity = SegmentId(camera, session, int(sequence))
        except ValueError:
            raise _ResponseError(400, "invalid_identity") from None
        with self.server.media.open_recording(identity, context) as opened, opened._borrow_media() as (stream, size):
            value = self._header("Range") if self.command == "GET" and self._header("If-Range") is None else None
            start, end, partial = _single_range(value, size)
            extra = [("Accept-Ranges", "bytes")]
            if partial:
                extra.append(("Content-Range", f"bytes {start}-{end - 1}/{size}"))
            stream.seek(start)
            opened._check_open_snapshot()
            self._require_recording_grant(context, identity)
            self._headers(206 if partial else 200, "video/mp4", end - start, extra)
            if self.command == "GET":
                remaining = end - start
                while remaining:
                    chunk = stream.read(min(CHUNK_BYTES, remaining))
                    if not chunk:
                        raise media.RecordingChanged("recording changed during delivery")
                    opened._check_open_snapshot()
                    self._require_recording_grant(context, identity)
                    self._write(chunk)
                    remaining -= len(chunk)

    def _require_recording_grant(self, context, identity):
        pass  # The fixed development grant was checked by managed media access.

    def _live_cameras(self, context):
        return sorted(camera for camera in self.server.live.cameras if self.server.grant.permits_live(camera))

    def _live(self, parts, target, context):
        if self.server.live is None:
            raise _ResponseError(404, "not_found")
        raw = self.requestline.split()[1]
        if raw != self.path or not raw.isascii() or "#" in raw or raw.endswith("?"):
            raise _ResponseError(400, "invalid_live_request")
        if len(parts) == 3 and not target.query:
            return self._json(200, {"cameras": self._live_cameras(context)})
        if len(parts) != 5 or not _LIVE_CAMERA.fullmatch(parts[3]):
            raise _ResponseError(400, "invalid_live_request")
        camera, resource = parts[3:]
        self._require_live_grant(context, camera)
        if self.command != "GET":
            raise _ResponseError(405, "method_not_allowed", (("Allow", "GET"),))
        if self._header("Range") is not None:
            raise _ResponseError(400, "live_range_unsupported")
        live = self.server.live
        if self.require_live_generation and not live.generation_enabled:
            raise _ResponseError(503, "live_generation_unavailable")
        if self.require_live_generation and resource == "generation":
            if target.query:
                raise _ResponseError(400, "invalid_live_request")
            generation = live.generation(camera, self._deadline)
            self._require_live_grant(self._authenticated_context(), camera)
            return self._json(200, {"generation": generation})

        def write(kind, body):
            # A blocking playlist reload can outlast the admission decision.
            self._require_live_grant(self._authenticated_context(), camera)
            self._headers(200, kind, len(body))
            self._write(body)

        live.deliver(camera, resource, target.query, self._deadline, write)

    def _require_live_grant(self, context, camera):
        if context is not self.server._context or not self.server.grant.permits_live(camera):
            raise _ResponseError(403, "access_denied")

    def _dispatch(self):
        self._check_origin()
        if len(self.path) > 2048 or not self.path.startswith("/") or self.path.startswith("//"):
            raise _ResponseError(400, "invalid_request")
        target = urlsplit(self.path)
        if target.scheme or target.netloc or target.fragment:
            raise _ResponseError(400, "invalid_request")
        if self.command == "POST":
            if target.path != "/api/session" or target.query:
                raise _ResponseError(404, "not_found")
            return self._login()
        if target.path in self.server.assets and not target.query:
            kind, data = self.server.assets[target.path]
            self._headers(200, kind, len(data), live_page=target.path == "/live")
            if self.command != "HEAD":
                self._write(data)
            return
        context = self._authenticated_context()
        parts = target.path.split("/")
        if target.path == "/api/cameras" and not target.query:
            self._json(200, {"cameras": self._recording_scope(context).camera_ids})
        elif len(parts) == 5 and parts[1:3] == ["api", "cameras"] and parts[4] in ("recordings", "sessions"):
            self._list(parts[4], parts[3], target.query, context)
        elif (len(parts) == 7 and parts[1:3] == ["api", "cameras"] and parts[4] == "sessions"
              and parts[6] == "segments"):
            self._list("segments", parts[3], target.query, context, session_id=parts[5])
        elif len(parts) == 6 and parts[1:3] == ["api", "media"] and not target.query:
            self._deliver(parts[3:], context)
        elif parts[1:3] == ["api", "live"]:
            self._live(parts, target, context)
        else:
            raise _ResponseError(404, "not_found")

    def do_GET(self):
        try:
            self._dispatch()
        except (_ResponseError, LiveError) as error:
            if not self._committed:
                self._json(error.status, {"error": error.code}, getattr(error, "headers", ()))
        except (catalog.CatalogError, media.MediaAccessError) as error:
            if not self._committed:
                status, label = _ERRORS.get(type(error), (503, "recording_unavailable"))
                self._json(status, {"error": label})
        except ValueError:
            if not self._committed:
                self._json(400, {"error": "invalid_request"})
        except OSError:
            if not self._committed:
                self._json(503, {"error": "recording_unavailable"})

    do_HEAD = do_POST = do_GET


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--camera", action="append", default=[], help="grant browsing and access to this camera")
    parser.add_argument("--recording", nargs=3, action="append", default=[], metavar=("CAMERA", "SESSION", "SEQ"),
                        help="grant one canonical recording")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    try:
        grant = DevelopmentGrant(frozenset(args.camera),
                                 frozenset(SegmentId(camera, session, int(seq)) for camera, session, seq in args.recording))
        with warnings.catch_warnings():
            warnings.simplefilter("error", GetPassWarning)
            token = getpass("Local development token (32–128 URL-safe characters): ")
        with RecordingHTTPServer(catalog.RecordingCatalog(args.root), grant, token, port=args.port) as server:
            print(f"LAVN development playback at {server.origin}/", flush=True)
            server.serve_forever()
    except (catalog.CatalogError, GetPassWarning, OSError, ValueError):
        parser.exit(1, "Local playback could not start. Check the archive, grants, token, and port.\n")
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
