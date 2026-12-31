"""Logical 120 s clip coverage and independently verified on-demand units."""

from contextlib import closing
from copy import copy
from dataclasses import replace
from fractions import Fraction
from hashlib import sha256
import sqlite3
import subprocess
from threading import Event
from time import monotonic, perf_counter_ns
import tracemalloc
import unittest
from unittest.mock import Mock, patch

from test_event_persistence import IDENTITY, RUN
from test_event_retrieval import RetrievalFixture, marked
from experiments.event_association import Coverage, Presentation, RecordedFrame, RecordingReference, SourceFrame
import experiments.event_clips as clips
from experiments.event_consumption import ConsumptionStatus
from experiments.event_persistence import EventReadStatus, EventStore, StoreOutcome
from experiments.event_retrieval import PLAN_VALIDITY_NS, GapReason, inspected_media_digest
from recording_catalog import CatalogBusy
from recording_media import AuthorizationDecision, MediaHandleClosed


TOOLS = {"ffprobe": marked.faults.FFPROBE, "ffmpeg": marked.faults.FFMPEG}


class ClipFixture(RetrievalFixture):
    use_native_boundaries = True

    def setUp(self):
        super().setUp()
        self.event_grant = object()
        self.policy = Mock(side_effect=lambda context, event, action: AuthorizationDecision.ALLOW
                           if (context, event, action) == (self.event_grant, IDENTITY, "read_event_clip")
                           else AuthorizationDecision.DENY)

    def descriptor(self, refs, *, pre_roll_us=clips.PRE_ROLL_US, event_context=None, recording_context=None):
        read, association = self.associate(refs)
        return clips.plan_clip(IDENTITY, read, association, refs, self.catalog, self.service,
                               self.grant if recording_context is None else recording_context, self.policy,
                               self.event_grant if event_context is None else event_context, pre_roll_us=pre_roll_us)

    def resolve(self, clip, unit, **kwargs):
        return clips.resolve_clip_unit(IDENTITY, clip, unit, self.service, self.grant, self.policy, self.event_grant,
                                       **TOOLS, **kwargs)

    def consume(self, resolved):
        results = []
        outcome = clips.consume_clip_unit(IDENTITY, resolved, self.service, self.grant, self.policy, self.event_grant,
                                          results.append, **TOOLS)
        return outcome, results

    def record(self, identity, first, end, scope=None):
        scope = self.scope if scope is None else scope
        data = f"disposable {identity.key()}".encode()
        self.publish(identity, data, duration=(end - first) * 50_000)
        frames = tuple(RecordedFrame(SourceFrame(scope, seq), Presentation(4500 * (seq - first), Fraction(1, 90000),
                                                                           0, 4500))
                       for seq in range(first, end))
        return RecordingReference(identity, frames, f"scoped-{identity.segment_seq}", sha256(data).digest())

    def fixture(self, *, closed=True, tail=220):
        prefix = self.record(self.primary, 180, 210)
        next_id = replace(self.primary, segment_seq=1)
        suffix = self.record(next_id, 210, tail)
        if closed:
            with EventStore(self.path) as store:
                self.assertIs(store.apply(RUN, self.closed), StoreOutcome.APPLIED)
        refs = self.references([prefix, suffix], (200, 204, 208))
        return replace(refs, coverage=(Coverage(self.scope, 180, tail - 1),))


class ClipTests(ClipFixture, unittest.TestCase):
    def test_provisional_policy_open_and_partial_window(self):
        refs = self.fixture(closed=False)
        result = self.descriptor(refs, pre_roll_us=5_000_000)
        self.assertEqual(result.status, clips.ClipStatus.PARTIAL)
        self.assertEqual((result.request.first_sequence, result.request.end_sequence, result.request.pre_roll_us),
                         (100, 2500, 5_000_000))
        self.assertEqual(result.request.observations.event_status, EventReadStatus.OPEN)
        self.assertEqual((result.request.duration_us, result.verified_us, result.catalog_lookups),
                         (120_000_000, 2_000_000, 2))
        self.assertEqual([(gap.start_us, gap.end_us, gap.reason, gap.elapsed_us) for gap in result.gaps],
                         [(0, 4_000_000, clips.MissingPosition.PRE_ROLL, None),
                          (6_000_000, 120_000_000, clips.MissingPosition.FUTURE, None)])
        self.assertEqual(self.descriptor(refs, pre_roll_us=51).status, clips.ClipStatus.UNRESOLVED)
        with EventStore(self.path) as store:
            store.recover_terminated(RUN)
        recovered = self.descriptor(refs)
        self.assertEqual(recovered.request.observations.event_status, EventReadStatus.RECOVERED)
        self.assertEqual(recovered.request.anchor.sequence, 200)

    def test_missing_interior_ambiguous_and_unsupported_positions(self):
        refs = self.fixture()
        one, two = refs.recordings
        remaining = tuple(frame for frame in one.frames if frame.source.sequence != 202)
        old = remaining[21]
        self.assertEqual(old.source.sequence, 201)
        invalid = replace(old, presentation=replace(old.presentation, duration_pts=4000))
        changed = replace(one, frames=tuple(invalid if f is old else f for f in remaining) + (remaining[23],))
        clip = self.descriptor(replace(refs, recordings=(changed, two)))
        reasons = {gap.start_us: gap.reason for gap in clip.gaps}
        self.assertEqual(reasons[201 * 50_000], GapReason.UNSUPPORTED_INTERVAL)
        self.assertEqual(reasons[202 * 50_000], GapReason.MISSING_SOURCE)
        self.assertEqual(reasons[204 * 50_000], GapReason.AMBIGUOUS)
        self.assertEqual(clip.verified_us, 37 * 50_000)

    def test_reconnect_scope_is_never_joined_and_session_transition_has_no_elapsed_claim(self):
        refs = self.fixture()
        one, two = refs.recordings
        restarted = replace(self.scope, publisher_generation=2)
        foreign = replace(two, frames=tuple(replace(frame, source=replace(frame.source, scope=restarted))
                                            for frame in two.frames))
        clip = self.descriptor(replace(refs, recordings=(one, foreign)))
        self.assertEqual({unit.span.identity for unit in clip.units}, {one.identity})
        self.assertEqual(clip.verified_us, 30 * 50_000)
        other = replace(two.identity, session_id="20261231T111500000000Z-" + "e" * 32)
        across = self.record(other, 210, 220)
        clip = self.descriptor(replace(refs, recordings=(one, across)))
        transition = next(gap for gap in clip.gaps if gap.reason is GapReason.SESSION_BOUNDARY)
        self.assertEqual((transition.start_us, transition.end_us, transition.elapsed_us), (10_500_000, 10_500_000, None))
        self.assertEqual(clip.status, clips.ClipStatus.PARTIAL)

    def test_event_evidence_within_two_publisher_generations_is_unresolved(self):
        refs = self.fixture()
        one, two = refs.recordings
        restarted = replace(self.scope, publisher_generation=2)
        target = replace(self.primary, segment_seq=3)
        after = self.record(target, 210, 220, restarted)
        final = replace(refs.detector[-1], source=SourceFrame(restarted, 213))
        scoped = replace(refs, detector=(*refs.detector[:2], final), recordings=(one, two, after),
                         coverage=(*refs.coverage, Coverage(restarted, 210, 219)))
        clip = self.descriptor(scoped)
        self.assertEqual((clip.status, clip.units, clip.gaps[0].reason),
                         (clips.ClipStatus.UNRESOLVED, (), GapReason.SOURCE_SCOPE))

    def test_catalog_contention_leaves_explicit_gap_without_an_open(self):
        refs = self.fixture()
        read, association = self.associate(refs)
        second = refs.recordings[-1].identity
        original = self.catalog.get_recording

        def lookup(identity):
            if identity == second:
                raise CatalogBusy
            return original(identity)

        with (patch.object(self.catalog, "get_recording", side_effect=lookup),
              patch.object(self.service, "open_recording") as opened):
            clip = clips.plan_clip(IDENTITY, read, association, refs, self.catalog, self.service, self.grant,
                                   self.policy, self.event_grant)
            opened.assert_not_called()
        self.assertEqual((clip.status, clip.catalog_lookups), (clips.ClipStatus.PARTIAL, 2))
        blocked = next(gap for gap in clip.gaps if gap.reason is GapReason.CATALOG_UNAVAILABLE)
        self.assertEqual((blocked.start_us, blocked.end_us, blocked.elapsed_us), (10_500_000, 11_000_000, None))

    def test_failing_anchor_lookup_redacts_revoked_event_or_recording_grant(self):
        refs = self.fixture()
        read, association = self.associate(refs)
        original_policy = self.policy.side_effect
        original_lookup = self.catalog.get_recording
        for grant in ("event", "recording"):
            with self.subTest(grant=grant):
                recording_policy = Mock(return_value=AuthorizationDecision.ALLOW)
                self.policy.side_effect = original_policy

                def busy(identity):
                    if identity != self.primary:
                        return original_lookup(identity)
                    if grant == "event":
                        self.policy.side_effect = None
                        self.policy.return_value = AuthorizationDecision.DENY
                    else:
                        recording_policy.return_value = AuthorizationDecision.DENY
                    raise CatalogBusy

                with (patch.object(self.catalog, "get_recording", side_effect=busy) as lookup,
                      patch.object(self.service, "_authorize", recording_policy),
                      patch.object(self.service, "open_recording") as opened):
                    result = clips.plan_clip(IDENTITY, read, association, refs, self.catalog, self.service,
                                             self.grant, self.policy, self.event_grant)
                    self.assertEqual(result, clips.ClipPlan(clips.ClipStatus.DENIED))
                    lookup.assert_called_once_with(self.primary)
                    opened.assert_not_called()

    def test_failing_anchor_lookup_preserves_gap_until_final_policy_fails(self):
        refs = self.fixture()
        read, association = self.associate(refs)
        catalog_lookup = self.catalog.get_recording
        verify_positions = clips._verify_positions

        def lookup(identity):
            if identity == self.primary:
                raise CatalogBusy
            return catalog_lookup(identity)

        def plan():
            return clips.plan_clip(IDENTITY, read, association, refs, self.catalog, self.service,
                                   self.grant, self.policy, self.event_grant)

        def fail_final_policy(*args):
            positions = verify_positions(*args)
            self.policy.side_effect = RuntimeError("disposable authorization failure")
            return positions

        with patch.object(self.catalog, "get_recording", side_effect=lookup):
            result = plan()
            self.assertEqual(result.status, clips.ClipStatus.UNRESOLVED)
            self.assertEqual(result.catalog_lookups, 2)
            self.assertEqual(result.gaps, (clips.ClipGap(10_000_000, 10_000_000, GapReason.CATALOG_UNAVAILABLE),))
            with patch.object(clips, "_verify_positions", side_effect=fail_final_policy):
                self.assertEqual(plan(), clips.ClipPlan(clips.ClipStatus.DENIED))

    def test_unsuccessful_unit_boundary_requires_final_event_authorization(self):
        clip = self.descriptor(self.fixture())
        unit = clip.units[0]
        original_policy = self.policy.side_effect
        for revoked, boundary_valid in ((False, False), (True, False), (True, True)):
            with self.subTest(revoked=revoked, boundary_valid=boundary_valid):
                opened = self.service.open_recording(unit.span.identity, self.grant)
                self.policy.side_effect = original_policy

                def bad_boundary(*args, **kwargs):
                    if revoked:
                        self.policy.side_effect = None
                        self.policy.return_value = AuthorizationDecision.DENY
                    return boundary_valid

                with (patch.object(self.service, "open_recording", return_value=opened),
                      patch.object(clips, "_check_boundary", side_effect=bad_boundary) as boundary):
                    result = self.resolve(clip, unit)
                    expected = clips.UnitStatus.DENIED if revoked else clips.UnitStatus.BOUNDARY_FAILED
                    self.assertEqual(result, clips.UnitResolution(expected))
                    boundary.assert_called_once()
                with self.assertRaises(MediaHandleClosed):
                    _ = opened.descriptor

    def test_unsuccessful_unit_digest_requires_final_recording_authorization(self):
        clip = self.descriptor(self.fixture())
        unit = clip.units[0]
        for revoked in (False, True):
            with self.subTest(revoked=revoked):
                recording_policy = Mock(return_value=AuthorizationDecision.ALLOW)

                def changed_digest(*args, **kwargs):
                    if revoked:
                        recording_policy.return_value = AuthorizationDecision.DENY
                    return b"\x00" * 32, 16

                with (patch.object(self.service, "_authorize", recording_policy),
                      patch.object(clips, "inspected_media_digest", side_effect=changed_digest),
                      patch.object(clips, "_check_boundary") as boundary):
                    result = self.resolve(clip, unit)
                    expected = clips.UnitStatus.DENIED if revoked else clips.UnitStatus.CHANGED
                    self.assertEqual(result, clips.UnitResolution(expected))
                    boundary.assert_not_called()

    def test_unsuccessful_unit_open_preserves_catalog_failure_while_authorized(self):
        clip = self.descriptor(self.fixture())
        unit = clip.units[0]
        original_policy = self.policy.side_effect
        for revoked in (False, True):
            with self.subTest(revoked=revoked):
                self.policy.side_effect = original_policy

                def busy(identity):
                    if revoked:
                        self.policy.side_effect = None
                        self.policy.return_value = AuthorizationDecision.DENY
                    raise CatalogBusy

                with (patch.object(self.catalog, "_lookup_media", side_effect=busy),
                      patch.object(clips, "inspected_media_digest") as digest):
                    result = self.resolve(clip, unit)
                    expected = clips.UnitStatus.DENIED if revoked else clips.UnitStatus.CATALOG_UNAVAILABLE
                    self.assertEqual(result, clips.UnitResolution(expected))
                    digest.assert_not_called()

    def test_long_observed_event_does_not_extend_the_nominal_request(self):
        refs = self.fixture()
        late = self.record(replace(self.primary, segment_seq=6), 2600, 2620)
        refs = self.references([*refs.recordings, late], (200, 204, 2610))
        refs = replace(refs, coverage=(Coverage(self.scope, 180, 219), Coverage(self.scope, 2600, 2619)))
        clip = self.descriptor(refs)
        self.assertEqual((clip.request.first_sequence, clip.request.end_sequence, clip.request.duration_us),
                         (0, 2400, 120_000_000))
        self.assertEqual(clip.request.observations.event_status, EventReadStatus.CLOSED)
        self.assertFalse(any(unit.span.identity == late.identity for unit in clip.units))

    def test_independent_grants_and_invalid_selections_are_redacted(self):
        refs = self.fixture()
        read, association = self.associate(refs)
        with patch.object(self.catalog, "get_recording") as lookup:
            denied = clips.plan_clip(IDENTITY, read, association, refs, self.catalog, self.service,
                                     self.grant, self.policy, None)
            self.assertEqual(denied, clips.ClipPlan(clips.ClipStatus.DENIED))
            denied = clips.plan_clip(IDENTITY, read, association, refs, self.catalog, self.service,
                                     object(), self.policy, self.event_grant)
            self.assertEqual(denied, clips.ClipPlan(clips.ClipStatus.DENIED))
            lookup.assert_not_called()
        clip = self.descriptor(refs)
        malformed = replace(refs, recordings=(object(),))
        self.assertEqual(clips.plan_clip(IDENTITY, read, association, malformed, self.catalog, self.service,
                                        self.grant, self.policy, self.event_grant).status,
                         clips.ClipStatus.UNRESOLVED)
        unit, = clip.units[:1]
        wrong_camera = replace(unit.span.identity, camera_id="camera-2")
        wrong_session = replace(unit.span.identity, session_id="20261231T110000000000Z-" + "d" * 32)
        with patch.object(self.service, "open_recording") as opened:
            for candidate in (copy(unit), replace(unit, span=replace(unit.span, identity=wrong_camera)),
                              replace(unit, span=replace(unit.span, identity=wrong_session))):
                self.assertEqual(self.resolve(clip, candidate).status, clips.UnitStatus.INVALID)
            self.assertEqual(self.resolve(copy(clip), unit).status, clips.UnitStatus.INVALID)
            self.policy.side_effect = RuntimeError
            self.assertEqual(self.resolve(clip, unit), clips.UnitResolution(clips.UnitStatus.DENIED))
            opened.assert_not_called()

    def test_deletion_and_reindexed_replacement_fail_closed(self):
        refs = self.fixture()
        clip = self.descriptor(refs)
        unit = clip.units[0]
        path = self.root / unit.span.identity.relative_path
        path.unlink()
        self.assertEqual(self.resolve(clip, unit), clips.UnitResolution(clips.UnitStatus.MISSING))
        with closing(sqlite3.connect(self.index.database_path)) as db, db:
            db.execute("DELETE FROM recordings")
        self.publish(unit.span.identity, b"re-indexed replacement", duration=1_500_000)
        self.assertEqual(self.resolve(clip, unit), clips.UnitResolution(clips.UnitStatus.CHANGED))

    def test_resource_exhaustion_redacts_the_descriptor(self):
        refs = self.fixture()
        with patch.object(clips, "MAX_CLIP_UNITS", 1):
            self.assertEqual(self.descriptor(refs), clips.ClipPlan(clips.ClipStatus.RESOURCE_LIMIT))
        lookup = self.catalog.get_recording

        def overlong(identity):
            result = lookup(identity)
            return replace(result, entry=replace(result.entry, duration_us=66_000_000))

        with patch.object(self.catalog, "get_recording", side_effect=overlong):
            rejected = self.descriptor(refs)
        self.assertEqual(rejected.status, clips.ClipStatus.UNRESOLVED)
        self.assertEqual(rejected.gaps[0].reason, GapReason.RESOURCE_LIMIT)


class GeneratedClipFixture(ClipFixture):
    def generate(self, count):
        profile = marked.timing.Profile(1, width=marked.WIDTH, height=marked.HEIGHT)
        with subprocess.Popen([TOOLS["ffmpeg"], "-v", "error", *profile.encoder_args(), "-f", "segment",
                               "-segment_time", "30", "-reset_timestamps", "1", str(self.root / "oracle-%d.mp4")],
                              stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as child:
            marked.write_source(child.stdin, profile, self.scope, Event(), [], count=count, paced=False)
            self.assertEqual(child.wait(timeout=25), 0)
        records, oracle, inspection_bytes = [], {}, 0
        start = perf_counter_ns()
        batches = range((count + 599) // 600)
        self.assertEqual(len(tuple(self.root.glob("oracle-*.mp4"))), len(batches))
        checksums = {}
        for seq in batches:
            frames_in_segment = min(600, count - seq * 600)
            identity = replace(self.primary, segment_seq=seq)
            contents = (self.root / f"oracle-{seq}.mp4").read_bytes()
            path = self.publish(identity, contents, duration=frames_in_segment * 50_000)
            with self.service.open_recording(identity, self.grant) as opened:
                frames = marked.inspect(None, deadline=monotonic() + 12, opened=opened)
                digest, size = inspected_media_digest(opened, deadline=monotonic() + 5)
            self.assertEqual(len(frames), frames_in_segment)
            self.assertEqual([frame.source.sequence for frame in frames], list(range(seq * 600, seq * 600 + len(frames))))
            self.assertEqual([((frame.presentation.pts - frame.presentation.origin_pts) * frame.presentation.time_base,
                               frame.presentation.duration_pts * frame.presentation.time_base) for frame in frames],
                             [(Fraction(n, 20), Fraction(1, 20)) for n in range(len(frames))])
            inspection_bytes += size
            checksums[path] = digest
            records.append(RecordingReference(identity, frames, f"oracle-{seq}", digest))
            oracle.update({frame.source.sequence: identity for frame in frames})
        inspection_ns = perf_counter_ns() - start
        with EventStore(self.path) as store:
            self.assertIs(store.apply(RUN, self.closed), StoreOutcome.APPLIED)
        refs = replace(self.references(records, (200, 212, 520)), coverage=(Coverage(self.scope, 0, count - 1),))
        return refs, oracle, checksums, inspection_bytes, inspection_ns


@unittest.skipUnless(all(TOOLS.values()), "requires local FFmpeg and FFprobe")
class GeneratedClipTests(GeneratedClipFixture, unittest.TestCase):
    def test_nominal_2400_frame_clip_and_fresh_adjacent_unit_consumption(self):
        # The first excluded frame must also be present in the independently inspected archive.
        refs, oracle, checksums, inspection_bytes, inspection_ns = self.generate(2460)
        read, association = self.associate(refs)
        start = perf_counter_ns()
        clip = clips.plan_clip(IDENTITY, read, association, refs, self.catalog, self.service, self.grant,
                               self.policy, self.event_grant)
        plan_ns = perf_counter_ns() - start
        tracemalloc.start()
        try:
            self.descriptor(refs)
            trace_peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        self.assertEqual((clip.status, clip.request.duration_us, clip.verified_us, clip.catalog_lookups, clip.gaps),
                         (clips.ClipStatus.COMPLETE, 120_000_000, 120_000_000, 4, ()))
        self.assertEqual((clip.request.first_sequence, clip.request.anchor.sequence, clip.request.end_sequence), (0, 200, 2400))
        expected = [(seq, oracle[seq]) for seq in range(2400)]
        actual = [(seq, unit.span.identity) for unit in clip.units
                  for seq in range(unit.span.first_sequence, unit.span.last_sequence + 1)]
        self.assertEqual(actual, expected)
        self.assertEqual(len(clip.units), 16)
        self.assertEqual(clip.units[0].start_us, 0)
        self.assertEqual(clip.units[-1].end_us, 120_000_000)
        self.assertTrue(all(unit.span.last_sequence - unit.span.first_sequence + 1 <= 180 for unit in clip.units))
        self.assertTrue(all(unit.span.end_us - unit.span.start_us <= 12_000_000 for unit in clip.units))
        left = next(unit for unit in clip.units if unit.span.last_sequence == 599)
        right = next(unit for unit in clip.units if unit.span.first_sequence == 600)
        self.assertEqual((left.end_us, right.start_us, left.span.end_us, right.span.start_us), (30_000_000, 30_000_000, 30_000_000, 0))
        ticks = [1]
        durations, digest_reads = [], []
        db_before = self.path.read_bytes(), self.index.database_path.read_bytes()
        for unit in (left, right):
            start = perf_counter_ns()
            resolved = self.resolve(clip, unit, clock_ns=lambda: ticks[0])
            durations.append(round((perf_counter_ns() - start) / 1e6, 3))
            digest_reads.append(resolved.digest_bytes)
            self.assertEqual(resolved.status, clips.UnitStatus.READY, resolved)
            status, results = self.consume(resolved)
            self.assertEqual(status.status, ConsumptionStatus.CONSUMED)
            self.assertEqual((results[0].first.source.sequence, results[0].last.source.sequence),
                             (unit.span.first_sequence, unit.span.last_sequence))
            ticks[0] += PLAN_VALIDITY_NS
            self.assertEqual(self.consume(resolved)[0].status, ConsumptionStatus.EXPIRED)
        current = self.resolve(clip, right, clock_ns=lambda: ticks[0])
        self.assertEqual(current.status, clips.UnitStatus.READY)
        with patch.object(self.service, "_authorize", return_value=AuthorizationDecision.DENY):
            self.assertEqual(self.consume(current), (clips.Consumption(ConsumptionStatus.AUTHORIZATION_DENIED), []))
        self.assertEqual(self.consume(current), (clips.Consumption(ConsumptionStatus.AUTHORIZATION_DENIED), []))
        current = self.resolve(clip, right, clock_ns=lambda: ticks[0])
        self.policy.side_effect = None
        self.policy.return_value = AuthorizationDecision.DENY
        self.assertEqual(self.consume(current)[0].status, ConsumptionStatus.AUTHORIZATION_DENIED)
        self.policy.return_value = AuthorizationDecision.ALLOW
        self.assertEqual(self.consume(current)[0].status, ConsumptionStatus.AUTHORIZATION_DENIED)
        self.assertEqual((self.path.read_bytes(), self.index.database_path.read_bytes()), db_before)
        self.assertEqual({path: sha256(path.read_bytes()).digest() for path in checksums}, checksums)
        for path in (self.path, self.index.database_path):
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
                self.assertEqual(db.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
                self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
        print({"nominal_frames": len(actual), "requested_us": clip.request.duration_us, "verified_us": clip.verified_us,
               "units": len(clip.units), "lookups": clip.catalog_lookups, "gaps": len(clip.gaps),
               "plan_ms": round(plan_ns / 1e6, 3), "inspection_ms": round(inspection_ns / 1e6, 3),
               "inspection_digest_bytes": inspection_bytes, "unit_resolution_ms": durations,
               "unit_digest_bytes_per_open": digest_reads, "plan_python_peak_bytes": trace_peak}, flush=True)
