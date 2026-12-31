"""Read-only footage planning for independently inspected synthetic recordings."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field, replace
from enum import Enum
from hashlib import sha256
from os import getpid
from threading import Lock
from time import monotonic, monotonic_ns
from typing import Callable
from weakref import ReferenceType, ref

import recording_media as media
from recording_decoder import DecoderResourceLimit, DecoderTimeout, DecoderVerificationError, verify_decoded_target
from recording_index import SegmentId
from recording_packet_seek import PacketInspectionLimit, PacketInspectionTimeout, resolve_packet_seek

from .event_association import Anchor, AnchorAssociation, Association, AssociationStatus, RecordedFrame, References, SourceScope
from .event_confirmation import Evidence, SourceContext
from .event_persistence import EventRead, EventReadStatus


MAX_WINDOW_FRAMES = 1024
MAX_OBSERVED_WINDOW_NS = 120_000_000_000
MAX_SPANS = 16
MAX_GAPS = 32
MAX_FILE_BYTES = 32 * 1024 * 1024
MAX_DIGEST_BYTES = 64 * 1024 * 1024
MAX_PLANNING_SECONDS = 45
PLAN_VALIDITY_NS = 30_000_000_000
MAX_CONSUMPTION_ATTEMPTS = 2 * MAX_SPANS
# Existing packet and decoder interfaces each allow a five-second child operation.
BOUNDARY_SECONDS = 10


class PlanStatus(str, Enum):
    SUPPORTED = "supported_evidence_window"
    PARTIAL = "partial"
    UNRESOLVED = "unresolved"
    AUTHORIZATION_DENIED = "authorization_denied"
    RESOURCE_LIMIT = "resource_limit"


class GapReason(str, Enum):
    EVENT_UNAVAILABLE = "event_unavailable"
    ANCHOR_UNRESOLVED = "anchor_unresolved"
    SOURCE_SCOPE = "source_scope_mismatch"
    MISSING_SOURCE = "missing_source_evidence"
    AMBIGUOUS = "ambiguous_coverage"
    MISSING_RECORDING = "missing_recording"
    RECORDING_REMOVED = "recording_removed"
    RECORDING_CHANGED = "recording_changed"
    MEDIA_UNAVAILABLE = "invalid_or_unavailable_media"
    VERSION_UNKNOWN = "unverified_media_version"
    TIMING_UNKNOWN = "unknown_presentation_timing"
    UNSUPPORTED_INTERVAL = "unsupported_interval"
    DISCONTINUITY = "presentation_discontinuity"
    SESSION_BOUNDARY = "unverified_session_boundary"
    CATALOG_UNAVAILABLE = "catalog_contention_or_unavailability"
    RESOURCE_LIMIT = "resource_limit"


@dataclass(frozen=True)
class EvidenceWindow:
    event_id: str
    run_id: str
    context: SourceContext
    event_status: EventReadStatus
    first: Evidence
    last: Evidence
    last_anchor: Anchor
    scope: SourceScope | None = None
    first_sequence: int | None = None
    last_sequence: int | None = None


@dataclass(frozen=True)
class AnchorLocation:
    anchor: Anchor
    identity: SegmentId
    offset_us: int
    reference_id: str


@dataclass(frozen=True)
class RecordingSpan:
    identity: SegmentId
    start_us: int
    end_us: int
    first_sequence: int
    last_sequence: int
    reference_id: str


@dataclass(frozen=True)
class Gap:
    reason: GapReason
    first_sequence: int | None = None
    last_sequence: int | None = None
    between_spans: bool = False


@dataclass(frozen=True)
class RetrievalPlan:
    status: PlanStatus
    window: EvidenceWindow | None = None
    anchors: tuple[AnchorLocation, ...] = ()
    spans: tuple[RecordingSpan, ...] = ()
    gaps: tuple[Gap, ...] = ()
    _handoff: _PlanHandoff | None = field(default=None, init=False, repr=False, compare=False)


class _WorkLimit(Exception):
    pass


@dataclass
class _DigestBudget:
    remaining: int


@dataclass(frozen=True)
class _SpanProof:
    span: RecordingSpan
    original: RecordingSpan
    media_sha256: bytes
    first: RecordedFrame
    last: RecordedFrame


@dataclass
class _ConsumptionBudget:
    last_clock_ns: int
    attempts: int = 0
    lock: Lock = field(default_factory=Lock)
    digest: _DigestBudget = field(default_factory=lambda: _DigestBudget(MAX_DIGEST_BYTES))


@dataclass(frozen=True)
class _PlanHandoff:
    owner: ReferenceType[RetrievalPlan]
    process_id: int
    completed_ns: int
    expires_ns: int
    clock_ns: Callable[[], int]
    proofs: tuple[_SpanProof, ...]
    budget: _ConsumptionBudget


def _read_clock(clock_ns):
    try:
        now = clock_ns()
    except Exception:
        return None
    return now if type(now) is int and 0 <= now <= 2**63 - 1 else None


def inspected_media_digest(opened, *, deadline, budget=None, checkpoint=None):
    """Hash one bounded managed version, restoring the cursor and checking its snapshot."""
    with opened._borrow_media() as (stream, size):
        if size > MAX_FILE_BYTES or (budget is not None and size > budget.remaining):
            raise _WorkLimit
        if budget is not None:
            # A failed read or a changed snapshot may have consumed the whole file.
            budget.remaining -= size
        digest = sha256()
        remaining = size
        while remaining:
            if monotonic() >= deadline:
                raise _WorkLimit
            if checkpoint is not None:
                checkpoint()
            chunk = stream.read(min(128 * 1024, remaining))
            if not chunk:
                raise media.RecordingChanged
            digest.update(chunk)
            remaining -= len(chunk)
        if monotonic() >= deadline:
            raise _WorkLimit
        return digest.digest(), size


def _window(event_read, association, references):
    event = event_read.event
    confirmation = event.confirmation
    evidence = {Anchor.FIRST: confirmation.first_qualifying, Anchor.CONFIRMATION: confirmation.confirmation}
    last = Anchor.CONFIRMATION
    if event.terminal is not None:
        last = Anchor.LATEST
        evidence[last] = event.terminal.last_qualifying
    window = EvidenceWindow(confirmation.event_id, event.run_id, confirmation.context, event_read.status,
                            evidence[Anchor.FIRST], evidence[last], last)
    if (association.event_status is not event_read.status or type(association.anchors) is not tuple
            or len(association.anchors) != len(evidence)):
        return window, {}, GapReason.ANCHOR_UNRESOLVED
    bridges = {}
    for (kind, item), anchor in zip(evidence.items(), association.anchors):
        if (type(anchor) is not AnchorAssociation or anchor.anchor is not kind
                or anchor.event_id != window.event_id or anchor.run_id != window.run_id
                or anchor.context != window.context or anchor.evidence != item):
            return window, {}, GapReason.ANCHOR_UNRESOLVED
        matches = [ref for ref in references.detector if ref.run_id == window.run_id and ref.context == window.context
                   and ref.sequence == item.frame_sequence and ref.observed_ns == item.observed_ns]
        if len(matches) == 1 and matches[0] == anchor.detector:
            bridges[kind] = anchor
    if not bridges:
        return window, {}, GapReason.ANCHOR_UNRESOLVED
    available = list(bridges.values())
    start, end = available[0].detector.source, available[-1].detector.source
    if (start.scope != end.scope or start.scope.camera != window.context.camera or start.sequence > end.sequence
            or any(anchor.detector.source.scope != start.scope
                   or not start.sequence <= anchor.detector.source.sequence <= end.sequence
                   for anchor in bridges.values())):
        return window, {}, GapReason.SOURCE_SCOPE
    issue = None if Anchor.FIRST in bridges and last in bridges else GapReason.ANCHOR_UNRESOLVED
    return replace(window, scope=start.scope, first_sequence=start.sequence, last_sequence=end.sequence), bridges, issue


def _interval(frame):
    stamp = frame.presentation
    if stamp is None or stamp.origin_pts is None or stamp.duration_pts is None:
        return GapReason.TIMING_UNKNOWN
    start = (stamp.pts - stamp.origin_pts) * stamp.time_base * 1_000_000
    end = start + stamp.duration_pts * stamp.time_base * 1_000_000
    if start < 0 or end > 2**63 - 1 or start.denominator != 1 or end.denominator != 1:
        return GapReason.UNSUPPORTED_INTERVAL
    return start.numerator, end.numerator


def _matches(window, references):
    candidates = defaultdict(list)
    catalog_refs = defaultdict(list)
    for recording in references.recordings:
        if recording.identity.camera_id != window.context.camera:
            continue
        catalog_refs[recording.identity].append(recording)
        for frame in recording.frames:
            source = frame.source
            if source.scope == window.scope and window.first_sequence <= source.sequence <= window.last_sequence:
                candidates[source.sequence].append((recording, frame))
    certified = [row for row in references.coverage if row.scope == window.scope]
    matches = {}
    problems = {}
    for seq in range(window.first_sequence, window.last_sequence + 1):
        rows = candidates[seq]
        if len(rows) > 1 or (rows and len(catalog_refs[rows[0][0].identity]) > 1):
            problems[seq] = GapReason.AMBIGUOUS
        elif not rows or not any(row.first <= seq <= row.last for row in certified):
            problems[seq] = GapReason.MISSING_SOURCE
        else:
            matches[seq] = rows[0]
    return matches, problems


def _draft(matches, problems):
    spans = []
    extent = {}
    timeline = {}
    ambiguous = set()
    for seq, (recording, frame) in matches.items():
        identity = recording.identity
        interval = _interval(frame)
        stamp = frame.presentation
        if stamp is not None and stamp.origin_pts is not None:
            clock = stamp.time_base, stamp.origin_pts
            start = (stamp.pts - stamp.origin_pts) * stamp.time_base * 1_000_000
            if identity in timeline:
                prior_clock, prior_start = timeline[identity]
                if prior_clock != clock or start <= prior_start or start < extent.get(identity, 0):
                    ambiguous.add(identity)
            timeline[identity] = clock, start
        if isinstance(interval, GapReason):
            problems[seq] = interval
            continue
        start, end = interval
        extent[identity] = end
        prior = spans[-1] if spans else None
        if prior and prior.identity == identity and prior.last_sequence + 1 == seq and prior.end_us == start:
            spans[-1] = RecordingSpan(identity, prior.start_us, end, prior.first_sequence, seq, recording.reference_id)
        else:
            spans.append(RecordingSpan(identity, start, end, seq, seq, recording.reference_id))
    for seq, (recording, _) in matches.items():
        if recording.identity in ambiguous:
            problems[seq] = GapReason.AMBIGUOUS
    return [span for span in spans if span.identity not in ambiguous]


def _check_boundary(opened, frame, offset, deadline, ffprobe, ffmpeg):
    if monotonic() + BOUNDARY_SECONDS >= deadline:
        raise _WorkLimit
    return _decode_boundary(opened, frame, offset, ffprobe, ffmpeg) is not None


def _decode_boundary(opened, frame, offset, ffprobe, ffmpeg, *, checkpoint=None):
    plan = media.plan_seek(opened.descriptor, media.SeekRequest(media.SeekDomain.SEGMENT_RELATIVE, offset))
    if checkpoint is not None:
        checkpoint()
    packet = resolve_packet_seek(opened, plan, ffprobe=ffprobe)
    stamp = frame.presentation
    if (packet.target_pts, packet.origin_pts, packet.time_base) != (stamp.pts, stamp.origin_pts, stamp.time_base):
        return None
    if checkpoint is not None:
        checkpoint()
    decoded = verify_decoded_target(opened, packet, ffmpeg=ffmpeg)
    return decoded if decoded.actual_target_pts == stamp.pts else None


def _location(anchor, matches, recording, extent):
    candidate = matches.get(anchor.detector.source.sequence)
    if (candidate is None or candidate[0] is not recording or anchor.segment != recording.identity
            or anchor.recording_reference_id != recording.reference_id
            or anchor.status is not AssociationStatus.POSITION_VERIFIED):
        return None
    stamp = candidate[1].presentation
    if stamp is None or stamp.origin_pts is None or stamp != anchor.presentation:
        return None
    position = (stamp.pts - stamp.origin_pts) * stamp.time_base * 1_000_000
    if type(anchor.segment_offset_us) is not int or not 0 <= position == anchor.segment_offset_us < extent:
        return None
    return AnchorLocation(anchor.anchor, recording.identity, anchor.segment_offset_us, recording.reference_id)


def _media_failure(error, expected):
    if isinstance(error, media.RecordingMissing):
        return GapReason.RECORDING_REMOVED
    if isinstance(error, media.RecordingNotIndexed):
        return GapReason.RECORDING_REMOVED if expected else GapReason.MISSING_RECORDING
    if isinstance(error, media.RecordingChanged):
        return GapReason.RECORDING_CHANGED
    if isinstance(error, (media.MediaCatalogBusy, media.MediaCatalogUnavailable, media.MediaCatalogReplaced,
                          media.MediaCatalogIncompatible, media.MediaCatalogTimeout)):
        return GapReason.CATALOG_UNAVAILABLE
    if isinstance(error, (media.MediaResourceLimit, DecoderResourceLimit, DecoderTimeout,
                          PacketInspectionLimit, PacketInspectionTimeout, _WorkLimit)):
        return GapReason.RESOURCE_LIMIT
    return GapReason.MEDIA_UNAVAILABLE


def _gaps(problems):
    gaps = []
    for seq, reason in sorted(problems.items()):
        if gaps and gaps[-1].reason is reason and gaps[-1].last_sequence + 1 == seq:
            gaps[-1] = Gap(reason, gaps[-1].first_sequence, seq)
        else:
            gaps.append(Gap(reason, seq, seq))
    return gaps


def plan_event_retrieval(event_read, association, references, access, context, *, ffprobe="ffprobe", ffmpeg="ffmpeg",
                         clock_ns=monotonic_ns):
    """Plan one evidence window. Only the trusted caller receives the result."""
    if type(event_read) is not EventRead or type(association) is not Association or type(references) is not References:
        raise ValueError("validated event, association and reference evidence required")
    if event_read.event is None:
        return RetrievalPlan(PlanStatus.UNRESOLVED, gaps=(Gap(GapReason.EVENT_UNAVAILABLE),))
    limited = RetrievalPlan(PlanStatus.RESOURCE_LIMIT, gaps=(Gap(GapReason.RESOURCE_LIMIT),))
    if not references._bounded():
        return limited
    deadline = monotonic() + MAX_PLANNING_SECONDS
    window, bridges, issue = _window(event_read, association, references)
    if window.scope is None:
        return RetrievalPlan(PlanStatus.UNRESOLVED, window, gaps=(Gap(issue),))
    if (window.last_sequence - window.first_sequence >= MAX_WINDOW_FRAMES
            or window.last.observed_ns - window.first.observed_ns > MAX_OBSERVED_WINDOW_NS):
        return limited
    matches, problems = _matches(window, references)
    drafts = _draft(matches, problems)
    if len(drafts) > MAX_SPANS or len(_gaps(problems)) > MAX_GAPS:
        return limited

    sequences = defaultdict(list)
    for seq, (recording, _) in matches.items():
        sequences[recording.identity].append(seq)
    verified, locations, bounds, proofs = [], [], {}, []
    budget = _DigestBudget(MAX_DIGEST_BYTES)
    for identity, numbers in sequences.items():
        recording = matches[numbers[0]][0]
        checked_spans, checked_anchors = [], []
        try:
            if monotonic() >= deadline:
                raise _WorkLimit
            with access.open_recording(identity, context) as opened:
                descriptor = opened.descriptor
                if descriptor.identity != identity:
                    raise media.RecordingChanged
                if recording.media_sha256 is None:
                    for seq in numbers:
                        problems[seq] = GapReason.VERSION_UNKNOWN
                    continue
                digest, _ = inspected_media_digest(opened, deadline=deadline, budget=budget)
                if digest != recording.media_sha256:
                    raise media.RecordingChanged
                duration = descriptor.duration_us
                extent = duration if descriptor.media is None else min(
                    duration, descriptor.media.end_us - descriptor.media.start_us)
                for anchor in bridges.values():
                    location = _location(anchor, matches, recording, extent)
                    if location is not None:
                        checked_anchors.append(location)
                for span in drafts:
                    if span.identity != identity:
                        continue
                    try:
                        first = matches[span.first_sequence][1]
                        last = matches[span.last_sequence][1]
                        last_start, _ = _interval(last)
                        valid = (span.end_us <= extent
                                 and _check_boundary(opened, first, span.start_us, deadline, ffprobe, ffmpeg)
                                 and (first == last or _check_boundary(opened, last, last_start, deadline, ffprobe, ffmpeg)))
                        reason = GapReason.UNSUPPORTED_INTERVAL
                    except (media.SeekPlanningError, DecoderVerificationError, _WorkLimit) as error:
                        reason = _media_failure(error, True)
                        valid = False
                    if valid:
                        checked_spans.append(_SpanProof(span, replace(span), digest, first, last))
                    else:
                        for seq in range(span.first_sequence, span.last_sequence + 1):
                            problems[seq] = reason
            bounds[identity] = duration
            proofs.extend(checked_spans)
            verified.extend(proof.span for proof in checked_spans)
            locations.extend(checked_anchors)
        except (media.MediaAuthorizationDenied, media.MediaAuthorizationUnavailable):
            return RetrievalPlan(PlanStatus.AUTHORIZATION_DENIED)
        except (media.MediaAccessError, OSError, _WorkLimit) as error:
            expected = any(anchor.segment == identity for anchor in bridges.values())
            for seq in numbers:
                problems[seq] = _media_failure(error, expected)

    verified.sort(key=lambda span: span.first_sequence)
    gaps = _gaps(problems)
    for prior, current in zip(verified, verified[1:]):
        if prior.last_sequence + 1 != current.first_sequence:
            continue
        if prior.identity.session_id != current.identity.session_id:
            reason = GapReason.SESSION_BOUNDARY
        elif (prior.identity != current.identity and prior.end_us == bounds[prior.identity] and current.start_us == 0
              and current.identity.segment_seq == prior.identity.segment_seq + 1):
            continue
        else:
            reason = GapReason.DISCONTINUITY
        gaps.append(Gap(reason, prior.last_sequence, current.first_sequence, True))
    if len(gaps) > MAX_GAPS:
        return limited
    gaps.sort(key=lambda gap: gap.first_sequence)
    if issue:
        if len(gaps) == MAX_GAPS:
            return limited
        gaps.insert(0, Gap(issue))
    locations.sort(key=lambda location: list(Anchor).index(location.anchor))
    status = PlanStatus.SUPPORTED if verified and not gaps else PlanStatus.PARTIAL if verified else PlanStatus.UNRESOLVED
    if not verified and any(gap.reason is GapReason.RESOURCE_LIMIT for gap in gaps):
        status = PlanStatus.RESOURCE_LIMIT
    return _issue_plan(RetrievalPlan(status, window, tuple(locations), tuple(verified), tuple(gaps)), proofs, clock_ns)


def _issue_plan(plan, proofs, clock_ns):
    """Seal newly verified span proofs. This never updates an issued handoff."""
    if proofs and plan._handoff is None:
        completed = _read_clock(clock_ns)
        if completed is not None and completed <= 2**63 - 1 - PLAN_VALIDITY_NS:
            handoff = _PlanHandoff(ref(plan), getpid(), completed, completed + PLAN_VALIDITY_NS, clock_ns,
                                   tuple(proofs), _ConsumptionBudget(completed))
            object.__setattr__(plan, "_handoff", handoff)
    return plan
