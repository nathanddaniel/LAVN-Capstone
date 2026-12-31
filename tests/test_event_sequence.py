"""SQ verification with independently inspected disposable media."""

from contextlib import closing, contextmanager
from copy import copy
from dataclasses import replace
from hashlib import sha256
import sqlite3
from time import perf_counter_ns
import unittest
from unittest.mock import patch

from test_event_clips import GeneratedClipFixture, IDENTITY, TOOLS
from test_event_retrieval import RECONNECT
from test_recording_http import request, sign_in
import event_browser_fixture as browser
import event_sequence_fixture as sequence
from experiments import event_clips as clips
from experiments.event_rendering import RenderStatus
from experiments.event_retrieval import GapReason, PLAN_VALIDITY_NS
from recording_http import DevelopmentGrant
from recording_media import AuthorizationDecision, MediaHandleClosed


PREFIX = "/api/event-sequence/"


@unittest.skipUnless(all(TOOLS.values()), "requires local FFmpeg and FFprobe")
class EventSequenceTests(GeneratedClipFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.refs, _, self.checksums, _, _ = self.generate(810)
        self.allowed = True

    def policy_for_browser(self, _context, event, action):
        return (AuthorizationDecision.ALLOW if self.allowed and event == IDENTITY and action in
                ("read_event_clip", "render_event_footage", "play_event_artifact") else AuthorizationDecision.DENY)

    def clip_for(self, refs):
        started = perf_counter_ns()
        clip = self.descriptor(refs)
        self.plan_ms = (perf_counter_ns() - started) / 1e6
        left, right = next((a, b) for a, b in zip(clip.units, clip.units[1:]) if a.span.identity != b.span.identity)
        return clip, left, right

    @contextmanager
    def presenting(self, refs=None):
        clip, left, right = self.clip_for(self.refs if refs is None else refs)
        grant = DevelopmentGrant(recordings=frozenset({left.span.identity, right.span.identity}))
        with sequence.presentation(self.catalog, grant, IDENTITY, clip, left, right,
                                   self.policy_for_browser, **TOOLS) as (server, token):
            yield server, token, clip, left, right
        self.assertIsNone(server.sequence.active)
        if server.sequence.timer:
            self.assertFalse(server.sequence.timer.is_alive())

    def advance(self, server, headers, key):
        return request(server, "POST", PREFIX + "advance/" + key, headers | {"Origin": server.origin}, timeout=20)

    def begin(self, server, token):
        headers = sign_in(server, token)
        status, _, data = self.advance(server, headers, "start")
        self.assertEqual(status, 200, data)
        return headers, server.sequence.active

    def denied(self, response, status=403):
        self.assertEqual(response[0], status)
        self.assertNotIn("Content-Range", response[1])
        label = b"access_denied" if status == 403 else b"authentication_required"
        self.assertEqual(response[2], b'{"error":"' + label + b'"}')

    def test_trusted_handoff_rejects_copy_foreign_expiry_and_latches_denial(self):
        clip, left, right = self.clip_for(self.refs)
        for candidate in (copy(left), replace(left, span=right.span), self.clip_for(self.refs)[1]):
            self.assertIs(self.resolve(clip, candidate).status, clips.UnitStatus.INVALID)
            with self.assertRaises(browser.PlaybackError), sequence.presentation(
                    self.catalog, DevelopmentGrant(cameras=frozenset({self.camera})),
                    IDENTITY, clip, candidate, right, self.policy_for_browser, **TOOLS):
                self.fail("unissued selection")
        policy = self.policy_for_browser
        tick = [1]
        resolved = clips.resolve_clip_unit(IDENTITY, clip, left, self.service, self.grant, policy,
                                           self.event_grant, clock_ns=lambda: tick[0], **TOOLS)
        args = self.service, self.grant, policy, self.event_grant
        self.assertIs(clips.render_clip_unit(IDENTITY, copy(resolved), *args, **TOOLS).status, RenderStatus.INVALID)
        self.assertIs(clips.render_clip_unit(IDENTITY, resolved, *args[:-1], object(), **TOOLS).status,
                      RenderStatus.AUTHORIZATION_DENIED)
        tick[0] += PLAN_VALIDITY_NS
        self.assertIs(clips.render_clip_unit(IDENTITY, resolved, *args, **TOOLS).status, RenderStatus.EXPIRED)
        fresh = clips.resolve_clip_unit(IDENTITY, clip, right, *args, **TOOLS)
        self.allowed = False
        self.assertIs(clips.render_clip_unit(IDENTITY, fresh, *args, **TOOLS).status, RenderStatus.AUTHORIZATION_DENIED)
        self.allowed = True
        self.assertIs(clips.render_clip_unit(IDENTITY, fresh, *args, **TOOLS).status, RenderStatus.AUTHORIZATION_DENIED)

    def test_revocation_policy_exceptions_and_session_invalidation(self):
        for fault in ("event", "recording", "event_exception", "recording_exception", "session"):
            with self.subTest(fault=fault), self.presenting() as (server, token, _, _, right):
                self.allowed = True
                headers, prior = self.begin(server, token)
                prepare = browser.prepare_clip_unit
                original_policy = server.sequence.policy
                original_authorize = server._authorize

                def revoke_before_delivery(*args, **kwargs):
                    derivative = prepare(*args, **kwargs)
                    server._authorize = lambda *_: AuthorizationDecision.DENY
                    return derivative

                def rotate_session(*args, **kwargs):
                    resolved = resolve(*args, **kwargs)
                    server._session_token = "x" * 43
                    return resolved

                def event_policy(*args):
                    if fault == "event_exception":
                        raise RuntimeError("test policy failure")
                    return original_policy(*args)

                def recording_policy(context, identity, action):
                    if fault == "recording_exception" and identity == right.span.identity:
                        raise RuntimeError("test policy failure")
                    return original_authorize(context, identity, action)

                server.sequence.policy = event_policy
                server._authorize = recording_policy
                resolve = clips.resolve_clip_unit
                self.allowed = fault != "event"
                with patch.object(clips, "resolve_clip_unit", side_effect=rotate_session if fault == "session" else resolve) as calls:
                    with patch.object(browser, "prepare_clip_unit",
                                      side_effect=revoke_before_delivery if fault == "recording" else prepare):
                        self.denied(self.advance(server, headers, prior.key), 401 if fault == "session" else 403)
                    self.assertEqual(calls.call_count, int(fault in ("recording", "session")))
                self.assertIsNone(server.sequence.active)
                self.denied(request(server, "GET", PREFIX + "media/" + prior.key, headers),
                            401 if fault == "session" else 403)

    def test_expiry_deletion_and_reindex_terminate_the_sequence(self):
        tick = [1]
        resolve = clips.resolve_clip_unit
        with self.presenting() as (server, token, _, _, _):
            def use_clock(*args, **kwargs):
                return resolve(*args, clock_ns=lambda: tick[0], **kwargs)

            with patch.object(clips, "resolve_clip_unit", side_effect=use_clock) as resolutions:
                headers, prior = self.begin(server, token)
                tick[0] += PLAN_VALIDITY_NS
                self.denied(self.advance(server, headers, prior.key))
            self.assertEqual(resolutions.call_count, 1)
            self.assertIsNone(server.sequence.active)

        with self.presenting() as (server, token, _, _, _):
            with patch.object(browser, "ARTIFACT_LIFETIME_SECONDS", 1):
                headers, prior = self.begin(server, token)
            server.sequence.timer.join(timeout=2)
            self.assertIsNone(server.sequence.active)
            self.assertIsNone(server.sequence.outcome)
            self.denied(self.advance(server, headers, prior.key))
            self.denied(request(server, "GET", PREFIX + "media/" + prior.key, headers))

        with self.presenting() as (server, token, _, _, _):
            headers, prior = self.begin(server, token)
            with server.sequence.operation:
                response = self.advance(server, headers, prior.key)
            self.assertEqual((response[0], response[2]), (503, b'{"error":"delivery_busy"}'))
            self.assertIsNone(server.sequence.active)
            self.denied(request(server, "GET", PREFIX + "media/" + prior.key, headers))

        for replacement in (False, True):
            with self.subTest(replacement=replacement), self.presenting() as (server, token, _, _, right):
                headers, prior = self.begin(server, token)
                target = self.root / right.span.identity.relative_path
                original = target.read_bytes()

                def remove_index_entry():
                    with closing(sqlite3.connect(self.index.database_path)) as db, db:
                        db.execute("DELETE FROM recordings WHERE relative_path = ?",
                                   (right.span.identity.relative_path,))

                target.unlink()
                if replacement:
                    remove_index_entry()
                    self.publish(right.span.identity, original + b"\0\0\0\x11freeREINDEXED", duration=10_500_000)
                response = self.advance(server, headers, prior.key)
                self.assertEqual((response[0], response[2]), (503, b'{"error":"footage_unavailable"}'))
                self.assertEqual(server.sequence.outcome,
                                 (clips.UnitStatus.CHANGED if replacement else clips.UnitStatus.MISSING).value)
                self.assertIsNone(server.sequence.active)
                remove_index_entry()
                self.publish(right.span.identity, original, duration=10_500_000)

    def test_conversion_verification_timeout_and_byte_limit_fail_closed(self):
        for fault in ("conversion", "verification", "timeout", "cap"):
            with self.subTest(fault=fault), self.presenting() as (server, token, _, _, _):
                headers, prior = self.begin(server, token)
                run = browser.run_media_process
                inspect_media = browser._inspect

                def fail(command, *args, **kwargs):
                    if "libx264" in command:
                        if fault == "conversion":
                            raise browser.MediaProcessFailed
                        if fault == "timeout":
                            raise browser.MediaProcessTimeout
                        if fault == "cap":
                            kwargs["limit"] = 64
                    return run(command, *args, **kwargs)

                def inspect(*args):
                    if fault == "verification" and args[2] == "h264":
                        raise ValueError("fixture marker discrepancy")
                    return inspect_media(*args)

                with (patch.object(browser, "run_media_process", side_effect=fail),
                      patch.object(browser, "_inspect", side_effect=inspect)):
                    response = self.advance(server, headers, prior.key)
                self.assertEqual((response[0], response[2]), (503, b'{"error":"footage_unavailable"}'))
                expected = ("independent media verification failed" if fault == "verification"
                            else "bounded native media operation failed")
                self.assertEqual(server.sequence.outcome, expected)
                self.assertIsNone(server.sequence.active)
                self.denied(request(server, "GET", PREFIX + "media/" + prior.key, headers))

    @unittest.skipUnless(browser.BROWSER_AVAILABLE, "requires local Chromium and Node")
    def test_chromium_exact_two_unit_cut_stale_and_late_response(self):
        opened = []

        def revoke():
            self.assertTrue(server.sequence.active.artifact.fresh())
            self.allowed = False

        db_before = self.path.read_bytes(), self.index.database_path.read_bytes()
        with self.presenting() as (server, token, clip, left, right):
            self.assertEqual([(x.span.first_sequence, x.span.last_sequence, x.start_us, x.end_us) for x in (left, right)],
                             [(540, 599, 27_000_000, 30_000_000), (600, 779, 30_000_000, 39_000_000)])
            open_recording = server.media.open_recording

            def track(*args):
                for prior in opened:
                    with self.assertRaises(MediaHandleClosed):
                        _ = prior.descriptor
                opened.append(open_recording(*args))
                return opened[-1]

            with patch.object(server.media, "open_recording", side_effect=track):
                report = sequence.observe_chromium(server, token, self.scope, revoke, late=True)
            self.assertEqual([item["frames"] for item in server.sequence.measurements], [60, 180])
            self.assertEqual((report["last"][0]["ordinal"], report["last"][0]["clip"]), (599, 29_950_000))
            self.assertEqual((report["first"][1]["ordinal"], report["first"][1]["clip"]), (600, 30_000_000))
            self.assertGreater(report["interruption_ms"], 0)
            self.assertIsNone(server.sequence.active)
        self.assertEqual(len(opened), 4)
        for handle in opened:
            with self.assertRaises(MediaHandleClosed):
                _ = handle.descriptor
        self.assertEqual((self.path.read_bytes(), self.index.database_path.read_bytes()), db_before)
        self.assertEqual({path: sha256(path.read_bytes()).digest() for path in self.checksums}, self.checksums)
        for path in (self.path, self.index.database_path):
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as connection:
                self.assertEqual(connection.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
                self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])
        print({"sequence_chromium": report, "planning_ms": self.plan_ms, "managed_opens": len(opened),
               "units": server.sequence.measurements}, flush=True)

    @unittest.skipUnless(browser.BROWSER_AVAILABLE, "requires local Chromium and Node")
    def test_chromium_stops_at_missing_interval_and_zero_width_session_seam(self):
        first, second = self.refs.recordings
        second_id = replace(second.identity, session_id=RECONNECT)
        contents = (self.root / second.identity.relative_path).read_bytes()
        self.publish(second_id, contents, duration=10_500_000)
        for changed, reason, duration in (
                (replace(second, frames=second.frames[1:]), GapReason.MISSING_SOURCE, 50_000),
                (replace(second, identity=second_id), GapReason.SESSION_BOUNDARY, 0)):
            refs = replace(self.refs, recordings=(first, changed))
            with self.subTest(reason=reason), self.presenting(refs) as (server, token, clip, left, right):
                self.assertEqual([g.elapsed_us for g in clip.gaps], [None] * len(clip.gaps))
                self.assertIn((30_000_000, 30_000_000 + duration, reason),
                              [(g.start_us, g.end_us, g.reason) for g in clip.gaps])
                self.assertEqual(right.start_us - left.end_us, duration)
                report = sequence.observe_chromium(server, token, self.scope, lambda: None, gap=True)
                self.assertEqual(server.sequence.outcome, "gap")
                self.assertEqual(len(server.sequence.measurements), 1)
                print({"sequence_gap": reason.value, "duration_us": duration, "chromium": report}, flush=True)

    @unittest.skipUnless(browser.BROWSER_AVAILABLE, "requires local Chromium and Node")
    def test_chromium_clears_on_denied_transition_without_coverage(self):
        with self.presenting() as (server, token, _, _, right):
            original = server._authorize

            def revoke_next():
                def authorize(context, identity, action):
                    return AuthorizationDecision.DENY if identity == right.span.identity else original(context, identity, action)

                server._authorize = authorize

            report = sequence.observe_chromium(server, token, self.scope, revoke_next, denied_next=True)
            self.assertEqual((report["keys"], report["video"], report["requested"], report["verified"]),
                             (1, False, None, None))
            self.assertIsNone(server.sequence.active)
            self.assertEqual(server.sequence.step, 2)
            self.assertEqual(len(server.sequence.measurements), 1)
