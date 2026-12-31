"""PC cases with managed archives, deterministic deadlines and marked H.264."""

from contextlib import closing
from copy import copy
from dataclasses import replace
from fractions import Fraction
import sqlite3
import subprocess
from threading import Event
from time import monotonic
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from test_event_persistence import RUN
from test_event_retrieval import RetrievalFixture, SESSION, marked
from experiments.event_association import RecordingReference
import experiments.event_consumption as consume
from experiments.event_persistence import EventStore
import experiments.event_retrieval as retrieval
import recording_media as media
from recording_catalog import CatalogBusy
from recording_index import SegmentId


class Clock:
    now = 10_000_000_000

    def __call__(self):
        return self.now


class ConsumptionTests(RetrievalFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.clock = Clock()
        self.sink = Mock()
        if not self._testMethodName.startswith("test_generated"):
            mock = patch.object(consume, "_decode_boundary", return_value=SimpleNamespace(target_frame_sha256="a" * 64))
            self.decode = mock.start()
            self.addCleanup(mock.stop)

    def plan_for(self, refs):
        read, association = self.associate(refs)
        return retrieval.plan_event_retrieval(read, association, refs, self.service, self.grant, clock_ns=self.clock,
                                              ffprobe=marked.faults.FFPROBE, ffmpeg=marked.faults.FFMPEG)

    def use(self, plan, selected=None):
        return consume.consume_event_span(plan, plan.spans[0] if selected is None else selected,
                                         self.service, self.grant, self.sink,
                                         ffprobe=marked.faults.FFPROBE, ffmpeg=marked.faults.FFMPEG)

    def fixture_plan(self):
        return self.plan_for(self.build(((self.primary, 0, 5),)))

    def assert_closed(self, handle):
        with self.assertRaises(media.MediaHandleClosed):
            _ = handle.descriptor

    def test_success_decodes_included_boundaries_on_one_open_then_releases(self):
        plan = self.fixture_plan()
        original = self.service.open_recording
        opened = []

        def track(*args):
            opened.append(original(*args))
            return opened[-1]

        def sink(evidence):
            self.assertEqual(opened[0].descriptor.identity, evidence.span.identity)
            nested = consume.consume_event_span(plan, evidence.span, self.service, self.grant, Mock())
            self.assertEqual(nested.status, consume.ConsumptionStatus.RESOURCE_LIMIT)

        self.sink.side_effect = sink
        with patch.object(self.service, "open_recording", side_effect=track) as access:
            result = self.use(plan)
            access.assert_called_once_with(self.primary, self.grant)
        self.assertEqual(result.status, consume.ConsumptionStatus.CONSUMED)
        self.assertEqual((result.evidence.first.local_position_us, result.evidence.last.local_position_us,
                          result.evidence.span.end_us), (0, 500_000, 600_000))
        self.sink.assert_called_once_with(result.evidence)
        self.assertEqual([(call.args[0], call.args[2]) for call in self.decode.call_args_list],
                         [(opened[0], 0), (opened[0], 500_000)])
        self.assert_closed(opened[0])

    def test_cross_segment_and_partial_gap_selection(self):
        later = SegmentId(self.camera, SESSION, 1)
        refs = self.build(((self.primary, 0, 2), (later, 3, 5)))
        plan = self.plan_for(refs)
        self.assertEqual(plan.status, retrieval.PlanStatus.SUPPORTED)
        for span in plan.spans:
            self.assertIs(self.use(plan, span).evidence.span, span)
        tail = replace(refs.recordings[1], frames=refs.recordings[1].frames[1:])
        partial = self.plan_for(replace(refs, recordings=(refs.recordings[0], tail)))
        self.assertEqual(partial.status, retrieval.PlanStatus.PARTIAL)
        self.assertEqual(self.use(partial).evidence.gaps,
                         (retrieval.Gap(retrieval.GapReason.MISSING_SOURCE, 3, 3),))
        with patch.object(self.service, "open_recording") as access:
            selected_gap = self.use(partial, partial.gaps[0])
            self.assertEqual(selected_gap, consume.Consumption(consume.ConsumptionStatus.GAP, gap=partial.gaps[0]))
            access.assert_not_called()

    def test_expiry_is_exclusive_at_thirty_seconds_and_retry_never_renews(self):
        plan = self.fixture_plan()
        self.clock.now += retrieval.PLAN_VALIDITY_NS - 1
        self.assertEqual(self.use(plan).status, consume.ConsumptionStatus.CONSUMED)
        self.clock.now += 1
        with patch.object(self.service, "open_recording") as access:
            self.assertEqual(self.use(plan).status, consume.ConsumptionStatus.EXPIRED)
            self.assertEqual(self.use(plan).status, consume.ConsumptionStatus.EXPIRED)
            self.clock.now -= 1
            self.assertEqual(self.use(plan).status, consume.ConsumptionStatus.INVALID)
            access.assert_not_called()

    def test_invalid_expiry_clock_and_process_copied_or_modified_selections(self):
        plan = self.fixture_plan()
        forged = replace(plan.spans[0], end_us=500_000)
        unresolved = retrieval.RetrievalPlan(retrieval.PlanStatus.UNRESOLVED)
        with patch.object(self.service, "open_recording") as access:
            for variant, selected in ((copy(plan), plan.spans[0]), (replace(plan), plan.spans[0]),
                                      (plan, replace(plan.spans[0])), (plan, forged), (plan, object())):
                self.assertEqual(self.use(variant, selected).status, consume.ConsumptionStatus.INVALID)
            self.assertEqual(self.use(unresolved, object()).status, consume.ConsumptionStatus.UNRESOLVED)
            with patch.object(consume, "getpid", return_value=-1):
                self.assertEqual(self.use(plan).status, consume.ConsumptionStatus.INVALID)
            self.clock.now = float("nan")
            self.assertEqual(self.use(plan).status, consume.ConsumptionStatus.INVALID)
            self.clock.now = 10_000_000_000
            self.assertEqual(self.use(plan).status, consume.ConsumptionStatus.INVALID)
            access.assert_not_called()

    def test_revocation_and_policy_error_are_redacted_before_lookup(self):
        plan = self.fixture_plan()
        for policy in (Mock(return_value=media.AuthorizationDecision.DENY), Mock(side_effect=RuntimeError)):
            with (patch.object(self.service, "_authorize", policy),
                  patch.object(self.catalog, "_lookup_media") as lookup):
                result = self.use(plan)
                self.assertEqual(result, consume.Consumption(consume.ConsumptionStatus.AUTHORIZATION_DENIED))
                policy.assert_called_once_with(self.grant, self.primary, "read_recording")
                lookup.assert_not_called()
        self.sink.assert_not_called()

    def test_deleted_media_and_digest_mismatch_close_before_decoding(self):
        plan = self.fixture_plan()
        with patch.object(consume, "inspected_media_digest", return_value=(b"z" * 32, 1)):
            opened = self.service.open_recording(self.primary, self.grant)
            with patch.object(self.service, "open_recording", return_value=opened):
                self.assertEqual(self.use(plan).status, consume.ConsumptionStatus.VERSION_CHANGED)
            self.assert_closed(opened)
        (self.root / self.primary.relative_path).unlink()
        self.assertEqual(self.use(plan).status, consume.ConsumptionStatus.MISSING_RECORDING)
        self.decode.assert_not_called()

    def test_expiry_during_open_closes_handle_and_prevents_digest(self):
        plan = self.fixture_plan()
        opened = self.service.open_recording(self.primary, self.grant)

        def at_expiry(*_):
            self.clock.now += retrieval.PLAN_VALIDITY_NS
            return opened

        with (patch.object(self.service, "open_recording", side_effect=at_expiry),
              patch.object(consume, "inspected_media_digest") as digest):
            self.assertEqual(self.use(plan).status, consume.ConsumptionStatus.EXPIRED)
            digest.assert_not_called()
        self.assert_closed(opened)
        self.decode.assert_not_called()

    def test_consumer_and_boundary_failures_close_handle(self):
        plan = self.fixture_plan()
        self.sink.side_effect = RuntimeError("internal callback error")
        for failed_boundary in False, True:
            opened = self.service.open_recording(self.primary, self.grant)
            if failed_boundary:
                self.decode.return_value = None
            with patch.object(self.service, "open_recording", return_value=opened):
                result = self.use(plan)
                self.assertEqual(result.status, consume.ConsumptionStatus.BOUNDARY_FAILED if failed_boundary
                                 else consume.ConsumptionStatus.CONSUMER_FAILED)
                self.assertIsNone(result.evidence)
            self.assert_closed(opened)
        self.sink.assert_called_once()

    def test_catalog_and_digest_attempt_limits_charge_failed_work(self):
        plan = self.fixture_plan()
        with patch.object(self.catalog, "_lookup_media", side_effect=CatalogBusy):
            self.assertEqual(self.use(plan).status, consume.ConsumptionStatus.CATALOG_CONTENTION)
        opened = self.service.open_recording(self.primary, self.grant)
        with (patch.object(self.service, "open_recording", return_value=opened),
              patch.object(retrieval, "MAX_FILE_BYTES", 1)):
            self.assertEqual(self.use(plan).status, consume.ConsumptionStatus.RESOURCE_LIMIT)
        self.assert_closed(opened)
        with (patch.object(self.service, "open_recording") as access,
              patch.object(consume, "MAX_CONSUMPTION_ATTEMPTS", 2)):
            self.assertEqual(self.use(plan).status, consume.ConsumptionStatus.RESOURCE_LIMIT)
            access.assert_not_called()

    def test_runtime_budget_stops_new_native_work_during_boundary_check(self):
        plan = self.fixture_plan()
        opened = self.service.open_recording(self.primary, self.grant)

        def run_out_of_time(*_, checkpoint):
            with patch.object(consume, "monotonic", return_value=10**20):
                checkpoint()

        self.decode.side_effect = run_out_of_time
        with patch.object(self.service, "open_recording", return_value=opened):
            self.assertEqual(self.use(plan).status, consume.ConsumptionStatus.RESOURCE_LIMIT)
        self.assert_closed(opened)
        self.decode.assert_called_once()
        self.sink.assert_not_called()

    def test_expiry_after_packet_resolution_prevents_starting_decoder(self):
        plan = self.fixture_plan()
        opened = self.service.open_recording(self.primary, self.grant)

        def finish_packet(*_, **__):
            self.clock.now += retrieval.PLAN_VALIDITY_NS
            return SimpleNamespace(target_pts=90, origin_pts=90, time_base=Fraction(1, 100))

        with (patch.object(self.service, "open_recording", return_value=opened),
              patch.object(consume, "_decode_boundary", wraps=retrieval._decode_boundary),
              patch.object(retrieval, "resolve_packet_seek", side_effect=finish_packet) as packet,
              patch.object(retrieval, "verify_decoded_target") as decoder):
            self.assertEqual(self.use(plan).status, consume.ConsumptionStatus.EXPIRED)
            packet.assert_called_once()
            decoder.assert_not_called()
        self.assert_closed(opened)
        self.sink.assert_not_called()

    @unittest.skipUnless(marked.faults.FFMPEG and marked.faults.FFPROBE, "requires local FFmpeg and FFprobe")
    def test_generated_reordered_boundaries_and_reindexed_replacement(self):
        def generate(name, origin_s):
            path = self.root / name
            profile = marked.timing.Profile(1, width=marked.WIDTH, height=marked.HEIGHT, b_frames=2, origin_s=origin_s)
            with subprocess.Popen([marked.faults.FFMPEG, "-v", "error", *profile.encoder_args(),
                                   "-video_track_timescale", "90000", str(path)], stdin=subprocess.PIPE,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as child:
                marked.write_source(child.stdin, profile, self.scope, Event(), [], count=30, paced=False)
                self.assertEqual(child.wait(timeout=12), 0)
            return path.read_bytes()

        path = self.publish(self.primary, generate("original.mp4", 4), duration=1_500_000)
        with self.service.open_recording(self.primary, self.grant) as opened:
            frames = marked.inspect(None, deadline=monotonic() + 12, opened=opened)
            digest, _ = retrieval.inspected_media_digest(opened, deadline=monotonic() + 5)
        refs = self.references([RecordingReference(self.primary, frames, "native-b-frames", digest)], (1, 8, 29))
        with EventStore(self.path) as store:
            store.apply(RUN, self.closed)
        plan = self.plan_for(refs)
        result = self.use(plan)
        self.assertEqual(result.status, consume.ConsumptionStatus.CONSUMED, result)
        first, last = result.evidence.first, result.evidence.last
        self.assertEqual((first.local_position_us, first.presentation.pts, last.local_position_us, last.presentation.pts,
                          result.evidence.span.end_us), (50_000, 364_500, 1_450_000, 490_500, 1_500_000))
        self.assertEqual(first.presentation.origin_pts, 360_000)
        self.assertRegex(first.decoded_sha256, r"^[a-f0-9]{64}$")
        self.assertNotEqual(first.decoded_sha256, last.decoded_sha256)
        self.assertEqual(self.use(plan, replace(result.evidence.span, start_us=1_500_000)).status,
                         consume.ConsumptionStatus.INVALID)
        new_content = generate("replacement.mp4", 5)
        path.write_bytes(new_content)
        self.assertEqual(self.use(plan).status, consume.ConsumptionStatus.VERSION_CHANGED)
        with closing(sqlite3.connect(self.index.database_path)) as db, db:
            db.execute("DELETE FROM recordings")
        self.publish(self.primary, new_content, duration=1_500_000)
        with self.service.open_recording(self.primary, self.grant) as opened:
            self.assertEqual(opened.descriptor.identity, self.primary)
        self.assertEqual(self.use(plan).status, consume.ConsumptionStatus.VERSION_CHANGED)
        self.sink.assert_called_once_with(result.evidence)
