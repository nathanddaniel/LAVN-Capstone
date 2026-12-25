# LAVN — ELEC 490 Technical Development Handoff

**Status:** Two-camera RTSP ingestion prototype. Both physical cameras were tested concurrently on Windows. Target-platform and formal requirements verification remain open.

**Evidence:** The tracked source and README establish current behavior and recorded results. Codex terminal output provides the exact Windows live-test and synthetic-test observations below. The earlier VLC and primary-stream results came from the project handoff and were not independently rerun during this Codex work. The [project blueprint](_ELEC490_Group1_ProjectBlueprint.pdf), especially §4 and appendix Tables 1 and 3–6, is the requirements baseline. No new hardware test was run to prepare this report.

## 1. Project Overview

LAVN (Local Area Video Network for Home Surveillance) is an ELEC 490 residential surveillance system designed to keep core video capture, processing, storage, and access on the premises. The intended system connects two wireless IP cameras to a Raspberry Pi and provides local recording, playback, live views, a user-selectable compatible detection model, event clips with pre-roll, notifications, and an authenticated web dashboard. Cloud video processing and storage are outside the project scope.

- **Installed:** Two Tapo C120 cameras on the residential WLAN: LAVN-Camera-01 (MAC suffix 0A7D) and LAVN-Camera-02 (0A84). Local Tapo Camera Accounts were configured before this work. A Windows machine running VS Code and PowerShell is the verified development host.
- **Implemented stack:** Python 3.10+ per the README; the Windows test environment used Python 3.12.2, `python-dotenv`, and FFmpeg/FFprobe 9.1 from the Windows WinGet installation. VLC was used in the earlier handoff. ONVIF discovery is not implemented.
- **Target:** Raspberry Pi running Raspberry Pi OS. The blueprint discusses local recording storage, FFmpeg, Wireshark, and future model tooling such as OpenCV/YOLO and a Coral USB accelerator. These are design or validation resources, not additional dependencies of the current Python prototype. Pi deployment and performance have not been demonstrated.

Current path: **cameras → RTSP/TCP → two independent FFmpeg workers → null sink**, with local console health logs. Intended next path: **compressed recording/buffer branch + separate sampled detection branch**, followed by event handling, retrieval, and dashboard integration.

## 2. Implementation Status

| File | Responsibility |
| --- | --- |
| [scripts/camera_config.py](../scripts/camera_config.py) | Reads the existing root `.env` independently of the working directory. Environment variables override file values; explicit `--stream` wins over `LAVN_STREAM`, with `stream1` as the fallback when neither is set. Validates the two sets of required fields and IP literals, percent-encodes the credential fields without dotenv interpolation, and constructs port-554 RTSP URLs. Both cameras use the selected profile. |
| [scripts/probe_cameras.py](../scripts/probe_cameras.py) | Replaces the earlier interactive/hard-coded probe. Runs one FFprobe subprocess per camera in parallel over TCP, requests a media interval (15 s by default), selects the first video track, and returns JSON with codec, dimensions, rates, frame count, and monotonic whole-probe time. It calculates an optional timestamp rate only when a complete, ordered, nonzero-span timestamp sequence is available. Timeout is the requested interval plus 30 s; either feed failing produces a nonzero script exit. |
| [scripts/ingest_cameras.py](../scripts/ingest_cameras.py) | Runs one FFmpeg child per camera, maps only the first video track, stream-copies to a null sink, and consumes the progress pipe. Each worker keeps a frame counter and last-progress time, not a frame queue. It restarts only the affected child when it exits or stops advancing. |
| [README.md](../README.md), [.env.example](../.env.example), [.gitignore](../.gitignore), [requirements.txt](../requirements.txt) | Run instructions, tests and traceability; variable-name template with no camera credentials; exclusions for the private environment file, virtual environment, caches and recordings; dependency pin range `python-dotenv>=1.0,<2`. |

**Supervisor behavior:** FFmpeg reports progress about every 0.5 s; Python polls every 0.25 s. There is a 10 s initial-progress timeout and a 4 s steady-state no-progress threshold. Retries back off 1, 2, 4, then at most 5 s between attempts; an attempt with at least 10 s of advancing video resets the delay. Normal console heartbeats are every 30 s when frame counts advance. Shutdown signals both workers and stops their child processes; forced termination is appropriate for the null sink but is not a recording finalization strategy.

**Exercised:** Configuration against the populated local file; concurrent Windows probing and ingest; independent stall/recovery and cleanup in the synthetic fixture. **Not implemented:** retaining or serving media, audio ingest, sampler or model adapter, event pipeline, alerts, authentication, dashboard, or a Pi service unit. No persistent automated test suite or RTSP fixture is tracked.

## 3. Camera and RTSP Testing

The tests used locally configured IP addresses and Tapo Camera Accounts. The current tools use RTSP/TCP on port 554; `/stream1` is the primary profile and `/stream2` the secondary. The private file is not needed to understand these results.

**Primary (`/stream1`): prior handoff evidence.** Both feeds were viewed simultaneously in VLC with no obvious interruptions. The original FFprobe test reported **H.264, 2560×1440, 20/1 fps and 305 frames per camera** during a nominal 15 s probe. The exact historical invocation, wall-clock time, and frame-timestamp result were not retained in the repository. This does not establish measured steady-state primary FPS, packet loss, or recovery.

**Secondary (`/stream2`): live Codex test.** Ran `python scripts/probe_cameras.py --stream stream2` with the repository virtual environment and WinGet FFprobe directory on the process PATH. Both probes completed successfully in parallel with the default 15 s media interval:

| Camera | Video | FFprobe average / base rate | Decoded frames | Total wall time | Frames / total wall time |
| --- | --- | --- | ---: | ---: | ---: |
| LAVN-Camera-01 | H.264, 640×360 | 20/1 / 40/1 | 297 | 15.360 s | 19.336 fps |
| LAVN-Camera-02 | H.264, 640×360 | 20/1 / 40/1 | 306 | 15.703 s | 19.487 fps |

`r_frame_rate=40/1` is FFprobe's base-rate field, not observed delivery. Neither result contained a usable timestamp-derived rate under the script's validation rules. Total wall time includes startup and is not the requested media interval or a direct latency measurement.

**Live supervisor smoke test:** A temporary Python harness called the same `supervise_camera` workers for `stream2` for 40 s, using a 5 s heartbeat in that process only and an orderly stop event. No repository setting was changed. First video progress appeared after **2.3 s** (01) and **2.2 s** (02); these are startup-to-reported-progress times, not glass-to-glass latency. After startup, camera 01 advanced **621 frames in 31.187 s (19.912 fps)** and camera 02 **622 frames in 31.187 s (19.944 fps)**. There were **zero unavailable/retry events**. This was a short Windows WLAN test, not a real disconnect test.

**Synthetic Windows loopback:** A temporary MediaMTX fixture published two local H.264 test patterns and placed a TCP proxy on one feed. The probe correctly measured 320×180 at 20.0 fps and 256×144 at 15.0 fps from frame timestamps. In the final 3 s interval checks it decoded 52 and 39 frames respectively (whole-process times 3.203 s and 3.235 s). The proxy suppressed video on feed A without closing the socket. A preliminary run logged loss after **4.39 s** and resumed **4.11 s** after restoring delivery. The final rerun measured **4.44 s** and **3.81 s**, respectively. Feed B continued advancing and both workers shut down cleanly. The fixture was temporary and removed; there is no checked-in fixture command. These timings do not certify physical camera or Pi recovery.

**Issues resolved:** The first live attempt could not proceed because the saved root `.env` was empty. The user populated that existing file; the example was not used at runtime. The Windows tool session initially did not resolve the already-installed FFmpeg tools, so the successful commands prepended the WinGet binary directory to that process's PATH. Source compilation using `python -m compileall -q scripts` and the ingestion CLI help check passed during implementation. No sustained loss, bitrate, Pi load, camera-to-client latency, or physical outage timing was measured.

## 4. Architecture and Engineering Decisions

- **Local-first and independently supervised:** Direct configured RTSP over the WLAN is the implemented transport, not ONVIF discovery. One process per camera isolates child exits and stalls. TCP provides ordered, retransmitted transport; it can hide underlying packet loss from frame counts and can delay delivery during retransmission.
- **Capture independent of inference:** Keep the compressed capture path free of model throughput dependencies. Stream copy avoids decoding or re-encoding for the current transport check. A future recording branch should preserve compressed video where practical; a separately bounded detection branch should prefer the newest frame, skip stale frames, and not block capture. The prototype currently stores only progress metadata, not a latest-frame buffer.
- **Detection source is open:** A 640×360 secondary feed may reduce per-frame decode/model-input cost relative to the primary, but adds a subscription and WLAN traffic if primary capture runs concurrently. Sampling the primary avoids another session but entails primary decoding and possibly resizing. Compare accuracy, Pi CPU/temperature, and end-to-end freshness before choosing. The detection input remains **5 ± 1 fps** as the test baseline, with a proposed configurable target of 5 fps by default. A raw ~20 fps secondary feed is not a decimated model input.
- **Blueprint not revised:** The observed 2560×1440 primary is not the specified 1920×1080 profile. Investigate whether 1080p can be configured and verified on the cameras; if not, take any profile or requirement change through team review. Downscaling locally would change the output but not prove that camera transport delivered the specified profile, and would add processing cost. Also review overlapping prototype labels in the blueprint: Table 1 allocates NET-2/NET-3 to P2, while Table 4 groups them under P1/VT-2. Track by requirement and test ID.
- **Keep diagnostics local and sanitized:** The scripts avoid printing raw FFmpeg error text or credentialed URLs. Local process inspection may still expose child command arguments to sufficiently privileged users. A more informative but sanitized diagnostic channel is a proposed improvement, not current behavior.

## 5. Requirements Verification

| Requirement / test | Baseline | Current evidence and status |
| --- | --- | --- |
| SYS-3 / VT-1 | Concurrent streams from at least two wireless ONVIF cameras over the local WLAN | **Partially demonstrated:** dual RTSP feeds ingested on Windows; ONVIF discovery, the target Pi, and operation without external services were not verified. |
| NET-1 / VT-2 | 1920×1080 primary, 20 ± 2 fps, ≤1% sustained packet loss | **Not verified:** prior primary geometry differs from the baseline; its reported rate is not sustained delivery evidence. Secondary results do not satisfy a primary-stream requirement. No packet-loss measurement. |
| NET-2 / VT-2 | Decimated detection input at 5 ± 1 fps per VT-2 | **Not implemented:** no sampler or detection input. Verify actual rate and frame age under concurrent capture/model load. |
| NET-3 / VT-2 | Re-establish a lost stream within 30 s | **Mechanism demonstrated in simulation only:** repeat physical disruptions for both cameras on the Pi and document outage/restoration timestamps. The blueprint risk discussion also mentions a loss alert within 5 s; prototype local logging is not a user alert. |
| SYS-4, DET-3 / VT-4; DET-1 / VT-3 | Selectable models through a common adapter; default-model benchmark. Table 4 summarizes ≥90% true positives; Table 1 includes a ±5% expression. | **Deferred:** implement/test default and alternative models without engine changes; confirm benchmark acceptance interpretation before formal sign-off. §4 specifies 100 pre-labeled clips. |
| CLP-1 / VT-5; STO-1 / VT-6 | 2 ± 1-minute event clips including pre-roll; seven-day rolling retention within stated tolerance | **Deferred:** no persistent media, buffers, event clips, or retention. |
| SYS-1, SYS-2, SEC-2 / VT-8 | On-prem processing/storage, no video sent to internet-hosted services, authenticated dashboard | **Design direction only:** prototype reads local streams and discards output; no deployment egress or authentication test. |
| SYS-5 / VT-9; SYS-6 / VT-7; SYS-7 / VAL-1 | Live dashboard feeds within 5 s; event notification within 30 s of confirmation; setup within 5 min and integrated residential workflow | **Deferred:** the associated end-to-end capabilities are not implemented. |

## 6. Current Repository State

**Snapshot before report creation:** Branch `main`, HEAD `120c6c6bb54339cbeb8bccff606945ba75f0b9ce` — “Implemented the camera ingestion raw stream functionality.” No staged, modified tracked, or untracked nonignored files were reported. The only working-tree addition from this handoff task is this untracked report; it was not staged or committed.

```text
LAVN/
  .env.example                     # tracked names/template only
  .gitignore
  .vscode/settings.json
  Agents.md                        # present; empty at inspection
  README.md
  requirements.txt
  docs/
    _ELEC490_Group1_ProjectBlueprint.pdf
    DEVELOPMENT_HANDOFF.md         # this report, untracked
  scripts/
    camera_config.py
    probe_cameras.py
    ingest_cameras.py
```

The local `.env`, `.venv/`, and Python caches are ignored; `recordings/` is also excluded by policy. Provide the existing private camera settings separately on the Pi, not through Git. Install FFmpeg and FFprobe on PATH (on Raspberry Pi OS: `sudo apt install ffmpeg`). With the target virtual environment activated:

```text
python -m pip install -r requirements.txt
python scripts/probe_cameras.py --stream stream2
python scripts/probe_cameras.py --stream stream1 --duration 60
python scripts/ingest_cameras.py --stream stream1
```

The 60 s primary probe and continuous primary CLI command above are recommended next runs, not evidence that they already ran. Use Ctrl+C to stop the foreground supervisor.

## 7. Problems and Unresolved Questions

- Can both C120s produce a native 1080p primary profile without sacrificing acceptable cadence or reliability? Are both profiles stable when opened together on each camera?
- Why did the live secondary probes omit the timestamp-derived rate: incomplete timestamps, out-of-order values, or another validation condition? The retained output does not distinguish these cases. Use a sanitized instrumented test if the timestamp behavior matters.
- Define “sustained packet loss” operationally before VT-2: specify capture point, denominator, time window, and whether the metric counts TCP retransmissions or another agreed network-layer event. Report transport retransmission, visible frame gaps, and application outages separately; none can be inferred from an average FPS.
- Evaluate false-stall risk from keyframe wait, buffering, jitter, or slow reconnects; FFmpeg progress is sampled, not a per-frame arrival timestamp. Current generic errors cannot distinguish many authentication, network, and media failures. Confirm the restart/shutdown path on Raspberry Pi OS.
- Check actual Pi resources, bitrate, usable storage capacity, and write endurance before promising retention. The blueprint's storage sizing assumes approximately 2 Mb/s per primary stream; present camera bitrate is unmeasured. Define retention/deletion behavior and crash-safe segment finalization before enabling unattended writes.
- Decide what ONVIF functionality is required in the shipped product versus tested for VT-1, and how offline/local-only operation, access control, and notification delivery will be verified.

## 8. Recommended Next Development Steps

| Priority | Task and dependency | Proposed acceptance evidence |
| --- | --- | --- |
| 1 | Bring up both cameras on the Pi using the existing tools; confirm camera mapping, both profiles, ONVIF discovery, and native 1080p feasibility. | Reproducible dual-camera run on Pi; record actual profile, codec, and post-startup rate per feed. Record any NET-1 profile mismatch as open rather than waiving it. |
| 2 | Run a sustained baseline and controlled failure drills after Pi bring-up. Agree on the VT-2 loss methodology first. | Measure both primaries simultaneously against 18–22 fps and ≤1% sustained loss at the required profile. Interrupt each camera separately, verify the unaffected feed continues, and record outage onset, local loss detection, restoration of reachability, and first advancing video. Test the 30 s recovery criterion with a documented outage protocol, and evaluate the 5 s loss-report target separately. |
| 3 | Add a local compressed recording sink after capture behavior is understood. | Both cameras produce playable timestamped segments; shutdown, restart, and one-camera outages do not corrupt finalized segments, stall the other stream, or leave disk use unbounded. Measure bitrate and storage demand before retention sign-off. |
| 4 | Prototype the detector input separately from recording, then define the common model adapter. | Verify a configurable 5 fps default reaches 4–6 fps at the actual detection input under supported concurrent load; show bounded frame age and no slowdown of capture when a model is slow. Compare primary sampling with the secondary source and test two compatible models. |
| 5 | Build recording retrieval, event clips, authentication, notifications, and dashboard incrementally after upstream interfaces stabilize. | Execute VT-5 through VT-9 as applicable, the model benchmark, and VAL-1; demonstrate offline core operation and keep captured video on premises. |

**Next milestone:** A repeatable dual-primary Pi run with explicit VT-1/VT-2 evidence, a documented resolution decision, and fault isolation demonstrated on the physical cameras. Leave NET-2 open until there is a real detection sampler to test.
