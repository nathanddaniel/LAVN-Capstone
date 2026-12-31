"""Authorized, bounded single-span FFV1 rendering for disposable experiments."""

from dataclasses import dataclass, field
from enum import Enum
from fractions import Fraction
import json
import re
from tempfile import TemporaryFile
from time import monotonic, perf_counter_ns

from _recording_media_process import MediaProcessFailed, MediaProcessLimit, MediaProcessTimeout, run_media_process
from recording_media import AuthorizationDecision

from .event_consumption import MAX_OPERATION_SECONDS, ConsumedEvidence, ConsumptionStatus, _StopConsumption, _consume_event_span
from .event_retrieval import Gap, RetrievalPlan


MAX_RENDER_FRAMES = 180
MAX_SOURCE_SECONDS = 65
MAX_SPAN_SECONDS = 12
MAX_WIDTH, MAX_HEIGHT = 1920, 1080
MAX_OUTPUT_BYTES = 24 * 1024 * 1024
MAX_DECODER_ALLOCATION = 32 * 1024 * 1024
MAX_ENCODER_ALLOCATION = 72 * 1024 * 1024
MAX_NATIVE_SECONDS = 7
MAX_PACKET_ROWS = 1024
MAX_LEDGER_BYTES = 256 * 1024
_EVENT_ID = re.compile(r"[0-9a-f]{32}")
_HASH = re.compile(rb"[0-9a-f]{64}")
_MOV_INPUT = ["-f", "mov", "-enable_drefs", "0", "-use_absolute_path", "0"]
_MATROSKA_INPUT = ["-f", "matroska"]


class RenderStatus(str, Enum):
    RENDERED = "rendered"
    AUTHORIZATION_DENIED = "authorization_denied"
    INVALID = "invalid_plan_or_selection"
    UNRESOLVED = "unresolved_plan"
    EXPIRED = "expired_plan"
    VERSION_CHANGED = "recording_version_changed"
    MISSING_RECORDING = "missing_or_removed_recording"
    MEDIA_UNAVAILABLE = "invalid_or_unavailable_media"
    BOUNDARY_FAILED = "boundary_verification_failed"
    CATALOG_CONTENTION = "catalog_contention"
    CATALOG_UNAVAILABLE = "catalog_unavailable"
    RESOURCE_LIMIT = "resource_limit"
    UNSUPPORTED = "unsupported_timing_or_format"
    NATIVE_FAILED = "native_media_operation_failed"
    VERIFICATION_FAILED = "rendered_output_verification_failed"


@dataclass(frozen=True)
class RenderMeasurements:
    source_verification_ns: int
    encoding_ns: int
    output_verification_ns: int


@dataclass(frozen=True)
class RenderedSpan:
    evidence: ConsumedEvidence
    data: bytes = field(repr=False)
    frame_count: int
    frame_duration_us: int
    width: int
    height: int
    measurements: RenderMeasurements

    @property
    def duration_us(self):
        return self.frame_count * self.frame_duration_us


@dataclass(frozen=True)
class Rendering:
    status: RenderStatus
    artifact: RenderedSpan | None = None


@dataclass(frozen=True)
class _Timing:
    start_pts: int
    end_pts: int
    base: Fraction
    count: int
    step_ms: int

    @property
    def starts(self):
        return tuple(Fraction(i * self.step_ms, 1000) for i in range(self.count))


class _RenderFailure(Exception):
    def __init__(self, status):
        self.status = status


def _event_allowed(policy, context, event_id):
    if context is None or type(event_id) is not str or not _EVENT_ID.fullmatch(event_id):
        return False
    try:
        return policy(context, event_id, "render_event_footage") is AuthorizationDecision.ALLOW
    except Exception:
        return False


def _timing(evidence):
    first, last = evidence.first.presentation, evidence.last.presentation
    span = evidence.span
    count = span.last_sequence - span.first_sequence + 1
    if count > MAX_RENDER_FRAMES or span.end_us - span.start_us > MAX_SPAN_SECONDS * 1_000_000:
        raise _RenderFailure(RenderStatus.RESOURCE_LIMIT)
    step = first.duration_pts * first.time_base * 1000
    if (step.denominator != 1 or not 1 <= step <= 1000 or first.duration_pts != last.duration_pts
            or last.pts - first.pts != (count - 1) * first.duration_pts
            or span.end_us - span.start_us != count * step * 1000):
        raise _RenderFailure(RenderStatus.UNSUPPORTED)
    return _Timing(first.pts, last.pts + last.duration_pts, first.time_base, count, step.numerator)


def _run(command, stream, checkpoint, deadline, limit):
    checkpoint()
    stream.seek(0)
    try:
        result = run_media_process(command, stream, min(deadline, monotonic() + MAX_NATIVE_SECONDS), limit=limit)
    except (MediaProcessLimit, MediaProcessTimeout):
        raise _RenderFailure(RenderStatus.RESOURCE_LIMIT) from None
    except (MediaProcessFailed, OSError):
        raise _RenderFailure(RenderStatus.NATIVE_FAILED) from None
    checkpoint()
    return result


def _probe(ffprobe, input_format, rows, *, first_video=False):
    selection = ["-select_streams", "v:0"] if first_video else []
    return [ffprobe, "-v", "error", "-max_alloc", str(MAX_DECODER_ALLOCATION), "-protocol_whitelist", "fd",
            *input_format, *selection, "-read_intervals", f"%+#{rows + 1}", "-show_packets", "-show_streams",
            "-show_entries", "stream=index,codec_type,codec_name,pix_fmt,width,height,start_pts,duration_ts,time_base"
            ":packet=stream_index,pts,duration", "-of", "json", "-fd", "0", "fd:"]


def _ledger(data, codec, max_rows, failure):
    try:
        parsed = json.loads(data)
        stream, = parsed["streams"]
        if stream["codec_type"] != "video" or stream["codec_name"] != codec or stream["pix_fmt"] != "yuv420p":
            raise ValueError
        width, height = int(stream["width"]), int(stream["height"])
        if not (0 < width <= MAX_WIDTH and 0 < height <= MAX_HEIGHT) or width % 2 or height % 2:
            raise _RenderFailure(RenderStatus.RESOURCE_LIMIT if width > MAX_WIDTH or height > MAX_HEIGHT else failure)
        base = Fraction(stream["time_base"])
        if base <= 0 or base.numerator > 2**31 - 1 or base.denominator > 2**31 - 1:
            raise ValueError
        packets = parsed["packets"]
        if len(packets) > max_rows:
            raise _RenderFailure(RenderStatus.RESOURCE_LIMIT)
        if any(row["stream_index"] != stream["index"] for row in packets):
            raise ValueError
        positions = tuple((int(row["pts"]), int(row["duration"])) for row in packets)
        return stream, (width, height), base, positions
    except (KeyError, TypeError, ValueError, ZeroDivisionError, OverflowError):
        raise _RenderFailure(failure) from None


def _source_ledger(data, timing, evidence):
    stream, dimensions, base, positions = _ledger(data, "h264", MAX_PACKET_ROWS, RenderStatus.UNSUPPORTED)
    try:
        duration = int(stream["duration_ts"]) * base
        origin = int(stream["start_pts"])
    except (KeyError, ValueError, TypeError):
        raise _RenderFailure(RenderStatus.UNSUPPORTED) from None
    if duration > MAX_SOURCE_SECONDS:
        raise _RenderFailure(RenderStatus.RESOURCE_LIMIT)
    included = sorted((pts, length) for pts, length in positions if timing.start_pts <= pts < timing.end_pts)
    expected = [(timing.start_pts * base + offset, Fraction(timing.step_ms, 1000)) for offset in timing.starts]
    if (base != timing.base or origin != evidence.first.presentation.origin_pts or duration <= 0
            or (timing.end_pts - origin) * base > duration
            or [(pts * base, length * base) for pts, length in included] != expected):
        raise _RenderFailure(RenderStatus.UNSUPPORTED)
    return dimensions


def _decode_command(ffmpeg, input_format, *, fps_mode="passthrough", max_alloc=MAX_DECODER_ALLOCATION):
    return [ffmpeg, "-hide_banner", "-v", "error", "-nostdin", "-xerror", "-max_alloc", str(max_alloc),
            "-copyts", "-protocol_whitelist", "fd", *input_format, "-threads", "2", "-max_pixels", str(1920 * 1088),
            "-err_detect", "explode", "-fd", "0", "-i", "fd:", "-map", "0:v:0", "-map_metadata", "-1",
            "-map_chapters", "-1", "-an", "-sn", "-dn", "-filter_threads", "1", "-fps_mode", fps_mode]


def _framehash_command(ffmpeg, input_format, count):
    return [*_decode_command(ffmpeg, input_format), "-enc_time_base", "demux", "-c:v", "rawvideo",
            "-threads:v", "1", "-frames:v", str(count + 1), "-avoid_negative_ts", "disabled",
            "-f", "framehash", "-hash", "sha256", "pipe:1"]


def _framehash(data, dimensions):
    try:
        lines = data.splitlines()
        base, = [Fraction(line.removeprefix(b"#tb 0: ").decode("ascii")) for line in lines
                 if line.startswith(b"#tb 0: ")]
        actual, = [line.removeprefix(b"#dimensions 0: ") for line in lines if line.startswith(b"#dimensions 0: ")]
        if (base <= 0 or b"#hash: SHA256" not in lines
                or actual != f"{dimensions[0]}x{dimensions[1]}".encode("ascii")):
            raise ValueError
        expected_size = dimensions[0] * dimensions[1] * 3 // 2
        frames = []
        for line in lines:
            if not line or line.startswith(b"#"):
                continue
            stream, dts, pts, _duration, size, digest = (part.strip() for part in line.split(b","))
            if stream != b"0" or int(dts) != int(pts) or int(size) != expected_size or not _HASH.fullmatch(digest):
                raise ValueError
            frames.append((int(pts) * base, digest.decode("ascii")))
        return tuple(frames)
    except (ValueError, UnicodeError, ZeroDivisionError):
        raise _RenderFailure(RenderStatus.VERIFICATION_FAILED) from None


def _render(opened, evidence, checkpoint, deadline, ffprobe, ffmpeg):
    timing = _timing(evidence)
    trim = f"trim=start_pts={timing.start_pts}:end_pts={timing.end_pts}"

    def source(command, limit):
        checkpoint()
        with opened._borrow_media() as (stream, _):
            return _run(command, stream, checkpoint, deadline, limit)

    verified = perf_counter_ns()
    dimensions = _source_ledger(source(_probe(ffprobe, _MOV_INPUT, MAX_PACKET_ROWS, first_video=True),
                                       MAX_LEDGER_BYTES), timing, evidence)
    hash_command = _framehash_command(ffmpeg, _MOV_INPUT, timing.count)
    source_hashes = _framehash(source([*hash_command[:-1], "-vf", trim, hash_command[-1]], MAX_LEDGER_BYTES), dimensions)
    expected_pts = tuple(timing.start_pts * timing.base + offset for offset in timing.starts)
    if (tuple(pts for pts, _ in source_hashes) != expected_pts
            or source_hashes[0][1] != evidence.first.decoded_sha256
            or source_hashes[-1][1] != evidence.last.decoded_sha256):
        raise _RenderFailure(RenderStatus.VERIFICATION_FAILED)
    source_ns = perf_counter_ns() - verified

    started = perf_counter_ns()
    # FFV1 allocates for a worst-case encoded frame, independent of actual output size.
    encoded = source([*_decode_command(ffmpeg, _MOV_INPUT, fps_mode="cfr", max_alloc=MAX_ENCODER_ALLOCATION),
                      "-vf", f"{trim},setpts=PTS-STARTPTS", "-r:v", f"1000/{timing.step_ms}",
                      "-enc_time_base", f"{timing.step_ms}/1000", "-c:v", "ffv1", "-level", "3",
                      "-slicecrc", "1", "-g", "1", "-threads:v", "2", "-pix_fmt", "yuv420p",
                      "-frames:v", str(timing.count + 1), "-f", "matroska", "pipe:1"], MAX_OUTPUT_BYTES)
    encoding_ns = perf_counter_ns() - started

    started = perf_counter_ns()
    checkpoint()
    # Native inspection needs a seekable descriptor. The temporary file is private
    # and closed on every exit. Only verified immutable bytes can reach the caller.
    with TemporaryFile(prefix="lavn-render-") as staged:
        staged.write(encoded)
        staged.flush()
        data = _run(_probe(ffprobe, _MATROSKA_INPUT, timing.count), staged, checkpoint, deadline, MAX_LEDGER_BYTES)
        _, size, base, packets = _ledger(data, "ffv1", MAX_RENDER_FRAMES, RenderStatus.VERIFICATION_FAILED)
        expected_packets = tuple((offset, Fraction(timing.step_ms, 1000)) for offset in timing.starts)
        if size != dimensions or tuple((pts * base, duration * base) for pts, duration in packets) != expected_packets:
            raise _RenderFailure(RenderStatus.VERIFICATION_FAILED)
        command = _framehash_command(ffmpeg, _MATROSKA_INPUT, timing.count)
        output_hashes = _framehash(_run(command, staged, checkpoint, deadline, MAX_LEDGER_BYTES), dimensions)
        if output_hashes != tuple(zip(timing.starts, (digest for _, digest in source_hashes))):
            raise _RenderFailure(RenderStatus.VERIFICATION_FAILED)
    return RenderedSpan(evidence, bytes(encoded), timing.count, timing.step_ms * 1000, *dimensions,
                        RenderMeasurements(source_ns, encoding_ns, perf_counter_ns() - started))


def render_event_span(event_id, plan, selected, access, recording_context, authorize_event, event_context, *,
                      ffprobe="ffprobe", ffmpeg="ffmpeg"):
    """Release one independently verified video-only Matroska artifact to a trusted caller."""
    deadline = monotonic() + MAX_OPERATION_SECONDS
    denied = Rendering(RenderStatus.AUTHORIZATION_DENIED)
    if not _event_allowed(authorize_event, event_context, event_id):
        return denied
    if type(plan) is not RetrievalPlan:
        return Rendering(RenderStatus.INVALID)
    if plan.window is not None and plan.window.event_id != event_id:
        return denied
    if type(selected) is Gap:
        return Rendering(RenderStatus.UNRESOLVED)
    artifact = None

    def render(opened, evidence, checkpoint, deadline):
        nonlocal artifact
        artifact = _render(opened, evidence, checkpoint, deadline, ffprobe, ffmpeg)

    def authorize_delivery():
        if not _event_allowed(authorize_event, event_context, event_id):
            raise _StopConsumption(ConsumptionStatus.AUTHORIZATION_DENIED)
        access._authorize_read(selected.identity, recording_context)

    try:
        consumed = _consume_event_span(plan, selected, access, recording_context, render, ffprobe=ffprobe,
                                       ffmpeg=ffmpeg, before_release=authorize_delivery, deadline=deadline)
        if consumed.status is not ConsumptionStatus.CONSUMED:
            return Rendering(RenderStatus(consumed.status.value))
        return Rendering(RenderStatus.RENDERED, artifact)
    except _RenderFailure as error:
        return Rendering(error.status)
