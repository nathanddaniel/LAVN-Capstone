"""RP coverage and authorization checks using disposable committed events and archives."""

from dataclasses import replace
from contextlib import closing
from fractions import Fraction
from hashlib import sha256
from pathlib import Path
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic
import unittest
from unittest.mock import Mock, patch

import test_association_media as marked
from test_event_persistence import IDENTITY, RUN, confirmation, terminal
from experiments.event_association import (
    Anchor, Coverage, DetectorReference, Presentation, RecordedFrame, RecordingReference, References, SourceFrame,
    SourceScope, associate_event,
)
from experiments.event_persistence import EventReadStatus, EventStore, read_committed_event
import experiments.event_retrieval as retrieval
from recording import PublishedRecording, StructuralEvidence, file_snapshot
from recording_catalog import CatalogBusy, RecordingCatalog
from recording_index import RecordingIndex, SegmentId
import recording_media as media


SESSION = "20261230T120000000000Z-" + "a" * 32
RECONNECT = "20261230T120100000000Z-" + "b" * 32


class RetrievalFixture:
    def setUp(self):
        root = TemporaryDirectory(prefix="lavn-event-retrieval-test-")
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)
        self.path = self.root / "events.sqlite3"
        self.opened = confirmation()
        self.closed = terminal(self.opened)
        with EventStore(self.path) as store:
            store.claim(RUN)
            store.apply(RUN, self.opened)
        self.camera = self.opened.context.camera
        self.scope = SourceScope(RUN, self.camera, 1)
        self.primary = SegmentId(self.camera, SESSION, 0)
        self.index = RecordingIndex(self.root, camera_ids=(self.camera,), min_free_bytes=0)
        self.catalog = RecordingCatalog(self.root, camera_ids=(self.camera,))
        self.grant = object()
        self.service = media.RecordingMediaAccess(self.catalog, authorize=self.authorize)
        # These cases isolate the planner from native subprocesses. The generated and loopback
        # fixtures also run the original packet resolver and decoder on managed recordings.
        if not self._testMethodName.startswith("test_generated") and not getattr(self, "use_native_boundaries", False):
            boundary = patch.object(retrieval, "_check_boundary", return_value=True)
            self.boundary = boundary.start()
            self.addCleanup(boundary.stop)

    def authorize(self, context, *_):
        return media.AuthorizationDecision.ALLOW if context is self.grant else media.AuthorizationDecision.DENY

    def publish(self, identity, data, *, duration=400_000):
        path = self.root / identity.relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        manifest = f"{path.name},0,{duration / 1_000_000:.6f}\n"
        self.index.register_publication(PublishedRecording(
            *identity.key(), identity.relative_path, manifest, 123, StructuralEvidence(duration, file_snapshot(path.lstat())),
        ))
        return path

    def build(self, ranges, *, include_terminal=True, register=True):
        if include_terminal:
            with EventStore(self.path) as store:
                store.apply(RUN, self.closed)
        records = []
        for identity, first, last in ranges:
            data = f"disposable version {identity.key()}".encode()
            frames = tuple(RecordedFrame(SourceFrame(self.scope, seq), Presentation(
                90 + (seq - first) * 10, Fraction(1, 100), 90, 10)) for seq in range(first, last + 1))
            if register:
                self.publish(identity, data, duration=len(frames) * 100_000)
            records.append(RecordingReference(identity, frames, f"inspection-{identity.segment_seq}", sha256(data).digest()))
        return self.references(records, (0, 2, 5))

    def references(self, records, numbers):
        observations = self.opened.first_qualifying, self.opened.confirmation, self.closed.last_qualifying
        bridges = tuple(DetectorReference(RUN, self.opened.context, item.frame_sequence, item.observed_ns,
                                          SourceFrame(self.scope, number), f"detector-{index}")
                        for index, (item, number) in enumerate(zip(observations, numbers)))
        return References(bridges, tuple(records), (Coverage(self.scope, min(numbers), max(numbers)),))

    def associate(self, refs):
        read = read_committed_event(self.path, IDENTITY)
        return read, associate_event(read, refs, self.catalog)

    def plan(self, refs, captured=None, context=None):
        read, association = self.associate(refs) if captured is None else captured
        return retrieval.plan_event_retrieval(read, association, refs, self.service,
                                              self.grant if context is None else context,
                                              ffprobe=marked.faults.FFPROBE, ffmpeg=marked.faults.FFMPEG)


class RetrievalTests(RetrievalFixture, unittest.TestCase):
    def test_same_segment_exact_window_and_half_open_final_endpoint(self):
        refs = self.build(((self.primary, 0, 5),))
        plan = self.plan(refs)
        self.assertEqual(plan.status, retrieval.PlanStatus.SUPPORTED)
        self.assertEqual((plan.window.first_sequence, plan.window.last_sequence, plan.window.last_anchor), (0, 5, Anchor.LATEST))
        self.assertGreater(self.closed.closed_ns, plan.window.last.observed_ns)
        self.assertEqual(plan.spans, (retrieval.RecordingSpan(self.primary, 0, 600_000, 0, 5, "inspection-0"),))
        self.assertEqual([call.args[2] for call in self.boundary.call_args_list], [0, 500_000])
        self.assertEqual([item.offset_us for item in plan.anchors], [0, 200_000, 500_000])
        with self.assertRaises(AttributeError):
            plan.spans[0].end_us = 0

    def test_cross_segment_and_session_break(self):
        for session in SESSION, RECONNECT:
            with self.subTest(session=session):
                second = SegmentId(self.camera, session, 1)
                if session == SESSION:
                    refs = self.build(((self.primary, 0, 2), (second, 3, 5)))
                else:
                    alternative = self.build(((second, 3, 5),), include_terminal=False)
                    refs = replace(refs, recordings=(refs.recordings[0], alternative.recordings[0]))
                plan = self.plan(refs)
                self.assertEqual([(span.start_us, span.end_us) for span in plan.spans], [(0, 300_000), (0, 300_000)])
                if session == SESSION:
                    self.assertEqual((plan.status, plan.gaps), (retrieval.PlanStatus.SUPPORTED, ()))
                else:
                    self.assertEqual(plan.status, retrieval.PlanStatus.PARTIAL)
                    self.assertEqual(plan.gaps, (retrieval.Gap(retrieval.GapReason.SESSION_BOUNDARY, 2, 3, True),))

    def test_missing_interior_recording_retains_both_endpoints(self):
        middle = SegmentId(self.camera, SESSION, 1)
        last = SegmentId(self.camera, SESSION, 2)
        refs = self.build(((self.primary, 0, 2), (last, 4, 5)))
        omitted = self.build(((middle, 3, 3),), include_terminal=False, register=False)
        plan = self.plan(replace(refs, recordings=refs.recordings + omitted.recordings))
        self.assertEqual(plan.status, retrieval.PlanStatus.PARTIAL)
        self.assertEqual([span.identity for span in plan.spans], [self.primary, last])
        self.assertEqual(plan.gaps, (retrieval.Gap(retrieval.GapReason.MISSING_RECORDING, 3, 3),))

    def test_missing_duplicate_overlap_and_foreign_source_evidence(self):
        refs = self.build(((self.primary, 0, 5),))
        captured = self.associate(refs)
        record, = refs.recordings
        frames = record.frames
        foreign = replace(frames[3], source=SourceFrame(replace(self.scope, publisher_generation=2), 3))
        overlap = replace(frames[3], presentation=replace(frames[3].presentation, pts=115))
        for variant, reason in (
            (frames[:3] + frames[4:], retrieval.GapReason.MISSING_SOURCE),
            (frames[:3] + (foreign,) + frames[4:], retrieval.GapReason.MISSING_SOURCE),
            (frames + (frames[3],), retrieval.GapReason.AMBIGUOUS),
            (frames[:3] + (overlap,) + frames[4:], retrieval.GapReason.AMBIGUOUS),
        ):
            with self.subTest(reason=reason):
                plan = self.plan(replace(refs, recordings=(replace(record, frames=variant),)), captured)
                self.assertEqual(plan.gaps[0].reason, reason)
                self.assertNotEqual(plan.status, retrieval.PlanStatus.SUPPORTED)

    def test_unknown_final_duration_and_fractional_position_keep_verified_anchors(self):
        refs = self.build(((self.primary, 0, 5),))
        record, = refs.recordings
        for duration, base, reason in ((None, Fraction(1, 100), retrieval.GapReason.TIMING_UNKNOWN),
                                       (1, Fraction(1, 101), retrieval.GapReason.AMBIGUOUS)):
            stamp = replace(record.frames[-1].presentation, duration_pts=duration, time_base=base)
            changed = replace(record, frames=record.frames[:-1] + (replace(record.frames[-1], presentation=stamp),))
            supplied = replace(refs, recordings=(changed,))
            plan = self.plan(supplied)
            self.assertEqual(plan.gaps[0].reason, reason)
            if duration is None:
                self.assertEqual((plan.spans[0].end_us, plan.anchors[-1].offset_us), (500_000, 500_000))
        fractional = tuple(replace(frame, presentation=Presentation(i, Fraction(1, 3_000_000), 0, 1))
                           for i, frame in enumerate(record.frames))
        result = self.plan(replace(refs, recordings=(replace(record, frames=fractional),)))
        self.assertTrue(all(gap.reason is retrieval.GapReason.UNSUPPORTED_INTERVAL for gap in result.gaps))
        self.assertEqual(result.spans, ())

    def test_open_recovered_and_unavailable_latest_anchor(self):
        refs = self.build(((self.primary, 0, 5),), include_terminal=False)
        for status in (EventReadStatus.OPEN, EventReadStatus.RECOVERED):
            if status is EventReadStatus.RECOVERED:
                with EventStore(self.path) as store:
                    store.recover_terminated(RUN)
            result = self.plan(refs)
            self.assertEqual((result.window.event_status, result.window.last_anchor, result.spans[0].end_us),
                             (status, Anchor.CONFIRMATION, 300_000))
        without = replace(refs, detector=refs.detector[1:])
        partial = self.plan(without)
        self.assertEqual(partial.status, retrieval.PlanStatus.PARTIAL)
        self.assertEqual(partial.gaps[0].reason, retrieval.GapReason.ANCHOR_UNRESOLVED)
        self.assertEqual([item.anchor for item in partial.anchors], [Anchor.CONFIRMATION])

    def test_deleted_replaced_and_reindexed_content(self):
        refs = self.build(((self.primary, 0, 5),))
        captured = self.associate(refs)
        path = self.root / self.primary.relative_path
        path.unlink()
        removed = self.plan(refs, captured)
        self.assertEqual(removed.gaps[0].reason, retrieval.GapReason.RECORDING_REMOVED)
        path.write_bytes(b"replacement bytes")
        self.assertEqual(self.plan(refs, captured).gaps[0].reason, retrieval.GapReason.RECORDING_CHANGED)
        # Simulate an archive repair that now records the replacement's valid snapshot.
        with closing(sqlite3.connect(self.index.database_path)) as db, db:
            db.execute("DELETE FROM recordings")
        self.publish(self.primary, b"new indexed version", duration=600_000)
        with self.service.open_recording(self.primary, self.grant) as current:
            self.assertEqual(current.descriptor.identity, self.primary)
        self.assertEqual(self.plan(refs, captured).gaps[0].reason, retrieval.GapReason.RECORDING_CHANGED)
        self.boundary.assert_not_called()

    def test_unavailable_state_and_scope_conflicts(self):
        refs = self.build(((self.primary, 0, 5),))
        captured = self.associate(refs)
        with closing(sqlite3.connect(self.index.database_path)) as db, db:
            db.execute("UPDATE recordings SET validation_state='invalid'")
        self.assertEqual(self.plan(refs, captured).gaps[0].reason, retrieval.GapReason.MEDIA_UNAVAILABLE)
        self.boundary.assert_not_called()
        for scope in (replace(self.scope, publisher_generation=2), replace(self.scope, fixture_run="b" * 32),
                      replace(self.scope, camera="camera-2")):
            foreign = replace(refs.detector[-1], source=SourceFrame(scope, 5))
            modified = replace(refs, detector=refs.detector[:-1] + (foreign,))
            self.assertEqual(self.plan(modified).gaps[0].reason, retrieval.GapReason.SOURCE_SCOPE)

    def test_authorization_before_lookup_catalog_contention_and_unverified_version(self):
        refs = self.build(((self.primary, 0, 5),))
        captured = self.associate(refs)
        with patch.object(self.catalog, "_lookup_media", side_effect=CatalogBusy) as lookup:
            denied = self.plan(refs, captured, context=object())
            self.assertEqual(denied, retrieval.RetrievalPlan(retrieval.PlanStatus.AUTHORIZATION_DENIED))
            lookup.assert_not_called()
            self.assertEqual(self.plan(refs, captured).gaps[0].reason, retrieval.GapReason.CATALOG_UNAVAILABLE)
            lookup.assert_called_once_with(self.primary)
        unknown = replace(refs, recordings=(replace(refs.recordings[0], media_sha256=None),))
        self.assertEqual(self.plan(unknown).gaps[0].reason, retrieval.GapReason.VERSION_UNKNOWN)

    def test_limits_stop_work_and_handles_close_even_after_verification_failure(self):
        second = SegmentId(self.camera, SESSION, 1)
        refs = self.build(((self.primary, 0, 2), (second, 3, 5)))
        captured = self.associate(refs)
        opened = []
        original = self.service.open_recording
        def observe(*args):
            for handle in opened:
                with self.assertRaises(media.MediaHandleClosed):
                    _ = handle.descriptor
            opened.append(original(*args))
            return opened[-1]
        with patch.object(self.service, "open_recording", side_effect=observe) as access:
            with patch.object(retrieval, "MAX_WINDOW_FRAMES", 5):
                self.assertEqual(self.plan(refs, captured).status, retrieval.PlanStatus.RESOURCE_LIMIT)
                access.assert_not_called()
            with patch.object(retrieval, "MAX_DIGEST_BYTES", 1):
                self.assertEqual(self.plan(refs, captured).status, retrieval.PlanStatus.RESOURCE_LIMIT)
                self.assertEqual(access.call_count, 2)
        self.assertEqual(len(opened), 2)
        for handle in opened:
            with self.assertRaises(media.MediaHandleClosed):
                _ = handle.descriptor

        def change_after_digest(identity, context):
            handle = original(identity, context)
            if identity == self.primary:
                handle._check_open_snapshot = Mock(side_effect=[None, media.RecordingChanged()])
            return handle

        first_file = self.root / self.primary.relative_path
        second_file = self.root / second.relative_path
        one_byte_short = first_file.stat().st_size + second_file.stat().st_size - 1
        with (patch.object(retrieval, "MAX_DIGEST_BYTES", one_byte_short),
              patch.object(self.service, "open_recording", side_effect=change_after_digest)):
            result = self.plan(refs, captured)
        self.assertEqual([gap.reason for gap in result.gaps], [retrieval.GapReason.RECORDING_CHANGED,
                                                               retrieval.GapReason.RESOURCE_LIMIT])

    @unittest.skipUnless(marked.faults.FFMPEG and marked.faults.FFPROBE, "requires local FFmpeg and FFprobe")
    def test_generated_reordered_nonzero_origin_exact_span_through_managed_decoder(self):
        source = self.root / "generated.mp4"
        profile = marked.timing.Profile(1, width=marked.WIDTH, height=marked.HEIGHT, b_frames=2, origin_s=4)
        with subprocess.Popen([marked.faults.FFMPEG, "-v", "error", *profile.encoder_args(),
                               "-video_track_timescale", "90000", str(source)], stdin=subprocess.PIPE,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as child:
            marked.write_source(child.stdin, profile, self.scope, Event(), [], count=30, paced=False)
            self.assertEqual(child.wait(timeout=12), 0)
        self.publish(self.primary, source.read_bytes(), duration=1_500_000)
        with self.service.open_recording(self.primary, self.grant) as opened:
            frames = marked.inspect(None, deadline=monotonic() + 12, opened=opened)
            digest, _ = retrieval.inspected_media_digest(opened, deadline=monotonic() + 5)
        self.assertEqual(frames[0].presentation.origin_pts, 360_000)
        self.assertEqual([frame.source.sequence for frame in frames], list(range(30)))
        refs = self.references([RecordingReference(self.primary, frames, "generated", digest)], (1, 8, 29))
        with EventStore(self.path) as store:
            store.apply(RUN, self.closed)
        result = self.plan(refs)
        self.assertEqual(result.status, retrieval.PlanStatus.SUPPORTED, result)
        self.assertEqual(result.spans, (retrieval.RecordingSpan(self.primary, 50_000, 1_500_000, 1, 29, "generated"),))
