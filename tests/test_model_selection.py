"""MC-1 through MC-6 for experimental model-dependent profiles."""

from dataclasses import FrozenInstanceError, replace
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import unittest

from experiments.detector_input import DetectorProfile, ImageFormat, LatestFrame, sample_args
from experiments.model_adapter import HostState, fixture_registry
from experiments.model_selection import experimental_registry
from experiments import nanodet_adapter as nano
from experiments import yolox_adapter as yolox


class ModelSelectionTests(unittest.TestCase):
    def setUp(self):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.registry = experimental_registry(root.name, root.name)

    def slot(self, profile, camera="fixture"):
        slot = LatestFrame(camera, profile)
        self.addCleanup(slot.close)
        return slot

    def test_default_explicit_and_runtime_provenance_are_immutable(self):
        default = self.registry.select()
        self.assertTrue(default.is_default)
        self.assertEqual(default.spec, nano.SPEC)
        self.assertEqual(default.spec.artifact_sha256, nano.ARTIFACT_SHA256)
        self.assertEqual(default.backend, "onnxruntime")
        self.assertIsNone(default.requested_rate)
        self.assertEqual(default.profile, nano.SPEC.profile)
        self.assertFalse(self.registry.select(nano.SPEC.identifier).is_default)
        config = {"backend": "onnxruntime", "confidence": .45, "classes": "person"}
        yolo = self.registry.select(yolox.SPEC.identifier, config, rate=2)
        config["confidence"] = .8
        self.assertEqual(yolo.config["confidence"], .45)
        self.assertEqual(yolo.spec.artifact_sha256, yolox.ARTIFACT_SHA256)
        self.assertEqual(yolo.backend, "onnxruntime")
        self.assertEqual(yolo.requested_rate, 2)
        with self.assertRaises(TypeError):
            yolo.config["backend"] = "opencv"
        with self.assertRaises(FrozenInstanceError):
            yolo.profile.rate = 10
        with self.assertRaises(FrozenInstanceError):
            yolo.is_default = True

    def test_profile_overrides_rederive_reader_deadlines(self):
        cases = ((None, 10, .8, 1.5, 60_000_000, "0.099000000"),
                 (yolox.SPEC.identifier, 2, 1.25, 2, 300_000_000, "0.499000000"))
        for model_id, rate, freshness, stall, gap, ffmpeg_interval in cases:
            with self.subTest(rate=rate):
                selection = self.registry.select(model_id, rate=rate)
                profile = selection.profile
                base = selection.spec.profile
                self.assertEqual((profile.image, profile.max_frame_bytes, profile.startup_s),
                                 (base.image, base.max_frame_bytes, base.startup_s))
                self.assertEqual((profile.freshness_s, profile.stall_s, profile.host_gap_ns), (freshness, stall, gap))
                self.assertIn(ffmpeg_interval, sample_args(profile)[sample_args(profile).index("-vf") + 1])
                slot = self.slot(profile)
                host = self.registry.host(slot, model_id, rate=rate)
                self.assertEqual(host.selection, selection)
                with self.assertRaises(ValueError):
                    self.registry.host(slot, model_id, rate=rate, result_age_s=freshness + 0.1)
        for model in (nano.SPEC, yolox.SPEC):
            self.assertEqual(self.registry.select(model.identifier, rate=5).profile, model.profile)

    def test_rejects_unknown_models_invalid_rates_and_incompatible_slots(self):
        for model, rate in (("unknown", 5), (None, True), (None, "10"), (None, 2), (None, 0),
                            (None, float("nan")), (None, 21), (yolox.SPEC.identifier, 10)):
            with self.subTest(model=model, rate=rate), self.assertRaises(ValueError):
                self.registry.select(model, rate=rate)
        for config in ({"backend": "opencv"}, {"path": "arbitrary.onnx"}, {"rate": 10},
                       {"max_frame_bytes": 1}, {"image": "gray8"}, {"confidence": float("inf")}):
            with self.subTest(config=config), self.assertRaises(ValueError):
                self.registry.select(config=config)
        expected = self.registry.select(yolox.SPEC.identifier, rate=2).profile
        for profile in (yolox.SPEC.profile, replace(expected, freshness_s=.8),
                        replace(expected, stall_s=1.5), DetectorProfile(ImageFormat(320, 180), rate=2)):
            with self.subTest(profile=profile), self.assertRaises(ValueError):
                self.registry.host(self.slot(profile), yolox.SPEC.identifier, rate=2)
        fixed = fixture_registry()
        for rate in (2, fixed.select().profile.rate):
            with self.assertRaises(ValueError):
                fixed.select(rate=rate)
        original = fixed.select()
        self.assertEqual(fixed.host(self.slot(original.profile)).selection, original)

    def test_unavailable_model_fails_without_substitution_and_releases_camera(self):
        # No registered weights exist at the trusted test paths.
        for chosen in (yolox.SPEC, nano.SPEC):
            host = self.registry.host(self.slot(chosen.profile), chosen.identifier)
            host.start()
            try:
                end = monotonic() + 5
                while host.state is HostState.INITIALIZING and monotonic() < end:
                    sleep(.005)
                self.assertIs(host.state, HostState.FAILED)
                self.assertEqual(host.selection.spec, chosen)
                self.assertEqual(host.telemetry()[0]["initialization_failed"], 1)
                self.assertIsNone(host.take_result())
            finally:
                self.assertTrue(host.close())
