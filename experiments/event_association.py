"""Bounded, read-only association through independently verified fixture evidence.

Use the existing scripts directory on the import path for the catalog contract.
This component only performs exact catalog identity lookups and never opens media.
"""

from dataclasses import dataclass, replace
from enum import Enum
from fractions import Fraction
import re

from recording_catalog import CatalogEntry, CatalogError, Lookup, MediaInterval
from recording_index import SegmentId, ValidationState

from .event_confirmation import Evidence, SourceContext
from .event_persistence import EventRead, EventReadStatus


MAX_DETECTOR_REFERENCES = 2048
MAX_SEGMENTS = 8
MAX_FRAMES_PER_SEGMENT = 1024
MAX_COVERAGE_RANGES = 16
_MAX_INT = 2**63 - 1
_SCOPE = re.compile(r"[a-f0-9]{32}", re.ASCII)
_TOKEN = re.compile(r"[A-Za-z0-9_-]{1,64}", re.ASCII)


class Anchor(str, Enum):
    FIRST = "first_qualifying"
    CONFIRMATION = "confirmation"
    LATEST = "latest_qualifying"


class AssociationStatus(str, Enum):
    POSITION_VERIFIED = "position_verified"
    MISSING_BRIDGE = "missing_source_bridge"
    MISSING_RECORDING = "missing_recording"
    AMBIGUOUS_SOURCE = "ambiguous_source_frame"
    MULTIPLE_SEGMENTS = "multiple_segments"
    TIMING_INCOMPLETE = "presentation_timing_incomplete"
    WRONG_CAMERA = "wrong_camera"
    WRONG_CONTEXT = "wrong_run_activation_or_generation"
    UNREPRESENTABLE = "unrepresentable_position"
    OUTSIDE_DURATION = "outside_half_open_duration"
    CATALOG_UNAVAILABLE = "catalog_unavailable"
    CATALOG_INVALID = "catalog_entry_invalid"
    INSUFFICIENT_COVERAGE = "insufficient_reference_coverage"
    RESOURCE_LIMIT = "resource_limit"


def _int(value, lower=0):
    return type(value) is int and lower <= value <= _MAX_INT


def _token(value, pattern):
    return type(value) is str and len(value) <= 64 and pattern.fullmatch(value) is not None


@dataclass(frozen=True)
class SourceScope:
    fixture_run: str
    camera: str
    publisher_generation: int

    def __post_init__(self):
        if (not _token(self.fixture_run, _SCOPE) or not _token(self.camera, _TOKEN)
                or not _int(self.publisher_generation, 1)):
            raise ValueError("invalid synthetic source scope")


@dataclass(frozen=True)
class SourceFrame:
    scope: SourceScope
    sequence: int

    def __post_init__(self):
        if type(self.scope) is not SourceScope or not _int(self.sequence):
            raise ValueError("invalid synthetic source frame")


@dataclass(frozen=True)
class DetectorReference:
    run_id: str
    context: SourceContext
    sequence: int
    observed_ns: int
    source: SourceFrame
    reference_id: str

    def __post_init__(self):
        if (not _token(self.run_id, _SCOPE) or type(self.context) is not SourceContext
                or type(self.source) is not SourceFrame or not _int(self.sequence) or not _int(self.observed_ns)
                or not _token(self.reference_id, _TOKEN)):
            raise ValueError("invalid detector reference")


@dataclass(frozen=True)
class Presentation:
    pts: int
    time_base: Fraction
    origin_pts: int | None
    duration_pts: int | None = None

    def __post_init__(self):
        if (not _int(self.pts, -2**63) or type(self.time_base) is not Fraction
                or not _int(self.time_base.numerator, 1) or not _int(self.time_base.denominator, 1)
                or (self.origin_pts is not None and not _int(self.origin_pts, -2**63))
                or (self.duration_pts is not None and not _int(self.duration_pts, 1))):
            raise ValueError("invalid presentation reference")


@dataclass(frozen=True)
class RecordedFrame:
    source: SourceFrame
    presentation: Presentation | None

    def __post_init__(self):
        if (type(self.source) is not SourceFrame
                or (self.presentation is not None and type(self.presentation) is not Presentation)):
            raise ValueError("invalid recorded frame reference")


@dataclass(frozen=True)
class RecordingReference:
    identity: SegmentId
    frames: tuple[RecordedFrame, ...]
    reference_id: str
    media_sha256: bytes | None = None

    def __post_init__(self):
        if (type(self.identity) is not SegmentId or type(self.frames) is not tuple
                or not _token(self.reference_id, _TOKEN)
                or (self.media_sha256 is not None
                    and (type(self.media_sha256) is not bytes or len(self.media_sha256) != 32))):
            raise ValueError("invalid recording reference")


@dataclass(frozen=True)
class Coverage:
    """Trusted observer's inclusive source sequence interval with exhaustive eligibility checks."""

    scope: SourceScope
    first: int
    last: int

    def __post_init__(self):
        if type(self.scope) is not SourceScope or not _int(self.first) or not _int(self.last, self.first):
            raise ValueError("invalid reference coverage")


@dataclass(frozen=True)
class References:
    detector: tuple[DetectorReference, ...] = ()
    recordings: tuple[RecordingReference, ...] = ()
    coverage: tuple[Coverage, ...] = ()

    def __post_init__(self):
        if any(type(rows) is not tuple for rows in (self.detector, self.recordings, self.coverage)):
            raise ValueError("reference collections must be immutable tuples")

    def _bounded(self):
        if (len(self.detector) > MAX_DETECTOR_REFERENCES or len(self.recordings) > MAX_SEGMENTS
                or len(self.coverage) > MAX_COVERAGE_RANGES):
            return False
        for rows, expected in ((self.detector, DetectorReference), (self.recordings, RecordingReference),
                               (self.coverage, Coverage)):
            if any(type(row) is not expected for row in rows):
                raise ValueError("invalid association reference row")
        for segment in self.recordings:
            if len(segment.frames) > MAX_FRAMES_PER_SEGMENT:
                return False
            if any(type(frame) is not RecordedFrame for frame in segment.frames):
                raise ValueError("invalid segment frame reference")
        return True


@dataclass(frozen=True)
class AnchorAssociation:
    event_id: str
    run_id: str
    context: SourceContext
    anchor: Anchor
    evidence: Evidence
    status: AssociationStatus
    detector: DetectorReference | None = None
    segment: SegmentId | None = None
    recording_reference_id: str | None = None
    presentation: Presentation | None = None
    segment_offset_us: int | None = None
    session_offset_us: int | None = None


@dataclass(frozen=True)
class Association:
    event_status: EventReadStatus
    anchors: tuple[AnchorAssociation, ...] = ()


def _associate_anchor(result, refs, lookup):
    candidates = [item for item in refs.detector if item.sequence == result.evidence.frame_sequence
                  and item.observed_ns == result.evidence.observed_ns]
    exact = [item for item in candidates if item.run_id == result.run_id and item.context == result.context]
    if not exact:
        if any(item.context.camera == result.context.camera for item in candidates):
            return replace(result, status=AssociationStatus.WRONG_CONTEXT)
        return replace(result, status=AssociationStatus.WRONG_CAMERA) if candidates else result
    if len(exact) != 1:
        return replace(result, status=AssociationStatus.AMBIGUOUS_SOURCE)
    detector, = exact
    result = replace(result, detector=detector)
    source = detector.source
    if source.scope.camera != result.context.camera:
        return replace(result, status=AssociationStatus.WRONG_CAMERA)
    if not any(row.scope == source.scope and row.first <= source.sequence <= row.last for row in refs.coverage):
        return replace(result, status=AssociationStatus.INSUFFICIENT_COVERAGE)
    matches = [(segment, frame) for segment in refs.recordings for frame in segment.frames if frame.source == source]
    if not matches:
        return replace(result, status=AssociationStatus.MISSING_RECORDING)
    if len({segment.identity for segment, _ in matches}) > 1:
        return replace(result, status=AssociationStatus.MULTIPLE_SEGMENTS)
    if len(matches) != 1:
        return replace(result, status=AssociationStatus.AMBIGUOUS_SOURCE)
    segment, frame = matches[0]
    if segment.identity.camera_id != result.context.camera:
        return replace(result, status=AssociationStatus.WRONG_CAMERA)
    try:
        found = lookup(segment.identity)
    except CatalogError:
        return replace(result, status=AssociationStatus.CATALOG_UNAVAILABLE)
    if type(found) is not Lookup:
        return replace(result, status=AssociationStatus.CATALOG_INVALID)
    entry = found.entry
    if entry is None or (type(entry) is CatalogEntry and entry.validation is ValidationState.MISSING):
        return replace(result, status=AssociationStatus.MISSING_RECORDING)
    if (type(entry) is not CatalogEntry or entry.identity != segment.identity
            or entry.validation is not ValidationState.VALID
            or not _int(entry.published_utc_us) or not _int(entry.duration_us, 1)):
        return replace(result, status=AssociationStatus.CATALOG_INVALID)
    media = entry.media
    if media is not None and (type(media) is not MediaInterval or not _int(media.start_us)
                              or not _int(media.end_us, media.start_us + 1)):
        return replace(result, status=AssociationStatus.CATALOG_INVALID)
    result = replace(result, segment=segment.identity, recording_reference_id=segment.reference_id,
                     presentation=frame.presentation)
    if frame.presentation is None or frame.presentation.origin_pts is None:
        return replace(result, status=AssociationStatus.TIMING_INCOMPLETE)
    timing = frame.presentation
    offset = (timing.pts - timing.origin_pts) * timing.time_base * 1_000_000
    if not 0 <= offset < entry.duration_us:
        return replace(result, status=AssociationStatus.OUTSIDE_DURATION)
    if media is not None and offset >= media.end_us - media.start_us:
        return replace(result, status=AssociationStatus.OUTSIDE_DURATION)
    if offset.denominator != 1:
        return replace(result, status=AssociationStatus.UNREPRESENTABLE)
    return replace(result, status=AssociationStatus.POSITION_VERIFIED, segment_offset_us=offset.numerator)


def associate_event(event_read, references, catalog):
    """Associate up to three persisted observations, with at most three exact catalog lookups."""
    if type(event_read) is not EventRead or type(references) is not References:
        raise ValueError("expected a validated event read and immutable references")
    if event_read.event is None:
        return Association(event_read.status)
    item = event_read.event
    event = item.confirmation
    anchors = [(Anchor.FIRST, event.first_qualifying), (Anchor.CONFIRMATION, event.confirmation)]
    if item.terminal is not None:
        anchors.append((Anchor.LATEST, item.terminal.last_qualifying))
    bounded = references._bounded()
    results = []
    for anchor, evidence in anchors:
        initial = AnchorAssociation(event.event_id, item.run_id, event.context, anchor, evidence,
                                    AssociationStatus.MISSING_BRIDGE if bounded else AssociationStatus.RESOURCE_LIMIT)
        results.append(_associate_anchor(initial, references, catalog.get_recording) if bounded else initial)
    return Association(event_read.status, tuple(results))
