"""Verify an exact decoded target on an authorized finalized recording."""

from dataclasses import dataclass
from fractions import Fraction
import re
from time import monotonic

from _recording_media_process import MediaProcessFailed, MediaProcessLimit, MediaProcessTimeout, run_media_process
from recording_index import SegmentId
from recording_media import OpenedRecording
from recording_packet_seek import PacketSeekResolution


_TIMEOUT = 5.0
_MAX_FRAMES = 1024
_MAX_OUTPUT = 256 * 1024
_MAX_PIXELS = 3840 * 2160
_MAX_ALLOCATION = 32 * 1024 * 1024
_INTEGER = re.compile(rb"-?[0-9]{1,19}")
_SHA256 = re.compile(rb"[a-f0-9]{64}")


class DecoderVerificationError(Exception):
    """Base class for unsuccessful decoder verification."""


class DecoderMediaUnavailable(DecoderVerificationError):
    """The authorized recording is unavailable for decoding."""


class DecoderResolutionMismatch(DecoderVerificationError):
    """The packet resolution was not issued for this opened recording."""


class DecoderRuntimeUnsupported(DecoderVerificationError):
    """The FFmpeg runtime lacks the required local decoding capabilities."""


class DecoderNoFrames(DecoderVerificationError):
    """The decoder produced no frame evidence."""


class DecoderTargetNotReached(DecoderVerificationError):
    """The decoder did not reach the exact expected presentation timestamp."""


class DecoderTimestampError(DecoderVerificationError):
    """Decoder timestamps disagree with the selected anchor or timeline."""


class DecoderOutputInvalid(DecoderVerificationError):
    """The decoder frame evidence is malformed."""


class DecoderFailed(DecoderVerificationError):
    """FFmpeg failed to decode the recording."""


class DecoderTimeout(DecoderVerificationError):
    """Decoder verification exceeded its time budget."""


class DecoderResourceLimit(DecoderVerificationError):
    """Decoder verification exceeded a resource limit."""


@dataclass(frozen=True)
class DecoderVerification:
    identity: SegmentId
    requested_local_us: int
    time_base: Fraction
    origin_pts: int
    expected_target_pts: int
    keyframe_pts: int
    keyframe_dts: int
    seek_argument_us: int
    actual_target_pts: int
    target_frame_sha256: str
    frames_inspected: int


def _fail(error):
    raise error(error.__doc__)


def _seek_argument(resolution):
    exact_us = (resolution.keyframe_pts - resolution.origin_pts) * resolution.time_base * 1_000_000
    # FFmpeg's duration parser takes integer microseconds. Never ask it to seek
    # later than the resolved anchor. Verify the decoded anchor regardless.
    us = exact_us.numerator // exact_us.denominator
    if not 0 <= us < 2**63 or resolution.target_pts == 2**63 - 1:
        _fail(DecoderTimestampError)
    return us, f"{us // 1_000_000}.{us % 1_000_000:06d}"


def _decode_command(ffmpeg, argument, target_pts):
    return [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-xerror",
        "-max_alloc", str(_MAX_ALLOCATION), "-copyts",
        "-protocol_whitelist", "fd", "-f", "mov", "-enable_drefs", "0", "-use_absolute_path", "0",
        "-threads", "1", "-max_pixels", str(_MAX_PIXELS), "-err_detect", "explode",
        "-seek_timestamp", "0", "-ss", argument, "-fd", "0", "-i", "fd:",
        "-map", "0:v:0", "-filter_threads", "1", "-vf", f"trim=end_pts={target_pts + 1}",
        "-fps_mode", "passthrough", "-enc_time_base", "demux", "-c:v", "rawvideo", "-threads:v", "1",
        "-frames:v", str(_MAX_FRAMES + 1), "-avoid_negative_ts", "disabled",
        "-f", "framehash", "-hash", "sha256", "pipe:1",
    ]


def _frame_evidence(data, resolution):
    base, algorithm, previous, target_hash = None, None, None, None
    count = 0
    for line in data.splitlines():
        if line.startswith(b"#tb "):
            match = re.fullmatch(rb"#tb 0: ([1-9][0-9]{0,9})/([1-9][0-9]{0,9})", line)
            if base is not None or count or not match:
                _fail(DecoderOutputInvalid)
            base = Fraction(int(match[1]), int(match[2]))
        elif line.startswith(b"#hash:"):
            if algorithm is not None or count or line != b"#hash: SHA256":
                _fail(DecoderOutputInvalid)
            algorithm = line
        elif line and not line.startswith(b"#"):
            stream, *fields = [part.strip() for part in line.split(b",")]
            if (stream != b"0" or len(fields) != 5 or not _SHA256.fullmatch(fields[-1])
                    or any(not _INTEGER.fullmatch(value) for value in fields[:-1])):
                _fail(DecoderOutputInvalid)
            dts, pts, duration, size = map(int, fields[:-1])
            if not algorithm or base is None or duration < 0 or size <= 0:
                _fail(DecoderOutputInvalid)
            count += 1
            if count > _MAX_FRAMES:
                _fail(DecoderResourceLimit)
            if (base != resolution.time_base or dts != pts
                    or (previous is None and pts != resolution.keyframe_pts)
                    or (previous is not None and pts <= previous)):
                _fail(DecoderTimestampError)
            previous = pts
            if pts == resolution.target_pts:
                target_hash = fields[-1].decode("ascii")
    if not count:
        _fail(DecoderNoFrames)
    if target_hash is None:
        _fail(DecoderTargetNotReached)
    if previous != resolution.target_pts:
        _fail(DecoderTimestampError)
    return previous, target_hash, count


def _decode_output(command, stream, deadline):
    try:
        return run_media_process(command, stream, deadline, limit=_MAX_OUTPUT, capture_diagnostics=True)
    except MediaProcessTimeout:
        raise DecoderTimeout(DecoderTimeout.__doc__) from None
    except MediaProcessLimit:
        raise DecoderResourceLimit(DecoderResourceLimit.__doc__) from None
    except MediaProcessFailed as error:
        output = error._output.lower()
        if any(message in output for message in (
            b"protocol not found", b"unrecognized option", b"option not found", b"unknown input format", b"unknown encoder",
            b"unknown decoder", b"no such filter", b"unable to parse option value \"demux\"",
        )):
            raise DecoderRuntimeUnsupported(DecoderRuntimeUnsupported.__doc__) from None
        if any(message in output for message in (b"cannot allocate memory", b"max pixel count",
                                                  b"maximum pixel count", b"picture size exceeds")):
            raise DecoderResourceLimit(DecoderResourceLimit.__doc__) from None
        raise DecoderFailed(DecoderFailed.__doc__) from None
    except (OSError, TypeError, ValueError):
        raise DecoderRuntimeUnsupported(DecoderRuntimeUnsupported.__doc__) from None


def verify_decoded_target(opened: OpenedRecording, resolution: PacketSeekResolution,
                          *, ffmpeg: str = "ffmpeg") -> DecoderVerification:
    """Verify a SHA-256 frame hash at the resolved PTS using a trusted local FFmpeg."""
    if type(opened) is not OpenedRecording:
        _fail(DecoderMediaUnavailable)
    descriptor = opened.descriptor
    if type(resolution) is not PacketSeekResolution or resolution._descriptor is not descriptor:
        _fail(DecoderResolutionMismatch)
    seek_us, argument = _seek_argument(resolution)
    command = _decode_command(ffmpeg, argument, resolution.target_pts)
    deadline = monotonic() + _TIMEOUT
    try:
        with opened._borrow_media() as (stream, _):
            data = _decode_output(command, stream, deadline)
            pts, digest, count = _frame_evidence(data, resolution)
            if monotonic() >= deadline:
                _fail(DecoderTimeout)
    except OSError:
        raise DecoderMediaUnavailable(DecoderMediaUnavailable.__doc__) from None
    return DecoderVerification(resolution.identity, resolution.requested_local_us, resolution.time_base,
                               resolution.origin_pts, resolution.target_pts, resolution.keyframe_pts,
                               resolution.keyframe_dts, seek_us, pts, digest, count)
