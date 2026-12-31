"""BP contract checks on native, disposable artifacts and Chromium."""

from copy import copy
from dataclasses import replace
from os import environ
from pathlib import Path
from secrets import token_urlsafe
from tempfile import gettempdir
import unittest
from unittest.mock import patch

from test_event_persistence import IDENTITY
from test_event_rendering import FFPROBE, FFMPEG, RenderingFixture
from test_recording_http import request, sign_in
import event_browser_fixture as browser
from recording_http import DevelopmentGrant
from recording_media import AuthorizationDecision


@unittest.skipUnless(FFMPEG and FFPROBE, "requires local FFmpeg and FFprobe")
class EventBrowserTests(RenderingFixture, unittest.TestCase):
    def artifact(self, plan=None):
        if plan is None:
            plan = self.plan_for()
        return browser.prepare(IDENTITY, plan, plan.spans[0], self.service, self.grant,
                               self.policy, self.event_grant, ffmpeg=FFMPEG, ffprobe=FFPROBE)

    def test_exact_native_conversion_and_trusted_only_admission(self):
        plan = self.plan_for()
        artifact = self.artifact(plan)
        self.assertEqual((artifact.frames, artifact.frame_us), (19, 50_000))
        self.assertEqual(artifact.evidence.span, plan.spans[0])
        self.assertEqual(artifact.evidence.first.presentation.origin_pts, 360_000)
        self.assertEqual(artifact.evidence.first.local_position_us, 50_000)
        self.assertEqual(artifact.source_digest, self.recording.media_sha256)
        self.assertEqual(self.source_path.read_bytes(), self.finalized.read_bytes())
        self.assertLess(len(artifact.contents), browser.MAX_DERIVATIVE_BYTES)
        with self.assertRaises(browser.PlaybackError):
            self.artifact(copy(plan))
        with self.assertRaises(browser.PlaybackError), browser.presentation(
                self.catalog, DevelopmentGrant(frozenset({self.primary.camera_id})), copy(artifact), lambda *_: True):
            self.fail("copied artifact was admitted")

    def test_bounded_failure_mismatch_and_original_expiry(self):
        plan = self.plan_for()
        with patch.object(browser, "MAX_DERIVATIVE_BYTES", 64), self.assertRaises(browser.PlaybackError):
            self.artifact(plan)
        with patch.object(browser, "MAX_CONVERSION_SECONDS", 0), self.assertRaises(browser.PlaybackError):
            self.artifact(plan)
        with patch.object(browser, "_inspect", side_effect=browser.PlaybackError("invalid identity")):
            with self.assertRaises(browser.PlaybackError):
                self.artifact(plan)
        artifact = self.artifact(plan)
        self.ticks = plan._handoff.expires_ns
        self.assertFalse(artifact.fresh())
        with self.assertRaises(browser.PlaybackError):
            self.artifact(plan)

    def test_malformed_derivative_and_failed_verification_close_private_staging(self):
        plan = self.plan_for()
        original_run, original_file = browser.run_media_process, browser.TemporaryFile
        staged = []

        def track_file(*args, **kwargs):
            stream = original_file(*args, **kwargs)
            staged.append(stream)
            return stream

        def malformed(command, *args, **kwargs):
            if "libx264" in command:
                return b"not a verified MP4"
            return original_run(command, *args, **kwargs)

        with (patch.object(browser, "TemporaryFile", side_effect=track_file),
              patch.object(browser, "run_media_process", side_effect=malformed),
              self.assertRaises(browser.PlaybackError)):
            self.artifact(plan)
        self.assertEqual(len(staged), 2)
        self.assertTrue(all(stream.closed for stream in staged))

    def test_delivery_checks_session_event_recording_ranges_revocation_and_expiry(self):
        artifact = self.artifact()
        granted = {IDENTITY}
        self.policy.side_effect = None

        def event_policy(context, event, action):
            if granted is None:
                raise RuntimeError
            return AuthorizationDecision.ALLOW if event in granted else AuthorizationDecision.DENY

        original = DevelopmentGrant(recordings=frozenset({self.primary}))
        route = "/api/event-artifact/media"
        with browser.presentation(self.catalog, original, artifact, event_policy) as (server, token):
            def denied(headers, status):
                for path in (route, "/api/event-artifact"):
                    code, response, content = request(server, "GET", path, headers | {"Range": "bytes=0-7"})
                    self.assertEqual(code, status)
                    self.assertNotIn("Content-Range", response)
                    self.assertNotIn("Accept-Ranges", response)
                    self.assertIn(content, (b'{"error":"access_denied"}', b'{"error":"authentication_required"}'))

            denied({}, 401)
            headers = sign_in(server, token)
            granted = {"f" * 32}
            denied(headers, 403)
            granted = {IDENTITY}
            server.grant = DevelopmentGrant(recordings=frozenset({replace(self.primary, segment_seq=3)}))
            denied(headers, 403)
            server.grant = original
            status, response, media = request(server, "GET", route, headers | {"Range": "bytes=0-7"})
            self.assertEqual((status, media[4:8]), (206, b"ftyp"))
            self.assertEqual(response["Cache-Control"], "no-store")
            granted = None
            denied(headers, 403)
            granted = {IDENTITY}
            server._session_token = token_urlsafe(32)
            denied(headers, 401)
            headers = sign_in(server, token)
            self.ticks = artifact.plan._handoff.expires_ns
            denied(headers, 403)
        self.assertIsNone(server.artifact)

    @unittest.skipUnless(browser.BROWSER_AVAILABLE, "set LAVN_TEST_BROWSER and use Node 22+")
    def test_chromium_presents_non_keyframe_partial_span_and_clears_revocation(self):
        shortened = replace(self.recording, frames=tuple(frame for frame in self.recording.frames if frame.source.sequence != 21))
        artifact = self.artifact(self.plan_for((1, 8, 28), recording=shortened))
        self.assertEqual(artifact.frames, 20)
        self.assertEqual(artifact.evidence.gaps[0].first_sequence, 21)
        allowed = True

        def policy(_context, event, _action):
            return AuthorizationDecision.ALLOW if allowed and event == IDENTITY else AuthorizationDecision.DENY

        def revoke():
            nonlocal allowed
            allowed = False

        with browser.presentation(self.catalog, DevelopmentGrant(recordings=frozenset({self.primary})),
                                  artifact, policy) as (server, token):
            report = browser.observe_chromium(server, token, artifact, revoke)
        self.assertEqual((report["first"], report["seek"], report["last"], report["duration_s"]), (1, 11, 20, 1))
        self.assertTrue(report["state_cleared"])
        print(report, flush=True)

    @unittest.skipUnless(browser.BROWSER_AVAILABLE, "set LAVN_TEST_BROWSER and use Node 22+")
    def test_chromium_clears_session_invalidation(self):
        artifact = self.artifact()
        with browser.presentation(self.catalog, DevelopmentGrant(recordings=frozenset({self.primary})),
                                  artifact, lambda *_: AuthorizationDecision.ALLOW) as (server, token):
            def invalidate():
                server._session_token = token_urlsafe(32)

            report = browser.observe_chromium(server, token, artifact, invalidate, invalidated_session=True)
        self.assertTrue(report["state_cleared"])

    @unittest.skipUnless(browser.BROWSER_AVAILABLE, "set LAVN_TEST_BROWSER and use Node 22+")
    def test_interrupted_browser_driver_releases_profile_and_delivery_slot(self):
        artifact = self.artifact()
        before = set(Path(environ.get("TEMP", gettempdir())).glob("lavn-event-browser-profile-*"))
        with browser.presentation(self.catalog, DevelopmentGrant(recordings=frozenset({self.primary})),
                                  artifact, lambda *_: AuthorizationDecision.ALLOW) as (server, token):
            def interrupt():
                raise browser.PlaybackError("disposable host interrupted browser session")

            with self.assertRaisesRegex(browser.PlaybackError, "host interrupted browser session"):
                browser.observe_chromium(server, token, artifact, interrupt)
            acquired = server.artifact_slot.acquire(blocking=False)
            if acquired:
                server.artifact_slot.release()
            self.assertTrue(acquired)
        self.assertEqual(set(Path(environ.get("TEMP", gettempdir())).glob("lavn-event-browser-profile-*")), before)
        self.assertIsNone(server.artifact)
