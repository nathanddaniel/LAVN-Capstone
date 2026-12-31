"""Bounded, synchronous event confirmation over the experimental model contract."""

from dataclasses import dataclass, replace
from enum import Enum
from fractions import Fraction
from time import monotonic_ns
from uuid import uuid4

from .detector_input import CAMERA_ID, ImageFormat
from .model_adapter import (
    MAX_ACTIVE, MAX_LABEL_BYTES, MODEL_KEY, RESULT_AGE_S, FindingKind, ModelResult,
    ResultFailure, validate_findings,
)


SECOND = 1_000_000_000
RESULT_AGE_NS = round(RESULT_AGE_S * SECOND)
MAX_POLICY_NS = 60 * SECOND
MAX_OBSERVATIONS = 1200
_KINDS = frozenset(FindingKind)


def _bounded_identity(value, pattern):
    return type(value) is str and 0 < len(value) <= 64 and pattern.fullmatch(value) is not None


@dataclass(frozen=True)
class EventRule:
    kind: FindingKind
    label: str
    minimum_confidence: float | None = None
    confirm_ns: int = SECOND // 2
    confirm_count: int = 2
    clear_ns: int = SECOND
    clear_count: int = 2
    max_gap_ns: int = SECOND

    def __post_init__(self):
        if (type(self.kind) is not FindingKind or type(self.label) is not str
                or not 0 < len(self.label) <= MAX_LABEL_BYTES or not self.label.isprintable()
                or len(self.label.encode("utf-8")) > MAX_LABEL_BYTES):
            raise ValueError("invalid event target")
        confidence = self.minimum_confidence
        if confidence is not None and (type(confidence) not in (int, float) or not 0 <= confidence <= 1):
            raise ValueError("invalid event confidence")
        if any(type(value) is not int or not 1 <= value <= MAX_POLICY_NS
               for value in (self.confirm_ns, self.clear_ns, self.max_gap_ns)):
            raise ValueError("event durations outside fixture limits")
        if any(type(value) is not int or not 2 <= value <= MAX_OBSERVATIONS
               for value in (self.confirm_count, self.clear_count)):
            raise ValueError("event observation counts outside fixture limits")


@dataclass(frozen=True)
class SourceContext:
    camera: str
    model_id: str
    model_version: str
    activation_id: str
    reader_generation: int

    def __post_init__(self):
        if (not _bounded_identity(self.camera, CAMERA_ID) or not _bounded_identity(self.activation_id, CAMERA_ID)
                or not _bounded_identity(self.model_id, MODEL_KEY)
                or not _bounded_identity(self.model_version, MODEL_KEY)
                or type(self.reader_generation) is not int or self.reader_generation < 1):
            raise ValueError("invalid event source context")


class ClosureReason(Enum):
    CLEARED = "cleared"
    EVIDENCE_UNAVAILABLE = "evidence_unavailable"
    SOURCE_INVALIDATED = "source_invalidated"
    CONTEXT_REPLACED = "context_replaced"


@dataclass(frozen=True)
class Evidence:
    frame_sequence: int
    observed_ns: int
    completed_ns: int
    source_pts: int | None
    source_time_base: Fraction | None


@dataclass(frozen=True)
class EventTransition:
    event_id: str
    context: SourceContext
    rule: EventRule
    first_qualifying: Evidence
    confirmation: Evidence
    confirmed_ns: int
    last_qualifying: Evidence
    closed_ns: int | None = None
    reason: ClosureReason | None = None

    @property
    def capture_utc(self):
        return None


@dataclass
class _Camera:
    context: SourceContext
    rule: EventRule
    last_seen: Evidence | None = None
    last_success_ns: int | None = None
    run_first: Evidence | None = None
    run_count: int = 0
    active: EventTransition | None = None

    def reset_run(self):
        self.run_first = None
        self.run_count = 0

    def extend_run(self, evidence, duration, minimum_count):
        if self.run_first is None:
            self.run_first = evidence
        self.run_count = min(minimum_count, self.run_count + 1)
        return self.run_count >= minimum_count and evidence.observed_ns - self.run_first.observed_ns >= duration

    def close(self, now, reason):
        self.reset_run()
        self.last_success_ns = None
        active, self.active = self.active, None
        return () if active is None else (replace(active, closed_ns=now, reason=reason),)


class EventConfirmation:
    """Call from one collector. Lifecycle registrations come from the trusted owner."""

    def __init__(self, *, clock=monotonic_ns):
        if not callable(clock):
            raise ValueError("expected a monotonic clock")
        self._clock = clock
        self._last_now = 0
        self._cameras = {}

    def _now(self):
        now = self._clock()
        if type(now) is not int or now < self._last_now:
            raise ValueError("invalid or regressing event clock")
        self._last_now = now
        return now

    def register(self, context, rule):
        if type(context) is not SourceContext or type(rule) is not EventRule:
            raise ValueError("expected a validated event context and rule")
        current = self._cameras.get(context.camera)
        if current is None and len(self._cameras) >= MAX_ACTIVE:
            raise RuntimeError("event confirmation camera capacity reached")
        if current is not None:
            if context.reader_generation < current.context.reader_generation:
                raise ValueError("event source generation regressed")
            if current.context == context:
                if current.rule != rule:
                    raise ValueError("invalidate the current event rule before changing it")
                return ()
        now = self._now()
        self._cameras[context.camera] = _Camera(context, rule)
        return () if current is None else current.close(now, ClosureReason.CONTEXT_REPLACED)

    def invalidate(self, context):
        if type(context) is not SourceContext:
            raise ValueError("expected a validated event context")
        current = self._cameras.get(context.camera)
        if current is None or current.context != context:
            return ()
        now = self._now()
        del self._cameras[context.camera]
        return current.close(now, ClosureReason.SOURCE_INVALIDATED)

    def tick(self):
        """Expire unsupported state, allowing up to the existing result delivery budget."""
        now = self._now()
        return tuple(transition for current in self._cameras.values()
                     if current.last_success_ns is not None
                     and now - current.last_success_ns >= current.rule.max_gap_ns + RESULT_AGE_NS
                     for transition in current.close(now, ClosureReason.EVIDENCE_UNAVAILABLE))

    def observe(self, result):
        """Return only new transitions. Invalid or failed results give no evidence."""
        if type(result) is not ModelResult or type(result.camera) is not str:
            return ()
        current = self._cameras.get(result.camera)
        if current is None:
            return ()
        now = self._now()
        context = current.context
        if (type(result.reader_generation) is not int
                or any(type(value) is not str for value in (result.model_id, result.model_version, result.activation_id))
                or (result.model_id, result.model_version, result.activation_id, result.reader_generation)
                != (context.model_id, context.model_version, context.activation_id, context.reader_generation)
                or type(result.image) is not ImageFormat
                or any(type(value) is not int for value in (result.frame_sequence, result.frame_observed_ns,
                                                            result.inference_started_ns, result.inference_completed_ns))
                or result.frame_sequence < 0
                or not 0 <= result.frame_observed_ns <= result.inference_started_ns <= result.inference_completed_ns <= now
                or now - result.frame_observed_ns >= RESULT_AGE_NS):
            return ()
        seen = current.last_seen
        if seen is not None and (result.frame_sequence <= seen.frame_sequence
                                 or result.frame_observed_ns <= seen.observed_ns
                                 or result.inference_completed_ns < seen.completed_ns):
            return ()
        if result.source_pts is not None or result.source_time_base is not None:
            if (type(result.source_pts) is not int or type(result.source_time_base) is not Fraction
                    or result.source_time_base <= 0):
                return ()
        try:
            findings = validate_findings(result.findings, result.image, allowed=_KINDS)
        except ValueError:
            return ()
        if result.failure is not None and (type(result.failure) is not ResultFailure or findings):
            return ()
        evidence = Evidence(result.frame_sequence, result.frame_observed_ns, result.inference_completed_ns,
                            result.source_pts, result.source_time_base)
        current.last_seen = evidence
        if result.failure is not None:
            return ()

        rule = current.rule
        transitions = ()
        if current.last_success_ns is not None and evidence.observed_ns - current.last_success_ns > rule.max_gap_ns:
            transitions = current.close(now, ClosureReason.EVIDENCE_UNAVAILABLE)
        current.last_success_ns = evidence.observed_ns
        qualifying = any(f.kind is rule.kind and f.label == rule.label and
                         (rule.minimum_confidence is None
                          or (f.confidence is not None and f.confidence >= rule.minimum_confidence))
                         for f in findings)
        if qualifying:
            if current.active is not None:
                current.reset_run()
                current.active = replace(current.active, last_qualifying=evidence)
            elif current.extend_run(evidence, rule.confirm_ns, rule.confirm_count):
                current.active = EventTransition(uuid4().hex, context, rule, current.run_first, evidence, now, evidence)
                current.reset_run()
                return (current.active,)
        elif current.active is None:
            current.reset_run()
        elif current.extend_run(evidence, rule.clear_ns, rule.clear_count):
            return current.close(now, ClosureReason.CLEARED)
        return transitions
