"""RMOD-1 through RMOD-7 with opt-in local weights and public fixtures."""

from collections import defaultdict, deque
from contextlib import ExitStack
from hashlib import sha256
from importlib.metadata import version
import json
import math
import os
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from threading import Event, get_ident
from time import monotonic, monotonic_ns, sleep
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

import test_detector_input as detector
from experiments import nanodet_adapter as nano
from experiments.detector_input import DetectorFrame, LatestFrame
from experiments.model_adapter import (
    HostState, MAX_FINDINGS, MAX_MEASUREMENTS, ModelResult, ResultFailure, TrustedRegistry,
)
from experiments.yolox_adapter import (
    ARTIFACT_BYTES, ARTIFACT_NAME, ARTIFACT_SHA256, COCO, ONNX_RUNTIME, OPENCV, SPEC, Letterbox, _Decoder, _ort_forward, _preprocess,
    bind_yolox,
)


# Declared before inference. Each point is inside the subject's upper body in the
# 640x360 delivered image. The width range rejects whole-frame detections.
POSITIVES = {"astronaut.png": ("person", (310, 122)), "grace_hopper.jpg": ("person", (320, 115))}
PUBLIC_SHA256 = {
    "astronaut.png": "88431cd9653ccd539741b555fb0a46b61558b301d4110412b5bc28b5e3ea6cb5",
    "grace_hopper.jpg": "a8ca6d734765703b09728ab47fe59f473d93ae3967fc24c7c0288c3c7adb7130",
}
REFERENCE_SHA256 = {
    "demo.py": "9d6a656646aaf07655b6fafc133c9cb45d6f8da2d7e5eea9388974032567928d",
    "yolox.py": "538b1961890f8112e2851c3f01624be1cf6f5120a27ce8da9b390c73a0f5ada1",
}
THREADS = 2
CONFIDENCE_TOLERANCE = 0.001
BOX_EDGE_TOLERANCE = 2


def trial_backend():
    return os.environ.get("LAVN_YOLOX_BACKEND", OPENCV)


def local_runtime():
    import cv2 as cv
    import numpy as np

    cv.setNumThreads(THREADS)
    cv.ocl.setUseOpenCL(False)
    return cv, np, Path(os.environ["LAVN_YOLOX_DIR"])


def delivered(cv, np, directory, name):
    data = (directory / name).read_bytes()
    if sha256(data).hexdigest() != PUBLIC_SHA256[name]:
        raise ValueError(f"unexpected public fixture bytes for {name}")
    bgr = cv.imdecode(np.frombuffer(data, dtype=np.uint8), cv.IMREAD_COLOR)
    if bgr is None:
        raise ValueError(f"missing public fixture {name}")
    rgb = cv.cvtColor(bgr, cv.COLOR_BGR2RGB)
    h, w = rgb.shape[:2]
    ratio = min(640 / w, 360 / h)
    resized = cv.resize(rgb, (round(w * ratio), round(h * ratio)), interpolation=cv.INTER_AREA)
    y, x = (360 - resized.shape[0]) // 2, (640 - resized.shape[1]) // 2
    frame = np.full((360, 640, 3), 114, dtype=np.uint8)
    frame[y:y + resized.shape[0], x:x + resized.shape[1]] = resized
    return frame


def distribution(ns):
    values = sorted(value / 1e6 for value in ns)
    if not values:
        return {}
    return dict(n=len(values), min=round(values[0], 3), median=round(median(values), 3),
                p95=round(values[math.ceil(len(values) * .95) - 1], 3), max=round(values[-1], 3))


def stages(samples, start, end):
    window = [row for row in samples if start <= row[-1] < end]
    return {name: distribution(row[right] - row[left] for row in window)
            for name, left, right in (("pre", 0, 1), ("forward", 1, 2), ("post", 2, 3), ("total", 0, 3))}


class TrialTimings:
    """Attribute cold initialization using the host thread that first forwards."""

    def __init__(self):
        self.initialized = {}
        self.cold_ms = {}
        self.stages = defaultdict(lambda: deque(maxlen=MAX_MEASUREMENTS))

    def record(self, camera, *row):
        if camera is None:
            self.initialized[get_ident()] = (row[1] - row[0]) / 1e6
        else:
            self.cold_ms[camera] = self.initialized[get_ident()]
            self.stages[camera].append(row)


class YoloxConfigTests(unittest.TestCase):
    def test_ort_session_is_cpu_only_and_validates_the_graph_contract(self):
        session = Mock()
        session.get_providers.return_value = ["CPUExecutionProvider"]
        session.get_inputs.return_value = [SimpleNamespace(name="images", shape=[1, 3, 640, 640],
                                                           type="tensor(float)")]
        session.get_outputs.return_value = [SimpleNamespace(name="output", shape=[1, 8400, 85],
                                                            type="tensor(float)")]
        session.get_overridable_initializers.return_value = []
        runtime = Mock()
        runtime.get_available_providers.return_value = ["AzureExecutionProvider", "CPUExecutionProvider"]
        runtime.InferenceSession.return_value = session
        with patch.dict("sys.modules", {"onnxruntime": runtime}):
            forward = _ort_forward(b"verified by the caller")
            options = runtime.SessionOptions.return_value
            runtime.InferenceSession.assert_called_once_with(b"verified by the caller", sess_options=options,
                                                             providers=["CPUExecutionProvider"], enable_fallback=False)
            self.assertEqual(options.execution_mode, runtime.ExecutionMode.ORT_SEQUENTIAL)
            self.assertEqual(options.graph_optimization_level, runtime.GraphOptimizationLevel.ORT_ENABLE_ALL)
            self.assertEqual((options.intra_op_num_threads, options.inter_op_num_threads), (2, 1))
            self.assertEqual(options.add_session_config_entry.call_args_list, [
                call("session.intra_op.allow_spinning", "0"), call("session.inter_op.allow_spinning", "0"),
            ])
            blob, output = object(), object()
            session.run.return_value = [output]
            self.assertIs(forward(blob), output)
            session.run.assert_called_once_with(["output"], {"images": blob})
            session.get_overridable_initializers.return_value = [object()]
            with self.assertRaises(ValueError):
                _ort_forward(b"verified by the caller")
            session.get_overridable_initializers.return_value = []
            for field, invalid in (("name", "other"), ("shape", [1, None, 85]), ("type", "tensor(double)")):
                with patch.object(session.get_outputs.return_value[0], field, invalid), self.assertRaises(ValueError):
                    _ort_forward(b"verified by the caller")
            session.get_providers.return_value.append("AzureExecutionProvider")
            with self.assertRaises(ValueError):
                _ort_forward(b"verified by the caller")
            runtime.InferenceSession.reset_mock()
            runtime.get_available_providers.return_value = ["AzureExecutionProvider"]
            with self.assertRaises(ValueError):
                _ort_forward(b"verified by the caller")
            runtime.InferenceSession.assert_not_called()

    def test_selection_is_explicit_and_configuration_is_bounded(self):
        registry = TrustedRegistry((bind_yolox("missing.onnx"),), default=SPEC.identifier)
        self.assertEqual(registry.select().spec, SPEC)
        self.assertEqual(registry.select().config["backend"], OPENCV)
        self.assertEqual(registry.select(config={"backend": ONNX_RUNTIME}).config["backend"], ONNX_RUNTIME)
        self.assertEqual(registry.select(config={"classes": "person,truck"}).config["classes"], "person,truck")
        for config in ({"path": "arbitrary.onnx"}, {"confidence": True}, {"nms": 1.1},
                       {"classes": "person,person"}, {"classes": "unknown"}, {"backend": "cuda"},
                       {"backend": None}):
            with self.subTest(config=config), self.assertRaises(ValueError):
                registry.select(config=config)

    def test_missing_and_substituted_artifacts_fail_through_host_and_release_capacity(self):
        with TemporaryDirectory() as directory:
            artifact = Path(directory) / ARTIFACT_NAME
            registry = TrustedRegistry((bind_yolox(artifact),), default=SPEC.identifier)
            slot = LatestFrame("fixture", SPEC.profile)
            self.addCleanup(slot.close)
            for fixture in ("missing", "pointer", "same-size-substitute"):
                if fixture == "pointer":
                    artifact.write_bytes(b"version https://git-lfs.github.com/spec/v1\n")
                if fixture == "same-size-substitute":
                    with artifact.open("wb") as target:
                        target.truncate(ARTIFACT_BYTES)
                for backend in (OPENCV, ONNX_RUNTIME):
                    host = registry.host(slot, config={"backend": backend})
                    host.start()
                    try:
                        self.await_condition(lambda: host.state is HostState.FAILED)
                        self.assertEqual(host.telemetry()[0]["initialization_failed"], 1)
                        self.assertIsNone(host.take_result())
                    finally:
                        self.assertTrue(host.close())

    def await_condition(self, condition, timeout=6):
        end = monotonic() + timeout
        while monotonic() < end:
            value = condition()
            if value:
                return value
            sleep(0.005)
        self.fail("YOLOX host condition did not complete")


@unittest.skipUnless(os.environ.get("LAVN_RUN_REAL_MODEL") == "1",
                     "set LAVN_RUN_REAL_MODEL=1 with isolated runtime and LAVN_YOLOX_DIR")
class YoloxRuntimeTests(unittest.TestCase):
    await_condition = YoloxConfigTests.await_condition

    def setUp(self):
        self.cv, self.np, self.directory = local_runtime()
        self.artifact = self.directory / ARTIFACT_NAME
        self.backend = trial_backend()

    @unittest.skipUnless(os.environ.get("LAVN_RUN_YOLOX_EQUIVALENCE") == "1",
                         "set LAVN_RUN_YOLOX_EQUIVALENCE=1 with both runtimes")
    def test_matched_fixture_equivalence(self):
        cv, np = self.cv, self.np
        factory = bind_yolox(self.artifact)
        cancel = Event()
        adapters = {}
        with ExitStack() as cleanup:
            for backend in (OPENCV, ONNX_RUNTIME):
                adapter = adapters[backend] = factory()
                cleanup.callback(adapter.close)
                adapter.initialize(factory.validate_config({"backend": backend}), cancel)
            for sequence, name in enumerate((*POSITIVES, "empty")):
                with self.subTest(fixture=name):
                    rgb = (np.full((360, 640, 3), 114, dtype=np.uint8) if name == "empty"
                           else delivered(cv, np, self.directory, name))
                    frame = DetectorFrame("comparison", 1, sequence, SPEC.profile.image, rgb.tobytes(),
                                          monotonic_ns())
                    findings, scores = {}, {}
                    for backend, adapter in adapters.items():
                        with patch.object(adapter._decoder, "findings", wraps=adapter._decoder.findings) as decode:
                            findings[backend] = adapter.process(frame, cancel)
                        rows = decode.call_args.args[0][0]
                        scores[backend] = rows[:, 4] * rows[:, 5:].max(axis=1)
                    crossing = np.flatnonzero((scores[OPENCV] > .35) != (scores[ONNX_RUNTIME] > .35))
                    left, right = findings[OPENCV], findings[ONNX_RUNTIME]
                    print(json.dumps({"fixture": name,
                                      "findings": {backend: [[f.label, f.confidence, vars(f.box)] for f in items]
                                                   for backend, items in findings.items()},
                                      "raw_max_score_delta": float(np.max(abs(scores[ONNX_RUNTIME] - scores[OPENCV]))),
                                      "threshold_crossings": [[int(i), float(scores[OPENCV][i]),
                                                               float(scores[ONNX_RUNTIME][i])] for i in crossing]}),
                          flush=True)
                    self.assertEqual(len(crossing), 0)
                    self.assertEqual([f.label for f in left], [f.label for f in right])
                    for a, b in zip(left, right):
                        self.assertAlmostEqual(a.confidence, b.confidence, delta=CONFIDENCE_TOLERANCE)
                        for edge, actual in vars(a.box).items():
                            self.assertAlmostEqual(actual, getattr(b.box, edge), delta=BOX_EDGE_TOLERANCE)
                    if name == "empty":
                        self.assertEqual((left, right), ((), ()))
                    else:
                        label, (x, y) = POSITIVES[name]
                        for items in findings.values():
                            self.assertTrue(any(f.label == label and f.box.left < x < f.box.right
                                                and f.box.top < y < f.box.bottom
                                                and 40 <= f.box.right - f.box.left <= 450 for f in items))

    def test_output_validation_filtering_and_bounded_class_aware_nms(self):
        np = self.np
        decoder = _Decoder(self.cv, np)
        transform = Letterbox(640, 360, 1)
        output = np.zeros((1, 8400, 85), dtype=np.float32)

        def candidate(row, label, center, size, probability):
            stride = decoder.strides[row, 0]
            output[0, row, :2] = np.asarray(center) / stride - decoder.grid[row]
            output[0, row, 2:4] = np.log(np.asarray(size) / stride)
            output[0, row, 4] = probability
            output[0, row, 5 + COCO.index(label)] = 0.8

        candidate(0, "person", (5, 12), (24, 20), 0.9)
        candidate(1, "person", (5, 12), (24, 20), 0.8)
        candidate(2, "dog", (5, 12), (24, 20), 0.9)
        candidate(3, "truck", (5, 600), (24, 20), 1.0)  # Entirely in padding
        for row in range(4, 25):
            candidate(row, "car", (24 * row, 100), (10, 10), 0.7)
        all_findings = decoder.findings(output, transform, .35, .5, ())
        self.assertEqual(len(all_findings), MAX_FINDINGS)
        self.assertEqual([item.label for item in all_findings[:2]], ["person", "dog"])
        self.assertAlmostEqual(all_findings[0].confidence, .72)
        self.assertEqual(all_findings[0].box.left, 0)
        self.assertTrue(all(item.label == "car" for item in all_findings[2:]))
        self.assertEqual(decoder.findings(output, transform, .35, .5, {COCO.index("dog")}),
                         (all_findings[1],))
        for malformed in (output[0], output.astype(np.float64)):
            with self.assertRaises(ValueError):
                decoder.findings(malformed, transform, .35, .5, ())
        for position, value in ((0, np.nan), (2, np.inf), (2, 400), (5, 1.1)):
            bad = output.copy()
            bad[0, 7, position] = value
            with self.assertRaises(ValueError):
                decoder.findings(bad, transform, .35, .5, ())

    def test_public_fixtures_and_pinned_upstream_reference(self):
        import sys

        cv, np = self.cv, self.np
        upstream = {}
        for name, expected in REFERENCE_SHA256.items():
            source = (self.directory / name).read_bytes()
            self.assertEqual(sha256(source).hexdigest(), expected)
            upstream[name] = compile(source, name, "exec")
        adapter_reference = {}
        exec(upstream["yolox.py"], adapter_reference)
        reference = {"__name__": "verified_opencv_demo"}
        with patch.dict(sys.modules, {"yolox": SimpleNamespace(YoloX=adapter_reference["YoloX"])}):
            exec(upstream["demo.py"], reference)
        network = reference["YoloX"](str(self.artifact), backendId=cv.dnn.DNN_BACKEND_OPENCV,
                                     targetId=cv.dnn.DNN_TARGET_CPU)
        factory = bind_yolox(self.artifact)
        adapter = factory()
        cancel = Event()
        self.addCleanup(adapter.close)
        adapter.initialize(factory.validate_config({}), cancel)
        adapter.reset(1)
        empty = np.full((360, 640, 3), 114, dtype=np.uint8)
        native_nms = cv.dnn.NMSBoxesBatched
        temporary = TemporaryDirectory(prefix="lavn-yolox-annotations-")
        self.addCleanup(temporary.cleanup)
        annotations = Path(temporary.name)

        def reference_xywh(boxes, scores, labels, confidence, nms):
            xywh = [[x0, y0, x1 - x0, y1 - y0] for x0, y0, x1, y1 in boxes]
            return native_nms(xywh, scores, labels, confidence, nms)

        for sequence, name in enumerate((*POSITIVES, "empty")):
            with self.subTest(fixture=name):
                rgb = delivered(cv, np, self.directory, name) if name in POSITIVES else empty
                padded, scale = reference["letterbox"](rgb)
                blob, geometry = _preprocess(cv, np, rgb)
                np.testing.assert_array_equal(blob, network.preprocess(padded))
                self.assertEqual(geometry.scale, scale)
                # Exercise scale and padding beyond the adapter's fixed 1:1 delivered input.
                other, other_scale = reference["letterbox"](rgb[:180, :320])
                other_blob, other_geometry = _preprocess(cv, np, rgb[:180, :320])
                self.assertEqual(other_geometry.scale, other_scale)
                np.testing.assert_array_equal(other_blob, network.preprocess(other))
                self.assertEqual(other_geometry.box((20, 40, 40, 40)).left, 10)
                unmodified = network.infer(padded)
                with patch.object(cv.dnn, "NMSBoxesBatched", side_effect=reference_xywh):
                    independent = network.infer(padded)
                frame = DetectorFrame("smoke", 1, sequence, SPEC.profile.image, rgb.tobytes(), monotonic_ns())
                findings = adapter.process(frame, cancel)
                expected = [(reference["classes"][int(detection[5])], float(detection[4]),
                             detection[:4] / scale) for detection in independent
                            if max(0, detection[0]) < min(640, detection[2])
                            and max(0, detection[1]) < min(360, detection[3])]
                self.assertEqual(len(findings), len(expected))
                for found, (label, score, edges) in zip(findings, expected):
                    self.assertEqual(found.label, label)
                    self.assertAlmostEqual(found.confidence, score, places=5)
                    left, top, right, bottom = np.clip(edges, (0, 0, 0, 0), (640, 360, 640, 360))
                    np.testing.assert_allclose(tuple(vars(found.box).values()), (left, top, right, bottom), atol=1.01)
                print(json.dumps({"fixture": name, "upstream_original_count": len(unmodified),
                                  "upstream_corrected_count": len(expected),
                                  "findings": [[f.label, f.confidence, vars(f.box)] for f in findings]}),
                      flush=True)
                if name not in POSITIVES:
                    self.assertEqual(findings, ())
                    continue
                label, (x, y) = POSITIVES[name]
                self.assertTrue(any(f.label == label and f.box.left < x < f.box.right
                                    and f.box.top < y < f.box.bottom and 40 <= f.box.right - f.box.left <= 450
                                    for f in findings))
                annotated = cv.cvtColor(rgb, cv.COLOR_RGB2BGR)
                for f in findings:
                    b = f.box
                    cv.rectangle(annotated, (b.left, b.top), (b.right - 1, b.bottom - 1), (0, 255, 0), 2)
                    cv.putText(annotated, f"{f.label} {f.confidence:.2f}", (b.left, max(15, b.top)),
                               cv.FONT_HERSHEY_SIMPLEX, .5, (0, 255, 0), 1)
                self.assertTrue(cv.imwrite(str(annotations / f"annotated-{name}.png"), annotated))

    def test_actual_host_discards_inflight_result_from_invalidated_generation(self):
        # Isolate generation validation from runtime speed. The benchmark tests
        # use the real monotonic clock and the unchanged 800 ms host limit.
        reached, release = Event(), Event()

        def after_forward(camera, *_):
            if camera is not None and not reached.is_set():
                reached.set()
                if not release.wait(6):
                    raise TimeoutError("test did not release the held completion")

        factory = bind_yolox(self.artifact, timing=after_forward)
        registry = TrustedRegistry((factory,), default=SPEC.identifier)
        fixed_ns = 10
        slot = LatestFrame("generation", SPEC.profile, clock=lambda: fixed_ns)
        image = delivered(self.cv, self.np, self.directory, "grace_hopper.jpg").tobytes()
        host = registry.host(slot, config={"backend": self.backend})
        with patch("experiments.model_adapter.monotonic_ns", return_value=fixed_ns):
            try:
                old = slot.begin()
                host.start()
                self.await_condition(lambda: host.state is HostState.READY)
                self.assertTrue(slot.offer(DetectorFrame(slot.camera, old, 0, slot.image, image, fixed_ns)))
                self.assertTrue(reached.wait(6))
                slot.invalidate(old)
                latest = slot.begin()
                self.assertTrue(slot.offer(DetectorFrame(slot.camera, latest, 0, slot.image, image, fixed_ns)))
                self.assertTrue(slot.offer(DetectorFrame(slot.camera, latest, 1, slot.image, image, fixed_ns)))
                self.assertEqual(slot.snapshot()[2], 1)
                self.assertEqual(slot.snapshot()[3]["replaced"], 1)
                release.set()
                result = self.await_condition(host.take_result)
                self.assertIsInstance(result, ModelResult)
                self.assertEqual((result.camera, result.activation_id, result.reader_generation, result.image),
                                 (slot.camera, host.activation_id, latest, slot.image))
                self.assertIsNone(result.capture_utc)
                self.assertEqual(result.frame_sequence, 1)
                self.assertIsNone(result.failure)
                self.assertTrue(any(f.label == "person" for f in result.findings))
                counts, measurements, _ = host.telemetry()
                self.assertEqual(counts["resets"], 2)
                self.assertEqual([row.disposition for row in measurements], ["discarded_after_inference", "success"])
            finally:
                release.set()
                slot.close()
                self.assertTrue(host.close())
        self.assertIs(host.state, HostState.STOPPED)

    @unittest.skipUnless(trial_backend() == ONNX_RUNTIME, "ONNX Runtime fault injection requires explicit selection")
    def test_ort_initialization_and_malformed_output_fail_closed(self):
        import onnxruntime as ort

        slot = LatestFrame("fault", SPEC.profile, clock=lambda: 10)
        self.addCleanup(slot.close)
        registry = TrustedRegistry((bind_yolox(self.artifact),), default=SPEC.identifier)
        config = {"backend": ONNX_RUNTIME}
        first = registry.host(slot, config=config)
        with (patch.object(ort, "InferenceSession", side_effect=RuntimeError("injected session failure")),
              patch.object(self.cv.dnn, "readNetFromONNX") as opencv):
            first.start()
            try:
                self.await_condition(lambda: first.state is HostState.FAILED)
                self.assertEqual(first.telemetry()[0]["initialization_failed"], 1)
                self.assertIsNone(first.take_result())
                opencv.assert_not_called()
            finally:
                self.assertTrue(first.close())

        second = registry.host(slot, config=config)
        with (patch.object(ort.InferenceSession, "run", return_value=[self.np.zeros((1,), self.np.float32)]),
              patch("experiments.model_adapter.monotonic_ns", return_value=10)):
            second.start()
            try:
                self.await_condition(lambda: second.state is HostState.READY)
                generation = slot.begin()
                image = bytes(640 * 360 * 3)
                self.assertTrue(slot.offer(DetectorFrame(slot.camera, generation, 0, slot.image, image, 10)))
                self.await_condition(lambda: second.state is HostState.FAILED)
                self.assertEqual(second.telemetry()[0][ResultFailure.INFERENCE.value], 1)
                result = second.take_result()
                self.assertIsInstance(result, ModelResult)
                self.assertIs(result.failure, ResultFailure.INFERENCE)
                self.assertEqual(result.findings, ())
            finally:
                self.assertTrue(second.close())

    def test_single_and_concurrent_host_cpu_benchmark(self):
        self.benchmark_hosts(bind_yolox, self.artifact, SPEC, self.backend, ARTIFACT_SHA256)

    @unittest.skipUnless(os.environ.get("LAVN_NANODET_DIR"), "requires pinned NanoDet fixtures")
    def test_single_and_concurrent_nanodet_cpu_benchmark(self):
        artifact = Path(os.environ["LAVN_NANODET_DIR"]) / nano.ARTIFACT_NAME
        self.benchmark_hosts(nano.bind_nanodet, artifact, nano.SPEC, ONNX_RUNTIME, nano.ARTIFACT_SHA256)

    def benchmark_hosts(self, bind, artifact, spec, backend, digest):
        self.assertIsNotNone(detector.psutil)
        for count in (1, 2):
            timed = TrialTimings()
            registry = TrustedRegistry((bind(artifact, timing=timed.record),), default=spec.identifier)
            with ExitStack() as cleanup:
                slots = [LatestFrame(f"bench-{i}", spec.profile) for i in range(count)]
                samples = {slot.camera: delivered(self.cv, self.np, self.directory, name).tobytes()
                           for slot, name in zip(slots, POSITIVES)}
                hosts = [registry.host(slot, config={"backend": backend}) for slot in slots]
                generations = []
                for slot, host in zip(slots, hosts):
                    generations.append(slot.begin())
                    cleanup.callback(slot.close)
                    host.start()
                    cleanup.callback(host.close)
                self.await_condition(lambda: all(host.state is HostState.READY for host in hosts))
                meter = detector.Resources()
                retrieved = defaultdict(list)
                empty = defaultdict(int)
                people = defaultdict(int)
                previous = {}
                started = monotonic_ns()
                next_offer, next_sample, sequence = started, started + 3_000_000_000, 0
                measure = started + 3_000_000_000
                seconds = 28
                end = measure + seconds * 1_000_000_000
                prior_inputs, prior_hosts = {}, {}
                while (now := monotonic_ns()) < end:
                    if now >= measure and not prior_inputs:
                        prior_inputs = {slot.camera: slot.snapshot()[3] for slot in slots}
                        prior_hosts = {host.camera: host.telemetry()[0] for host in hosts}
                    if now >= next_offer:
                        for slot, generation in zip(slots, generations):
                            self.assertTrue(slot.offer(DetectorFrame(slot.camera, generation, sequence,
                                                                     slot.image, samples[slot.camera], now)))
                        sequence += 1
                        next_offer += 200_000_000
                    if now >= next_sample:
                        meter.sample({"python": [os.getpid()]})
                        next_sample += 500_000_000
                    for host in hosts:
                        result = host.take_result()
                        taken = monotonic_ns()
                        if result is not None and result.inference_completed_ns >= measure and taken < end:
                            self.assertIsNone(result.failure)
                            self.assertEqual((result.camera, result.model_id, result.model_version, result.activation_id),
                                             (host.camera, spec.identifier, spec.version, host.activation_id))
                            identity = (result.reader_generation, result.frame_sequence)
                            self.assertGreater(identity, previous.get(host.camera, (0, -1)))
                            previous[host.camera] = identity
                            retrieved[host.camera].append(taken - result.frame_observed_ns)
                            empty[host.camera] += not result.findings
                            people[host.camera] += any(f.label == "person" for f in result.findings)
                    sleep(.005)
                print(json.dumps({"backend": backend, "model": spec.identifier, "hosts": count,
                                  "seconds": seconds, "warmup_s": 3,
                                  "opencv_threads": self.cv.getNumThreads(), "opencv": version("opencv-python-headless"),
                                  "numpy": version("numpy"),
                                  "resources": meter.report(seconds)}), flush=True)
                for slot, host in zip(slots, hosts):
                    inputs = slot.snapshot()[3]
                    counts, window, pending = host.telemetry()
                    batch = [m for m in window if measure <= m.completed_ns < end]
                    ages = retrieved[slot.camera]
                    admitted = inputs["admitted"] - prior_inputs[slot.camera].get("admitted", 0)
                    print(json.dumps({"camera": slot.camera, "cold_ms": timed.cold_ms[slot.camera],
                                      "activation_id": host.activation_id, "model": spec.identifier,
                                      "version": spec.version, "artifact_sha256": digest,
                                      "config": dict(host.selection.config), "empty_results": empty[slot.camera],
                                      "person_results": people[slot.camera],
                                      "admitted_fps": admitted / seconds, "admitted": admitted,
                                      "replaced_input": inputs.get("replaced", 0) -
                                      prior_inputs[slot.camera].get("replaced", 0),
                                      "expired_before_retrieval": counts.get("discarded_before_retrieval", 0) -
                                      prior_hosts[slot.camera].get("discarded_before_retrieval", 0),
                                      "completed": len(batch), "completed_fps": len(batch) / seconds,
                                      "current": len(ages),
                                      "retrieved_valid_fps": len(ages) / seconds, "retrieval_age_ms": distribution(ages),
                                      "completion_age_ms": distribution(m.completed_ns - m.observed_ns for m in batch),
                                      "service_ms": distribution(m.completed_ns - m.started_ns for m in batch),
                                      "dispositions": dict((kind, sum(m.disposition == kind for m in batch))
                                                           for kind in {m.disposition for m in batch}),
                                      "stages_ms": stages(tuple(timed.stages[slot.camera]), measure, end)}), flush=True)
                    self.assertGreaterEqual(len(batch), 15)
                    self.assertLessEqual(pending, 1)
                    self.assertTrue(host.close())
