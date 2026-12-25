"""Characterize both configured RTSP feeds concurrently."""

import argparse
import json
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from time import monotonic

from camera_config import STREAMS, load_cameras


def probe_camera(ffprobe, camera, duration):
    command = [
        ffprobe, "-v", "error", "-rtsp_transport", "tcp",
        "-read_intervals", f"%+{duration}", "-count_frames", "-select_streams", "v:0",
        "-show_frames", "-show_entries",
        "stream=codec_name,width,height,r_frame_rate,avg_frame_rate,nb_read_frames:"
        "frame=best_effort_timestamp_time",
        "-of", "json", camera.url,
    ]
    start = monotonic()
    try:
        result = subprocess.run(command, capture_output=True, timeout=duration + 30)
        elapsed = monotonic() - start
        if result.returncode:
            # Do not print raw diagnostics: FFprobe can include the credentialed URL.
            return {"error": f"FFprobe exited with status {result.returncode}"}

        data = json.loads(result.stdout)
        streams = data.get("streams", [])
        frames = data.get("frames", [])
        if not streams or not frames:
            return {"error": "No video frames decoded"}

        timestamps = [float(frame["best_effort_timestamp_time"]) for frame in frames
                      if "best_effort_timestamp_time" in frame]
        stats = streams[0]
        stats["probe_wall_seconds_including_startup"] = round(elapsed, 3)
        stats["frames_per_probe_wall_second"] = round(len(frames) / elapsed, 3)
        if (len(timestamps) == len(frames) > 1 and timestamps == sorted(timestamps)
                and timestamps[-1] > timestamps[0]):
            media_seconds = timestamps[-1] - timestamps[0]
            stats["frame_timestamp_span_seconds"] = round(media_seconds, 3)
            stats["fps_from_frame_timestamps"] = round((len(timestamps) - 1) / media_seconds, 3)
        return stats
    except subprocess.TimeoutExpired:
        return {"error": "FFprobe timed out"}
    except (OSError, ValueError):
        return {"error": "Could not run FFprobe or read its output"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stream", choices=STREAMS, help="Override LAVN_STREAM for this run")
    parser.add_argument("--duration", type=int, default=15, help="Media interval in seconds (default: 15)")
    args = parser.parse_args()
    if args.duration < 1:
        parser.error("--duration must be positive")
    try:
        stream, cameras = load_cameras(args.stream)
    except ValueError as error:
        parser.error(str(error))
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        parser.error("FFprobe was not found on PATH")

    print(f"Probing both /{stream} feeds over RTSP/TCP ({args.duration}s media interval)", flush=True)
    with ThreadPoolExecutor(max_workers=len(cameras)) as executor:
        runs = [executor.submit(probe_camera, ffprobe, camera, args.duration) for camera in cameras]
        results = {camera.name: run.result() for camera, run in zip(cameras, runs)}
    print(json.dumps(results, indent=2))
    return int(any("error" in result for result in results.values()))


if __name__ == "__main__":
    raise SystemExit(main())
