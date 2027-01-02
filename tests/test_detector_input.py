"""DI-1 through DI-10. Generated media and disposable authorized loopback only."""

from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from dataclasses import dataclass
from io import BytesIO
import json
import os
from pathlib import Path
from secrets import token_urlsafe
import socket
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread
from time import monotonic, monotonic_ns, sleep
import unittest
from unittest.mock import patch

import test_capture_timing as timing
import test_recording_faults as faults
import test_recording_http as historical
from camera_config import Camera
import ingest_cameras as ingest
from live_recording_index import LiveRecordingIndex
import recording
from recording_catalog import RecordingCatalog
from recording_http import DevelopmentGrant
from recording_index import RecordingIndex
from recording_metadata import Confidence

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from experiments.authorized_live.relay import relay_config
from experiments.detector_input import (
    DetectorFrame, DetectorProfile, DetectorReader, ImageFormat, IncompleteFrame, InputState, LatestFrame,
    read_frame, sample_args,
)

try:
    import psutil
except ImportError:
    psutil = None


OUTPUT = ImageFormat(320, 180)
CAMERAS = ("camera-1", "camera-2")
SOURCE_LIMIT = 3200
METRIC_LIMIT = 2048
STEADY_SECONDS = 60
WINDOW_SECONDS = 10
NANOSECONDS = 1_000_000_000


def draw_marker(width, serial):
    cell = width // 64
    row = bytearray([96]) * width
    for bit in range(24):
        first, second = (235, 16) if serial & (1 << bit) else (16, 235)
        offset = (bit * 2 + 4) * cell
        row[offset:offset + cell * 2] = bytes([first]) * cell + bytes([second]) * cell
    return row


def read_marker(data, image):
    cell = image.width // 64
    marker_y = image.height // 40
    serial = 0
    for bit in range(24):
        x = (bit * 2 + 4) * cell + cell // 2
        start = marker_y * image.row_bytes + x * image.channels
        a, b = data[start], data[start + cell * image.channels]
        if min(a, b) > 65 or max(a, b) < 190:
            raise ValueError("invalid synthetic frame marker")
        serial |= (a > b) << bit
    return serial


def write_scene(pipe, profile, references, stop, *, paced, count, paused=None, colored=False):
    """Texture and two moving shapes are rendered before marking/encoding."""
    width, height = profile.width, profile.height
    rows = [bytes(64 + (x // 16 * 7 + band * 11 + profile.tag * 19) % 100
                  for x in range(width)) for band in range(12)]
    background = b"".join(rows[(y // 18) % len(rows)] for y in range(height))
    if colored:
        neutral = bytes([128]) * (width // 2) * (height // 20)
        rows_per_plane = height // 2 - height // 20
        chroma = b"".join(neutral + (bytes([left]) * (width // 4) + bytes([right]) * (width // 4))
                          * rows_per_plane for left, right in ((92, 166), (164, 93)))
    else:
        chroma = bytes([128]) * (width * height // 2)
    shape_w, shape_h = width // 5, height // 6
    shapes = [bytes(205 - (x // 8 * 9 + band * 11) % 44 for x in range(shape_w))
              for band in range(8)]
    marker_height = height // 20
    started = monotonic()
    with pipe:
        for n in range(count):
            if paused is not None:
                pause_start = monotonic()
                while paused.is_set():
                    if stop.wait(0.025):
                        return
                # Start where the source paused instead of replaying a backlog.
                if monotonic() - pause_start >= 0.02:
                    started += monotonic() - pause_start
            if paced and stop.wait(max(0, started + n / profile.rate - monotonic())):
                return
            data = bytearray(background)
            for index in range(2):
                x = (n * (9 + index * 5) + profile.tag * 83) % (width - shape_w)
                y = marker_height + (n * (5 + index) + index * 123) % (height - marker_height - shape_h)
                for line in range(shape_h):
                    offset = (y + line) * width + x
                    data[offset:offset + shape_w] = shapes[(line // 5 + index) % len(shapes)]
            serial = (profile.tag << 16) | n
            observed = monotonic_ns()
            data[:marker_height * width] = draw_marker(width, serial) * marker_height
            references.append(observed)
            pipe.write(data)
            pipe.write(chroma)


class FragmentedPipe:
    def __init__(self, chunks):
        self.chunks = iter(chunks)

    def readinto(self, view):
        chunk = next(self.chunks, b"")
        view[:len(chunk)] = chunk
        return len(chunk)


class DetectorInputUnitTests(unittest.TestCase):
    def setUp(self):
        self.now = NANOSECONDS
        self.image = ImageFormat(4, 2)
        self.slot = LatestFrame(CAMERAS[0], self.image, stale_s=0.8, clock=lambda: self.now)

    def frame(self, generation, seq=0, *, camera=CAMERAS[0]):
        return DetectorFrame(camera, generation, seq, self.image, bytes([seq % 256]) * self.image.size,
                             self.now)

    def test_contract_ownership_and_partial_reads(self):
        frame = self.frame(self.slot.begin())
        self.assertIsNone(frame.capture_utc)
        self.assertIsNone(frame.source_pts)
        self.assertIsNone(frame.source_time_base)
        for data in (bytearray(8), b"too short!", bytes(0)):
            with self.subTest(data=data), self.assertRaises(ValueError):
                DetectorFrame(CAMERAS[0], 1, 0, self.image, data, self.now)
        for width, height, mode in ((0, 2, "gray8"), (4, 2, "rgb"), (1920, 1080, "gray8")):
            with self.subTest(mode=mode), self.assertRaises(ValueError):
                ImageFormat(width, height, mode)
        pipe = FragmentedPipe([b"ab", b"cde", b"fgh", b"ij"])
        self.assertEqual(read_frame(pipe, self.image), b"abcdefgh")
        with self.assertRaises(IncompleteFrame):
            read_frame(pipe, self.image)
        self.assertIsNone(read_frame(FragmentedPipe([]), self.image))

    def test_slot_replaces_without_replay_and_rejects_invalid_generation(self):
        generation = self.slot.begin()
        self.assertTrue(self.slot.offer(self.frame(generation)))
        held = self.slot.take().frame
        self.assertIsNone(self.slot.take().frame)
        for seq in range(1, 1001):
            self.assertTrue(self.slot.offer(self.frame(generation, seq)))
        self.assertEqual(self.slot.snapshot()[2], 1)
        self.assertEqual(self.slot.take().frame.sequence, 1000)
        self.assertEqual(held.data, bytes(8))
        self.assertFalse(self.slot.offer(self.frame(generation, 1000)))
        self.assertFalse(self.slot.offer(self.frame(generation, 1001, camera=CAMERAS[1])))
        self.slot.invalidate(generation)
        self.assertEqual(self.slot.take().state, InputState.UNAVAILABLE)
        new = self.slot.begin()
        self.assertFalse(self.slot.offer(self.frame(generation, 1001)))
        self.slot.invalidate(generation)
        self.assertTrue(self.slot.offer(self.frame(new)))
        self.now += 800_000_000
        self.assertEqual(self.slot.take().state, InputState.STALE)
        self.assertEqual(self.slot.snapshot()[3],
                         {"admitted": 1002, "consumed": 2, "replaced": 999, "rejected": 3, "invalidated": 1})

    def test_independent_slots_waiter_cancellation_and_shutdown(self):
        other = LatestFrame(CAMERAS[1], self.image)
        other_gen = other.begin()
        frame = DetectorFrame(CAMERAS[1], other_gen, 0, self.image, bytes(8), monotonic_ns())
        cancel = Event()
        self.slot.begin()
        with ThreadPoolExecutor(2) as pool:
            waiting = pool.submit(self.slot.take, 3, cancel=cancel)
            peer = pool.submit(other.take, 3)
            self.assertTrue(other.offer(frame))
            self.assertIs(peer.result(timeout=1).frame, frame)
            cancel.set()
            self.assertEqual(waiting.result(timeout=1).state, InputState.CANCELLED)
            waiting = pool.submit(self.slot.take, 3)
            self.slot.close()
            self.assertEqual(waiting.result(timeout=1).state, InputState.CLOSED)
        other.close()

    def test_experimental_reader_restricts_authorized_disposable_paths(self):
        for url in ("rtsp://192.0.2.1/camera-1", "rtsp://127.0.0.1:9999/camera-1",
                    "rtsp://user:password@127.0.0.1:9999/camera-2"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                DetectorReader("ffmpeg", url, self.slot)


class ConfigurableDetectorTests(unittest.TestCase):
    def test_profile_limits_and_derived_deadlines(self):
        default = DetectorProfile()
        self.assertEqual((default.image, default.rate, default.freshness_s, default.stall_s),
                         (OUTPUT, 5, 0.8, 1.5))
        rgb = ImageFormat(640, 360, "rgb24")
        self.assertEqual((rgb.channels, rgb.channel_order, rgb.row_bytes, rgb.size), (3, "RGB", 1920, 691200))
        for rate in (0, 21, True, "5", float("inf"), float("nan")):
            with self.subTest(rate=rate), self.assertRaises(ValueError):
                DetectorProfile(rate=rate)
        for settings in ({"image": rgb, "max_frame_bytes": 691199}, {"max_frame_bytes": 691201},
                         {"rate": 1, "freshness_s": 0.8}, {"rate": 1, "stall_s": 1.5},
                         {"startup_s": float("nan")}, {"freshness_s": True}):
            with self.subTest(settings=settings), self.assertRaises(ValueError):
                DetectorProfile(**settings)
        with self.assertRaises(ValueError):
            ImageFormat(641, 1)
        slow = DetectorProfile(rate=1)
        self.assertEqual((slow.freshness_s, slow.stall_s), (2.5, 4))
        self.assertEqual(DetectorProfile(rate=20).host_gap_ns, 30_000_000)

    def test_stop_restart_rejects_previous_generation_and_wrong_packed_format(self):
        old_slot = LatestFrame(CAMERAS[0], DetectorProfile())
        old = DetectorFrame(CAMERAS[0], old_slot.begin(), 0, OUTPUT, bytes(OUTPUT.size), monotonic_ns())
        self.assertTrue(old_slot.offer(old))
        old_slot.close()
        self.assertIs(old_slot.take().state, InputState.CLOSED)
        gray_restart = LatestFrame(CAMERAS[0], DetectorProfile(rate=2))
        self.assertGreater(gray_restart.begin(), old.generation)
        self.assertFalse(gray_restart.offer(old))
        rgb = ImageFormat(320, 180, "rgb24")
        slot = LatestFrame(CAMERAS[0], DetectorProfile(rgb, 10))
        generation = slot.begin()
        self.assertFalse(slot.offer(old))
        wrong = DetectorFrame(CAMERAS[0], generation, 1, OUTPUT, bytes(OUTPUT.size), monotonic_ns())
        self.assertFalse(slot.offer(wrong))
        with self.assertRaises(ValueError):
            DetectorFrame(CAMERAS[0], generation, 1, rgb, bytes(OUTPUT.size), monotonic_ns())
        new = DetectorFrame(CAMERAS[0], generation, 1, rgb, bytes(rgb.size), monotonic_ns())
        self.assertTrue(slot.offer(new))
        self.assertIs(slot.take().frame, new)

    def test_rgb_partial_assembly_and_rate_dependent_host_guard(self):
        image = ImageFormat(2, 1, "rgb24")
        self.assertEqual(read_frame(FragmentedPipe([b"ab", b"c", b"def"]), image), b"abcdef")
        with self.assertRaises(IncompleteFrame):
            read_frame(FragmentedPipe([b"abc"]), image)
        for rate in (1, 20):
            with self.subTest(rate=rate):
                profile = DetectorProfile(image, rate)
                period = int(profile.period_s * NANOSECONDS)
                times = iter([NANOSECONDS, NANOSECONDS + period // 8, NANOSECONDS + period,
                              NANOSECONDS + 2 * period])
                clock = [0]
                offered = []

                def observe():
                    clock[0] = next(times)
                    return clock[0]

                slot = LatestFrame(CAMERAS[0], profile, clock=lambda: clock[0])
                reader = DetectorReader("ffmpeg", "rtsp://fixture:dummy@127.0.0.1:8554/camera-1", slot,
                                        on_admit=offered.append)
                generation = slot.begin()
                with patch("experiments.detector_input.monotonic_ns", observe):
                    reader._images(BytesIO(b"abcdef" * 4), generation)
                self.assertEqual([frame.sequence for frame in offered], [0, 2, 3])
                self.assertEqual(reader.snapshot()[1]["paced_out"], 1)
                self.assertIs(slot.take().state, InputState.UNAVAILABLE)

    def test_one_fps_freshness_spans_a_healthy_sample_interval(self):
        now = [0]
        profile = DetectorProfile(ImageFormat(2, 1), 1)
        slot = LatestFrame(CAMERAS[0], profile, clock=lambda: now[0])
        generation = slot.begin()
        self.assertTrue(slot.offer(DetectorFrame(CAMERAS[0], generation, 0, profile.image, b"ab", now[0])))
        now[0] = NANOSECONDS
        self.assertIs(slot.snapshot()[0], InputState.CURRENT)
        now[0] = int(profile.freshness_s * NANOSECONDS)
        self.assertIs(slot.take().state, InputState.STALE)


@unittest.skipUnless(faults.FFMPEG, "FFmpeg required for generated profile verification")
class ConfigurableDetectorGeneratedTests(unittest.TestCase):
    def source(self, path, *, rate, count, gap=False):
        profile = timing.Profile(8, width=640, height=360, rate=rate)
        filters = ["-vf", r"setpts=PTS+if(gte(N\,60)\,1/TB\,0)"] if gap else []
        with subprocess.Popen([faults.FFMPEG, "-nostdin", "-v", "error", *profile.encoder_args(),
                               *filters, str(path)], stdin=subprocess.PIPE) as process:
            try:
                write_scene(process.stdin, profile, [], Event(), paced=False, count=count, colored=True)
                self.assertEqual(process.wait(timeout=12), 0)
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait(timeout=3)

    def samples(self, path, profile):
        result = subprocess.run(
            [faults.FFMPEG, "-nostdin", "-v", "error", "-threads:v", "2", "-i", str(path),
             *sample_args(profile)[:-1], "-frames:v", "160", "pipe:1"],
            check=True, capture_output=True, timeout=15)
        size = profile.image.size
        self.assertEqual(len(result.stdout) % size, 0)
        images = [result.stdout[i:i + size] for i in range(0, len(result.stdout), size)]
        ids = [read_marker(image, profile.image) for image in images]
        self.assertEqual(ids, sorted(set(ids)))
        self.assertTrue(all(value >> 16 == 8 for value in ids))
        return ids, images

    def test_rates_packed_rgb_and_source_rate_limit(self):
        with TemporaryDirectory(prefix="lavn-detector-profiles-") as directory:
            path = Path(directory) / "20fps.mp4"
            self.source(path, rate=20, count=120)
            for rate, expected in ((1, 6), (2, 12), (5, 30), (7, 40), (10, 60), (20, 120)):
                with self.subTest(rate=rate):
                    image = ImageFormat(320, 180, "rgb24") if rate == 10 else OUTPUT
                    ids, images = self.samples(path, DetectorProfile(image, rate))
                    self.assertEqual(len(ids), expected)
                    if rate == 10:
                        offset = image.row_bytes * (image.height // 2)
                        left = offset + (image.width // 4) * image.channels
                        right = offset + (3 * image.width // 4) * image.channels
                        red = images[0][left:left + image.channels]
                        blue = images[0][right:right + image.channels]
                        self.assertGreater(red[0], red[2] + 30)
                        self.assertGreater(blue[2], blue[0] + 30)
                        print(json.dumps({"rgb_patch_left": list(red), "rgb_patch_right": list(blue)}), flush=True)
                    print(json.dumps({"source_fps": 20, "configured_fps": rate, "samples": len(ids),
                                      "media_seconds": 6, "measured_fps": len(ids) / 6}), flush=True)
            slow = Path(directory) / "4fps.mp4"
            self.source(slow, rate=4, count=24)
            ids, _ = self.samples(slow, DetectorProfile(rate=20))
            self.assertEqual(len(ids), 24)
            print(json.dumps({"source_fps": 4, "configured_fps": 20, "samples": len(ids),
                              "media_seconds": 6, "measured_fps": len(ids) / 6}), flush=True)

    def test_timestamp_gap_has_no_duplicated_or_manufactured_samples(self):
        with TemporaryDirectory(prefix="lavn-detector-gap-") as directory:
            path = Path(directory) / "gap.mp4"
            self.source(path, rate=20, count=120, gap=True)
            ids, _ = self.samples(path, DetectorProfile(rate=5))
        self.assertEqual(len(ids), 30)
        self.assertEqual([serial & 65535 for serial in ids], list(range(0, 120, 4)))


@unittest.skipUnless(faults.FFMPEG, "FFmpeg required for generated H.264")
class DetectorInputGeneratedTests(unittest.TestCase):
    def test_grayscale_selection_keeps_distinct_markers_through_vfr_gap(self):
        profile = timing.Profile(9, width=640, height=360, variable=True)
        with TemporaryDirectory(prefix="lavn-detector-media-") as temporary:
            source = Path(temporary) / "marked.mp4"
            count = 80
            references = []
            with subprocess.Popen([faults.FFMPEG, "-nostats", "-v", "error", *profile.encoder_args(),
                                   str(source)], stdin=subprocess.PIPE) as process:
                try:
                    write_scene(process.stdin, profile, references, Event(), paced=False, count=count)
                    self.assertEqual(process.wait(timeout=15), 0)
                finally:
                    if process.poll() is None:
                        process.kill()
                        process.wait(timeout=3)
            selected = []
            for image in (OUTPUT, ImageFormat(640, 360)):
                with self.subTest(width=image.width, height=image.height):
                    result = subprocess.run(
                        [faults.FFMPEG, "-nostdin", "-v", "error", "-threads:v", "2", "-i", str(source),
                         *sample_args(image)[:-1], "-frames:v", "32", "pipe:1"],
                        capture_output=True, check=True, timeout=15,
                    )
                    self.assertEqual(len(result.stdout) % image.size, 0)
                    ids = [read_marker(result.stdout[i:i + image.size], image)
                           for i in range(0, len(result.stdout), image.size)]
                    self.assertTrue(16 <= len(ids) <= 20)
                    self.assertEqual(ids, sorted(set(ids)))
                    self.assertTrue(all(serial >> 16 == 9 and (serial & 0xFFFF) % 5 != 2 for serial in ids))
                    self.assertTrue(all(b - a >= 4 for a, b in zip(ids, ids[1:])))
                    selected.append(ids)
                    print(json.dumps({"generated_vfr_samples": len(ids), "distinct": len(set(ids)),
                                      "input_submitted": len(references), "bytes_per_frame": image.size}), flush=True)
            self.assertEqual(selected[0], selected[1])


@dataclass
class Publisher:
    process: subprocess.Popen
    thread: Thread
    stop: Event
    paused: Event
    tag: int
    references: list

    def close(self, *, abrupt=False):
        self.stop.set()
        if abrupt and self.process.poll() is None:
            self.process.kill()
        try:
            self.process.wait(timeout=4)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait(timeout=3)
        self.thread.join(3)
        if self.thread.is_alive():
            raise RuntimeError("publisher writer did not stop")


class Resources:
    """Cumulative CPU by process identity, and maximum simultaneous sampled RSS."""

    def __init__(self):
        self.first = {}
        self.last = {}
        self.process_rss = Counter()
        self.rss = Counter()
        self.aggregate_rss = 0
        self.samples = 0

    def sample(self, groups):
        if psutil is None:
            return
        totals = Counter()
        for role, pids in groups.items():
            for pid in pids:
                if pid is None:
                    continue
                try:
                    process = psutil.Process(pid)
                    with process.oneshot():
                        cpu = process.cpu_times()
                        rss = process.memory_info().rss
                        key = (role, pid, process.create_time())
                except psutil.Error:
                    continue
                self.first.setdefault(key, cpu.user + cpu.system)
                self.last[key] = cpu.user + cpu.system
                self.process_rss[key] = max(self.process_rss[key], rss)
                totals[role] += rss
        self.samples += 1
        for role, value in totals.items():
            self.rss[role] = max(self.rss[role], value)
        self.aggregate_rss = max(self.aggregate_rss, sum(totals.values()))

    def report(self, seconds):
        cpu = Counter()
        processes = []
        for key, last in self.last.items():
            one_core_percent = 100 * (last - self.first[key]) / seconds
            cpu[key[0]] += one_core_percent
            processes.append({"role": key[0], "pid": key[1], "cpu_one_core_percent": one_core_percent,
                              "peak_sampled_rss_bytes": self.process_rss[key]})
        return {"sample_count": self.samples, "cpu_one_core_percent": dict(cpu),
                "aggregate_cpu_one_core_percent": sum(cpu.values()), "peak_sampled_rss_bytes": dict(self.rss),
                "aggregate_peak_sampled_rss_bytes": self.aggregate_rss, "processes": processes}


@unittest.skipUnless(os.environ.get("LAVN_RUN_DETECTOR_INPUT") == "1"
                     and faults.FFMPEG and faults.FFPROBE and faults.MEDIAMTX,
                     "set LAVN_RUN_DETECTOR_INPUT=1 with FFmpeg, FFprobe and MediaMTX")
class DetectorInputLiveTests(unittest.TestCase):
    def setUp(self, *, with_hls=False, source_generations=False):
        temporary = TemporaryDirectory(prefix="lavn-detector-rtsp-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.deadline = monotonic() + 260
        self.control = None
        with socket.socket() as port, socket.socket() as hls_port, socket.socket() as control_port:
            port.bind(("127.0.0.1", 0))
            self.port = port.getsockname()[1]
            hls_port.bind(("127.0.0.1", 0))
            self.hls_port = hls_port.getsockname()[1]
            if source_generations:
                control_port.bind(("127.0.0.1", 0))
                self.control = control_port.getsockname()[1], "fixture-source-control", token_urlsafe(24)
        self.secrets = {role: token_urlsafe(24)
                        for role in ("publisher", "recorder", "unused-hls", *CAMERAS)}
        config = relay_config(self.port, self.hls_port if with_hls else 0, CAMERAS, publisher=self.secrets["publisher"],
                              recorder=self.secrets["recorder"], hls=self.secrets["unused-hls"], control=self.control)
        if not with_hls:
            config = config.replace("hls: yes", "hls: no")
        original, paths = config.split("paths:\n", 1)
        grants = "".join(f'  - user: fixture-{camera}\n    pass: "{self.secrets[camera]}"\n'
                         f'    ips: [127.0.0.1]\n    permissions:\n      - action: read\n        path: {camera}\n'
                         for camera in CAMERAS)
        settings = self.root / "mediamtx.yml"
        settings.write_text(original + grants + "paths:\n" + paths, encoding="ascii")
        self.relay = subprocess.Popen([faults.MEDIAMTX, str(settings)], stdin=subprocess.DEVNULL,
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(faults.RecordingFaultTests.reap, self.relay)
        self.wait(self.listener_ready, "authorized loopback RTSP listener", 8)

    def listener_ready(self):
        try:
            with socket.create_connection(("127.0.0.1", self.port), timeout=0.2):
                return True
        except OSError:
            return False

    def wait(self, predicate, label, timeout=12):
        end = min(self.deadline, monotonic() + timeout)
        while monotonic() < end:
            result = predicate()
            if result:
                return result
            sleep(0.025)
        self.fail(f"timed out waiting for {label}")

    def url(self, role, camera):
        return f"rtsp://fixture-{role}:{self.secrets[role]}@127.0.0.1:{self.port}/{camera}"

    def publisher(self, camera, tag, stack, *, colored=False):
        profile = timing.Profile(tag, width=1920, height=1080)
        stop, paused = Event(), Event()
        refs = []
        process = subprocess.Popen(
            [faults.FFMPEG, "-hide_banner", "-nostats", "-v", "error", *profile.encoder_args(),
             "-b:v", "2M", "-maxrate", "2M", "-bufsize", "2M", "-f", "rtsp",
             "-rtsp_transport", "tcp", self.url("publisher", camera)],
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )

        def produce():
            try:
                write_scene(process.stdin, profile, refs, stop, paced=True, count=SOURCE_LIMIT, paused=paused,
                            colored=colored)
            except (BrokenPipeError, OSError):
                pass

        worker = Thread(target=produce, daemon=True)
        worker.start()
        publisher = Publisher(process, worker, stop, paused, tag, refs)
        stack.callback(publisher.close)
        return publisher

    def archived(self, index, camera):
        return [item for item in index.list_recordings(camera) if item.file.published_utc_us is not None]

    def verify_export(self, archive, item):
        path = archive / item.segment_id.relative_path
        probe = subprocess.run(
            [faults.FFPROBE, "-v", "error", "-select_streams", "v:0", "-show_entries",
             "stream=codec_name,width,height,nb_frames,duration", "-of", "json", str(path)],
            check=True, capture_output=True, timeout=8,
        )
        stream, = json.loads(probe.stdout)["streams"]
        self.assertEqual((stream["codec_name"], stream["width"], stream["height"]), ("h264", 1920, 1080))
        fps = int(stream["nb_frames"]) / float(stream["duration"])
        self.assertTrue(18 <= fps <= 22, fps)
        subprocess.run([faults.FFMPEG, "-nostdin", "-v", "error", "-xerror", "-threads:v", "2",
                        "-i", str(path), "-map", "0:v:0", "-f", "null", "-"],
                       check=True, capture_output=True, timeout=20)
        self.assertIs(item.timing.confidence, Confidence.UNKNOWN)

    def test_two_1080p_recorders_baseline_sampling_and_fault_isolation(self):
        for enabled in (False, True):
            with self.subTest(detector_enabled=enabled):
                self.run_configuration(enabled)
        self.assertLess(monotonic(), self.deadline)

    def test_mixed_gray2_rgb10_with_concurrent_recording_and_slow_consumers(self):
        profiles = {
            CAMERAS[0]: DetectorProfile(OUTPUT, rate=2),
            CAMERAS[1]: DetectorProfile(ImageFormat(320, 180, "rgb24"), rate=10),
        }
        self.run_configuration(True, profiles)
        self.assertLess(monotonic(), self.deadline)

    def run_configuration(self, enabled, profiles=None):
        archive = self.root / ("mixed" if profiles else "sampled" if enabled else "baseline")
        archive.mkdir()
        counts_lock = Lock()
        recorder_processes = {camera: [] for camera in CAMERAS}
        publications = {camera: [] for camera in CAMERAS}
        detectors = {}
        publishers = {}
        slots = {camera: LatestFrame(camera, profiles[camera] if profiles else OUTPUT) for camera in CAMERAS}
        admissions = {camera: deque(maxlen=METRIC_LIMIT) for camera in CAMERAS}
        deliveries = {camera: deque(maxlen=METRIC_LIMIT) for camera in CAMERAS}
        last_marker = Counter()
        slow = Event()
        cancel = Event()
        worker_errors = []
        stop_recorders = Event()
        popen = subprocess.Popen

        def track_recorder(command, *args, **kwargs):
            child = popen(command, *args, **kwargs)
            if "-progress" in command:
                name = kwargs["cwd"].parents[1].name
                with counts_lock:
                    recorder_processes[name].append(child)
            return child

        def publish(item):
            indexer.notify(item)
            with counts_lock:
                publications[item.camera_id].append((item.session_id, item.segment_seq, monotonic_ns()))

        def verify(frame):
            serial = read_marker(frame.data, frame.image)
            if frame.image.pixel_format == "rgb24":
                y = frame.image.height // 2
                left = y * frame.image.row_bytes + frame.image.width // 4 * 3
                right = y * frame.image.row_bytes + (frame.image.width * 3 // 4) * 3
                if not (frame.data[left] > frame.data[left + 2] + 30
                        and frame.data[right + 2] > frame.data[right] + 30):
                    return False
            tag, sequence = serial >> 16, serial & 65535
            with counts_lock:
                source = publishers[frame.camera]
                if tag != source.tag or sequence >= len(source.references) or serial <= last_marker[frame.camera]:
                    return False
                last_marker[frame.camera] = serial
            return True

        def admitted(frame):
            serial = read_marker(frame.data, frame.image)
            with counts_lock:
                admissions[frame.camera].append((frame.observed_ns, serial, frame.generation))

        def consume(camera):
            try:
                while not cancel.is_set():
                    result = slots[camera].take(0.15, cancel=cancel)
                    if result.state in (InputState.CANCELLED, InputState.CLOSED):
                        return
                    if result.frame is None:
                        continue
                    now = monotonic_ns()
                    frame = result.frame
                    serial = read_marker(frame.data, frame.image)
                    with counts_lock:
                        source = publishers[camera]
                        if source.tag != serial >> 16:
                            raise AssertionError("stale source generation reached consumer")
                        source_ns = source.references[serial & 65535]
                        deliveries[camera].append((now, now - frame.observed_ns, now - source_ns,
                                                   serial, frame.generation))
                    if (profiles is not None or camera == CAMERAS[0]) and slow.is_set():
                        cancel.wait(1.25)
            except (AssertionError, IndexError, ValueError) as error:
                worker_errors.append(type(error).__name__)

        def launch_counts():
            with counts_lock:
                return tuple(len(recorder_processes[camera]) for camera in CAMERAS)

        def groups():
            with counts_lock:
                recorders = [children[-1].pid for children in recorder_processes.values() if children]
            return {"relay": [self.relay.pid], "publishers": [p.process.pid for p in publishers.values()],
                    "recorders": recorders, "detectors": [reader.snapshot()[0] for reader in detectors.values()],
                    "python": [os.getpid()]}

        store = recording.RecordingStore(recording.RecordingConfig(archive, 256_000_000, 1),
                                         faults.FFPROBE, on_publish=publish)
        index = RecordingIndex(archive, camera_ids=CAMERAS, ffprobe=faults.FFPROBE)
        indexer = LiveRecordingIndex(store, CAMERAS)
        indexer.start()
        with ExitStack() as resources:
            resources.callback(indexer.shutdown)
            for tag, camera in enumerate(CAMERAS, 1):
                colored = profiles is not None and profiles[camera].image.pixel_format == "rgb24"
                publishers[camera] = self.publisher(camera, tag, resources, colored=colored)
            self.wait(lambda: all(len(source.references) >= 15 for source in publishers.values()),
                      "both paced publishers")
            with patch.object(subprocess, "Popen", track_recorder), ThreadPoolExecutor(4) as pool:
                try:
                    launched_at = monotonic_ns()
                    recorder_jobs = [pool.submit(ingest.supervise_camera, faults.FFMPEG,
                                                 Camera(camera, self.url("recorder", camera)), stop_recorders,
                                                 store=store) for camera in CAMERAS]
                    if enabled:
                        for camera in CAMERAS:
                            reader = DetectorReader(faults.FFMPEG, self.url(camera, camera), slots[camera],
                                                    verify=verify, on_admit=admitted)
                            reader.start()
                            resources.callback(reader.close)
                            detectors[camera] = reader
                        consumer_jobs = [pool.submit(consume, camera) for camera in CAMERAS]
                        self.wait(lambda: all(deliveries[camera] for camera in CAMERAS),
                                  "first valid detector samples")
                    else:
                        consumer_jobs = []
                    self.wait(lambda: launch_counts() == (1, 1), "both recorder workers")
                    self.wait(lambda: monotonic_ns() - launched_at >= 8 * NANOSECONDS, "warm-up")
                    start = monotonic_ns()
                    first_counts = {camera: reader.snapshot()[1] for camera, reader in detectors.items()}
                    meter = Resources()
                    finish = start + STEADY_SECONDS * NANOSECONDS
                    while monotonic_ns() < finish:
                        self.assertLess(monotonic(), self.deadline)
                        meter.sample(groups())
                        sleep(min(0.5, max(0, (finish - monotonic_ns()) / NANOSECONDS)))
                    last_counts = {camera: reader.snapshot()[1] for camera, reader in detectors.items()}
                    meter.sample(groups())
                    self.assertEqual(launch_counts(), (1, 1))
                    measured = {camera: self.wait(lambda: self.archived(index, camera)
                                                  if len(self.archived(index, camera)) >= 2 else None,
                                                  "two finalized and indexed segments") for camera in CAMERAS}
                    peer = measured[CAMERAS[1]][0].segment_id
                    catalog = RecordingCatalog(archive, camera_ids=CAMERAS)
                    token = token_urlsafe(24)
                    with historical.running_server(catalog, DevelopmentGrant(frozenset(CAMERAS)), token) as server:
                        path = historical.media_path(peer)
                        self.assertEqual(historical.request(server, "GET", path)[0], 401)
                        headers = historical.sign_in(server, token) | {"Range": "bytes=0-7"}
                        status, _, contents = historical.request(server, "GET", path, headers)
                        self.assertEqual((status, contents[4:8]), (206, b"ftyp"))
                    with closing(sqlite3.connect(index.database_path, timeout=2)) as connection:
                        connection.execute("BEGIN EXCLUSIVE")
                    if enabled:
                        self.check_steady(admissions, deliveries, first_counts, last_counts, slots,
                                          launched_at, start, finish, counts_lock)
                    print(json.dumps({
                        "detector_enabled": enabled, "steady_seconds": STEADY_SECONDS, "startup_seconds": (start - launched_at) / 1e9,
                        "indexed_segments": {camera: len(items) for camera, items in measured.items()},
                        "publication_intervals_s": {camera: [(b[2] - a[2]) / 1e9 for a, b in
                                                             zip(items, items[1:])]
                                                    for camera, items in publications.items()},
                        **meter.report(STEADY_SECONDS),
                    }), flush=True)
                    if profiles:
                        self.check_mixed_slow(detectors, slots, admissions, deliveries, slow, counts_lock,
                                              launch_counts)
                    elif enabled:
                        self.exercise_faults(detectors, slots, admissions, deliveries, publishers, slow, index,
                                             launch_counts, counts_lock, resources)
                finally:
                    cancel.set()
                    stop_recorders.set()
                    for slot in slots.values():
                        slot.close()
                for job in (*recorder_jobs, *consumer_jobs):
                    job.result(timeout=15)
            self.assertFalse(worker_errors, worker_errors)
            self.assertTrue(all(child.poll() is not None for children in recorder_processes.values()
                                for child in children))
        self.assertTrue(all(reader.snapshot()[0] is None for reader in detectors.values()))
        self.assertTrue(all(source.process.poll() is not None and not source.thread.is_alive()
                            for source in publishers.values()))
        for items in measured.values():
            for item in items[:2]:
                self.verify_export(archive, item)

    def check_steady(self, admissions, deliveries, first, last, slots, launched, start, finish, lock):
        with lock:
            data = {camera: (tuple(admissions[camera]), tuple(deliveries[camera])) for camera in CAMERAS}
        for camera, (offered, consumed) in data.items():
            valid = [row for row in offered if start <= row[0] < finish]
            used = [row for row in consumed if start <= row[0] < finish]
            windows = [[sum(start + i * NANOSECONDS <= row[0] < start + (i + WINDOW_SECONDS) * NANOSECONDS
                            for row in rows) / WINDOW_SECONDS
                        for i in range(0, STEADY_SECONDS, WINDOW_SECONDS)] for rows in (valid, used)]
            profile = slots[camera].profile
            if profile.rate == 5:
                self.assertTrue(all(4 <= rate <= 6 for series in windows for rate in series), windows)
            else:
                self.assertTrue(all(abs(rate - profile.rate) <= 0.5 for series in windows
                                    for rate in series), windows)
            for rows, index in ((valid, 1), (used, 3)):
                serials = [row[index] for row in rows]
                self.assertEqual(serials, sorted(set(serials)))
            self.assertTrue(all(0 <= row[1] < slots[camera].stale_ns and row[2] >= row[1] for row in used))
            telemetry = {key: value - first[camera].get(key, 0) for key, value in last[camera].items()}
            self.assertTrue(18 <= telemetry["decoded_reported"] / STEADY_SECONDS <= 22, telemetry)
            self.assertEqual(telemetry.get("invalid_evidence", 0), 0)
            self.assertEqual(telemetry.get("launches", 0), 0)
            print(json.dumps({
                "camera": camera, "first_valid_ms_from_start": (offered[0][0] - launched) / 1e6,
                "profile": [profile.rate, profile.image.width, profile.image.height, profile.image.pixel_format],
                "admitted_fps_windows": windows[0], "consumed_fps_windows": windows[1],
                "admitted_total": len(valid), "consumed_total": len(used),
                "reader_counts": telemetry, "slot_counts": slots[camera].snapshot()[3],
                "host_to_consumer_ms": timing.stats([row[1] / 1000 for row in used]),
                "source_to_consumer_ms": timing.stats([row[2] / 1000 for row in used]),
            }), flush=True)

    def check_mixed_slow(self, detectors, slots, admissions, deliveries, slow, lock, launch_counts):
        before = {camera: slots[camera].snapshot() for camera in CAMERAS}
        slow.set()
        start = monotonic_ns()
        sleep(12)
        end = monotonic_ns()
        slow.clear()
        with lock:
            data = {camera: (tuple(admissions[camera]), tuple(deliveries[camera])) for camera in CAMERAS}
        for camera, (offered, consumed) in data.items():
            state, generation, pending, counters = slots[camera].snapshot()
            profile = slots[camera].profile
            self.assertIs(state, InputState.CURRENT)
            self.assertEqual(generation, before[camera][1])
            self.assertLessEqual(pending, 1)
            valid = [row for row in offered if start <= row[0] < end]
            used = [row for row in consumed if start <= row[0] < end]
            replaced = counters["replaced"] - before[camera][3].get("replaced", 0)
            self.assertAlmostEqual(len(valid) * 1e9 / (end - start), profile.rate, delta=0.5)
            self.assertTrue(7 <= len(used) <= 12)
            self.assertGreaterEqual(replaced, len(valid) - len(used) - 2)
            self.assertTrue(all(0 <= row[1] < (profile.period_s + 0.2) * 1e9 for row in used))
            print(json.dumps({"slow_camera": camera, "configured_fps": profile.rate, "valid": len(valid),
                              "consumed": len(used), "replaced": replaced,
                              "host_to_consumer_ms": timing.stats([row[1] / 1000 for row in used]),
                              "source_to_consumer_ms": timing.stats([row[2] / 1000 for row in used])}), flush=True)
        self.assertEqual(launch_counts(), (1, 1))
        self.assertTrue(all(reader.snapshot()[1]["launches"] == 1 for reader in detectors.values()))

    def exercise_faults(self, detectors, slots, admissions, deliveries, publishers, slow, index,
                        launch_counts, lock, resources):
        first, peer = CAMERAS
        before = slots[first].snapshot()[3]
        slow.set()
        start = monotonic_ns()
        sleep(12)
        end = monotonic_ns()
        slow.clear()
        after = slots[first].snapshot()[3]
        with lock:
            produced = [row for row in admissions[first] if start <= row[0] < end]
            used = [row for row in deliveries[first] if start <= row[0] < end]
        self.assertTrue(4 <= len(produced) * 1e9 / (end - start) <= 6)
        self.assertTrue(7 <= len(used) <= 12)
        self.assertGreater(after["replaced"] - before.get("replaced", 0), 30)
        self.assertLessEqual(slots[first].snapshot()[2], 1)
        self.assertTrue(all(0 <= row[1] < 400_000_000 for row in used))
        self.assertTrue(all(b[3] - a[3] >= 10 for a, b in zip(used, used[1:])))
        print(json.dumps({"slow_camera": first, "seconds": (end - start) / 1e9, "valid": len(produced),
                          "consumed": len(used), "replaced": after["replaced"] - before.get("replaced", 0),
                          "host_to_consumer_ms": timing.stats([row[1] / 1000 for row in used]),
                          "source_to_consumer_ms": timing.stats([row[2] / 1000 for row in used])}), flush=True)

        generation = slots[first].snapshot()[1]
        peer_generation = slots[peer].snapshot()[1]
        killed_at = monotonic_ns()
        self.assertTrue(detectors[first].interrupt_decoder())
        restored = self.wait(lambda: next((row for row in tuple(admissions[first]) if row[2] > generation), None),
                             "decoder-only recovery")
        self.assertEqual(launch_counts(), (1, 1))
        self.assertEqual(slots[peer].snapshot()[1], peer_generation)

        source = publishers[first]
        stalled_at = monotonic_ns()
        source.paused.set()
        self.wait(lambda: slots[first].snapshot()[0] is not InputState.CURRENT, "stale or unavailable detector input")
        self.assertIsNone(slots[first].take().frame)
        generation = slots[first].snapshot()[1]
        old_recording = {item.segment_id.session_id for item in self.archived(index, first)}
        peer_recordings = len(self.archived(index, peer))
        with lock:
            peer_admitted = len(admissions[peer])
        source.close(abrupt=True)
        self.wait(lambda: len(admissions[peer]) >= peer_admitted + 8, "peer samples during source interruption")
        restarted_at = monotonic_ns()
        replacement = self.publisher(first, 3, resources)
        with lock:
            publishers[first] = replacement
        recovered = self.wait(lambda: next((row for row in tuple(admissions[first])
                                            if row[2] > generation and row[1] >> 16 == 3), None),
                              "fresh detector source generation", 15)
        self.assertEqual(slots[peer].snapshot()[1], peer_generation)
        self.assertTrue(all(item.segment_id.session_id in old_recording for item in self.archived(index, first)
                            if item.segment_id.segment_seq > 0))
        self.wait(lambda: len(self.archived(index, peer)) > peer_recordings
                  or peer_recordings >= 3, "continued indexed peer publication", 16)
        self.assertEqual(launch_counts()[1], 1)
        print(json.dumps({"decoder_only_first_sample_ms": (restored[0] - killed_at) / 1e6,
                          "source_stall_to_restart_ms": (restarted_at - stalled_at) / 1e6,
                          "reconnect_first_sample_ms": (recovered[0] - restarted_at) / 1e6,
                          "fresh_reader_generation": recovered[2], "peer_generation": peer_generation,
                          "recorders_launched": launch_counts()}), flush=True)
