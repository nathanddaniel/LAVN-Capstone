"""Deterministic EC-1 through EC-8 checks with explicit host-monotonic time."""

from dataclasses import FrozenInstanceError, replace
from fractions import Fraction
import unittest

from experiments.detector_input import ImageFormat
from experiments.event_confirmation import (
    SECOND, RESULT_AGE_NS, ClosureReason, EventConfirmation, EventRule, SourceContext,
)
from experiments.model_adapter import Box, Finding, FindingKind, ModelResult, ResultFailure


MS = SECOND // 1000
IMAGE = ImageFormat(320, 180)
POSITIVE = Finding(FindingKind.OBJECT, "person", .8, Box(8, 12, 42, 90))
A = SourceContext("camera-1", "fixture", "1", "activation-a", 1)
B = SourceContext("camera-2", "fixture", "1", "activation-b", 2)


class EventConfirmationTests(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.engine = EventConfirmation(clock=lambda: self.now)
        self.rule = EventRule(FindingKind.OBJECT, "person", .8)
        self.engine.register(A, self.rule)

    def result(self, sequence, observed, findings=(POSITIVE,), *, context=A, delay=0, failure=None):
        return ModelResult(context.camera, context.model_id, context.model_version, context.activation_id,
                           context.reader_generation, sequence, IMAGE, observed, observed, observed + delay,
                           None, None, findings, failure)

    def send(self, sequence, observed, findings=(POSITIVE,), *, context=A, delay=0, failure=None):
        self.now = observed + delay
        return self.engine.observe(self.result(sequence, observed, findings, context=context, delay=delay,
                                               failure=failure))

    def confirm(self):
        self.assertEqual(self.send(0, 0), ())
        opened, = self.send(1, 500 * MS)
        return opened

    def test_positive_duration_and_distinct_count_are_both_required(self):
        self.engine.invalidate(A)
        self.engine.register(A, replace(self.rule, confirm_count=3))
        self.assertEqual(self.send(0, 0), ())
        self.assertEqual(self.send(1, 500 * MS), ())
        self.assertEqual(self.engine.observe(self.result(1, 500 * MS)), ())
        opened, = self.send(2, 501 * MS)
        self.assertEqual(opened.first_qualifying.observed_ns, 0)
        self.assertEqual(opened.confirmation.observed_ns, 501 * MS)
        self.assertEqual(self.send(3, 600 * MS), ())

    def test_confirmation_and_clear_at_exact_boundaries_and_reopen(self):
        self.assertEqual(self.send(0, 0), ())
        self.assertEqual(self.send(1, 500 * MS - 1), ())
        opened, = self.send(2, 500 * MS)
        self.assertEqual(self.send(3, 700 * MS, ()), ())
        self.assertEqual(self.send(4, 900 * MS), ())  # A positive cancels pending clear.
        self.assertEqual(self.send(5, SECOND, ()), ())
        self.assertEqual(self.send(6, 2 * SECOND - 1, ()), ())
        closed, = self.send(7, 2 * SECOND, ())
        self.assertEqual((closed.event_id, closed.closed_ns, closed.reason),
                         (opened.event_id, 2 * SECOND, ClosureReason.CLEARED))
        self.assertEqual(closed.last_qualifying.observed_ns, 900 * MS)
        self.assertEqual(opened.last_qualifying.observed_ns, 500 * MS)
        self.assertEqual(self.send(8, 2100 * MS), ())
        reopened, = self.send(9, 2600 * MS)
        self.assertNotEqual(opened.event_id, reopened.event_id)

    def test_missing_failed_and_expired_results_do_not_clear(self):
        opened = self.confirm()
        self.assertEqual(self.send(2, SECOND, ()), ())
        self.assertEqual(self.send(3, 1700 * MS, (), failure=ResultFailure.INFERENCE), ())
        self.now = SECOND + SECOND + RESULT_AGE_NS - 1
        self.assertEqual(self.engine.observe(self.result(4, 1950 * MS, ())), ())
        self.assertEqual(self.engine.tick(), ())
        self.now += 1
        closed, = self.engine.tick()
        self.assertEqual(closed.reason, ClosureReason.EVIDENCE_UNAVAILABLE)
        self.assertEqual(closed.event_id, opened.event_id)
        self.assertEqual(self.engine.tick(), ())

    def test_exact_freshness_and_gap_with_late_delivery(self):
        self.confirm()
        # Exact source observation gap is allowed, even with nearly 800 ms of delivery latency.
        boundary = 1500 * MS
        self.now = boundary + RESULT_AGE_NS - 1
        self.assertEqual(self.engine.tick(), ())
        self.assertEqual(self.send(2, boundary, delay=RESULT_AGE_NS - 1), ())
        expired = self.result(3, 2500 * MS)
        self.now = expired.frame_observed_ns + RESULT_AGE_NS
        self.assertEqual(self.engine.observe(expired), ())
        closed, = self.engine.tick()
        self.assertEqual(closed.last_qualifying.observed_ns, boundary)
        self.assertEqual(closed.reason, ClosureReason.EVIDENCE_UNAVAILABLE)

    def test_gap_over_limit_closes_and_starts_new_candidate(self):
        opened = self.confirm()
        closed, = self.send(2, 1500 * MS + 1)
        self.assertEqual((closed.reason, closed.event_id), (ClosureReason.EVIDENCE_UNAVAILABLE, opened.event_id))
        replacement, = self.send(3, 2 * SECOND + 1)
        self.assertNotEqual(replacement.event_id, opened.event_id)

    def test_foreign_regressing_and_malformed_results_do_not_add_evidence(self):
        self.assertEqual(self.send(5, 100 * MS), ())
        self.now = 600 * MS
        result = self.result(8, 600 * MS)
        invalid = (
            replace(result, camera=B.camera), replace(result, model_version="2"),
            replace(result, model_id="other"), replace(result, activation_id="old"),
            replace(result, reader_generation=2), replace(result, reader_generation=True),
            replace(result, frame_sequence=4), replace(result, frame_sequence=True),
            replace(result, frame_observed_ns=99 * MS), replace(result, frame_observed_ns=601 * MS),
            replace(result, inference_started_ns=599 * MS), replace(result, inference_completed_ns=601 * MS),
            replace(result, image=None), replace(result, source_pts=4),
            replace(result, findings=(replace(POSITIVE, confidence=float("nan")),)),
            replace(result, findings=(replace(POSITIVE, box=Box(0, 0, 400, 90)),)),
            replace(result, failure=ResultFailure.INVALID_OUTPUT), replace(result, findings=[]),
        )
        for item in invalid:
            with self.subTest(item=item):
                self.assertEqual(self.engine.observe(item), ())
        opened, = self.engine.observe(result)
        self.assertEqual(opened.first_qualifying.frame_sequence, 5)

    def test_generation_replacement_and_camera_isolation(self):
        self.engine.register(B, self.rule)
        self.assertEqual(self.send(0, 0, context=B), ())
        first = self.confirm()
        peer, = self.send(1, 500 * MS, context=B)
        replacement = replace(A, reader_generation=3)
        closed, = self.engine.register(replacement, self.rule)
        self.assertEqual((closed.reason, closed.event_id), (ClosureReason.CONTEXT_REPLACED, first.event_id))
        self.assertEqual(self.engine.invalidate(A), ())
        self.assertEqual(self.send(2, 600 * MS), ())
        self.assertEqual(self.send(0, 650 * MS, context=replacement), ())
        newer_activation = replace(replacement, activation_id="new-activation")
        self.assertEqual(self.engine.register(newer_activation, self.rule), ())  # Clears pending confirmation.
        self.assertEqual(self.send(1, 1150 * MS, context=replacement), ())
        self.assertEqual(self.send(1, 1150 * MS, context=newer_activation), ())
        self.assertEqual(self.send(2, 1200 * MS, context=B), ())
        invalidated, = self.engine.invalidate(B)
        self.assertEqual((invalidated.reason, invalidated.event_id), (ClosureReason.SOURCE_INVALIDATED, peer.event_id))
        new, = self.send(2, 1650 * MS, context=newer_activation)
        self.assertEqual(new.context, newer_activation)

    def test_equivalent_time_semantics_at_two_five_and_ten_fps(self):
        for period_ms, expected_ms in ((500, 500), (200, 600), (100, 500)):
            with self.subTest(period_ms=period_ms):
                self.setUp()
                opened, closed = [], []
                for sequence, moment in enumerate(range(0, 2500, period_ms)):
                    for item in self.send(sequence, moment * MS, (POSITIVE,) if moment < 1000 else ()):
                        (opened if item.reason is None else closed).append(item)
                self.assertEqual(len(opened), 1)
                self.assertEqual(len(closed), 1)
                self.assertEqual(opened[0].confirmed_ns, expected_ms * MS)
                self.assertEqual((closed[0].closed_ns, closed[0].reason), (2 * SECOND, ClosureReason.CLEARED))

    def test_rule_can_match_labels_and_threshold_requires_a_score(self):
        self.engine.invalidate(A)
        rule = EventRule(FindingKind.LABEL, "vehicle")
        self.engine.register(A, rule)
        self.assertEqual(self.send(0, 0, (Finding(FindingKind.LABEL, "vehicle"),)), ())
        event, = self.send(1, 500 * MS, (Finding(FindingKind.LABEL, "vehicle"),))
        self.assertEqual(event.rule, rule)
        self.engine.invalidate(A)
        self.engine.register(A, replace(rule, minimum_confidence=.5))
        self.assertEqual(self.send(2, SECOND, (Finding(FindingKind.LABEL, "vehicle"),)), ())
        self.assertEqual(self.send(3, 1500 * MS, (Finding(FindingKind.LABEL, "vehicle", .5),)), ())

    def test_configuration_and_capacity_fail_explicitly(self):
        for changes in ({"label": ""}, {"kind": "object"}, {"minimum_confidence": float("inf")},
                        {"confirm_count": 1}, {"clear_count": 1201}, {"max_gap_ns": 0},
                        {"confirm_ns": True}, {"clear_ns": 61 * SECOND}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                replace(self.rule, **changes)
        self.engine.register(B, self.rule)
        with self.assertRaises(RuntimeError):
            self.engine.register(replace(A, camera="third"), self.rule)
        with self.assertRaises(ValueError):
            self.engine.register(A, replace(self.rule, label="other"))
        self.engine.invalidate(B)
        self.engine.register(replace(B, camera="third"), self.rule)

    def test_source_and_host_timing_are_separate_and_immutable(self):
        self.assertEqual(self.send(0, 0), ())
        result = replace(self.result(1, 500 * MS, delay=20 * MS), source_pts=500, source_time_base=Fraction(1, 1000))
        self.now = 535 * MS
        event, = self.engine.observe(result)
        self.assertEqual((event.confirmation.observed_ns, event.confirmation.completed_ns, event.confirmed_ns),
                         (500 * MS, 520 * MS, 535 * MS))
        self.assertEqual((event.confirmation.source_pts, event.confirmation.source_time_base), (500, Fraction(1, 1000)))
        self.assertIsNone(event.capture_utc)
        for record, field in ((event, "event_id"), (event.context, "camera"), (event.rule, "label"),
                              (event.confirmation, "observed_ns")):
            with self.assertRaises(FrozenInstanceError):
                setattr(record, field, None)
