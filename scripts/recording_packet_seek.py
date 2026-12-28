"""Resolve a seek plan using bounded packet evidence from an authorized MP4."""

from dataclasses import dataclass
from fractions import Fraction
import json
import re
import subprocess
from threading import Event, Thread
from time import monotonic

from recording_index import SegmentId
from recording_media import OpenedRecording, SeekPlan, SeekPlanningError, SeekRequest, plan_seek


_MAX_PACKETS = 8_192
_MAX_OUTPUT = 4 * 1024 * 1024
_MAX_MOOV = 8 * 1024 * 1024
_MAX_FILE = 256 * 1024 * 1024
_MAX_BOXES = 256
_TIMEOUT = 5.0
_INT = re.compile(r"-?[0-9]{1,19}\Z")


class PacketSeekError(SeekPlanningError):
    """Base class for packet seek resolution failures."""


class PacketMediaUnavailable(PacketSeekError):
    """The authorized recording resource is unavailable for inspection."""


class SeekPlanMismatch(PacketSeekError):
    """The seek plan is incompatible with the opened recording."""


class UnsupportedPacketEvidence(PacketSeekError):
    """The recording has unsupported or malformed packet timestamp evidence."""


class PresentationMappingUnavailable(PacketSeekError):
    """The packet timestamps do not establish a unique presentation mapping."""


class NoEligibleKeyframe(PacketSeekError):
    """No eligible preceding keyframe was found for the target packet."""


class PacketPositionUnrepresentable(PacketSeekError):
    """The requested position lies outside the packet timeline or in a gap."""


class PacketInspectionTimeout(PacketSeekError):
    """Packet inspection exceeded its time budget."""


class PacketInspectionLimit(PacketSeekError):
    """Packet inspection exceeded a resource limit."""


class PacketProbeUnavailable(PacketSeekError):
    """FFprobe failed or does not support safe descriptor-based inspection."""


@dataclass(frozen=True)
class PacketSeekResolution:
    identity: SegmentId
    requested_local_us: int
    stream_index: int
    time_base: Fraction
    origin_pts: int
    stream_duration_ts: int
    target_pts: int
    target_dts: int
    keyframe_pts: int
    keyframe_dts: int
    difference_us: Fraction


@dataclass(frozen=True)
class _Packet:
    pts: int
    dts: int
    duration: int
    key: bool
    order: int


def _fail(error):
    raise error(error.__doc__)


def _check_time(deadline):
    if monotonic() >= deadline:
        _fail(PacketInspectionTimeout)


def _probe_output(command, stream, deadline):
    """Read no more than the output ceiling, then reap the process and reader."""
    _check_time(deadline)
    data = bytearray()
    finished = Event()
    failure = None
    with subprocess.Popen(command, stdin=stream, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as process:
        def drain():
            nonlocal failure
            try:
                while chunk := process.stdout.read(32 * 1024):
                    if len(data) + len(chunk) > _MAX_OUTPUT:
                        failure = PacketInspectionLimit
                        return
                    data.extend(chunk)
            except OSError:
                failure = PacketProbeUnavailable
            finally:
                finished.set()

        reader = Thread(target=drain, name="recording-packet-probe")
        try:
            try:
                reader.start()
            except RuntimeError:
                raise PacketProbeUnavailable(PacketProbeUnavailable.__doc__) from None
            if not finished.wait(max(0, deadline - monotonic())):
                _fail(PacketInspectionTimeout)
            if failure is not None:
                _fail(failure)
            if process.wait(timeout=max(0, deadline - monotonic())) != 0:
                _fail(PacketProbeUnavailable)
        except subprocess.TimeoutExpired:
            raise PacketInspectionTimeout(PacketInspectionTimeout.__doc__) from None
        finally:
            if process.poll() is None:
                process.kill()
            process.wait()
            if reader.ident is not None:
                reader.join()
    return data


def _boxes(stream, start, stop, deadline):
    for _ in range(_MAX_BOXES):
        _check_time(deadline)
        if start == stop:
            return
        stream.seek(start)
        header = stream.read(min(8, stop - start))
        if len(header) != 8:
            _fail(UnsupportedPacketEvidence)
        size, kind = int.from_bytes(header[:4], "big"), header[4:]
        payload = start + 8
        if size == 1:
            extended = stream.read(min(8, stop - payload))
            if len(extended) != 8:
                _fail(UnsupportedPacketEvidence)
            size = int.from_bytes(extended, "big")
            payload += 8
        if size == 0 or start + size > stop or start + size < payload:
            _fail(UnsupportedPacketEvidence)
        yield kind, payload, start + size
        start += size
    if start != stop:
        _fail(PacketInspectionLimit)


def _one(boxes, kind, required=True):
    matches = [(start, stop) for name, start, stop in boxes if name == kind]
    if len(matches) > 1 or not matches and required:
        _fail(UnsupportedPacketEvidence)
    return matches[0] if matches else None


def _layout(stream, size, deadline):
    """Accept a single-track, unfragmented MP4 and only simple unit-rate edits."""
    if size > _MAX_FILE:
        _fail(PacketInspectionLimit)
    top = list(_boxes(stream, 0, size, deadline))
    moov = _one(top, b"moov")
    mdat = _one(top, b"mdat")
    if any(name == b"moof" for name, *_ in top):
        _fail(UnsupportedPacketEvidence)
    if moov[1] - moov[0] > _MAX_MOOV:
        _fail(PacketInspectionLimit)
    movie = list(_boxes(stream, *moov, deadline))
    if any(name in (b"mvex", b"cmov") for name, *_ in movie):
        _fail(UnsupportedPacketEvidence)
    track = _one(movie, b"trak")
    children = list(_boxes(stream, *track, deadline))
    table = _one(children, b"mdia")
    for kind in (b"minf", b"stbl", b"stsz"):
        table = _one(_boxes(stream, *table, deadline), kind)
    stream.seek(table[0])
    raw = stream.read(min(12, table[1] - table[0]))
    if len(raw) != 12 or raw[:4] != bytes(4):
        _fail(UnsupportedPacketEvidence)
    sample_size = int.from_bytes(raw[4:8], "big")
    sample_count = int.from_bytes(raw[8:12], "big")
    if sample_count > _MAX_PACKETS:
        _fail(PacketInspectionLimit)
    if not sample_count or table[1] - table[0] != 12 + (0 if sample_size else 4 * sample_count):
        _fail(UnsupportedPacketEvidence)
    edit = _one(children, b"edts", required=False)
    if edit is None:
        return mdat, None, sample_count

    header, header_end = _one(movie, b"mvhd")
    stream.seek(header)
    raw = stream.read(min(24, header_end - header))
    if not raw or raw[0] not in (0, 1):
        _fail(UnsupportedPacketEvidence)
    scale_end = 24 if raw[0] else 16
    scale = int.from_bytes(raw[scale_end - 4:scale_end], "big")
    if len(raw) < scale_end or scale == 0:
        _fail(UnsupportedPacketEvidence)
    start, end = _one(_boxes(stream, *edit, deadline), b"elst")
    if end - start > 48:
        _fail(UnsupportedPacketEvidence)
    stream.seek(start)
    raw = stream.read(end - start)
    if len(raw) < 8 or raw[0] not in (0, 1) or raw[1:4] != b"\0\0\0":
        _fail(UnsupportedPacketEvidence)
    width = 8 if raw[0] else 4
    count = int.from_bytes(raw[4:8], "big")
    if count not in (1, 2) or len(raw) != 8 + count * (2 * width + 4):
        _fail(UnsupportedPacketEvidence)
    durations, offsets = [], []
    for position in range(8, len(raw), 2 * width + 4):
        durations.append(int.from_bytes(raw[position:position + width], "big"))
        offsets.append(int.from_bytes(raw[position + width:position + 2 * width], "big", signed=True))
        if raw[position + 2 * width:position + 2 * width + 4] != b"\0\1\0\0":
            _fail(UnsupportedPacketEvidence)
    if not all(durations) or offsets[-1] < 0 or (count == 2 and offsets[0] != -1):
        _fail(UnsupportedPacketEvidence)
    lead = durations[0] if count == 2 else 0
    return mdat, (Fraction(lead, scale), Fraction(durations[-1], scale), Fraction(1, scale)), sample_count


def _integer(value):
    if type(value) is int and -(2**63) <= value < 2**63:
        return value
    if isinstance(value, str) and _INT.fullmatch(value) and -(2**63) <= int(value) < 2**63:
        return int(value)
    _fail(UnsupportedPacketEvidence)


def _resolve(data, plan, mdat, edit, sample_count, deadline):
    try:
        document = json.loads(data)
        stream, = document["streams"]
        rows = document["packets"]
        if not isinstance(rows, list) or stream["codec_name"] != "h264":
            _fail(UnsupportedPacketEvidence)
        index, origin, duration, count = (_integer(stream[key]) for key in
                                          ("index", "start_pts", "duration_ts", "nb_frames"))
        ratio = stream["time_base"].split("/")
        numerator, denominator = map(_integer, ratio)
        if not 0 < numerator <= 2**31 - 1 or not 0 < denominator <= 2**31 - 1:
            _fail(UnsupportedPacketEvidence)
        base = Fraction(numerator, denominator)
        if count > _MAX_PACKETS or len(rows) > _MAX_PACKETS:
            _fail(PacketInspectionLimit)
        if index != 0 or duration <= 0 or not rows or count != sample_count or count != len(rows):
            _fail(UnsupportedPacketEvidence)
        if edit is not None:
            start, span, tick = edit
            if abs(origin * base - start) > tick or abs(duration * base - span) > tick:
                _fail(PresentationMappingUnavailable)
        packets = []
        for order, row in enumerate(rows):
            _check_time(deadline)
            pts, dts, length, position, size, stream_index = (
                _integer(row[key]) for key in ("pts", "dts", "duration", "pos", "size", "stream_index")
            )
            flags = row["flags"]
            if (stream_index != index or not mdat[0] <= position < position + size <= mdat[1]
                    or length <= 0 or dts > pts or not isinstance(flags, str) or not flags
                    or any(flag not in "K_" for flag in flags)):
                _fail(UnsupportedPacketEvidence)
            if packets and packets[-1].dts >= dts:
                _fail(UnsupportedPacketEvidence)
            packets.append(_Packet(pts, dts, length, "K" in flags, order))
    except (AttributeError, KeyError, OverflowError, RecursionError, TypeError, ValueError):
        raise UnsupportedPacketEvidence(UnsupportedPacketEvidence.__doc__) from None

    presented = sorted(packets, key=lambda packet: packet.pts)
    end = origin + duration
    if presented[0].pts != origin or presented[-1].pts + presented[-1].duration != end:
        _fail(PresentationMappingUnavailable)
    for left, right in zip(presented, presented[1:]):
        if left.pts + left.duration > right.pts:
            _fail(PresentationMappingUnavailable)
    requested = origin + Fraction(plan.local_position_us, 1_000_000) / base
    target = next((packet for packet in presented if packet.pts <= requested < packet.pts + packet.duration), None)
    if target is None:
        _fail(PacketPositionUnrepresentable)
    anchor = max((packet for packet in packets[:target.order + 1] if packet.key and packet.pts <= target.pts),
                 key=lambda packet: packet.pts, default=None)
    if anchor is None:
        _fail(NoEligibleKeyframe)
    _check_time(deadline)
    difference = (target.pts - origin) * base * 1_000_000 - plan.local_position_us
    return PacketSeekResolution(plan.identity, plan.local_position_us, index, base, origin, duration,
                                target.pts, target.dts, anchor.pts, anchor.dts, difference)


def resolve_packet_seek(opened: OpenedRecording, plan: SeekPlan, *, ffprobe: str = "ffprobe") -> PacketSeekResolution:
    """Resolve against a live authorized handle. The host supplies a trusted FFprobe executable."""
    if type(opened) is not OpenedRecording:
        _fail(PacketMediaUnavailable)
    if type(plan) is not SeekPlan:
        _fail(SeekPlanMismatch)
    descriptor = opened.descriptor
    if plan._descriptor is not descriptor:
        _fail(SeekPlanMismatch)
    try:
        expected = plan_seek(descriptor, SeekRequest(plan.domain, plan.requested_position_us))
    except SeekPlanningError:
        raise SeekPlanMismatch(SeekPlanMismatch.__doc__) from None
    if type(plan.local_position_us) is not int or plan != expected:
        _fail(SeekPlanMismatch)
    deadline = monotonic() + _TIMEOUT
    try:
        with opened._borrow_media() as (stream, size):
            mdat, edit, sample_count = _layout(stream, size, deadline)
            stream.seek(0)
            command = [
                ffprobe, "-v", "error", "-max_alloc", str(_MAX_MOOV), "-nofind_stream_info",
                "-protocol_whitelist", "fd", "-f", "mov", "-enable_drefs", "0", "-use_absolute_path", "0",
                "-select_streams", "v:0", "-read_intervals", f"%+#{_MAX_PACKETS + 1}",
                "-show_packets", "-show_streams", "-show_entries",
                "stream=index,codec_name,time_base,start_pts,duration_ts,nb_frames"
                ":stream_tags=:stream_disposition=:packet=stream_index,pts,dts,duration,flags,pos,size",
                "-of", "json", "-fd", "0", "fd:",
            ]
            try:
                data = _probe_output(command, stream, deadline)
            except (OSError, TypeError, ValueError):
                raise PacketProbeUnavailable(PacketProbeUnavailable.__doc__) from None
            return _resolve(data, plan, mdat, edit, sample_count, deadline)
    except OSError:
        raise PacketMediaUnavailable(PacketMediaUnavailable.__doc__) from None
