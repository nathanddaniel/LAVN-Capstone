# LAVN: two-camera ingestion prototype (ELEC 490)

LAVN probes and supervises two Tapo C120 feeds on the local WLAN. Phase 1A adds optional local MP4 recording.

## Run locally

Use Python 3.10+ and install `ffmpeg` and `ffprobe` on `PATH` (`sudo apt install ffmpeg` on Raspberry Pi OS; on Windows, reopen the terminal after installing FFmpeg so it picks up PATH changes).

With a virtual environment active, install `requirements.txt` using `python -m pip install -r requirements.txt`. Both scripts read the existing `.env` in the repository root; `.env.example` is only a reference for the variable names. Keep the two IP addresses and Tapo **Camera Account** credentials in `.env`, not in the example. Process environment variables override the file. Do not stage `.env`. The scripts do not print credentialed RTSP URLs, but the URLs are passed to FFmpeg/FFprobe as command arguments and can be visible to local users with permission to inspect those processes.

```text
python scripts/probe_cameras.py --stream stream2
python scripts/probe_cameras.py --stream stream1 --duration 60
python scripts/ingest_cameras.py --stream stream1
```

`--stream` overrides `LAVN_STREAM` without editing the file. Without either setting the scripts use `stream1`. The probe reports both cameras' codec, resolution, FFprobe rates, frame count, media-timestamp rate, and whole-probe wall time. The whole-probe rate includes initialization and is not a steady-state delivery measurement. Neither rate establishes packet loss.

### Enable local recording

Create a dedicated directory on a local volume outside Git and cloud-synced folders. Restrict access to the account running ingestion. Set these values in your private environment:

| Setting | Value |
| --- | --- |
| `LAVN_RECORD_ENABLED` | `1` enables recording. The default `0` uses the null sink. |
| `LAVN_RECORD_ROOT` | Existing absolute path to the dedicated recording directory. |
| `LAVN_RECORD_MAX_BYTES` | Total recording budget in bytes, split equally between the two cameras. Minimum 2. |
| `LAVN_RECORD_MIN_FREE_BYTES` | Positive free-space floor in bytes for the shared volume. |

Run `python scripts/ingest_cameras.py --stream stream1` with FFmpeg and FFprobe on PATH. Play only files under each camera's `finalized/` directory. The video is copied into H.264 MP4 segments targeting 30 seconds, with cuts at camera keyframes. Each camera pauses until service restart if it reaches its allocation or the volume hits the free-space floor. Keep headroom for writes between checks and shutdown. Phase 1A keeps staged media and finalized recordings for manual review.

Recording mode enables the local SQLite inventory and background recovery by default. Use `--no-recording-index` to run recording without either activity. The catalog and its journal use a separate allowance under `.index/` on the recording volume. If the index reports a degraded or incomplete inventory, recording continues and background reconciliation retries missed entries. Capture UTC remains unknown for newly indexed recordings. A `valid` row records successful structural MP4 checks. For full decoding, use the separate verification command below.

### Run the unit tests

From the repository root with the virtual environment active:

```text
python -B -m unittest discover -s tests -v
```

The tests use mocks and synthetic inputs without cameras or credentials. The file-based recording tests require FFmpeg and FFprobe on PATH and `libx264` for the synthetic source. To include the RTSP fault drills, also put [MediaMTX v1.23.0](https://github.com/bluenviron/mediamtx/releases/tag/v1.23.0) on PATH. The tests start their own loopback fixture and use temporary storage. Run just the RTSP drills with `python -B -m unittest discover -s tests -p test_recording_faults.py -v`. See the [development handoff](docs/DEVELOPMENT_HANDOFF.md#phase-1b-recording-resilience-checks-on-windows) for Windows results.

## Ingestion plan

1. Probe each profile on both cameras together. Compare measured geometry and cadence with VT-2; do not assume `stream1` is 1080p just because it is the primary profile.
2. Each camera has its own FFmpeg process and copies compressed video to the configured recording output or null sink. The watchdog allows 10 s for initial progress and 4 s without advancing progress after that. Recoverable failures retry only the affected camera with backoff capped at 5 s. Ctrl+C (or SIGTERM on the Pi) stops both workers with bounded child and reader waits. If cleanup cannot be confirmed or a worker fails unexpectedly, ingestion exits with an error.
3. On the Pi, run both feeds for a sustained interval. Record steady-state frame delivery and packet loss separately (e.g. a local Wireshark capture with TCP retransmission/sequence analysis; report loss estimates separately from recovered video and interruptions). Temporarily disconnect one camera, verify the other keeps advancing, and measure from actual interruption to the loss log and from restored reachability to advancing video. Repeat for the other camera. Record when the physical link was restored; a camera cannot reconnect while offline.
4. Validate recording through camera disconnects, graceful shutdown, forced termination, and storage faults. Later, evaluate substream or primary sampling for detection with the 5 ± 1 fps baseline. Keep detection independent of capture.

## Recording verification

On December 25, 2026, both physical Tapo C120s recorded over RTSP/TCP `/stream1` for approximately 7 min 52 s on Windows. Each camera produced 16 finalized MP4s. All 32 passed an offline strict decode check. The observed 2560×1440 primary resolution leaves NET-1 open against the 1920×1080 requirement.

Use this command to check a finalized recording:

```text
ffmpeg -nostdin -v error -xerror -err_detect explode -i "PATH_TO_RECORDING.mp4" -map 0:v:0 -fps_mode:v passthrough -enc_time_base:v demux -f null -
```

The earlier bare `-f null -` check rounded distinct decoded-frame timestamps onto the same output tick and reported DTS errors. The command above keeps the input time base. Exit code `0` means the decode check completed successfully. Recording continuity, wall-clock timing, real-time delivery, and packet loss require separate checks. See the [development handoff](docs/DEVELOPMENT_HANDOFF.md#offline-dts-investigation-and-decode-procedure) for the packet, seeking, and segment assembly results.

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
| SYS-3 / VT-1 | Both physical `/stream1` feeds recorded concurrently on Windows. ONVIF discovery and simultaneous ingestion on the Pi remain unverified. |
| NET-1 / VT-2 | Target: 1920×1080 at 18–22 fps and ≤1% sustained packet loss. The Windows recording trial observed 2560×1440. Supported native 1080p, sustained real-time delivery, and packet loss remain to be verified. |
| NET-2 / VT-2 | `/stream2` characterization is useful for choosing a source but is not a test of the detection input. Verify the actual sampler output meets 5 ± 1 fps under load. |
| NET-3 / VT-2 | In two later Windows power-cycle trials, each camera recovered automatically while its peer kept reporting frame progress. Both resumed streaming within 30 s of manual power restoration, and both unavailable logs came after the separate 5 s target. RTSP reachability and Pi 5 recovery timing remain unverified. [Recovery test details](docs/DEVELOPMENT_HANDOFF.md#december-25-2026-physical-camera-recovery-tests-on-windows) |
| DET-3 / VT-3, VT-4 | Deferred: prove selectable models work through one adapter without engine code changes. No model dependency in ingestion. |
