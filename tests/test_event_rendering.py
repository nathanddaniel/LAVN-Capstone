"""Exact native rendering, dual authorization and unpublished failure cases."""

from contextlib import closing
from copy import copy
from dataclasses import replace
from fractions import Fraction
import json
import sqlite3
import subprocess
from threading import Event
from time import monotonic
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from test_event_persistence import IDENTITY, RUN
from test_event_retrieval import RetrievalFixture, marked
from experiments.event_association import RecordingReference
from experiments.event_persistence import EventStore
import experiments.event_rendering as render
from experiments.event_retrieval import PLAN_VALIDITY_NS, inspected_media_digest, plan_event_retrieval
from recording_media import AuthorizationDecision, MediaHandleClosed


FFMPEG, FFPROBE = marked.faults.FFMPEG, marked.faults.FFPROBE
OTHER_EVENT = "f" * 32


class RenderingFixture(RetrievalFixture):
    use_native_boundaries = True

    def setUp(self):
        super().setUp()
        self.ticks = 0
        self.event_grant = object()
        self.policy = Mock(side_effect=lambda context, event_id, action: AuthorizationDecision.ALLOW
                           if (context, event_id, action) == (self.event_grant, IDENTITY, "render_event_footage")
                           else AuthorizationDecision.DENY)
        with EventStore(self.path) as store:
            store.apply(RUN, self.closed)
        self.source_path = self.generate("original.mp4")
        self.finalized = self.publish(self.primary, self.source_path.read_bytes(), duration=1_500_000)
        with self.service.open_recording(self.primary, self.grant) as opened:
            frames = marked.inspect(None, deadline=monotonic() + 12, opened=opened)
            digest, _ = inspected_media_digest(opened, deadline=monotonic() + 5)
        self.recording = RecordingReference(self.primary, frames, "original-marked", digest)

    def generate(self, name, origin_s=4, *, width=marked.WIDTH, height=marked.HEIGHT):
        path = self.root / name
        profile = marked.timing.Profile(1, width=width, height=height, b_frames=2, origin_s=origin_s)
        with subprocess.Popen([FFMPEG, "-v", "error", *profile.encoder_args(), "-video_track_timescale", "90000",
                               str(path)], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL) as child:
            marked.write_source(child.stdin, profile, self.scope, Event(), [], count=30, paced=False)
            self.assertEqual(child.wait(timeout=12), 0)
        return path

    def plan_for(self, boundaries=(1, 8, 19), recording=None):
        refs = self.references([self.recording if recording is None else recording], boundaries)
        read, association = self.associate(refs)
        return plan_event_retrieval(read, association, refs, self.service, self.grant,
                                    ffprobe=FFPROBE, ffmpeg=FFMPEG, clock_ns=lambda: self.ticks)

    def use(self, plan, *, selected=None, event_id=IDENTITY, recording_context=None):
        return render.render_event_span(event_id, plan, plan.spans[0] if selected is None else selected,
                                       self.service, self.grant if recording_context is None else recording_context,
                                       self.policy, self.event_grant, ffprobe=FFPROBE, ffmpeg=FFMPEG)

    def decoded(self, path):
        result = subprocess.run([FFMPEG, "-v", "error", "-xerror", "-i", str(path), "-map", "0:v:0",
                                 "-pix_fmt", "yuv420p", "-fps_mode", "passthrough", "-f", "rawvideo", "pipe:1"],
                                capture_output=True, check=True, timeout=10)
        size = marked.WIDTH * marked.HEIGHT * 3 // 2
        self.assertEqual(len(result.stdout) % size, 0)
        return [result.stdout[i:i + size] for i in range(0, len(result.stdout), size)]

    def assert_closed(self, handle):
        with self.assertRaises(MediaHandleClosed):
            _ = handle.descriptor


@unittest.skipUnless(FFMPEG and FFPROBE, "requires local FFmpeg and FFprobe")
class RenderingTests(RenderingFixture, unittest.TestCase):
    def test_generated_complete_non_keyframe_range_pixels_markers_and_timing(self):
        plan = self.plan_for()
        self.assertEqual((plan.spans[0].start_us, plan.spans[0].end_us), (50_000, 1_000_000))
        inspected_packets = subprocess.run([FFPROBE, "-v", "error", "-select_streams", "v:0", "-show_packets",
                                            "-show_entries", "packet=pts,flags", "-of", "json", str(self.source_path)],
                                           capture_output=True, check=True, timeout=8)
        ledger = json.loads(inspected_packets.stdout)["packets"]
        self.assertNotEqual([p["pts"] for p in ledger], sorted(p["pts"] for p in ledger))
        self.assertTrue(all("K" not in p["flags"] for p in ledger if p["pts"] == 364_500))
        original_open = self.service.open_recording
        handles = []

        def track(*args):
            handles.append(original_open(*args))
            return handles[-1]

        with patch.object(self.service, "open_recording", side_effect=track) as access:
            result = self.use(plan)
            access.assert_called_once_with(self.primary, self.grant)
        self.assertEqual(result.status, render.RenderStatus.RENDERED)
        self.assert_closed(handles[0])
        artifact = result.artifact
        self.assertEqual((artifact.frame_count, artifact.duration_us, artifact.width, artifact.height),
                         (19, 950_000, marked.WIDTH, marked.HEIGHT))
        self.assertEqual(self.policy.call_count, 2)
        path = self.root / "verified.mkv"
        path.write_bytes(artifact.data)
        original = self.decoded(self.source_path)
        output = self.decoded(path)
        self.assertEqual(len(original), 30)
        # Independently obtain 8-bit luma stripes from the decoded test frames.
        for ordinal, frame in enumerate(output, start=1):
            self.assertEqual(marked.decode_source(frame[:marked.STRIPE]).sequence, ordinal)
        self.assertEqual(output, original[1:20])
        self.assertNotIn(original[20], output)
        result = subprocess.run([FFPROBE, "-v", "error", "-show_streams", "-show_packets", "-show_entries",
                                 "stream=time_base,codec_name,codec_type:packet=pts,duration", "-of", "json", str(path)],
                                capture_output=True, check=True, timeout=8)
        doc = json.loads(result.stdout)
        stream, = doc["streams"]
        base = Fraction(stream["time_base"])
        self.assertEqual((stream["codec_name"], stream["codec_type"]), ("ffv1", "video"))
        self.assertEqual([(row["pts"] * base, row["duration"] * base) for row in doc["packets"]],
                         [(Fraction(index, 20), Fraction(1, 20)) for index in range(19)])
        self.assertEqual(self.source_path.read_bytes(), self.finalized.read_bytes())

    def test_generated_single_frame_and_partial_gap(self):
        result = self.use(self.plan_for((8, 8, 8)))
        self.assertEqual(result.status, render.RenderStatus.RENDERED)
        self.assertEqual((result.artifact.frame_count, result.artifact.duration_us), (1, 50_000))
        cropped = replace(self.recording, frames=tuple(frame for frame in self.recording.frames
                                                      if frame.source.sequence != 9))
        plan = self.plan_for(recording=cropped)
        partial = self.use(plan)
        self.assertEqual(partial.status, render.RenderStatus.RENDERED)
        self.assertEqual(partial.artifact.evidence.gaps, plan.gaps)
        self.assertEqual(plan.gaps[0].first_sequence, 9)
        self.assertEqual(self.use(plan, selected=plan.gaps[0]), render.Rendering(render.RenderStatus.UNRESOLVED))

    def test_generated_full_hd_remains_lossless_under_bounded_encoder_allocation(self):
        identity = replace(self.primary, segment_seq=1)
        generated = self.generate("full-hd.mp4", width=1920, height=1080)
        self.publish(identity, generated.read_bytes(), duration=1_500_000)
        with self.service.open_recording(identity, self.grant) as opened:
            frames = marked.inspect(None, deadline=monotonic() + 12, opened=opened)
            digest, _ = inspected_media_digest(opened, deadline=monotonic() + 5)
        plan = self.plan_for((1, 4, 9), recording=RecordingReference(identity, frames, "full-hd", digest))
        result = self.use(plan)
        self.assertEqual(result.status, render.RenderStatus.RENDERED)
        self.assertEqual((result.artifact.width, result.artifact.height, result.artifact.frame_count,
                          result.artifact.duration_us), (1920, 1080, 9, 450_000))
        self.assertLess(len(result.artifact.data), render.MAX_OUTPUT_BYTES)

    def test_both_grants_required_and_denials_are_redacted(self):
        plan = self.plan_for()
        with patch.object(self.catalog, "_lookup_media") as lookup:
            self.assertEqual(self.use(plan, recording_context=object()), render.Rendering(render.RenderStatus.AUTHORIZATION_DENIED))
            self.assertEqual(self.use(plan, event_id=OTHER_EVENT), render.Rendering(render.RenderStatus.AUTHORIZATION_DENIED))
            self.policy.side_effect = RuntimeError
            self.assertEqual(self.use(plan), render.Rendering(render.RenderStatus.AUTHORIZATION_DENIED))
            self.policy.side_effect = None
            self.policy.return_value = AuthorizationDecision.DENY
            self.assertEqual(self.use(plan), render.Rendering(render.RenderStatus.AUTHORIZATION_DENIED))
            lookup.assert_not_called()
        # A grant for a different event cannot be used on this original plan.
        self.policy.return_value = AuthorizationDecision.ALLOW
        self.assertEqual(self.use(plan, event_id=OTHER_EVENT), render.Rendering(render.RenderStatus.AUTHORIZATION_DENIED))

    def test_final_policy_revocation_and_recording_policy_failure_discard_verified_bytes(self):
        plan = self.plan_for()
        self.policy.side_effect = [AuthorizationDecision.ALLOW, AuthorizationDecision.DENY]
        self.assertEqual(self.use(plan), render.Rendering(render.RenderStatus.AUTHORIZATION_DENIED))
        self.assertEqual(self.policy.call_count, 2)
        self.policy.side_effect = None
        self.policy.return_value = AuthorizationDecision.ALLOW
        with patch.object(self.service, "_authorize", side_effect=[AuthorizationDecision.ALLOW, RuntimeError]) as policy:
            self.assertEqual(self.use(plan), render.Rendering(render.RenderStatus.AUTHORIZATION_DENIED))
            self.assertEqual(policy.call_count, 2)

    def test_expired_invalid_deleted_and_reindexed_media(self):
        plan = self.plan_for()
        with patch.object(self.service, "open_recording") as access:
            self.assertEqual(self.use(copy(plan)), render.Rendering(render.RenderStatus.INVALID))
            self.assertEqual(self.use(plan, selected=replace(plan.spans[0], end_us=950_000)),
                             render.Rendering(render.RenderStatus.INVALID))
            self.ticks = PLAN_VALIDITY_NS
            self.assertEqual(self.use(plan), render.Rendering(render.RenderStatus.EXPIRED))
            access.assert_not_called()
        self.ticks = 0
        new_plan = self.plan_for()
        self.finalized.unlink()
        self.assertEqual(self.use(new_plan), render.Rendering(render.RenderStatus.MISSING_RECORDING))
        new_media = self.generate("replacement.mp4", origin_s=5).read_bytes()
        with closing(sqlite3.connect(self.index.database_path)) as db, db:
            db.execute("DELETE FROM recordings")
        self.publish(self.primary, new_media, duration=1_500_000)
        self.assertEqual(self.use(new_plan), render.Rendering(render.RenderStatus.VERSION_CHANGED))

    def test_process_failure_output_cap_timeout_and_boundary_mismatch(self):
        plan = self.plan_for()
        started = []
        real_popen = subprocess.Popen

        def track(*args, **kwargs):
            child = real_popen(*args, **kwargs)
            started.append(child)
            return child

        with patch.object(render, "MAX_OUTPUT_BYTES", 64), patch.object(subprocess, "Popen", side_effect=track):
            self.assertEqual(self.use(plan), render.Rendering(render.RenderStatus.RESOURCE_LIMIT))
        self.assertTrue(started)
        self.assertTrue(all(child.poll() is not None for child in started))
        with patch.object(render, "MAX_NATIVE_SECONDS", 0):
            self.assertEqual(self.use(plan), render.Rendering(render.RenderStatus.RESOURCE_LIMIT))
        with patch.object(render, "run_media_process", side_effect=render.MediaProcessFailed):
            self.assertEqual(self.use(plan), render.Rendering(render.RenderStatus.NATIVE_FAILED))
        with patch("experiments.event_consumption._decode_boundary", return_value=None):
            self.assertEqual(self.use(plan), render.Rendering(render.RenderStatus.BOUNDARY_FAILED))

    def test_failed_output_verification_closes_staging_and_source(self):
        plan = self.plan_for()
        opened = self.service.open_recording(self.primary, self.grant)
        original = render.TemporaryFile
        staged = []

        def stage(*args, **kwargs):
            file = original(*args, **kwargs)
            staged.append(file)
            return file

        real = render._framehash
        calls = 0

        def change_output(data, dimensions):
            nonlocal calls
            calls += 1
            frames = real(data, dimensions)
            return frames if calls == 1 else frames[:-1]

        with (patch.object(self.service, "open_recording", return_value=opened),
              patch.object(render, "TemporaryFile", side_effect=stage),
              patch.object(render, "_framehash", side_effect=change_output)):
            result = self.use(plan)
            self.assertEqual(result, render.Rendering(render.RenderStatus.VERIFICATION_FAILED))
        self.assertEqual(len(staged), 1)
        self.assertTrue(staged[0].closed)
        self.assert_closed(opened)
        self.policy.assert_called_once()

    def test_expiry_and_final_digest_mismatch_do_not_publish(self):
        plan = self.plan_for()
        original_hash = render._framehash
        calls = 0

        def expire_after_output(data, dimensions):
            nonlocal calls
            frames = original_hash(data, dimensions)
            calls += 1
            if calls == 2:
                self.ticks = PLAN_VALIDITY_NS
            return frames

        with patch.object(render, "_framehash", side_effect=expire_after_output):
            self.assertEqual(self.use(plan), render.Rendering(render.RenderStatus.EXPIRED))
        self.policy.assert_called_once()
        self.ticks = 0
        plan = self.plan_for()
        original_digest = inspected_media_digest
        calls = 0

        def change_final_digest(*args, **kwargs):
            nonlocal calls
            digest, size = original_digest(*args, **kwargs)
            calls += 1
            return (digest if calls == 1 else b"x" * 32), size

        with patch("experiments.event_consumption.inspected_media_digest", side_effect=change_final_digest):
            self.assertEqual(self.use(plan), render.Rendering(render.RenderStatus.VERSION_CHANGED))
        self.assertEqual(calls, 2)

    def test_initial_policy_delay_counts_against_aggregate_operation_deadline(self):
        plan = self.plan_for()
        timer = [600.0]

        def slow_allow(*_):
            timer[0] += render.MAX_OPERATION_SECONDS
            return AuthorizationDecision.ALLOW

        self.policy.side_effect = slow_allow
        with (patch.object(render, "monotonic", side_effect=lambda: timer[0]),
              patch("experiments.event_consumption.monotonic", side_effect=lambda: timer[0]),
              patch.object(self.service, "open_recording") as access):
            self.assertEqual(self.use(plan), render.Rendering(render.RenderStatus.RESOURCE_LIMIT))
            access.assert_not_called()


class TimingTests(unittest.TestCase):
    def test_nonuniform_native_packet_timing_is_unsupported(self):
        timing = render._Timing(0, 150, Fraction(1, 1000), 3, 50)
        stream = {"codec_type": "video", "codec_name": "h264", "pix_fmt": "yuv420p", "width": 320, "height": 180,
                  "time_base": "1/1000", "index": 0, "start_pts": 0, "duration_ts": 150}
        packets = [{"stream_index": 0, "pts": pts, "duration": duration}
                   for pts, duration in ((0, 30), (30, 70), (100, 50))]
        evidence = SimpleNamespace(first=SimpleNamespace(presentation=SimpleNamespace(origin_pts=0)))
        with self.assertRaises(render._RenderFailure) as error:
            render._source_ledger(json.dumps({"streams": [stream], "packets": packets}), timing, evidence)
        self.assertEqual(error.exception.status, render.RenderStatus.UNSUPPORTED)
