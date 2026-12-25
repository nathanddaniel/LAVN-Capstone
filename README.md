# LAVN: two-camera ingestion prototype (ELEC 490)

LAVN ingests two Tapo C120 feeds on the local WLAN. This prototype probes both streams and supervises continuous video transport. It does not store footage, run detection, or send notifications.

## Run locally

Use Python 3.10+ and install `ffmpeg` and `ffprobe` on `PATH` (`sudo apt install ffmpeg` on Raspberry Pi OS; on Windows, reopen the terminal after installing FFmpeg so it picks up PATH changes).

With a virtual environment active, install `requirements.txt` using `python -m pip install -r requirements.txt`. Both scripts read the existing `.env` in the repository root; `.env.example` is only a reference for the variable names. Keep the two IP addresses and Tapo **Camera Account** credentials in `.env`, not in the example. Process environment variables override the file. Do not stage `.env`. The scripts do not print credentialed RTSP URLs, but the URLs are passed to FFmpeg/FFprobe as command arguments and can be visible to local users with permission to inspect those processes.

```text
python scripts/probe_cameras.py --stream stream2
python scripts/probe_cameras.py --stream stream1 --duration 60
python scripts/ingest_cameras.py --stream stream1
```

`--stream` overrides `LAVN_STREAM` without editing the file. Without either setting the scripts use `stream1`. The probe reports both cameras' codec, resolution, FFprobe rates, frame count, media-timestamp rate, and whole-probe wall time. The whole-probe rate includes initialization and is not a steady-state delivery measurement. Neither rate establishes packet loss.

### Run the unit tests

From the repository root with the virtual environment active:

```text
python -B -m unittest discover -s tests -v
```

The tests use mocks and synthetic inputs and run without cameras, camera credentials, or FFmpeg. See the [development handoff](docs/DEVELOPMENT_HANDOFF.md#reliability-hardening-checks-on-windows) for the reported Windows results and the scope of verification.

## Ingestion plan

1. Probe each profile on both cameras together. Compare measured geometry and cadence with VT-2; do not assume `stream1` is 1080p just because it is the primary profile.
2. Each camera has its own FFmpeg process and copies compressed video to a null sink. The watchdog allows 10 s for initial progress and 4 s without advancing progress after that. Recoverable failures retry only the affected camera with backoff capped at 5 s. Ctrl+C (or SIGTERM on the Pi) stops both workers with bounded child and reader waits. If cleanup cannot be confirmed or a worker fails unexpectedly, ingestion exits with an error.
3. On the Pi, run both feeds for a sustained interval. Record steady-state frame delivery and packet loss separately (e.g. a local Wireshark capture with TCP retransmission/sequence analysis; report loss estimates separately from recovered video and interruptions). Temporarily disconnect one camera, verify the other keeps advancing, and measure from actual interruption to the loss log and from restored reachability to advancing video. Repeat for the other camera. Record when the physical link was restored; a camera cannot reconnect while offline.
4. Next, give capture a local compressed recording sink without making it wait for detection. Evaluate the camera substream versus sampling the primary stream: a substream can cut decoding work, but costs a second camera session and more WLAN traffic. Sample new frames at a configurable target (default 5 fps) and keep only the most recent frame per camera for detection, so slow inference skips old frames rather than slowing capture. Any formal change to the 5 ± 1 fps baseline belongs in the requirements, not just the configuration.

## Historical camera and RTSP verification

Windows loopback test (synthetic H.264 RTSP publishers, not C120 results): the probe measured 320×180 at 20 fps and 256×144 at 15 fps, matching the generated feeds. Interrupting video on one connection without closing its socket triggered a loss log after 4.44 s; it resumed 3.81 s after video was made available again. The other stream kept advancing, and both workers stopped cleanly. These timings do not certify recovery over the WLAN.

### Live `/stream2` on Windows

Both C120 cameras were probed concurrently over RTSP/TCP with a requested 15 s media interval.

| Camera | Codec and resolution | Decoded frames | Total probe time | Frames per wall-clock second (incl. startup) |
| --- | --- | ---: | ---: | ---: |
| LAVN-Camera-01 | H.264, 640×360 | 297 | 15.360 s | 19.336 |
| LAVN-Camera-02 | H.264, 640×360 | 306 | 15.703 s | 19.487 |

FFprobe reported `avg_frame_rate=20/1` and `r_frame_rate=40/1` for both streams. The latter is FFprobe's base-rate field, not observed delivery. The probe did not produce a usable frame-timestamp rate for either feed. This run does not measure packet loss.

In a separate 40 s run of both ingestion workers, the FFmpeg video frame counters advanced by 621 frames (19.912 fps) for Camera 01 and 622 frames (19.944 fps) for Camera 02 over their respective 31.187 s post-startup sample windows. No stalls or restarts were logged. This is a short live smoke test, not sustained packet-loss or recovery verification.

## Blueprint traceability

| Requirement | Prototype evidence and remaining checks |
| --- | --- |
| SYS-3 / VT-1 | Prior handoff: both `/stream1` feeds viewed and probed concurrently on Windows. Configured RTSP URLs do not verify ONVIF discovery or simultaneous ingestion on the Pi. |
| NET-1 / VT-2 | Target: 1920×1080 at 18–22 fps and ≤1% sustained packet loss. Prior handoff: both `/stream1` feeds reported 2560×1440, 20/1 fps, and 305 frames in a nominal 15 s media interval. The geometry differs from the specified 1080p profile; confirm a supported 1080p camera setting or formally revise the requirement. Neither the prior probe nor the service establishes sustained loss. |
| NET-2 / VT-2 | `/stream2` characterization is useful for choosing a source but is not a test of the detection input. Verify the actual sampler output meets 5 ± 1 fps under load. |
| NET-3 / VT-2 | Blueprint target: reconnect within 30 s; the risk discussion also calls for a loss alert within 5 s. The prototype logs local health transitions (not user notifications). Verify both timings on the actual WLAN/Pi. |
| DET-3 / VT-3, VT-4 | Deferred: prove selectable models work through one adapter without engine code changes. No model dependency in ingestion. |
