"""Phase 1A recording checks supporting SYS-3, NET-3 and STO-1."""

from concurrent.futures import ThreadPoolExecutor
import errno
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import Mock, call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from camera_config import Camera
import ingest_cameras as ingest
import recording


class RecordingTests(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory(prefix="lavn-recording-")
        self.addCleanup(work.cleanup)
        self.root = Path(work.name).resolve()
        self.config = {
            "LAVN_RECORD_ENABLED": "1",
            "LAVN_RECORD_ROOT": str(self.root),
            "LAVN_RECORD_MAX_BYTES": "2000",
            "LAVN_RECORD_MIN_FREE_BYTES": "1",
        }
        self.store = recording.RecordingStore(recording.load_recording_config(self.config), "ffprobe")

    def test_recording_is_opt_in(self):
        self.assertIsNone(recording.load_recording_config({}))
        self.assertIsNone(recording.load_recording_config(dict(self.config, LAVN_RECORD_ENABLED="0")))

    def test_configuration_rejects_invalid_values_and_repository_paths(self):
        invalid_values = {
            "LAVN_RECORD_ENABLED": ("yes",),
            "LAVN_RECORD_ROOT": ("relative", str(self.root / "missing"), str(recording.REPO_ROOT),
                                 str(recording.REPO_ROOT / "tests"), str(recording.REPO_ROOT.parent)),
            "LAVN_RECORD_MAX_BYTES": ("", "0", "many"),
            "LAVN_RECORD_MIN_FREE_BYTES": ("", "-1"),
        }
        for key, values in invalid_values.items():
            for value in values:
                with self.subTest(key=key, value=value):
                    with self.assertRaises(ValueError):
                        recording.load_recording_config(dict(self.config, **{key: value}))

    def test_two_camera_directories_and_reconnect_filenames_are_isolated(self):
        sessions = [self.store.start_session(name) for name in ("camera-1", "camera-2", "camera-1")]
        targets = []
        for session in sessions:
            self.assertEqual(session.output_args()[session.output_args().index("-segment_time") + 1], "30")
            self.write_segment(session)
            with patch.object(session, "_inspect_segment", return_value=recording.StructuralEvidence(None, None)):
                self.assertTrue(session.publish_next(stopped=True))
            targets.append(next(session.finalized.glob(f"{session.staging.name}-*.mp4")))
        self.assertEqual(len(set(targets)), 3)
        self.assertEqual(targets[0].parent, targets[2].parent)
        self.assertNotEqual(targets[0].parent, targets[1].parent)
        self.assertTrue(all(target.is_relative_to(self.root) for target in targets))

    def write_segment(self, session):
        (session.staging / "segment-000000.mp4").write_bytes(b"synthetic")
        (session.staging / "completed.csv").write_bytes(b"segment-000000.mp4,0,30\n")

    def test_publication_waits_for_closed_segment_and_a_complete_manifest_row(self):
        session = self.store.start_session("camera-1")
        notifications = []

        def observe(event):
            self.assertTrue((self.root / event.relative_path).is_file())
            self.assertFalse((session.staging / "segment-000000.mp4").exists())
            notifications.append(event)

        self.store.on_publish = observe
        self.write_segment(session)
        manifest = session.staging / "completed.csv"
        manifest.write_bytes(b"segment-000000.mp4,0,30")
        with patch.object(session, "_inspect_segment", return_value=recording.StructuralEvidence(None, None)) as probe:
            self.assertFalse(session.publish_next())
            with manifest.open("ab") as output:
                output.write(b"\n")
            self.assertFalse(session.publish_next())
            probe.assert_not_called()
            self.assertFalse(notifications)
            active = session.staging / "segment-000001.mp4"
            active.write_bytes(b"active")
            self.assertTrue(session.publish_next())
            self.assertTrue(active.is_file())
            self.assertFalse(session.publish_next(stopped=True))
            session.manifest_offset = 0
            (session.staging / "segment-000000.mp4").write_bytes(b"duplicate")
            self.assertTrue(session.publish_next())
        self.assertEqual(len(notifications), 1)
        self.assertEqual(notifications[0].segment_seq, 0)
        self.assertEqual(len(list(session.finalized.iterdir())), 1)

    def test_unreadable_completed_file_and_invalid_manifest_path_stay_private(self):
        session = self.store.start_session("camera-1")
        self.store.on_publish = Mock()
        self.write_segment(session)
        outside = session.staging.parent / "outside.mp4"
        outside.write_bytes(b"outside")
        with (session.staging / "completed.csv").open("ab") as output:
            output.write(b"../outside.mp4,30,60\n")
        with patch.object(session, "_inspect_segment", return_value=None) as probe, self.assertLogs(level="WARNING"):
            self.assertTrue(session.publish_next(stopped=True))
            self.assertTrue(session.publish_next(stopped=True))
        probe.assert_called_once()
        self.store.on_publish.assert_not_called()
        self.assertEqual(list(session.finalized.iterdir()), [])
        self.assertTrue(outside.is_file())

    def test_probe_checks_codec_duration_and_every_packet_extent(self):
        session = self.store.start_session("camera-1")
        candidate = session.staging / "candidate.mp4"
        candidate.write_bytes(b"x" * 200)
        data = {"streams": [{"codec_name": "h264", "duration": "1.2", "nb_frames": "2"}],
                "packets": [{"flags": "K__", "pos": "0", "size": "100"},
                            {"flags": "___", "pos": "100", "size": "100"}]}
        result = subprocess.CompletedProcess([], 0, json.dumps(data).encode(), b"")
        with patch.object(recording.subprocess, "run", return_value=result) as probe:
            self.assertTrue(session.is_readable(candidate))
            data["packets"][1]["flags"] = "__C"
            result.stdout = json.dumps(data).encode()
            self.assertFalse(session.is_readable(candidate))
            data["packets"][1]["flags"] = "___"
            data["packets"][1]["size"] = "101"
            result.stdout = json.dumps(data).encode()
            self.assertFalse(session.is_readable(candidate))
            probe.side_effect = subprocess.TimeoutExpired("ffprobe", recording.PROBE_TIMEOUT)
            self.assertFalse(session.is_readable(candidate))
            self.assertEqual(probe.call_args.kwargs["timeout"], recording.PROBE_TIMEOUT)

    def test_budget_counts_staged_and_finalized_and_blocks_at_limit(self):
        session = self.store.start_session("camera-1")
        (session.staging / "active.mp4").write_bytes(b"a" * 600)
        (session.finalized / "previous.mp4").write_bytes(b"a" * 399)
        session.check_capacity()
        (session.finalized / "previous.mp4").write_bytes(b"a" * 400)
        with self.assertRaisesRegex(recording.RecordingLimitReached, "byte budget"):
            self.store.start_session("camera-1")
        self.store.start_session("camera-2")
        self.assertTrue((session.finalized / "previous.mp4").is_file())

    def test_free_space_floor_blocks_recording(self):
        with patch.object(recording.shutil, "disk_usage", return_value=Mock(free=1)):
            with self.assertRaisesRegex(recording.RecordingLimitReached, "free-space floor"):
                self.store.start_session("camera-1")

    def test_bad_camera_directory_does_not_block_peer_storage(self):
        bad_path = self.root / "camera-1"
        bad_path.touch()
        with self.assertRaises(OSError):
            self.store.start_session("camera-1")
        peer = self.store.start_session("camera-2")
        peer.check_capacity()
        self.assertTrue(peer.finalized.is_dir())

    def test_missing_session_destination_is_detected_and_recreated(self):
        session = self.store.start_session("camera-1")
        peer = self.store.start_session("camera-2")
        session.finalized.rmdir()
        with self.assertRaises(FileNotFoundError):
            session.check_capacity()
        peer.check_capacity()
        replacement = self.store.start_session("camera-1")
        self.assertTrue(replacement.finalized.is_dir())
        self.assertNotEqual(session.staging, replacement.staging)


class RecordingWorkerTests(unittest.TestCase):
    def setUp(self):
        self.camera = Camera("camera-1", "rtsp://192.0.2.1/stream1")

    def test_in_flight_limit_finalizes_then_pauses_without_another_launch(self):
        store = Mock()
        store.start_session.return_value.output_args.return_value = ["segment-%06d.mp4"]
        store.start_session.return_value.publish_next.return_value = False
        store.start_session.return_value.check_capacity.side_effect = recording.RecordingLimitReached("byte budget")
        process = Mock(stdin=io.StringIO(), stdout=io.StringIO())
        process.poll.return_value = None
        stop = Mock(spec=Event)
        stop.is_set.return_value = False
        with patch.object(ingest.subprocess, "Popen", return_value=process) as launch, \
                patch.object(ingest, "Thread") as reader, self.assertLogs(level="WARNING") as logs:
            reader.return_value.is_alive.return_value = False
            ingest.supervise_camera("ffmpeg", self.camera, stop, store=store)
        launch.assert_called_once()
        self.assertIn("copy", launch.call_args.args[0])
        self.assertEqual(launch.call_args.kwargs["stdin"], subprocess.PIPE)
        process.wait.assert_called_once_with(timeout=ingest.RECORDING_GRACE_TIMEOUT)
        process.kill.assert_not_called()
        self.assertTrue(process.stdin.closed)
        store.start_session.return_value.publish_next.assert_called_once_with(stopped=True)
        stop.wait.assert_called_once_with()
        self.assertIn("recording paused until restart", logs.output[-1])

    def test_recording_path_error_retries_locally_while_null_mode_is_unchanged(self):
        store = Mock()
        store.start_session.side_effect = PermissionError
        stop = Mock(spec=Event)
        stop.is_set.side_effect = [False, False, True]
        with patch.object(ingest, "ingest_once") as attempt, self.assertLogs(level="WARNING"):
            ingest.supervise_camera("ffmpeg", self.camera, stop, store=store)
        attempt.assert_not_called()
        stop.wait.assert_called_once_with(1.0)

        process = Mock(stdout=io.StringIO())
        stop.is_set.side_effect = None
        stop.is_set.return_value = True
        with patch.object(ingest.subprocess, "Popen", return_value=process) as launch, \
                patch.object(ingest, "Thread") as reader:
            reader.return_value.is_alive.return_value = False
            ingest.ingest_once("ffmpeg", self.camera, stop)
        self.assertIn("-nostdin", launch.call_args.args[0])
        self.assertEqual(launch.call_args.args[0][-3:], ["-f", "null", "-"])
        self.assertNotIn("stdin", launch.call_args.kwargs)
        process.kill.assert_called_once()

    def test_stuck_recording_child_falls_back_to_bounded_kill(self):
        process = Mock(stdin=io.StringIO(), stdout=io.StringIO())
        process.poll.return_value = None
        process.wait.side_effect = [subprocess.TimeoutExpired("ffmpeg", 2), 0]
        ingest.cleanup_child(process, None, recording=True)
        self.assertEqual(process.wait.call_args_list, [
            call(timeout=ingest.RECORDING_GRACE_TIMEOUT), call(timeout=ingest.CHILD_EXIT_TIMEOUT),
        ])
        process.kill.assert_called_once()
        self.assertTrue(process.stdin.closed)
        self.assertTrue(process.stdout.closed)

    def test_filesystem_write_exhaustion_pauses_without_retry(self):
        store = Mock()
        stop = Mock(spec=Event)
        stop.is_set.return_value = False
        with patch.object(ingest, "ingest_once", side_effect=OSError(errno.ENOSPC, "private")) as launch, \
                self.assertLogs(level="WARNING") as logs:
            ingest.supervise_camera("ffmpeg", self.camera, stop, store=store)
        self.assertEqual(launch.call_count, 1)
        stop.wait.assert_called_once_with()
        self.assertIn("paused until restart", logs.output[-1])
        self.assertNotIn("private", logs.output[-1])

    def test_ffmpeg_disk_full_diagnostic_pauses_without_logging_raw_text(self):
        store = Mock()
        store.start_session.return_value.output_args.return_value = ["segment-%06d.mp4"]
        store.start_session.return_value.publish_next.return_value = False
        stop = Mock(spec=Event)
        stop.is_set.return_value = False
        process = Mock(stdin=io.StringIO(), stdout=io.StringIO("private: Disk quota exceeded\n"))
        process.poll.return_value = 1
        with patch.object(ingest.subprocess, "Popen", return_value=process) as launch, \
                self.assertLogs(level="WARNING") as logs:
            ingest.supervise_camera("ffmpeg", self.camera, stop, store=store)
        launch.assert_called_once()
        stop.wait.assert_called_once_with()
        self.assertIn("FFmpeg reported a full disk or quota", logs.output[-1])
        self.assertNotIn("private", logs.output[-1])


FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")


@unittest.skipUnless(FFMPEG and FFPROBE, "FFmpeg and FFprobe are required for the synthetic smoke test")
class SyntheticRecordingSmokeTests(unittest.TestCase):
    def make_source(self, source, seconds):
        subprocess.run(
            [FFMPEG, "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=96x64:rate=5",
             "-t", str(seconds), "-c:v", "libx264", "-threads", "1", "-g", "20",
             "-sc_threshold", "0", str(source)],
            check=True, timeout=15, capture_output=True,
        )

    def local_input(self, source, *, paced=False):
        popen = subprocess.Popen

        def launch_local_input(command, **options):
            if "-rtsp_transport" in command:
                start = command.index("-rtsp_transport")
                end = command.index("-map")
                input_args = ["-re"] if paced else []
                command = command[:start] + input_args + ["-i", str(source)] + command[end:]
            return popen(command, **options)

        return patch.object(ingest.subprocess, "Popen", side_effect=launch_local_input)

    def check_playback(self, path):
        subprocess.run(
            [FFMPEG, "-v", "error", "-xerror", "-i", str(path), "-f", "null", "-"],
            check=True, timeout=10, capture_output=True,
        )
        metadata = subprocess.run(
            [FFPROBE, "-v", "error", "-show_entries", "stream=codec_name,width,height,duration",
             "-of", "json", str(path)], check=True, timeout=5, capture_output=True,
        )
        video = json.loads(metadata.stdout)["streams"][0]
        self.assertEqual((video["codec_name"], video["width"], video["height"]), ("h264", 96, 64))
        return float(video["duration"])

    def test_concurrent_workers_publish_playable_segments(self):
        with TemporaryDirectory(prefix="lavn-smoke-") as temporary:
            root = Path(temporary).resolve()
            source = root / "synthetic.mp4"
            self.make_source(source, 66)
            store = recording.RecordingStore(recording.RecordingConfig(root, 50_000_000, 1), FFPROBE)
            cameras = [Camera(f"camera-{n}", "rtsp://192.0.2.1/stream1") for n in (1, 2)]
            sessions = [store.start_session(camera.name) for camera in cameras]
            with self.local_input(source):
                with ThreadPoolExecutor(max_workers=2) as executor:
                    workers = [executor.submit(ingest.ingest_once, FFMPEG, camera, Event(), session=session)
                               for camera, session in zip(cameras, sessions)]
                    for worker in workers:
                        self.assertEqual(worker.result(timeout=15)[0], "FFmpeg exited (0)")

            durations = []
            for session in sessions:
                files = sorted(session.finalized.glob("*.mp4"))
                self.assertEqual(len(files), 3)
                self.assertFalse(list(session.staging.glob("*.mp4")))
                camera_durations = [self.check_playback(path) for path in files]
                self.assertTrue(all(26 <= duration <= 34 for duration in camera_durations[:2]))
                self.assertAlmostEqual(sum(camera_durations), 66.0, delta=0.2)
                durations.append(camera_durations)
            print(f"Local synthetic segment durations (seconds): {durations}")

    def test_graceful_stop_publishes_the_active_segment_after_exit(self):
        with TemporaryDirectory(prefix="lavn-smoke-") as temporary:
            root = Path(temporary).resolve()
            source = root / "synthetic.mp4"
            self.make_source(source, 6)
            store = recording.RecordingStore(recording.RecordingConfig(root, 50_000_000, 1), FFPROBE)
            camera = Camera("camera-1", "rtsp://192.0.2.1/stream1")
            session = store.start_session(camera.name)
            stop = Event()
            original_snapshot = ingest.VideoProgress.snapshot

            def stop_after_progress(progress):
                frames, last_frame_at = original_snapshot(progress)
                if frames >= 5:
                    self.assertFalse(list(session.finalized.glob("*.mp4")))
                    stop.set()
                return frames, last_frame_at

            with self.local_input(source, paced=True), \
                    patch.object(ingest.VideoProgress, "snapshot", stop_after_progress):
                self.assertEqual(ingest.ingest_once(FFMPEG, camera, stop, session=session)[0], "stopped")
            files = list(session.finalized.glob("*.mp4"))
            self.assertEqual(len(files), 1)
            self.assertTrue(0 < self.check_playback(files[0]) < 6)

    def test_truncated_mp4_with_intact_header_and_first_packet_stays_staged(self):
        with TemporaryDirectory(prefix="lavn-corruption-") as temporary:
            root = Path(temporary).resolve()
            source = root / "synthetic.mp4"
            self.make_source(source, 6)
            store = recording.RecordingStore(recording.RecordingConfig(root, 50_000_000, 1), FFPROBE)
            session = store.start_session("camera-1")
            candidate = session.staging / "segment-000000.mp4"
            subprocess.run(
                [FFMPEG, "-v", "error", "-i", str(source), "-c", "copy", "-movflags", "+faststart",
                 str(candidate)], check=True, capture_output=True, timeout=10,
            )
            self.assertTrue(session.is_readable(candidate))
            with candidate.open("r+b") as media:
                media.truncate(candidate.stat().st_size // 2)
            first_packet = subprocess.run(
                [FFPROBE, "-v", "error", "-read_intervals", "%+#1", "-show_packets", str(candidate)],
                check=True, capture_output=True, timeout=5,
            )
            self.assertIn(b"[PACKET]", first_packet.stdout)
            self.assertFalse(first_packet.stderr)
            (session.staging / "completed.csv").write_text("segment-000000.mp4,0,6\n")
            with self.assertLogs(level="WARNING"):
                self.assertTrue(session.publish_next(stopped=True))
            self.assertTrue(candidate.is_file())
            self.assertFalse(list(session.finalized.iterdir()))


if __name__ == "__main__":
    unittest.main()
