"""Run the disposable detector experiments with a process-level deadline."""

import argparse
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    profiles = {"five-fps": "test_operating_profile_five_fps", "ten-fps": "test_operating_profile_ten_fps",
                "mixed-rates": "test_operating_profile_mixed_rates"}
    parser.add_argument("trial", choices=("runtime", "equivalence", "live", "quality", "yolox-isolated",
                                          "nanodet-isolated", "nanodet-live", "mixed-live", *profiles))
    parser.add_argument("fixture_directory", type=Path)
    parser.add_argument("--backend", choices=("opencv", "onnxruntime"), default="opencv")
    parser.add_argument("--nanodet-directory", type=Path)
    args = parser.parse_args()
    pattern, opt_in, seconds = {
        "runtime": ("test_yolox_adapter.py", "LAVN_RUN_REAL_MODEL", 100),
        "equivalence": ("test_yolox_adapter.py", "LAVN_RUN_REAL_MODEL", 40),
        "live": ("test_yolox_loopback.py", "LAVN_RUN_YOLOX_LIVE", 245),
        "quality": ("test_nanodet_adapter.py", "LAVN_RUN_NANODET", 60),
        "yolox-isolated": ("test_yolox_adapter.py", "LAVN_RUN_REAL_MODEL", 100),
        "nanodet-isolated": ("test_yolox_adapter.py", "LAVN_RUN_REAL_MODEL", 100),
        "nanodet-live": ("test_yolox_loopback.py", "LAVN_RUN_YOLOX_LIVE", 245),
        "mixed-live": ("test_yolox_loopback.py", "LAVN_RUN_YOLOX_LIVE", 245),
        **dict.fromkeys(profiles, ("test_yolox_loopback.py", "LAVN_RUN_YOLOX_LIVE", 335)),
    }[args.trial]
    if args.trial.endswith("live") or args.trial in profiles:
        missing = [tool for tool in ("ffmpeg", "ffprobe", "mediamtx") if not shutil.which(tool)]
        if missing:
            parser.error("missing loopback tools on PATH: " + ", ".join(missing))
    env = dict(os.environ, LAVN_YOLOX_DIR=str(args.fixture_directory.resolve()), LAVN_YOLOX_BACKEND=args.backend)
    if args.trial in ("quality", "nanodet-isolated", "nanodet-live", "mixed-live") or args.trial in profiles:
        if args.nanodet_directory is None:
            parser.error("--nanodet-directory is required for this trial")
        env["LAVN_NANODET_DIR"] = str(args.nanodet_directory.resolve())
    env[opt_in] = "1"
    command = [sys.executable, "-u", "-B", "-m", "unittest", "discover", "-s", "tests", "-p", pattern, "-v"]
    if args.trial == "equivalence":
        env["LAVN_RUN_YOLOX_EQUIVALENCE"] = "1"
    if args.trial in profiles:
        env["LAVN_RUN_OPERATING_PROFILES"] = "1"
    selection = {
        "equivalence": "test_matched_fixture_equivalence",
        "live": "test_two_real_models_with_recording",
        "yolox-isolated": "test_single_and_concurrent_host_cpu_benchmark",
        "nanodet-isolated": "test_single_and_concurrent_nanodet_cpu_benchmark",
        "nanodet-live": "test_two_nanodet_models_with_recording",
        "mixed-live": "test_mixed_models_with_recording",
        **profiles,
    }.get(args.trial)
    if selection is not None:
        command.extend(("-k", selection))
    windows = os.name == "nt"
    child = subprocess.Popen(
        command,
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
        print("Disposable detector trial stopped before completion.", file=sys.stderr)
        return 124


if __name__ == "__main__":
    raise SystemExit(main())
