"""Opt-in Windows two-camera application trial for AI-1 through AI-10."""

from contextlib import redirect_stdout
import io
import json
import os
import unittest

import test_detector_input as detector
import notification_browser_fixture as browser
import test_event_loopback as events
import test_recording_faults as tools
from experiments.application_http import DIST
from application_loopback import enforce_timing, SYS5_LIMIT_NS, SYS6_LIMIT_NS


class ApplicationTimingTests(unittest.TestCase):
    def assert_gate(self, requirement, samples, limit, *, rejected=False):
        output = io.StringIO()
        with redirect_stdout(output):
            if rejected:
                with self.assertRaisesRegex(AssertionError, "timing gate failed"):
                    enforce_timing(requirement, samples, limit)
            else:
                enforce_timing(requirement, samples, limit)
        report = json.loads(output.getvalue())["application_timing_gate"]
        self.assertEqual(report, {"requirement": requirement, "limit_ns": limit, "observations_ns": samples})

    def test_sys5_rejects_each_slow_camera_and_slow_combined_observation(self):
        requirement = "SYS-5 / VT-9"
        on_time = dict(front=SYS5_LIMIT_NS, driveway=SYS5_LIMIT_NS, both_advancing=SYS5_LIMIT_NS)
        self.assert_gate(requirement, on_time, SYS5_LIMIT_NS)
        for key in on_time:
            with self.subTest(observation=key):
                self.assert_gate(requirement, on_time | {key: SYS5_LIMIT_NS + 1}, SYS5_LIMIT_NS, rejected=True)

    def test_sys6_rejects_one_late_notice_among_timely_notices(self):
        requirement = "SYS-6 / VT-7"
        on_time = dict(first=100_000_000, second=SYS6_LIMIT_NS, third=200_000_000)
        self.assert_gate(requirement, on_time, SYS6_LIMIT_NS)
        self.assert_gate(requirement, on_time | {"second": SYS6_LIMIT_NS + 1}, SYS6_LIMIT_NS, rejected=True)


@unittest.skipUnless(os.environ.get("LAVN_RUN_APPLICATION") == "1", "enable LAVN_RUN_APPLICATION")
class ApplicationIntegration(unittest.TestCase):
    def setUp(self):
        self.assertTrue(os.name == "nt" and browser.BROWSER_AVAILABLE and tools.FFMPEG and tools.FFPROBE
                        and tools.MEDIAMTX and detector.psutil, "configure the existing Windows fixture prerequisites")
        self.assertTrue((DIST / "index.html").is_file(), "build the React frontend first")
        self.addCleanup(self.check_cleanup)
        detector.DetectorInputLiveTests.setUp(self, with_hls=True, source_generations=True)

    def check_cleanup(self):
        if hasattr(self, "relay"):
            self.assertIsNotNone(self.relay.poll())
        if hasattr(self, "root"):
            self.assertFalse(self.root.exists(), "archive and event stores must be removed")

    wait = events.EventLoopbackTests.wait
    listener_ready = events.EventLoopbackTests.listener_ready
    publisher = events.EventLoopbackTests.publisher
    url = events.EventLoopbackTests.url
    archived = events.EventLoopbackTests.archived
    verify_export = events.EventLoopbackTests.verify_export

    def test_two_camera_react_workspace(self):
        events.EventLoopbackTests.run_confirmation_fixture(self, persist=True, recipients=True, application=True)
