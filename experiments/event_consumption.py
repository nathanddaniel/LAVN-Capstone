"""Consume one verified event span inside a fresh, authorized managed open."""

from dataclasses import dataclass
from enum import Enum
from os import getpid
from time import monotonic, perf_counter_ns

import recording_media as media
from recording_decoder import DecoderVerificationError

from .event_association import Presentation, SourceFrame
from .event_retrieval import (
    MAX_CONSUMPTION_ATTEMPTS, EvidenceWindow, Gap, GapReason, PlanStatus, RecordingSpan, RetrievalPlan,
    _WorkLimit, _decode_boundary, _interval, _media_failure, _read_clock, inspected_media_digest,
)


MAX_OPERATION_SECONDS = 25


class ConsumptionStatus(str, Enum):
    CONSUMED = "consumed_verified_span"
    EXPIRED = "expired_plan"
    INVALID = "invalid_plan_or_selection"
    GAP = "explicit_gap"
    UNRESOLVED = "unresolved_plan"
    AUTHORIZATION_DENIED = "authorization_denied"
    VERSION_CHANGED = "recording_version_changed"
    MISSING_RECORDING = "missing_or_removed_recording"
    MEDIA_UNAVAILABLE = "invalid_or_unavailable_media"
    BOUNDARY_FAILED = "boundary_verification_failed"
    CATALOG_CONTENTION = "catalog_contention"
    CATALOG_UNAVAILABLE = "catalog_unavailable"
    RESOURCE_LIMIT = "resource_limit"
    CONSUMER_FAILED = "consumer_failed"


@dataclass(frozen=True)
class ConsumedFrame:
    source: SourceFrame
    presentation: Presentation
    local_position_us: int
    decoded_sha256: str


@dataclass(frozen=True)
class ConsumedEvidence:
    window: EvidenceWindow
    span: RecordingSpan
    first: ConsumedFrame
    last: ConsumedFrame
    gaps: tuple[Gap, ...]


@dataclass(frozen=True)
class Consumption:
    status: ConsumptionStatus
    evidence: ConsumedEvidence | None = None
    gap: Gap | None = None
    digest_ns: int | None = None
    boundary_ns: int | None = None


class _StopConsumption(Exception):
    def __init__(self, status):
        self.status = status


def _checkpoint(handoff, deadline):
    now = _read_clock(handoff.clock_ns)
    if now is None or now < handoff.budget.last_clock_ns:
        handoff.budget.last_clock_ns = 2**63
        raise _StopConsumption(ConsumptionStatus.INVALID)
    handoff.budget.last_clock_ns = now
    if now >= handoff.expires_ns:
        raise _StopConsumption(ConsumptionStatus.EXPIRED)
    if monotonic() >= deadline:
        raise _StopConsumption(ConsumptionStatus.RESOURCE_LIMIT)


def _intervals(proof, window):
    first, last = _interval(proof.first), _interval(proof.last)
    span = proof.span
    if (not isinstance(first, tuple) or not isinstance(last, tuple) or span.identity.camera_id != window.context.camera
            or proof.first.source.scope != window.scope or proof.last.source.scope != window.scope
            or not window.first_sequence <= proof.first.source.sequence == span.first_sequence
            or not span.last_sequence == proof.last.source.sequence <= window.last_sequence
            or (proof.first.presentation.origin_pts, proof.first.presentation.time_base)
            != (proof.last.presentation.origin_pts, proof.last.presentation.time_base)
            or not first[0] == span.start_us <= last[0] < last[1] == span.end_us
            or (proof.first != proof.last and (span.first_sequence >= span.last_sequence or first[1] > last[0]))):
        raise _StopConsumption(ConsumptionStatus.INVALID)
    return first[0], last[0]


def _consume_frame(opened, frame, offset, checkpoint, ffprobe, ffmpeg):
    verification = _decode_boundary(opened, frame, offset, ffprobe, ffmpeg, checkpoint=checkpoint)
    checkpoint()
    if verification is None:
        raise _StopConsumption(ConsumptionStatus.BOUNDARY_FAILED)
    return ConsumedFrame(frame.source, frame.presentation, offset, verification.target_frame_sha256)


def _failure(error):
    if isinstance(error, (media.MediaAuthorizationDenied, media.MediaAuthorizationUnavailable)):
        return ConsumptionStatus.AUTHORIZATION_DENIED
    if isinstance(error, (media.MediaCatalogBusy, media.MediaCatalogTimeout)):
        return ConsumptionStatus.CATALOG_CONTENTION
    reason = _media_failure(error, expected=True)
    mapped = {
        GapReason.RECORDING_REMOVED: ConsumptionStatus.MISSING_RECORDING,
        GapReason.RECORDING_CHANGED: ConsumptionStatus.VERSION_CHANGED,
        GapReason.CATALOG_UNAVAILABLE: ConsumptionStatus.CATALOG_UNAVAILABLE,
        GapReason.RESOURCE_LIMIT: ConsumptionStatus.RESOURCE_LIMIT,
    }
    if reason in mapped:
        return mapped[reason]
    if isinstance(error, (media.SeekPlanningError, DecoderVerificationError)):
        return ConsumptionStatus.BOUNDARY_FAILED
    return ConsumptionStatus.MEDIA_UNAVAILABLE


def consume_event_span(plan, selected, access, context, consumer, *, ffprobe="ffprobe", ffmpeg="ffmpeg"):
    """Call a trusted, bounded sink with decoded boundary evidence while the handle is live.

    The sink receives immutable evidence and owns no media handle. The caller must
    select the original span object. Passing an original gap returns that gap.
    """
    def deliver(_opened, evidence, _checkpoint, _deadline):
        try:
            consumer(evidence)
        except Exception:
            raise _StopConsumption(ConsumptionStatus.CONSUMER_FAILED) from None

    return _consume_event_span(plan, selected, access, context, deliver if callable(consumer) else None,
                               ffprobe=ffprobe, ffmpeg=ffmpeg)


def _consume_event_span(plan, selected, access, context, deliver, *, ffprobe, ffmpeg, before_release=None, deadline=None):
    """Run trusted internal work with the borrowed source, then close before returning."""
    if type(plan) is not RetrievalPlan:
        return Consumption(ConsumptionStatus.INVALID)
    if plan.status is PlanStatus.AUTHORIZATION_DENIED:
        return Consumption(ConsumptionStatus.AUTHORIZATION_DENIED)
    if plan.status is PlanStatus.UNRESOLVED:
        return Consumption(ConsumptionStatus.UNRESOLVED)
    if plan.status is PlanStatus.RESOURCE_LIMIT:
        return Consumption(ConsumptionStatus.RESOURCE_LIMIT)
    handoff = plan._handoff
    if (plan.status not in (PlanStatus.SUPPORTED, PlanStatus.PARTIAL) or handoff is None
            or handoff.owner() is not plan or handoff.process_id != getpid() or not callable(deliver)):
        return Consumption(ConsumptionStatus.INVALID)
    if deadline is None:
        deadline = monotonic() + MAX_OPERATION_SECONDS
    budget = handoff.budget
    if not budget.lock.acquire(blocking=False):
        return Consumption(ConsumptionStatus.RESOURCE_LIMIT)

    def checkpoint():
        _checkpoint(handoff, deadline)

    try:
        checkpoint()
        if type(selected) is Gap and any(gap is selected for gap in plan.gaps):
            return Consumption(ConsumptionStatus.GAP, gap=selected)
        proof = next((proof for proof in handoff.proofs if proof.span is selected), None)
        if proof is None or selected != proof.original or not any(span is selected for span in plan.spans):
            return Consumption(ConsumptionStatus.INVALID)
        if budget.attempts >= MAX_CONSUMPTION_ATTEMPTS or budget.digest.remaining == 0:
            return Consumption(ConsumptionStatus.RESOURCE_LIMIT)
        first_position, last_position = _intervals(proof, plan.window)
        checkpoint()
        budget.attempts += 1
        with access.open_recording(selected.identity, context) as opened:
            checkpoint()
            descriptor = opened.descriptor
            if descriptor.identity != selected.identity:
                raise media.RecordingChanged
            extent = descriptor.duration_us
            if descriptor.media is not None:
                extent = min(extent, descriptor.media.end_us - descriptor.media.start_us)
            if selected.end_us > extent:
                return Consumption(ConsumptionStatus.BOUNDARY_FAILED)
            started = perf_counter_ns()
            digest, _ = inspected_media_digest(opened, deadline=deadline, budget=budget.digest, checkpoint=checkpoint)
            digest_ns = perf_counter_ns() - started
            checkpoint()
            if digest != proof.media_sha256:
                raise media.RecordingChanged
            started = perf_counter_ns()
            first = _consume_frame(opened, proof.first, first_position, checkpoint, ffprobe, ffmpeg)
            last = first if proof.first == proof.last else _consume_frame(
                opened, proof.last, last_position, checkpoint, ffprobe, ffmpeg,
            )
            boundary_ns = perf_counter_ns() - started
            evidence = ConsumedEvidence(plan.window, selected, first, last, plan.gaps)
            checkpoint()
            deliver(opened, evidence, checkpoint, deadline)
            checkpoint()
            if before_release is not None:
                final_digest, _ = inspected_media_digest(opened, deadline=deadline, budget=budget.digest,
                                                         checkpoint=checkpoint)
                if final_digest != proof.media_sha256:
                    raise media.RecordingChanged
                checkpoint()
                before_release()
                checkpoint()
            opened._check_open_snapshot()
        return Consumption(ConsumptionStatus.CONSUMED, evidence, digest_ns=digest_ns, boundary_ns=boundary_ns)
    except _StopConsumption as error:
        return Consumption(error.status)
    except (media.MediaAccessError, media.SeekPlanningError, DecoderVerificationError, OSError, _WorkLimit) as error:
        return Consumption(_failure(error))
    finally:
        budget.lock.release()
