"""Experimental recording timing model. All UTC intervals are estimates."""

import csv
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
import re
from typing import Sequence


_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_SESSION_ID = re.compile(r"([0-9]{8}T[0-9]{12}Z)-[a-f0-9]{32}")
_SEGMENT_NAME = re.compile(r"segment-([0-9]{6,18})\.mp4")
_MANIFEST_FILENAME = re.compile(r'^(?:"(segment-[0-9]{6,18}\.mp4)"|(segment-[0-9]{6,18}\.mp4))(?:,|\r?\n)')
_SECONDS = re.compile(r"([0-9]{1,12})(?:\.([0-9]{1,6}))?")
_INTEGER = re.compile(r"-?[0-9]{1,18}")


def utc_microseconds(instant: datetime) -> int:
    """Normalize an aware timestamp without floating point epoch conversion."""
    if not isinstance(instant, datetime) or instant.utcoffset() is None:
        raise ValueError("UTC conversion requires a timezone-aware datetime")
    delta = instant.astimezone(timezone.utc) - _EPOCH
    return (delta.days * 86400 + delta.seconds) * 1_000_000 + delta.microseconds


def _validate_int(value, name, minimum=None):
    if type(value) is not int or (minimum is not None and value < minimum):
        raise ValueError(f"invalid {name}")


@dataclass(frozen=True)
class RecordingSession:
    camera_id: str
    session_id: str
    created_utc_us: int = field(init=False)

    def __post_init__(self):
        if not isinstance(self.camera_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", self.camera_id):
            raise ValueError("invalid camera identity")
        match = _SESSION_ID.fullmatch(self.session_id) if isinstance(self.session_id, str) else None
        if not match:
            raise ValueError("invalid recording session identity")
        try:
            stamp = datetime.strptime(match[1], "%Y%m%dT%H%M%S%fZ").replace(tzinfo=timezone.utc)
        except ValueError:
            raise ValueError("invalid recording session timestamp") from None
        object.__setattr__(self, "created_utc_us", utc_microseconds(stamp))


@dataclass(frozen=True)
class ManifestSegment:
    session: RecordingSession
    sequence: int
    media_start_us: int
    media_end_us: int

    def __post_init__(self):
        if not isinstance(self.session, RecordingSession):
            raise ValueError("invalid segment session")
        _validate_int(self.sequence, "segment sequence", 0)
        if self.sequence >= 10**18:
            raise ValueError("segment sequence out of range")
        _validate_int(self.media_start_us, "media start", 0)
        _validate_int(self.media_end_us, "media end", self.media_start_us + 1)


def _manifest_offset(value: str) -> int:
    match = _SECONDS.fullmatch(value)
    if not match:
        raise ValueError("invalid manifest offset")
    return int(match[1]) * 1_000_000 + int((match[2] or "").ljust(6, "0"))


def parse_manifest_row(session: RecordingSession, line: str) -> ManifestSegment:
    """Parse a complete FFmpeg list row, preserving its session offsets exactly."""
    if not line.endswith("\n") or "\n" in line[:-1] or "\r" in line.removesuffix("\r\n"):
        raise ValueError("incomplete or multiline manifest row")
    try:
        row = next(csv.reader([line], strict=True))
    except csv.Error:
        raise ValueError("malformed manifest CSV") from None
    if len(row) != 3:
        raise ValueError("manifest row requires three fields")
    name = _SEGMENT_NAME.fullmatch(row[0])
    if not name or row[0] != f"segment-{int(name[1]):06d}.mp4":
        raise ValueError("invalid manifest segment filename")
    return ManifestSegment(session, int(name[1]), _manifest_offset(row[1]), _manifest_offset(row[2]))


def _validate_timeline(session: RecordingSession, segments: Sequence[ManifestSegment]) -> None:
    previous_end = 0
    for sequence, segment in enumerate(segments):
        if segment.session != session or segment.sequence != sequence:
            raise ValueError("manifest session or sequence changed")
        if segment.media_start_us < previous_end:
            raise ValueError("manifest timeline overlaps or resets")
        previous_end = segment.media_end_us


def parse_manifest(session: RecordingSession, text: str) -> tuple[ManifestSegment, ...]:
    """Validate a full completed.csv snapshot, including order and truncation."""
    segments = tuple(parse_manifest_row(session, line) for line in text.splitlines(keepends=True))
    _validate_timeline(session, segments)
    return segments


def parse_manifest_prefix(session: RecordingSession, text: str) -> tuple[ManifestSegment, ...]:
    """Validate complete rows in a live snapshot. Rows alone do not show publication."""
    return parse_manifest(session, text[:text.rfind("\n") + 1])


@dataclass(frozen=True)
class ManifestRecovery:
    rows: dict[int, ManifestSegment]
    available: bool = True
    rejected_rows: int = 0
    ambiguous_sequences: frozenset[int] = frozenset()
    reset_from_sequence: int | None = None
    incomplete_tail: bool = False


def recover_manifest_rows(session: RecordingSession, text: str | None) -> ManifestRecovery:
    """Recover independently usable rows from a bounded manifest snapshot."""
    if not isinstance(session, RecordingSession):
        raise ValueError("invalid manifest session")
    if text is None:
        return ManifestRecovery({}, available=False)

    rows = {}
    seen = set()
    ambiguous = set()
    rejected = 0
    offset = 0
    while (newline := text.find("\n", offset)) != -1:
        line = text[offset:newline + 1]
        offset = newline + 1
        try:
            row = parse_manifest_row(session, line)
        except ValueError:
            rejected += 1
            # Even a malformed complete row can dispute a canonical identity.
            claim = _MANIFEST_FILENAME.match(line)
            if claim:
                name = claim[1] or claim[2]
                sequence = int(name.removeprefix("segment-").removesuffix(".mp4"))
                if name == f"segment-{sequence:06d}.mp4":
                    if sequence in seen:
                        ambiguous.add(sequence)
                    seen.add(sequence)
            continue

        if row.sequence in seen:
            ambiguous.add(row.sequence)
        else:
            rows[row.sequence] = row
            seen.add(row.sequence)

    for sequence in ambiguous:
        rows.pop(sequence, None)

    # Starts must be nondecreasing in segment order. Ends can cross the next
    # start without implying a rewind. Once a rewind is observed, offsets in
    # the suffix cannot be placed in the original coordinates from CSV alone.
    reset_from = None
    previous_start = 0
    for sequence in sorted(rows):
        start = rows[sequence].media_start_us
        if start < previous_start:
            reset_from = sequence
            break
        previous_start = start
    if reset_from is not None:
        rows = {sequence: row for sequence, row in rows.items() if sequence < reset_from}
    return ManifestRecovery(rows, rejected_rows=rejected, ambiguous_sequences=frozenset(ambiguous),
                            reset_from_sequence=reset_from, incomplete_tail=offset < len(text))


@dataclass(frozen=True)
class ClockObservation:
    utc_us: int
    monotonic_us: int

    def __post_init__(self):
        _validate_int(self.utc_us, "observed UTC")
        _validate_int(self.monotonic_us, "observed monotonic clock", 0)


@dataclass(frozen=True)
class ProgressSample:
    session: RecordingSession
    clock: ClockObservation
    frame_count: int
    out_time_us: int | None
    terminal: bool

    def __post_init__(self):
        if not isinstance(self.session, RecordingSession) or not isinstance(self.clock, ClockObservation):
            raise ValueError("invalid progress session or observation")
        _validate_int(self.frame_count, "frame count", 0)
        if self.out_time_us is not None:
            _validate_int(self.out_time_us, "progress media time")
        if type(self.terminal) is not bool:
            raise ValueError("invalid progress marker")


def parse_progress_record(
    session: RecordingSession, lines: Sequence[str], clock: ClockObservation,
) -> ProgressSample:
    """Parse one block ending in progress=continue or progress=end."""
    fields = {}
    for index, line in enumerate(lines):
        if not line.endswith("\n"):
            raise ValueError("incomplete progress line")
        key, sep, value = line.rstrip("\r\n").partition("=")
        if not sep or key in fields or not re.fullmatch(r"[A-Za-z0-9_]+", key):
            raise ValueError("invalid or duplicate progress field")
        if key == "progress" and index != len(lines) - 1:
            raise ValueError("multiple progress blocks")
        fields[key] = value
    frame = fields.get("frame", "").strip()
    time = fields.get("out_time_us", "")
    marker = fields.get("progress")
    if (marker not in ("continue", "end") or not _INTEGER.fullmatch(frame)
            or (time != "N/A" and not _INTEGER.fullmatch(time))):
        raise ValueError("incomplete or malformed progress block")
    return ProgressSample(session, clock, int(frame), None if time == "N/A" else int(time), marker == "end")


class Confidence(str, Enum):
    SERVER_ESTIMATED = "server_estimated"
    LEGACY_ESTIMATED = "legacy_estimated"
    UNKNOWN = "unknown"


class TimingSource(str, Enum):
    PACED_PROGRESS = "paced_progress"
    PROVISIONAL_PROGRESS = "provisional_progress"
    RECONCILED_PROGRESS = "reconciled_progress"
    SESSION_CREATION = "session_creation"
    UNAVAILABLE = "unavailable"


class TimingIssue(str, Enum):
    INSUFFICIENT = "insufficient_evidence"
    SESSION_MISMATCH = "session_mismatch"
    MANIFEST_TIMELINE = "invalid_manifest_timeline"
    MEDIA_MISMATCH = "progress_manifest_or_duration_mismatch"
    CLOCK_JUMP = "utc_clock_discontinuity"
    TIMELINE_RESET = "progress_timeline_discontinuity"
    NOT_PACED = "progress_does_not_track_elapsed_time"


@dataclass(frozen=True)
class RecordingTime:
    confidence: Confidence
    provenance: TimingSource
    start_utc_us: int | None = None
    end_utc_us: int | None = None
    issue: TimingIssue | None = None
    # The experiment does not calibrate camera-to-server latency.
    uncertainty_us: None = field(default=None, init=False)

    def __post_init__(self):
        expected_source = {
            Confidence.SERVER_ESTIMATED: (
                TimingSource.PACED_PROGRESS, TimingSource.PROVISIONAL_PROGRESS, TimingSource.RECONCILED_PROGRESS,
            ),
            Confidence.LEGACY_ESTIMATED: (TimingSource.SESSION_CREATION,),
            Confidence.UNKNOWN: (TimingSource.UNAVAILABLE,),
        }
        if not isinstance(self.confidence, Confidence) or not any(
            self.provenance is source for source in expected_source[self.confidence]
        ):
            raise ValueError("invalid timestamp confidence or provenance")
        if self.confidence is Confidence.UNKNOWN:
            if self.start_utc_us is not None or self.end_utc_us is not None or not isinstance(self.issue, TimingIssue):
                raise ValueError("unknown timing requires a reason and no interval")
        else:
            _validate_int(self.start_utc_us, "estimated UTC start")
            _validate_int(self.end_utc_us, "estimated UTC end", self.start_utc_us + 1)
            if self.issue is not None:
                raise ValueError("estimated intervals cannot contain invalid timing evidence")

    @property
    def provisional(self) -> bool:
        return self.provenance is TimingSource.PROVISIONAL_PROGRESS


@dataclass(frozen=True)
class SegmentMetadata:
    segment: ManifestSegment
    media_duration_us: int
    recording_time: RecordingTime

    def __post_init__(self):
        if not isinstance(self.segment, ManifestSegment) or not isinstance(self.recording_time, RecordingTime):
            raise ValueError("invalid segment metadata")
        _validate_int(self.media_duration_us, "probed media duration", 1)


@dataclass(frozen=True)
class ClockPolicy:
    min_observation_span_us: int
    media_tolerance_us: int
    wall_tolerance_us: int
    pace_tolerance_us: int

    def __post_init__(self):
        _validate_int(self.min_observation_span_us, "minimum observation span", 1)
        _validate_int(self.media_tolerance_us, "media tolerance", 0)
        _validate_int(self.wall_tolerance_us, "UTC tolerance", 0)
        _validate_int(self.pace_tolerance_us, "pacing tolerance", 0)


@dataclass(frozen=True)
class PublishedSegment:
    """Facts supplied by the caller after the recorder's publication gate succeeds."""

    segment: ManifestSegment
    media_duration_us: int

    def __post_init__(self):
        if not isinstance(self.segment, ManifestSegment):
            raise ValueError("invalid published segment")
        _validate_int(self.media_duration_us, "probed media duration", 1)


@dataclass(frozen=True)
class PresentationMatch:
    """Presentation endpoint of the same output packet observed in a progress block.

    The caller must establish the packet correspondence independently of out_time_us.
    The endpoint is on the session media timeline, in microseconds.
    """

    sample: ProgressSample
    presentation_end_us: int

    def __post_init__(self):
        if not isinstance(self.sample, ProgressSample) or self.sample.terminal:
            raise ValueError("presentation match requires a nonterminal progress sample")
        _validate_int(self.presentation_end_us, "presentation endpoint", 0)


@dataclass(frozen=True)
class TerminalEvidence:
    """The actual last published segment and complete terminal progress record."""

    last_segment: PublishedSegment
    sample: ProgressSample

    def __post_init__(self):
        if (not isinstance(self.last_segment, PublishedSegment)
                or not isinstance(self.sample, ProgressSample) or not self.sample.terminal):
            raise ValueError("terminal evidence requires the last segment and progress=end")


def _progress_window_issue(
    samples: Sequence[ProgressSample], policy: ClockPolicy, *, max_gap_us: int | None = None,
) -> TimingIssue | None:
    # Compare adjacent samples and the whole observation window against the first sample.
    first = previous = samples[0]
    for current in samples[1:]:
        elapsed = current.clock.monotonic_us - previous.clock.monotonic_us
        if (elapsed <= 0 or current.frame_count < previous.frame_count
                or current.out_time_us < previous.out_time_us):
            return TimingIssue.TIMELINE_RESET
        if max_gap_us is not None and elapsed > max_gap_us:
            return TimingIssue.INSUFFICIENT
        for reference in (previous, first):
            elapsed = current.clock.monotonic_us - reference.clock.monotonic_us
            if abs(current.clock.utc_us - reference.clock.utc_us - elapsed) > policy.wall_tolerance_us:
                return TimingIssue.CLOCK_JUMP
            if abs(current.out_time_us - reference.out_time_us - elapsed) > policy.pace_tolerance_us:
                return TimingIssue.NOT_PACED
        previous = current
    if (first.out_time_us < 0 or first.frame_count == 0 or samples[-1].frame_count == first.frame_count
            or samples[-1].clock.monotonic_us - first.clock.monotonic_us < policy.min_observation_span_us):
        return TimingIssue.INSUFFICIENT
    return None


def _clock_evidence_issue(
    manifest: Sequence[ManifestSegment], durations_us: Sequence[int],
    samples: Sequence[ProgressSample], policy: ClockPolicy,
) -> TimingIssue | None:
    if not manifest or len(manifest) != len(durations_us) or len(samples) < 3:
        return TimingIssue.INSUFFICIENT
    session = manifest[0].session
    if any(sample.session != session for sample in samples):
        return TimingIssue.SESSION_MISMATCH
    try:
        _validate_timeline(session, manifest)
    except ValueError:
        return TimingIssue.MANIFEST_TIMELINE
    if (not samples[-1].terminal or any(sample.terminal for sample in samples[:-1])
            or any(sample.out_time_us is None for sample in samples)):
        return TimingIssue.INSUFFICIENT
    for row, duration in zip(manifest, durations_us):
        _validate_int(duration, "probed media duration", 1)
        if abs(row.media_end_us - row.media_start_us - duration) > policy.media_tolerance_us:
            return TimingIssue.MEDIA_MISMATCH
    if abs(samples[-1].out_time_us - manifest[-1].media_end_us) > policy.media_tolerance_us:
        return TimingIssue.MEDIA_MISMATCH

    if samples[0].out_time_us > manifest[-1].media_end_us:
        return TimingIssue.INSUFFICIENT
    return _progress_window_issue(samples, policy)


def _duration_matches(published: PublishedSegment, tolerance_us: int) -> bool:
    segment = published.segment
    return abs(segment.media_end_us - segment.media_start_us - published.media_duration_us) <= tolerance_us


def _segment_progress_window(
    segment: ManifestSegment, samples: Sequence[ProgressSample], tolerance_us: int,
) -> Sequence[ProgressSample]:
    # A fault after the first report covering this segment belongs to a later window.
    for index, sample in enumerate(samples):
        if sample.out_time_us is not None and sample.out_time_us >= segment.media_end_us - tolerance_us:
            return samples[:index + 1]
    return ()


def _active_evidence_issue(
    published: PublishedSegment, window: Sequence[ProgressSample], match: PresentationMatch | None,
    policy: ClockPolicy, max_gap_us: int,
) -> TimingIssue | None:
    segment = published.segment
    tolerance = policy.media_tolerance_us
    if not _duration_matches(published, tolerance):
        return TimingIssue.MEDIA_MISMATCH
    if len(window) < 3 or match is None:
        return TimingIssue.INSUFFICIENT
    if match.sample.session != segment.session or any(sample.session != segment.session for sample in window):
        return TimingIssue.SESSION_MISMATCH
    if match.sample not in window or any(sample.terminal or sample.out_time_us is None for sample in window):
        return TimingIssue.INSUFFICIENT
    if (not segment.media_start_us <= match.presentation_end_us <= segment.media_end_us
            or abs(match.sample.out_time_us - match.presentation_end_us) > tolerance):
        return TimingIssue.MEDIA_MISMATCH
    if window[0].out_time_us > segment.media_start_us + tolerance:
        return TimingIssue.INSUFFICIENT
    return _progress_window_issue(window, policy, max_gap_us=max_gap_us)


def _terminal_evidence_issue(
    published: PublishedSegment, samples: Sequence[ProgressSample], terminal: TerminalEvidence,
    policy: ClockPolicy, max_gap_us: int,
) -> TimingIssue | None:
    segment = published.segment
    last = terminal.last_segment
    if last.segment.session != segment.session or terminal.sample.session != segment.session:
        return TimingIssue.SESSION_MISMATCH
    if last.segment.sequence == segment.sequence:
        if last != published:
            return TimingIssue.MANIFEST_TIMELINE
    elif last.segment.sequence < segment.sequence or last.segment.media_start_us < segment.media_end_us:
        return TimingIssue.MANIFEST_TIMELINE
    if any(sample.session != segment.session for sample in samples):
        return TimingIssue.SESSION_MISMATCH
    if terminal.sample.out_time_us is None or any(sample.terminal or sample.out_time_us is None for sample in samples):
        return TimingIssue.INSUFFICIENT
    # Local evidence already passed. A later clock break or gap detaches the terminal
    # report from this segment, rather than invalidating the earlier observation window.
    if _progress_window_issue((*samples, terminal.sample), policy, max_gap_us=max_gap_us) is not None:
        return TimingIssue.INSUFFICIENT
    if (not _duration_matches(last, policy.media_tolerance_us)
            or abs(terminal.sample.out_time_us - last.segment.media_end_us) > policy.media_tolerance_us):
        return TimingIssue.MEDIA_MISMATCH
    return None


def estimate_finalized_segment(
    published: PublishedSegment, samples: Sequence[ProgressSample], policy: ClockPolicy, *,
    max_observation_gap_us: int, match: PresentationMatch | None = None,
    terminal: TerminalEvidence | None = None,
) -> SegmentMetadata:
    """Evaluate a published segment in a local window without needing progress=end.

    Supply observations in receipt order beginning at or before the segment start.
    To reconcile, extend the same observations through the last nonterminal block.
    A missing or discontinuous continuation leaves a usable provisional interval as-is.
    """
    if not isinstance(published, PublishedSegment):
        raise ValueError("publication evidence is required")
    _validate_int(max_observation_gap_us, "maximum observation gap", 1)
    segment = published.segment
    window = _segment_progress_window(segment, samples, policy.media_tolerance_us)
    issue = _active_evidence_issue(published, window, match, policy, max_observation_gap_us)
    source = TimingSource.PROVISIONAL_PROGRESS
    if issue is None and terminal is not None:
        result = _terminal_evidence_issue(published, samples, terminal, policy, max_observation_gap_us)
        if result is None:
            source = TimingSource.RECONCILED_PROGRESS
        elif result is not TimingIssue.INSUFFICIENT:
            issue = result
    if issue is not None:
        timing = RecordingTime(Confidence.UNKNOWN, TimingSource.UNAVAILABLE, issue=issue)
    else:
        origin = match.sample.clock.utc_us - match.presentation_end_us
        timing = RecordingTime(Confidence.SERVER_ESTIMATED, source,
                               origin + segment.media_start_us, origin + segment.media_end_us)
    return SegmentMetadata(segment, published.media_duration_us, timing)


def estimate_session(
    manifest: Sequence[ManifestSegment], durations_us: Sequence[int],
    samples: Sequence[ProgressSample], policy: ClockPolicy,
) -> tuple[SegmentMetadata, ...]:
    """Map a closed, checked session. Failed evidence never falls back to legacy UTC."""
    if len(manifest) != len(durations_us):
        raise ValueError("each segment requires one probed media duration")
    issue = _clock_evidence_issue(manifest, durations_us, samples, policy)
    if issue is not None:
        unknown = RecordingTime(Confidence.UNKNOWN, TimingSource.UNAVAILABLE, issue=issue)
        return tuple(SegmentMetadata(row, duration, unknown) for row, duration in zip(manifest, durations_us))

    # The first complete report anchors the output media clock to observed UTC.
    utc_origin = samples[0].clock.utc_us - samples[0].out_time_us
    return tuple(
        SegmentMetadata(row, duration, RecordingTime(
            Confidence.SERVER_ESTIMATED, TimingSource.PACED_PROGRESS,
            utc_origin + row.media_start_us, utc_origin + row.media_end_us,
        ))
        for row, duration in zip(manifest, durations_us)
    )


def estimate_legacy_segment(
    segment: ManifestSegment, media_duration_us: int, *, media_tolerance_us: int,
) -> SegmentMetadata:
    """Explicit opt-in estimate based on session creation, with unknown start-up delay."""
    _validate_int(media_duration_us, "probed media duration", 1)
    _validate_int(media_tolerance_us, "media tolerance", 0)
    if abs(segment.media_end_us - segment.media_start_us - media_duration_us) > media_tolerance_us:
        time = RecordingTime(Confidence.UNKNOWN, TimingSource.UNAVAILABLE, issue=TimingIssue.MEDIA_MISMATCH)
    else:
        origin = segment.session.created_utc_us
        time = RecordingTime(Confidence.LEGACY_ESTIMATED, TimingSource.SESSION_CREATION,
                             origin + segment.media_start_us, origin + segment.media_end_us)
    return SegmentMetadata(segment, media_duration_us, time)
