"""Deterministic EA-1 to EA-8 checks with an exact recording catalog boundary."""

from contextlib import closing
from dataclasses import replace
from fractions import Fraction
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

import test_detector_input  # Sets up the existing scripts import path.
from test_event_persistence import IDENTITY, RUN, confirmation, terminal
from experiments.event_association import (
    MAX_DETECTOR_REFERENCES, MAX_FRAMES_PER_SEGMENT, MAX_SEGMENTS, Anchor, AssociationStatus,
    Coverage, DetectorReference, Presentation, RecordedFrame, RecordingReference, References,
    SourceFrame, SourceScope, associate_event,
)
from experiments.event_persistence import EventReadStatus, EventStore, StoreOutcome, read_committed_event
from recording_catalog import CatalogEntry, CatalogEvidence, CatalogUnavailable, Lookup, MediaInterval
from recording_index import SegmentId, ValidationState


SESSION = "20261230T120000000000Z-" + "a" * 32


class EventAssociationTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(prefix="lavn-event-association-")
        self.addCleanup(temporary.cleanup)
        self.db = Path(temporary.name) / "event.sqlite3"
        self.opened = confirmation()
        self.closed = terminal(self.opened)
        with EventStore(self.db) as store:
            self.assertIs(store.claim(RUN), StoreOutcome.APPLIED)
            self.assertIs(store.apply(RUN, self.opened), StoreOutcome.APPLIED)
        self.scope = SourceScope(RUN, self.opened.context.camera, 1)
        self.source = tuple(SourceFrame(self.scope, n) for n in (8, 22, 30))
        self.identities = tuple(SegmentId(self.scope.camera, SESSION, n) for n in (0, 1))
        evidence = self.opened.first_qualifying, self.opened.confirmation, self.closed.last_qualifying
        self.bridges = tuple(DetectorReference(RUN, self.opened.context, e.frame_sequence, e.observed_ns, s, "fixture")
                             for e, s in zip(evidence, self.source))
        self.frame_refs = tuple(RecordedFrame(src, Presentation(9000 + 900 * i, Fraction(1, 90000), 9000))
                                for i, src in enumerate(self.source))
        self.refs = References(self.bridges, (RecordingReference(self.identities[0], self.frame_refs, "decoded"),),
                               (Coverage(self.scope, 0, 60),))
        self.entries = {key: CatalogEntry(key, None, 30_000, ValidationState.VALID, None, 0)
                        for key in self.identities}
        self.calls = []

    def get_recording(self, identity):
        self.calls.append(identity)
        return Lookup(self.entries.get(identity), CatalogEvidence("unknown"))

    def associate(self, references=None):
        return associate_event(read_committed_event(self.db, IDENTITY), references or self.refs, self)

    def close_event(self):
        with EventStore(self.db) as store:
            self.assertIs(store.apply(RUN, self.closed), StoreOutcome.APPLIED)

    def test_same_segment_nonzero_origin_and_no_detector_time_requirement(self):
        first, confirmation_match = self.associate().anchors
        self.assertEqual(first.segment_offset_us, 0)
        self.assertEqual(confirmation_match.segment_offset_us, 10_000)
        self.assertEqual(first.segment, confirmation_match.segment)
        self.assertEqual(confirmation_match.presentation.pts, 9900)
        self.assertEqual(confirmation_match.presentation.time_base, Fraction(1, 90000))
        self.assertNotEqual(confirmation_match.evidence.source_time_base, confirmation_match.presentation.time_base)
        self.assertIsNone(confirmation_match.session_offset_us)
        self.assertEqual(confirmation_match.status, AssociationStatus.POSITION_VERIFIED)
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.associate(References()).anchors[0].status, AssociationStatus.MISSING_BRIDGE)

    def test_adjacent_segments_and_independently_verified_positions(self):
        self.close_event()
        one, two = self.identities
        refs = replace(self.refs, recordings=(RecordingReference(one, self.frame_refs[:2], "first-scan"),
                                               RecordingReference(two, self.frame_refs[2:], "second-scan")))
        results = self.associate(refs).anchors
        self.assertEqual([result.anchor for result in results], [Anchor.FIRST, Anchor.CONFIRMATION, Anchor.LATEST])
        self.assertEqual([result.segment for result in results], [one, one, two])
        self.assertEqual([result.segment_offset_us for result in results], [0, 10_000, 20_000])
        self.assertEqual(results[2].recording_reference_id, "second-scan")
        with self.assertRaises(AttributeError):
            results[2].segment = one
        self.assertEqual(len(self.calls), 3)

    def test_half_open_and_missing_or_unrepresentable_offsets(self):
        for presentation, expected in (
            (Presentation(11700, Fraction(1, 90000), 9000), AssociationStatus.OUTSIDE_DURATION),
            (Presentation(11699, Fraction(1, 90000), 9000), AssociationStatus.UNREPRESENTABLE),
            (Presentation(8999, Fraction(1, 90000), 9000), AssociationStatus.OUTSIDE_DURATION),
            (Presentation(9900, Fraction(1, 90000), None), AssociationStatus.TIMING_INCOMPLETE),
            (None, AssociationStatus.TIMING_INCOMPLETE),
        ):
            with self.subTest(presentation=presentation):
                refs = replace(self.refs, recordings=(RecordingReference(
                    self.identities[0], (replace(self.frame_refs[0], presentation=presentation),), "decoded"),))
                result = self.associate(refs).anchors[0]
                self.assertEqual(result.status, expected)
                self.assertEqual(result.segment, self.identities[0])
                self.assertIsNone(result.segment_offset_us)

    def test_unavailable_invalid_and_missing_catalog_entries(self):
        identity = self.identities[0]
        entry = self.entries[identity]
        for value, expected in ((None, AssociationStatus.MISSING_RECORDING),
                                (replace(entry, identity=self.identities[1]), AssociationStatus.CATALOG_INVALID),
                                (replace(entry, published_utc_us=None), AssociationStatus.CATALOG_INVALID),
                                (replace(entry, validation=ValidationState.UNVERIFIED), AssociationStatus.CATALOG_INVALID),
                                (replace(entry, media=MediaInterval(5, 5)), AssociationStatus.CATALOG_INVALID)):
            self.entries[identity] = value
            self.assertEqual(self.associate().anchors[0].status, expected)

        class Offline:
            def get_recording(self, identity):
                raise CatalogUnavailable()

        self.assertEqual(associate_event(read_committed_event(self.db, IDENTITY), self.refs,
                                         Offline()).anchors[0].status, AssociationStatus.CATALOG_UNAVAILABLE)

    def test_missing_coverage_duplicates_and_multiple_segments(self):
        for refs, expected in (
            (replace(self.refs, coverage=()), AssociationStatus.INSUFFICIENT_COVERAGE),
            (replace(self.refs, recordings=()), AssociationStatus.MISSING_RECORDING),
            (replace(self.refs, detector=self.bridges + self.bridges[:1]), AssociationStatus.AMBIGUOUS_SOURCE),
            (replace(self.refs, recordings=(replace(self.refs.recordings[0], frames=self.frame_refs * 2),)),
             AssociationStatus.AMBIGUOUS_SOURCE),
            (replace(self.refs, recordings=self.refs.recordings + (RecordingReference(
                self.identities[1], self.frame_refs[:1], "duplicate"),)), AssociationStatus.MULTIPLE_SEGMENTS),
        ):
            before = len(self.calls)
            self.assertEqual(self.associate(refs).anchors[0].status, expected)
            if expected is not AssociationStatus.AMBIGUOUS_SOURCE or len(refs.detector) == len(self.bridges):
                if expected is not AssociationStatus.MULTIPLE_SEGMENTS:
                    self.assertEqual(len(self.calls), before)

    def test_cross_camera_activation_reader_and_publisher_generations(self):
        bridge = self.bridges[0]
        for different, expected in (
            (replace(bridge, run_id="b" * 32), AssociationStatus.WRONG_CONTEXT),
            (replace(bridge, context=replace(bridge.context, activation_id="new")), AssociationStatus.WRONG_CONTEXT),
            (replace(bridge, context=replace(bridge.context, reader_generation=2)), AssociationStatus.WRONG_CONTEXT),
            (replace(bridge, context=replace(bridge.context, camera="camera-2")), AssociationStatus.WRONG_CAMERA),
        ):
            self.assertEqual(self.associate(replace(self.refs, detector=(different,))).anchors[0].status, expected)
        newer = replace(self.frame_refs[0], source=SourceFrame(replace(self.scope, publisher_generation=2), 8))
        refs = replace(self.refs, recordings=(RecordingReference(self.identities[0], (newer,), "newer"),))
        self.assertEqual(self.associate(refs).anchors[0].status, AssociationStatus.MISSING_RECORDING)
        wrong = RecordingReference(SegmentId("camera-2", SESSION, 0), self.frame_refs, "wrong-camera")
        self.assertEqual(self.associate(replace(self.refs, recordings=(wrong,))).anchors[0].status,
                         AssociationStatus.WRONG_CAMERA)

    def test_limits_decline_all_catalog_reads(self):
        for refs in (replace(self.refs, detector=(self.bridges[0],) * (MAX_DETECTOR_REFERENCES + 1)),
                     replace(self.refs, recordings=self.refs.recordings * (MAX_SEGMENTS + 1)),
                     replace(self.refs, recordings=(replace(self.refs.recordings[0],
                             frames=(self.frame_refs[0],) * (MAX_FRAMES_PER_SEGMENT + 1)),))):
            self.assertTrue(all(item.status is AssociationStatus.RESOURCE_LIMIT for item in self.associate(refs).anchors))
        self.assertEqual(self.calls, [])

    def test_read_only_open_recovered_missing_and_incompatible_records(self):
        before = self.db.read_bytes()
        self.assertEqual(self.associate().event_status, EventReadStatus.OPEN)
        self.assertEqual(self.db.read_bytes(), before)
        absent = self.db.with_name("missing.sqlite3")
        self.assertEqual(read_committed_event(absent, IDENTITY).status, EventReadStatus.UNAVAILABLE)
        self.assertFalse(absent.exists())
        self.assertEqual(read_committed_event(self.db, "7" * 32).status, EventReadStatus.MISSING)
        with EventStore(self.db) as store:
            self.assertIs(store.recover_terminated(RUN).outcome, StoreOutcome.APPLIED)
        recovered = self.associate()
        self.assertEqual(recovered.event_status, EventReadStatus.RECOVERED)
        self.assertEqual(len(recovered.anchors), 2)
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("UPDATE events SET camera='other', confirmation='{}'")
        self.assertEqual(self.associate().event_status, EventReadStatus.INCOMPATIBLE)
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("PRAGMA user_version=99")
        self.assertEqual(self.associate().event_status, EventReadStatus.INCOMPATIBLE)
