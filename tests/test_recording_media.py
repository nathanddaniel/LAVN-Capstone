"""Secure access and seek planning over disposable archives."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import FrozenInstanceError, replace
import gc
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Barrier
from time import perf_counter
import unittest
from unittest.mock import Mock, patch

from test_recording_catalog import CAM1, CAM2, SESSION_A, SESSION_B

import recording_catalog as catalog
import recording_media as media
from recording import PublishedRecording, StructuralEvidence, file_snapshot
from recording_index import UNKNOWN_TIME, RecordingIndex, SegmentId, ValidationState


FFMPEG, FFPROBE = shutil.which("ffmpeg"), shutil.which("ffprobe")
DURATION = 2_000_000
CONTEXT = object()


def allow(*_):
    return media.AuthorizationDecision.ALLOW


def process_handles():
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.GetCurrentProcess.restype = wintypes.HANDLE
        kernel.GetProcessHandleCount.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        count = wintypes.DWORD()
        if not kernel.GetProcessHandleCount(kernel.GetCurrentProcess(), ctypes.byref(count)):
            raise ctypes.WinError(ctypes.get_last_error())
        return count.value
    return len(os.listdir("/proc/self/fd")) if sys.platform.startswith("linux") else None


class RecordingMediaTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory(prefix="lavn-media-access-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.index = RecordingIndex(self.root, min_free_bytes=0)
        self.reader = catalog.RecordingCatalog(self.root)
        self.service = media.RecordingMediaAccess(self.reader, authorize=allow)
        self.identity = SegmentId(CAM1, SESSION_A, 0)

    def publish(self, identity=None, *, contents=b"fixture media", start=4):
        identity = self.identity if identity is None else identity
        path = self.root / identity.relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(contents)
        line = f"segment-{identity.segment_seq:06d}.mp4,{start},{start + 2}\n"
        self.index.register_publication(PublishedRecording(
            *identity.key(), identity.relative_path, line, 123, StructuralEvidence(DURATION, file_snapshot(path.lstat())),
        ))
        return path

    def generate(self, color):
        target = self.root / f"{color}.mp4"
        subprocess.run(
            [FFMPEG, "-v", "error", "-f", "lavfi", "-i", f"color={color}:s=64x64:r=5:d=2",
             "-c:v", "libx264", str(target)], check=True, capture_output=True, timeout=15,
        )
        return target

    def set_state(self, state):
        with closing(sqlite3.connect(self.index.database_path)) as db, db:
            db.execute("UPDATE recordings SET validation_state=?", (state,))

    def test_authorization_is_explicit_and_precedes_catalog_lookup(self):
        indexed = self.identity
        absent = SegmentId(CAM1, SESSION_A, 1)
        self.publish()
        policy = Mock(return_value=media.AuthorizationDecision.DENY)
        instance = media.RecordingMediaAccess(self.reader, authorize=policy)
        with patch.object(self.reader, "_lookup_media", side_effect=AssertionError("disclosed existence")) as lookup:
            messages = []
            for identity in (indexed, absent):
                with self.assertRaises(media.MediaAuthorizationDenied) as error:
                    instance.open_recording(identity, CONTEXT)
                messages.append(str(error.exception))
                policy.assert_called_with(CONTEXT, identity, "read_recording")
            self.assertEqual(messages[0], messages[1])
            for policy_result in (None, True, "allow"):
                policy.return_value = policy_result
                with self.assertRaises(media.MediaAuthorizationUnavailable):
                    instance.open_recording(indexed, CONTEXT)
            policy.side_effect = OSError(str(self.root))
            with self.assertLogs("recording_media") as messages, self.assertRaises(media.MediaAuthorizationUnavailable) as error:
                instance.open_recording(indexed, CONTEXT)
            self.assertNotIn(str(self.root), str(error.exception) + "".join(messages.output))
            with self.assertRaises(media.MediaAuthorizationUnavailable):
                media.RecordingMediaAccess(self.reader).open_recording(indexed, CONTEXT)
            with self.assertRaises(media.MediaAuthorizationUnavailable):
                instance.open_recording(indexed)
            lookup.assert_not_called()

    def test_rejects_paths_and_unconfigured_identity(self):
        for invalid in ("../outside.mp4", self.root / "file.mp4", SegmentId("other-camera", SESSION_A, 0)):
            with self.subTest(invalid=type(invalid)), self.assertRaises(media.InvalidMediaIdentity):
                self.service.open_recording(invalid, CONTEXT)

    def test_absent_and_indexed_states_have_distinct_errors(self):
        with self.assertRaises(media.RecordingNotIndexed):
            self.service.open_recording(self.identity, CONTEXT)
        self.publish()
        for state, expected in (("missing", media.RecordingMissing), ("invalid", media.RecordingInvalid),
                                ("unverified", media.RecordingUnverified)):
            self.set_state(state)
            with patch.object(media, "_open_anchored", side_effect=AssertionError("opened invalid media")):
                with self.assertRaises(expected):
                    self.service.open_recording(self.identity, CONTEXT)

    def test_missing_or_insufficient_snapshot_fails_closed(self):
        self.publish()
        for evidence in (None, "bad", "1:0:100:0:0"):
            with closing(sqlite3.connect(self.index.database_path)) as db, db:
                db.execute("UPDATE recordings SET file_snapshot=?", (evidence,))
            with patch.object(media, "_open_anchored", side_effect=AssertionError("opened unproven media")):
                with self.assertRaises(media.RecordingProvenanceUnavailable):
                    self.service.open_recording(self.identity, CONTEXT)

    def test_catalog_error_mapping_and_sanitized_internal_failure(self):
        cases = (
            (catalog.CatalogBusy, media.MediaCatalogBusy),
            (catalog.CatalogUnavailable, media.MediaCatalogUnavailable),
            (catalog.CatalogReplaced, media.MediaCatalogReplaced),
            (catalog.CatalogIncompatible, media.MediaCatalogIncompatible),
            (catalog.QueryBudgetExceeded, media.MediaCatalogTimeout),
            (catalog.InvalidArgument, media.InvalidMediaIdentity),
        )
        for cause, expected in cases:
            with (
                self.subTest(cause=cause),
                patch.object(self.reader, "_lookup_media", side_effect=cause(str(self.root))),
                self.assertRaises(expected) as error,
            ):
                self.service.open_recording(self.identity, CONTEXT)
            self.assertNotIn(str(self.root), str(error.exception))
        with (
            patch.object(self.reader, "_lookup_media", side_effect=RuntimeError(str(self.root))),
            self.assertLogs("recording_media") as logs,
            self.assertRaises(media.MediaInternalError),
        ):
            self.service.open_recording(self.identity, CONTEXT)
        self.assertNotIn(str(self.root), "".join(logs.output))

    @unittest.skipUnless(FFMPEG and FFPROBE, "FFmpeg and FFprobe required for generated MP4s")
    def test_generated_h264_open_preserves_provenance_and_rejects_equal_size_replacement(self):
        first, second = self.generate("red"), self.generate("blue")
        size = max(first.stat().st_size, second.stat().st_size) + 8
        for path in (first, second):
            padding = size - path.stat().st_size
            with path.open("ab") as stream:
                stream.write(padding.to_bytes(4, "big") + b"free" + bytes(padding - 8))
            self.assertEqual(self.index._probe(path, size), (ValidationState.VALID, DURATION))
        path = self.publish(contents=first.read_bytes())
        started = perf_counter()
        with self.service.open_recording(self.identity, CONTEXT) as opened:
            elapsed = (perf_counter() - started) * 1000
            self.assertEqual(opened._media_stream().read(), first.read_bytes())
            self.assertFalse(opened._media_stream().writable())
            self.assertEqual(opened.descriptor.identity, self.identity)
            self.assertEqual(opened.descriptor.capture, UNKNOWN_TIME)
            self.assertEqual(opened.descriptor.published_utc_us, 123)
            with self.assertRaises(FrozenInstanceError):
                opened.descriptor.duration_us = 1
        original = path.stat()
        os.utime(second, ns=(original.st_atime_ns, original.st_mtime_ns))
        lookup = self.reader._lookup_media

        def replace_after_lookup(identity):
            row = lookup(identity)
            second.replace(path)
            return row

        with (
            patch.object(self.reader, "_lookup_media", replace_after_lookup),
            self.assertRaises(media.RecordingChanged),
        ):
            self.service.open_recording(self.identity, CONTEXT)
        self.assertNotEqual(original.st_ino, path.stat().st_ino)
        self.assertEqual(path.stat().st_size, size)
        with self.assertRaises(media.RecordingChanged):
            self.service.open_recording(self.identity, CONTEXT)
        print(f"Generated MP4 open verified in {elapsed:.2f} ms; same-size/duration replacement rejected")

    def test_exact_identity_and_no_catalog_transaction_held_by_media(self):
        other_camera = SegmentId(CAM2, SESSION_A, 0)
        other_session = SegmentId(CAM1, SESSION_B, 0)
        other_seq = SegmentId(CAM1, SESSION_A, 1)
        for index, identity in enumerate((self.identity, other_camera, other_session, other_seq)):
            self.publish(identity, contents=bytes([index]))
        for index, identity in enumerate((self.identity, other_camera, other_session, other_seq)):
            with self.service.open_recording(identity, CONTEXT) as opened:
                self.assertEqual(opened.descriptor.identity, identity)
                self.assertEqual(opened._media_stream().read(), bytes([index]))
                with closing(sqlite3.connect(self.index.database_path, timeout=0)) as lock:
                    lock.execute("BEGIN EXCLUSIVE")

    def test_deleted_after_lookup_maps_to_recording_missing(self):
        path = self.publish()
        lookup = self.reader._lookup_media

        def disappear(identity):
            row = lookup(identity)
            path.unlink()
            return row

        with patch.object(self.reader, "_lookup_media", disappear), self.assertRaises(media.RecordingMissing):
            self.service.open_recording(self.identity, CONTEXT)

    def test_mutation_while_opening_closes_the_rejected_descriptor(self):
        path = self.publish()
        native = media._open_anchored
        opened = []

        def mutate(*args):
            before = path.stat()
            path.write_bytes(b"x" * before.st_size)
            os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns + 1_000_000_000))
            fd = native(*args)
            opened.append(fd)
            return fd

        with patch.object(media, "_open_anchored", mutate), self.assertRaises(media.RecordingChanged):
            self.service.open_recording(self.identity, CONTEXT)
        self.assertEqual(len(opened), 1)
        with self.assertRaises(OSError):
            os.fstat(opened[0])

    def test_hard_link_is_rejected(self):
        path = self.publish()
        os.link(path, self.root / "additional-link.mp4")
        with self.assertRaises(media.UnsafeMediaLocation):
            self.service.open_recording(self.identity, CONTEXT)

    def test_link_substitution_cannot_escape_held_parent(self):
        path = self.publish()
        parked = self.root / "old-finalized"
        native = media._open_anchored

        def substitute(*args):
            path.parent.rename(parked)
            if os.name == "nt":
                import _winapi

                _winapi.CreateJunction(str(parked), str(path.parent))
            else:
                path.parent.symlink_to(parked, target_is_directory=True)
            return native(*args)

        with patch.object(media, "_open_anchored", substitute), self.assertRaises(media.UnsafeMediaLocation):
            self.service.open_recording(self.identity, CONTEXT)

    @unittest.skipIf(os.name == "nt", "native POSIX final-component link test")
    def test_posix_final_symlink_refuses_original_bytes_via_alias(self):
        path = self.publish()
        parked = self.root / "parked.mp4"
        native = media._open_anchored

        def substitute(*args):
            path.rename(parked)
            path.symlink_to(parked)
            return native(*args)

        with patch.object(media, "_open_anchored", substitute), self.assertRaises(media.UnsafeMediaLocation):
            self.service.open_recording(self.identity, CONTEXT)

    def test_replaced_parent_is_detected_even_with_original_file(self):
        path = self.publish()
        parked = self.root / "original camera"
        native = media._open_anchored

        def substitute(*args):
            camera = path.parent.parent
            camera.rename(parked)
            camera.mkdir()
            (parked / "finalized").rename(path.parent)
            return native(*args)

        with patch.object(media, "_open_anchored", substitute), self.assertRaises(media.UnsafeMediaLocation):
            self.service.open_recording(self.identity, CONTEXT)
        self.assertTrue(path.is_file())

    def test_replacement_database_after_open_closes_descriptor(self):
        self.publish()
        replacement = self.root / "replacement.sqlite"
        shutil.copyfile(self.index.database_path, replacement)
        native = media._open_anchored
        opened = []

        def substitute(*args):
            fd = native(*args)
            opened.append(fd)
            replacement.replace(self.index.database_path)
            return fd

        with patch.object(media, "_open_anchored", substitute), self.assertRaises(media.MediaCatalogReplaced):
            self.service.open_recording(self.identity, CONTEXT)
        self.assertEqual(len(opened), 1)
        with self.assertRaises(OSError):
            os.fstat(opened[0])

    def test_os_open_failure_stays_distinct_from_missing(self):
        self.publish()
        with patch.object(media, "_open_anchored", side_effect=PermissionError(str(self.root))):
            with self.assertRaises(media.MediaOpenUnavailable) as error:
                self.service.open_recording(self.identity, CONTEXT)
            self.assertNotIn(str(self.root), str(error.exception))

    def test_cleanup_after_context_error_close_is_idempotent_and_terminal(self):
        self.publish()
        with self.assertRaisesRegex(RuntimeError, "fixture exception"):
            with self.service.open_recording(self.identity, CONTEXT) as opened:
                fd = opened._media_stream().fileno()
                raise RuntimeError("fixture exception")
        opened.close()
        opened.close()
        for operation in (lambda: opened.descriptor, opened._media_stream, opened.__enter__):
            with self.assertRaises(media.MediaHandleClosed):
                operation()
        with self.assertRaises(OSError):
            os.fstat(fd)

    def test_native_handle_count_stable_during_repeated_opening(self):
        self.publish()

        def open_and_check_closure():
            with self.service.open_recording(self.identity, CONTEXT) as opened:
                self.assertEqual(opened.descriptor.identity, self.identity)
                fd = opened._media_stream().fileno()
            with self.assertRaises(OSError):
                os.fstat(fd)

        # Initialize the native open and invalid-descriptor paths before measuring.
        for _ in range(5):
            open_and_check_closure()
        gc.collect()
        before = process_handles()
        started = perf_counter()
        for _ in range(100):
            open_and_check_closure()
        elapsed = perf_counter() - started
        gc.collect()
        after = process_handles()
        print(f"100 media opens in {elapsed:.3f} s; process handles/fds {before} -> {after}")
        if before is not None:
            self.assertEqual(after, before)

    def test_two_concurrent_readers_and_resource_limit(self):
        self.publish()
        entered, release = Barrier(3), Barrier(3)

        def reader():
            with self.service.open_recording(self.identity, CONTEXT) as opened:
                entered.wait(5)
                release.wait(5)
                return opened._media_stream().read()

        with ThreadPoolExecutor(max_workers=2) as pool:
            calls = [pool.submit(reader) for _ in range(2)]
            try:
                entered.wait(5)
                with self.assertRaises(media.MediaResourceLimit):
                    self.service.open_recording(self.identity, CONTEXT)
            finally:
                release.wait(5)
            self.assertEqual([call.result(5) for call in calls], [b"fixture media", b"fixture media"])
        with self.service.open_recording(self.identity, CONTEXT):
            pass

    def test_sqlite_contention_returns_typed_busy_and_releases_slot(self):
        self.publish()
        with closing(sqlite3.connect(self.index.database_path)) as lock:
            lock.execute("BEGIN EXCLUSIVE")
            started = perf_counter()
            with self.assertRaises(media.MediaCatalogBusy):
                self.service.open_recording(self.identity, CONTEXT)
            print(f"Media open under an exclusive SQLite lock returned busy in {(perf_counter() - started) * 1000:.1f} ms")
        with self.service.open_recording(self.identity, CONTEXT):
            pass


class SeekPlanningTests(unittest.TestCase):
    def setUp(self):
        identity = SegmentId(CAM1, SESSION_A, 0)
        self.descriptor = media.MediaDescriptor(identity, catalog.MediaInterval(10, 20), 10,
                                                ValidationState.VALID, UNKNOWN_TIME, 123)

    def test_half_open_session_and_file_domains(self):
        for domain, start in ((media.SeekDomain.SESSION_RELATIVE, 10), (media.SeekDomain.SEGMENT_RELATIVE, 0)):
            for local in (0, 5, 9):
                request = media.SeekRequest(domain, start + local)
                plan = media.plan_seek(self.descriptor, request)
                self.assertEqual(plan, media.SeekPlan(self.descriptor.identity, domain, start + local, local,
                                                     10, self.descriptor.media))
            for position in (start + 10, start + 11):
                with self.assertRaises(media.SeekOutOfRange):
                    media.plan_seek(self.descriptor, media.SeekRequest(domain, position))
        with self.assertRaises(media.SeekOutOfRange):
            media.plan_seek(self.descriptor, media.SeekRequest(media.SeekDomain.SESSION_RELATIVE, 9))

    def test_unknown_offsets_and_unrepresentable_duration_boundary(self):
        unknown = replace(self.descriptor, media=None)
        with self.assertRaises(media.SeekOffsetsUnknown):
            media.plan_seek(unknown, media.SeekRequest(media.SeekDomain.SESSION_RELATIVE, 0))
        plan = media.plan_seek(unknown, media.SeekRequest(media.SeekDomain.SEGMENT_RELATIVE, 9))
        self.assertIsNone(plan.session_media)
        self.assertEqual(plan.local_position_us, 9)
        longer = replace(self.descriptor, media=catalog.MediaInterval(10, 21))
        with self.assertRaises(media.SeekPositionUnrepresentable):
            media.plan_seek(longer, media.SeekRequest(media.SeekDomain.SESSION_RELATIVE, 20))

    def test_overlap_requires_selection_and_new_session_has_its_own_origin(self):
        second = replace(self.descriptor, identity=SegmentId(CAM1, SESSION_A, 1),
                         media=catalog.MediaInterval(15, 25))
        request = media.SeekRequest(media.SeekDomain.SESSION_RELATIVE, 17)
        with self.assertRaises(media.SeekSelectionRequired):
            media.plan_seek([self.descriptor, second], request)
        for chosen, local in ((self.descriptor, 7), (second, 2)):
            plan = media.plan_seek(chosen, request)
            self.assertEqual((plan.identity, plan.local_position_us), (chosen.identity, local))
        reconnect = replace(second, identity=SegmentId(CAM1, SESSION_B, 0),
                            media=catalog.MediaInterval(0, 10))
        with self.assertRaises(media.SeekOutOfRange):
            media.plan_seek(reconnect, request)
        self.assertEqual(media.plan_seek(reconnect, media.SeekRequest(media.SeekDomain.SESSION_RELATIVE, 2)).local_position_us, 2)

    def test_invalid_seek_requests_and_descriptors(self):
        domain = media.SeekDomain.SEGMENT_RELATIVE
        for request in (None, *(media.SeekRequest(domain, value) for value in (1.5, True, -1, 2**63)),
                        media.SeekRequest("utc", 10)):
            with self.assertRaises(media.InvalidSeekRequest):
                media.plan_seek(self.descriptor, request)
        for descriptor in (replace(self.descriptor, duration_us=0),
                           replace(self.descriptor, validation=ValidationState.MISSING)):
            with self.assertRaises(media.SeekMediaUnavailable):
                media.plan_seek(descriptor, media.SeekRequest(domain, 0))
