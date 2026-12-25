"""Phase 1A storage and publication for stream-copied camera recordings."""

import csv
from dataclasses import dataclass
from datetime import datetime, timezone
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
from uuid import uuid4


REPO_ROOT = Path(__file__).resolve().parents[1]
SEGMENT_SECONDS = 30
PROBE_TIMEOUT = 2.0
SEGMENT_NAME = re.compile(r"segment-(\d{6,18})\.mp4")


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
    """Leave this recorder paused until the next service start."""


def is_disk_full(error):
    return error.errno in (errno.ENOSPC, getattr(errno, "EDQUOT", -1)) or getattr(
        error, "winerror", None
    ) in (39, 112, 1295)


def is_link(info):
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


class RecordingStore:
    def __init__(self, config, ffprobe):
        self.config = config
        self.ffprobe = ffprobe
        info = config.root.stat()
        self.root_identity = (info.st_dev, info.st_ino)

    def check_volume(self):
        root = self.config.root
        info = root.stat(follow_symlinks=False)
        if is_link(info) or (info.st_dev, info.st_ino) != self.root_identity:
            raise OSError("recording root changed")
        if shutil.disk_usage(root).free <= self.config.min_free_bytes:
            raise RecordingLimitReached("volume free-space floor reached")

    def check_capacity(self, camera):
        self.check_volume()
        self.check_directory(camera)
        # Reserve half for each of the two cameras. A busy or unreadable camera
        # directory cannot consume or prevent checks of the peer's allocation.
        if self.used_bytes(camera) >= self.config.max_bytes // 2:
            raise RecordingLimitReached("camera recording byte budget reached")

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
            if source.is_file() and self.is_readable(source):
                target = self.finalized / f"{self.staging.name}-{source.name}"
                if not target.exists():
                    source.rename(target)
            else:
                logging.warning("%s left an unreadable recording segment in staging",
                                self.finalized.parent.name)

        self.manifest_offset = offset
        return True

    def is_readable(self, source):
        try:
            file_size = source.stat().st_size
            result = subprocess.run(
                [self.store.ffprobe, "-v", "error", "-select_streams", "v:0",
                 "-show_packets",
                 "-show_entries", "stream=codec_name,duration,nb_frames:packet=flags,pos,size",
                 "-of", "json", str(source)],
                capture_output=True, timeout=PROBE_TIMEOUT,
            )
            if result.returncode or result.stderr:
                return False
            data = json.loads(result.stdout)
            stream, packets = data["streams"][0], data["packets"]
            duration = float(stream["duration"])
            if (stream["codec_name"] != "h264" or not math.isfinite(duration) or duration <= 0
                    or not packets or len(packets) != int(stream["nb_frames"])
                    or "K" not in packets[0]["flags"]):
                return False
            for packet in packets:
                position, size = int(packet["pos"]), int(packet["size"])
                if position < 0 or size <= 0 or position + size > file_size or "C" in packet["flags"]:
                    return False
            return True
        except (subprocess.TimeoutExpired, ValueError, KeyError, IndexError, TypeError):
            return False

    def remove_empty_staging(self):
        """Remove launch artifacts only when the session produced no media."""
        try:
            manifest = self.staging / "completed.csv"
            if list(self.staging.iterdir()) == [manifest] and manifest.stat().st_size == 0:
                manifest.unlink()
            self.staging.rmdir()
        except OSError:
            pass
