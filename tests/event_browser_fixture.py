"""Disposable, loopback-only event artifact conversion and delivery."""

from contextlib import contextmanager
from dataclasses import dataclass, field
from fractions import Fraction
from os import environ, getpid
from pathlib import Path
import json
from queue import Empty, Queue
import re
from secrets import token_urlsafe
import shutil
import subprocess
from tempfile import TemporaryDirectory, TemporaryFile
from threading import BoundedSemaphore, Thread, Timer
from time import monotonic, perf_counter_ns, sleep
from weakref import ref

from _recording_media_process import MediaProcessFailed, MediaProcessLimit, MediaProcessTimeout, run_media_process
from experiments.event_rendering import (
    MAX_DECODER_ALLOCATION, MAX_LEDGER_BYTES, MAX_NATIVE_SECONDS, MAX_OUTPUT_BYTES, MAX_RENDER_FRAMES,
    MAX_HEIGHT, MAX_WIDTH, RenderStatus, _RenderFailure, _event_allowed, _ledger, _probe, render_event_span,
)
from experiments.event_retrieval import RetrievalPlan, _read_clock
import recording_http as http
from recording_media import AuthorizationDecision, MediaAccessError


MAX_DERIVATIVE_BYTES = 8 * 1024 * 1024
MAX_CONVERSION_SECONDS = 12
ARTIFACT_LIFETIME_SECONDS = 15
_SHOW_BASE = re.compile(rb"config in time_base: (\d+/\d+)")
_SHOW_FRAME = re.compile(rb"\bn:\s*(\d+)\s+pts:\s*(-?\d+)")
_MKV = ["-f", "matroska"]
_MP4 = ["-f", "mov", "-enable_drefs", "0", "-use_absolute_path", "0"]
BROWSER_AVAILABLE = bool(environ.get("LAVN_TEST_BROWSER") and shutil.which("node"))


class PlaybackError(Exception):
    pass


@dataclass(frozen=True)
class Derivative:
    evidence: object
    source_digest: bytes = field(repr=False)
    contents: bytes = field(repr=False)
    frame_us: int
    frames: int
    lifetime: float
    plan: RetrievalPlan = field(repr=False)
    stages_ns: tuple[int, int, int]
    _issued: object = field(default=None, init=False, repr=False, compare=False)

    def fresh(self):
        lease = self.plan._handoff
        now = _read_clock(lease.clock_ns)
        return (lease.owner() is self.plan and lease.process_id == getpid() and now is not None
                and lease.budget.last_clock_ns <= now < lease.expires_ns and monotonic() < self.lifetime)


def _run(command, stream, deadline, check, limit, *, diagnostics=False):
    check()
    stream.seek(0)
    try:
        output = run_media_process(command, stream, min(deadline, monotonic() + MAX_NATIVE_SECONDS), limit=limit,
                                   capture_diagnostics=diagnostics)
    except (MediaProcessLimit, MediaProcessTimeout, MediaProcessFailed, OSError):
        raise PlaybackError("bounded native media operation failed") from None
    check()
    return output


def _inspect(stream, fmt, codec, artifact, ffmpeg, ffprobe, deadline, check):
    # Use the fixture's independent marker decoder for both renditions.
    from test_association_media import BAND, HEIGHT, STRIPE, WIDTH, decode_source
    from experiments.event_association import SourceFrame

    count = artifact.frame_count
    step = Fraction(artifact.frame_duration_us, 1_000_000)
    expected = tuple(i * step for i in range(count))
    command = _probe(ffprobe, fmt, count)
    ledger = _run(command, stream, deadline, check, MAX_LEDGER_BYTES)
    _, size, base, packets = _ledger(ledger, codec, MAX_RENDER_FRAMES, RenderStatus.VERIFICATION_FAILED)
    if (size != (artifact.width, artifact.height)
            or sorted((pts * base, duration * base) for pts, duration in packets) != [(pts, step) for pts in expected]):
        raise PlaybackError("packet timing or dimensions differ from the lossless contract")
    decode = [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "info", "-xerror", "-copyts", "-max_alloc",
              str(MAX_DECODER_ALLOCATION), "-protocol_whitelist", "fd", *fmt, "-threads", "2",
              "-max_pixels", str(1920 * 1088), "-err_detect", "explode", "-fd", "0", "-i", "fd:",
              "-map", "0:v:0", "-an", "-filter_threads", "1", "-vf",
              f"scale={WIDTH}:{HEIGHT}:flags=area,format=gray,crop={WIDTH}:{BAND * 7}:0:0,showinfo",
              "-fps_mode", "passthrough", "-threads:v", "1", "-frames:v", str(count + 1)]
    stripes = _run(decode + ["-f", "rawvideo", "pipe:1"], stream, deadline, check, (count + 1) * STRIPE)
    log = _run(decode + ["-f", "null", "-"], stream, deadline, check, MAX_LEDGER_BYTES, diagnostics=True)
    bases = _SHOW_BASE.findall(log)
    frame_rows = _SHOW_FRAME.findall(log)
    if len(bases) != 1 or len(stripes) != count * STRIPE or len(frame_rows) != count:
        raise PlaybackError("incomplete independent frame observations")
    decode_base = Fraction(bases[0].decode("ascii"))
    first = artifact.evidence.first.source
    for i, ((number, pts), expected_pts) in enumerate(zip(frame_rows, expected)):
        marker = decode_source(stripes[i * STRIPE:(i + 1) * STRIPE])
        if (int(number), int(pts) * decode_base, marker) != (i, expected_pts, SourceFrame(first.scope, first.sequence + i)):
            raise PlaybackError("decoded presentation or marker differs from the selected frames")


def prepare(event_id, plan, span, access, recording_context, authorize_event, event_context, *, ffmpeg, ffprobe):
    """Convert only a freshly successful renderer result. No artifact input is accepted."""
    started = perf_counter_ns()
    rendered = render_event_span(event_id, plan, span, access, recording_context, authorize_event, event_context,
                                 ffmpeg=ffmpeg, ffprobe=ffprobe)
    def authorize():
        if not _event_allowed(authorize_event, event_context, event_id):
            raise PlaybackError("authorization denied")
        try:
            access._authorize_read(span.identity, recording_context)
        except MediaAccessError:
            raise PlaybackError("authorization denied") from None

    return _convert(rendered, lambda: (plan, span), ffmpeg, ffprobe, perf_counter_ns() - started, authorize)


def prepare_clip_unit(event_id, resolved, access, recording_context, authorize_event, event_context, *,
                      ffmpeg, ffprobe):
    from experiments.event_clips import _require_clip_access, render_clip_unit

    started = perf_counter_ns()
    rendered = render_clip_unit(event_id, resolved, access, recording_context, authorize_event, event_context,
                                ffmpeg=ffmpeg, ffprobe=ffprobe)

    def authorize():
        try:
            if resolved._revoked.is_set() or not _event_allowed(authorize_event, event_context, event_id):
                raise MediaAccessError
            identity = rendered.artifact.evidence.span.identity
            _require_clip_access(event_id, authorize_event, event_context, access, recording_context, (identity,))
        except MediaAccessError:
            resolved._revoked.set()
            raise PlaybackError("authorization denied") from None

    # The lease supplies provenance and the original expiry after the trusted render.
    return _convert(rendered, lambda: (resolved._plan, resolved._plan.spans[0]), ffmpeg, ffprobe,
                    perf_counter_ns() - started, authorize, check_grant=True)


def _convert(rendered, provenance, ffmpeg, ffprobe, rendering_ns, authorize, *, check_grant=False):
    if rendered.status is not RenderStatus.RENDERED:
        raise PlaybackError(rendered.status.value)
    artifact = rendered.artifact
    plan, span = provenance()
    lease = plan._handoff
    deadline = monotonic() + MAX_CONVERSION_SECONDS

    def check():
        if check_grant:
            authorize()
        now = _read_clock(lease.clock_ns)
        if (lease.owner() is not plan or lease.process_id != getpid() or now is None
                or not lease.budget.last_clock_ns <= now < lease.expires_ns or monotonic() >= deadline):
            raise PlaybackError("artifact preparation expired")
        return now

    if (not 0 < len(artifact.data) <= MAX_OUTPUT_BYTES or not 1 <= artifact.frame_count <= MAX_RENDER_FRAMES
            or not 0 < artifact.width <= MAX_WIDTH or not 0 < artifact.height <= MAX_HEIGHT
            or artifact.frame_duration_us % 1000):
        raise PlaybackError("artifact outside the supported bounds")
    proof = next(item for item in lease.proofs if item.span is span)
    check()
    with TemporaryFile(prefix="lavn-event-browser-media-") as source:
        source.write(artifact.data)
        source.flush()
        started = perf_counter_ns()
        command = [ffmpeg, "-v", "error", "-nostdin", "-xerror", "-copyts", "-max_alloc", str(MAX_DECODER_ALLOCATION),
                   "-protocol_whitelist", "fd", *_MKV, "-threads", "2", "-fd", "0", "-i", "fd:",
                   "-map", "0:v:0", "-map_metadata", "-1", "-map_chapters", "-1", "-an", "-sn", "-dn",
                   "-fps_mode", "passthrough", "-enc_time_base", "demux", "-c:v", "libx264", "-preset", "ultrafast",
                   "-profile:v", "baseline", "-qp", "16", "-pix_fmt", "yuv420p", "-threads:v", "2", "-g", "20",
                   "-bf", "0", "-frames:v", str(artifact.frame_count + 1), "-video_track_timescale", "1000",
                   "-movflags", "+frag_keyframe+empty_moov+default_base_moof", "-f", "mp4", "pipe:1"]
        encoded = _run(command, source, deadline, check, MAX_DERIVATIVE_BYTES)
        conversion_ns = perf_counter_ns() - started
        started = perf_counter_ns()
        try:
            _inspect(source, _MKV, "ffv1", artifact, ffmpeg, ffprobe, deadline, check)
            with TemporaryFile(prefix="lavn-event-browser-media-") as target:
                target.write(encoded)
                target.flush()
                _inspect(target, _MP4, "h264", artifact, ffmpeg, ffprobe, deadline, check)
        except (ValueError, ArithmeticError, _RenderFailure) as error:
            raise PlaybackError("independent media verification failed") from error
        verify_ns = perf_counter_ns() - started
    check()
    authorize()
    now = check()
    lifetime = monotonic() + min(ARTIFACT_LIFETIME_SECONDS, (lease.expires_ns - now) / 1e9)
    derivative = Derivative(artifact.evidence, proof.media_sha256, bytes(encoded), artifact.frame_duration_us,
                            artifact.frame_count, lifetime, plan, (rendering_ns, conversion_ns, verify_ns))
    object.__setattr__(derivative, "_issued", ref(derivative))
    return derivative


class _Handler(http._Handler):
    def _artifact(self):
        context = self._authenticated_context()
        artifact = self.server.artifact
        if artifact is not None and not artifact.fresh():
            self.server.artifact = None
            artifact = None
        try:
            permitted = (artifact is not None and artifact.fresh()
                         and self.server.event_policy(context, artifact.evidence.window.event_id, "play_event_artifact")
                         is AuthorizationDecision.ALLOW
                         and self.server._authorize(context, artifact.evidence.span.identity, "read_recording")
                         is AuthorizationDecision.ALLOW)
        except Exception:
            permitted = False
        if not permitted or self.server.artifact is not artifact or not artifact.fresh():
            raise http._ResponseError(403, "access_denied")
        return artifact

    def _dispatch(self):
        if self.path not in ("/api/event-artifact", "/api/event-artifact/media") or self.command == "POST":
            return super()._dispatch()
        self._check_origin()
        artifact = self._artifact()
        if self.path == "/api/event-artifact":
            self._artifact()
            return self._json(200, {"frames": artifact.frames, "frame_us": artifact.frame_us,
                                    "gaps": [gap.reason.value for gap in artifact.evidence.gaps]})
        if not self.server.artifact_slot.acquire(blocking=False):
            raise http._ResponseError(503, "delivery_busy")
        try:
            try:
                start, end, partial = http._single_range(self._header("Range"), len(artifact.contents))
            except http._ResponseError:
                self._artifact()
                raise
            self._artifact()
            extra = [("Accept-Ranges", "bytes")]
            if partial:
                extra.append(("Content-Range", f"bytes {start}-{end - 1}/{len(artifact.contents)}"))
            self._headers(206 if partial else 200, "video/mp4", end - start, extra)
            if self.command == "GET":
                data = memoryview(artifact.contents)
                for offset in range(start, end, http.CHUNK_BYTES):
                    self._artifact()
                    self._write(data[offset:min(offset + http.CHUNK_BYTES, end)])
        finally:
            self.server.artifact_slot.release()


@contextmanager
def presentation(catalog, grant, artifact, event_policy):
    if (type(artifact) is not Derivative or artifact._issued is None or artifact._issued() is not artifact
            or not artifact.fresh()):
        raise PlaybackError("unissued or expired presentation")
    token = token_urlsafe(32)
    with http.RecordingHTTPServer(catalog, grant, token) as server:
        server.RequestHandlerClass = _Handler
        server.artifact = artifact
        server.event_policy = event_policy
        server.artifact_slot = BoundedSemaphore(1)
        server.assets["/event-artifact"] = ("text/html; charset=utf-8", b"""<!doctype html><title>Event footage</title>
<video controls muted playsinline></video><p id="coverage"></p><script src="/event-artifact.js"></script>""")
        server.assets["/event-artifact.js"] = ("text/javascript; charset=utf-8",
                                               Path(__file__).with_name("event_artifact_player.js").read_bytes())
        expire = Timer(max(0, artifact.lifetime - monotonic()), setattr, args=(server, "artifact", None))
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
        worker.start()
        expire.start()
        try:
            yield server, token
        finally:
            server.artifact = None
            expire.cancel()
            expire.join()
            server.shutdown()
            worker.join()


def observe_chromium(server, token, artifact, revoke, *, invalidated_session=False, wait_for_host=False):
    """Observe actual presented frames through Chromium DevTools, then revoke at the host."""
    from test_association_media import CAMERAS

    first = artifact.evidence.first.source
    config = dict(origin=server.origin, token=token, run=first.scope.fixture_run,
                  camera=CAMERAS.index(first.scope.camera) + 1, generation=first.scope.publisher_generation,
                  first=first.sequence, count=artifact.frames, step=artifact.frame_us / 1_000_000,
                  partial=bool(artifact.evidence.gaps), invalidated_session=invalidated_session,
                  revocation_wait_ms=10_000 if wait_for_host else 5_000)
    return observe_browser(config, "event_artifact_browser.mjs", min(artifact.lifetime + 2, monotonic() + 17), revoke)


def observe_browser(config, driver_script, deadline, host_checkpoint):
    from test_association_media import detector

    with TemporaryDirectory(prefix="lavn-event-browser-profile-") as profile:
        browser = subprocess.Popen([environ["LAVN_TEST_BROWSER"], "--headless=new", "--remote-debugging-port=0",
                                    f"--user-data-dir={profile}", "--no-first-run", "--disable-background-networking",
                                    "--disable-component-update", "--disable-sync",
                                    "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
                                    "--autoplay-policy=no-user-gesture-required", "about:blank"],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            port_file = Path(profile) / "DevToolsActivePort"
            while not port_file.is_file() and browser.poll() is None and monotonic() < deadline:
                sleep(0.025)
            if not port_file.is_file():
                raise PlaybackError("Chromium DevTools port unavailable")
            port, *_ = port_file.read_text(encoding="ascii").splitlines()
            with subprocess.Popen(["node", str(Path(__file__).with_name(driver_script)), port],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                  text=True, encoding="utf8") as driver:
                lines = Queue(maxsize=32)

                def drain():
                    # The trusted driver emits only bounded diagnostic lines.
                    for _ in range(30):
                        line = driver.stdout.readline(4096)
                        if not line:
                            break
                        lines.put(line.rstrip())
                    lines.put(None)

                reader = Thread(target=drain)
                reader.start()
                try:
                    driver.stdin.write(json.dumps(config))
                    driver.stdin.close()
                    report = None
                    resources = None
                    diagnostics = []
                    while True:
                        try:
                            line = lines.get(timeout=max(0, deadline - monotonic()))
                        except Empty:
                            raise PlaybackError("Chromium observer deadline: " + "\n".join(diagnostics)[-2000:]) from None
                        if line is None:
                            break
                        if line == "REVOKE":
                            if detector.psutil is not None:
                                root = detector.psutil.Process(browser.pid)
                                rss, cpu, sampled = 0, 0.0, 0
                                for process in [root, *root.children(recursive=True)]:
                                    try:
                                        times = process.cpu_times()
                                        rss += process.memory_info().rss
                                        cpu += times.user + times.system
                                        sampled += 1
                                    except detector.psutil.Error:
                                        continue
                                resources = {"sampled_chromium_processes": sampled, "chromium_rss_bytes": rss,
                                             "chromium_cpu_s": round(cpu, 3)}
                            host_checkpoint()
                        elif line.startswith("{"):
                            report = json.loads(line)
                        else:
                            diagnostics.append(line)
                    if driver.wait(timeout=max(0.1, deadline - monotonic())) or report is None:
                        raise PlaybackError("Chromium presentation failed: " + "\n".join(diagnostics)[-2000:])
                    return report | (resources or {})
                finally:
                    if driver.poll() is None:
                        driver.kill()
                        driver.wait(timeout=5)
                    reader.join(timeout=5)
        finally:
            try:
                browser.wait(timeout=2)
            except subprocess.TimeoutExpired:
                browser.kill()
                browser.wait(timeout=8)
