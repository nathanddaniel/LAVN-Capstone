"""Read-only logical clips for independently inspected, marked 20 fps fixtures."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field, replace
from enum import Enum
from os import getpid
from threading import Event
from time import monotonic, monotonic_ns
from weakref import ref

from recording_catalog import CatalogError
from recording_decoder import DecoderVerificationError
from recording_index import ValidationState
import recording_media as media

from .event_association import Anchor, Association, AssociationStatus, References, SourceFrame
from .event_consumption import Consumption, ConsumptionStatus, _StopConsumption, _consume_event_span
from .event_persistence import EventRead
from .event_rendering import (
    MAX_RENDER_FRAMES, MAX_SOURCE_SECONDS, MAX_SPAN_SECONDS, Rendering, RenderStatus, render_event_span,
)
from .event_retrieval import (
    MAX_DIGEST_BYTES, MAX_GAPS, MAX_PLANNING_SECONDS, MAX_WINDOW_FRAMES, EvidenceWindow, Gap, GapReason,
    PlanStatus, RecordingSpan, RetrievalPlan, _DigestBudget, _SpanProof, _WorkLimit, _check_boundary, _draft,
    _interval, _issue_plan, _matches, _media_failure, _window, inspected_media_digest,
)


FRAME_US = 50_000
CLIP_US = 120_000_000
PRE_ROLL_US = 10_000_000
MAX_CLIP_UNITS = 32
MAX_CLIP_PLANNING_SECONDS = 5
MAX_UNIT_FRAMES = min(MAX_WINDOW_FRAMES, MAX_RENDER_FRAMES, MAX_SPAN_SECONDS * 1_000_000 // FRAME_US)


class ClipStatus(str, Enum):
    COMPLETE = "complete"
    PARTIAL = "partial"
    UNRESOLVED = "unresolved"
    DENIED = "authorization_denied"
    RESOURCE_LIMIT = "resource_limit"


class UnitStatus(str, Enum):
    READY = "ready"
    INVALID = "invalid_selection"
    DENIED = "authorization_denied"
    MISSING = "missing_or_removed_recording"
    CHANGED = "recording_version_changed"
    MEDIA_UNAVAILABLE = "invalid_or_unavailable_media"
    CATALOG_UNAVAILABLE = "catalog_unavailable"
    BOUNDARY_FAILED = "boundary_verification_failed"
    RESOURCE_LIMIT = "resource_limit"


class MissingPosition(str, Enum):
    PRE_ROLL = "pre_roll_unavailable"
    FUTURE = "future_footage_unverified"


@dataclass(frozen=True)
class ClipRequest:
    observations: EvidenceWindow
    anchor: SourceFrame
    first_sequence: int
    end_sequence: int
    pre_roll_us: int

    @property
    def duration_us(self):
        return (self.end_sequence - self.first_sequence) * FRAME_US


@dataclass(frozen=True)
class ClipGap:
    start_us: int
    end_us: int
    reason: GapReason | MissingPosition
    elapsed_us: None = None


@dataclass(frozen=True)
class ClipUnit:
    span: RecordingSpan
    start_us: int
    end_us: int


@dataclass(frozen=True)
class ClipPlan:
    status: ClipStatus
    request: ClipRequest | None = None
    units: tuple[ClipUnit, ...] = ()
    gaps: tuple[ClipGap, ...] = ()
    catalog_lookups: int = 0
    _issued: tuple | None = field(default=None, init=False, repr=False, compare=False)

    @property
    def verified_us(self):
        return sum(unit.end_us - unit.start_us for unit in self.units)


@dataclass(frozen=True)
class UnitResolution:
    status: UnitStatus
    digest_bytes: int | None = None
    gaps: tuple[ClipGap, ...] = ()
    _plan: RetrievalPlan | None = field(default=None, init=False, repr=False, compare=False)
    _owner: object = field(default=None, init=False, repr=False, compare=False)
    _binding: tuple = field(default=(), init=False, repr=False, compare=False)
    _revoked: Event = field(default_factory=Event, init=False, repr=False, compare=False)


def _allowed(policy, context, event_id):
    if context is None or type(event_id) is not str:
        return False
    try:
        return policy(context, event_id, "read_event_clip") is media.AuthorizationDecision.ALLOW
    except Exception:
        return False


def _require_clip_access(event_id, authorize_event, event_context, access, recording_context, identities):
    if not _allowed(authorize_event, event_context, event_id):
        raise media.MediaAuthorizationDenied
    for identity in identities:
        access._authorize_read(identity, recording_context)


def _catalog_extents(catalog, identities, deadline, reauthorize):
    metadata = {}
    for identity in identities:
        reauthorize((identity,))
        if monotonic() >= deadline:
            raise _WorkLimit
        try:
            entry = catalog.get_recording(identity).entry
        except CatalogError:
            reauthorize((identity,))
            metadata[identity] = GapReason.CATALOG_UNAVAILABLE
            continue
        reauthorize((identity,))
        if entry is None or entry.validation is ValidationState.MISSING:
            metadata[identity] = GapReason.MISSING_RECORDING
        elif entry.identity != identity or entry.validation is not ValidationState.VALID or not entry.duration_us:
            metadata[identity] = GapReason.MEDIA_UNAVAILABLE
        elif entry.duration_us > MAX_SOURCE_SECONDS * 1_000_000:
            metadata[identity] = GapReason.RESOURCE_LIMIT
        else:
            extent = entry.duration_us if entry.media is None else min(
                entry.duration_us, entry.media.end_us - entry.media.start_us,
            )
            metadata[identity] = extent, entry.duration_us
    return metadata


def _verify_positions(matches, problems, metadata):
    coordinates = defaultdict(set)
    verified = {}
    for sequence, (recording, frame) in matches.items():
        bounds = metadata[recording.identity]
        interval = _interval(frame)
        if isinstance(bounds, GapReason):
            problems[sequence] = bounds
        elif recording.media_sha256 is None:
            problems[sequence] = GapReason.VERSION_UNKNOWN
        elif isinstance(interval, GapReason):
            problems[sequence] = interval
        elif interval[1] - interval[0] != FRAME_US or interval[1] > bounds[0]:
            problems[sequence] = GapReason.UNSUPPORTED_INTERVAL
        else:
            coordinates[recording.identity].add(interval[0] - sequence * FRAME_US)
            verified[sequence] = recording, frame
    for sequence, (recording, _) in matches.items():
        if len(coordinates[recording.identity]) > 1:
            verified.pop(sequence, None)
            problems[sequence] = GapReason.DISCONTINUITY
    return verified


def _clip_gaps(request, problems, spans, metadata, last_observed):
    gaps = []
    for sequence, reason in sorted(problems.items()):
        if reason is GapReason.MISSING_SOURCE:
            if sequence < request.anchor.sequence:
                reason = MissingPosition.PRE_ROLL
            elif sequence > last_observed:
                reason = MissingPosition.FUTURE
        offset = (sequence - request.first_sequence) * FRAME_US
        if gaps and gaps[-1].reason is reason and gaps[-1].end_us == offset:
            gaps[-1] = replace(gaps[-1], end_us=offset + FRAME_US)
        else:
            gaps.append(ClipGap(offset, offset + FRAME_US, reason))
    for previous, current in zip(spans, spans[1:]):
        if previous.last_sequence + 1 != current.first_sequence:
            continue
        if previous.identity.session_id != current.identity.session_id:
            reason = GapReason.SESSION_BOUNDARY
        elif (previous.identity != current.identity and previous.end_us == metadata[previous.identity][1]
              and current.start_us == 0 and current.identity.segment_seq == previous.identity.segment_seq + 1):
            continue
        else:
            reason = GapReason.DISCONTINUITY
        offset = (current.first_sequence - request.first_sequence) * FRAME_US
        gaps.append(ClipGap(offset, offset, reason))
    return tuple(sorted(gaps, key=lambda gap: gap.start_us))


def _partition(spans, matches, first_sequence):
    units, proofs = [], []
    for span in spans:
        for first in range(span.first_sequence, span.last_sequence + 1, MAX_UNIT_FRAMES):
            if len(units) >= MAX_CLIP_UNITS:
                raise _WorkLimit
            last = min(first + MAX_UNIT_FRAMES - 1, span.last_sequence)
            recording, start_frame = matches[first]
            _, last_frame = matches[last]
            position = RecordingSpan(span.identity, _interval(start_frame)[0], _interval(last_frame)[1],
                                     first, last, span.reference_id)
            unit = ClipUnit(position, (first - first_sequence) * FRAME_US, (last + 1 - first_sequence) * FRAME_US)
            units.append(unit)
            proofs.append(_SpanProof(position, replace(position), recording.media_sha256, start_frame, last_frame))
    return tuple(units), tuple(proofs)


def plan_clip(event_id, event, association, references, catalog, access, recording_context, authorize_event, event_context,
              *, pre_roll_us=PRE_ROLL_US):
    """Describe the requested source-ordinal window without reading or opening media."""
    deadline = monotonic() + MAX_CLIP_PLANNING_SECONDS
    denied = ClipPlan(ClipStatus.DENIED)
    if not _allowed(authorize_event, event_context, event_id):
        return denied
    unresolved = ClipPlan(ClipStatus.UNRESOLVED)
    if type(event) is not EventRead or type(association) is not Association or type(references) is not References:
        return unresolved
    if event.event is None:
        return unresolved
    if event.event.confirmation.event_id != event_id:
        return denied
    if type(pre_roll_us) is not int or not 0 < pre_roll_us < CLIP_US or pre_roll_us % FRAME_US:
        return unresolved
    limited = ClipPlan(ClipStatus.RESOURCE_LIMIT)
    try:
        bounded = references._bounded()
    except ValueError:
        return unresolved
    if not bounded:
        return limited
    if getattr(access, "_catalog", None) is not catalog:
        return unresolved

    def reauthorize(identities):
        _require_clip_access(event_id, authorize_event, event_context, access, recording_context, identities)

    def checked_result(result, identities):
        try:
            reauthorize(identities)
        except (media.MediaAuthorizationDenied, media.MediaAuthorizationUnavailable):
            return denied
        return limited if monotonic() >= deadline else result

    observed, bridges, issue = _window(event, association, references)
    anchor = bridges.get(Anchor.FIRST)
    if anchor is None or anchor.status is not AssociationStatus.POSITION_VERIFIED:
        identities = (anchor.segment,) if anchor is not None and anchor.segment is not None else ()
        return checked_result(ClipPlan(ClipStatus.UNRESOLVED, gaps=(
            ClipGap(pre_roll_us, pre_roll_us, issue or GapReason.ANCHOR_UNRESOLVED),
        )), identities)
    source = anchor.detector.source
    first = source.sequence - pre_roll_us // FRAME_US
    end = first + CLIP_US // FRAME_US
    request = ClipRequest(observed, source, first, end, pre_roll_us)
    window = replace(observed, scope=source.scope, first_sequence=first, last_sequence=end - 1)
    recordings = tuple(recording for recording in references.recordings
                       if recording.identity.camera_id == source.scope.camera and any(
                           frame.source.scope == source.scope and first <= frame.source.sequence < end
                           for frame in recording.frames))
    identities = tuple(dict.fromkeys(recording.identity for recording in recordings))
    try:
        reauthorize(identities)
        metadata = _catalog_extents(catalog, identities, deadline, reauthorize)
    except (media.MediaAuthorizationDenied, media.MediaAuthorizationUnavailable):
        return denied
    except _WorkLimit:
        return checked_result(limited, identities)
    matches, problems = _matches(window, replace(references, recordings=recordings))
    last_observed = max((frame.source.sequence for recording in recordings for frame in recording.frames
                         if frame.source.scope == source.scope), default=source.sequence)
    matches = _verify_positions(matches, problems, metadata)
    match = matches.get(source.sequence)
    if (match is None or match[0].identity != anchor.segment or match[0].reference_id != anchor.recording_reference_id
            or match[1].presentation != anchor.presentation or _interval(match[1])[0] != anchor.segment_offset_us):
        reason = problems.get(source.sequence, GapReason.ANCHOR_UNRESOLVED)
        return checked_result(ClipPlan(ClipStatus.UNRESOLVED, gaps=(ClipGap(pre_roll_us, pre_roll_us, reason),),
                                       catalog_lookups=len(metadata)), identities)
    spans = _draft(matches, problems)
    if not any(span.first_sequence <= source.sequence <= span.last_sequence for span in spans):
        return checked_result(unresolved, identities)
    try:
        units, proofs = _partition(spans, matches, first)
    except _WorkLimit:
        return checked_result(limited, identities)
    gaps = _clip_gaps(request, problems, spans, metadata, last_observed)
    if len(gaps) > MAX_GAPS or monotonic() >= deadline:
        return checked_result(limited, identities)
    plan = ClipPlan(ClipStatus.PARTIAL if gaps else ClipStatus.COMPLETE, request, units, gaps, len(metadata))
    object.__setattr__(plan, "_issued", (ref(plan), getpid(), proofs))
    return checked_result(plan, identities)


def _unit_failure(error):
    if isinstance(error, (media.MediaAuthorizationDenied, media.MediaAuthorizationUnavailable)):
        return UnitStatus.DENIED
    reason = _media_failure(error, expected=True)
    return {GapReason.RECORDING_REMOVED: UnitStatus.MISSING, GapReason.RECORDING_CHANGED: UnitStatus.CHANGED,
            GapReason.CATALOG_UNAVAILABLE: UnitStatus.CATALOG_UNAVAILABLE, GapReason.RESOURCE_LIMIT: UnitStatus.RESOURCE_LIMIT
            }.get(reason, UnitStatus.MEDIA_UNAVAILABLE)


def resolve_clip_unit(event_id, clip, selected, access, recording_context, authorize_event, event_context, *,
                      ffprobe="ffprobe", ffmpeg="ffmpeg", clock_ns=monotonic_ns):
    """Reinspect just the selected recording and issue a new, normally expiring handoff."""
    deadline = monotonic() + MAX_PLANNING_SECONDS
    denied = UnitResolution(UnitStatus.DENIED)
    invalid = UnitResolution(UnitStatus.INVALID)
    if not _allowed(authorize_event, event_context, event_id):
        return denied
    if (type(clip) is not ClipPlan or clip._issued is None or clip._issued[0]() is not clip
            or clip._issued[1] != getpid()):
        return invalid
    request = clip.request
    if request.observations.event_id != event_id:
        return denied
    proof = next((proof for unit, proof in zip(clip.units, clip._issued[2]) if unit is selected), None)
    if proof is None or selected.span is not proof.span or proof.span != proof.original:
        return invalid
    span = proof.span

    def reauthorize():
        _require_clip_access(event_id, authorize_event, event_context, access, recording_context, (span.identity,))

    def checked_failure(status):
        if status is UnitStatus.DENIED:
            return denied
        try:
            reauthorize()
        except (media.MediaAuthorizationDenied, media.MediaAuthorizationUnavailable):
            return denied
        return UnitResolution(status)

    if monotonic() >= deadline:
        return UnitResolution(UnitStatus.RESOURCE_LIMIT)
    try:
        with access.open_recording(span.identity, recording_context) as opened:
            reauthorize()
            descriptor = opened.descriptor
            if descriptor.identity != span.identity:
                raise media.RecordingChanged
            if descriptor.duration_us > MAX_SOURCE_SECONDS * 1_000_000 or monotonic() >= deadline:
                raise _WorkLimit
            extent = descriptor.duration_us if descriptor.media is None else min(
                descriptor.duration_us, descriptor.media.end_us - descriptor.media.start_us,
            )
            digest, size = inspected_media_digest(opened, deadline=deadline, budget=_DigestBudget(MAX_DIGEST_BYTES))
            if digest != proof.media_sha256:
                raise media.RecordingChanged
            reauthorize()
            if span.end_us > extent or not _check_boundary(opened, proof.first, span.start_us, deadline, ffprobe, ffmpeg):
                raise DecoderVerificationError
            if proof.first != proof.last:
                reauthorize()
                if not _check_boundary(opened, proof.last, _interval(proof.last)[0], deadline, ffprobe, ffmpeg):
                    raise DecoderVerificationError
            reauthorize()
            if monotonic() >= deadline:
                raise _WorkLimit
            opened._check_open_snapshot()
    except (media.SeekPlanningError, DecoderVerificationError) as error:
        mapped = _unit_failure(error)
        return checked_failure(UnitStatus.BOUNDARY_FAILED if mapped is UnitStatus.MEDIA_UNAVAILABLE else mapped)
    except (media.MediaAccessError, OSError, _WorkLimit) as error:
        return checked_failure(_unit_failure(error))
    if monotonic() >= deadline:
        return checked_failure(UnitStatus.RESOURCE_LIMIT)
    window = replace(request.observations, first_sequence=span.first_sequence, last_sequence=span.last_sequence)
    gaps = tuple(Gap(gap.reason if isinstance(gap.reason, GapReason) else GapReason.MISSING_SOURCE,
                     request.first_sequence + gap.start_us // FRAME_US,
                     request.first_sequence + gap.end_us // FRAME_US - (gap.end_us > gap.start_us),
                     gap.end_us == gap.start_us) for gap in clip.gaps)
    plan = RetrievalPlan(PlanStatus.PARTIAL if gaps else PlanStatus.SUPPORTED, window, spans=(span,), gaps=gaps)
    _issue_plan(plan, (proof,), clock_ns)
    try:
        reauthorize()
    except (media.MediaAuthorizationDenied, media.MediaAuthorizationUnavailable):
        return denied
    if monotonic() >= deadline:
        return UnitResolution(UnitStatus.RESOURCE_LIMIT)
    if plan._handoff is None:
        return invalid
    result = UnitResolution(UnitStatus.READY, size, clip.gaps)
    object.__setattr__(result, "_plan", plan)
    object.__setattr__(result, "_owner", ref(result))
    object.__setattr__(result, "_binding", (access, recording_context, authorize_event, event_context))
    return result


def consume_clip_unit(event_id, resolved, access, recording_context, authorize_event, event_context, consumer, *,
                      ffprobe="ffprobe", ffmpeg="ffmpeg"):
    """Consume a freshly resolved unit with independent event and recording authorization."""
    denied = Consumption(ConsumptionStatus.AUTHORIZATION_DENIED)
    if (type(resolved) is not UnitResolution or resolved._owner is None or resolved._owner() is not resolved
            or not callable(consumer)):
        return Consumption(ConsumptionStatus.INVALID) if _allowed(authorize_event, event_context, event_id) else denied
    supplied = access, recording_context, authorize_event, event_context
    if not all(original is current for original, current in zip(resolved._binding, supplied, strict=True)):
        return denied
    plan = resolved._plan
    if plan.window.event_id != event_id or resolved._revoked.is_set():
        return denied
    if not _allowed(authorize_event, event_context, event_id):
        resolved._revoked.set()
        return denied

    def deliver(_opened, evidence, checkpoint, _deadline):
        if resolved._revoked.is_set() or not _allowed(authorize_event, event_context, event_id):
            raise _StopConsumption(ConsumptionStatus.AUTHORIZATION_DENIED)
        access._authorize_read(evidence.span.identity, recording_context)
        checkpoint()
        try:
            consumer(evidence)
        except Exception:
            raise _StopConsumption(ConsumptionStatus.CONSUMER_FAILED) from None

    result = _consume_event_span(plan, plan.spans[0], access, recording_context, deliver, ffprobe=ffprobe, ffmpeg=ffmpeg)
    if result.status is ConsumptionStatus.AUTHORIZATION_DENIED:
        resolved._revoked.set()
    return result


def render_clip_unit(event_id, resolved, access, recording_context, authorize_event, event_context, *,
                     ffprobe="ffprobe", ffmpeg="ffmpeg"):
    """Render only the original resolved unit under its original, still-valid grants."""
    denied = Rendering(RenderStatus.AUTHORIZATION_DENIED)
    if type(resolved) is not UnitResolution or resolved._owner is None or resolved._owner() is not resolved:
        return Rendering(RenderStatus.INVALID) if _allowed(authorize_event, event_context, event_id) else denied
    supplied = access, recording_context, authorize_event, event_context
    if not all(a is b for a, b in zip(resolved._binding, supplied, strict=True)):
        return denied
    plan = resolved._plan
    if plan.window.event_id != event_id or resolved._revoked.is_set():
        return denied
    span = plan.spans[0]

    def require_access(context, identity, action):
        if resolved._revoked.is_set():
            return media.AuthorizationDecision.DENY
        try:
            _require_clip_access(identity, authorize_event, context, access, recording_context, (span.identity,))
            if authorize_event(context, identity, action) is media.AuthorizationDecision.ALLOW:
                return media.AuthorizationDecision.ALLOW
        except Exception:
            pass
        resolved._revoked.set()
        return media.AuthorizationDecision.DENY

    outcome = render_event_span(event_id, plan, span, access, recording_context, require_access, event_context,
                                ffprobe=ffprobe, ffmpeg=ffmpeg)
    if (outcome.status is RenderStatus.AUTHORIZATION_DENIED
            or require_access(event_context, event_id, "render_event_footage") is not media.AuthorizationDecision.ALLOW):
        resolved._revoked.set()
        return denied
    return outcome
