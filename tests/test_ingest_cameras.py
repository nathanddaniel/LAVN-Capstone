"""SYS-3 / NET-3 worker regression tests with synthetic inputs only."""

from contextlib import ExitStack
import io
from pathlib import Path
import signal
import subprocess
import sys
from threading import Event, Thread
import unittest
from unittest.mock import Mock, call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import ingest_cameras as ingest
from camera_config import Camera


CAMERA_1 = Camera("camera-1", "rtsp://192.0.2.1/stream1")
CAMERA_2 = Camera("camera-2", "rtsp://192.0.2.2/stream1")


class IngestAttemptTests(unittest.TestCase):
    def setUp(self):
        self.process = Mock(stdout=io.StringIO(), spec=subprocess.Popen)
        self.process.poll.return_value = None
        self.reader = Mock(spec=Thread)
        self.reader.is_alive.side_effect = lambda: not self.reader.join.called
        self.stop = Mock(spec=Event)
        self.stop.is_set.return_value = False
        patches = ExitStack()
        self.addCleanup(patches.close)
        self.start_child = patches.enter_context(
            patch.object(ingest.subprocess, "Popen", return_value=self.process)
        )
        self.make_reader = patches.enter_context(patch.object(ingest, "Thread", return_value=self.reader))
        self.clock = patches.enter_context(patch.object(ingest, "monotonic", return_value=0.0))

    def assert_child_reaped(self):
        self.process.kill.assert_called_once_with()
        self.process.wait.assert_called_once_with(timeout=ingest.CHILD_EXIT_TIMEOUT)

    def assert_reader_joined(self):
        self.reader.join.assert_called_once_with(timeout=ingest.READER_JOIN_TIMEOUT)
        # Once started, the reader is responsible for closing the pipe.
        self.assertFalse(self.process.stdout.closed)

    def test_reader_start_failure_still_reaps_child_and_closes_pipe(self):
        self.reader.start.side_effect = RuntimeError("synthetic thread start failure")
        result = ingest.ingest_once("ffmpeg", CAMERA_1, self.stop)
        self.assertEqual(result, ("could not start FFmpeg progress reader", False))
        self.assert_child_reaped()
        self.reader.join.assert_not_called()
        self.assertTrue(self.process.stdout.closed)

    def test_reader_initialization_failure_still_reaps_child_and_closes_pipe(self):
        with patch.object(ingest, "VideoProgress", side_effect=RuntimeError):
            result = ingest.ingest_once("ffmpeg", CAMERA_1, self.stop)
        self.assertEqual(result, ("could not start FFmpeg progress reader", False))
        self.assert_child_reaped()
        self.make_reader.assert_not_called()
        self.assertTrue(self.process.stdout.closed)

    def test_child_exit_is_retryable_and_reaped(self):
        self.process.poll.return_value = 2
        result = ingest.ingest_once("ffmpeg", CAMERA_1, self.stop)
        self.assertEqual(result, ("FFmpeg exited (2)", False))
        self.assert_child_reaped()
        self.assert_reader_joined()

    def test_child_launch_error_is_retryable_and_sanitized(self):
        self.start_child.side_effect = OSError("private diagnostic")
        result = ingest.ingest_once("ffmpeg", CAMERA_1, self.stop)
        self.assertEqual(result, ("could not start FFmpeg", False))
        self.process.kill.assert_not_called()
        self.make_reader.assert_not_called()

    def test_initial_progress_times_out_and_reaps_child(self):
        self.clock.side_effect = [0.0, 9.75, 10.0]
        result = ingest.ingest_once("ffmpeg", CAMERA_1, self.stop)
        self.assertEqual(result, ("no initial video progress", False))
        self.stop.wait.assert_called_once_with(ingest.POLL_INTERVAL)
        self.assert_child_reaped()
        self.assert_reader_joined()

    def test_stalled_progress_times_out_and_reaps_child(self):
        self.clock.side_effect = [0.0, 1.0, 4.75, 5.0]
        with patch.object(ingest.VideoProgress, "snapshot", return_value=(1, 1.0)):
            result = ingest.ingest_once("ffmpeg", CAMERA_1, self.stop)
        self.assertEqual(result, ("no video progress for 4.0s", False))
        self.assertEqual(self.stop.wait.call_args_list, [call(ingest.POLL_INTERVAL)] * 2)
        self.assert_child_reaped()
        self.assert_reader_joined()

    def test_lost_progress_pipe_retries_and_reaps_child(self):
        self.reader.is_alive.return_value = False
        self.reader.is_alive.side_effect = None
        result = ingest.ingest_once("ffmpeg", CAMERA_1, self.stop)
        self.assertEqual(result, ("FFmpeg progress reader stopped", False))
        self.assert_child_reaped()
        self.assert_reader_joined()

    def test_progress_reader_closes_its_pipe_at_eof_and_on_read_error(self):
        progress = ingest.VideoProgress()
        pipe = io.StringIO("frame=4\nframe=2\n")
        progress.read(pipe)
        self.assertEqual(progress.snapshot(), (4, 0.0))
        self.assertTrue(pipe.closed)

        class BrokenPipe(io.StringIO):
            def __next__(self):
                raise OSError("private diagnostic")

        pipe = BrokenPipe()
        progress.read(pipe)
        self.assertTrue(pipe.closed)

    def test_cancellation_reaps_child(self):
        self.stop.is_set.side_effect = [False, True]
        result = ingest.ingest_once("ffmpeg", CAMERA_1, self.stop)
        self.assertEqual(result, ("stopped", False))
        self.assert_child_reaped()
        self.assert_reader_joined()

    def test_child_kill_is_retried_with_a_bounded_wait(self):
        self.stop.is_set.return_value = True
        self.process.wait.side_effect = [subprocess.TimeoutExpired("private", 2), 0]
        self.assertEqual(ingest.ingest_once("ffmpeg", CAMERA_1, self.stop), ("stopped", False))
        self.assertEqual(self.process.kill.call_count, 2)
        self.assertEqual(self.process.wait.call_args_list, [call(timeout=ingest.CHILD_EXIT_TIMEOUT)] * 2)
        self.assert_reader_joined()

    def test_unreaped_child_fails_service_without_leaking_command(self):
        self.stop.is_set.return_value = True
        self.process.wait.side_effect = subprocess.TimeoutExpired("private", 2)
        with self.assertRaisesRegex(ingest.WorkerCleanupError, "^FFmpeg did not exit after termination$"):
            ingest.ingest_once("ffmpeg", CAMERA_1, self.stop)
        self.assertEqual(self.process.kill.call_count, 2)
        self.assertEqual(self.process.wait.call_args_list, [call(timeout=ingest.CHILD_EXIT_TIMEOUT)] * 2)
        self.assert_reader_joined()

    def test_lingering_reader_fails_service_without_closing_pipe_from_worker(self):
        self.stop.is_set.return_value = True
        self.reader.is_alive.side_effect = None
        self.reader.is_alive.return_value = True
        with self.assertRaisesRegex(ingest.WorkerCleanupError, "^FFmpeg progress reader did not stop$"):
            ingest.ingest_once("ffmpeg", CAMERA_1, self.stop)
        self.assert_child_reaped()
        self.assert_reader_joined()
        self.assertTrue(self.make_reader.call_args.kwargs["daemon"])


class SupervisorTests(unittest.TestCase):
    def test_retries_back_off_to_five_seconds_and_reset_after_stable_attempt(self):
        stop = Mock(spec=Event)
        stop.is_set.side_effect = [False] * 14 + [True]
        outcomes = [("synthetic failure", False)] * 5
        outcomes += [("synthetic failure after progress", True), ("synthetic failure", False)]
        with patch.object(ingest, "ingest_once", side_effect=outcomes) as attempt:
            with self.assertLogs(level="WARNING"):
                ingest.supervise_camera("ffmpeg", CAMERA_1, stop)
        self.assertEqual(attempt.call_count, 7)
        self.assertEqual(stop.wait.call_args_list, [call(delay) for delay in (1, 2, 4, 5, 5, 1, 2)])

    def test_cancellation_during_retry_prevents_another_child(self):
        stop = Mock(spec=Event)
        state = Event()
        stop.is_set.side_effect = state.is_set
        stop.wait.side_effect = lambda _delay: state.set()
        with patch.object(ingest, "ingest_once", return_value=("synthetic failure", False)) as attempt:
            with self.assertLogs(level="WARNING"):
                ingest.supervise_camera("ffmpeg", CAMERA_1, stop)
        attempt.assert_called_once_with("ffmpeg", CAMERA_1, stop)
        stop.wait.assert_called_once_with(1.0)

    def test_camera_retry_leaves_healthy_worker_running_until_sigterm(self):
        healthy_started = Event()
        camera_retried = Event()
        healthy_saw_retry = Event()
        attempts = []
        handlers = {}

        def attempt(_ffmpeg, camera, stop):
            attempts.append(camera.name)
            if camera == CAMERA_1 and attempts.count(camera.name) == 1:
                return "could not start FFmpeg progress reader", False
            if camera == CAMERA_1:
                camera_retried.set()
            else:
                healthy_started.set()
                if camera_retried.wait(5) and not stop.is_set():
                    healthy_saw_retry.set()
                    handlers[signal.SIGTERM](signal.SIGTERM, None)
                else:
                    raise AssertionError("healthy camera did not survive the other camera's retry")
            if not stop.wait(5):
                raise AssertionError("workers did not receive shutdown")
            return "stopped", False

        original = {sig: signal.getsignal(sig) for sig in (signal.SIGINT, signal.SIGTERM)}
        with patch.object(ingest.signal, "signal", side_effect=handlers.__setitem__):
            with patch.object(ingest, "ingest_once", side_effect=attempt):
                with self.assertLogs(level="INFO"):
                    self.assertEqual(ingest.run_workers("ffmpeg", [CAMERA_1, CAMERA_2]), 0)
        self.assertTrue(healthy_started.is_set())
        self.assertTrue(healthy_saw_retry.is_set())
        self.assertEqual(attempts.count(CAMERA_1.name), 2)
        self.assertEqual(attempts.count(CAMERA_2.name), 1)
        self.assertEqual(handlers, original)

    def test_sigint_signals_workers_and_reports_cleanup_failure(self):
        handlers = {}
        stopping = Event()

        def worker(_ffmpeg, camera, stop):
            if camera == CAMERA_1:
                handlers[signal.SIGINT](signal.SIGINT, None)
            if not stop.wait(5):
                raise AssertionError("workers did not receive shutdown")
            stopping.set()
            raise ingest.WorkerCleanupError("could not reap FFmpeg")

        with patch.object(ingest.signal, "signal", side_effect=handlers.__setitem__):
            with patch.object(ingest, "supervise_camera", side_effect=worker):
                with self.assertLogs(level="ERROR") as logs:
                    self.assertEqual(ingest.run_workers("ffmpeg", [CAMERA_1, CAMERA_2]), 1)
        self.assertTrue(stopping.is_set())
        self.assertIn("camera-1 worker cleanup failed: could not reap FFmpeg", "\n".join(logs.output))

    def test_unexpected_worker_error_stops_peer_and_sanitizes_log(self):
        peer_stopped = Event()

        def worker(_ffmpeg, camera, stop):
            if camera == CAMERA_1:
                raise RuntimeError("private diagnostic")
            if stop.wait(5):
                peer_stopped.set()

        with patch.object(ingest, "supervise_camera", side_effect=worker):
            with self.assertLogs(level="ERROR") as logs:
                self.assertEqual(ingest.run_workers("ffmpeg", [CAMERA_1, CAMERA_2]), 1)
        self.assertTrue(peer_stopped.is_set())
        self.assertEqual(logs.output, ["ERROR:root:camera-1 worker failed unexpectedly"])


if __name__ == "__main__":
    unittest.main()
