"""Phase 1A storage and publication for stream-copied camera recordings."""

import csv
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import errno
import json
import logging
import math
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
from time import time_ns
from uuid import uuid4


REPO_ROOT = Path(__file__).resolve().parents[1]
SEGMENT_SECONDS = 30
PROBE_TIMEOUT = 2.0
SEGMENT_NAME = re.compile(r"segment-(\d{6,18})\.mp4")
PACKET_PROBE_ARGS = (
    "-select_streams", "v:0", "-show_packets",
    "-show_entries", "stream=codec_name,duration,nb_frames:packet=flags,pos,size", "-of", "json",
)


def file_snapshot(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def structural_duration(result, size) -> Decimal | None:
    """Return positive H.264 duration in seconds when the packet table passes."""
    if result.returncode or result.stderr:
        return None
    try:
        data = json.loads(result.stdout)
        stream, packets = data["streams"][0], data["packets"]
        duration = Decimal(str(stream["duration"]))
        seconds = float(duration)
        if (stream["codec_name"] != "h264" or not math.isfinite(seconds) or seconds <= 0
                or not packets or len(packets) != int(stream["nb_frames"]) or "K" not in packets[0]["flags"]):
            return None
        for packet in packets:
            position, length = int(packet["pos"]), int(packet["size"])
            if position < 0 or length <= 0 or position + length > size or "C" in packet["flags"]:
                return None
        return duration
    except (InvalidOperation, ValueError, KeyError, IndexError, TypeError):
        return None


def duration_microseconds(duration):
    microseconds = duration * 1_000_000
    if 0 < microseconds < 2**63 and microseconds == microseconds.to_integral_value():
        return int(microseconds)
    return None


@dataclass(frozen=True)
class StructuralEvidence:
    # H.264 is the only codec accepted by the structural gate.
    duration_us: int | None
    snapshot: tuple[int, int, int, int, int] | None


@dataclass(frozen=True)
class PublishedRecording:
    camera_id: str
    session_id: str
    segment_seq: int
    relative_path: str
    manifest_line: str
    published_utc_us: int
    evidence: StructuralEvidence


@dataclass(frozen=True)
class RecordingConfig:
    root: Path
    max_bytes: int
    min_free_bytes: int


def load_recording_config(config):
    enabled = config.get("LAVN_RECORD_ENABLED", "0")
    if enabled == "0":
        return None
    if enabled != "1":
        raise ValueError("LAVN_RECORD_ENABLED must be 0 or 1")

    root = Path(config.get("LAVN_RECORD_ROOT") or "")
    if not root.is_absolute() or root.drive.startswith("\\\\"):
        raise ValueError("LAVN_RECORD_ROOT must be an absolute local path")
    try:
        root = root.resolve(strict=True)
    except (OSError, RuntimeError):
        raise ValueError("LAVN_RECORD_ROOT must be an existing local directory") from None
    if (root.drive.startswith("\\\\") or not root.is_dir()
            or root.is_relative_to(REPO_ROOT) or REPO_ROOT.is_relative_to(root)):
        raise ValueError("LAVN_RECORD_ROOT must be a dedicated directory outside the repository")

    limits = []
    for key, minimum in (("LAVN_RECORD_MAX_BYTES", 2), ("LAVN_RECORD_MIN_FREE_BYTES", 1)):
        try:
            value = int(config.get(key) or "")
            if value < minimum:
                raise ValueError
        except ValueError:
            raise ValueError(f"{key} must be an integer of at least {minimum}") from None
        limits.append(value)
    return RecordingConfig(root, *limits)


class RecordingLimitReached(Exception):
    """Pause this recorder when a storage limit is reached."""


class CameraBudgetReached(RecordingLimitReached):
    """The camera has exhausted its logical share of the recording budget."""


def is_disk_full(error):
    return error.errno in (errno.ENOSPC, getattr(errno, "EDQUOT", -1)) or getattr(
        error, "winerror", None
    ) in (39, 112, 1295)


def is_link(info):
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


class RecordingStore:
    def __init__(self, config, ffprobe, *, on_publish=None):
        self.config = config
        self.ffprobe = ffprobe
        self.on_publish = on_publish
        info = config.root.stat()
        self.root_identity = (info.st_dev, info.st_ino)

    def check_volume(self):
        root = self.config.root
        info = root.stat(follow_symlinks=False)
        if is_link(info) or (info.st_dev, info.st_ino) != self.root_identity:
            raise OSError("recording root changed")
        free = shutil.disk_usage(root).free
        if free <= self.config.min_free_bytes:
            raise RecordingLimitReached("volume free-space floor reached")
        return free

    def check_capacity(self, camera):
        self.check_volume()
        self.check_directory(camera)
        # Reserve half for each of the two cameras. A busy or unreadable camera
        # directory cannot consume or prevent checks of the peer's allocation.
        if self.used_bytes(camera) >= self.config.max_bytes // 2:
            raise CameraBudgetReached("camera recording byte budget reached")

    def used_bytes(self, directory):
        total = 0
        with os.scandir(directory) as entries:
            for entry in entries:
                try:
                    info = os.stat(entry.path, follow_symlinks=False)
                except FileNotFoundError:
                    continue
                if is_link(info):
                    continue
                if stat.S_ISDIR(info.st_mode):
                    if info.st_dev != self.root_identity[0]:
                        raise OSError("unexpected nested recording volume")
                    try:
                        total += self.used_bytes(entry.path)
                    except FileNotFoundError:
                        continue
                elif stat.S_ISREG(info.st_mode):
                    total += info.st_size
        return total

    def check_directory(self, path):
        info = path.stat(follow_symlinks=False)
        if is_link(info) or not stat.S_ISDIR(info.st_mode) or info.st_dev != self.root_identity[0]:
            raise OSError("unsafe recording directory")

    def start_session(self, camera_name):
        if not re.fullmatch(r"[A-Za-z0-9_-]+", camera_name):
            raise ValueError("invalid recording camera name")
        self.check_volume()
        camera = self.config.root / camera_name
        staging = camera / ".staging"
        finalized = camera / "finalized"
        for directory in (camera, staging, finalized):
            directory.mkdir(mode=0o700, exist_ok=True)
            self.check_directory(directory)
        self.check_capacity(camera)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        session_id = f"{stamp}-{uuid4().hex}"
        staging /= session_id
        staging.mkdir(mode=0o700)
        return RecordingSession(self, staging, finalized)


class RecordingSession:
    def __init__(self, store, staging, finalized):
        self.store = store
        self.staging = staging
        self.finalized = finalized
        self.manifest_offset = 0

    def check_capacity(self):
        self.store.check_capacity(self.finalized.parent)
        self.store.check_directory(self.staging)
        self.store.check_directory(self.finalized)

    def output_args(self):
        return [
            "-f", "segment", "-segment_format", "mp4",
            "-segment_time", str(SEGMENT_SECONDS), "-reset_timestamps", "1",
            "-segment_list", "completed.csv", "-segment_list_type", "csv",
            "segment-%06d.mp4",
        ]

    def publish_next(self, *, stopped=False):
        """Consume one complete manifest row, returning whether it was consumed."""
        try:
            manifest = (self.staging / "completed.csv").open("rb")
        except FileNotFoundError:
            return False
        with manifest:
            manifest.seek(self.manifest_offset)
            line = manifest.readline(1024)
            if not line.endswith(b"\n"):
                return False
            offset = manifest.tell()

        row = next(csv.reader([line.decode("ascii", errors="replace")]))
        name = SEGMENT_NAME.fullmatch(row[0]) if len(row) == 3 else None
        if name:
            sequence = int(name[1])
            successor = self.staging / f"segment-{sequence + 1:06d}.mp4"
            # FFmpeg can flush the list row before closing the MP4 handle.
            if not stopped and not successor.is_file():
                return False
            source = self.staging / row[0]
            evidence = self._inspect_segment(source) if source.is_file() else None
            if evidence is not None:
                target = self.finalized / f"{self.staging.name}-{source.name}"
                if not target.exists():
                    source.rename(target)
                    if self.store.on_publish is not None:
                        self._notify_publication(target, sequence, line, evidence)
            else:
                logging.warning("%s left an unreadable recording segment in staging",
                                self.finalized.parent.name)

        self.manifest_offset = offset
        return True

    def is_readable(self, source):
        return self._inspect_segment(source) is not None

    def _inspect_segment(self, source):
        before = source.stat()
        try:
            result = subprocess.run(
                [self.store.ffprobe, "-v", "error", *PACKET_PROBE_ARGS, str(source)],
                capture_output=True, timeout=PROBE_TIMEOUT,
            )
        except subprocess.TimeoutExpired:
            return None
        duration = structural_duration(result, before.st_size)
        if duration is None:
            return None
        snapshot = None
        if self.store.on_publish is not None:
            try:
                after = source.lstat()
                if (stat.S_ISREG(after.st_mode) and not is_link(after) and after.st_nlink == 1
                        and file_snapshot(before) == file_snapshot(after)):
                    snapshot = file_snapshot(after)
            except OSError:
                pass
        return StructuralEvidence(duration_microseconds(duration), snapshot)

    def _notify_publication(self, target, sequence, line, evidence):
        published = time_ns() // 1_000
        snapshot = None
        try:
            info = target.lstat()
            # On POSIX the rename can change ctime. Compare the other fields
            # across the rename and keep the new ctime for the indexer's check.
            if (evidence.snapshot is not None and stat.S_ISREG(info.st_mode)
                    and not is_link(info) and info.st_nlink == 1
                    and file_snapshot(info)[:-1] == evidence.snapshot[:-1]):
                snapshot = file_snapshot(info)
        except OSError:
            pass
        try:
            self.store.on_publish(PublishedRecording(
                self.finalized.parent.name, self.staging.name, sequence,
                target.relative_to(self.store.config.root).as_posix(), line.decode("ascii", errors="replace"),
                published, StructuralEvidence(evidence.duration_us, snapshot),
            ))
        except Exception:
            logging.warning("%s could not notify the index after publication", self.finalized.parent.name)

    def remove_empty_staging(self):
        """Remove launch artifacts only when the session produced no media."""
        try:
            manifest = self.staging / "completed.csv"
            if list(self.staging.iterdir()) == [manifest] and manifest.stat().st_size == 0:
                manifest.unlink()
            self.staging.rmdir()
        except OSError:
            pass
