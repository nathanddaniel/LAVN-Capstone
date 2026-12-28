"""Loopback-only development browsing and delivery of authorized recordings."""

import argparse
from dataclasses import dataclass
from getpass import GetPassWarning, getpass
from hmac import compare_digest
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
from secrets import token_urlsafe
from socket import SHUT_RDWR
from threading import BoundedSemaphore, Timer
from time import monotonic
from urllib.parse import parse_qs, urlsplit
import warnings

import recording_catalog as catalog
import recording_media as media
from recording_index import SegmentId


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


@dataclass(frozen=True)
class DevelopmentGrant:
    """Grant whole cameras, exact recordings, or both through trusted configuration."""
    cameras: frozenset[str] = frozenset()
    recordings: frozenset[SegmentId] = frozenset()

    def permits(self, identity):
        return identity.camera_id in self.cameras or identity in self.recordings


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


class RecordingHTTPServer(ThreadingHTTPServer):
    """Development adapter. The host supplies the catalog, grants, and token."""

    request_queue_size = MAX_REQUESTS
    daemon_threads = False

    def __init__(self, recording_catalog, grant, token, *, port=0, request_timeout=_REQUEST_TIMEOUT):
        if (not isinstance(grant, DevelopmentGrant) or not isinstance(token, str)
                or not _TOKEN.fullmatch(token) or not 0 < request_timeout <= _REQUEST_TIMEOUT):
            raise ValueError("invalid local development settings")
        self.catalog = recording_catalog
        self.grant = DevelopmentGrant(frozenset(grant.cameras), frozenset(grant.recordings))
        self.camera_ids = tuple(sorted(self.grant.cameras | {identity.camera_id for identity in self.grant.recordings}))
        if not self.camera_ids:
            raise ValueError("at least one camera or recording grant is required")
        for camera in self.camera_ids:
            self.catalog._check_camera(camera)
        self.restricted = {
            camera: tuple(sorted((item for item in self.grant.recordings if item.camera_id == camera),
                                 key=lambda item: (item.session_id, item.segment_seq), reverse=True))
            for camera in self.camera_ids if camera not in self.grant.cameras
        }
        self._login_token = token
        self._session_token = token_urlsafe(32)
        self._context = object()
        self._request_slots = BoundedSemaphore(MAX_REQUESTS)
        self._request_timeout = request_timeout
        self.media = media.RecordingMediaAccess(recording_catalog, authorize=self._authorize)
        assets = Path(__file__).with_name("recording_http_ui")
        self.assets = {"/": ("text/html; charset=utf-8", (assets / "index.html").read_bytes()),
                       "/playback.js": ("text/javascript; charset=utf-8", (assets / "playback.js").read_bytes())}
        super().__init__((LOOPBACK, port), _Handler)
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

    def _headers(self, status, kind, size, extra=()):
        self._limit_write()
        self._committed = True
        self.close_connection = True
        self.send_response(status)
        for name, value in (
            ("Content-Type", kind), ("Content-Length", str(size)), ("Cache-Control", "no-store"),
            ("Connection", "close"), ("X-Content-Type-Options", "nosniff"),
            ("Cross-Origin-Resource-Policy", "same-origin"), ("Referrer-Policy", "no-referrer"),
            ("Content-Security-Policy", "default-src 'none'; script-src 'self'; style-src 'unsafe-inline'; "
             "connect-src 'self'; media-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"),
            *extra,
        ):
            self.send_header(name, value)
        self.end_headers()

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

    def _list(self, camera, query):
        if camera not in self.server.camera_ids:
            raise _ResponseError(403, "access_denied")
        parameters = parse_qs(query, keep_blank_values=True, strict_parsing=True, max_num_fields=2)
        if any(key not in ("limit", "cursor") or len(values) != 1 for key, values in parameters.items()):
            raise _ResponseError(400, "invalid_request")
        limit, = parameters.get("limit", [str(MAX_PAGE)])
        cursor, = parameters.get("cursor", [None])
        if not _DECIMAL.fullmatch(limit) or not 1 <= int(limit) <= MAX_PAGE:
            raise _ResponseError(400, "invalid_page_limit")
        limit = int(limit)
        if camera in self.server.grant.cameras:
            page = self.server.catalog.list_recordings(camera, page=catalog.PageRequest(limit, cursor))
            entries, next_cursor = page.items, page.next_cursor
        else:
            allowed = self.server.restricted[camera]
            offset = cursor if cursor is not None else "0"
            if not _DECIMAL.fullmatch(offset) or int(offset) >= len(allowed):
                raise _ResponseError(400, "invalid_cursor")
            start, end = int(offset), int(offset) + limit
            entries = (self.server.catalog.get_recording(identity).entry for identity in allowed[start:end])
            next_cursor = str(end) if end < len(allowed) else None
        self._json(200, {"items": [_public_entry(item) for item in entries if item is not None],
                         "next_cursor": next_cursor})

    def _deliver(self, parts, context):
        camera, session, sequence = parts
        if camera not in self.server.camera_ids:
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
            self._headers(206 if partial else 200, "video/mp4", end - start, extra)
            if self.command == "GET":
                remaining = end - start
                while remaining:
                    chunk = stream.read(min(CHUNK_BYTES, remaining))
                    if not chunk:
                        raise media.RecordingChanged("recording changed during delivery")
                    opened._check_open_snapshot()
                    self._write(chunk)
                    remaining -= len(chunk)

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
            self._headers(200, kind, len(data))
            if self.command != "HEAD":
                self._write(data)
            return
        context = self._authenticated_context()
        parts = target.path.split("/")
        if target.path == "/api/cameras" and not target.query:
            self._json(200, {"cameras": self.server.camera_ids})
        elif len(parts) == 5 and parts[1:3] == ["api", "cameras"] and parts[4] == "recordings":
            self._list(parts[3], target.query)
        elif len(parts) == 6 and parts[1:3] == ["api", "media"] and not target.query:
            self._deliver(parts[3:], context)
        else:
            raise _ResponseError(404, "not_found")

    def do_GET(self):
        try:
            self._dispatch()
        except _ResponseError as error:
            if not self._committed:
                self._json(error.status, {"error": error.code}, error.headers)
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
