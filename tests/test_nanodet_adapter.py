"""LM-1 through LM-7 for the explicitly bound NanoDet FP32 model."""

from collections import Counter
from contextlib import ExitStack
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic_ns
from types import ModuleType
import unittest
from unittest.mock import patch

import test_yolox_adapter as fixtures
from experiments import nanodet_adapter as nano
from experiments import yolox_adapter as yolox
from experiments.detector_input import DetectorFrame, DetectorProfile, ImageFormat, LatestFrame
from experiments.model_adapter import HostState, MAX_FINDINGS, ResultFailure, TrustedRegistry


REFERENCE_HASHES = {
    "nanodet.py": "5ba84922eaefdc48d0066cffdfb721d0d434c5f3b92213563161e00da26cea1b",
    "demo.py": "43aee38581c4b9c22e5aa16317082f998b4a5164b80f4440f3d692f8e30854e1",
}
# Hand-labelled visible extent in delivered coordinates, before model evaluation.
# Apollo 11 crew: seated left and right partially occlude the standing subject.
# Quarantine: the window cuts off three astronauts. Two spectators at the top/right
# are included along with the foreground subject.
QUALITY = {
    "apollo-crew.jpg": ("ba9ccc7c8accc044ebe71fbe402255d45f4cb0fec67f2c9afbfb4ed71d671784",
                        ((112, 114, 304, 360), (235, 48, 384, 360), (347, 119, 511, 360))),
    "apollo-quarantine.jpg": ("c343a5b04b24dad26b09224d148aa5cdb098d4e442c9f853a97741007dfacaef",
                              ((193, 91, 244, 178), (224, 91, 286, 176), (272, 91, 330, 175),
                               (407, 44, 500, 360), (433, 18, 476, 52), (462, 23, 500, 120))),
    "blue-marble.jpg": ("f239b32b4e037d2c6a5ad0958e6b6e8c302e450618f852b0c9dac5fdc27fbd78", ()),
}
CONFIDENCE_TOLERANCE = 0.001
BOX_TOLERANCE = 2


def verified_bytes(path, digest):
    data = path.read_bytes()
    if sha256(data).hexdigest() != digest:
        raise ValueError(f"unexpected public fixture or reference bytes for {path.name}")
    return data


def overlap(a, b):
    x1, y1, x2, y2 = a
    u1, v1, u2, v2 = b
    shared = max(0, min(x2, u2) - max(x1, u1)) * max(0, min(y2, v2) - max(y1, v1))
    return shared / ((x2 - x1) * (y2 - y1) + (u2 - u1) * (v2 - v1) - shared)


class NanoDetConfigTests(unittest.TestCase):
    await_condition = fixtures.YoloxConfigTests.await_condition

    def test_selection_and_artifact_checks(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / nano.ARTIFACT_NAME
            registry = TrustedRegistry((yolox.bind_yolox("unused.onnx"), nano.bind_nanodet(path)),
                                       default=yolox.SPEC.identifier)
            self.assertEqual(registry.select().spec, yolox.SPEC)
            selection = registry.select(nano.SPEC.identifier)
            self.assertEqual(selection.spec, nano.SPEC)
            self.assertEqual(dict(selection.config), {"confidence": .35, "nms": .60, "backend": "onnxruntime"})
            wrong_profile = DetectorProfile(ImageFormat(320, 180, "gray8"), rate=5)
            wrong_slot = LatestFrame("wrong-format", wrong_profile)
            self.addCleanup(wrong_slot.close)
            for identifier in (yolox.SPEC.identifier, nano.SPEC.identifier):
                with self.assertRaises(ValueError):
                    registry.host(wrong_slot, identifier)
            for config in ({"confidence": False}, {"nms": 1.1}, {"path": "untrusted.onnx"},
                           {"backend": "opencv"}, {"classes": "person"}):
                with self.subTest(config=config), self.assertRaises(ValueError):
                    registry.select(nano.SPEC.identifier, config)
            slot = LatestFrame("artifact", nano.SPEC.profile)
            self.addCleanup(slot.close)
            for variant in ("missing", "pointer", "same-size"):
                if variant == "pointer":
                    path.write_bytes(b"version https://git-lfs.github.com/spec/v1\n")
                elif variant == "same-size":
                    with path.open("wb") as target:
                        target.truncate(nano.ARTIFACT_BYTES)
                host = registry.host(slot, nano.SPEC.identifier)
                host.start()
                try:
                    self.await_condition(lambda: host.state is HostState.FAILED)
                    self.assertEqual(host.telemetry()[0]["initialization_failed"], 1)
                    self.assertIsNone(host.take_result())
                finally:
                    self.assertTrue(host.close())


@unittest.skipUnless(os.environ.get("LAVN_RUN_NANODET") == "1", "enable NanoDet public fixtures and isolated runtime")
class NanoDetRuntimeTests(unittest.TestCase):
    await_condition = NanoDetConfigTests.await_condition

    def setUp(self):
        self.cv, self.np, self.yolox_dir = fixtures.local_runtime()
        self.directory = Path(os.environ["LAVN_NANODET_DIR"])
        self.artifact = self.directory / nano.ARTIFACT_NAME
        self.cancel = Event()

    def adapter(self, binder, artifact, config):
        factory = binder(artifact)
        adapter = factory()
        self.addCleanup(adapter.close)
        adapter.initialize(factory.validate_config(config), self.cancel)
        return adapter

    def frame(self, rgb, sequence=0):
        return DetectorFrame("public", 1, sequence, nano.SPEC.profile.image, rgb.tobytes(), monotonic_ns())

    def test_reference_positive_and_empty(self):
        cv, np = self.cv, self.np
        upstream = ModuleType("nanodet")
        exec(compile(verified_bytes(self.directory / "nanodet.py", REFERENCE_HASHES["nanodet.py"]),
                     "nanodet.py", "exec"), vars(upstream))
        demo = {"__name__": "verified_nanodet_demo"}
        with patch.dict(sys.modules, {"nanodet": upstream}):
            exec(compile(verified_bytes(self.directory / "demo.py", REFERENCE_HASHES["demo.py"]),
                         "demo.py", "exec"), demo)
        reference = upstream.NanoDet(str(self.artifact), backend_id=cv.dnn.DNN_BACKEND_OPENCV,
                                    target_id=cv.dnn.DNN_TARGET_CPU)
        self.assertEqual(demo["classes"], yolox.COCO)
        adapter = self.adapter(nano.bind_nanodet, self.artifact, {})
        for sequence, name in enumerate((*fixtures.POSITIVES, "empty")):
            with self.subTest(image=name):
                rgb = (fixtures.delivered(cv, np, self.yolox_dir, name) if name != "empty"
                       else np.full((360, 640, 3), 114, dtype=np.uint8))
                padded, geometry = demo["letterbox"](cv.cvtColor(rgb, cv.COLOR_RGB2BGR))
                blob, _ = nano._preprocess(cv, np, rgb)
                np.testing.assert_array_equal(blob, reference.pre_process(padded))
                preds = reference.infer(padded)
                expected = []
                for detection in preds:
                    edges = tuple(demo["unletterbox"](detection[:4], rgb.shape[:2], geometry).tolist())
                    if edges[0] < edges[2] and edges[1] < edges[3]:
                        expected.append((demo["classes"][int(detection[-1])], float(detection[-2]), edges))
                actual = adapter.process(self.frame(rgb, sequence), self.cancel)
                result = [(f.label, f.confidence, tuple(vars(f.box).values())) for f in actual]
                print(json.dumps({"fixture": name, "reference": expected, "nanodet": result}), flush=True)
                self.assertEqual(len(actual), len(expected))
                for (label, score, edges), (ref_label, ref_score, ref_edges) in zip(result, expected):
                    self.assertEqual(label, ref_label)
                    self.assertAlmostEqual(score, ref_score, delta=CONFIDENCE_TOLERANCE)
                    for edge, ref_edge in zip(edges, ref_edges):
                        self.assertAlmostEqual(edge, ref_edge, delta=BOX_TOLERANCE)
                if name == "empty":
                    self.assertEqual(actual, ())
                else:
                    label, (x, y) = fixtures.POSITIVES[name]
                    self.assertTrue(any(f.label == label and f.box.left < x < f.box.right
                                        and f.box.top < y < f.box.bottom
                                        and 40 <= f.box.right - f.box.left <= 450 for f in actual))

    def test_independent_person_annotations(self):
        cv, np = self.cv, self.np
        adapters = (
            self.adapter(yolox.bind_yolox, self.yolox_dir / yolox.ARTIFACT_NAME,
                         {"backend": "onnxruntime", "confidence": .35, "nms": .60}),
            self.adapter(nano.bind_nanodet, self.artifact, {"confidence": .35, "nms": .60}),
        )
        for name, (digest, annotations) in QUALITY.items():
            bgr = cv.imdecode(np.frombuffer(verified_bytes(self.directory / name, digest), dtype=np.uint8),
                              cv.IMREAD_COLOR)
            self.assertIsNotNone(bgr)
            h, w = bgr.shape[:2]
            ratio = min(640 / w, 360 / h)
            tile = cv.resize(cv.cvtColor(bgr, cv.COLOR_BGR2RGB),
                             (round(w * ratio), round(h * ratio)), interpolation=cv.INTER_AREA)
            y, x = (360 - tile.shape[0]) // 2, (640 - tile.shape[1]) // 2
            rgb = np.full((360, 640, 3), 114, dtype=np.uint8)
            rgb[y:y + tile.shape[0], x:x + tile.shape[1]] = tile
            for adapter in adapters:
                remaining = dict(enumerate(annotations))
                findings = adapter.process(self.frame(rgb), self.cancel)
                matches, false = [], []
                for found in sorted(findings, key=lambda f: -f.confidence):
                    if found.label != "person":
                        continue
                    edges = tuple(vars(found.box).values())
                    iou, index = max(((overlap(edges, box), i) for i, box in remaining.items()),
                                     default=(0, -1))
                    if iou >= .50:
                        del remaining[index]
                        matches.append({"annotation": index, "iou": iou, "box": edges, "score": found.confidence})
                    else:
                        false.append({"box": edges, "best_unmatched_iou": iou, "score": found.confidence})
                print(json.dumps({"quality": name, "model": adapter.spec.identifier, "matches": matches,
                                  "missed": list(remaining), "false_positives": false,
                                  "other_labels": Counter(f.label for f in findings if f.label != "person")}),
                      flush=True)

    def test_decoding_validation_and_cap(self):
        cv, np = self.cv, self.np
        decoder = nano._Decoder(cv, np)
        transform = nano.Letterbox(416, 416, 416, 416, 0, 0)
        valid = [np.zeros(shape, dtype=np.float32) for _, shape, _ in nano.OUTPUTS]
        valid[0][0, :52:2, 0] = .8
        valid[1][0, :, 1::8] = 30
        findings = decoder.findings(valid, transform, .35, .60)
        self.assertEqual(len(findings), MAX_FINDINGS)
        self.assertTrue(all(f.label == "person" and abs(f.confidence - .8) < 1e-6 for f in findings))
        self.assertEqual(tuple(vars(findings[0].box).values()), (0, 0, 12, 12))
        for malformed in (valid[:-1], [valid[0][0], *valid[1:]], [valid[0].astype(np.float64), *valid[1:]]):
            with self.assertRaises(ValueError):
                decoder.findings(malformed, transform, .35, .60)
        for layer, value in ((0, 1.1), (0, np.nan), (1, np.inf)):
            bad = [output.copy() for output in valid]
            bad[layer].flat[0] = value
            with self.assertRaises(ValueError):
                decoder.findings(bad, transform, .35, .60)

    def test_failed_initialization_and_malformed_session_release_capacity(self):
        import onnxruntime as ort

        registry = TrustedRegistry((nano.bind_nanodet(self.artifact),), default=nano.SPEC.identifier)
        slot = LatestFrame("failure", nano.SPEC.profile, clock=lambda: 10)
        self.addCleanup(slot.close)
        with patch.object(ort, "InferenceSession", side_effect=RuntimeError("injected initialization failure")):
            host = registry.host(slot)
            host.start()
            try:
                self.await_condition(lambda: host.state is HostState.FAILED)
                self.assertEqual(host.telemetry()[0]["initialization_failed"], 1)
                self.assertIsNone(host.take_result())
            finally:
                self.assertTrue(host.close())
        with (patch.object(ort.InferenceSession, "run", return_value=[]),
              patch("experiments.model_adapter.monotonic_ns", return_value=10)):
            host = registry.host(slot)
            host.start()
            try:
                self.await_condition(lambda: host.state is HostState.READY)
                generation = slot.begin()
                self.assertTrue(slot.offer(DetectorFrame(slot.camera, generation, 0, slot.image,
                                                         bytes(slot.image.size), 10)))
                self.await_condition(lambda: host.state is HostState.FAILED)
                result = host.take_result()
                self.assertIs(result.failure, ResultFailure.INFERENCE)
                self.assertEqual(result.findings, ())
            finally:
                self.assertTrue(host.close())

    def test_real_forward_invalidated_on_generation_change(self):
        completed, release = Event(), Event()

        def timing(camera, *_):
            if camera is not None and not completed.is_set():
                completed.set()
                if not release.wait(6):
                    raise TimeoutError("test did not release the old-generation forward")

        with ExitStack() as cleanup, patch("experiments.model_adapter.monotonic_ns", return_value=10):
            registry = TrustedRegistry((nano.bind_nanodet(self.artifact, timing=timing),),
                                       default=nano.SPEC.identifier)
            slot = LatestFrame("generation", nano.SPEC.profile, clock=lambda: 10)
            cleanup.callback(slot.close)
            host = registry.host(slot)
            host.start()
            cleanup.callback(lambda: self.assertTrue(host.close()))
            cleanup.callback(release.set)
            generation = slot.begin()
            rgb = fixtures.delivered(self.cv, self.np, self.yolox_dir, "astronaut.png").tobytes()
            self.assertTrue(slot.offer(DetectorFrame(slot.camera, generation, 0, slot.image, rgb, 10)))
            self.assertTrue(completed.wait(6))
            slot.invalidate(generation)
            active = slot.begin()
            self.assertTrue(slot.offer(DetectorFrame(slot.camera, active, 0, slot.image, rgb, 10)))
            release.set()
            result = self.await_condition(host.take_result)
            self.assertEqual((result.reader_generation, result.camera, result.model_id, result.activation_id),
                             (active, slot.camera, nano.SPEC.identifier, host.activation_id))
            self.assertIsNone(result.failure)
            self.assertEqual(host.telemetry()[0]["discarded_after_inference"], 1)
