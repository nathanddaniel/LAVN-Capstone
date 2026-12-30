"""Run the disposable YOLOX experiments with a process-level deadline."""

import argparse
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trial", choices=("runtime", "live"))
    parser.add_argument("fixture_directory", type=Path)
    args = parser.parse_args()
    pattern, opt_in, seconds = {
        "runtime": ("test_yolox_adapter.py", "LAVN_RUN_REAL_MODEL", 100),
        "live": ("test_yolox_loopback.py", "LAVN_RUN_YOLOX_LIVE", 245),
    }[args.trial]
    if args.trial == "live":
        missing = [tool for tool in ("ffmpeg", "ffprobe", "mediamtx") if not shutil.which(tool)]
        if missing:
            parser.error("missing loopback tools on PATH: " + ", ".join(missing))
    env = dict(os.environ, LAVN_YOLOX_DIR=str(args.fixture_directory.resolve()))
    env[opt_in] = "1"
    windows = os.name == "nt"
    child = subprocess.Popen(
        [sys.executable, "-u", "-B", "-m", "unittest", "discover", "-s", "tests", "-p", pattern, "-v"],
        cwd=Path(__file__).resolve().parents[1], env=env, start_new_session=not windows,
    )
    try:
        return child.wait(timeout=seconds)
    except (subprocess.TimeoutExpired, KeyboardInterrupt):
        if child.poll() is None:
            if windows:
                subprocess.run(["taskkill.exe", "/pid", str(child.pid), "/t", "/f"], timeout=12, check=True)
            else:
                os.killpg(child.pid, signal.SIGKILL)
        child.wait(timeout=5)
        print("Disposable YOLOX trial stopped before completion.", file=sys.stderr)
        return 124


if __name__ == "__main__":
    raise SystemExit(main())
