"""Trusted, in-process model-adapter feasibility harness. No inference runtime."""

from collections import Counter, deque
from collections.abc import Mapping
from dataclasses import dataclass, replace
from enum import Enum
from fractions import Fraction
import math
import re
from threading import Event, Lock, Thread
from time import monotonic_ns
from types import MappingProxyType
from typing import Protocol
from uuid import uuid4

from .detector_input import DetectorFrame, DetectorProfile, ImageFormat, InputState, LatestFrame


MAX_ACTIVE = 2
MAX_FINDINGS = 16
MAX_LABEL_BYTES = 64
MAX_MEASUREMENTS = 1024
MODEL_KEY = re.compile(r"[a-z0-9][a-z0-9._-]{0,47}", re.ASCII)
ARTIFACT_DIGEST = re.compile(r"[a-f0-9]{64}", re.ASCII)
RESULT_AGE_S = 0.8


class FindingKind(Enum):
    OBJECT = "object"
    LABEL = "label"


@dataclass(frozen=True)
class Box:
    """Half-open integer pixel edges in the delivered detector image."""

    left: int
    top: int
    right: int
    bottom: int


@dataclass(frozen=True)
class Finding:
    kind: FindingKind
    label: str
    confidence: float | None = None
    box: Box | None = None


@dataclass(frozen=True)
class ModelSpec:
    identifier: str
    version: str
    name: str
    profile: DetectorProfile
    outputs: frozenset[FindingKind]
    temporal_state: bool = False
    preprocessing: str = "Delivered packed pixels. No internal tensor in this fixture."
    rate_overrides: frozenset[int] = frozenset()
    artifact_sha256: str | None = None

    def __post_init__(self):
        if (not isinstance(self.identifier, str) or not MODEL_KEY.fullmatch(self.identifier)
                or not isinstance(self.version, str) or not MODEL_KEY.fullmatch(self.version)
                or not isinstance(self.name, str) or not 0 < len(self.name) <= 96
                or not self.name.isprintable() or not isinstance(self.profile, DetectorProfile)
                or type(self.outputs) is not frozenset or not self.outputs
                or not self.outputs <= frozenset(FindingKind) or type(self.temporal_state) is not bool
                or not isinstance(self.preprocessing, str) or not 0 < len(self.preprocessing) <= 256
                or not self.preprocessing.isprintable()
                or type(self.rate_overrides) is not frozenset
                or any(type(rate) is not int or not 1 <= rate <= 20 for rate in self.rate_overrides)
                or (self.artifact_sha256 is not None and (type(self.artifact_sha256) is not str
                    or not ARTIFACT_DIGEST.fullmatch(self.artifact_sha256)))):
            raise ValueError("invalid experimental model specification")


class ModelAdapter(Protocol):
    """One instance per activation and camera, called only by its worker."""

    spec: ModelSpec

    @staticmethod
    def validate_config(config: Mapping) -> Mapping: ...

    def initialize(self, config: Mapping, cancel: Event) -> None: ...

    def reset(self, generation: int) -> None: ...

    def process(self, frame: DetectorFrame, cancel: Event) -> tuple[Finding, ...]: ...

    def close(self) -> None: ...


class HostState(Enum):
    INACTIVE = "inactive"
    INITIALIZING = "initializing"
    READY = "ready"
    FAILED = "failed"
    STOPPING = "stopping"
    STOPPED = "stopped"


class ResultFailure(Enum):
    INFERENCE = "inference_failed"
    INVALID_OUTPUT = "invalid_output"


@dataclass(frozen=True)
class ModelResult:
    camera: str
    model_id: str
    model_version: str
    activation_id: str
    reader_generation: int
    frame_sequence: int
    image: ImageFormat
    frame_observed_ns: int
    inference_started_ns: int
    inference_completed_ns: int
    source_pts: int | None
    source_time_base: Fraction | None
    findings: tuple[Finding, ...]
    failure: ResultFailure | None = None

    @property
    def experimental(self):
        return True

    @property
    def capture_utc(self):
        return None


@dataclass(frozen=True)
class Measurement:
    started_ns: int
    completed_ns: int
    observed_ns: int
    disposition: str


def validate_findings(output, image, *, allowed):
    if type(output) is not tuple or len(output) > MAX_FINDINGS:
        raise ValueError("invalid findings collection")
    for finding in output:
        if (type(finding) is not Finding or type(finding.kind) is not FindingKind
                or finding.kind not in allowed or type(finding.label) is not str
                or not 0 < len(finding.label) <= MAX_LABEL_BYTES or not finding.label.isprintable()
                or len(finding.label.encode("utf-8")) > MAX_LABEL_BYTES):
            raise ValueError("invalid finding")
        confidence = finding.confidence
        if confidence is not None and (type(confidence) not in (int, float) or not 0 <= confidence <= 1):
            raise ValueError("invalid confidence")
        box = finding.box
        if box is not None and (finding.kind is not FindingKind.OBJECT or type(box) is not Box
                                or any(type(edge) is not int for edge in
                                       (box.left, box.top, box.right, box.bottom))
                                or not 0 <= box.left < box.right <= image.width
                                or not 0 <= box.top < box.bottom <= image.height):
            raise ValueError("invalid delivered-image box")
    return output


@dataclass(frozen=True)
class SelectedModel:
    spec: ModelSpec
    config: Mapping
    profile: DetectorProfile
    is_default: bool
    requested_rate: float | None

    @property
    def backend(self):
        return self.config.get("backend")


class TrustedRegistry:
    """Register host-owned classes explicitly. Configuration is bounded scalar data."""

    def __init__(self, factories: tuple[type[ModelAdapter], ...], *, default: str):
        self._factories = {}
        for factory in factories:
            if not isinstance(factory.spec, ModelSpec) or factory.spec.identifier in self._factories:
                raise ValueError("invalid or duplicate experimental adapter")
            self._factories[factory.spec.identifier] = factory
        if default not in self._factories:
            raise ValueError("default adapter is not registered")
        self._default = default
        self._lock = Lock()
        self._active = {}
        self._instances = {}

    @staticmethod
    def _configuration(config):
        if type(config) not in (dict, MappingProxyType) or len(config) > 16:
            raise ValueError("invalid experimental adapter configuration")
        for key, value in config.items():
            if (type(key) is not str or not MODEL_KEY.fullmatch(key)
                    or type(value) not in (str, int, float, bool, type(None))
                    or (type(value) is str and (len(value) > 128 or not value.isprintable()))
                    or (type(value) is int and abs(value) > 2**53)
                    or (type(value) is float and not math.isfinite(value))):
                raise ValueError("invalid configuration field")
        return MappingProxyType(dict(config))

    def select(self, identifier=None, config=None, *, rate=None):
        is_default = identifier is None
        identifier = self._default if is_default else identifier
        if type(identifier) is not str or identifier not in self._factories:
            raise ValueError("unknown trusted model")
        factory = self._factories[identifier]
        values = self._configuration({} if config is None else config)
        spec = factory.spec
        profile = spec.profile
        if rate is not None:
            if (type(rate) not in (int, float) or not spec.rate_overrides
                    or rate not in spec.rate_overrides | {profile.rate}):
                raise ValueError("sampling rate is not supported by the selected model")
            if rate != profile.rate:
                profile = replace(profile, rate=rate, freshness_s=None, stall_s=None)
        return SelectedModel(spec, self._configuration(factory.validate_config(values)),
                             profile, is_default, rate)

    def host(self, slot, identifier=None, config=None, *, rate=None, result_age_s=RESULT_AGE_S):
        selection = self.select(identifier, config, rate=rate)
        profile = selection.profile
        if (not isinstance(slot, LatestFrame) or slot.image != profile.image or slot.profile.rate != profile.rate
                or (selection.spec.rate_overrides and slot.profile != profile)):
            raise ValueError("detector slot does not match negotiated profile")
        if type(result_age_s) not in (float, int) or not 0 < result_age_s <= 5:
            raise ValueError("invalid model result freshness")
        if selection.spec.rate_overrides and result_age_s != RESULT_AGE_S:
            raise ValueError("negotiated models require the 800 ms result limit")
        return ModelHost(self, selection, slot, result_age_s)

    def _reserve(self, host):
        with self._lock:
            if len(self._active) >= MAX_ACTIVE or host.camera in self._active:
                raise RuntimeError("experimental model worker capacity reached")
            self._active[host.camera] = host

    def _instance(self, host):
        adapter = self._factories[host.selection.spec.identifier]()
        with self._lock:
            if id(adapter) in self._instances:
                raise RuntimeError("adapter instance is already active on another camera")
            self._instances[id(adapter)] = host
        return adapter

    def _release(self, host, adapter):
        with self._lock:
            if adapter is not None:
                del self._instances[id(adapter)]
            del self._active[host.camera]


class ModelHost:
    """A single activation with one worker, one in-flight frame and one pending result."""

    def __init__(self, registry, selection, slot, result_age_s):
        self._registry = registry
        self.selection = selection
        self._slot = slot
        self.camera = slot.camera
        self.activation_id = uuid4().hex
        self._age_ns = round(result_age_s * 1e9)
        self._cancel = Event()
        self._lock = Lock()
        self._state = HostState.INACTIVE
        self._latest = None
        self._counts = Counter()
        self._measurements = deque(maxlen=MAX_MEASUREMENTS)
        self._thread = Thread(target=self._run, daemon=True)
        self._started = False

    @property
    def state(self):
        with self._lock:
            return self._state

    def start(self):
        with self._lock:
            if self._state is not HostState.INACTIVE:
                raise RuntimeError("model activation cannot be started")
            self._registry._reserve(self)
            self._state = HostState.INITIALIZING
            try:
                self._thread.start()
            except RuntimeError:
                self._state = HostState.FAILED
                self._counts["initialization_failed"] += 1
                self._registry._release(self, None)
                raise
            self._started = True

    def close(self, timeout=2):
        if type(timeout) not in (int, float) or not 0 <= timeout <= 5:
            raise ValueError("invalid cooperative shutdown wait")
        with self._lock:
            self._cancel.set()
            self._latest = None
            if not self._started:
                self._state = HostState.STOPPED
                return True
            if self._state is not HostState.STOPPED:
                self._state = HostState.STOPPING
        self._thread.join(timeout)
        with self._lock:
            if self._thread.is_alive():
                return False
            if self._counts["cleanup_failed"]:
                self._state = HostState.FAILED
                return False
            self._state = HostState.STOPPED
            return True

    def telemetry(self):
        with self._lock:
            return dict(self._counts), tuple(self._measurements), int(self._latest is not None)

    def _current(self, generation, observed, now):
        state, active_generation, _, _ = self._slot.snapshot()
        return (state is InputState.CURRENT and generation == active_generation
                and 0 <= now - observed < self._age_ns)

    def take_result(self):
        """Consume one result with a fresh source and result-age check at retrieval."""
        with self._lock:
            result, self._latest = self._latest, None
            if result is None:
                return None
            if (self._cancel.is_set() or result.activation_id != self.activation_id
                    or not self._current(result.reader_generation, result.frame_observed_ns, monotonic_ns())):
                self._counts["discarded_before_retrieval"] += 1
                return None
            self._counts["retrieved"] += 1
            return result

    def _fault(self, reason):
        with self._lock:
            self._counts[reason] += 1
            if self._state is not HostState.STOPPING:
                self._state = HostState.FAILED

    def _run(self):
        adapter = None
        try:
            try:
                if self._cancel.is_set():
                    return
                adapter = self._registry._instance(self)
                adapter.initialize(self.selection.config, self._cancel)
            except Exception:
                self._fault("initialization_failed")
                return
            with self._lock:
                if self._cancel.is_set():
                    return
                self._state = HostState.READY
            generation = None
            while not self._cancel.is_set():
                delivery = self._slot.take(0.1, cancel=self._cancel)
                if delivery.state in (InputState.CLOSED, InputState.CANCELLED):
                    break
                frame = delivery.frame
                if frame is None:
                    continue
                with self._lock:
                    self._counts["consumed"] += 1
                    usable = (not self._cancel.is_set() and frame.camera == self.camera
                              and frame.image == self.selection.spec.profile.image
                              and self._current(frame.generation, frame.observed_ns, monotonic_ns()))
                    if not usable:
                        self._counts["discarded_before_inference"] += 1
                if not usable:
                    continue
                if frame.generation != generation:
                    try:
                        adapter.reset(frame.generation)
                    except Exception:
                        self._fault("reset_failed")
                        break
                    generation = frame.generation
                    with self._lock:
                        self._counts["resets"] += 1
                if not self._infer(adapter, frame):
                    break
        finally:
            try:
                if adapter is not None:
                    adapter.close()
            except Exception:
                self._fault("cleanup_failed")
            else:
                self._registry._release(self, adapter)
            finally:
                with self._lock:
                    if self._counts["cleanup_failed"]:
                        self._state = HostState.FAILED
                        self._latest = None
                    elif self._state is not HostState.FAILED:
                        self._state = HostState.STOPPED
                        self._latest = None

    def _infer(self, adapter, frame):
        with self._lock:
            if self._cancel.is_set() or not self._current(frame.generation, frame.observed_ns, monotonic_ns()):
                self._counts["discarded_before_inference"] += 1
                return not self._cancel.is_set()
        failure = None
        findings = ()
        started = monotonic_ns()
        try:
            output = adapter.process(frame, self._cancel)
        except Exception:
            completed = monotonic_ns()
            failure = ResultFailure.INFERENCE
        else:
            completed = monotonic_ns()
            try:
                findings = validate_findings(output, frame.image, allowed=self.selection.spec.outputs)
            except ValueError:
                failure = ResultFailure.INVALID_OUTPUT
        spec = self.selection.spec
        with self._lock:
            self._counts["completed"] += 1
            if failure is not None:
                self._counts[failure.value] += 1
            if (self._cancel.is_set()
                    or not self._current(frame.generation, frame.observed_ns, monotonic_ns())):
                disposition = "discarded_after_inference"
                self._counts[disposition] += 1
            else:
                disposition = failure.value if failure else "success"
                if self._latest is not None:
                    self._counts["replaced_results"] += 1
                self._latest = ModelResult(
                    self.camera, spec.identifier, spec.version, self.activation_id,
                    frame.generation, frame.sequence, frame.image, frame.observed_ns, started, completed,
                    frame.source_pts, frame.source_time_base, findings, failure,
                )
                if failure is None:
                    self._counts["success"] += 1
            self._measurements.append(Measurement(started, completed, frame.observed_ns, disposition))
            if failure is ResultFailure.INFERENCE and not self._cancel.is_set():
                self._state = HostState.FAILED
        return failure is not ResultFailure.INFERENCE and not self._cancel.is_set()


def _integer_options(config, rules):
    if set(config) - set(rules):
        raise ValueError("unknown fixture option")
    result = {}
    for key, (default, minimum, maximum) in rules.items():
        value = config.get(key, default)
        if type(value) is not int or not minimum <= value <= maximum:
            raise ValueError("fixture option outside its integer range")
        result[key] = value
    return result


class SyntheticObject:
    spec = ModelSpec("fixture-object", "1", "Synthetic object fixture",
                     DetectorProfile(ImageFormat(320, 180, "rgb24"), rate=10),
                     frozenset({FindingKind.OBJECT}))

    @staticmethod
    def validate_config(config):
        return _integer_options(config, {"score_percent": (80, 0, 100), "delay_ms": (0, 0, 1000)})

    def initialize(self, config, cancel):
        self._config = config

    def reset(self, generation):
        pass

    def process(self, frame, cancel):
        if cancel.wait(self._config["delay_ms"] / 1000):
            return ()
        width, height = frame.image.width, frame.image.height
        return (Finding(FindingKind.OBJECT, "fixture-object", self._config["score_percent"] / 100,
                        Box(width // 4, height // 4, width * 3 // 4, height * 3 // 4)),)

    def close(self):
        self._config = None


class SyntheticLabel:
    spec = ModelSpec("fixture-label", "1", "Synthetic stateful label fixture",
                     DetectorProfile(rate=2), frozenset({FindingKind.LABEL}), temporal_state=True)

    @staticmethod
    def validate_config(config):
        return _integer_options(config, {"warm_frames": (2, 1, 8), "fail_on_call": (0, 0, 4096)})

    def initialize(self, config, cancel):
        self._config = config
        self._calls = 0

    def reset(self, generation):
        self._warm = 0

    def process(self, frame, cancel):
        fail_on = self._config["fail_on_call"]
        self._calls = min(self._calls + 1, 4096)
        if fail_on and self._calls == fail_on:
            raise RuntimeError("controlled fixture fault")
        self._warm = min(self._warm + 1, self._config["warm_frames"])
        if self._warm < self._config["warm_frames"]:
            return ()
        return (Finding(FindingKind.LABEL, "fixture-label"),)

    def close(self):
        self._config = None


def fixture_registry():
    return TrustedRegistry((SyntheticObject, SyntheticLabel), default=SyntheticObject.spec.identifier)
