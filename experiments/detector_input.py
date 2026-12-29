"""Disposable detector input for the NET-2 Windows feasibility experiment."""

from collections import Counter
from dataclasses import dataclass, replace
from enum import Enum
from fractions import Fraction
from itertools import count
import math
import re
import subprocess
from threading import Condition, Event, Lock, Thread
from time import monotonic, monotonic_ns
from urllib.parse import urlsplit


PIXEL_FORMAT = "gray8"
MAX_IMAGE_PIXELS = 640 * 360
MAX_IMAGE_BYTES = MAX_IMAGE_PIXELS * 3
_LAYOUTS = {"gray8": (1, "Y", "gray"), "rgb24": (3, "RGB", "rgb24")}
_GENERATIONS = count(1)
_GENERATION_LOCK = Lock()
CAMERA_ID = re.compile(r"[A-Za-z0-9_-]+", re.ASCII)
DECODE_LINE = re.compile(rb"showinfo[^\]]*\]\s+n:\s*\d+\s+pts:")


@dataclass(frozen=True)
class ImageFormat:
    width: int
    height: int
    pixel_format: str = PIXEL_FORMAT

    def __post_init__(self):
        if (type(self.width) is not int or type(self.height) is not int
                or not 1 <= self.width <= 640 or not 1 <= self.height <= 640
                or self.width * self.height > MAX_IMAGE_PIXELS
                or not isinstance(self.pixel_format, str) or self.pixel_format not in _LAYOUTS):
            raise ValueError("unsupported experimental image format")

    @property
    def channels(self):
        return _LAYOUTS[self.pixel_format][0]

    @property
    def channel_order(self):
        return _LAYOUTS[self.pixel_format][1]

    @property
    def row_bytes(self):
        return self.width * self.channels

    @property
    def size(self):
        return self.row_bytes * self.height


@dataclass(frozen=True)
class DetectorProfile:
    """Bounded packed image and pacing configuration for one reader lifetime."""

    image: ImageFormat = ImageFormat(320, 180)
    rate: float = 5
    max_frame_bytes: int = MAX_IMAGE_BYTES
    freshness_s: float | None = None
    stall_s: float | None = None
    startup_s: float = 9

    def __post_init__(self):
        if (not isinstance(self.image, ImageFormat)
                or type(self.max_frame_bytes) is not int
                or not self.image.size <= self.max_frame_bytes <= MAX_IMAGE_BYTES
                or type(self.rate) not in (int, float) or not 1 <= self.rate <= 20):
            raise ValueError("unsupported detector profile")
        freshness = max(0.8, 2.5 / self.rate) if self.freshness_s is None else self.freshness_s
        stall = max(1.5, 4 / self.rate) if self.stall_s is None else self.stall_s
        if (type(freshness) not in (int, float) or not 1.5 / self.rate <= freshness <= 5
                or type(stall) not in (int, float) or not freshness < stall <= 8
                or type(self.startup_s) not in (int, float) or not stall <= self.startup_s <= 15):
            raise ValueError("detector deadlines do not fit the sample period")
        object.__setattr__(self, "freshness_s", freshness)
        object.__setattr__(self, "stall_s", stall)

    @property
    def period_s(self):
        return 1 / self.rate

    @property
    def host_gap_ns(self):
        # Media time drives selection. This shorter guard limits wall-time
        # catch-up bursts while allowing ordinary transport and clock jitter.
        return round(0.6 * self.period_s * 1e9)


@dataclass(frozen=True)
class DetectorFrame:
    camera: str
    generation: int
    sequence: int
    image: ImageFormat
    data: bytes
    observed_ns: int
    source_pts: int | None = None
    source_time_base: Fraction | None = None

    def __post_init__(self):
        if (not isinstance(self.camera, str) or not CAMERA_ID.fullmatch(self.camera)
                or type(self.generation) is not int or self.generation < 1
                or type(self.sequence) is not int or self.sequence < 0
                or type(self.observed_ns) is not int or self.observed_ns < 0
                or not isinstance(self.image, ImageFormat)
                or type(self.data) is not bytes or len(self.data) != self.image.size):
            raise ValueError("invalid detector frame")
        if self.source_pts is None and self.source_time_base is None:
            return
        if (type(self.source_pts) is not int or not isinstance(self.source_time_base, Fraction)
                or self.source_time_base <= 0):
            raise ValueError("invalid source presentation evidence")

    @property
    def capture_utc(self):
        return None


class InputState(Enum):
    UNAVAILABLE = "unavailable"
    STARTING = "starting"
    CURRENT = "current"
    STALE = "stale"
    CLOSED = "closed"
    CANCELLED = "cancelled"


@dataclass(frozen=True)
class Delivery:
    state: InputState
    frame: DetectorFrame | None = None


class LatestFrame:
    """One owned pending frame. Consumers release the lock before doing work."""

    def __init__(self, camera, image, *, stale_s=None, clock=monotonic_ns):
        if not isinstance(camera, str) or not CAMERA_ID.fullmatch(camera):
            raise ValueError("invalid slot configuration")
        profile = image if isinstance(image, DetectorProfile) else DetectorProfile(image=image)
        if stale_s is not None:
            profile = replace(profile, freshness_s=stale_s)
        self.camera = camera
        self.profile = profile
        self.image = profile.image
        self.stale_ns = round(profile.freshness_s * 1e9)
        self.clock = clock
        self._changed = Condition()
        self._generation = 0
        self._state = InputState.UNAVAILABLE
        self._pending = None
        self._sequence = -1
        self._seen_ns = None
        self._counts = Counter()

    def begin(self):
        with self._changed:
            if self._state is InputState.CLOSED:
                raise RuntimeError("detector slot is closed")
            self._discard()
            with _GENERATION_LOCK:
                self._generation = next(_GENERATIONS)
            self._state = InputState.STARTING
            self._sequence = -1
            self._seen_ns = None
            self._changed.notify_all()
            return self._generation

    def _discard(self):
        if self._pending is not None:
            self._pending = None
            self._counts["invalidated"] += 1

    def invalidate(self, generation):
        with self._changed:
            if generation == self._generation and self._state is not InputState.CLOSED:
                self._discard()
                self._state = InputState.UNAVAILABLE
                self._changed.notify_all()

    def offer(self, frame):
        with self._changed:
            now = self.clock()
            if (not isinstance(frame, DetectorFrame) or frame.camera != self.camera
                    or frame.image != self.image or frame.generation != self._generation
                    or self._state in (InputState.CLOSED, InputState.UNAVAILABLE)
                    or frame.sequence <= self._sequence or not 0 <= now - frame.observed_ns < self.stale_ns
                    or (self._seen_ns is not None and frame.observed_ns < self._seen_ns)):
                self._counts["rejected"] += 1
                return False
            self._expire(now)
            self._counts["admitted"] += 1
            if self._pending is not None:
                self._counts["replaced"] += 1
            self._pending = frame
            self._sequence = frame.sequence
            self._seen_ns = frame.observed_ns
            self._state = InputState.CURRENT
            self._changed.notify_all()
            return True

    def _expire(self, now):
        if self._state is InputState.CURRENT and now - self._seen_ns >= self.stale_ns:
            self._state = InputState.STALE
            self._discard()

    def snapshot(self):
        with self._changed:
            self._expire(self.clock())
            return self._state, self._generation, int(self._pending is not None), dict(self._counts)

    def take(self, timeout=0, *, cancel=None):
        deadline = monotonic() + timeout
        with self._changed:
            while True:
                if cancel is not None and cancel.is_set():
                    return Delivery(InputState.CANCELLED)
                self._expire(self.clock())
                if self._pending is not None:
                    frame, self._pending = self._pending, None
                    self._counts["consumed"] += 1
                    return Delivery(InputState.CURRENT, frame)
                left = deadline - monotonic()
                if left <= 0 or self._state is InputState.CLOSED:
                    return Delivery(self._state)
                self._changed.wait(min(left, 0.05))

    def close(self):
        with self._changed:
            self._discard()
            self._state = InputState.CLOSED
            self._changed.notify_all()


class IncompleteFrame(ValueError):
    """The pipe ended inside an image."""


def read_frame(pipe, image):
    buffer = bytearray(image.size)
    view = memoryview(buffer)
    filled = 0
    while filled < len(view):
        size = pipe.readinto(view[filled:])
        if size is None or not 0 <= size <= len(view) - filled:
            raise ValueError("invalid pipe read size")
        if not size:
            if filled:
                raise IncompleteFrame("partial detector frame at EOF")
            return None
        filled += size
    return bytes(buffer)


def sample_args(image, *, decoded_telemetry=False):
    # Select one existing source frame at a time using presentation timestamps.
    # Passthrough prohibits output-rate duplication after the selection filter.
    profile = image if isinstance(image, DetectorProfile) else DetectorProfile(image=image)
    image = profile.image
    interval = profile.period_s - 0.001
    filters = [
        rf"select=not(isnan(t))*(isnan(prev_selected_t)+gte(t-prev_selected_t\,{interval:.9f}))",
        f"scale={image.width}:{image.height}:flags=area",
        f"format={_LAYOUTS[image.pixel_format][2]}",
    ]
    if decoded_telemetry:
        filters.insert(0, "showinfo=checksum=0")
    return ["-map", "0:v:0", "-an", "-filter_threads", "1", "-vf", ",".join(filters),
            "-fps_mode", "passthrough", "-c:v", "rawvideo", "-threads:v", "1", "-f", "rawvideo", "pipe:1"]


class DetectorReader:
    """One decoder per authorized disposable source and a finite retry budget.

    Synchronous hooks are for bounded fixture evidence only. A future model
    consumes from the slot on its own worker.
    """

    def __init__(self, ffmpeg, url, slot, *, verify=None, on_admit=None, attempts=8):
        parsed = urlsplit(url)
        if (parsed.scheme != "rtsp" or parsed.hostname != "127.0.0.1" or not parsed.port
                or not parsed.username or not parsed.password or parsed.path != f"/{slot.camera}"
                or parsed.query or parsed.fragment):
            raise ValueError("detector experiment requires an authorized loopback path")
        if type(attempts) is not int or not 1 <= attempts <= 10:
            raise ValueError("detector reader deadline or retry budget outside fixture limits")
        self.slot, self.verify, self.on_admit = slot, verify, on_admit
        self.profile, self.attempts = slot.profile, attempts
        socket_timeout = math.ceil(max(2, self.profile.stall_s + 0.5) * 1e6)
        self._command = [
            ffmpeg, "-nostdin", "-nostats", "-hide_banner", "-v", "info", "-rtsp_transport", "tcp",
            "-timeout", str(socket_timeout), "-analyzeduration", "500000", "-probesize", "131072",
            "-threads:v", "2", "-i", url, *sample_args(self.profile, decoded_telemetry=True),
        ]
        self._stop = Event()
        self._lock = Lock()
        self._process = None
        self._counts = Counter()
        self._last_sample = None
        self._error = None
        self._thread = Thread(target=self._run, daemon=True)

    def start(self):
        self._thread.start()

    def close(self):
        self._stop.set()
        self.slot.close()
        self._thread.join(6)
        if self._thread.is_alive() or self._error:
            raise RuntimeError("experimental detector cleanup failed")

    def snapshot(self):
        with self._lock:
            return self._process.pid if self._process is not None else None, dict(self._counts)

    def interrupt_decoder(self):
        """Inject an abrupt decoder stop without touching the recorder or relay."""
        with self._lock:
            if self._process is not None and self._process.poll() is None:
                self._process.kill()
                return True
        return False

    def _diagnostics(self, pipe):
        # FFmpeg reports decoded frames before selection. Discard all log text.
        with pipe:
            while line := pipe.readline(2049):
                if DECODE_LINE.search(line):
                    with self._lock:
                        self._counts["decoded_reported"] += 1

    def _images(self, pipe, generation):
        admitted_at = None
        with pipe:
            try:
                for sequence in range(2**31):
                    data = read_frame(pipe, self.slot.image)
                    if data is None or self._stop.is_set():
                        return
                    now = monotonic_ns()
                    with self._lock:
                        self._last_sample = monotonic()
                        self._counts["selected"] += 1
                    # Bound local delivery during probe catch-up or delayed input bursts.
                    if admitted_at is not None and now - admitted_at < self.profile.host_gap_ns:
                        with self._lock:
                            self._counts["paced_out"] += 1
                        continue
                    frame = DetectorFrame(self.slot.camera, generation, sequence, self.slot.image, data, now)
                    try:
                        verified = self.verify is None or self.verify(frame)
                    except ValueError:
                        verified = False
                    if not verified:
                        with self._lock:
                            self._counts["invalid_evidence"] += 1
                        continue
                    if self.slot.offer(frame):
                        admitted_at = now
                        if self.on_admit:
                            self.on_admit(frame)
            except (OSError, ValueError):
                with self._lock:
                    self._counts["read_failure"] += 1
            finally:
                self.slot.invalidate(generation)

    def _run(self):
        try:
            for attempt in range(self.attempts):
                if self._stop.is_set():
                    break
                try:
                    generation = self.slot.begin()
                except RuntimeError:
                    if self._stop.is_set():
                        break
                    raise
                try:
                    self._attempt(generation)
                finally:
                    self.slot.invalidate(generation)
                if self._stop.wait(min(0.35 * 2**attempt, 1.4)):
                    break
        except (OSError, RuntimeError, subprocess.TimeoutExpired):
            self._error = True

    def _attempt(self, generation):
        try:
            process = subprocess.Popen(self._command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                       stdin=subprocess.DEVNULL)
        except OSError:
            with self._lock:
                self._counts["launch_failure"] += 1
            return
        with self._lock:
            self._process = process
            self._counts["launches"] += 1
            self._last_sample = None
        images = Thread(target=self._images, args=(process.stdout, generation), daemon=True)
        diagnostics = Thread(target=self._diagnostics, args=(process.stderr,), daemon=True)
        started = monotonic()
        threads = []
        try:
            for thread in (images, diagnostics):
                thread.start()
                threads.append(thread)
            while not self._stop.wait(0.05):
                with self._lock:
                    last = self._last_sample
                deadline = started + self.profile.startup_s if last is None else last + self.profile.stall_s
                if not images.is_alive() or process.poll() is not None or monotonic() >= deadline:
                    break
        finally:
            self.slot.invalidate(generation)
            try:
                if process.poll() is None:
                    process.kill()
            finally:
                process.wait(timeout=2)
                for thread, pipe in ((images, process.stdout), (diagnostics, process.stderr)):
                    if thread in threads:
                        thread.join(1)
                        if thread.is_alive():
                            raise RuntimeError("experimental detector pipe did not stop")
                    else:
                        pipe.close()
                with self._lock:
                    self._process = None
