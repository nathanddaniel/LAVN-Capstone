"""Two-unit sequential playback on the disposable recording HTTP adapter."""

from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from secrets import token_urlsafe
from threading import Lock, Thread, Timer
from time import monotonic, perf_counter_ns
from weakref import ref

import event_browser_fixture as browser
from experiments import event_clips as clips
import recording_http as http
from recording_media import AuthorizationDecision


@dataclass(frozen=True)
class _Active:
    key: str
    unit: clips.ClipUnit
    artifact: browser.Derivative


class _Sequence:
    def __init__(self, server, event_id, clip, units, policy, tools):
        self.server = server
        self.event_id = event_id
        self.clip = clip
        self.units = units
        self.policy = policy
        self.tools = tools
        self.session = server._session_token
        self.operation = Lock()
        self.state = Lock()
        self.active = None
        self.timer = None
        self.step = 0
        self.measurements = []
        self.outcome = None

    def event_access(self, context, event_id, action):
        if context is not self.server._context or self.server._session_token != self.session:
            return AuthorizationDecision.DENY
        return self.policy(context, event_id, action)

    def permitted(self, context, *units):
        try:
            return (all(self.event_access(context, self.event_id, action) is AuthorizationDecision.ALLOW
                        for action in ("read_event_clip", "render_event_footage", "play_event_artifact"))
                    and all(self.server._authorize(context, unit.span.identity, "read_recording")
                            is AuthorizationDecision.ALLOW for unit in units))
        except Exception:
            return False

    def clear(self, expected=None):
        with self.state:
            if expected is not None and self.active is not expected:
                return
            self.active = None
            if self.timer is not None:
                self.timer.cancel()

    def current(self, key, context):
        active = self.active
        if active is None or key != active.key:
            raise http._ResponseError(403, "access_denied")
        if not self.permitted(context, active.unit) or not active.artifact.fresh():
            self.clear(active)
            raise http._ResponseError(403, "access_denied")
        if self.active is not active:
            raise http._ResponseError(403, "access_denied")
        return active

    def expire(self, active_ref):
        active = active_ref()
        if active is not None:
            self.clear(active)

    def advance(self, key, context, checkpoint):
        if not self.operation.acquire(blocking=False):
            # A valid continuation that collides with an in-flight A delivery
            # must stop that delivery without starting another media operation.
            if self.step == 1 and key != "start":
                self.clear(self.current(key, context))
            raise http._ResponseError(503, "delivery_busy")
        try:
            return self._advance(key, context, checkpoint)
        finally:
            self.operation.release()

    def _advance(self, key, context, checkpoint):
        if self.step == 0 and key == "start":
            unit, protected = self.units[0], self.units[:1]
        elif self.step == 1:
            self.current(key, context)
            unit, protected = self.units[1], self.units
        else:
            raise http._ResponseError(403, "access_denied")
        self.step += 1
        previous_timer = self.timer
        self.clear()
        if previous_timer is not None:
            previous_timer.join()

        def reauthorize():
            checkpoint()
            if not self.permitted(context, *protected):
                raise http._ResponseError(403, "access_denied")

        reauthorize()
        if self.step == 2:
            left, right = self.units
            gaps = tuple(gap for gap in self.clip.gaps
                         if gap.start_us <= right.start_us and gap.end_us >= left.end_us)
            if (left.end_us != right.start_us or left.span.last_sequence + 1 != right.span.first_sequence or gaps):
                self.outcome = "gap"
                return {"state": "gap", "requested_us": self.clip.request.duration_us,
                        "verified_us": self.clip.verified_us,
                        "gaps": [{"start_us": gap.start_us, "end_us": gap.end_us, "reason": gap.reason.value,
                                  "elapsed_us": gap.elapsed_us} for gap in gaps]}
        def policy(context, event_id, action):
            checkpoint()
            return self.event_access(context, event_id, action)

        binding = (self.server.media, context, policy, context)
        started = perf_counter_ns()
        resolved = clips.resolve_clip_unit(self.event_id, self.clip, unit, *binding, **self.tools)
        resolution_ns = perf_counter_ns() - started
        reauthorize()
        if resolved.status is not clips.UnitStatus.READY:
            self.outcome = resolved.status.value
            if resolved.status is clips.UnitStatus.DENIED:
                raise http._ResponseError(403, "access_denied")
            raise http._ResponseError(503, "footage_unavailable")
        try:
            artifact = browser.prepare_clip_unit(self.event_id, resolved, *binding, **self.tools)
        except browser.PlaybackError as error:
            self.outcome = str(error)
            reauthorize()
            if resolved._revoked.is_set():
                raise http._ResponseError(403, "access_denied") from None
            raise http._ResponseError(503, "footage_unavailable") from None
        reauthorize()
        if not artifact.fresh():
            raise http._ResponseError(503, "footage_unavailable")
        active = _Active(token_urlsafe(24), unit, artifact)
        with self.state:
            self.active = active
            self.timer = Timer(max(0, artifact.lifetime - monotonic()), self.expire, args=(ref(active),))
            self.timer.start()
        self.measurements.append({"resolution_ms": resolution_ns / 1e6,
                                  "stages_ms": [stage / 1e6 for stage in artifact.stages_ns],
                                  "frames": artifact.frames, "bytes": len(artifact.contents),
                                  "digest_bytes": resolved.digest_bytes})
        return {"state": "ready", "key": active.key, "start_us": unit.start_us, "end_us": unit.end_us,
                "frames": artifact.frames, "frame_us": artifact.frame_us}


class _Handler(http._Handler):
    def _dispatch(self):
        parts = self.path.split("/")
        if len(parts) != 5 or parts[:3] != ["", "api", "event-sequence"]:
            return super()._dispatch()
        self._check_origin()
        action, key = parts[3:]
        sequence = self.server.sequence
        try:
            context = self._authenticated_context()
        except http._ResponseError:
            if self.server._session_token != sequence.session:
                sequence.clear()
            raise

        def checkpoint():
            self._authenticated_context()
            if monotonic() >= self._deadline:
                raise http._ResponseError(503, "delivery_busy")

        if action == "advance" and self.command == "POST":
            response = sequence.advance(key, context, checkpoint)
            try:
                checkpoint()
                if response["state"] == "ready":
                    sequence.current(response["key"], context)
                elif not sequence.permitted(context, *sequence.units):
                    raise http._ResponseError(403, "access_denied")
                return self._json(200, response)
            except (http._ResponseError, OSError):
                active = sequence.active
                if active is not None and active.key == response.get("key"):
                    sequence.clear(active)
                raise
        if self.command not in ("GET", "HEAD"):
            raise http._ResponseError(404, "not_found")
        if action == "status":
            sequence.current(key, context)
            return self._json(200, {"state": "ready"})
        if action != "media":
            raise http._ResponseError(404, "not_found")
        sequence.current(key, context)
        if not sequence.operation.acquire(blocking=False):
            raise http._ResponseError(503, "delivery_busy")
        try:
            artifact = sequence.current(key, context).artifact
            size = len(artifact.contents)
            try:
                start, end, partial = http._single_range(self._header("Range"), size)
            except http._ResponseError:
                sequence.current(key, self._authenticated_context())
                raise
            sequence.current(key, self._authenticated_context())
            extra = [("Accept-Ranges", "bytes")]
            if partial:
                extra.append(("Content-Range", f"bytes {start}-{end - 1}/{size}"))
            self._headers(206 if partial else 200, "video/mp4", end - start, extra)
            if self.command == "GET":
                data = memoryview(artifact.contents)
                for offset in range(start, end, http.CHUNK_BYTES):
                    sequence.current(key, self._authenticated_context())
                    self._write(data[offset:min(offset + http.CHUNK_BYTES, end)])
        finally:
            sequence.operation.release()


@contextmanager
def presentation(catalog, grant, event_id, clip, left, right, policy, **tools):
    if (type(clip) is not clips.ClipPlan or clip._issued is None or clip._issued[0]() is not clip
            or not any(a is left and b is right for a, b in zip(clip.units, clip.units[1:]))):
        raise browser.PlaybackError("invalid sequence selection")
    token = token_urlsafe(32)
    with http.RecordingHTTPServer(catalog, grant, token) as server:
        server.RequestHandlerClass = _Handler
        server.sequence = _Sequence(server, event_id, clip, (left, right), policy, tools)
        server.assets["/event-sequence"] = ("text/html; charset=utf-8", b"""<!doctype html>
<title>Event footage</title><button id="play">Play event footage</button><div id="player"></div>
<p id="coverage" role="status"></p><script src="/event-sequence.js"></script>""")
        server.assets["/event-sequence.js"] = ("text/javascript; charset=utf-8",
                                              Path(__file__).with_name("event_sequence_player.js").read_bytes())
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
        worker.start()
        try:
            yield server, token
        finally:
            server.shutdown()
            worker.join()
            server.server_close()
            server.sequence.clear()
            if server.sequence.timer is not None:
                server.sequence.timer.join()


def observe_chromium(server, token, scope, revoke, *, gap=False, late=False, denied_next=False):
    from test_association_media import CAMERAS

    sequence = server.sequence
    config = dict(origin=server.origin, token=token, run=scope.fixture_run, camera=CAMERAS.index(scope.camera) + 1,
                  generation=scope.publisher_generation, gap=gap, late=late, deniedNext=denied_next,
                  units=[dict(first=unit.span.first_sequence, last=unit.span.last_sequence,
                              start=unit.start_us, end=unit.end_us) for unit in sequence.units],
                  requested=sequence.clip.request.duration_us, verified=sequence.clip.verified_us)
    # Outer observer budget. Each request and each independent lease retains its own limit.
    return browser.observe_browser(config, "event_sequence_browser.mjs", monotonic() + 55, revoke)
