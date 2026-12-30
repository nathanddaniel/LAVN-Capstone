"""Opt-in OpenCV Zoo YOLOX-S adapter for the trusted experimental host."""

from dataclasses import dataclass
from hashlib import sha256
import math
from pathlib import Path
from time import monotonic_ns

from .detector_input import DetectorProfile, ImageFormat
from .model_adapter import Box, Finding, FindingKind, MAX_FINDINGS, ModelSpec


ARTIFACT_NAME = "object_detection_yolox_2022nov.onnx"
ARTIFACT_BYTES = 35_858_002
ARTIFACT_SHA256 = "c5c2d13e59ae883e6af3b45daea64af4833a4951c92d116ec270d9ddbe998063"
TENSOR_SIDE = 640
INPUT_NAME, INPUT_SHAPE = "images", (1, 3, TENSOR_SIDE, TENSOR_SIDE)
OUTPUT_NAME, OUTPUT_SHAPE = "output", (1, 8400, 85)
OPENCV, ONNX_RUNTIME = "opencv", "onnxruntime"
STRIDES = (8, 16, 32)
COCO = (
    "person", "bicycle", "car", "motorcycle", "airplane", "bus", "train", "truck", "boat",
    "traffic light", "fire hydrant", "stop sign", "parking meter", "bench", "bird", "cat", "dog",
    "horse", "sheep", "cow", "elephant", "bear", "zebra", "giraffe", "backpack", "umbrella",
    "handbag", "tie", "suitcase", "frisbee", "skis", "snowboard", "sports ball", "kite",
    "baseball bat", "baseball glove", "skateboard", "surfboard", "tennis racket", "bottle",
    "wine glass", "cup", "fork", "knife", "spoon", "bowl", "banana", "apple", "sandwich",
    "orange", "broccoli", "carrot", "hot dog", "pizza", "donut", "cake", "chair", "couch",
    "potted plant", "bed", "dining table", "toilet", "tv", "laptop", "mouse", "remote",
    "keyboard", "cell phone", "microwave", "oven", "toaster", "sink", "refrigerator", "book",
    "clock", "vase", "scissors", "teddy bear", "hair drier", "toothbrush",
)
SPEC = ModelSpec(
    "yolox-s", "2022nov-fp32", "OpenCV Zoo YOLOX-S FP32",
    DetectorProfile(ImageFormat(640, 360, "rgb24"), rate=5),
    frozenset({FindingKind.OBJECT}),
    preprocessing="RGB FP32 NCHW 1x3x640x640, top-left letterbox with 114 padding, no normalization.",
)


@dataclass(frozen=True)
class Letterbox:
    width: int
    height: int
    scale: float

    def box(self, xywh):
        x, y, w, h = xywh
        left, right = (min(self.width, max(0, edge / self.scale)) for edge in (x, x + w))
        top, bottom = (min(self.height, max(0, edge / self.scale)) for edge in (y, y + h))
        if left >= right or top >= bottom:
            return None
        return Box(math.floor(left), math.floor(top), math.ceil(right), math.ceil(bottom))


def _preprocess(cv, np, rgb):
    height, width = rgb.shape[:2]
    scale = min(TENSOR_SIDE / width, TENSOR_SIDE / height)
    resized_width, resized_height = max(1, int(width * scale)), max(1, int(height * scale))
    padded = np.full((TENSOR_SIDE, TENSOR_SIDE, 3), 114, dtype=np.float32)
    padded[:resized_height, :resized_width] = cv.resize(rgb, (resized_width, resized_height),
                                                       interpolation=cv.INTER_LINEAR)
    return np.ascontiguousarray(padded.transpose(2, 0, 1)[None]), Letterbox(width, height, scale)


def _opencv_forward(cv, np, artifact):
    net = cv.dnn.readNetFromONNX(np.frombuffer(artifact, dtype=np.uint8))
    net.setPreferableBackend(cv.dnn.DNN_BACKEND_OPENCV)
    net.setPreferableTarget(cv.dnn.DNN_TARGET_CPU)

    def forward(blob):
        net.setInput(blob)
        return net.forward()

    return forward


def _ort_forward(artifact):
    import onnxruntime as ort

    provider = "CPUExecutionProvider"
    if provider not in ort.get_available_providers():
        raise ValueError("ONNX Runtime CPU execution provider is unavailable")
    options = ort.SessionOptions()
    options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    options.intra_op_num_threads = 2
    options.inter_op_num_threads = 1
    options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    options.add_session_config_entry("session.intra_op.allow_spinning", "0")
    options.add_session_config_entry("session.inter_op.allow_spinning", "0")
    session = ort.InferenceSession(artifact, sess_options=options, providers=[provider], enable_fallback=False)
    if session.get_providers() != [provider]:
        raise ValueError("expected only the ONNX Runtime CPU execution provider")
    for nodes, name, shape in ((session.get_inputs(), INPUT_NAME, INPUT_SHAPE),
                               (session.get_outputs(), OUTPUT_NAME, OUTPUT_SHAPE)):
        if [(node.name, tuple(node.shape), node.type) for node in nodes] != [(name, shape, "tensor(float)")]:
            raise ValueError("incompatible YOLOX graph input or output")
    if session.get_overridable_initializers():
        raise ValueError("unexpected overridable YOLOX graph initializers")

    def forward(blob):
        output, = session.run([OUTPUT_NAME], {INPUT_NAME: blob})
        return output

    return forward


class _Decoder:
    def __init__(self, cv, np):
        self.cv, self.np = cv, np
        grids, strides = [], []
        for stride in STRIDES:
            rows, columns = np.indices((TENSOR_SIDE // stride, TENSOR_SIDE // stride), dtype=np.float32)
            grids.append(np.column_stack((columns.ravel(), rows.ravel())))
            strides.append(np.full((rows.size, 1), stride, dtype=np.float32))
        self.grid, self.strides = np.concatenate(grids), np.concatenate(strides)

    def findings(self, output, transform, confidence, nms, allowed):
        np = self.np
        if (not isinstance(output, np.ndarray) or output.dtype != np.float32
                or output.shape != OUTPUT_SHAPE
                or not np.isfinite(output).all()):
            raise ValueError("incompatible YOLOX output tensor")
        rows = output[0]
        if (np.any(rows[:, 4:] < 0) or np.any(rows[:, 4:] > 1)
                or np.any(np.abs(rows[:, :2]) > 1e6) or np.any(np.abs(rows[:, 2:4]) > 40)):
            raise ValueError("invalid YOLOX box or probability fields")
        class_ids = rows[:, 5:].argmax(axis=1)
        scores = rows[:, 4] * rows[np.arange(len(rows)), 5 + class_ids]
        candidates = np.flatnonzero(scores > confidence)
        if allowed:
            candidates = candidates[np.isin(class_ids[candidates], tuple(allowed))]
        centers = (rows[candidates, :2] + self.grid[candidates]) * self.strides[candidates]
        sizes = np.exp(rows[candidates, 2:4]) * self.strides[candidates]
        boxes = np.column_stack((centers - sizes / 2, sizes)).tolist()
        mapped = [transform.box(box) for box in boxes]
        by_class = {}
        for position, row in enumerate(candidates):
            if mapped[position] is not None:
                by_class.setdefault(int(class_ids[row]), []).append(position)
        kept = []
        for label, positions in by_class.items():
            scores_for_class = [float(scores[candidates[pos]]) for pos in positions]
            selected = self.cv.dnn.NMSBoxes([boxes[pos] for pos in positions],
                                            scores_for_class, confidence, nms)
            for index in selected:
                pos = positions[index]
                kept.append((scores_for_class[index], int(candidates[pos]), label, mapped[pos]))
        kept.sort(key=lambda item: (-item[0], item[1]))
        return tuple(Finding(FindingKind.OBJECT, COCO[label], score, box)
                     for score, _, label, box in kept[:MAX_FINDINGS])


class _YoloxAdapter:
    spec = SPEC

    def __init__(self, artifact, timing):
        self._artifact, self._timing = artifact, timing
        self._forward = self._decoder = None

    @staticmethod
    def validate_config(config):
        if config.keys() - {"confidence", "nms", "classes", "backend"}:
            raise ValueError("unknown YOLOX configuration")
        confidence, nms = config.get("confidence", 0.35), config.get("nms", 0.5)
        if any(type(value) not in (int, float) or not 0.01 <= value <= 0.99
               for value in (confidence, nms)):
            raise ValueError("YOLOX thresholds must be between 0.01 and 0.99")
        classes = config.get("classes", "*")
        if type(classes) is not str:
            raise ValueError("expected comma-separated COCO class names")
        labels = classes.split(",")
        if classes != "*" and (len(set(labels)) != len(labels) or set(labels) - set(COCO)):
            raise ValueError("unknown or duplicate COCO class")
        backend = config.get("backend", OPENCV)
        if backend not in (OPENCV, ONNX_RUNTIME):
            raise ValueError("unknown YOLOX CPU backend")
        return {"confidence": confidence, "nms": nms, "classes": classes, "backend": backend}

    def initialize(self, config, cancel):
        started = monotonic_ns()
        with self._artifact.open("rb") as model:
            artifact = model.read(ARTIFACT_BYTES + 1)
        if len(artifact) != ARTIFACT_BYTES or sha256(artifact).hexdigest() != ARTIFACT_SHA256:
            raise ValueError("expected the pinned OpenCV Zoo YOLOX-S FP32 artifact")
        if cancel.is_set():
            return
        import cv2 as cv
        import numpy as np

        if not 1 <= cv.getNumThreads() <= 4:
            raise ValueError("configure one to four OpenCV threads before starting model hosts")
        self._cv, self._np = cv, np
        self._forward = (_ort_forward(artifact) if config["backend"] == ONNX_RUNTIME
                         else _opencv_forward(cv, np, artifact))
        self._decoder = _Decoder(cv, np)
        self._confidence, self._nms = config["confidence"], config["nms"]
        self._allowed = (frozenset() if config["classes"] == "*"
                         else frozenset(COCO.index(label) for label in config["classes"].split(",")))
        if self._timing is not None:
            self._timing(None, started, monotonic_ns())

    def reset(self, generation):
        """There is no state carried between frames or source generations."""

    def process(self, frame, cancel):
        if cancel.is_set():
            return ()
        started = monotonic_ns()
        rgb = self._np.frombuffer(frame.data, dtype=self._np.uint8).reshape(
            frame.image.height, frame.image.width, 3)
        blob, transform = _preprocess(self._cv, self._np, rgb)
        preprocessed = monotonic_ns()
        output = self._forward(blob)
        forwarded = monotonic_ns()
        if cancel.is_set():
            return ()
        findings = self._decoder.findings(output, transform, self._confidence, self._nms, self._allowed)
        if self._timing is not None:
            self._timing(frame.camera, started, preprocessed, forwarded, monotonic_ns())
        return findings

    def close(self):
        self._forward = self._decoder = None


def bind_yolox(artifact, *, timing=None):
    """Bind a host-selected local file and optional trusted timing sink to a registry class."""
    path = Path(artifact).resolve(strict=False)

    class LocalYolox(_YoloxAdapter):
        def __init__(self):
            super().__init__(path, timing)

    return LocalYolox
