"""Trusted OpenCV Zoo NanoDet FP32 adapter for the experimental model host."""

from dataclasses import dataclass
from hashlib import sha256
import math
from pathlib import Path
from time import monotonic_ns

from .detector_input import DetectorProfile, ImageFormat
from .model_adapter import Box, Finding, FindingKind, MAX_FINDINGS, ModelSpec
from .onnx_cpu import cpu_session, tensor_contract
from .yolox_adapter import COCO


ARTIFACT_NAME = "object_detection_nanodet_2022nov.onnx"
ARTIFACT_BYTES = 3_800_954
ARTIFACT_SHA256 = "4b82da9944b88577175ee23a459dce2e26e6e4be573def65b1055dc2d9720186"
SIDE = 416
INPUT = ("input.1", (1, 3, SIDE, SIDE), "tensor(float)")
STRIDES = (8, 16, 32)
LEVELS = (("792", "795"), ("814", "817"), ("836", "839"))
OUTPUTS = tuple((name, (1, (SIDE // stride) ** 2, width), "tensor(float)")
                for stride, names in zip(STRIDES, LEVELS)
                for name, width in zip(names, (len(COCO), 32)))
OUTPUT_NAMES = tuple(name for name, _, _ in OUTPUTS)
SPEC = ModelSpec(
    "nanodet", "2022nov-fp32-5bfd470", "OpenCV Zoo NanoDet FP32",
    DetectorProfile(ImageFormat(640, 360, "rgb24"), rate=5), frozenset({FindingKind.OBJECT}),
    preprocessing="BGR mean/std normalized FP32 NCHW 1x3x416x416, centered zero letterbox.",
    rate_overrides=frozenset({10}),
    artifact_sha256=ARTIFACT_SHA256,
)


@dataclass(frozen=True)
class Letterbox:
    width: int
    height: int
    resized_width: int
    resized_height: int
    left: int
    top: int

    def box(self, edges):
        x1, y1, x2, y2 = edges
        left, right = (min(self.width, max(0, (x - self.left) * self.width / self.resized_width))
                       for x in (x1, x2))
        top, bottom = (min(self.height, max(0, (y - self.top) * self.height / self.resized_height))
                       for y in (y1, y2))
        if left >= right or top >= bottom:
            return None
        return Box(math.floor(left), math.floor(top), math.ceil(right), math.ceil(bottom))


def _preprocess(cv, np, rgb):
    height, width = rgb.shape[:2]
    new_width = max(1, min(SIDE, int(SIDE / (height / width))))
    new_height = max(1, min(SIDE, int(SIDE * (height / width))))
    left, top = (SIDE - new_width) // 2, (SIDE - new_height) // 2
    bgr = cv.cvtColor(rgb, cv.COLOR_RGB2BGR)
    padded = np.zeros((SIDE, SIDE, 3), dtype=np.uint8)
    padded[top:top + new_height, left:left + new_width] = cv.resize(
        bgr, (new_width, new_height), interpolation=cv.INTER_AREA)
    mean = np.array([103.53, 116.28, 123.675], dtype=np.float32)
    std = np.array([57.375, 57.12, 58.395], dtype=np.float32)
    blob = np.ascontiguousarray(((padded.astype(np.float32) - mean) / std).transpose(2, 0, 1)[None])
    return blob, Letterbox(width, height, new_width, new_height, left, top)


def _session(artifact):
    # This legacy export declares its embedded weights as overridable graph inputs.
    # Only the verified image input is ever fed. Suppress the per-weight ORT warnings.
    session = cpu_session(artifact, log_severity=3)
    outputs = tensor_contract(session.get_outputs())
    if (tensor_contract(session.get_inputs()) != (INPUT,)
            or sorted(outputs) != sorted(OUTPUTS)
            or len(session.get_overridable_initializers()) != 158):
        raise ValueError("incompatible NanoDet graph contract")
    return session


class _Decoder:
    def __init__(self, cv, np):
        self.cv, self.np = cv, np
        self.bins = np.arange(8, dtype=np.float32)
        self.centers = []
        for stride in STRIDES:
            y, x = np.indices((SIDE // stride, SIDE // stride), dtype=np.float32)
            self.centers.append(np.column_stack((x.ravel(), y.ravel())) * stride + (stride - 1) / 2)

    def findings(self, outputs, transform, confidence, nms):
        np = self.np
        if len(outputs) != len(OUTPUTS) or any(
            not isinstance(value, np.ndarray) or value.shape != shape or value.dtype != np.float32
            or not np.isfinite(value).all()
            for value, (_, shape, _) in zip(outputs, OUTPUTS)
        ):
            raise ValueError("incompatible NanoDet output tensors")

        boxes, scores, labels = [], [], []
        for stride, centers, cls, logits in zip(STRIDES, self.centers, outputs[::2], outputs[1::2]):
            cls = cls[0]
            if np.any(cls < 0) or np.any(cls > 1):
                raise ValueError("invalid NanoDet class probabilities")
            best = cls.argmax(axis=1)
            scores_for_level = cls[np.arange(len(best)), best]
            selected = np.flatnonzero(scores_for_level > confidence)
            if len(selected) > 1000:
                selected = selected[np.argsort(-scores_for_level[selected], kind="stable")[:1000]]
            distributions = logits[0, selected].reshape(-1, 4, 8).astype(np.float64)
            weights = np.exp(distributions - distributions.max(axis=-1, keepdims=True))
            distance = (np.sum(weights * self.bins, axis=-1) / weights.sum(axis=-1)) * stride
            points = centers[selected]
            edges = np.column_stack((points - distance[:, :2], points + distance[:, 2:])).clip(0, SIDE)
            boxes.extend(edges.tolist())
            labels.extend(best[selected].tolist())
            scores.extend(scores_for_level[selected].tolist())

        if not boxes:
            return ()
        xywh = [[x1, y1, x2 - x1, y2 - y1] for x1, y1, x2, y2 in boxes]
        kept = self.cv.dnn.NMSBoxes(xywh, scores, confidence, nms)
        findings = []
        for index in kept:
            mapped = transform.box(boxes[index])
            if mapped is not None:
                findings.append(Finding(FindingKind.OBJECT, COCO[labels[index]], scores[index], mapped))
                if len(findings) == MAX_FINDINGS:
                    break
        return tuple(findings)


class _NanoDetAdapter:
    spec = SPEC

    def __init__(self, artifact, timing):
        self._artifact, self._timing = artifact, timing
        self._session = self._decoder = None

    @staticmethod
    def validate_config(config):
        if config.keys() - {"confidence", "nms", "backend"} or config.get("backend", "onnxruntime") != "onnxruntime":
            raise ValueError("unknown NanoDet configuration")
        confidence, nms = config.get("confidence", 0.35), config.get("nms", 0.60)
        if any(type(value) not in (int, float) or not 0.01 <= value <= 0.99 for value in (confidence, nms)):
            raise ValueError("NanoDet thresholds must be between 0.01 and 0.99")
        return {"confidence": confidence, "nms": nms, "backend": "onnxruntime"}

    def initialize(self, config, cancel):
        started = monotonic_ns()
        with self._artifact.open("rb") as model:
            artifact = model.read(ARTIFACT_BYTES + 1)
        if len(artifact) != ARTIFACT_BYTES or sha256(artifact).hexdigest() != ARTIFACT_SHA256:
            raise ValueError("expected the pinned OpenCV Zoo NanoDet FP32 artifact")
        if cancel.is_set():
            return
        import cv2 as cv
        import numpy as np

        self._cv, self._np = cv, np
        self._session = _session(artifact)
        self._decoder = _Decoder(cv, np)
        self._confidence, self._nms = config["confidence"], config["nms"]
        if self._timing is not None:
            self._timing(None, started, monotonic_ns())

    def reset(self, generation):
        """NanoDet keeps no state between frames or source generations."""

    def process(self, frame, cancel):
        if cancel.is_set():
            return ()
        started = monotonic_ns()
        rgb = self._np.frombuffer(frame.data, dtype=self._np.uint8).reshape(
            frame.image.height, frame.image.width, 3)
        blob, transform = _preprocess(self._cv, self._np, rgb)
        preprocessed = monotonic_ns()
        outputs = self._session.run(OUTPUT_NAMES, {INPUT[0]: blob})
        forwarded = monotonic_ns()
        if cancel.is_set():
            return ()
        findings = self._decoder.findings(outputs, transform, self._confidence, self._nms)
        if self._timing is not None:
            self._timing(frame.camera, started, preprocessed, forwarded, monotonic_ns())
        return findings

    def close(self):
        self._session = self._decoder = None


def bind_nanodet(artifact, *, timing=None):
    """Bind the pinned model through a host-selected local path."""
    path = Path(artifact).resolve(strict=False)

    class LocalNanoDet(_NanoDetAdapter):
        def __init__(self):
            super().__init__(path, timing)

    return LocalNanoDet
