# LAVN — ELEC 490 Technical Development Handoff

**Status.** P3 Phase 3E Increment 2B is a CONDITIONAL PASS for the Windows synthetic desktop checkpoint. The bounded native trial passed its sampled socket checks. The Increment 2A non-loopback TCP observation remains unattributed and open for formal verification. Generation-aware HLS recovery passed the marked Chromium and WebView2 trials. Increment 2 established the provisional Tauri/WebView2 desktop baseline. P3 Phase 3E Increment 1A passes the Windows synthetic correctness checks for notification recovery and enforced Live-entry and receipt timing. The separate legacy WHEP listener failure remains open. P3 Phase 3D Increment 3 passes synthetic Windows feasibility for authorized browser notification presentation. Increment 2A retains its PASS for the authorization failure correction, and Increment 1 retains its PASS for atomic notification registration and bounded delivery to a local test sink. P3 Phase 3C Increment 9 retains its PASS for authorized sequential Chromium playback across one verified recording cut. Increment 8 retains its PASS for bounded logical clips and authorized unit retrieval. Increment 7 retains its PASS for single-span Chromium playback, Increment 6 for source-bound rendering, Increment 5 for authorized consumption, Increment 4 for bounded retrieval planning with explicit gaps, and Increment 3 for discrete read-only association. Increments 1 and 2 retain their PASS for bounded event confirmation, idempotent event persistence and explicit restart recovery. P3 Phase 3B Increments 3 and 4 retain their PASS, with NanoDet as the provisional experimental model. Increments 2 and 2A retain their PARTIAL PASS verdicts. The general detector default remains 320 × 180 gray8 at 5 fps. Production capture UTC stays unknown. RM-7 remains a PARTIAL PASS and production automatic retention is disabled. HLS remains provisional. Production notification and playback architecture, model selection, formal verification and Raspberry Pi testing remain open.

**Evidence.** Current behavior is based on the source and tests. The latest timing evidence uses generated media and disposable loopback archives. Earlier physical-camera, VLC, probe and loopback results are preserved below and in the [changelog](CHANGELOG.md). The [project blueprint](_ELEC490_Group1_ProjectBlueprint.pdf), especially §4 and appendix Tables 1 and 3–6, remains the requirements baseline.

## 1. Project Overview

LAVN (Local Area Video Network for Home Surveillance) is an ELEC 490 residential surveillance system designed to keep core video capture, processing, storage, and access on the premises. The intended system connects two wireless IP cameras to a Raspberry Pi and provides local recording, playback, live views, a user-selectable compatible detection model, event clips with pre-roll, notifications, and an authenticated web dashboard. Cloud video processing and storage are outside the project scope.

- **Installed:** Two Tapo C120 cameras on the residential WLAN: LAVN-Camera-01 (MAC suffix 0A7D) and LAVN-Camera-02 (0A84). Local Tapo Camera Accounts were configured before this work. A Windows machine running VS Code and PowerShell is the verified development host.
- **Implemented stack:** Python 3.10+ per the README; the Windows test environment used Python 3.12.2, `python-dotenv`, and FFmpeg/FFprobe 9.1 from the Windows WinGet installation. VLC was used in the earlier handoff. ONVIF discovery is not implemented.
- **Target:** Raspberry Pi running Raspberry Pi OS. The blueprint discusses local recording storage, FFmpeg, Wireshark, and future model tooling such as OpenCV/YOLO and a Coral USB accelerator. These are design or validation resources, not additional dependencies of the current Python prototype. Pi deployment and performance have not been demonstrated.

Camera feeds reach two independent FFmpeg workers over RTSP/TCP. The workers publish local MP4s when recording is enabled and use a null sink otherwise. The local catalog supports browsing and authorized file opening. The experimental sampled detection and event paths run independently from viewing and recording. The disposable application fixture brings mediated HLS, catalog access, and durable recipient receipts under one local session.

## 2. Implementation Status

| File | Responsibility |
| --- | --- |
| [scripts/camera_config.py](../scripts/camera_config.py) | Reads the existing root `.env` independently of the working directory. Environment variables override file values; explicit `--stream` wins over `LAVN_STREAM`, with `stream1` as the fallback when neither is set. Validates the two sets of required fields and IP literals, percent-encodes the credential fields without dotenv interpolation, and constructs port-554 RTSP URLs. Both cameras use the selected profile. |
| [scripts/probe_cameras.py](../scripts/probe_cameras.py) | Replaces the earlier interactive/hard-coded probe. Runs one FFprobe subprocess per camera in parallel over TCP, requests a media interval (15 s by default), selects the first video track, and returns JSON with codec, dimensions, rates, frame count, and monotonic whole-probe time. It calculates an optional timestamp rate only when a complete, ordered, nonzero-span timestamp sequence is available. Timeout is the requested interval plus 30 s; either feed failing produces a nonzero script exit. |
| [scripts/ingest_cameras.py](../scripts/ingest_cameras.py) | Runs one FFmpeg child per camera and copies the first video track to MP4 segments when enabled or to a null sink by default. Maintains frame-progress monitoring, camera-local retry and backoff, and bounded shutdown. |
| [scripts/recording.py](../scripts/recording.py) | Validates recording settings, allocates separate camera sessions, checks the camera budget and shared free space, and publishes readable, closed H.264 MP4 segments. |
| [scripts/retention_planning.py](../scripts/retention_planning.py), [tests/test_retention_planning.py](../tests/test_retention_planning.py) | Internal read-only archive accounting, bounded publication-age plans, and capacity estimates for STO-1 / VT-6. |
| [scripts/recording_deletion.py](../scripts/recording_deletion.py), [tests/test_recording_deletion.py](../tests/test_recording_deletion.py) | Explicit Windows NTFS deletion experiment with fresh eligibility checks, managed-reader reservations, quarantine accounting and restart recovery. |
| [scripts/retention_maintenance.py](../scripts/retention_maintenance.py), [tests/test_retention_maintenance.py](../tests/test_retention_maintenance.py) | Explicit fixture scheduler for bounded finalized selection, journal-first recovery, and camera-budget restart trials. |
| [scripts/recording_metadata.py](../scripts/recording_metadata.py) | Segment identities and durations, strict timing validation, independent manifest-row recovery, and experimental server-time estimators. Live publications use unknown capture UTC. |
| [tests/test_capture_timing.py](../tests/test_capture_timing.py) | Pre-encode source frame markers, independent packet and decoded-frame checks, bounded progress observations, and opt-in two-camera synthetic RTSP timing. |
| [tests/test_packet_timing.py](../tests/test_packet_timing.py) | H.264 access-unit evidence, FFmpeg diagnostic controls, generated matrix and opt-in packet timing with the two-camera fixture. |
| [experiments/detector_input.py](../experiments/detector_input.py), [tests/test_detector_input.py](../tests/test_detector_input.py) | Configurable gray8 and RGB24 loopback readers, a single-frame handoff, and generated and opt-in two-camera feasibility tests. |
| [experiments/model_adapter.py](../experiments/model_adapter.py), [tests/test_model_adapter.py](../tests/test_model_adapter.py) | Trusted adapter contracts, bounded activation and result handling, deterministic lifecycle tests, and an authorized synthetic loopback experiment. |
| [experiments/model_selection.py](../experiments/model_selection.py), [tests/test_model_selection.py](../tests/test_model_selection.py) | Host-bound real-model registry with provisional NanoDet selection, explicit alternatives and negotiated detector profiles. |
| [experiments/event_confirmation.py](../experiments/event_confirmation.py), [tests/test_event_loopback.py](../tests/test_event_loopback.py) | Bounded temporal event policy over current model results and a disposable two-camera live integration fixture. |
| [experiments/event_persistence.py](../experiments/event_persistence.py), [tests/test_event_persistence.py](../tests/test_event_persistence.py) | Isolated SQLite transitions, bounded idempotent delivery, explicit terminated-run recovery and validated read-only access to committed events. |
| [experiments/event_association.py](../experiments/event_association.py), [tests/test_event_association.py](../tests/test_event_association.py), [tests/test_association_media.py](../tests/test_association_media.py) | Read-only association of discrete committed event evidence to finalized recording segments, with independent synthetic frame and presentation evidence. |
| [experiments/event_retrieval.py](../experiments/event_retrieval.py), [tests/test_event_retrieval.py](../tests/test_event_retrieval.py), [tests/test_association_media.py](../tests/test_association_media.py) | Experimental evidence-window planning, bounded media-version checks, and managed verification of exact retrieval boundaries. |
| [experiments/event_consumption.py](../experiments/event_consumption.py), [tests/test_event_consumption.py](../tests/test_event_consumption.py) | Trusted internal selection and consumption of one verified span, with expiry, fresh authorization, managed media-version and boundary revalidation, and typed failure results. |
| [experiments/event_rendering.py](../experiments/event_rendering.py), [tests/test_event_rendering.py](../tests/test_event_rendering.py), [tests/test_association_media.py](../tests/test_association_media.py) | Experimental one-span FFV1 rendering with independent frame and timing verification and private publication after event and recording authorization. |
| [experiments/event_clips.py](../experiments/event_clips.py), [tests/test_event_clips.py](../tests/test_event_clips.py) | Read-only nominal logical clip descriptors, explicit gaps, and reauthorized, media-version-bound on-demand unit retrieval. |
| [experiments/yolox_adapter.py](../experiments/yolox_adapter.py), [experiments/run_yolox_trial.py](../experiments/run_yolox_trial.py) | Pinned local OpenCV Zoo YOLOX-S adapter with OpenCV DNN and explicit experimental ONNX Runtime CPU execution, plus equivalence and timed recording trials. |
| [experiments/nanodet_adapter.py](../experiments/nanodet_adapter.py), [experiments/onnx_cpu.py](../experiments/onnx_cpu.py) | Verified FP32 NanoDet through the trusted registry, with the same CPU session settings as YOLOX-S and model-specific preprocessing and decoding. |
| [scripts/recording_index.py](../scripts/recording_index.py) | Local SQLite catalog for both cameras, with trusted publication registration, inventory filters, timing updates, and offline and incremental reconciliation. |
| [scripts/recording_catalog.py](../scripts/recording_catalog.py) | Separate SQLite v2 reader for identity browsing, session-relative matching, and bounded coverage inspection. |
| [scripts/recording_media.py](../scripts/recording_media.py), [scripts/_recording_media_windows.py](../scripts/_recording_media_windows.py) | Authorized, handle-relative MP4 opening and segment-local seek planning. The native Windows helper opens and verifies children relative to the parent handle. |
| [scripts/recording_packet_seek.py](../scripts/recording_packet_seek.py) | Bounded FFprobe inspection over an authorized file descriptor and exact packet timestamp and keyframe resolution. |
| [scripts/recording_decoder.py](../scripts/recording_decoder.py), [scripts/_recording_media_process.py](../scripts/_recording_media_process.py) | Verify a decoded target PTS and SHA-256 frame hash. Share bounded child-process handling between FFprobe and FFmpeg. |
| [scripts/recording_http.py](../scripts/recording_http.py), [scripts/recording_http_ui/](../scripts/recording_http_ui/) | Loopback development HTTP session and segment browsing, and single-file byte-range delivery with a native browser player. |
| [scripts/live_hls.py](../scripts/live_hls.py), [experiments/authorized_live/](../experiments/authorized_live/) | Optional same-origin live delivery, restricted MediaMTX fixture configuration, and a signed-in experimental browser viewer. |
| [scripts/live_recording_index.py](../scripts/live_recording_index.py) | Background service for bounded publication notifications, prioritized live registration, startup recovery, and bounded shutdown. |
| [tests/test_ingest_cameras.py](../tests/test_ingest_cameras.py) | Standard-library unit tests for SYS-3 / NET-3 worker behavior, using mocks and synthetic inputs without physical cameras or credentials. |
| [tests/test_recording.py](../tests/test_recording.py) | Configuration, publication, capacity, and worker tests plus optional FFmpeg tests for playable segments, graceful finalization, and truncated-file rejection. |
| [tests/test_recording_faults.py](../tests/test_recording_faults.py) | Opt-in MediaMTX loopback tests for two recording workers, fault recovery, shutdown, restart, and storage-budget overshoot. |
| [tests/test_recording_metadata.py](../tests/test_recording_metadata.py) | Deterministic timestamp and parser tests plus optional generated H.264 experiments with FFmpeg and FFprobe. |
| [tests/test_recording_index.py](../tests/test_recording_index.py) | Temporary archive tests for SQLite durability, reconciliation, path safety, and structural MP4 validation. |
| [tests/test_live_recording_index.py](../tests/test_live_recording_index.py) | Temporary archive tests for migration, trusted evidence, loss recovery, queue and scan bounds, and shutdown. |
| [tests/test_recording_media.py](../tests/test_recording_media.py) | Disposable media-access and seek fixtures, generated H.264 replacement verification, and native filesystem safety tests. |
| [tests/test_recording_packet_seek.py](../tests/test_recording_packet_seek.py) | Deterministic timing and error cases, generated H.264 packet and anchor checks, and disposable handle and subprocess tests. |
| [tests/test_recording_decoder.py](../tests/test_recording_decoder.py) | Exact decoded target checks against continuous decode, including stream-copy segments, and subprocess and ownership regressions. |
| [tests/test_recording_http.py](../tests/test_recording_http.py), [tests/recording_http_browser.mjs](../tests/recording_http_browser.mjs) | Disposable HTTP security, range, ownership, and optional Chromium DevTools playback tests. |
| [experiments/live_loopback/](../experiments/live_loopback/), [experiments/live_hls/](../experiments/live_hls/), [tests/test_live_transport_comparison.py](../tests/test_live_transport_comparison.py) | Disposable synthetic live viewers and opt-in Windows measurements for WHEP and low-latency HLS, including the strict socket boundary. |
| [tests/test_live_hls_http.py](../tests/test_live_hls_http.py), [tests/test_authorized_live_integration.py](../tests/test_authorized_live_integration.py) | Deterministic authorized live HTTP boundary tests and opt-in MediaMTX and Chromium verification using a disposable recording archive. |
| [frontend/](../frontend/README.md), [experiments/application_http.py](../experiments/application_http.py) | React application shell and authorized Live workspace on the disposable same-origin loopback adapter, using independent live, recording, event and recipient grants. |
| [desktop/](../desktop/README.md), [tests/desktop_fixture.py](../tests/desktop_fixture.py), [tests/test_desktop_integration.py](../tests/test_desktop_integration.py) | Windows Tauri/WebView2 fixture, scoped native controls and automation, reuse of the marked two-camera and durable inbox checks, and client/backend lifecycle verification. |
| [tests/test_application_http.py](../tests/test_application_http.py), [tests/test_application_integration.py](../tests/test_application_integration.py) | Focused application session and grant checks, plus the opt-in combined Windows recording, inference, inbox and Chromium exercise. |
| [tests/test_relay_isolation_audit.py](../tests/test_relay_isolation_audit.py) | Opt-in installed-relay permission matrix, private-reference behavior, and credential exposure checks limited to disposable fixture processes and artifacts. |
| [README.md](../README.md), [.env.example](../.env.example), [.gitignore](../.gitignore), [requirements.txt](../requirements.txt) | Run instructions, tests and traceability; variable-name template with no camera credentials; exclusions for the private environment file, virtual environment, caches and recordings; dependency pin range `python-dotenv>=1.0,<2`. |

**Camera-local recovery.** FFmpeg reports progress about every 0.5 s and Python polls every 0.25 s. The watchdog allows 10 s for initial progress and 4 s without progress after startup. A child launch failure, child exit, progress reader startup or pipe failure, or watchdog timeout retries only the affected camera. Retry delays are 1, 2, 4, then 5 s, with a reset to 1 s after an attempt with at least 10 s of advancing video. Healthy workers report advancing frame counts every 30 s.

**Child cleanup and service shutdown.** Cleanup covers reader initialization and startup. Recording children get a graceful quit request over private stdin and up to 2 s to exit. If needed, cleanup falls back to force termination and waits up to 2 s, repeating once on timeout. Null mode goes directly to the existing force-termination path. Started readers own their pipes and have a 1 s join timeout. Ctrl+C and SIGTERM use the same shared stop path. Unconfirmed cleanup or an unexpected worker failure still stops the service with exit status 1.

**Recording lifecycle.** Each camera writes video-only MP4 with stream copy into a unique UTC-session-and-UUID directory under `.staging/`. The segment muxer targets 30 s on source keyframes. Publication requires a complete manifest row and evidence the writer moved to the next segment or exited. A bounded FFprobe check verifies H.264, positive duration, an initial key packet, the declared sample count, and that every video packet fits within the file and has no reported corruption. A same-volume rename publishes the segment under that camera's `finalized/` directory. Shutdown checks up to two remaining manifest entries. Unconfirmed files stay staged, including tails left by forced termination. Earlier sessions are preserved without automatic salvage or deletion. The packet checks can reject detectable truncation and structural corruption. They do not decode every recorded frame during production.

**Storage limits.** Recording is opt-in and requires an existing absolute local root outside the repository, a finite byte budget, and a free-space floor. Half the configured byte budget is reserved per camera. The guard counts staged and finalized data and checks directory availability and shared volume free space before launch and about once per second during capture. In the normal service, a camera pauses until restart when it reaches its allocation, observes the shared floor, or receives a recognized filesystem-full or quota error. Raw FFmpeg diagnostics stay out of logs. Recoverable directory and permission failures keep the existing camera-local backoff. A shared volume problem can affect both cameras. Polling and finalization can overshoot these thresholds, so budget headroom and keep the recording root on a private, unsynced volume. See [configuration](../README.md#enable-local-recording).

**Deferred capabilities.** Production authentication and live and historical deployment, LAN access, production rolling retention, capture-UTC calibration, audio, production inference and event workflows, the remaining application workspaces, and formal system verification remain open.

## 3. Implementation Checks and Historical Camera Testing

### P3 Phase 3E Increment 2B native network isolation diagnostics

**Verdict.** CONDITIONAL PASS for the Windows synthetic desktop development checkpoint. The predefined trial passed its sampled socket boundaries and the diagnostic mechanism passed its deterministic checks. The Increment 2A non-loopback established TCP observation remains unattributed and unresolved. The evidence does not identify the historical owner, peer, destination type or payload.

**NI-1 / NI-2 implementation.** [fixture_sockets.py](../tests/fixture_sockets.py) uses the existing psutil Windows TCP/UDP table with process-incarnation snapshots on both sides. A launched fixture PID is paired with its creation time. Descendants are followed through checked parent incarnations, and retired identities remain candidates for detecting exits and PID reuse. A stable different incarnation is excluded as unrelated. A changing or unavailable identity is marked ambiguous. For ownerless rows, only a loopback endpoint on a known fixture port provides a fixture association. A prohibited binding or established connection still fails when its owner is ambiguous. Malformed owned records fail closed. Address classes distinguish IPv4/IPv6 loopback, IPv4-mapped addresses, wildcard, private, link-local, public and unknown addresses.

The desktop launcher and CDP observer register their actual subprocesses, and the application-audit helper registers its browser, relay, publishers, and active recorder and detector processes. On an unexpected observation, the sampler immediately emits sanitized lifecycle stage, monotonic timestamp, transport, state, ports, address classes, executable, role and owner/parent incarnation evidence. For an attributed WebView2 process it can check the exact Network Service subtype flag through a PID-only WMI projection. Unavailable subtype evidence stays unclassified. The collector records no network payloads or full command lines. If an unexpected row has an exact peer, the address is saved only in a current-user-restricted temporary directory outside the checkout. The empty-directory ACL was verified on Windows. A deterministic test checked that a simulated exact peer appears only in the private artifact.

**NI-3 predefined execution.** [test_native_isolation.py](../tests/test_native_isolation.py) used the existing compiled Tauri automation and ordinary binaries, WebView2 159.0.4402.78, Python 3.12.2, psutil 7.0.0, MediaMTX 1.23.0 and the Windows synthetic FFmpeg fixture. It covered a fresh startup and sign-in, two-camera playback, warm re-entry, focus and grid, the same Camera 01 / Camera 02 / Camera 01 reconnects, durable notification presentation, route teardown and return, live grant revocation, logout, native close, fresh-profile relaunch, and ordinary-build startup and close. This focused diagnostic used the marked publishers and receipt fixture. Recorder and detector processes were inactive here; their continuity evidence remains in Increment 2A.

The sampler waited 250 ms between periodic reads and added explicit lifecycle checkpoints. It ran for 31.188 s, took 83 snapshots across 24 stages, and observed a maximum sample gap of 719 ms. It classified 1,429 owned socket rows and 79,217 ambiguous candidate rows across those snapshots. These counts include repeated observations of the same socket. Ownerless rows on a known loopback fixture port are included among the candidates, and an unresolved identity does not establish a fixture owner. The focused Chromium snapshots separately showed ownerless loopback TCP TIME_WAIT rows. Neither definite nor ambiguous rows in the native trial met the prohibited socket conditions. There were zero collection errors and no private peer artifact was created. The automation build exposed its scoped loopback debugger, and the ordinary-build comparison passed with no desktop listener. A transient connection between samples could go unobserved.

| Reconnect | Concealment ms | First fresh frame after relaunch ms | Sustained fresh from interruption ms | Obsolete observations / distinct frames | Max observed peer gap ms |
| --- | ---: | ---: | ---: | ---: | ---: |
| Camera 01 | 460 | 2,756 | 4,534 | 0 / 0 | 101.0 |
| Camera 02 | 161 | 2,765 | 4,287 | 0 / 0 | 100.3 |
| Camera 01 | 319 | 2,528 | 4,217 | 0 / 0 | 98.7 |

Both healthy feeds advanced at 1,000 ms against the existing experimental 5 s SYS-5 gate. The generated durable receipt became visible at 906 ms against the 30 s SYS-6 gate. Scoped generation access and revocation, live player teardown, logout, and the fresh-profile sign-in requirement passed. The additional Chromium run retained zero obsolete frames during all three reconnects and passed its strict socket snapshots and renderer fault test.

| Command | Result |
| --- | --- |
| py -B -m unittest discover -s tests -p test_fixture_sockets.py -v | 6 passed in 0.022 s. |
| py -B -m unittest discover -s tests -p test_native_isolation.py -v | 1 passed in 31.514 s with LAVN_RUN_NATIVE_ISOLATION=1. A fixture variable error in the initial 0.524 s setup occurred before any native process launched. One native diagnostic sequence was executed. |
| py -B -m unittest discover -s tests -p test_live_hls_http.py -v | 9 passed in 2.967 s. |
| py -B -m unittest discover -s tests -p test_application_http.py -v | 7 passed in 2.320 s. |
| py -B -m unittest discover -s tests -p test_application_integration.py -v | 2 timing tests passed, 1 representative opt-in skipped in 0.001 s. |
| py -B -m unittest discover -s tests -p test_live_generation.py -k test_chromium -k test_sg3_sg7 -v | 2 passed in 23.610 s with LAVN_RUN_SOURCE_GENERATION=corrected and Chromium configured. |

**NI-4 through NI-6 disposition.** This is Outcome A. No recurrence supplied evidence for a runtime or network-policy correction. The current synthetic checkpoint is suitable for a reviewed commit and focused workspace development, with formal network-isolation verification still tracking the historical incident. Runtime behavior, generation checks, Tauri configuration and WHEP remain at the accepted baseline. Syntax and whitespace checks passed. There were zero matched fixture processes, socket rows or disposable directories after the runs. This diagnostic-only increment reused the existing binaries and the prior full default regression evidence. Formal SYS-5, SYS-6, NET-3, SEC-2, Raspberry Pi and production verification remain open.

### P3 Phase 3E Increment 2A live source generation

**Checkpoint and cause.** Continued from the uncommitted Increment 2 worktree on `01c8101`. The prior React player concealed on the media element's `waiting` event, then let any subsequent decoded frame callback mark the same attempt Live. A callback could carry a frame buffered before interruption. The old HLS authorization gate did not identify the originating source generation. Both runtimes used that player and adapter.

**Fixed reproduction.** The matrix interrupted Camera 01, Camera 02, then Camera 01. Relaunch offsets after the harness observed concealment were 0, 400 and 150 ms. Fresh recovery required advancing markers from the replacement publisher. Independent frame callbacks on both elements and state mutation observations captured marked canvas rows from before the interruption until sustained recovery. The distinct-frame count de-duplicates full source and frame markers. Multiple samples can observe the same frame, including samples triggered by the peer. Concealment uses a renderer monotonic reference immediately before termination. Relaunch uses the controller's monotonic clock, and fresh-after-relaunch uses a renderer reference sampled immediately before starting the replacement. The measures have an observation and command-scheduling interval.

| Pre-correction runtime | Cycle / camera | Concealment ms | Relaunch from interruption ms | First fresh after relaunch ms | Obsolete observations / distinct frames |
| --- | --- | ---: | ---: | ---: | ---: |
| Chromium | 1 / 01 | 1,473 | 1,500 | 3,215 | 0 / 0 |
| Chromium | 2 / 02 | 3,189 | 3,641 | 2,367 | 0 / 0 |
| Chromium | 3 / 01 | 1,229 | 1,438 | 3,325 | 0 / 0 |
| WebView2 | 1 / 01 | 1,451 | 1,562 | 3,355 | 0 / 0 |
| WebView2 | 2 / 02 | 1,092 | 1,719 | 5,848 | 41 / 1 |
| WebView2 | 3 / 01 | 1,420 | 1,734 | 3,412 | 0 / 0 |

The decisive WebView2 cycle first re-presented the obsolete frame about 156 ms after concealment and continued to observe it for about 1.98 s. All marked baseline cycles completed in the 55.296 s run. Both test cases then errored when the observer attempted to serialize an array of DOM video elements for the cleanup check. The teardown observer was corrected before the final trial.

**Implemented relay boundary.** The application explicitly configures an authenticated IPv4-loopback MediaMTX 1.23.0 control listener using a credential distinct from publish and read credentials. The adapter uses only bounded GET requests for named path and muxer records. Ready and online lifecycle timestamps plus the RTSP source identity establish the path generation. A keyed opaque identifier binds the client's master request and camera-scoped HLS references to that generation. The on-demand muxer must be created after the path becomes ready and online, and the same muxer must bracket master delivery. When bootstrapping a muxer, the adapter discards the first master response and performs a verified fetch. MediaMTX binds the resulting private HLS session to the muxer instance. A per-camera generation check immediately before release and the existing independent authorization recheck reject stale in-flight responses. Unknown or regressing identity evidence fails closed. The earlier legacy HLS HTTP fixture retains its unguarded opt-in relay profile. [MediaMTX path lifecycle, v1.23.0](https://github.com/bluenviron/mediamtx/blob/v1.23.0/internal/core/path.go) · [HLS muxer](https://github.com/bluenviron/mediamtx/blob/v1.23.0/internal/servers/hls/muxer.go) · [HLS session binding](https://github.com/bluenviron/mediamtx/blob/v1.23.0/internal/servers/hls/session.go).

**Implemented client boundary.** A camera that loses trustworthy evidence clears the active HLS player and its media element. Pending status reads and HLS requests remain scoped to the application view. Callback closures belong to one player attempt, and callbacks from an obsolete attempt cannot change the UI. A transient buffering state requires a new status read before the same valid player can resume. Live requires increasing media time and presented frame count on the current, generation-authorized player. No publisher tags or image inspection enter the application code.

Relay lifecycle versions do not establish decoded capture UTC or an end-to-end content age. There is a snapshot-to-release interval, and previously released bytes cannot be recalled. Callback sampling cannot prove that every presentation was observed. Retaining on-demand muxers preserves the representative cold-entry conditions. Media timestamps, playlist sequence, player recreation, recorder and detector restarts, and HLS session IDs alone offered no verified source binding.

Automatic remuxing was considered because it can couple muxer creation to source readiness. It would keep both muxers active and change the cold-entry experiment. The selected on-demand design retains the existing 8 s aggregate upstream HLS deadline for control reads, bootstrap and media fetch. A separate, short deadline bounds any individual private control read.

The verified relay profile has continuous RTSP ingestion and on-demand HLS muxers. A dormant on-demand RTSP source requires another reader to start it before the generation check can pass. Relay profiles that can serve fallback media through a source transition remain outside this experiment.

| Final corrected runtime | Cycle / camera | Concealment ms | Relaunch from interruption ms | First fresh after relaunch ms | Sustained fresh from interruption ms | Obsolete observations / distinct | Max observed peer gap ms |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Chromium | 1 / 01 | 716 | 782 | 2,408 | 3,953 | 0 / 0 | 84.7 |
| Chromium | 2 / 02 | 222 | 656 | 2,469 | 3,754 | 0 / 0 | 100.0 |
| Chromium | 3 / 01 | 321 | 500 | 2,465 | 3,527 | 0 / 0 | 116.5 |
| WebView2 | 1 / 01 | 326 | 422 | 2,502 | 3,497 | 0 / 0 | 100.5 |
| WebView2 | 2 / 02 | 110 | 609 | 2,484 | 3,647 | 0 / 0 | 133.2 |
| WebView2 | 3 / 01 | 468 | 703 | 2,440 | 3,784 | 0 / 0 | 83.4 |

The final corrected matrix used `LAVN_RUN_SOURCE_GENERATION=corrected` and `py -B -m unittest discover -s tests -p test_live_generation.py -v`. All three cases passed in 37.455 s. All six reconnects showed zero obsolete marks after concealment and after recovery. During recovery, separate grants denied the interrupted camera's generation endpoint and permitted the peer's endpoint. Both runtimes passed the per-cycle socket audit and detached media cleanup check. Every observed first fresh frame was under 30 s from both publisher interruption and relaunch. These are synthetic NET-3 / VT-2 observations.

**Socket incident.** An earlier corrected matrix in 45.096 s showed zero obsolete markers across all six reconnects. Chromium passed its cleanup and socket gates. The WebView2 end-of-matrix sample failed its non-loopback established TCP assertion, and a separate late-callback case errored because its test fixture lacked the wait method. The connection's process role and peer were not retained by the original assertion. The strict criterion remains in force. The representative native trial passed its audit, and the later matrix passed three per-cycle audits per runtime after adding classified failure diagnostics and an aggregate fetch-deadline check. Those results leave the earlier connection unattributed.

The renderer and authorization fault case subsequently passed in 5.880 s with `py -B -m unittest discover -s tests -p test_live_generation.py -k test_sg3_sg7 -v`. It injected late old-player frames and a staged generation reply after route teardown, then checked scope revocation during a fresh reconnect. The relay tests rejected a blocked old playlist on release, an obsolete master, an old bound session and an older muxer after replacement. The application rechecked authorization at generation response release after revocation, replacement, server expiry and logout.

**Representative backend and application evidence.** Chromium ran the full synthetic application and two timing threshold cases with `LAVN_RUN_APPLICATION=1` in 115.731 s (3 passed). Native WebView2 ran the full desktop suite with `LAVN_RUN_DESKTOP=1` in 177.612 s (11 passed). Both sampled socket audits passed, and neither representative camera restart observed the previous marker after relaunch. The original healthy timing reference measures entry from an already-authenticated route change. Every expected receipt passed the 30 s experimental gate. The first two numbers in each playback timing cell are the individual first marks for Camera 01 and Camera 02, followed by both advancing.

| Runtime | Warm SYS-5 times ms, 5,000 ms gate | Cold first and combined ms | Slowest of five visible receipts ms, 30,000 ms gate | Detector admissions over 10 s |
| --- | --- | --- | ---: | --- |
| Chromium | 1,781 / 1,969 / 2,094 | 3,469 / 3,719 / 3,922 | 844 | 50 / 49 |
| WebView2 | 547 / 453 / 625 | 2,297 / 2,204 / 2,391 | 844 | 50 / 50 |

Chromium peaked at 1,587.4 MiB summed RSS over 92.83 s and averaged 46.5% of a logical core. WebView2 peaked at 951.8 MiB over 93.8 s and averaged 46.7% of a logical core. The native sources presented approximately 21 fps per feed over 2.03 s at 1920 × 1080. The native close took 938 ms. After it, both recorders indexed another segment, the two model hosts completed 103 and 102 additional inferences, and a new event created durable receipts in 125 and 156 ms. An authorized range of newly recorded media returned 206. Hardware decoding was not established.

**Commands and environment.** Windows 11 build 26300, Python 3.12.2, FFmpeg/FFprobe 9.1, MediaMTX 1.23.0, Node 24.22.0, Chromium 159.0.8154.113 and WebView2 159.0.4402.78. The workspace's existing MSVC Rust 1.101.0 toolchain rebuilt the two pinned Tauri executables. The browser and native executable variables are documented in the frontend and desktop instructions. The final corrected matrix and default suite ran serially.

| Command | Executed result |
| --- | --- |
| `npm.cmd --prefix frontend run typecheck` | Passed in 5.251 s. |
| `npm.cmd --prefix frontend run build` | Passed in 9.316 s, with existing dependency module-directive warnings. |
| `cargo fmt --manifest-path desktop/Cargo.toml -- --check` | Passed. |
| `cargo test --manifest-path desktop/Cargo.toml --locked --offline --features fixture-automation` | 2 passed, 0 failed or skipped. Build and link completed in 14.10 s. |
| `cargo clippy --manifest-path desktop/Cargo.toml --locked --offline --all-features --all-targets -- -D warnings` | Passed in 6.88 s. |
| `cargo build --manifest-path desktop/Cargo.toml --locked --offline --features fixture-automation` | Passed in 14.84 s. |
| `cargo build --manifest-path desktop/Cargo.toml --locked --offline` | Passed in 14.48 s. |
| `py -B -m unittest discover -s tests -p test_live_generation.py -v` | Final matrix and injected renderer fault test passed 3 of 3 in 37.455 s, with no skips. |
| `py -B -m unittest discover -s tests -p test_application_integration.py -v` | Chromium opt-in passed 3 of 3 in 115.731 s, with no skips. |
| `py -B -m unittest discover -s tests -p test_desktop_integration.py -v` | WebView2 opt-in passed 11 of 11 in 177.612 s, with no skips. |
| `py -B -m unittest discover -s tests -v` | 438 passed, 0 failed, 63 declared opt-in or platform skips in 468.110 s with Chromium configured and native opt-in disabled. |

Focused Windows discovery with `py -B -m unittest discover -s tests -p <pattern> -v` passed application HTTP 7 of 7 in 3.525 s, authorized HLS HTTP 8 of 8 in 3.138 s, legacy recording HTTP 14 of 14 in 10.127 s, React notifications 6 of 6 in 30.526 s, recipients 20 of 20 in 8.465 s, and the outbox 14 of 14 in 4.533 s. These focused checks preceded the additional aggregate-deadline assertion and authorization cases in final default discovery.

**Index and cleanup.** The final default run retained the 180-row, four-row-batch gate, registering live footage in 172.19 ms during the existing 150 ms held probe. The separate retention inventory traversed 40,320 files and rows in 202 pages over 12.406 s. Post-run inspection found zero matching fixture processes, sockets or newly created disposable fixture directories. Whitespace, change scope, JavaScript syntax and credential-pattern checks passed. The bundle scan found no raw RTSP URLs or fixture camera inventory.

| Criterion | Windows synthetic status |
| --- | --- |
| SG-1 | **PASS.** Fixed pre-correction matrix reproduced 41 obsolete observations of one distinct frame in WebView2. |
| SG-2 | **PASS in the pinned RTSP/HLS profile.** Source readiness, online identity and the verified muxer lifetime bind the media generation. |
| SG-3 | **PASS.** Old callbacks and delayed playlists or generation responses were rejected across replacement and uncertainty. |
| SG-4 | **PASS.** Zero observed obsolete presentation across the three final Chromium reconnects. |
| SG-5 | **PASS for the marker criterion.** Zero observed obsolete presentation across the three final WebView2 reconnects. |
| SG-6 | **PASS.** Correct fresh source, advancing marks and 1080p presentation returned after each interruption. |
| SG-7 | **PASS.** Peer-camera independence, grant and session rechecks, route teardown and media release were observed. |
| SG-8 | **PASS for the experimental gates.** Warm playback and all expected visible notifications passed in both representative trials. |
| SG-9 | **PASS.** Recorder, indexing, model, event, inbox and authorized historical retrieval continued through and after native closure. |
| SG-10 | **PARTIAL PASS.** Final sampled socket checks passed, and the earlier native non-loopback TCP observation remains unattributed. |

**Verdict.** PARTIAL PASS for Increment 2A. The Windows synthetic DT-8 recovery and lifecycle checks passed. Complete acceptance still requires identifying the owner of the earlier native non-loopback connection or establishing its origin with the classified socket diagnostics. Keep this follow-up scoped to the existing WebView2 fixture. HLS remains provisional. Formal SYS-5, SYS-6, NET-3, SEC-2, Raspberry Pi and production verification remain open.

### P3 Phase 3E Increment 2 Tauri/WebView2 desktop feasibility

**Verdict.** PARTIAL PASS for Windows synthetic feasibility. Native WebView2 satisfies the healthy Live-entry and notification gates and the sampled authorization and socket boundaries. An authorized camera can briefly present earlier publisher frames again after a restart. Production desktop use, Raspberry Pi and formal SYS-5 / VT-9, SYS-6 / VT-7 and SEC-2 / VT-8 verification remain open.

**Implemented.** Work started on clean `01c8101`. The standalone Windows executable loads the existing React build directly from the disposable application adapter. The Python fixture supplies its exact loopback origin and owns the backend and WebView2 user-data directory. The native shell uses Windows decorations and bounds the initial window to the available work area. It validates a canonical IPv4 loopback origin, checks local endpoint availability, and rejects cross-origin navigation, popups, downloads, and browser permission requests. Tauri has an empty capability list, no plugins, and no application IPC commands. The HTTP adapter continues to enforce its own host, origin, session, and per-resource checks.

**Toolchain.** Windows 11 build 26300, Ryzen 5 7520U, Visual Studio 2022 17.11.5, MSVC 14.41.34123, SDK 10.0.22621.0 available, and WebView2 159.0.4402.78. The user approved workspace-local rustup 1.29.4 from the Rust Project with Rust 1.101.0, Cargo 1.101.0, rustfmt 1.12.0, and Clippy 0.1.101 on the `x86_64-pc-windows-msvc` host. Tauri 2.13.1, tauri-build and tauri-codegen 2.8.1, tauri-runtime-wry 2.14.0, wry 0.58.3, and webview2-com 0.39.1 are recorded in [Cargo.lock](../desktop/Cargo.lock). The fixture used Node 24.22.0, npm 10.5.0, Python 3.12.2, SQLite 3.43.1, psutil 7.0.0, FFmpeg/FFprobe 9.1 and MediaMTX 1.23.0. Pillow 13.0.0 encoded the retained native HWND captures. [Build and launch procedure](../desktop/README.md).

**Automation boundary.** The ordinary build exposes no application-provided debugger. The automation build can enable a loopback CDP endpoint for an owned, disposable WebView2 process. The harness checks process ownership and socket binding before attaching to the existing native renderer. This reuses the independent DOM observer and avoids installing an external driver or adding an in-process testing plugin. The existing strict fixture audit still rejects non-local bindings and established non-local connections. Application session cookies remain HttpOnly and SameSite=Strict with a 180-second server expiry. Explicit logout invalidates the server-side session. Closing a window or deleting its profile can leave the server-side session valid until expiry. Previously delivered media and receipt bytes remain outside server revocation.

**DT-5 and DT-7 native timing.** Used two independently marked 1920 × 1080, 20 fps synthetic sources and the existing mediated HLS adapter. The later complete integration reached usable sign-in in 1.140 s. From sign-in, the cold first marked frames arrived at 4.907 s and 4.985 s, with both advancing by 5.047 s. During healthy Live re-entry, each first frame was observed at 515 ms and both advanced by 593 ms. Each healthy measurement met the 5 s SYS-5 / VT-9 gate. The earlier complete suite passed 11 of 11 in 177.335 s with 890 ms healthy and 5.266 s cold combined advancement.

**DT-6 notification timing.** Independent durable receipt inspection for the displayed recipient measured 218, 187, 125 and 156 ms for Camera 01, and 141 ms for Camera 02. The corresponding visible WebView2 presentations arrived at 796, 750, 656, 515 and 313 ms. All five met the 30 s SYS-6 / VT-7 experimental gate. Ten durable receipts across all authorized recipients were observed in 94–218 ms. The focused cases exercised transport acceptance without durable receipt, transient outage and authorized recovery, genuinely new receipts, bounded presentation slots, and revocation and stale responses across a route change, logout and principal replacement.

**DT-8 recovery limitation.** The affected tile hid its presentation 1.468 s after interruption and first rendered a fresh marker 3.313 s after restarting the publisher. The peer remained active. During recovery there were 29 additional probe observations carrying the previous publisher's marker while the affected tile was marked Live. This counts observations, which can repeat the same frame. The earlier complete run did not see any such observations. Recovery timing counts the replacement marker, and the evidence only partially demonstrates sustained stale-frame concealment during restart.

**DT-7 resources and DT-9 backend continuity.** Native playback presented 43 frames per camera over 2.065 s each, or 20.82 fps at 1920 × 1080. Hardware decoding was not established. Over 95.98 s the Tauri/WebView2 tree peaked at 1,012.8 MiB RSS, 4,177 handles and seven processes, averaging 45% of one logical core. Summed RSS can count shared memory more than once. Each detector admitted 51 frames over ten seconds against the existing 40–60 fixture gate. The actual window and its WebView2 processes exited in 469 ms. After closure the backend generated and persisted another confirmed event and independently observed its two durable receipts at 109 and 140 ms. Each recorder published and indexed another segment, each model host completed 114 additional inferences, and an authorized range from a new segment returned HTTP 206. A new profile required fresh authentication.

**DT-3 sampled socket audit.** The application had one loopback listener and the relay had two. The only desktop listener in the automation run was CDP, and the ordinary executable had no listener in the native boundary test. The integrated audit found loopback TCP connections for the desktop, adapter, detector readers, publishers, recorders and relay, with zero observed wildcard listeners or established external connections. WebView2 resource timing entries stayed on the application origin. The desktop launch and observer use only the fixture's HTTP origin, disposable profile path and local CDP port. The existing media fixture still passes synthetic RTSP credentials to its separate FFmpeg children in process arguments, which a local process inspector can see.

**Native evidence.** [Sign-in window](evidence/phase-3e-desktop/native-window.png), [Live workspace with marked synthetic frames and authorized notifications](evidence/phase-3e-desktop/native-live.png). Early capture used a display-based method and was discarded. Retained images use the owned window handle with physical-pixel sizing. The interrupted run's two owned fixture directories were removed after the process ownership check.

| ID | Windows synthetic result |
| --- | --- |
| DT-1 | **PASS.** Approved workspace-local MSVC Rust installation, locked Tauri builds and actual WebView2 launches. |
| DT-2 | **PASS.** Existing React build, native caption and controls, and responsive layouts at emulated viewports of 1440, 1366, 960 and 390 CSS px, including the narrow notification control. |
| DT-3 | **PASS in sampled scope.** Approved-origin navigation, denied popups and native-command attempt, ordinary build with no listener and automation with a single loopback listener. |
| DT-4 | **PASS.** WebView2 session attributes, sign-out, expiry, principal replacement, independent live, recording, event and recipient scopes, and active grant revocation. |
| DT-5 | **PASS.** Independently marked 1080p feeds visibly advanced and the restricted principal only displayed its authorized feed. |
| DT-6 | **PASS.** Five expected durable presentations, outage scrubbing and recovery, new receipt distinction, queued revocation, and removal on logout and expiry. |
| DT-7 | **PASS for the experimental gates.** Both feeds advanced within 593 ms on healthy entry and all notices appeared within 796 ms. Cold startup and resource samples are recorded separately. |
| DT-8 | **PARTIAL PASS.** Native minimize, restore, close, relaunch, startup failure, focus and route teardown worked. Previously buffered frames from the interrupted camera briefly reappeared during restart. |
| DT-9 | **PASS.** Both recorders and detector hosts progressed after native closure. A new event and two durable receipts were committed before the client relaunched. A new authorized recording range returned 206. |
| DT-10 | **PASS.** Native builds, focused and default regression suites, whitespace and scope checks, credential-pattern scan, evidence review, and owned fixture teardown. |

**Verification commands for DT-10.** The native and default discovery runs used the existing toolchain with FFmpeg, FFprobe and MediaMTX on the process PATH. The native run used `LAVN_RUN_DESKTOP=1`; the default run used `LAVN_TEST_BROWSER` pointing at Chromium 159.0.8154.113 with native opt-in disabled. The initial restricted-shell media-range and notification observer checks were repeated after restoring access to the installed tools. Application HTTP passed 6 of 6 in 2.311 s and the Chromium React notification checks passed 6 of 6 in 25.361 s.

| Exact command | Result |
| --- | --- |
| `npm.cmd --prefix frontend run typecheck` | Passed in 6.518 s. |
| `npm.cmd --prefix frontend run build` | Passed in 9.078 s with the existing dependency-level `use client` warnings. |
| `cargo fmt --manifest-path desktop/Cargo.toml -- --check` | Passed. |
| `cargo test --manifest-path desktop/Cargo.toml --locked --offline --features fixture-automation` | 2 passed, 0 failed, 0 skipped. Compile and link finished in 4.29 s. |
| `cargo clippy --manifest-path desktop/Cargo.toml --locked --offline --all-targets --all-features -- -D warnings` | Passed in 2.39 s. |
| `cargo build --manifest-path desktop/Cargo.toml --locked --offline --features fixture-automation` | Passed in 9.47 s on the final incremental build. |
| `cargo build --manifest-path desktop/Cargo.toml --locked --offline` | Passed in 7.42 s on the final incremental build. |
| `py -B -m unittest discover -s tests -p test_desktop_integration.py -v` | 11 passed, 0 failed, 0 skipped in 175.275 s. |
| `py -B -m unittest discover -s tests -p test_desktop_integration.py -k test_dt3 -k test_dt4 -v` | 2 passed, 0 failed, 0 skipped in 10.478 s. Verified HttpOnly from an API-path document URL and actual browser cookie expiry with a three-second fixture Max-Age, in addition to the injected server-clock expiry case. |
| `py -B -m unittest discover -s tests -v` | 434 passed, 0 failed, 61 declared skips in 455.763 s. Includes 11 native opt-in skips, plus the existing 50 opt-in and platform skips. |
| `py -B -m unittest discover -s tests -p test_application_integration.py -v` | 3 passed, 0 failed, 0 skipped in 116.620 s with `LAVN_RUN_APPLICATION=1` and Chromium configured. Both feeds advanced in 625 ms on healthy entry, and the slowest authorized notice appeared in 875 ms. |

The default run included the application HTTP and Chromium notification checks, historical and mediated HLS HTTP tests, recipient and outbox checks, and the existing timing-threshold cases. The unchanged live-index sample registered footage in 166.47 ms while holding the existing 150 ms probe, with 180 old rows and a four-row batch. The retention regression traversed 40,320 files and rows over 202 pages in 12.125 s.

**Cleanup and exposure checks.** The native and browser harnesses checked owned client shutdown, recorder and reader exit, relay and observer closure, worker joins and removal of disposable profiles and stores. The post-run inspection found zero matching fixture processes, socket rows or newly created fixture directories. The working-tree whitespace, scope and credential-pattern checks passed. The Vite assets contained no fixture camera inventory strings or RTSP URLs, and both retained captures were visually checked for synthetic evidence and blank credential inputs.

**Next bounded increment.** Reproduce the older-source presentation across a fixed series of marked reconnects, then test a source-generation boundary through the existing HLS path that keeps the affected tile concealed until fresh frames arrive. Retain the warm-entry and receipt gates. The separate WHEP wildcard UDP finding remains open and HLS remains provisional.

### P3 Phase 3E Increment 1A application integration correctness correction

**Checkpoint.** Work continued from the uncommitted Increment 1 application at `1c0fff8`. The independent review reported 65 passing tests, five browser-dependent skips and zero failures, and identified two conditions for acceptance. Those results describe the reviewed checkpoint.

**AC-1 reproduction and AC-2 through AC-5 correction.** Against the existing built React application, the retained Chromium recovery assertion failed in 4.227 s. Both the Recent Activity drawer and the global notification panel recreated their row for the same durable receipt after the inbox returned from an unavailable response. The surfaces shared the same rendering cause in `frontend/src/main.tsx`. Each mounted surface now retains up to eight anonymous numbered slots during temporary unavailability. The UI removes the slots' text, camera and receipt attributes, and new-presentation markers. The bounded in-memory identity window retains keys only. A fresh authorized snapshot restores known receipts in existing slots. It flags a genuinely new receipt within that window, and omits rows withheld by current permissions. A first snapshot after mounting or signing in is treated as an existing list. There is no cross-surface or cross-session exactly-once guarantee.

The workspace removes obsolete presentation state on logout, expiry, or principal replacement. Route changes synchronously cancel the previous polling scope before the next one starts. The data path still uses sequential staged and fresh inbox reads, the same deadlines and recovery backoff, and the existing durable stores and authorization. The browser experiment holds actual authorized response bytes to exercise stale responses across staged revalidation, principal replacement, route teardown, and logout. An independent SQLite read checks durable receipt identities. The application fixture verifies exactly eight anonymous slots per surface when ten receipts exist in the durable store.

**AC-6 timing gates.** `tests/application_loopback.py` now enforces experimental SYS-5 / VT-9 at five seconds for each first marked frame and the simultaneous observation of both advancing feeds. The healthy route-entry condition and the host timing reference are preserved. The cold HLS sample is reported separately. The SYS-6 / VT-7 gate checks every expected authorized receipt at 30 seconds from its associated confirmation. Exact monotonic nanoseconds are emitted before refusal, and missing observations have explicit diagnostics. Deterministic cases in `tests/test_application_integration.py` reject one-nanosecond violations for either camera, the combined observation, and an individual late receipt among timely receipts.

**AC-7 final two-camera trial.** With `LAVN_RUN_APPLICATION=1` and local Chromium configured, `py -B -m unittest discover -s tests -p test_application_integration.py -k test_two_camera -v` passed 1/1 in 113.279 s. The Windows 11 build 26300 host used a Ryzen 5 7520U, Python 3.12.2, FFmpeg/FFprobe 9.1, MediaMTX 1.23.0, Node 24.22.0, and Chromium 159.0.8154.113. Both 1080p20 sources were marked and independently verified in Chromium. The recorder, catalog, 10 s detector admission gate, scripted model host, event persistence, and separate historical grants ran concurrently.

| Check | Final observation | Experimental result |
| --- | --- | --- |
| SYS-5 / VT-9 healthy Live entry | Front Door `515000000 ns`, Driveway `515000000 ns`, both advancing `594000000 ns` from the warm route action | Passed all three measurements against `5000000000 ns` |
| Cold HLS from sign-in | Front Door 4.906 s, Driveway 2.500 s, both advancing 4.969 s | Reported separately |
| SYS-6 / VT-7 receipt presentation | Front Door `469000000`, `344000000`, `812000000`, and `687000000 ns`. Driveway `531000000 ns` | Passed every expected receipt against `30000000000 ns` |
| Continuity and isolation | 50 distinct detector frames per camera in 10 s against 40–60. Both indexed two recordings and one additional recording each during a 29.972 s held event write lock. Exact historical access returned `206` with the expected MP4 bytes. | Passed the unchanged fixture checks |
| Recovery and revocation | Front Door concealed in 1.391 s and returned with a fresh marker in 3.234 s after relaunch. Driveway's players, recorder and detector advanced independently. Revocation removed protected presentation in 406 ms. | Passed the fixture checks |

The durable oracle counted ten receipts across recipient scopes, and Chromium observed the five expected presentations in the active scope. The recorded sample covered 150 session requests and 300 inbox requests in 95.742 s, with peak control concurrency of one. Chromium peaked at 1,284 MiB and averaged 35.4% of one core over 95.17 s. The socket audit found only loopback application and relay listeners and loopback established connections in the inspected fixture processes. Route, logout, media handle release and fixture teardown checks passed.

**AC-8 focused regressions.** The final `npm.cmd --prefix frontend run typecheck` passed in 4.734 s and `npm.cmd --prefix frontend run build` passed in 7.103 s, including type checking. `node --check tests/notification_browser.mjs` passed. Each table entry used `py -B -m unittest discover -s tests -p <pattern> -v` with the existing Windows media tools and local Chromium configured. The timing unit command used `-p test_application_integration.py -k test_sys`.

| Pattern or filter | Passed | Failed | Skipped | Duration |
| --- | ---: | ---: | ---: | ---: |
| `test_application_notifications.py` on the final build after resumption | 6 | 0 | 0 | 45.180 s |
| `test_application_http.py` | 6 | 0 | 0 | 2.036 s |
| `test_notification_browser.py` | 9 | 0 | 0 | 16.049 s |
| `test_event_recipients.py` | 20 | 0 | 0 | 6.106 s |
| `test_event_notifications.py` | 14 | 0 | 0 | 4.548 s |
| `test_recording_http.py` | 14 | 0 | 0 | 8.132 s |
| `test_live_hls_http.py` | 7 | 0 | 0 | 2.596 s |
| `test_application_integration.py -k test_sys` | 2 | 0 | 0 | 0.001 s |

The first corrected browser-suite draft ran five tests in 22.218 s, with four passes and one fixture error on the second login. Chromium evaluated the form submission in a shared script context where the temporary input binding already existed. The fixture now scopes each form evaluation locally. The original row-identity assertion remains in the browser suite. An initial `-k timing` filter selected no tests, and `-k test_sys` selected both intended threshold checks. The legacy WHEP listener result remains separately recorded under Increment 1.

On the final build, `py -B -m unittest discover -s tests -v` passed 434 of 484 tests in 465.766 s with zero failures and 50 declared skips. This run included Chromium and the strengthened focused notification tests. The unchanged 180-row indexing gate measured 167.37 ms live registration with a 150 ms held probe. Diff whitespace, test syntax, and the scan for credential-bearing RTSP literals and fixture camera names in the public bundle passed. The isolated trial and default discovery finished before the session interruption. The recovered logs and build timestamps established which checks ran against the final revision. After the resumed Chromium run, the cleanup check found zero matching fixture processes and zero newly created disposable fixture directories. The verification logs were retained as evidence.

**Remaining scope.** The delivery distinction is bounded by the active surface and its recent authorized snapshot window. Formal SYS-5 / VT-9, SYS-6 / VT-7, SEC-2 / VT-8, target hardware measurements, and Raspberry Pi verification remain open. The Increment 1A checkpoint preceded the [desktop feasibility trial](#p3-phase-3e-increment-2-tauriwebview2-desktop-feasibility).

### P3 Phase 3E Increment 1 integrated application shell and authorized Live workspace

**Implemented.** The desktop-first React workspace has an experimental sign-in, two-camera Live grid, zone filters, camera focus, recent receipt drawer, and global notifications. Events, Playback, Cameras, and Settings are route foundations. Camera focus and navigation detach unneeded HLS players. The server attaches friendly camera labels and zones only to authorized responses and retains canonical fixture identities for authorization. Stream state follows presented frames, and the player conceals the video during a stall or retry. Resolution and observed playback cadence come from the media element. The application reports recording status, daily totals, storage, and system health as unavailable because it has no trusted interface for those observations.

**Boundary.** The adapter serves the known routes and hashed Vite assets from one loopback origin. It reuses the existing origin and host protections, eight-handler limit, mediated HLS and managed MP4 ranges. A 180 s HttpOnly, SameSite=Strict cookie scoped to `/api/` maps to a trusted principal. Live, recording, event scope, and recipient grants are independent. Camera lists, catalog queries, media releases, and inbox snapshots resolve current policy server-side. The browser uses one sequential poll loop with 600 ms success and 800 ms failure intervals and a one-second client budget. An inbox read has its own one-second server socket deadline and a per-session slot. The browser validates a second authorized inbox read for the same session view before displaying receipts. Already released bytes cannot be recalled.

**Starting checkpoint and focused regression.** The worktree was clean at `1c0fff8`, the separate Phase 3D browser notification commit. The initial shell lacked the media tools on PATH. Restoring the Windows user tool paths also required putting the current Node executable ahead of an older installer copy. The following `py -B -m unittest discover -s tests -p <pattern> -v` runs record the working-toolchain results and the recent focused application run. The first restricted-shell indexing attempt timed out. With the media tools available, the original 180-row, four-row-batch gate passed twice with 167.70 ms and 172.06 ms live registration during its unchanged 150 ms held probe.

| Pattern | Conditions | Passed / total | Failed | Skipped | Duration |
| --- | --- | ---: | ---: | ---: | ---: |
| `test_event_recipients.py` | Pre-change recipient suite | 20 / 20 | 0 | 0 | 7.218 s |
| `test_event_notifications.py` | Pre-change outbox suite | 14 / 14 | 0 | 0 | 4.537 s |
| `test_notification_browser.py` | Chromium enabled | 9 / 9 | 0 | 0 | 16.686 s |
| `test_live_hls_http.py` | Authorized HLS HTTP | 7 / 7 | 0 | 0 | 2.864 s |
| `test_authorized_live_integration.py` | `LAVN_RUN_AUTHORIZED_LIVE=1` | 2 / 2 | 0 | 0 | 227.491 s |
| `test_live_loopback.py` | `LAVN_RUN_LIVE=1`, legacy WHEP experiment | 3 / 4 | 1 | 0 | 190.912 s |
| `test_recording_http.py` | Chromium enabled | 14 / 14 | 0 | 0 | 8.098 s |
| `test_live_recording_index.py` | Working Windows media toolchain | 13 / 13 | 0 | 0 | 7.281 s |
| `test_application_http.py` | Shared-session, protected camera labels, and exact range isolation | 6 / 6 | 0 | 0 | 2.151 s |

**Default discovery on the final revision.** `py -B -m unittest discover -s tests -v` passed 426 of 476 tests in 465.767 s with zero failures and 50 declared opt-in or platform skips. Local Chromium was enabled and application opt-in was unset. The unchanged 180-row indexing gate measured 167.08 ms live registration during its 150 ms held probe. The retention inventory still traversed 40,320 files and rows over 202 pages in 15.953 s. The preceding passing application build also passed 426 of 476 in 459.917 s with 50 skips.

The legacy WHEP strict listener test observed six non-loopback Chromium UDP bindings and failed its zero-binding assertion. The application uses the separately tested mediated HLS transport. The WHEP test and its threshold are unchanged.

**Build and integrated Windows evidence.** On Windows 11 build 26300 with a Ryzen 5 7520U, Python 3.12.2, SQLite 3.43.1, FFmpeg/FFprobe 9.1, MediaMTX 1.23.0, Node 24.22.0, Chromium 159.0.8154.113 and HLS.js 1.7.5, `npm.cmd --prefix frontend run build` passed strict type checking and Vite build. The lockfile was exercised with `npm.cmd --prefix frontend ci --ignore-scripts --offline --cache <local-cache>`. Repeating the final build matched all seven artifact SHA-256 hashes. The final static bundle scan found no fixture camera names. The client bundle emitted dependency-level `use client` directive warnings. The opt-in command `py -B -m unittest discover -s tests -p test_application_integration.py -v` passed 1/1 in 116.984 s on the final build with `LAVN_RUN_APPLICATION=1` and `LAVN_TEST_BROWSER` set to local Chromium. The two 1920 × 1080, nominal 20 fps publishers had independently decoded advancing frame markers. The existing recorder, indexer, detector readers, scripted trusted model host, event confirmation, outbox and recipient workers ran in the same disposable fixture.

| Measure | Conditions and sample | Observed | Experimental status |
| --- | --- | --- | --- |
| Server and application startup | One run, adapter initialization, browser navigation to enabled sign-in, sign-in submission to active session | 16 ms, 485 ms, 93 ms | Observed |
| SYS-5 / VT-9 cold HLS | First visible marked frame after sign-in with both publishers active and fresh HLS muxers | Front Door 4.484 s, Driveway 4.625 s, both 4.625 s | Observed separately |
| SYS-5 / VT-9 healthy HLS | One return to Live while already authenticated, both recorders and readers running, HLS muxers recently active | Front Door 765 ms, Driveway 656 ms, both 765 ms against 5 s | Partially demonstrated |
| SYS-6 / VT-7 | One active recipient, five independently observed confirmed-event rows | Front Door 375, 359, 719 and 594 ms. Driveway 344 ms. All within 30 s | Partially demonstrated |
| NET-3 / VT-2 recovery | Stop and restart only the Front Door publisher after verifying both recorders | Affected feed concealed after 3.156 s. First fresh, replacement-marked frame 2.375 s after publisher relaunch. Peer advanced, with the same recorder and detector processes | Partially demonstrated |
| SEC-2 / VT-8 | Revoke the active mismatched session's live and event scopes, then invalidate the principal | Visible video and receipts cleared in 281 ms. Invalidated, expired and obsolete sessions denied | Partially demonstrated |

Timings used one host monotonic clock and reflect the first independent browser observation after the relevant action. The receipt oracle verified ten durable receipts across scopes. The selected active recipient presented five rows, exactly once each, within 344–719 ms. Confirmation-to-outbox registration peaked at 16 ms, fanout registration at 140 ms, transport acceptance at 250 ms, and durable receipt observation at 265 ms. HTTP authorization preceded DOM presentation. Playback authorization used separate grants. The exact-recording session discovered one recording, received a managed MP4 `206` for `bytes=0-7`, and received denials for other recordings and live feeds.

The detector admitted 49 distinct frames per camera in 10 s with the browser active, against the preserved 40–60 frame gate. Both cameras indexed two recordings each and one additional recording each during a 30.156 s held event-database write lock. The scripted hosts continued to process frames. Synthetic verification leaves model accuracy, source capture age, physical-network recovery, and Raspberry Pi capacity open.

**Lifecycle and resources.** Chromium's process tree peaked at 1,267.4 MiB resident memory, 7,210 handles, and 18 processes over 95.88 s. Average accumulated CPU was 41.2% of one core. A separate 10 s backend sample with event collection enabled took 20 measurements across the Python process, relay, publishers, recorders, and detector readers. It peaked at 344.2 MiB combined resident memory and averaged 76.4% of one core. In 96.251 s the browser observed 146 session and 294 inbox requests with one concurrent control read at peak. Focus reduced mounted players from two to one and preserved the zone filter and keyboard focus on return. Leaving Live detached both players and cleared their media buffers. The non-Live workspace made zero live or inbox requests during the 0.9 s closed-panel check. Opening the global panel resumed authorized receipt polling. Logout removed protected content. The socket sample found only loopback listeners and loopback established connections among the audited fixture processes. The integrated test checked relay and Chromium shutdown, reader and recorder termination, worker joins, socket closure, and temporary storage removal. An observer process from a failed draft was separately reaped.

The post-run check found zero matching processes and zero temporary fixture directories created during the final run. One older Chromium fixture-profile directory predated the final run and had no matching live process. Its ownership was unverified and it was left in place.

**Draft findings.** Earlier attempts exposed a stylesheet CSP omission, an observer response larger than its line buffer, Chromium discovery UDP bindings without the established HLS fixture flags, and an incomplete media-element teardown. The final run used the scoped stylesheet policy, bounded observer summary and shutdown, existing browser media isolation options, and explicit player source cleanup. One publisher-restart draft briefly presented advancing frames carrying the previous publisher's marker. Recovery timing requires the replacement marker. Application start was moved before recorder launch for the cold sample so the existing early-receipt and detector gates retained their original windows. The previous passing run, before moving the friendly labels behind server authorization, took 114.341 s. It observed both feeds in 875 ms warm and 4.844 s cold, and all five visible receipts within 844 ms.

**Visual evidence.** The attached concept image was unavailable, so the implementation follows the approved written espresso, amber, and glass specification. Chromium layout checks and screenshot inspection covered [1440 × 900](evidence/phase-3e/live-1440x900.png), [1366 × 768](evidence/phase-3e/live-1366x768.png), [960 × 760](evidence/phase-3e/live-960x760.png), and [390 × 844](evidence/phase-3e/live-390x844.png). The two desktop layouts retain the activity drawer. The narrower layouts keep the global notification control and collapse the drawer. The mobile capture uses reduced motion and transparency. The player surfaces have no backdrop blur. All screenshots use marked synthetic footage.

**Prerequisites at the Increment 1 checkpoint.** The Windows trial used the existing FFmpeg/FFprobe, MediaMTX, Node and Chromium tools. WebView2 159.0.4402.78, Visual Studio C++ build tools and Windows SDK headers were present. Cargo and rustc were unavailable on PATH and in the default user installation. Native compatibility was deferred to Increment 2 above. [Frontend build and trial commands](../frontend/README.md) and [Tauri Windows prerequisites](https://v2.tauri.app/start/prerequisites/#windows).

### P3 Phase 3D Increment 3 authorized browser notification presentation

**Traceability and scope.** SYS-6 / VT-7 uses the confirmed-event decision as the timing reference and expects the user to receive a notification within 30 seconds. SEC-2 / VT-8 concerns authentication and local privacy. This experiment observes a rendered in-app notification in a disposable, local Chromium session. Human acknowledgment, production authentication, production notification presentation, external delivery and formal verification remain open. [Approved project blueprint, PDF pages 13, 22 and 26](_ELEC490_Group1_ProjectBlueprint.pdf)

**Read and session boundary.** The existing recipient service supplies a read-only snapshot of at most eight newest durable inbox receipts in row-ID order. It verifies the authenticated context, inbox binding, receipt bytes and canonical committed event, and uses the event's camera for the current camera and event decision. Explicit event or camera denials filter rows. Policy uncertainty produces a redacted unavailable response. A disabled or unknown recipient receives no protected data. The snapshot includes the canonical confirmation key and camera name. It never scans for backfill after filtering the page. Production history and retention remain open.

The loopback harness reuses the bounded recording HTTP listener and origin checks and serves only the disposable notification routes. The trusted fixture exchanges a synthetic bearer grant for an opaque 180 s HttpOnly, SameSite=Strict cookie scoped to notification routes. A valid session maps to one recipient context and a non-authorizing view identifier. Requests supply no recipient, camera or notification selector. Historical and live privileges use independent contexts. Protected responses use no-store. The only browser persistence during the test is the browser-managed session cookie in its disposable profile.

**Presentation and revocation.** A 600 ms polling loop stages an authorized read and makes a second current read for the same session view before changing the DOM. A single request lifetime spans the two sequential HTTP operations and is capped at one second. Errors clear content and use an 800 ms backoff. The browser discards obsolete generations and removes data when the active snapshot no longer permits it. Stable keys identify at most eight DOM items, and text uses `textContent`. Transport acceptance cannot become a notification because the server reads only the durable receipt table. The release boundary is the last current server snapshot before serialization. The controlled test revoked access while an authorized first response was staged and before the second authorization. Previously authorized bytes remain outside the server's control once released. Browser paint and network release can occur at different times. Timing uses the host monotonic clock for each independent visible DOM observation.

The listener caps handlers at eight, permits one inbox operation per session, rejects foreign origins and closes the request socket at its one-second deadline. Protected payloads are capped at 8 KiB. The deadline bounds the socket and client wait. A synchronous callback that ignores it may retain its handler slot until it returns. Tests use bounded callbacks and account for shutdown.

**Baseline and initial checks.** Work began on clean `4245d14`. Before editing, recipient and outbox suites passed 20/20 in 5.833 s and 14/14 in 3.967 s. The indexing gate passed in 4.696 s with 172.82 ms registration during the existing 150 ms held probe. The first HTTP draft unnecessarily created a recording catalog and failed fixture initialization in four cases. The notification listener now opens without a recording index. The first successful Chromium and HTTP run passed 7/7 in 12.757 s. It observed a 656 ms grant-revocation removal and a 16 ms session-invalidation removal in the controlled active-browser cases.

The initial two-camera trial failed in 95.627 s because A's four displayed rows were added a second time during recovery. The panel now wipes the text and identity attributes and hides the list on temporary unavailability, preserving only anonymous empty rows that can be reused after a fresh authorized result. Explicit session invalidation and authentication denial discard the rows. The duplicate-presentation assertion was retained, and the focused recovery test verifies both the wiped state and row reuse. The expanded focused HTTP and Chromium suite passed 9/9 in 19.386 s with 672 ms and 15 ms observed removal in the grant and in-flight session cases.

**Final live rerun.** The isolated two-camera run passed in 101.856 s. The independently predeclared active browser matrix was A for the four Camera 01 confirmations and B for the one Camera 02 confirmation. Every expected key was seen in a visible DOM row with the matching camera and exactly one row addition. Neither session presented the other camera's keys. Independent inbox inspection verified ten receipts. A and C received the four Camera 01 events, B and C received the Camera 02 event, and disabled D received none. The focused Chromium run separately verified the A, B, C and D matrix in four isolated sessions. An event-specific exclusion filtered C's denied event in the HTTP matrix. A transport-accepted notification without an inbox receipt stayed invisible in Chromium.

| Active recipient | Expected camera confirmations | Observed visible confirmations | Confirmation-to-visible, by confirmation sequence |
| --- | --- | --- | --- |
| A | Camera 01 #1–#4 | Camera 01 #1–#4 | 797, 719, 578, 391 ms |
| B | Camera 02 #1 | Camera 02 #1 | 703 ms |

| Timing, same-run host monotonic observations | Samples | Minimum | Median | Maximum |
| --- | ---: | ---: | ---: | ---: |
| Confirmation to observed outbox registration | 5 | 0 ms | 0 ms | 31 ms |
| Confirmation to observed recipient-work registration | 5 | 31 ms | 63 ms | 218 ms |
| Confirmation to inbox receipt for the active sessions | 5 | 94 ms | 141 ms | 343 ms |
| Confirmation to authorized final HTTP release | 5 | 313 ms | 672 ms | 735 ms |
| Inbox receipt to first observed visible row | 5 | 297 ms | 484 ms | 656 ms |
| Authorized HTTP release to first observed visible row | 5 | 31 ms | 62 ms | 93 ms |
| Confirmation to first observed visible row | 5 | 391 ms | 703 ms | 797 ms |
| Observed interval between successful poll starts | 291 | 609 ms | 625 ms | 797 ms |
| HTTP handler entry to authorized response release | 586 | 0 ms | 0 ms | 47 ms |

A 0 ms result indicates two observations in the same timer tick. The HTTP observation is the server release checkpoint. Chromium separately receives and validates the staged response and the fresh authorization response. In the controlled queued case Chromium held the staged bytes while the DOM stayed empty. The live DOM measurement uses host time after independent visibility inspection, so no browser clock is subtracted from a Python clock. There were no late or missing expected presentations. The largest successful response was 335 bytes across 586 responses and 588 inbox requests. A Chromium point sample found 12 processes and 765,759,488 aggregate resident bytes, which can count shared memory more than once.

The unchanged detector gate admitted 50 frames per camera in 10 s. Each recorder had one launch and continued publishing and indexing. The fixture consumed 228 valid model results on Camera 01 and 226 valid results plus one scripted failure on Camera 02. At least one presentation per camera was observed while the event was open and before its first finalized MP4 existed. Strict decoding, authorized historical 206, unauthenticated 401, the reciprocal session-isolation checks, and integrity and foreign-key checks on seven fixture databases passed.

**Windows regressions.** The final notification browser suite passed 9/9 in 19.386 s. Recipient delivery passed 20/20 in 6.555 s, notification outbox 14/14 in 4.221 s, confirmation 11/11 in 0.003 s, persistence 10/10 in 1.602 s, catalog 13/13 in 4.016 s, historical HTTP 14/14 in 8.122 s, the existing Chromium artifact suite 7/7 in 29.744 s and sequential playback 7/7 in 73.948 s. Default discovery passed 420 of 469 tests in 462.713 s with 49 declared skips. The skips comprise 44 opt-in cases and five platform or privilege cases. The unrun platform cases are **NOT VERIFIED**. The unchanged 150 ms catalog query budget interrupted the cooperative SQL test at 157.0 ms, and the full indexing gate registered live footage in 172.19 ms during the unchanged 150 ms held probe. These runs used Windows build 26300 with AMD Ryzen 5 7520U, Python 3.12.2, FFmpeg/FFprobe 9.1, MediaMTX 1.23.0, Chromium 159 and Node 24.22.0.

The checkout passed Python and JavaScript syntax, whitespace, credential-pattern, scope and staging checks. Disposable browser observers and HTTP listeners stopped. Cleanup found no matching fixture roots, Chromium profiles, browser or driver instances, relay or native media processes.

**Reproduction.** Use local FFmpeg, FFprobe, MediaMTX and Node on PATH and set `LAVN_TEST_BROWSER` to the installed Chromium executable. Run the browser-notification loopback separately from default discovery. Logs are in the local temporary `lavn-browser-notification` directory. The Chromium observer uses DevTools for test control and DOM inspection. Notification updates use same-origin HTTP.

```powershell
py -B -m unittest discover -s tests -p test_live_recording_index.py -k test_large_archive_yields_to_live_notifications_and_uses_bounded_work -v
foreach ($suite in 'notification_browser','event_recipients','event_notifications','event_confirmation','event_persistence','recording_catalog','recording_http','event_browser','event_sequence') {
    py -u -B -m unittest discover -s tests -p "test_$suite.py" -v
}
$env:LAVN_RUN_EVENT_CONFIRMATION = '1'
$env:LAVN_RUN_BROWSER_NOTIFICATIONS = '1'
py -u -B -m unittest discover -s tests -p test_event_loopback.py -k browser_notification_presentation -v
Remove-Item Env:LAVN_RUN_EVENT_CONFIRMATION, Env:LAVN_RUN_BROWSER_NOTIFICATIONS
py -u -B -m unittest discover -s tests -v
```

| Criterion | Windows synthetic evidence |
| --- | --- |
| BN-1 | **PASS.** Existing recipient and outbox suites passed. The only runtime integration is the read-only snapshot interface. The event store, outbox schemas, transport behavior and production files remain intact. |
| BN-2 | **PASS.** Unauthenticated, invalid, expired and invalidated sessions receive no protected data. Genuine recording and notification cookies fail at the other service's access boundary. |
| BN-3 | **PASS.** The HTTP and Chromium matrix proves camera, recipient and event isolation. Forged selectors fail closed. A disabled recipient and a denied event produced no visible disclosure. |
| BN-4 | **PASS.** Real Chromium visibility and stable key checks matched separately verified inbox rows. Transport acceptance without a receipt produced an empty browser view. |
| BN-5 | **PASS.** Repeated polling produced no duplicate additions. Recovery reused scrubbed rows, and a deliberately delayed former-session response could not restore old content. |
| BN-6 | **PASS.** Revocation before the staged update's final check kept the key out of the DOM. Focused removal was observed at 672 ms for grant revocation and 15 ms for in-flight invalidation. |
| BN-7 | **PASS.** Poll scheduling, handler and per-session concurrency, request timeout, response bytes, snapshot size and shutdown used explicit bounds. Blocked callback and malformed-size cases exercised those limits. |
| BN-8 | **PASS.** All five expected active-browser presentations were independently visible within 797 ms of confirmation. Inbox receipt, release and presentation observations used the host monotonic clock. |
| BN-9 | **PASS.** Both recorders and inference hosts advanced. Early notification presentation preceded finalization. Strict decode, SQLite verification and historical authorization passed. |
| BN-10 | **PASS.** Focused, isolated live and full Windows regression passed with declared skips. Integrity, scope, syntax, socket closure and disposable cleanup checks passed. |

**Scope and limitations.** Browser code and DevTools observers are disposable fixtures. Snapshot pressure can temporarily hide data, and the client keeps no production history. The two-second removal target applies to the controlled active browser. Browser suspension, human acknowledgment, external notifications and production session management remain open. Production capture UTC remains unknown. NET-2 stays at 5 ± 1 fps, RM-7 stays PARTIAL PASS, NanoDet and HLS remain provisional, and production automatic retention deletion stays disabled. Target deployment and the production playback architecture remain open.

**Files and next step.** `experiments/event_recipients.py` adds the bounded read-only inbox interface. `tests/notification_http_fixture.py` and `tests/notification_panel.js` implement the disposable HTTP and browser boundaries. `tests/notification_browser_fixture.py`, `tests/notification_browser.mjs` and `tests/test_notification_browser.py` verify the focused cases. `tests/event_notification_browser_loopback.py`, `tests/event_recipient_loopback.py` and `tests/test_event_loopback.py` independently observe the live matrix. The overall verdict is **PASS for synthetic Windows feasibility**. The next reviewed step is a disposable local application-shell integration that exposes existing notification and historical views under a shared sign-in flow with separate resource grants.

### P3 Phase 3D Increment 2A authorization failure semantics correction

**Independent finding and reproduction.** Increment 2 passed its original focused and live checks, but independent review reproduced a silent omission. With A and C authorized, A's policy raised an exception while C could still be evaluated. The old Boolean helper treated A as denied. The source became `accepted` on its first attempt, and SQLite recorded a one-recipient expansion with only C pending. Replay after policy recovery reused that incomplete expansion. The new deterministic reproduction failed on the original code in 0.077 s with the same persisted result.

**Targeted correction.** `experiments/event_recipients.py` now distinguishes exact allow and deny results, unavailable evaluation when policy raises, and invalid evaluation when a response is malformed. Fan-out commits only if every candidate's decision is resolved. A definitive denial may exclude a candidate, including when it leaves a valid empty set. Unavailability or invalid policy returns a normal bounded source retry before any expansion or recipient work is written. The canonical source key, committed recipient set and recipient-specific delivery keys still govern replay and prevent retroactive additions.

At dispatch and immediately before inbox publication, only exact allow permits progress. Explicit denial still suppresses delivery. Unavailable and invalid decisions take the existing retry path, using the original three-attempt budget and 100 and 200 ms delays. Exhaustion is terminal failure when the inbox establishes that there is no receipt. An unreadable inbox can leave the final disposition ambiguous. Previously recorded receipt evidence is reconciled before any new transport handoff. Recipient reads return no content for every non-allow result. The correction changes no SQLite schema, capacity policy, fairness rule or production path.

**Focused Windows evidence.** `tests/test_event_recipients.py` covers a single and complete policy outage, a malformed response after an allowed candidate, valid zero-recipient resolution, source and recipient exhaustion, failure after transport preparation, inaccessible receipt evidence, and an abrupt process exit after the source persisted an authorization retry. Recovery preserved the same canonical key and produced exactly one local inbox receipt each for A and C. The existing tests for definitive revocation, cross-camera isolation, prior receipt reconciliation, capacity deferral and retry fairness still run.

| Focused suite | Passed | Duration |
| --- | ---: | ---: |
| Recipient delivery | 20/20 | 5.644 s |
| Notification outbox | 14/14 | 3.845 s |
| Event confirmation | 11/11 | 0.005 s |
| Event persistence | 10/10 | 2.048 s |
| Event association | 8/8 | 0.154 s |
| Event retrieval | 11/11 | 1.187 s |
| Recording catalog | 13/13 | 3.759 s |
| Historical HTTP | 14/14 | 8.180 s |

**Recovered verification.** The recipient loopback and default Windows discovery both completed before the usage interruption. The recovered logs report 1/1 in 98.758 s for the isolated loopback and 411 of 459 passed in 421.069 s for default discovery with 48 declared skips. The skips were 43 opt-in cases and five platform or privilege cases. Unrun capabilities are **NOT VERIFIED**. The default suite used the unchanged 150 ms catalog-query budget and assertions. Its cooperative interruption measured 156.0 ms, and the indexing gate observed live registration at 166.81 ms during the 150 ms held probe. No implementation changes followed these runs. A fresh recipient suite on resumption passed 20/20 in 5.874 s. Syntax, whitespace, staging, credential-pattern and preserved-file hash checks passed. The cleanup check found no matching disposable databases, browser profiles, drivers, relay or native media processes.

In the isolated rerun the unchanged 10 s detector gate admitted 50 frames per camera. All eight expected inbox receipts matched the original matrix. There was one intentional retry and one explicit publication-time suppression. Each camera had a receipt while its event remained open and before its first finalized MP4 existed. The seven healthy first-attempt receipts took 62–172 ms from confirmation, with a 125 ms median. The intentional retry arrived at 281 ms, and all eight receipts had a 133 ms median. Both recorders remained at one launch, indexed throughout the fixture, and retained strict decode and historical access behavior. All seven fixture databases passed integrity and foreign-key checks. The host used Windows build 26300 with Python 3.12.2, SQLite 3.43.1, FFmpeg/FFprobe 9.1, MediaMTX 1.23.0, Chromium 159 and Node 24.

**Reproduction.** On Windows put local FFmpeg, FFprobe, MediaMTX and Node on PATH, and set `LAVN_TEST_BROWSER` to the installed Chromium executable. The live synthetic recipient trial runs separately from default discovery. Logs are in the local temporary `lavn-recipient-auth-correction` directory.

```powershell
py -B -m unittest discover -s tests -p test_event_recipients.py -k initial_fanout_policy_outage -v
foreach ($suite in 'event_recipients','event_notifications','event_confirmation','event_persistence','event_association','event_retrieval','recording_catalog','recording_http') {
    py -u -B -m unittest discover -s tests -p "test_$suite.py" -v
}
$env:LAVN_RUN_EVENT_CONFIRMATION = '1'
$env:LAVN_RUN_EVENT_RECIPIENTS = '1'
py -u -B -m unittest discover -s tests -p test_event_loopback.py -k authorized_recipient_receipts -v
Remove-Item Env:LAVN_RUN_EVENT_CONFIRMATION, Env:LAVN_RUN_EVENT_RECIPIENTS
py -u -B -m unittest discover -s tests -v
```

| Criterion | Reassessment after the correction |
| --- | --- |
| RN-1 | **PASS.** Event-store schemas and production code are unchanged. Existing event persistence, recipient compatibility and historical HTTP tests passed. |
| RN-2 | **PASS.** A single uncertain decision and a complete outage leave the expansion unresolved. Recovery commits precisely A and C, and definitive denials can still produce a resolved partial or empty expansion. |
| RN-3 | **PASS.** Invalid or unavailable authorization yields no protected read or publication. The independent inbox matrix found no unintended receipt. |
| RN-4 | **PASS.** Explicit revocation still suppresses work without reactivation and leaves unaffected recipients operational. |
| RN-5 | **PASS.** Policy failure uses retry rather than suppression. Exhaustion preserves failure or ambiguity according to receipt evidence, and legitimate durable receipts remain accurate. |
| RN-6 | **PASS.** Policy retries consume the existing three-attempt budget. Capacity deferral, due-work fairness and existing resource limits passed their regressions. |
| RN-7 | **PASS.** All eight expected receipts were observed within 281 ms of confirmation in the isolated synthetic rerun. |
| RN-8 | **PASS.** Both cameras had an open-event receipt before their first finalized MP4. |
| RN-9 | **PASS.** Process restart recovered the persisted authorization retry with the original keys and one receipt per authorized recipient. Recording, indexing, inference and strict decode continued. |
| RN-10 | **PASS.** Focused and default regression, the isolated loopback, database integrity, scope and cleanup passed with the declared skips. |

**Overall verdict.** PASS for Increment 2A in the verified Windows synthetic scope. Previously committed incomplete expansions retain their original recipient set and need separate review if they exist. Formal SYS-6 / VT-7 and SEC-2 / VT-8 verification and the existing project constraints remain in effect. Increment 3 is pending independent engineering review.

### P3 Phase 3D Increment 2 authorized local recipient notification delivery

**Traceability.** SYS-6 and VT-7 require user delivery within 30 seconds of the confirmed-event decision. This experiment times independently observed durable receipt in a disposable local inbox. SEC-2 and VT-8 address authentication and local data privacy. Independent camera and event grants, denied reads and authorized publication exercise related controls in the synthetic service boundary. Human acknowledgment, browser presentation, external delivery and formal SYS-6 / VT-7 and SEC-2 / VT-8 verification remain open. [Approved project blueprint, PDF pages 13, 22 and 26](_ELEC490_Group1_ProjectBlueprint.pdf)

**Architecture and compatibility.** The existing outbox worker supplies the canonical confirmation key to the local fan-out adapter. The adapter resolves camera and provenance from the validated committed event. One transaction in a separate versioned disposable ledger records the authorized candidate set, including an explicit zero-recipient decision. The adapter accepts source work after that transaction commits. Confirmation plus the immutable recipient ID form a validated `<32 hex>:confirmed/<32 hex>` delivery identity. A duplicate registration uses the original set even after the registry changes. Ledger initialization requires a fresh v2 source and binds its file identity, an existing collector run and the inbox namespace for explicit resumption. The v1 and v2 event-store schemas and recording index stay unchanged. Separate stores add local transactions and independently inspectable receipt evidence.

**Authorization and outcomes.** The trusted in-process registry owns active status, explicit camera grants, and independent event grants or exclusions. Its opaque recipient contexts carry no recording, clip or streaming permission. Missing, malformed or failing authorization is fail-closed. Transport preparation receives only the trusted delivery identity and runs outside transactions and registry locks. Current authorization is checked on each attempt and again under the same registry lock that orders grant changes and the inbox commit. One short bounded local inbox transaction makes publication durable. A denied recipient-facing read returns no payload or event metadata. The 77-byte fixture payload contains only the confirmed-event kind and canonical confirmation key. On restart the trusted caller supplies current grants for the same inbox namespace. The registry has no cross-process live grant synchronization.

The durable states are pending, reserved, retry, transport accepted, received, suppressed, failed and ambiguous. Transport acceptance precedes the separate inbox commit. A worker first inspects the intended inbox when recovering an interrupted attempt. Durable evidence can reconcile a legitimately received notification after revocation without redispatch or disclosure. Unavailable receipt evidence can leave a terminal ambiguous outcome. Suppressed deliveries stay terminal when access returns. Candidate enrollment is fixed on initial registration for this experiment. These policies are experimental subscription semantics.

**Bounds and fairness.** The deterministic pre-fix test admitted new work throughout three eight-item batches and reproduced starvation of an eligible source retry. Both workers now alternate lanes when new and scheduled work are eligible. The scheduled lane preserves its deadline and existing backward wall-clock recovery. The registry and fan-out are capped at eight recipients, pending recipient work at 64 rows, each worker batch at eight items and transport concurrency at one per ledger. The source receives a typed admission deferral when the ledger is full and can retry after capacity returns. A completed deferral refunds the reserved source attempt because it admitted no work. A process interruption before the refund can still consume a reservation. Normal attempts retain the three-attempt ceiling and 100 and 200 ms retry delays. The payload cap remains 96 bytes, SQLite lock waits are bounded at 50 ms per connection, and idle polls wait 50 ms. Transport receives a cooperative 500 ms deadline. Shutdown waits up to one second and reports an unfinished worker. The worker retains its exclusive slot until the callback returns or the process exits.

**Fault verification.** Focused tests injected an abort during fan-out insertion and killed a separate process on either side of its commit. Source replay reused the committed pair keys. Reservation loss, SQLite contention, temporary unavailability, accepted transport with no receipt, lost acknowledgment after durable receipt, ambiguous inbox access, exhaustion and capacity deferral were exercised. An earlier test draft accidentally reused the pre-crash virtual time for the second child and therefore never reached the next eligible attempt. The controlled clock now advances according to the saved schedule. Tests also exercised malformed inputs, a mismatched inbox owner, policy errors and disabled, camera-revoked and event-revoked grants. With an uncooperative transport, grant mutation and new registration still completed and shutdown reported that the callback was active.

**Initial two-camera evidence.** The first isolated trial passed in 101.600 s with eight independent inbox receipts, one predeclared temporary failure followed by a successful retry and one suppression after transport acceptance. Both cameras had an authorized receipt while the event was open and before their first indexed recording. All eight expected receipts arrived within 390 ms of confirmation. The seven first-attempt receipts ranged from 63 to 390 ms with a 218 ms median. Both recorders, indexing and inference continued. Historical ranges returned 206 for the separate authorized recording session and 401 without it.

| Confirmation, by camera and sequence within trial | Expected inboxes | Observed inboxes |
| --- | --- | --- |
| Camera 01 #1 | A, C | A, C |
| Camera 01 #2 | A | A |
| Camera 01 #3 | C | C |
| Camera 01 #4 | A, C | A, C |
| Camera 02 #1 | B, C | B, C |

Recipient A grants camera 01, B grants camera 02, C grants both and D is disabled. The predeclared exceptions exclude C from camera 01 #2, revoke A before inbox publication for camera 01 #3, and restore A for the next event. A's first camera 01 delivery is the separate intentional retry. D received zero notifications, and every observed receipt matched the matrix.

**Final two-camera rerun.** The rerun passed in 101.415 s with the same eight receipts, one suppression and one intentional retry. Each camera had an open event with a durable inbox receipt before its first finalized MP4 was visible in the disposable recorder directory. The HTTP check rejected notification contexts as recording grants, rejected an exact recording grant as a notification grant and confirmed socket closure. Both recorders used one launch, admitted 50 detector frames each in the instrumented 10 s window, and indexed another recording each while the event database was write-locked. Model result counts were 230 valid results on camera 01 and 226 valid results plus one scripted failure on camera 02. The fixture passed strict decode of its four primary and two contention-phase exports. Integrity and foreign-key checks passed on the event store, recipient ledger, recording index and four inboxes.

| Confirmation-relative observation, final rerun | Samples | Minimum | Median | Maximum |
| --- | ---: | ---: | ---: | ---: |
| Observed event and outbox commit | 5 | 0 ms | 16 ms | 16 ms |
| Observed recipient-work commit | 5 | 31 ms | 78 ms | 109 ms |
| Recipient dispatch that led to receipt | 8 | 93 ms | 141 ms | 266 ms |
| Transport acceptance checkpoint | 8 | 94 ms | 141 ms | 266 ms |
| Independently observed inbox receipt | 8 | 110 ms | 156.5 ms | 281 ms |
| Healthy first-attempt inbox receipt | 7 | 110 ms | 141 ms | 203 ms |

| Recipient and camera | Receipt samples | Minimum | Median | Maximum |
| --- | ---: | ---: | ---: | ---: |
| A, camera 01 | 3 | 140 ms | 141 ms | 281 ms |
| B, camera 02 | 1 | 110 ms | 110 ms | 110 ms |
| C, camera 01 | 3 | 172 ms | 188 ms | 203 ms |
| C, camera 02 | 1 | 141 ms | 141 ms | 141 ms |
| D and all other pairs | 0 | — | — | — |

Timing used the same-run monotonic clock. A 0 ms measurement means both observations fell within a timer tick. The deliberate retry was dispatched 110 ms after its first attempt and its inbox receipt was observed 281 ms after confirmation. The sampled pending peak was two. The fixture's shared Python process reached 52,117,504 resident bytes and 28 threads during sampled registration. These samples include recording supervision, collection, model hosts and workers. Abrupt-process recovery tests use deterministic scheduling evidence and are outside the confirmation-relative timing sample.

**Focused verification.** The pre-change 180-row indexing gate passed in 5.188 s, with 187.74 ms live registration during the unchanged 150 ms held probe. Existing notification, confirmation, persistence, association and retrieval suites passed 12/12, 11/11, 10/10, 8/8 and 11/11 before editing. After editing the same focused discovery commands passed recipient delivery 13/13 in 5.019 s, notification 14/14 in 4.252 s, confirmation 11/11 in 0.005 s, persistence 10/10 in 1.650 s, association 8/8 in 0.208 s, retrieval 11/11 in 1.406 s, recording catalog 13/13 in 4.369 s and historical HTTP 14/14 in 8.562 s.

**Full Windows regression.** Default discovery passed 404 of 452 tests in 488.499 s. The 48 declared skips comprised 43 opt-in cases and five Windows privilege or platform cases. The unrun platform cases are **NOT VERIFIED**. The cooperative SQL query interrupted in 157.0 ms with the unchanged 150 ms catalog budget and original assertions. The indexing gate also passed with 172.22 ms live registration during the 150 ms held probe. The host ran Windows build 26300, AMD Ryzen 5 7520U, Python 3.12.2 with SQLite 3.43.1, FFmpeg/FFprobe 9.1, MediaMTX 1.23.0, Chromium 159 and Node 24.

The first strengthened opt-in stopped in 33.246 s before confirming any events. The existing 10 s detector gate measured 34 and 33 admissions against its 40–60 assertion. The isolated rerun passed at 50 admissions per camera with the same gate and native deadlines.

**Additional regressions and cleanup.** The existing confirmation, notification and persistence loopbacks passed 3/3 in 274.131 s. Python syntax, tracked and new-file whitespace, credential-pattern and scope checks passed. The final diff leaves the v1/v2 event store and production recorder, index, authorization and retention files untouched. The historical playback socket closed, recorder and relay children exited, and no matching disposable fixture directories or browser, driver or native media processes remained.

**Reproduction.** Use Windows with local FFmpeg, FFprobe, MediaMTX and Node on PATH and `LAVN_TEST_BROWSER` pointing to Chromium. Keep the live experiments separate from default discovery. Logs are under the local temporary `lavn-recipient` directory.

```powershell
py -B -m unittest discover -s tests -p test_live_recording_index.py -k test_large_archive_yields_to_live_notifications_and_uses_bounded_work -v
py -u -B -m unittest discover -s tests -p test_event_recipients.py -v
py -u -B -m unittest discover -s tests -p test_event_notifications.py -v
foreach ($suite in 'event_confirmation','event_persistence','event_association','event_retrieval','recording_catalog','recording_http') {
    py -u -B -m unittest discover -s tests -p "test_$suite.py" -v
}
py -u -B -m unittest discover -s tests -v
$env:LAVN_RUN_EVENT_CONFIRMATION = '1'
$env:LAVN_RUN_EVENT_RECIPIENTS = '1'
py -u -B -m unittest discover -s tests -p test_event_loopback.py -k authorized_recipient_receipts -v
Remove-Item Env:LAVN_RUN_EVENT_RECIPIENTS
$env:LAVN_RUN_EVENT_NOTIFICATIONS = '1'
$env:LAVN_RUN_EVENT_PERSISTENCE = '1'
py -u -B -m unittest discover -s tests -p test_event_loopback.py -k notifications_dispatch -k confirm_clear -k persist_and_replay -v
Remove-Item Env:LAVN_RUN_EVENT_CONFIRMATION, Env:LAVN_RUN_EVENT_NOTIFICATIONS, Env:LAVN_RUN_EVENT_PERSISTENCE
```

| Criterion | Synthetic Windows evidence |
| --- | --- |
| RN-1 | **PASS.** Existing v1 and v2 suites pass with their original SQL definitions. A new ledger rejects a source with historical events, and resumption requires the same paired store. |
| RN-2 | **PARTIAL PASS on the original code.** Pair keys and committed expansions survived interruption, but the independent review found that policy uncertainty could freeze an incomplete recipient set. Increment 2A records the correction. |
| RN-3 | **PASS.** The independent inbox matrix matches the expected camera and event grants. Malformed policy results, unavailable policy, mismatched inboxes and unauthorized recipient contexts fail closed. |
| RN-4 | **PASS.** Camera, event and active-state revocations prevent later receipt or reads. Revocation ordered after transport acceptance and before publication suppressed A while C continued. |
| RN-5 | **PARTIAL PASS on the original code.** Separate durable inbox rows and terminal outcomes were established, but policy uncertainty could be recorded as suppression. Increment 2A distinguishes those outcomes. |
| RN-6 | **PASS.** Both lanes progress with eligible competing work. Future due times, backward-clock recovery, capacity deferral, bounded batches, attempt limits and cooperative shutdown are tested. |
| RN-7 | **PASS.** All eight expected inbox receipts were within 281 ms of confirmation on the final run. The seven healthy first-attempt receipts were within 203 ms. |
| RN-8 | **PASS.** Each camera had an authorized open-event receipt before its first finalized MP4 existed. The recipient pipeline has no association, clip or playback dependency. |
| RN-9 | **PARTIAL PASS on the original code.** Recording, indexing, inference, strict decode and historical HTTP authorization continued. Original restart tests preserved receipts, but replay could not restore the recipient omitted by the independent authorization fault. |
| RN-10 | **PASS.** Integrity and foreign-key checks passed across seven fixture databases. Focused, default and opt-in regressions passed after the unchanged detector gate rerun. Shutdown, socket closure, cleanup, scope, syntax and whitespace checks passed. |

**Implementation files and limitations.** `experiments/event_notifications.py` adds fair due-work selection and explicit admission deferral. `experiments/event_recipients.py` adds the registry, paired ledger, local transport boundary and isolated inboxes. `tests/test_event_notifications.py` and `tests/test_event_recipients.py` cover fairness and fault injection. `tests/test_event_loopback.py` and `tests/event_recipient_loopback.py` run the two-camera receipt oracle. A trusted process must load current registry permissions before resuming. Receipt recovery is specific to the idempotent disposable inbox. Pending work is bounded, and historical rows accumulate until the fixture is removed. Forced cancellation of callback code, browser presentation and production delivery remain open.

**Independent review verdict on Increment 2.** PARTIAL PASS for Windows synthetic feasibility because unresolved authorization could suppress or omit an intended recipient. Increment 2A records the correction and its verification. Production capture UTC remains unknown. NET-2 stays at 5 ± 1 fps, NanoDet remains a provisional experimental model, RM-7 remains PARTIAL PASS and production automatic retention deletion stays disabled. HLS remains the provisional live transport. Production playback architecture remains undecided pending Raspberry Pi profiling.

### P3 Phase 3D Increment 1 durable local notification registration and delivery

**Requirement and measurement.** The approved blueprint's SYS-6 requirement says the system must notify the user within 30 seconds of event confirmation. VT-7 calls for timestamps at confirmation and delivery and requires generation and delivery within that interval. This experiment measures the confirmation decision's monotonic time, the collector's first monotonic observation after the registration transaction committed, worker dispatch and local test-sink acceptance. Sink acceptance is the endpoint of this experiment. Actual receipt by a user and formal SYS-6 / VT-7 remain open. Monotonic values are compared only within the same fixture run. The worker uses UTC wall time only for persisted retry scheduling and releases an implausibly far-future retry after a backward clock change. No measured time represents camera capture UTC. [Approved project blueprint, PDF pages 13, 22 and 26](_ELEC490_Group1_ProjectBlueprint.pdf)

**Registration and compatibility.** A new disposable store explicitly created with `EventStore(path, notifications=True)` uses experimental schema v2. It adds a confirmation-keyed outbox and a work-selection index. The initial event row and pending row commit together in the same SQLite transaction. The key is the existing canonical `<event-id>:confirmed` and stays stable through retry and restart. Exact replays, closures and administrative recoveries use existing event semantics. A normal writer reopening v2 continues registration automatically. Existing v1 stores keep their original behavior, and an attempt to enable notifications on one is rejected. There is no migration or historical backfill. The recording index uses its existing schema.

**Dispatch and privacy.** The local worker has one sink call in flight per disposable database, enforced by a process-released file lock, and processes up to eight items per batch. A committed reservation consumes one of three attempts. Retry delays are 100 and 200 ms after failed attempts. Interrupted reservations remain eligible after their saved delay, including a 300 ms delay before resolving an interrupted final attempt as failed. Before invoking the sink the worker commits and releases the SQLite transaction. Pending, in-flight, retry, accepted and failed states are durable, and a bounded batch reports whether work remains. The call receives a 500 ms monotonic deadline and stop event. The owner can wait at most one second in the shutdown helper. A synchronous sink that ignores them can retain the worker slot until it returns or the process ends. An ambiguous final attempt reports failure, regardless of whether a recipient accepted it.

The fixed payload contains the event-confirmed kind and canonical idempotency key, capped at 96 bytes. Only the trusted local sink receives it. The prototype has no external provider, HTTP notification route, user-supplied instructions or media dependency. A future user-facing delivery adapter must verify the authenticated recipient's event and camera grants before sending any metadata and again after retries or recipient changes. The idempotent fixture proves duplicate suppression for that fixture after ambiguous sink acceptance. Arbitrary external delivery guarantees remain open.

**Healthy two-camera trial.** The synthetic Windows loopback passed in 98.198 s initially and 98.037 s on the final run with recording-index integrity checks. Each run committed five confirmations and accepted all five at the local sink on the first attempt. Each camera had one acceptance while the event was open and before that camera's first finalized recording. The final measurements below began at the event confirmation decision.

| Stage | Minimum | Median | Maximum |
| --- | ---: | ---: | ---: |
| Confirmation to observed durable registration | 0 ms | 0 ms | 16 ms |
| Confirmation to test-sink acceptance | 47 ms | 63 ms | 94 ms |
| Worker dispatch to test-sink acceptance | 15 ms | 31 ms | 32 ms |

The Windows monotonic clock made some short commit observations indistinguishable at its measured resolution. The initial run's worst confirmation-to-acceptance result was 110 ms. The final sampled pending and in-flight queue peaked at two and ended at zero. Payloads were 77 bytes and the v2 event database was 49,152 bytes. Sink-time process samples reached 51,908,608 resident bytes and 25 threads, including the collector, models and other fixture threads. The two cameras admitted 49 and 50 detector frames in the 10 s instrumented interval. The test consumed 231 positive or negative model results from camera 1 and 227 from camera 2, plus one intentionally failed result from camera 2. Both recorders stayed up, four primary and two contention-phase exports decoded strictly and authenticated historical ranges returned 206 while unauthenticated requests returned 401.

**Failure and recovery evidence.** Focused tests killed disposable processes at the confirmation transaction boundary and during delivery, including after a separate local sink transaction accepted the key. Replaying after restart preserved the key and yielded one logical acceptance in that sink. Injected clocks verified the 100 and 200 ms retry delays, deadline overrun, the interrupted final attempt and a backward wall-clock jump. SQLite busy results before reservation and after sink acceptance preserved recoverable work. A controlled uncooperative sink allowed a second event transaction to commit, retained the worker slot, and made the one-second shutdown report unfinished work before the test released it. In a separate contended phase of the final live trial each recorder published another indexed export while the event database was write-locked. The existing collector retry and replay then completed in 127.3 ms. Both the event database and recording index passed integrity and foreign-key checks.

**Focused Windows regression.** The pre-change 180-row indexing gate passed in 4.547 s and registered live footage in 172.26 ms during the unchanged 150 ms held probe. Before editing, confirmation, persistence, association and retrieval passed 11/11, 10/10, 8/8 and 11/11. After editing, individual `py -u -B -m unittest discover -s tests -p test_NAME.py -v` runs passed notification 12/12 in 3.404 s, confirmation 11/11 in 0.005 s, persistence 10/10 in 1.562 s, association 8/8 in 0.162 s, retrieval 11/11 in 1.168 s, recording catalog 13/13 in 3.950 s and historical HTTP 14/14 in 9.070 s. Verification used Windows build 26300, AMD Ryzen 5 7520U, Python 3.12.2 with SQLite 3.43.1, FFmpeg/FFprobe 9.1, MediaMTX 1.23.0, Chromium 159 and Node 24.

**Full Windows regression.** Unittest discovery passed 389 of 436 tests in 435.633 s. The 47 declared skips were 42 opt-in cases and five platform or privilege cases covering Windows handle sharing, symlinks and a POSIX-only path. These platform cases are **NOT VERIFIED** here. The unchanged catalog query budget was 150 ms and the cooperative SQL interruption measured 156.0 ms with the original assertions. The default indexing gate also passed with 173.35 ms live registration during a 150 ms held probe.

**Legacy loopbacks and static checks.** The separate confirmation and persistence loopback regressions passed 2/2 in 165.864 s. Python syntax, whitespace, credential-pattern and scope checks passed. The source verification confirmed the v1 SQL definition was byte-for-byte equivalent in the code, and production recorder and index files had no diff. The v1 compatibility test verified that an existing event database retained its original bytes. Cleanup found no matching disposable database fixtures, Chromium profiles, drivers, relay or media subprocesses. There were no failed final test runs.

**Reproduction.** On Windows set `LAVN_TEST_BROWSER` to the local Chromium executable and put FFmpeg, FFprobe, MediaMTX and Node on PATH. Run the loopbacks separately from default discovery. Development logs are in the local temporary `lavn-notification` directory.

```powershell
py -B -m unittest discover -s tests -p test_live_recording_index.py -k test_large_archive_yields_to_live_notifications_and_uses_bounded_work -v
py -u -B -m unittest discover -s tests -p test_event_notifications.py -v
py -u -B -m unittest discover -s tests -v
$env:LAVN_RUN_EVENT_CONFIRMATION = '1'
$env:LAVN_RUN_EVENT_NOTIFICATIONS = '1'
py -u -B -m unittest discover -s tests -p test_event_loopback.py -k notifications_dispatch -v
Remove-Item Env:LAVN_RUN_EVENT_NOTIFICATIONS
$env:LAVN_RUN_EVENT_PERSISTENCE = '1'
py -u -B -m unittest discover -s tests -p test_event_loopback.py -k confirm_clear -k persist_and_replay -v
Remove-Item Env:LAVN_RUN_EVENT_CONFIRMATION, Env:LAVN_RUN_EVENT_PERSISTENCE
```

| Criterion | Synthetic Windows evidence |
| --- | --- |
| NT-1 | **PASS.** SYS-6 and VT-7 map to the confirmation decision and the 30 s target. The experiment separately measured commit observation and trusted test-sink acceptance. |
| NT-2 | **PASS.** The confirmation row and one stable-key outbox row commit together in the v2 store. Two-camera and replay tests verified cardinality. |
| NT-3 | **PASS.** No extra logical row was created by isolated detections, malformed or conflicting transitions, rollback, duplicate confirmation, terminal transition or recovery. |
| NT-4 | **PASS.** Process interruptions before and after commit, during dispatch and after sink acceptance preserved or rolled back work as appropriate. Shutdown left the interrupted attempt recoverable. |
| NT-5 | **PASS.** Bounded batches, serial delivery, fixed payload limits, cooperative deadlines, retry and exhaustion states and stable retry keys passed focused tests. |
| NT-6 | **PASS.** Both cameras received an open-event sink acceptance before their first finalized segment. The standalone outbox tests also ran without an archive or association or retrieval objects. |
| NT-7 | **PASS.** All five healthy sink acceptances were within 94 ms of confirmation in the final run and within 110 ms in the initial run. This establishes the synthetic latency condition. |
| NT-8 | **PASS.** The payload contains only a fixed kind and canonical key. Only local fixture code received it. No external transport or public notification interface was introduced. |
| NT-9 | **PASS.** Both recorders and model hosts advanced, native exports decoded and historical authentication and range retrieval passed. |
| NT-10 | **PASS.** Focused and full Windows regression, three opt-in loopback cases, SQLite integrity and foreign-key checks, syntax, scope, whitespace and cleanup passed with the declared skips. |

**Files.** `experiments/event_persistence.py` adds the opt-in v2 schema and atomic registration. `experiments/event_notifications.py` contains the local worker and payload contract. `tests/test_event_notifications.py` exercises interruption and retry. `tests/test_event_loopback.py` adds the two-camera delivery experiment.

**Overall verdict.** PASS for durable registration and local test-sink delivery in the tested Windows synthetic scope. The worker has no forced cancellation for an injected synchronous sink. The outbox retains rows indefinitely in a disposable store during this increment. Production capture UTC remains unknown, NET-2 stays 5 ± 1 fps, RM-7 stays PARTIAL PASS and production automatic retention deletion stays disabled. Production event playback architecture, Raspberry Pi deployment and formal verification remain open. The smallest next increment is a disposable local recipient harness that tests current camera grants, revocation on retry and receipt timestamps from the original confirmation decision.

### P3 Phase 3C Increment 9 authorized sequential event browser playback

The Increment 9 experiment uses a sealed Increment 8 logical clip and selects two original adjacent units. `render_clip_unit` requires the issued resolution and its original access service, recording context, event policy and event context. A fresh managed open and media digest bind each resolution to the inspected recording. The byte-producing renderer still requires its separate event action, recording authorization, exact source boundaries and unexpired plan. Conversion verifies the H.264 MP4 against lossless source evidence using native packet timing and independently decoded run, camera, generation and source ordinals. The second unit earns its own resolution after the first unit ends.

The test-only loopback adapter serves one verified derivative at a time under the existing local session, event and recording grants. Each unit gets a separate opaque delivery key. A stale key cannot address another unit. The browser checks its current video and request generation before applying asynchronous results, and holds each unit paused until Chromium presents the verified local origin. Current grant loss, policy errors and expiry clear protected state. Authorization failure responses expose no protected media length or metadata. Already received client bytes are outside the server's control.

Missing source evidence and unverified session seams stop automatic playback. The status preserves the requested and independently verified durations, and the gap retains its original clip-relative position and reason. Physical elapsed time across the gap remains unknown. Unit-local Chromium `mediaTime` starts at zero for both derivatives. The player adds the verified logical unit start to obtain clip-relative positions and measures wall-clock interruption on a common browser clock.

The supported experiment retains the 30 s retrieval lease, 15 s artifact maximum within the original lease, one managed source handle and one active artifact. Each native render still permits up to 180 frames, 12 s of span time, 24 MiB of lossless output and 7 s per native subprocess. The derivative uses the existing 8 MiB output cap and 12 s conversion and verification deadline. Unit digest work remains bounded by the existing 64 MiB consumption limit. The loopback adapter serializes preparation and byte delivery, applies the existing 20 s request deadline and starts no speculative work.

**Early runs and corrections.** The first focused run successfully played both generated derivatives and both gap stops. Its reindexed-replacement case failed because the fixture tried to register a new file snapshot over a conflicting index entry. The test now explicitly simulates reindexing in its disposable database. Two 1080p trials that shared a publisher window with the older held-handle trial played the sequence but failed the recorder checks after source exhaustion. The sequence now has a separate opt-in trial. The first standalone 1080p run reported callback marker 561 instead of the expected first marker 560. The paused-origin stage was added before playback, with the same boundary assertions and limits.

**Generated media.** Native packet and marker verification counted all 60 frames in A and 180 in B, for 240 distinct frames in 12 s. A contains ordinals 540–599 at clip positions `[27.000, 30.000)` s. B contains 600–779 at `[30.000, 39.000)` s. Chromium presented marker 599 at clip position 29.950 s and local media position 2.950 s, followed by marker 600 at clip position 30.000 s and local position 0.000 s. The 16.891 s focused paused-origin rerun observed 60 and 180 callbacks with distinct markers. The wall-clock interruption was 1,332.3 ms. Earlier runs observed 59 and 180 markers.

| Stage or resource | Generated A | Generated B |
| --- | ---: | ---: |
| Fresh unit resolution | 308.4 ms | 206.8 ms |
| Lossless rendering | 572.3 ms | 612.0 ms |
| H.264 conversion plus independent derivative verification | 64.5 + 364.5 ms | 69.1 + 389.3 ms |
| First presented frame after requesting the unit | 1,524.2 ms | 1,300.9 ms |
| First presented frame after assigning media | 203.9 ms | 14.8 ms |
| Verified MP4 size | 15,335 bytes | 43,029 bytes |

Generated clip planning took 32.3 ms. Four managed source opens closed, with a maximum of one open at a time. Chromium process sampling at the revocation point reported 11 processes and 675,500,032 aggregate resident bytes. The value is a point sample and includes shared memory counted in multiple processes.

In the positive-width gap the missing source ordinal was 600, the logical gap was `[30.000, 30.050)` s and 40.450 s of 120 s remained verified. At the session seam the gap was at 30.000 s with zero logical width and 40.500 s remained verified. The browser cleared the video and issued no second resolution in either case. Both gaps retain unknown physical elapsed time.

**Two-camera trial.** The separate 1080p20 opt-in passed in 108.592 s. The logical clip requested 120 s and verified 45.900 s with two catalog lookups in 31.4 ms. The adjacent experiment selected ordinals 560–619 at `[13.000, 16.000)` s and 620–699 at `[16.000, 20.000)` s. The independent verifier checked 60 and 80 frames. Chromium callbacks observed 58 and 80 distinct frames, including marker 619 at clip 15.950 s, local 2.950 s, and marker 620 at clip 16.000 s, local 0.000 s. The measured browser interruption was 5,445.6 ms. Both recorders kept their PIDs and each camera finalized and indexed one new recording during the trial. Detector admissions and completed inferences advanced by 103 on camera 1 and 104 on camera 2. Authorized historical ranges returned 206 while unauthenticated requests returned 401. The fixture strictly decoded the five archived exports and verified both SQLite databases, stable event database bytes and all previous index rows.

| Stage or resource | 1080p A | 1080p B |
| --- | ---: | ---: |
| Fresh unit resolution | 610.9 ms | 552.8 ms |
| Lossless rendering | 4,596.7 ms | 3,410.3 ms |
| H.264 conversion plus independent derivative verification | 285.1 + 849.6 ms | 353.7 + 1,007.5 ms |
| First presented frame after requesting the unit | 6,688.1 ms | 5,377.3 ms |
| First presented frame after assigning media | 320.4 ms | 43.6 ms |
| Verified MP4 size | 53,503 bytes | 70,844 bytes |

Independent archive inspection checked 2,575 frames in 7.937 s. Six managed opens closed, including two historical range opens, with a maximum of one at a time in the fixture. At 50 ms sampling intervals the Python fixture reached 59,961,344 resident bytes, newly observed FFmpeg and FFprobe processes reached 130,875,392 resident bytes, and at most one such process was seen at a time. Sampling observed 41 new native PIDs and none remained after delivery. The Chromium process-tree point sample was 15 processes and 963,235,840 aggregate resident bytes. These process measurements apply to the tested Windows fixture. The browser callback counts show presentation observations at the sampled boundaries and during playback. Native verification separately proves every included frame's identity and timing.

**Windows verification.** The development machine used Windows build 26300, AMD Ryzen 5 7520U, Python 3.12.2, FFmpeg/FFprobe 9.1, MediaMTX 1.23.0, Chromium 159.0.8154.113 and Node 24.22.0. The pre-change indexing gate passed in 5.034 s and the clip, retrieval, consumption, rendering and single-artifact browser suites passed before editing. Focused regression counts were 15/15 clip, 11/11 retrieval, 12/12 consumption, 11/11 rendering, 7/7 single-artifact browser, 13/13 media queries and 14/14 historical HTTP. The first default launch was interrupted after discovering MediaMTX was missing from its PATH. The isolated profile and synthetic database fixture from that run were removed. The final default run with all local dependencies passed 377 of 423 tests in 399.630 s with 46 declared skips for opt-in or platform-specific cases. It exercised all seven sequence tests, the generated cut again at 1,482.1 ms, the unchanged 150 ms catalog query budget and the existing large archive indexing gate. The unrun platform cases, including missing symlink privilege and POSIX handle cases, are **NOT VERIFIED** here.

The cooperative catalog query interrupted in 156.0 ms with its 150 ms budget and unchanged test assertions. The earlier combined legacy clip and single-artifact browser opt-in timed out waiting for cross-boundary and recovered-session recordings in the interrupted execution. The same command passed unchanged after resumption in 136.986 s, including strict decode, the logical clip trial, actual browser pause, seek, resume and revocation, and authorized historical ranges. The resumed focused sequence suite passed 7/7 in 76.194 s. Its generated cut again presented both boundary markers, observed 239 of 240 independently verified frames and measured a 1,582.1 ms interruption. The final cleanup check found no matching disposable profiles or media fixtures, test Chromium or Node instances, relay or FFmpeg/FFprobe processes.

| Criterion | Evidence |
| --- | --- |
| SQ-1 | **PASS.** Each original logical unit earns a separate issued resolution bound to the original authorization contexts. Copied, foreign and substituted selections and resolutions with a different context fail closed. |
| SQ-2 | **PASS.** Independent packet and decoded marker checks verified all 240 generated frames and all 140 selected 1080p frames with their media-version digests, exact timing and scope. |
| SQ-3 | **PASS.** Actual Chromium pixels identified generated cut markers 599 and 600 and the 1080p cut markers 619 and 620. |
| SQ-4 | **PASS.** The generated cut presented at clip positions 29.950 and 30.000 s while local media times were 2.950 and 0.000 s. The 1080p cut presented at 15.950 and 16.000 s with the same local times. |
| SQ-5 | **PASS.** Both the 50 ms logical hole and zero-width session seam stopped playback without preparing the next unit or inferring physical elapsed time. |
| SQ-6 | **PASS.** Managed media and fresh digests guarded each resolution. Tests exercised plan and artifact expiry, session invalidation, media deletion, reindexed replacement, grant revocation and authorization exceptions. |
| SQ-7 | **PASS.** Stale byte ranges, delayed callbacks and delayed responses could not replace or recover protected state. Revocation, conversion failure, verification mismatch, timeout, byte cap and delivery contention returned no protected media or metadata. |
| SQ-8 | **PASS.** Existing frame, byte, deadline and lease bounds were preserved. The tests measured transition delay and verified serial managed handles, artifact cleanup and subprocess exit. |
| SQ-9 | **PASS.** Both 1080p recorders indexed a new recording and both model hosts completed new inferences during the sequence. Strict decoding and the historical 401 and 206 responses also passed. |
| SQ-10 | **PASS.** The final Windows discovery, focused suites and two live opt-ins passed. Both SQLite databases passed integrity and foreign-key checks, and the read-only fixture, syntax, whitespace, scope and cleanup checks passed. |

**Reproduction.** Put FFmpeg, FFprobe, MediaMTX and Node on PATH and set `LAVN_TEST_BROWSER` to the local Chromium executable. Run the live experiments separately from default discovery. Execution logs are in the local temporary `lavn-event-sequence` directory.

```powershell
py -B -m unittest discover -s tests -p test_live_recording_index.py -k test_large_archive_yields_to_live_notifications_and_uses_bounded_work -v
py -u -B -m unittest discover -s tests -p test_event_sequence.py -v
py -u -B -m unittest discover -s tests -v
$env:LAVN_RUN_EVENT_ASSOCIATION = '1'
$env:LAVN_RUN_EVENT_SEQUENCE = '1'
py -u -B -m unittest discover -s tests -p test_association_media.py -k authorized_sequence -v
Remove-Item Env:LAVN_RUN_EVENT_SEQUENCE
$env:LAVN_RUN_EVENT_CLIP = '1'
$env:LAVN_RUN_EVENT_BROWSER = '1'
py -u -B -m unittest discover -s tests -p test_association_media.py -k scoped_events -v
Remove-Item Env:LAVN_RUN_EVENT_ASSOCIATION, Env:LAVN_RUN_EVENT_CLIP, Env:LAVN_RUN_EVENT_BROWSER
```

**Files.** `experiments/event_clips.py` adds the trusted unit render handoff. `tests/event_browser_fixture.py` shares preparation and Chromium observation. `tests/test_event_clips.py` shares the marked recording oracle. `tests/test_association_media.py` exposes the separate 1080p sequence opt-in. `tests/event_sequence_fixture.py`, `tests/event_sequence_player.js`, `tests/event_sequence_browser.mjs` and `tests/test_event_sequence.py` implement and verify the disposable sequence.

**Overall verdict.** PASS for bounded synthetic Windows feasibility. The measured interruptions and callback omissions limit conclusions about presentation quality and target-hardware suitability. Production capture UTC remains unknown, NET-2 stays at 5 ± 1 fps, RM-7 stays PARTIAL PASS and production automatic retention deletion stays disabled. Production delivery architecture, Raspberry Pi deployment, physical-camera timing and formal CLP-1 / VT-5 verification remain open. The smallest next increment is to repeat this bounded two-unit trial on the Raspberry Pi while recording and indexing two synthetic streams, and measure the same frame, latency, CPU and memory evidence before choosing a delivery architecture.

### P3 Phase 3C Increment 8 bounded logical event clips and on-demand units

**Blueprint and experimental policy.** CLP-1 and VT-5 specify clips of 2 ± 1 minutes including footage before the event. Blueprint §4 and appendix Table 6 give no fixed pre-roll duration. The experimental request is exactly 120 s, with a configurable positive pre-roll and a provisional default of 10 s. Its anchor is the independently verified first qualifying observation in the committed event. The synthetic fixture uses a verified 20 fps source-marker grid. The nominal request begins at the anchor ordinal minus the requested pre-roll and extends for 2,400 ordinal slots with an exclusive end. It includes verified post-event footage within that window. Long events do not extend the window. Open and recovered events use the same first anchor and retain their committed status. Terminal, confirmation and recovery decision times do not define clip boundaries. Future or unfinalized footage is unresolved until verified references and a finalized catalog entry are available.

**Timing and continuity.** The clip is an immutable, process-local logical descriptor. Its requested duration, verified coverage and gap positions are separate. Logical offsets are assigned on the fixture's ordinal grid. Each claimed interval requires an exact rational conversion of its inspected native presentation interval and a matching 50 ms frame duration. Adjacent canonical segments join only with matching source scope, independently consecutive ordinals, a verified previous recording end and a zero-origin next recording. A new recording session creates an explicit unverified seam. Markers from other cameras or publisher generations cannot fill the window. Missing pre-roll, missing source evidence, conflicting references, unsupported intervals, unavailable catalog entries and future evidence produce explicit gaps. A gap's logical extent preserves its place in the request. Its physical elapsed duration remains unknown. Host observation, recording publication UTC and production capture UTC are separate from the logical grid. No UTC or session-relative playback time is derived from it.

**Authorization and on-demand units.** The host supplies a `read_event_clip` event policy and the existing recording-level authorization. Event authorization precedes inspecting the supplied event, and each relevant canonical recording is independently authorized before its catalog lookup. The same grants are checked before the descriptor is released. Denial returns a redacted outcome. `plan_clip` reads the supplied bounded inspection references and exact catalog entries without opening media. It retains private proof for immutable original units of at most 180 frames and at most 12 s. For this 20 fps fixture a full unit is 9 s. `resolve_clip_unit` admits only an original unit of an issued descriptor and opens that one recording through existing managed authorization. It compares a fresh bounded version digest to the independently inspected version and rechecks exact native boundaries and the current extent. It then issues a new handoff with the existing 30 s validity. `consume_clip_unit` uses the authorization contexts bound to that request, rechecks event permission, uses the existing authorized managed consumption operation, and checks both grants again before invoking the boundary-evidence sink. An observed denial invalidates that request even if its grant later returns. A descriptor cannot renew or authorize an older unit. Missing, deleted, replaced, expired, unauthorized and invalid units fail closed.

**Targeted authorization closure.** Independent review revoked the event grant during a failing anchor catalog lookup and received `UNRESOLVED`, a catalog-contention gap at logical offset 10,000,000 µs, and a lookup count of two. The implementation had placed its final grant checks on the successful publication branch. The early unresolved result skipped those checks and disclosed diagnostic metadata. The reproduction also failed after recording-grant revocation. `plan_clip` now checks both applicable grants around each catalog lookup, including a lookup that raises `CatalogBusy`, and before releasing the descriptor or its diagnostic gaps and counts. An observed denial ends further lookups. `resolve_clip_unit` checks both grants between managed verification steps and after handle closure before returning a successful or unsuccessful media result. A denial or authorization-policy exception produces a status-only denied result. While grants are valid, catalog contention, version mismatch and boundary failure retain their typed results. These checks are cooperative around synchronous operations and do not interrupt a lookup or native operation already in progress.

**Closure verification.** The pre-fix fault-injection log reproduced `UNRESOLVED` with two lookups for event and recording revocation. The corrected suite passed 15/15 in 5.984 s. Deterministic cases covered event and recording revocation during anchor contention, a policy exception after the catalog work, denial after a failed unit open or digest, and denial after a failed or successful first boundary check. They assert redacted results, stop subsequent catalog or boundary work after denial, check managed-handle cleanup, and preserve typed authorized failures. Retrieval passed 11/11 in 1.144 s, consumption 12/12 in 1.385 s, historical HTTP including Chromium 14/14 in 8.367 s, and Windows managed media 22/23 in 1.432 s. The POSIX-only final-component symlink test is **NOT VERIFIED** here. A direct restricted-shell attempt could not open Windows managed handles or find FFmpeg, and the installed-tool Windows run passed those applicable cases. Closure logs are under `$env:TEMP/lavn-clip-authorization`.

The separate existing two-camera clip opt-in passed 2/2 in 118.063 s after the fix. It retained 46 verified seconds in the 120-second request and consumed units 480–619 and 620–799. Each camera indexed a new recording and the two detector and inference paths advanced 79 and 78 times respectively. Five exports decoded strictly, historical access returned 401 and 206 as expected, and both SQLite databases passed integrity and foreign-key checks. Reproduction uses the commands below and focused `test_event_retrieval.py`, `test_event_consumption.py`, `test_recording_media.py` and `test_recording_http.py` in separate discovery runs.

The separate post-closure default Windows suite passed 370 of 415 tests in 358.921 s with 45 declared skips. Both existing and new assertions ran, including Chromium historical playback and the unchanged 150 ms catalog-budget case. Python syntax, whitespace, read-only scope and credential-pattern checks passed. Post-run checks found no remaining checked fixture paths, sampled loopback processes, or fixture browser and driver processes. The history below retains the original Increment 8 measurements separately from the closure rerun.

**Work limits.** The logical planner reuses the existing bounds of eight recording references, 1,024 inspected frames per recording, 2,048 detector references and 16 coverage certificates. It makes at most eight exact catalog lookups and produces at most 32 units and 32 gap records with a 5 s cooperative planning deadline. A unit uses the original 1,024-frame retrieval and 180-frame rendering ceilings and honors the existing 65 s source-duration envelope. Resolution leaves the 45 s planning and 32/64 MiB digest limits intact and holds one managed handle per operation. Consumption uses its existing 25 s operation limit. The new code issues metadata and consumes selected boundary evidence. The fixture does not encode the full logical window.

**Pre-change verification.** Baseline `664caf7` was clean. The indexing gate passed in 4.940 s with 180 old rows, batches of four, and 178.07 ms live registration during a 150 ms held probe. Retrieval passed 11/11 in 1.255 s, consumption 12/12 in 1.398 s, rendering 11/11 in 11.498 s, and the unmodified seven Chromium tests passed in 20.019 s. No browser-startup failures occurred. The pre-change logs are under `$env:TEMP/lavn-event-clip`.

**Independent generated media.** Four independently inspected 30 s H.264 segments covered the entire 120 s request. A fifth three-second source tail proved ordinal 2,400 existed and stayed excluded. The packet timing and separately decoded markers in the included segments matched exactly ordinals 0–2,399, with no omissions or duplicates when the 16 units were expanded. First qualifying ordinal 200 provided the 10 s pre-roll. The separately resolved and consumed units across the first cut covered ordinals 540–599 and 600–779. Their clip boundary shared 30 s while the segment-relative position reset to zero. Other tests exercised missing pre-roll, a missing interior frame, conflicting and unsupported timing, a separate recording session, cross-generation event evidence, open and recovered events, long-event truncation, catalog contention, resource exhaustion, denial and substituted inputs, deletion, replacement under a reindexed identity, and expiry followed by a separately authorized fresh request. An observed denial invalidated a request even after its grant returned.

| Stage or bound | Generated media | Two-camera nominal request |
| --- | --- | --- |
| Requested versus verified duration | 120 s of 120 s verified | 46 s of 120 s verified |
| Verified source frames | 2,400 | 920 |
| Units, explicit gaps and descriptor catalog lookups | 16, 0, 4 | 6, 1, 2 |
| Descriptor time | 66.991 ms | 47.123 ms |
| Independent media inspection | 1,489.481 ms and 583,934 digest bytes across five files | 6.594 s and 2,575 decoded source frames across five recordings reused from the inspection fixture |
| Representative unit resolution | 218.201 and 216.823 ms | 462.653 and 466.878 ms |
| Digest bytes at each representative resolution | 143,294 and 142,561 | 585,905 and 587,600 |
| Memory observation | 461,237 bytes traced Python peak in a separate association-plus-descriptor pass | Python parent RSS 50,475,008 → 53,764,096 bytes during the descriptor step |

Generated measurements are from default discovery. The loopback RSS samples include other allocations in the same process and do not give peak RSS or native child memory. Resolution includes authorized managed open, a fresh digest and exact packet and decode checks of the two included boundaries. Consumption performs its own authorized open and checks. These measurements apply to small synthetic source files.

**Two-camera isolation.** The separate opt-in passed 2/2 in 118.452 s (`live.log`). Two marked 1080p20 sources ran through the existing isolated reconnect of B. A's logical request began at source ordinal 300, before first qualifying ordinal 500. It represented the missing tail explicitly and consumed units at A's independently observed cut, ordinals 480–619 and 620–799. Each camera indexed one new recording, admitted 92 detector frames and completed 92 inferences during the controlled unit trial. The fixture retained original recorder worker PIDs, strictly decoded five finalized exports, and verified historical responses of 401 and 206. The event database bytes and previously indexed rows stayed unchanged, and both databases passed integrity and foreign-key checks.

**Reproduction.** Tests ran on Windows build 26300, AMD Ryzen 5 7520U, Python 3.12.2, FFmpeg/FFprobe 9.1, and MediaMTX 1.23.0. Use local Node and set `LAVN_TEST_BROWSER` to the Chrome executable for the default browser regressions. Run the opt-in separately from default discovery.

```powershell
py -B -m unittest discover -s tests -p test_live_recording_index.py -k test_large_archive_yields_to_live_notifications_and_uses_bounded_work -v
py -u -B -m unittest discover -s tests -p test_event_clips.py -v
$env:LAVN_RUN_EVENT_ASSOCIATION = '1'
$env:LAVN_RUN_EVENT_CLIP = '1'
py -u -B -m unittest discover -s tests -p test_association_media.py -v
Remove-Item Env:LAVN_RUN_EVENT_ASSOCIATION, Env:LAVN_RUN_EVENT_CLIP
py -u -B -m unittest discover -s tests -v
```

**Regressions and cleanup.** Final focused clip verification passed 10/10 in 4.457 s (`clip-final.log`), including overlong sources, catalog contention, cross-generation event evidence and persistent request revocation. The first focused run passed its original 8 cases in 4.095 s. Windows default discovery passed 365 of 410 in 341.060 s with 45 declared skips (`default.log`). The timing-sensitive catalog-query case passed at the unchanged 150 ms budget. Historical Chrome playback and all seven existing event playback cases ran. Python syntax, tracked and new-file whitespace, unchanged production interfaces and schemas, read-only fixture invariants, and post-run process and fixture cleanup checks passed. The opt-in ran separately and reported no failure.

| Focused suite (`py -u -B -m unittest discover -s tests -p test_NAME.py -v`) | Observed result |
| --- | --- |
| `event_retrieval`, `event_consumption`, `event_rendering`, `event_browser` | 11/11 in 1.109 s, 12/12 in 1.355 s, 11/11 in 11.298 s, 7/7 in 19.775 s |
| `event_association`, `event_persistence` | 8/8 in 0.153 s and 10/10 in 1.470 s |
| `recording_catalog`, `recording_media_queries`, `live_recording_index` | 13/13 in 3.797 s, 13/13 in 2.804 s, 13/13 in 6.399 s |
| `recording_media`, `recording_packet_seek`, `recording_decoder` | 22/23 in 1.436 s, 12/13 in 2.845 s, 10/11 in 4.817 s, with one platform skip each |
| `recording`, `recording_http` | 18/18 in 3.206 s and 14/14 in 8.034 s |

| Criterion | Windows synthetic evidence |
| --- | --- |
| CP-1 | **PASS.** CLP-1 and VT-5 inform the 120 s request and provisional 10 s pre-roll. The anchor is a verified source frame and capture UTC remains unknown. |
| CP-2 | **PASS.** Four canonical recordings support the complete 120 s request. The loopback's partial 46 s coverage is reported separately. |
| CP-3 | **PASS.** Independent frames verified ordinal 0 as the start, 200 as the anchor and 2,400 as the exclusive end. The request and verified duration are distinct. |
| CP-4 | **PASS.** Independent packet and marker ledgers matched all 2,400 frames in playback-unit order, including recording cuts. |
| CP-5 | **PASS.** Missing pre-roll, future, ambiguous, unsupported and cross-generation evidence were explicit. A session seam carries no inferred elapsed duration. |
| CP-6 | **PASS.** Existing per-operation frame, duration, byte, digest, handle and timeout bounds stayed in effect. The 2,400-frame descriptor used 16 units. |
| CP-7 | **PASS after targeted closure.** Event and recording grants independently protect successful and unsuccessful results. Fault injection verified redacted denial after catalog contention and policy failure, and no later lookup after observed denial. Native boundaries and digests still use authorized managed handles. |
| CP-8 | **PASS after targeted closure.** Unit failures during open, digest or boundary work retain their typed outcomes while authorized and become redacted denials on revocation. Expiry, deletion, replacement and invalid selections also failed closed. A subsequent independently authorized request earned a fresh plan. |
| CP-9 | **PASS.** Both recorders, indexers and detector hosts advanced during selected-unit consumption. Strict decode and historical authorization passed. |
| CP-10 | **PASS.** Focused, isolated live and default Windows regressions passed with declared skips. Both databases passed integrity checks, and static, read-only scope and cleanup checks passed. |

**Overall verdict.** PASS for synthetic Windows logical clip planning and on-demand retrieval feasibility. The smallest next increment is to verify a disposable local player handoff between two separately authorized adjacent units, including explicit stopping at a gap. Continuous multi-span playback, full-clip generation, physical-camera timing, Raspberry Pi deployment, target-hardware delivery format selection, and formal CLP-1 / VT-5 verification remain open. Production capture UTC remains unknown, NET-2 remains 5 ± 1 fps, RM-7 stays PARTIAL PASS, and production automatic retention deletion stays disabled.

### P3 Phase 3C Increment 7 authorized event-artifact browser playback

**Recovered baseline.** The clean baseline was `43a6e6c`. The established indexing gate passed in 5.022 s with 180 archived rows and batches of four. Registration took 178.30 ms during the 150 ms held probe. Pre-change rendering passed 11/11 in 12.658 s and consumption passed 12/12 in 1.329 s. The interrupted execution left a test-only converter, delivery fixture and Chromium driver, plus a rendering fixture shared by the new tests. There were no completed playback logs or matching abandoned native-media workers or disposable playback paths at resumption.

**Trusted handoff and conversion.** Only the original authorized `render_event_span` can supply the lossless reference. The fixture accepts an original process-local plan and selected span through that renderer. The derivative keeps the event, recording and source-window provenance, original inspected media digest, frame count, exact relative timing and explicit gaps. The fixture serves only the exact derivative instance issued after successful verification. The existing managed renderer still governs source-file access. The converter reads its immutable FFV1 artifact through a private descriptor. It creates video-only fragmented MP4 with the installed FFmpeg 9.1 `libx264` encoder, baseline profile, 8-bit YUV420p, `ultrafast`, QP 16, no B-frames, a 20-frame GOP, passthrough presentation timestamps and a 1/1000 MP4 track time base. The source H.264 can contain reordered packets and begin the selected span on a non-keyframe. There is no nominal frame-rate conversion.

**Independent media evidence.** The lossless reference and derivative each undergo separate FFprobe packet and strict FFmpeg decode checks. The oracle checks one video stream, matching dimensions, exact packet count, duration and rational timestamp lattice, and matches every decoded frame to its scoped marker and expected presentation timestamp. The source fixture run, camera, publisher generation and sequence encoded in all seven bands must match. Verification precedes publication. The fixture leaves unchanged the original recordings and lossless reference. FFV1 and H.264 pixels can differ. Matching marker identities and exact presentation order are the derivative evidence.

**Delivery and lifetime.** A disposable `127.0.0.1` server reuses the development cookie, origin protections and byte-range parsing. Only fixture routes serve the artifact and its gap metadata. The host's event policy and existing recording grant are independently checked on every request and immediately before headers, then rechecked while writing bounded media chunks. Denials carry neither protected metadata nor artifact size or bytes. The authenticated player polls state and unloads its media and clears its coverage details on observed session or authorization loss. Previously received browser media remains outside revocation control. The derivative expires at the earlier of 15 s from verified preparation or the original plan's 30 s expiry. A timer and request-time checks drop the single server artifact. Fixture teardown revokes its routes by closing the listener and disposes of the private staging and Chromium profile.

**Resource limits.** The existing 24 MiB lossless input, 180-frame and 1920 × 1080 caps remain. The derivative is bounded to 8 MiB, conversion and verification share a 12 s deadline, each child is bounded to 7 s or the remaining operation time, and every stage checks the original plan expires at its original deadline. The source and target use delete-on-close staging. One media delivery is active at a time and each HTTP response uses the existing connection and request bounds. The fixture uses no persistent artifact cache or public event route. The 32 MiB FFmpeg allocation ceiling is per allocation. Chromium process-tree RSS samples are cumulative across the sampled processes and can count shared pages more than once. They are not peak RSS, an OS limit or native FFmpeg memory evidence.

**Reproduction.** Tests used Windows build 26300 on an AMD Ryzen 5 7520U, Python 3.12.2, FFmpeg/FFprobe 9.1, Node 24.22.0, Chrome 159.0.8154.113, and MediaMTX 1.23.0. Put the native tools on PATH and set `LAVN_TEST_BROWSER` to the local Chrome executable. Logs are under `$env:TEMP/lavn-event-browser`. Run the opt-in and default suites separately.

```powershell
py -B -m unittest discover -s tests -p test_live_recording_index.py -k test_large_archive_yields_to_live_notifications_and_uses_bounded_work -v
py -u -B -m unittest discover -s tests -p test_event_browser.py -v
$env:LAVN_RUN_EVENT_ASSOCIATION = '1'
$env:LAVN_RUN_EVENT_BROWSER = '1'
py -u -B -m unittest discover -s tests -p test_association_media.py -v
Remove-Item Env:LAVN_RUN_EVENT_ASSOCIATION, Env:LAVN_RUN_EVENT_BROWSER
py -u -B -m unittest discover -s tests -v
```

**Focused and early integration evidence.** The first native playback run passed four cases in 10.877 s, including Chromium marker, seek and revocation checks. Five focused cases passed in 16.855 s after adding explicit browser session invalidation. The first isolated two-camera run reached browser playback completion, then failed in 132.881 s while the host waited for *both* recorders to publish before revoking the browser grant (`live.log`). The corrected fixture requires a demonstrated publication during authorized browser delivery, fresh detector and inference progress from both cameras, and a publication from each camera across the experiment. It verifies recorder PIDs before and after. The no-browser rendering, event and historical playback assertions retain their prior coverage. The plan, media and artifact limits stay at their original values.

| Focused suite (`py -u -B -m unittest discover -s tests -p test_NAME.py -v`) | Observed result |
| --- | --- |
| `event_browser` | Final 7/7 in 20.322 s (`event-browser-final.log`), including malformed staging and interrupted-browser cleanup |
| `event_rendering`, `event_consumption`, `event_retrieval` | 11/11 in 14.555 s, 12/12 in 2.298 s, 11/11 in 2.616 s |
| `event_association`, `event_persistence` | 8/8 in 0.228 s and 10/10 in 1.510 s |
| `recording_catalog`, `recording_media_queries`, `live_recording_index` | 13/13 in 3.804 s, 13/13 in 3.370 s, 13/13 in 7.936 s |
| `recording_media`, `recording_packet_seek`, `recording_decoder` | 22/23 in 1.488 s, 12/13 in 2.825 s, 10/11 in 4.729 s, with one platform skip each |
| `recording`, `recording_http` | 18/18 in 3.483 s and 14/14 in 8.635 s |

**Full regression.** Default Windows discovery passed 355 of 400 in 334.295 s with 45 declared skips (`default.log`). Chromium event and historical playback ran, and the 150 ms catalog-query case passed without changing its budget. The final focused rerun covered the browser driver option added for the separate authorized delivery observation. Production scripts and both SQLite schemas stayed unchanged.

**Chromium and two-camera results.** The final isolated opt-in passed both cases in 136.730 s (`live-verified.log`). At 1920 × 1080, the verified partial span contained source ordinals 80–149 at 50 ms spacing. Source ordinal 150 remained an explicit unresolved gap and did not enter the derivative. Independent packet, timestamp, and marker inspection verified all 70 frames. Chromium confirmed ordinals 80, 115 and 149 at media times 0, 1.750 and 3.450 s, paused, resumed after the interior seek, and ended at 3.500 s. Its callback observed 38 distinct ordinals. The trace includes a deliberate seek, left 32 source ordinals unobserved, and recorded zero jumps in the browser callback counter. The media request returned 206 and a new request after event revocation returned 403 without artifact headers or body. The player cleared the media source and protected gap state. The smaller non-keyframe fixture independently verified all 20 selected frames, and Chromium observed 13 distinct ordinals including 1, 11 and 20 before completing at 1.000 s. It measured 298.3 ms to first frame. A separate browser test rotated the session and verified HTTP 401 and cleared playback state.

| 1080p browser experiment | Measured result |
| --- | --- |
| Verified FFV1 rendering | 2,905.342 ms |
| H.264 conversion | 280.449 ms |
| Independent reference and derivative verification | 835.752 ms |
| Chromium first presented frame, from media source assignment | 395.200 ms |
| Browser presentation duration and derivative size | 3.500 s and 70,572 bytes |
| Chromium process sample at completion | 11 processes, 888,553,472 bytes summed RSS, 6.953 s accumulated CPU |
| Concurrent activities during browser delivery | 21 detector admissions and 21 completed inferences per camera. Camera A indexed one new recording during authorized delivery. |
| Recorder and historical retrieval isolation | Both cameras indexed one new recording across the experiment with unchanged worker PIDs. Five finalized exports passed strict decoding. Historical requests remained 401 and 206 without and with authorization. |

The fixture checked the event database bytes and previously committed recording rows and verified `integrity_check` and `foreign_key_check` on both databases. The detector uses the existing single-frame handoff. Measurements apply to the bounded synthetic run and do not establish steady-state capacity. The two-camera resource sample excludes the native conversion process, and its Chromium RSS is a snapshot rather than a peak. Previously buffered media remains outside revocation control.

| Criterion | Windows synthetic evidence |
| --- | --- |
| BP-1 | **PASS.** Conversion starts with the original verified renderer operation, and the server verifies exact issuance before admitting the product. Copied plans and artifact copies are rejected. |
| BP-2 | **PASS.** Native tests produced H.264 MP4 and preserved the original fixture recording bytes. The source snapshot and lossless input stay read-only throughout conversion. |
| BP-3 | **PASS.** Packet and strict decode evidence independently verified all expected markers, frame times, duration and endpoint exclusion on the reference and derivative. |
| BP-4 | **PASS.** Chromium showed the expected first, interior seek and last markers and confirmed pause, resume and completion. Its separate observation count records frames not observed by its callback. |
| BP-5 | **PASS.** Session, event and exact recording grants independently protect metadata and media. Tests verified denial before range metadata, policy failure and live browser loss of authorization. |
| BP-6 | **PASS.** Invalid or copied input, original-plan expiry, revocation, malformed output and independent verification mismatches failed closed. |
| BP-7 | **PASS.** Output overflow and deadline checks stopped preparation. Failed staging and interrupted Chromium tests verified cleanup. Completed delivery releases its artifact slot. |
| BP-8 | **PASS.** Chromium identifies a partial span and its unresolved gaps. The native oracle verifies only the selected frame run. |
| BP-9 | **PASS.** Both detectors and model hosts advanced during the browser session. One recording indexed during authorized delivery and both recorders indexed across the experiment with unchanged PIDs. Historical authorized retrieval and strict decoding stayed operational. |
| BP-10 | **PASS.** Focused and full regressions, syntax, whitespace, read-only scope, database integrity, staged-file, worker and browser-profile cleanup checks passed. |

**Overall verdict.** PASS for synthetic Windows feasibility toward CLP-1 / VT-5. The smallest next step is to measure this same bounded, verified single-span path on a Raspberry Pi with the disposable marker fixture and concurrent recording before selecting a production delivery format. Production event delivery, formal verification, capture UTC, physical-camera behavior and Raspberry Pi deployment remain open. NET-2 remains 5 ± 1 fps, RM-7 remains PARTIAL PASS, and production automatic retention deletion stays disabled.

### P3 Phase 3C Increment 6 authorized single-span event-footage rendering

**Authorization and ownership.** `render_event_span` takes the requested event ID, the original in-memory plan and span object, trusted event and recording contexts, and the host's explicit `render_event_footage` policy. It checks the requested event grant before consulting plan metadata, and a mismatched event gets the same redacted denial. The existing recording policy separately checks the selected canonical identity before catalog or filesystem access. The renderer uses a private Increment 5 operation that retains ownership of the one authorized managed source handle through original digest and boundary revalidation, rendering, and final version rechecking. The boundary-only consumer still gives its sink immutable evidence. The renderer exposes neither source handles nor paths. After independent output verification, it rehashes the source on that handle, rechecks both authorization decisions and freshness, checks the managed snapshot, and releases the artifact only after the handle closes. Failed and denied results carry only typed status. A partial plan can render an individual verified span and retains its gaps on success.

**Format and exact timing.** The experimental artifact is one video-only, 8-bit YUV420p, lossless FFV1 track in Matroska. FFmpeg decodes the authorized H.264 source through its seekable descriptor and trims by exact native PTS, including non-keyframe starts and excluding the exclusive endpoint. FFprobe independently lists the included native packet durations and positions before encoding. This implementation accepts only intervals with uniform frame spacing and positive duration at an exact whole-millisecond cadence. It derives the encoder time base and cadence from the verified packet durations, then rebases the selected frames to zero. Variable timing, incompatible origins, and unsupported time bases or formats produce an explicit refusal. The output duration is verified as the exclusive end of its packet presentation intervals. There is no dependency on a container duration tag or a nominal source rate.

**Independent verification and staging.** The source and encoder run in separate native commands using the same authorized descriptor. The source decode supplies a SHA-256 hash and rational PTS for every expected included frame, cross-checked against the authorized boundary hashes. Captured output is byte-capped. An anonymous or delete-on-close temporary file permits independent FFprobe and FFmpeg inspection of the captured bytes. The verifier checks that the output contains one FFV1 video track, the expected dimensions, a zero-origin sequence with the verified spacing and duration, and the complete matching decoded frame hashes in order. It rejects incomplete, duplicated, or unexpected frame evidence before releasing bytes. The disposable test also compares full decoded pixel buffers and source markers independently of the renderer. No staged output is written into the recording archive.

**Resource and deadline limits.** The Increment 5 30 s validity, plan attempt budget, and 32 MiB per-file and 64 MiB per-plan digest limits stay in force, including the final rehash. The 25 s cooperative operation deadline starts before initial event authorization. Rendering supports at most 180 included frames, a 12 s selected interval, 1,024 inspected source packets across at most 65 s of source media, and actual dimensions up to 1920 × 1080. Output is capped at 24 MiB, each packet or hash ledger at 256 KiB, and each rendering or inspection subprocess at 7 s or the remaining operation time, whichever is shorter. FFmpeg has a 32 MiB single-allocation ceiling for probing and decoding, and a 72 MiB single-allocation ceiling for encoding to accommodate FFV1's 1080p packet scratch space. The bounded collector terminates and reaps a child on timeout or overflow. There is at most one managed source handle per render. Temporary inspection storage closes on every exit. The capped output buffer and immutable copy can briefly coexist in memory. Checkpoints prevent launching new work after expiry. A synchronous policy, OS operation, or native subprocess cannot be interrupted instantly in response to revocation. These are application limits and per-allocation ceilings. They do not impose an OS-wide native memory or CPU quota.

**Pre-change indexing gate.** On Windows, `py -B -m unittest discover -s tests -p test_live_recording_index.py -k test_large_archive_yields_to_live_notifications_and_uses_bounded_work -v` passed in 4.452 s. The fixture processed 180 old rows in batches of four and registered the live recording in 178.00 ms during the 150 ms held probe.

**Native development failures.** The initial FFmpeg command paired a requested frame rate with passthrough mode, which FFmpeg 9.1 rejected. The next draft used a 1 ms encoder clock and produced excess frames that the ledger rejected. The corrected encoder uses the independently verified frame duration as its clock and confirms the resulting Matroska packet timing and every decoded hash. The first two-camera run then revealed an FFV1 allocation failure. A short synthetic 1080p reproduction measured one requested 68,614,816-byte packet scratch allocation. The encoder received a separate per-allocation limit, with the 24 MiB output cap and 32 MiB inspection ceiling retained. A generated 1080p rendering case was added alongside the smaller reordered fixture.

**Focused verification.** The final rendering suite passed 11/11 in 12.440 s and the unchanged consumption suite passed 12/12 in 1.411 s. The 30-frame reordered H.264 fixture uses a 360,000-tick native origin at 1/90,000. It rendered source ordinals 1–19, starting at native PTS 364,500 on a non-keyframe and excluding ordinal 20 at the exclusive endpoint. All 19 decoded output pixel buffers matched the relevant source frames byte-for-byte. Independently decoded source markers, packet order, output spacing of 50 ms and total presentation duration of 950 ms also matched. A separate test rendered a single 50 ms frame, and the 1080p fixture rendered nine frames totaling 450 ms under the encoder allocation ceiling. The partial-plan test retained its explicit gap. Failure cases verified unsupported variable timing, policy and final-delivery revocation, original-plan expiry, deleted and reindexed replacement media, native output overflow and timeout, staged verification failure, a final digest mismatch, and closure of source handles, temporary files and children.

| Focused suite (`py -u -B -m unittest discover -s tests -p test_NAME.py -v`) | Observed result |
| --- | --- |
| `event_retrieval`, `event_association`, `event_persistence` | 11/11 in 1.138 s, 8/8 in 0.161 s, 10/10 in 1.500 s |
| `recording_catalog`, `recording_media_queries`, `live_recording_index` | 13/13 in 3.924 s, 13/13 in 2.968 s, 13/13 in 6.769 s |
| `recording_media`, `recording_packet_seek`, `recording_decoder` | 22/23 in 1.623 s, 12/13 in 2.918 s, 10/11 in 4.726 s, with one platform skip each |
| `recording`, `recording_http` | 18/18 in 3.129 s, 14/14 in 8.072 s, including Chrome historical playback |

**Default regression.** Windows default discovery passed 348 of 393 in 309.083 s with 40 opt-in and five platform or fixture-capability skips (`default.log`). The previously timing-sensitive catalog coverage test passed at its unchanged 150 ms limit, and Chrome historical playback ran in default discovery. The full suite ran separately from the two-camera opt-in. Both production SQLite schemas and existing recording, packet-seek and decoder entry points stayed unchanged.

**Loopback fixture recovery.** The first 1080p run failed at the encoder allocation cap. The next run reached authorization for final delivery, but timing both renders before the held test changed which publication cycle it observed. The held test now starts when both disposable recorders are approaching their next rollover, issues a fresh plan, and tests that they actually publish and index while delivery is held. Timed renders run separately from the hold. Another trial encountered a coincident observation key from the other camera in the existing missing-bridge case. The case now removes every candidate with that deliberately omitted key and retains its original expected status. The association algorithm and its assertions stayed intact.

**Verified two-camera loopback.** The separate opt-in passed both cases in 117.415 s (`live-verified.log`). Two synthetic 1920 × 1080 sources ran at 20 fps. The renderer produced three individually verified artifacts, including a separate selection from the second segment of A's cross-segment event and one held render of a partial B plan that retained the gap at source ordinal 93. The denied case returned no output. The fixture checked the rendered endpoints against its independent marker and native presentation ledger. Three managed source opens closed. While the held trial ran for 17.484 s, each camera published and indexed one new MP4 and admitted 87 and 88 detector frames respectively. Both recording workers continued alongside the renderer. All five inspected exports decoded strictly, historical requests returned 401 without authorization and 206 with authorization, the event database bytes and prior recording rows stayed unchanged, and both databases passed integrity and foreign-key checks. No checked staging paths, fixture directories, or sampled loopback processes remained.

| Verified artifact | Included source ordinals | Frames | Duration | Encoded bytes | End-to-end | Independent source check | Encode | Output verification |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| B original session, segment 0 | 80–160 | 81 | 4.050 s | 475,670 | 3.642 s | 1.367 s | 0.914 s | 1.071 s |
| A original session, segment 1 | 620–768 | 149 | 7.450 s | 877,041 | 5.109 s | 1.694 s | 1.364 s | 1.707 s |
| B original session, segment 0, held partial plan | 80–92 | 13 | 0.650 s | 76,497 | 16.718 s | 0.379 s | 0.299 s | 0.278 s |

End-to-end time includes the authorized handoff, digest checks and final policy decisions. The held result also includes the deliberate publication wait. The Python parent used 1.172 s and 0.250 s of CPU across the two timed renders. Its sampled RSS was 50,925,568 → 51,564,544 bytes for B and 50,978,816 → 51,277,824 bytes for A. These are before-and-after samples of the Python fixture and its threads. They exclude native subprocess memory and CPU, and are not peak RSS or isolated renderer CPU.

**Reproduction.** The development host ran Windows build 26300 on an AMD Ryzen 5 7520U, using Python 3.12.2, FFmpeg and FFprobe 9.1, and MediaMTX 1.23.0 on PATH. Set `LAVN_TEST_BROWSER` to the local Chrome executable for historical playback regression. Run the opt-in independently of default discovery. Development logs are under `$env:TEMP/lavn-event-rendering`.

```powershell
py -u -B -m unittest discover -s tests -p test_event_rendering.py -v
py -u -B -m unittest discover -s tests -v
$env:LAVN_RUN_EVENT_ASSOCIATION = '1'
py -u -B -m unittest discover -s tests -p test_association_media.py -v
Remove-Item Env:LAVN_RUN_EVENT_ASSOCIATION
```

| Criterion | Windows synthetic evidence |
| --- | --- |
| ER-1 | **PASS.** The renderer selects one original in-memory span and retains its verified event, source and recording provenance in the authorized artifact. Copied and altered selections are rejected. |
| ER-2 | **PASS.** Event and recording grants are checked separately on entry and before bytes are released. Tests exercised revocation, failure and a grant for a different event. |
| ER-3 | **PASS.** The generated test tracked one managed source open. Boundary revalidation, independent source decode, encoding and final rehash use that open, which closes before return. |
| ER-4 | **PASS.** The independent reordered fixture checked all 19 included markers and pixel buffers, non-keyframe entry and exclusive-end exclusion. One-frame and 1080p cases pass. |
| ER-5 | **PASS.** Exact rational packet and decode checks verify zero origin, 50 ms spacing and 950 ms half-open duration in the reordered fixture. |
| ER-6 | **PASS.** Selected partial-plan spans retain their explicit gaps, unresolved selections produce no video and unsupported timing is rejected. |
| ER-7 | **PASS.** Tests exercised stale and invalid plans, deleted and reindexed media, changed final digest, changed boundary evidence, denial and unavailable policy. |
| ER-8 | **PASS.** Output-cap and timeout cases produce typed failures without publication. Tests verified child exit and source-handle and staged-file cleanup. The separately capped 1080p encoder passed. |
| ER-9 | **PASS.** The held rendering trial verified a new indexed recording per camera and continued detections. All five inspected recordings decoded strictly and historical authorization stayed operational. |
| ER-10 | **PASS.** Focused and full default regressions passed with declared skips. Syntax, whitespace, read-only scope, database integrity, staging cleanup and managed-handle cleanup were verified. |

**Overall verdict.** PASS for supported synthetic Windows single-span rendering. The next increment is a disposable authorized handoff of one verified artifact to a local player, with rendered-boundary and media-duration checks. Browser playback, multi-span composition, production capture UTC, physical-camera timing, Raspberry Pi deployment and formal CLP-1 / VT-5, SEC-2 / VT-8 and other system verification remain open. NET-2 remains 5 ± 1 fps, RM-7 remains PARTIAL PASS, and production automatic retention deletion stays disabled.

### P3 Phase 3C Increment 5 authorized retrieval-plan consumption

**Internal handoff.** The retrieval planner attaches frozen proof to each verified span before issuing a supported or partial plan. The proof retains the original canonical segment and reference identity, bounded media digest, verified source frames, native PTS, origin, exact time base and frame duration. The original plan retains the event, collector-run, source-context, and gap provenance. The private handoff binds proof to the exact issued plan and process ID. The trusted caller selects the exact original span object; constructed copies, altered selections and other plans cannot be used in its place. An original gap remains independently selectable as a typed gap outcome. Success on a partial plan retains all of its gaps in the evidence handed to the sink. No archive cache or serialized plan is used.

**Freshness.** The plan expires at 30 s from its completion on a monotonic nanosecond clock. This provisional process-local validity governs consumption only. It is separate from detector freshness, event time, capture timing and retention. The issuing planner captures an injectable clock and the consumer uses that same clock. The exclusive deadline is enforced before media open, between digest chunks, before packet inspection, before decode and before delivering evidence. An invalid or backwards clock fails closed. Retries reuse the original deadline. Copied plans and plans from another process are rejected before media access.

**Authorized consumption and ownership.** `consume_event_span(plan, selected, access, context, consumer)` opens one canonical recording through `RecordingMediaAccess.open_recording` and uses that handle through digest comparison, seek, packet resolution, exact boundary decode and delivery to the trusted sink. The sink receives immutable local boundary positions, decoded frame SHA-256 values, original scoped source and presentation evidence, span and gap provenance. It receives no handle, path or media-access token. A denial or policy failure exposes only its status. The existing managed open checks policy before its catalog and filesystem lookup. The consumer compares digest and current media extent, verifies start and last included PTS against the original origin and time base, and verifies the exclusive endpoint from the original last-frame duration and matching inspected version. It seeks only to included frame starts. The context manager closes the handle when the sink returns or when checks fail. This verifies boundary evidence for a single range. Production event authorization and continuous playback across ranges remain open.

**Resource limits.** A plan allows up to 32 admitted attempts, including failed opens and inspection, with one active consumption per plan and one managed open per attempt. Hashing uses the existing 32 MiB file-size and 64 MiB aggregate byte limits per plan, reserving bytes before each digest even if the snapshot subsequently fails. Each attempt has at most two included boundary checks, each using the existing bounded packet and decoder steps with 5 s per native child, and a 25 s cooperative operation deadline. The 30 s plan deadline can stop work sooner. Checkpoints prevent starting new stages after either deadline. In-flight calls can run to the native timeout, and a trusted sink must return promptly; the cooperative check cannot preempt synchronous OS I/O or arbitrary sink code. Managed snapshot checks preserve the existing limitations on privileged in-place writers and mid-operation authorization revocation. No SQLite transaction spans media inspection.

**Pre-change indexing gate.** `py -B -m unittest discover -s tests -p test_live_recording_index.py -k test_large_archive_yields_to_live_notifications_and_uses_bounded_work -v` passed in 5.635 s on Windows. The 180-row fixture registered live footage in 207.43 ms during a 150 ms held probe using batches of four. This is the unchanged prioritized-registration gate.

**Focused regressions.** The existing suites used default flags and disposable Windows fixtures. The table names can be used as `test_NAME.py` in `py -u -B -m unittest discover -s tests -p test_NAME.py -v`.

| Focused suite | Observed result |
| --- | --- |
| `event_retrieval`, `event_association`, `event_persistence` | 11/11 in 1.134 s, 8/8 in 0.171 s, 10/10 in 1.520 s |
| `recording_catalog`, `recording_media_queries`, `live_recording_index` | 13/13 in 3.718 s, 13/13 in 2.871 s, 13/13 in 7.805 s |
| `recording_media`, `recording_packet_seek`, `recording_decoder` | 22/23 in 1.511 s, 12/13 in 2.872 s, 10/11 in 4.600 s, with one platform skip each |
| `recording`, `recording_http` | 18/18 in 3.363 s, 14/14 in 9.408 s, including Chrome historical playback |

**Consumption checks.** Focused consumption passed 12/12 in 1.427 s (`consumption-final.log`). The generated H.264 case used 30 marked B-frames, a 360,000-tick origin and a 1/90,000 time base. It consumed included frames at 364,500 and 490,500 ticks (50,000 and 1,450,000 µs local), and rejected an exclusive-end selection at 1,500,000 µs. Distinct decoded frame hashes came from the same authorized descriptor used for version verification. Another valid generated MP4 replaced the original. Consumption rejected it against the old index snapshot and again after the disposable index accepted its new snapshot. Deterministic tests exercised the exact freshness boundary, rollback, a copied plan, cross-segment and partial selections, revocation and policy errors before lookup, deletion, digest mismatch, catalog contention, and cleanup on native boundary or sink failure. One test expired the plan between the packet result and the decoder launch and verified the decoder did not start. Another checked the operation counter after failed attempts, and a nested sink call could not start a second open for the same plan.

**Two-camera loopback.** The separate generated-and-live run passed both cases in 107.378 s (`live.log`). Two disposable marked 1080p20 sources yielded three post-commit plans. Four timed consumptions delivered both verified boundary hashes to the sink, including two independent selections across the A cut at source ordinals 619 and 620. A's two local intervals were `[24,000,000, 30,000,000)` and `[0, 7,450,000)` µs. B used `[3,000,000, 7,050,000)` µs before reconnect and `[2,000,000, 6,050,000)` µs afterward, in separate sessions and source generations. The independently inspected 2,574 recording frames established the expected PTS and source identities. Their complete fixture inspection took 7.297 s across five MP4s. The partial B plan preserved the gap at omitted source ordinal 93 both when submitting its verified span and when selecting the gap directly. Reusing the same grant after revocation returned a redacted denial, and the injected 30 s clock produced `expired_plan` without another managed open.

| Two-camera measurement | Observed result |
| --- | --- |
| Normal consumption latency, 4 spans | 260.492 ms min, 363.467 ms median, 469.667 ms max |
| Managed digest verification, 4 spans | 0.582 ms min, 0.671 ms median, 1.200 ms max |
| Packet resolution and boundary decoding, 4 spans | 256.261 ms min, 354.800 ms median, 461.101 ms max |
| Consumption managed opens and confirmed closes | 6, covering four timed spans, a partial-plan span, and a deliberately held sink trial |
| Deliberately held plan with scoped consumption | 18.515 s, with 93 detector admissions and one newly indexed MP4 per camera during the trial |

The timed samples exclude the deliberate wait. The recorder for A stayed active across the B source reconnect. Both cameras continued publishing, all five inspected clips decoded strictly, and historical playback returned 401 without authorization and 206 for authorized ranges. Event database bytes and previously indexed rows stayed unchanged. Both databases passed `integrity_check` and `foreign_key_check`.

**Full regression and cleanup.** Default Windows discovery passed 337 of 382 in 301.168 s (`default.log`), with 40 opt-in and five platform or fixture-capability skips. The previously timing-sensitive coverage test passed with its unchanged 150 ms catalog budget. Chrome historical playback and the generated boundary and replacement checks ran in default discovery. Python syntax, tracked and new-file whitespace, read-only scope and changed-material credential-pattern checks passed. Post-run inspection found no remaining checked fixture directories or sampled loopback processes. Both production SQLite schemas and the production recording, access, packet and decoder entry points stayed unchanged.

| Criterion | Windows synthetic evidence |
| --- | --- |
| PC-1 | **PASS.** The private handoff binds exact selections and native boundary proof to the issued process-local plan. Copied plans, altered selections and unsupported states fail closed. |
| PC-2 | **PASS.** An injected clock verified the exclusive 30 s deadline, rollback, rejection after a delayed open, and stopping after packet resolution before decoder launch. |
| PC-3 | **PASS.** The sink consumed both sides of the cross-segment plan separately and received the explicit interior gap with a selected partial-plan span. |
| PC-4 | **PASS.** All admitted media attempts made a fresh authorized managed open. The same grant was rejected after revocation before any catalog lookup. Policy failures also returned a redacted result. |
| PC-5 | **PASS.** Deleted recordings and digest mismatches failed closed. A valid generated replacement was rejected again after it was indexed under the same canonical identity. |
| PC-6 | **PASS.** Generated and loopback cases decoded exact included boundary frames through the same open used for the digest. Exact timing proof verified the exclusive endpoint. |
| PC-7 | **PASS.** Tests exercised typed expiry, denial, invalid selection, unresolved plan, explicit gap, boundary and sink failures, media version change, missing media and catalog contention. |
| PC-8 | **PASS.** Tests verified work caps and handle release after successful, expired, changed, limited and failed operations. Requests already expired at entry and denied authorization opened no media. |
| PC-9 | **PASS.** Both cameras admitted 93 new detector frames and indexed a new recording during the held trial. Historical access and strict decoding remained operational. |
| PC-10 | **PASS.** The focused and full default suites passed with declared skips. Read-only operation, both database integrity checks, managed-handle cleanup and disposable-fixture cleanup were verified. |

**Overall verdict.** PASS for synthetic Windows plan-consumption feasibility. The sink consumed decoded boundary-frame evidence for one authorized span at a time. Continuous rendering, event-level authorization, physical-camera timing, production model selection and capture UTC, Raspberry Pi deployment, and formal CLP-1 / VT-5, SYS-6 / VT-7, DET-1 / VT-3, STO-1 / VT-6 and SEC-2 / VT-8 remain open. NET-2 remains 5 ± 1 fps, RM-7 stays PARTIAL PASS, and production automatic retention deletion stays disabled. The next increment is a disposable single-span renderer with an explicit event-level grant and verification of its rendered presentation boundaries.

**Reproduction.** The development host ran Windows build 26300 on an AMD Ryzen 5 7520U with Python 3.12.2, FFmpeg and FFprobe 9.1, and MediaMTX 1.23.0 on PATH. Set `LAVN_TEST_BROWSER` to the local Chrome executable for the historical playback regression. Run the opt-in separately from default discovery. The development logs are under `$env:TEMP/lavn-event-consumption`.

```powershell
py -u -B -m unittest discover -s tests -p test_event_consumption.py -v
py -u -B -m unittest discover -s tests -v
$env:LAVN_RUN_EVENT_ASSOCIATION = '1'
py -u -B -m unittest discover -s tests -p test_association_media.py -v
Remove-Item Env:LAVN_RUN_EVENT_ASSOCIATION
```

### P3 Phase 3C Increment 4 bounded event-footage retrieval planning

**Plan contract.** The trusted internal `plan_event_retrieval` takes a validated committed event, its Increment 3 association, bounded independent source and recording references, the existing `RecordingMediaAccess` service, and a trusted authorization context. Its frozen result retains the event, collector and original observation provenance, independently known source window, authorized anchor locations, ordered canonical spans, and typed gaps. Status distinguishes a supported evidence window, partial availability, unresolved evidence, authorization denial and resource exhaustion. The managed check is point-in-time evidence. A later use requires fresh authorization and media validation.

**Window and continuity.** A closed event uses the first and latest qualifying observations from the committed transitions. Open or administratively recovered events use first and confirmation. Where a required bridge is missing, a known subwindow can still produce spans and reports an unresolved endpoint. Host decisions and recovery times do not supply presentation positions. The planner uses the fixture run, camera, publisher generation, and frame sequence to enumerate the inclusive source window. It requires unique source matches inside trusted coverage certificates and reports absent or ambiguous references. In one recording it joins adjacent source frames only when their presentation intervals meet. Across segments, consecutive source markers must meet a verified segment end and the next segment's zero origin inside the same session. Session boundaries, missing source ordinals and discontinuous local presentation produce explicit gaps without invented durations. Capture UTC and session-relative positions remain unknown.

**Authorized version and positions.** The disposable inspector decodes bounded marker stripes and corroborates native PTS with the independent packet ledger. It retains the packet duration for each independently paired frame and a SHA-256 digest of the inspected MP4 obtained from the same authorized managed handle. Planning opens each candidate identity through `open_recording`, whose policy decision precedes the catalog lookup and filesystem access. A descriptor for that identity, a matching bounded digest, and position checks against the current verified duration and any narrower catalog extent are required. The planner uses exact rational arithmetic and publishes integer microseconds only. The existing seek, packet resolver and decoder verify the first and last included frames. A final frame lacking a supported duration leaves its interval unresolved and can still retain its exact authorized anchor. The exclusive end is never used as a seek target. Independently inspected interior references support the span between the checked boundaries.

An authorization denial or unavailable authorization policy produces the same redacted plan with no event window, recording IDs, durations, paths or prior spans. Missing recordings, deletion after association, replacement, unsafe or unavailable media, contention and an unbound version are explicit outcomes. The planner writes neither database and opens no raw recording path. Original event association remains available independently.

**Work limits.** One window covers at most 1,024 source ordinals and a 120 s host-observation span. The existing trusted reference limits allow 2,048 detector references, eight recording identities, 1,024 recorded frames per reference, and 16 coverage certificates. At most 16 spans and 32 gaps are returned. The planner attempts at most one managed open and exact catalog lookup per candidate identity, holds at most one handle at a time, and holds no SQLite transaction across media I/O. SHA-256 reads 128 KiB chunks up to 32 MiB per recording and 64 MiB per plan. Each attempted digest reserves its file size before reading, including attempts that end with a changed snapshot or a failed read. Boundary verification uses the existing per-child 5 s and output limits (4 MiB packet ledger and 256 KiB decoder evidence), with at most two boundary checks per span. The 45 s planning budget stops new opens and hashing at expiration and reserves 10 s before starting each packet-plus-decoder boundary check. The independent fixture inspector uses a separate 55 s aggregate deadline, 12 s FFprobe and 18 s deadlines per FFmpeg invocation, at most 1,025 frames to detect overflow, and output caps of 256 KiB for probe JSON, 9,184,000 bytes for raw stripes, and 512 KiB for decoded timestamps. Work never scans the archive outside the supplied reference set. Exceeding evidence or output caps returns a typed resource-limit result.

**Pre-change indexing gate and focused checks.** On Windows, `py -B -m unittest discover -s tests -p test_live_recording_index.py -k test_large_archive_yields_to_live_notifications_and_uses_bounded_work -v` passed in 6.149 s with 180 old rows and batches of four. Live registration took 183.29 ms during the 150 ms held probe. The first complete focused planning run passed 11/11 in 1.191 s. The initial focused draft tried to register a conflicting replacement through the normal publication API, which correctly rejected it. The disposable test now explicitly simulates an index repair before asserting the independently recorded digest still rejects the replacement. An initial opt-in launch also exposed an import-order error in the fixture, corrected before media testing.

| Focused suite (`py -u -B -m unittest discover -s tests -p test_NAME.py -v`) | Result |
| --- | --- |
| `event_association`, `event_persistence`, `event_confirmation` | 8/8 in 0.173 s, 10/10 in 1.469 s, 11/11 in 0.003 s |
| `recording_catalog`, `recording_media_queries`, `live_recording_index` | 13/13 in 4.095 s, 13/13 in 3.064 s, 13/13 in 7.064 s |
| `recording_media`, `recording_packet_seek`, `recording_decoder` | 22/23 in 1.698 s, 12/13 in 2.827 s, 10/11 in 4.810 s, with one platform skip each |
| `recording`, `recording_http` | 18/18 in 3.221 s, 14/14 in 9.009 s, including Chrome historical playback |

The generated-media planner test registered a 30-frame marked B-frame MP4 with a 360,000-tick origin at 1/90,000. It verified source frames 1 through 29 as `[50,000, 1,500,000)` µs through managed seek and decode. Separate deterministic cases cover missing and overlapping source evidence, generation mismatch, unknown and invalid timestamp intervals, open and recovered events, missing media, deletion, replacement before and after reindexing, denial before lookup, catalog contention, caps and handle cleanup.

**Full default regression.** Windows default discovery passed 325 of 370 in 296.725 s, then passed 325 of 370 in 297.076 s after accounting for files whose digest attempt fails. Both runs had 40 opt-in and five platform or fixture-capability skips. The final focused planner suite passed 11/11 in 1.169 s, including the failed-digest budget check. The previously timing-sensitive catalog coverage test passed in both default runs and the focused catalog query suite. The 150 ms catalog budget and existing assertions stayed in place. The generated managed-boundary test, indexing gate and Chrome historical playback all ran in default discovery. See `default.log`, `default-final.log` and `event-retrieval-accounting.log` in the evidence directory below.

**Independent loopback evidence.** The separate generated-and-live opt-in passed both cases in 107.607 s (`live-final.log`). The two 1080p20 sources produced three committed observed-terminal events, nine verified anchors and four supported recording spans. Both B cases reused source ordinals 80–160 in different publisher generations, detector reader generations and recording sessions. The A event crossed a cut between source ordinals 619 and 620 while retaining its original recorder. The observer independently checked every requested ordinal against its decoded marker and packet PTS/duration ledger. The segment endpoints use separate local timelines.

| Event | Segment | Inclusive source ordinals | Verified local span (µs) |
| --- | --- | --- | --- |
| B, publisher generation 1 | B original session, 0 | 80–160 | `[3,000,000, 7,050,000)` |
| A, publisher generation 1 | A session, 0 | 500–619 | `[24,000,000, 30,000,000)` |
| A, publisher generation 1 | A session, 1 | 620–768 | `[0, 7,450,000)` |
| B, publisher generation 2 | B reconnected session, 0 | 80–160 | `[2,000,000, 6,050,000)` |

Removing the interior reference for source ordinal 93 in the original B event produced two verified spans and one `missing_source_evidence` gap of unknown duration. The denied plan returned only its redacted status. The authorized spans used one, two and one exact catalog lookups and managed opens in the three normal plans. Both cameras indexed one new MP4 and admitted 105 detector frames each during a separate 20.891 s plan with one deliberately held managed handle. That handle was closed before returning. Both cameras continued publishing, all five inspected exports passed strict decode, and historical HTTP returned 401 without authorization and 206 for authorized ranges. Committed event bytes and prior catalog rows remained unchanged, and both databases passed `integrity_check` and `foreign_key_check`.

| Loopback measurement | Observed result |
| --- | --- |
| Normal planning latency, 3 cases | 280.312 ms min, 282.400 ms median, 890.590 ms max |
| Managed independent inspection, 5 MP4s | 620.956 ms min, 1,592.452 ms median, 1,751.988 ms max |
| Inspection window and evidence retained | 7.172 s, 35 fresh admissions per camera, 2,579 unique recorded frames, 775 detector references, three coverage ranges |
| Six process samples during independent inspection | 37.91% of one logical CPU and 182.81 MiB peak simultaneous RSS for the fixture, recorder and detector processes |

The resource samples exclude publishers, relay and short-lived inspection subprocesses. Normal planning latency excludes the intentional handle hold. The digest-budget follow-up changes accounting for failed reads without changing the expected fixture spans. It has a separate regression that changes the first handle's snapshot after reading and checks that its reserved bytes still count when the second recording is considered.

**Reproduction.** The development host ran Windows build 26300 on an AMD Ryzen 5 7520U with Python 3.12.2, FFmpeg and FFprobe 9.1, and MediaMTX 1.23.0 on PATH. Set `LAVN_TEST_BROWSER` to Chrome for historical playback regression. Run the opt-in independently of default discovery. The development logs are under `$env:TEMP/lavn-event-retrieval`.

```powershell
py -u -B -m unittest discover -s tests -p test_event_retrieval.py -v
py -u -B -m unittest discover -s tests -v
$env:LAVN_RUN_EVENT_ASSOCIATION = '1'
py -u -B -m unittest discover -s tests -p test_association_media.py -v
Remove-Item Env:LAVN_RUN_EVENT_ASSOCIATION
```

| Criterion | Windows synthetic evidence |
| --- | --- |
| RP-1 | **PASS.** Frozen plan, evidence window, span, location and gap records preserve original provenance and bounded exact references. |
| RP-2 | **PASS.** Open and recovered cases stop at confirmation. Closed cases use the latest qualifying observation. An unresolved qualifying endpoint stays explicit. |
| RP-3 | **PASS.** The two-camera oracle independently calculated same-segment spans, and verified both sides of the A segment cut. |
| RP-4 | **PASS.** Missing segments, missing interior references, overlapping intervals, duplicate matches and unsupported cross-session continuity all produced explicit gaps. |
| RP-5 | **PASS.** Exact rational conversion verified nonzero origin, reordered packets, inclusive starts, verified exclusive ends, missing durations and fractional-position rejection. |
| RP-6 | **PASS.** Boundary checks ran through authorized managed opens, packet resolution and exact frame decoding. The digest binds the entire independently inspected media version. |
| RP-7 | **PASS.** Deletion, unindexed or invalid media, replacement including a newly indexed replacement, unknown digest and denial fail closed. Denial preceded lookup and the result carried no recording or event metadata. Existing secure open tests rejected unsafe paths and aliasing. |
| RP-8 | **PASS.** Reference and digest caps, bounded child inspection, one managed handle, release on failed verification, and immutable provenance were verified on disposable fixtures. |
| RP-9 | **PASS.** The held-plan trial admitted fresh detections and indexed one new recording per camera. Committed event evidence, five strict exports and historical access remained operational. |
| RP-10 | **PASS.** Both default runs passed with declared skips. Database integrity, read-only scope, Python syntax, whitespace, managed-handle cleanup, and post-run disposable fixture checks passed. |

**Overall verdict.** PASS for synthetic Windows retrieval-planning feasibility. The fixture establishes scoped footage spans and explicit gaps inside the available evidence window. Production capture UTC, session-relative positions, actual event lifetime, future media availability, physical-camera timing, Raspberry Pi capacity and deployment, and formal CLP-1 / VT-5, SYS-6 / VT-7, DET-1 / VT-3, STO-1 / VT-6 and SEC-2 / VT-8 remain open. NET-2 remains 5 ± 1 fps, RM-7 stays PARTIAL PASS, and automated production deletion stays disabled. The next increment is a disposable internal handoff that revalidates authorized span boundaries and version when consuming a plan, including expiry, replacement and gaps.

### P3 Phase 3C Increment 3 read-only event-to-recording association

**Read boundary.** `read_committed_event` opens the supplied trusted event database with SQLite URI mode `ro` and query-only enabled. A single read transaction validates the existing v1 schema and reads one primary-key row with bounded payload sizes. Reconstructed confirmation and closure data must pass the existing validation and re-encode to the stored payload, with coherent event, run, camera and transition identities. The outcome distinguishes open, closed, recovered, missing, unavailable, incompatible and invalid requests. The reader closes before media inspection and never claims ownership. Association uses the existing v2 `RecordingCatalog.get_recording` API for at most three exact identities per event. It receives metadata only and never opens a media path.

**Reference bridge.** A trusted observer supplies immutable detector references keyed by collector run, camera, model version, activation, reader generation, frame sequence and observed host time. The reference joins this identity to a decoded synthetic source marker. A separate trusted observer supplies bounded source-marker and decoded presentation evidence from canonical finalized recording segments. Reference coverage certifies exhaustive eligibility for the supplied source-sequence ranges. It is not inferred from a plausible nearby match. Source marker identity includes the physical fixture-run ID, camera, publisher generation and frame ordinal. Collector and source identities remain distinct in the interface even when a test uses the same UUID for both.

**Association results.** Each event returns separate immutable anchors for first qualifying, confirmation and the latest qualifying evidence from a committed observed terminal. Open and administratively recovered events return the first two. Results include event and collector identity, original evidence, detector and recording reference identities where established, a canonical segment where verified and the presentation evidence or explicit unresolved status. Missing bridges or recordings, foreign identities, duplicate evidence, distinct candidate segments, insufficient coverage, invalid or unavailable catalogs, incomplete timing, out-of-range or unrepresentable positions and resource caps all fail closed. Candidate ambiguity is evaluated before catalog lookup. There is no publication-time or nominal-frame-rate fallback.

For a verified segment, exact arithmetic computes `(packet_pts - origin_pts) × time_base`. Only an exact integer microsecond inside `[0, duration)` is returned. A known catalog media interval provides an additional extent check. It does not create a verified session-relative position. Session-position and production capture UTC stay unknown in this increment. A surviving canonical segment is point-in-time evidence and media retrieval still requires the existing authorization and managed access boundary. The anchors describe discrete evidence, with no assertion about continuous event footage.

**Bounds and inspection.** The association accepts up to 2,048 detector references, eight candidate recordings, 1,024 decoded frames per recording and 16 coverage ranges. The trusted test inspector cross-checks the decoded gray marker stripe and showinfo timestamps against an independently probed complete packet PTS ledger, sorted by presentation time. It requires one-to-one correspondence, unique native PTS and markers, monotonic decode-order DTS and positive packet durations. A corroborated stream start and first packet presentation time provide the local origin. No catalog read transaction remains open during inspection. Each scan limits packets and frames, native subprocess time, frame-buffer width and height, and aggregate inspection time. The generated reorder test uses B-frames with a nonzero presentation origin.

**Pre-change gate.** The unchanged `py -B -m unittest discover -s tests -p test_live_recording_index.py -k test_large_archive_yields_to_live_notifications_and_uses_bounded_work -v` passed in 4.046 s before edits. The 180-row fixture registered a live segment in 172.29 ms with a 150 ms held probe and batch size four.

**Recovered verification.** The prior focused run passed association 8/8 (0.156 s), persistence 10/10 (1.445 s), event confirmation 11/11 (0.002 s), detector input 11/13 (1.184 s), catalog 13/13 (3.534 s), media access 22/23 (1.360 s), packet seek 12/13 (2.589 s), decoder 10/11 (4.464 s), recording 18/18 (3.066 s), live index 13/13 (6.786 s) and historical playback 14/14 (7.885 s). Before that focused run, the new deterministic fixture failed setup because its synthetic session ID omitted the six microsecond digits required by the catalog. The fixture ID was corrected without changing the assertions. The earlier default suite ran 359 tests in 4,518.992 s with 45 skips and one error. The unchanged `test_coverage_work_limit_never_reports_partial_absence_or_counts` reached the existing 150 ms catalog deadline. The cause of the long run and the deadline error was not established. The recovered media evidence is from the successful independent opt-in run and precedes this failed default suite.

**Final Windows regression.** The unchanged catalog query suite passed 13/13 in 4.024 s, including the case that previously reached the deadline. Default discovery passed 314 of 359 in 300.232 s with 40 opt-in skips and five platform or fixture-capability skips. The generated B-frame case, live indexing regression gate and Chrome historical playback ran in the default suite. The default run and live opt-in ran separately. No assertions or budgets changed during the reruns. The corresponding logs are `coverage-rerun.log`, `default-rerun.log` and `association-media.log` in the evidence directory below.

**Independent media results.** The media opt-in passed both tests in 105.774 s on the Windows development host using FFmpeg/FFprobe 9.1 and MediaMTX 1.23.0. The generated MP4 case verified 30 decoded scoped markers in a B-frame stream with packet PTS out of presentation order. It recovered an origin of 360,000 ticks and last PTS of 490,500 at a 1/90,000 time base. The live fixture then streamed two synthetic 1080p20 sources with seven complementary-cell marker bands. Six bands carry the run UUID and the seventh carries camera, publisher generation and frame ordinal. The detector decoded the marker at admission. All persisted live detector source PTS fields were empty. The independent recording inspection decoded 2,574 unique markers across five MP4s. A fixture oracle used those decoded markers and the packet ledger to check segment identity and native PTS. The declared event windows placed A's first and confirming frames before a segment cut and its final qualifying frame after the cut, while both B events were within single segments on either side of a reconnect.

| Camera and publisher generation | Anchor | Source ordinal | Session and segment | PTS / origin at 1/90,000 | Local offset (µs) |
| --- | --- | ---: | --- | --- | ---: |
| A, 1 | First | 500 | A session, 0 | 2,173,500 / 13,500 | 24,000,000 |
| A, 1 | Confirmation | 512 | A session, 0 | 2,227,500 / 13,500 | 24,600,000 |
| A, 1 | Latest | 768 | A session, 1 | 666,000 / 0 | 7,400,000 |
| B, 1 | First | 80 | B original session, 0 | 283,500 / 13,500 | 3,000,000 |
| B, 1 | Confirmation | 92 | B original session, 0 | 337,500 / 13,500 | 3,600,000 |
| B, 1 | Latest | 160 | B original session, 0 | 643,500 / 13,500 | 7,000,000 |
| B, 2 | First | 80 | B reconnected session, 0 | 238,500 / 58,500 | 2,000,000 |
| B, 2 | Confirmation | 92 | B reconnected session, 0 | 292,500 / 58,500 | 2,600,000 |
| B, 2 | Latest | 160 | B reconnected session, 0 | 598,500 / 58,500 | 6,000,000 |

The run log retains the exact canonical session IDs. B's reader generation changed from 2 to 3 with a new recording session, and A retained generation 1 and its original recorder process. The live test resolved nine expected anchors and kept six deliberately modified first-anchor cases unresolved. They exercised missing bridge, wrong reader generation, wrong camera, duplicate bridge, multiple candidate segments and insufficient coverage. The other anchors in those negative-case calls remained individually evaluable. Both recorders continued publishing and indexing, the five inspected MP4s passed strict decode, and the existing historical endpoints returned 401 and 206 as appropriate. Event database bytes and the recording index row snapshot matched before and after association. Both databases passed integrity and foreign-key checks.

| Measurement | Observed result |
| --- | --- |
| Committed-event read plus association, 3 cases | 8.056 ms minimum, 8.418 ms median, 15.977 ms max |
| Independent MP4 inspection, 5 files | 297.794 ms minimum, 772.548 ms median, 781.168 ms max |
| Inspection window | 3.421 s, with 17 new detector admissions per camera |
| Evidence retained | 734 detector references, 2,574 recorded frames, 3 coverage ranges |
| Raw marker stripe cap | 9,184,000 bytes per inspection subprocess |
| Sampled fixture, recorder and detector processes, 6 samples | 39.28% of one logical CPU and 184.98 MiB peak simultaneous RSS |

The process sample excludes the publisher, relay and short-lived inspection subprocesses. The per-file latency includes FFprobe and decoding. The stripe cap applies to captured raw marker bytes. These Windows measurements are limited to the disposable fixture and establish discrete evidence positions.

**Reproduction.** Use Python 3.12.2 and the installed Windows FFmpeg, FFprobe and MediaMTX tools on PATH. Set `LAVN_TEST_BROWSER` to the local Chrome executable for the browser regression. Run the default suite independently of the live fixture. Development logs are under `$env:TEMP/lavn-event-association`.

```powershell
py -u -B -m unittest discover -s tests -p test_event_association.py -v
$env:LAVN_RUN_EVENT_ASSOCIATION = '1'
py -u -B -m unittest discover -s tests -p test_association_media.py -v
Remove-Item Env:LAVN_RUN_EVENT_ASSOCIATION
py -u -B -m unittest discover -s tests -p test_recording_media_queries.py -v
py -u -B -m unittest discover -s tests -v
```

| Criterion | Windows feasibility verdict and evidence |
| --- | --- |
| EA-1 | **PASS.** Deterministic cases exercised committed-state retrieval, missing and incompatible inputs, and canonical catalog reads. The live snapshots and SQLite integrity checks verified both stores after association. The event and recording schema versions stayed at v1 and v2. |
| EA-2 | **PASS.** Detector admission and independent recording decode recovered the scoped markers. The recording inspection cross-checked decoded timestamps with the complete FFprobe packet ledger. |
| EA-3 | **PASS.** The fixture oracle verified the canonical segment and native presentation position for each of the nine expected anchors. |
| EA-4 | **PASS.** Deterministic tests covered exact arithmetic, the inclusive start and exclusive end, fractional microseconds and missing timing. The generated B-frame fixture verified reordered packets and a nonzero origin. |
| EA-5 | **PASS.** Both B events resolved within their own segments. A resolved across adjacent segments. These are discrete anchor positions. |
| EA-6 | **PASS.** Six deliberately altered live anchors and the deterministic missing, conflicting, incomplete and unsupported cases stayed unresolved. |
| EA-7 | **PASS.** Deterministic scope checks covered camera, collector run, activation, reader generation and publisher generation. B reused source ordinals after reconnect in a distinct generation and recording session while A continued. |
| EA-8 | **PASS.** Frozen provenance and cap tests bounded detector references, candidate recordings, per-recording evidence, coverage, and exact catalog lookups. The independent inspector enforced packet, frame, output and time limits. |
| EA-9 | **PASS.** Both cameras continued inference, recording and publication during the experiment. Persisted transitions survived inspection, all five inspected MP4s decoded strictly, and historical authorization returned 401 and 206. |
| EA-10 | **PASS.** The unchanged default rerun passed with declared skips. Python syntax, tracked and new-file whitespace, schema and read-only scope checks passed. The opt-in fixture verified owned children exited, and post-run inspection found no remaining checked fixture directories or known inspector processes. |

**Overall verdict.** PASS for synthetic Windows feasibility. This evidence supports future CLP-1 / VT-5 planning. Continuous interval coverage, physical-camera source identity, production capture UTC, Raspberry Pi performance and deployment, and formal CLP-1 / VT-5, SYS-6 / VT-7, DET-1 / VT-3, STO-1 / VT-6 and SEC-2 / VT-8 remain open. NET-2 remains 5 ± 1 fps, RM-7 remains PARTIAL PASS and automatic production retention deletion stays disabled. The next step is to verify a bounded read-only plan that reports retrievable ranges and gaps between qualified event anchors and validates each proposed range through existing authorized media access.

### P3 Phase 3C Increment 2 idempotent event persistence and restart recovery

**Experimental storage.** `experiments/event_persistence.py` opens an explicitly supplied trusted disposable path through stdlib SQLite. The event file uses application ID `0x4C564E45`, schema version 1, strict tables, DELETE rollback journaling, foreign keys, and `synchronous=FULL`. The opener checks both schema IDs and the expected table and index definitions. An existing incompatible file fails closed. This is a separate database from the recording index.

| Object | Contract |
| --- | --- |
| `collector_runs` | A unique 32-hex run ID with active, recovering or retired state. A partial unique index admits one active or recovering owner across connections. |
| `events` | An event ID primary key, run foreign key, camera ID, unique confirmation ID and immutable confirmation payload. One nullable terminal slot stores either an observed closure or the administrative recovery timestamp. |
| Open-event index | The partial index on run ID and event ID supports ordered recovery without scanning committed terminal events. |

Confirmation IDs are `<event_id>:confirmed` and terminal IDs are `<event_id>:terminal`. Encoded payloads hold the exact model/version/activation/generation and rule, first qualifying evidence, confirming evidence and decision time. A recorded terminal retains the latest qualifying evidence, original-domain decision time and reason. Evidence preserves integer observation and completion times and the exact optional presentation timestamp and rational numerator/denominator. Validation checks event and collector IDs, evidence ordering, rule timing, SQLite-sized ranges and immutable-field equality. Capture UTC remains unknown. Retried deliveries use the original transition object and carry no current inference-age check.

**Transactions and delivery.** Each write uses a short `BEGIN IMMEDIATE` transaction. A first delivery acknowledges applied after commit. An exact replay returns already-applied, including on a new connection. A conflicting payload, orphan closure or terminal overwrite returns conflict. Malformed transitions return invalid. Busy and unavailable storage are separate outcomes. Two connections operating for the same run can redeliver an existing transition. The caller must create a fresh run identity for each collector lifetime and use one collector per database. Opening a connection neither claims ownership nor invokes recovery.

The collector's `EventDelivery` retains at most two immutable transitions in order. It tries each transition at most three times with a 50 ms SQLite busy setting and two possible 25 ms retry waits. Native Windows lock waits can exceed the configured SQLite interval. An exhausted or permanent failure halts collection explicitly with the current transition and any unattempted remainder still held. Committed rows support idempotent replay after a lost acknowledgment. An in-memory transition that never committed can be lost if the collector process dies. Recorder, indexer and inference workers have separate lifecycles and do not use the event connection.

**Explicit recovery.** The trusted caller must know a named run has terminated before calling `recover_terminated`. At most 32 open events are recovered per transaction. If work remains, the old run is fenced in recovering state, which prevents new ownership and writes from that run until recovery commits its last batch. Recovering preserves the existing stable event ID and all confirmation evidence. It occupies the terminal slot with an administrative UTC timestamp and leaves the original-domain closure time and evidence unknown. The interrupted state remains distinguishable from negative clearance. A repeated finished recovery is already-applied, and a later collector can confirm a distinct event in its own timing domain. No timestamp comparison across runs is needed.

**Pre-change gate.** The unchanged `py -B -m unittest discover -s tests -p test_live_recording_index.py -k test_large_archive_yields_to_live_notifications_and_uses_bounded_work -v` passed in 4.330 s before edits. The 180-row archive fixture used batches of four and registered live footage in 246.62 ms during the 150 ms held probe.

**Fault injection.** The deterministic fixture rejects conflicting exact IDs, immutable-field changes, malformed ranges and orphan terminal deliveries. It checks both confirmation and terminal rollback by denying the SQL commit and retrying after rollback. Two connections race the same confirmation and terminal, with one applied and one already-applied outcome in each race. A lost-acknowledgment fixture returns a temporary failure after an actual commit and verifies that the original pending object replays successfully. Another fixture holds a native SQLite write lock through all three attempts, checks explicit halt with both pending transitions retained, and verifies that the blocked terminal write left the event open.

| Interrupted subprocess | Controlled boundary | Reopened outcome |
| --- | --- | --- |
| Confirmation before commit | SQLite COMMIT trace handshake, then parent termination | No event row. Resubmission commits successfully. |
| Confirmation after commit | Committed handshake before delivery acknowledgment, then parent termination | Exact replay is already applied. The unresolved confirmation is eligible for explicit recovery under the original run ID. |
| Terminal before commit | SQLite COMMIT trace handshake, then parent termination | The prior confirmation remains open. Terminal resubmission commits successfully. |

Each abrupt termination had a nonzero process exit and a bounded handshake. Both SQLite `integrity_check` and `foreign_key_check` passed on reopen and after replay or recovery. The bounded recovery case checks the ownership fence, multi-batch idempotence and a separately confirmed event in a new, numerically earlier monotonic clock domain. These are process-termination and transaction rollback tests. Physical power-loss behavior, target storage and cross-process liveness detection remain open.

**Focused regression.** Individual `py -u -B -m unittest discover -s tests -p <pattern> -v` runs passed event confirmation 11/11 (0.003 s), persistence 10/10 (1.414 s), common model host 10/11 (0.533 s), selection 4/4 (0.023 s), detector input 11/13 (1.241 s), recording 18/18 (3.086 s), recording index 22/22 (2.851 s), live index 13/13 (6.389 s), and historical HTTP 14/14 (7.963 s). The focused skips were opt-ins. The focused recording index recheck measured 165.95 ms live registration during the 150 ms held probe. The original event-confirmation opt-in passed unchanged in 66.019 s. The first persistence loopback stopped at readback in 62.395 s because the test referenced the recording store where it intended to read the event store. The test now uses distinct store variables.

**Default and final focused verification.** Windows default discovery passed 305/349 in 297.909 s with 39 declared opt-in skips and five platform skips. It ran separately from either opt-in loopback. The final persistence rerun passed 10/10 in 1.399 s, including confirmation of fresh evidence through a new engine after recovering the terminated run. The check used Python 3.12.2 and SQLite 3.43.1.

**Corrected live rerun.** The persistence loopback reran with the same assertions after fixing the fixture variable and passed in 97.091 s. Two marked synthetic 1080p20 publishers fed separate recorders, detector workers and trusted scripted model hosts on Windows build 26300, Ryzen 5 7520U, FFmpeg/FFprobe 9.1 and MediaMTX 1.23.0. Each camera admitted 50 marked frames in the 10 s consumer sample. Camera A stored four confirmations and closed for valid clearance, source invalidation, context replacement and final source invalidation respectively. Camera B stored one confirmation and closed for unavailable evidence after a host failure. Stored provenance and terminal rows matched the original transitions. Eleven exact replays produced no duplicate rows.

The separate contention phase held the event database's reserved writer lock while both existing recorder processes finalized and indexed one new recording each. The observed wait for both publications under that lock was 29.761 s. Both detectors and inference hosts also advanced while the lock was held. An event replay encountered one busy response. The test released the lock during the retry wait and the same object returned already-applied after 147.495 ms. Both recorders retained their original processes. The six exports from before and during the lock passed strict decoding, and historical ranges returned 401 before sign-in and 206 with the MP4 signature after sign-in for both cameras. Integrity and foreign-key checks passed after the replay.

| Measurement | Observed result |
| --- | --- |
| Stored confirmations / terminals | 5 / 5 |
| Persistence attempt outcomes | 10 applied, 11 already applied, 1 busy |
| Apply call latency across 22 attempts, min / median / p95 / max | 0.165 / 1.963 / 5.671 / 121.292 ms |
| Settled event database file | 36,864 bytes |
| Focused contention with deterministic release, then exhausted three-attempt retry | 104.7 ms and 340.4 ms respectively. The exhausted test injected a no-sleep retry callback to measure native lock waits. |
| Drain-only / event-consumer aggregate CPU | 40.31% / 64.69% of one logical processor |
| Drain-only / event-consumer peak aggregate RSS | 316.67 / 316.69 MiB |
| Drain-only / event-consumer Python CPU and peak RSS | 5.00% / 47.72 MiB and 8.44% / 47.78 MiB |

Apply timings cover validation, the SQLite transaction and its result, including the contended attempt. CPU and RSS were measured over separate 10 s steady windows with 20 samples each, before the scripted writes. They describe fixture activity and do not isolate SQLite resource consumption. Syntax and whitespace checks covered three changed or added Python files. Production scope and credential-pattern checks passed. Cleanup found zero remaining measured trial processes and zero disposable fixture directories.

| Gate | Windows feasibility verdict |
| --- | --- |
| EP-1 | **PASS.** Separate local, versioned SQLite schema with validated context, rule and timing provenance. |
| EP-2 | **PASS.** One atomic confirmation and one terminal slot per event. Injected commit failure rolled both transition types back. |
| EP-3 | **PASS.** Exact replay after reopen, concurrent delivery and delivery after a lost acknowledgment deduplicated by stable event and transition identity. |
| EP-4 | **PASS.** Malformed evidence, immutable-field conflicts, orphan terminal writes and incompatible schemas failed explicitly. |
| EP-5 | **PASS.** Each event carries its original run ID and monotonic evidence. Rational source timing round-trips and capture UTC stays unknown. |
| EP-6 | **PASS.** Only explicit terminated-run recovery fills the terminal slot with interrupted metadata and preserves original evidence. Subsequent confirmation has a new ID. |
| EP-7 | **PASS.** All three subprocess interruption boundaries and injected rollback preserved the expected logical state and SQLite integrity. |
| EP-8 | **PASS.** Pending delivery caps at two items, each attempt sequence is bounded, and recovery batches at most 32 events. Contention exhaustion retained the original pending transitions and halted collection. |
| EP-9 | **PASS.** Both recorders published and indexed while the separate event database was locked. Inference advanced, strict decoding passed and historical authorization remained operative. |
| EP-10 | **PASS.** Focused, opt-in and default evidence passed after the persistence fixture correction. Skips, the first fixture failure and cleanup are recorded. |

**Verdict.** Increment 2 passes Windows feasibility for local transaction-level event storage and restart recovery. The next bounded increment should test a read-only association of synthetic event evidence to indexed recordings using an independently verified timing reference. Keep unresolved events explicit when a source timing bridge is missing. Formal CLP-1 / VT-5, SYS-6 / VT-7, DET-1 / VT-3, SEC-2 / VT-8, target storage durability and Raspberry Pi behavior remain open. NET-2 retains the 5 ± 1 fps baseline, RM-7 remains PARTIAL PASS and production automatic retention deletion remains disabled.

**Reproduction.** Use the existing Windows FFmpeg, FFprobe and MediaMTX binaries on PATH with the fixture's Python and psutil. Run default discovery separately with the opt-in flags unset. Logs are under `$env:TEMP/lavn-event-persistence`.

```powershell
py -u -B -m unittest discover -s tests -p test_event_persistence.py -v
$env:LAVN_RUN_EVENT_CONFIRMATION = '1'
$env:LAVN_RUN_EVENT_PERSISTENCE = '1'
py -u -B -m unittest discover -s tests -p test_event_loopback.py -v -k test_persist_and_replay
Remove-Item Env:LAVN_RUN_EVENT_PERSISTENCE
py -u -B -m unittest discover -s tests -p test_event_loopback.py -v -k test_confirm_clear
Remove-Item Env:LAVN_RUN_EVENT_CONFIRMATION
py -u -B -m unittest discover -s tests -v
```

### P3 Phase 3C Increment 1 bounded event confirmation

**Experimental contract.** `experiments/event_confirmation.py` consumes current `ModelResult` objects synchronously on a caller-owned collector. It uses the common finding validator shared with the model host. The caller explicitly registers a trusted camera, model ID and version, activation ID and reader generation. Evidence never establishes or changes registration. An identical registration is idempotent. To change a rule, the trusted owner starts a new source generation or activation. The owner supplies fresh identities after invalidation, as replay watermarks belong to a registration. A reconnect or new activation resets confirmation and closes any active event under the old provenance. A delayed invalidation request for an older context leaves the current context in place.

**Rule and time.** Each of at most two cameras has one exact-label rule with a supported finding kind and optional inclusive minimum confidence. The feasibility defaults require two distinct positives spanning 500 ms, two distinct successful negatives spanning one second, and an observation gap no longer than one second. Durations are positive integer nanoseconds up to 60 seconds, and minimum observation counts are bounded from two to 1,200. These values are provisional fixture policy. A confidence threshold requires a supplied score. Successful empty results and successful results with only other findings count as negatives. This logic neither tracks individual people nor estimates a distinct head count.

Idle uses the next positive to start a candidate. Sufficient positive duration and count confirm one event. Further positives update the last qualifying observation and cancel pending clear evidence. Successful negatives first arm clear evidence, then close the event when both clear thresholds hold. Evidence timestamps come from the host observation clock. Sequence and observation time must advance, and completion time must be nondecreasing. A result's timestamp order must be observation ≤ inference start ≤ inference completion ≤ evaluation. Result age must be strictly below 800 ms. Malformed, duplicate, expired, foreign and failed results contribute no count, observation duration, or gap support. A well-formed current failure can advance only the replay watermark.

The observation gap is inclusive. A newer successful observation beyond the gap closes any active event as `evidence_unavailable` and starts a new evidence run when applicable. Call `tick()` even when no results arrive. Silence expires at the last successful observation plus the gap plus the 800 ms result delivery budget. This allows a qualifying observation at the exact gap boundary to arrive just before its own result deadline. Successful negative closure is `cleared`. Explicit lifecycle closures use `source_invalidated` or `context_replaced`. Tick and lifecycle timing use the injected monotonic clock.

**Provenance and bounds.** Frozen transition records carry a stable event ID, source context, selected rule, first and confirming evidence, decision time, latest qualifying evidence, and closure time and reason where applicable. Each retained evidence snapshot separately carries frame sequence, observation time, inference completion and optional source presentation time. Capture UTC stays unknown. Detector identities describe detector evidence. Joining them to a published segment requires a separate verified mapping. A registration owns one candidate or one active event with optional pending clear evidence. State holds only fixed snapshots and capped counters. One observation or lifecycle call returns at most one transition, and a tick returns at most two. There are no retained image bytes, result histories or delivery queues. The collector reads the host's existing result handoff independently of the recorder and inference workers.

**Pre-change gate and deterministic verification.** The unchanged `py -B -m unittest discover -s tests -p test_live_recording_index.py -k test_large_archive_yields_to_live_notifications_and_uses_bounded_work -v` passed in 5.050 s before edits. It reconciled 180 rows in batches of four and registered live footage in 183.99 ms during a 150 ms held probe. The injected-clock unit tests observed confirmations at 500, 600 and 500 ms for 2, 5 and 10 fps respectively, with all three clearing at 2,000 ms after negatives started at 1,000 ms. Exact age, gap, confirmation and clear boundaries, capacity limits, context replacement, result validation and two independent cameras were exercised.

**Live Windows experiment.** `tests/test_event_loopback.py` used the authorized localhost fixture with two marked synthetic 1080p20 publishers, independent 30-second recorder workers, and the asynchronous SQLite index. On Windows build 26300 and Ryzen 5 7520U, Python 3.12.2 with psutil 7.0.0, FFmpeg/FFprobe 9.1 and MediaMTX 1.23.0, the test passed in 67.377 s. Both common hosts took actual detector frames at five fps and used a trusted scripted adapter. Both cameras admitted 50 distinct source frames during the 10 s event-consumer window. The script tested an isolated positive, later sustained positives, valid negative clearance, a real host inference exception, decoder recovery, and host activation replacement. Registration used current reader and host state. The test submitted an old-activation result after replacement and verified rejection.

| Camera | Retrieved during event collection | Predeclared transition order | Indexed / strict decodes |
| --- | --- | --- | --- |
| A | 174 positive, 59 negative, zero failed | Confirm → clear → confirm → source invalidated → confirm → context replaced → confirm → source invalidated at teardown | 2 / 2 |
| B | 4 positive, 224 negative, 1 failed | Confirm → evidence unavailable after host failure | 2 / 2 |

Both recorder processes stayed alive with one launch each through the scripted transitions and retrieval. Camera A's decoder launched twice after a controlled interruption. Camera B's decoder launched once and continued sampling across its host failure and replacement. Historical requests returned 401 unauthenticated and 206 with the MP4 signature after sign-in for both cameras. All four exports passed strict decode and the 1080p H.264, 18–22 fps checks with unknown capture UTC. This evidence is from local fixtures.

| Decision call | Samples | Minimum / median / p95 / max (ms) |
| --- | ---: | --- |
| Observe | 462 | 0.007 / 0.030 / 0.083 / 0.253 |
| Tick | 2,253 | 0.002 / 0.011 / 0.021 / 0.150 |

Call timings cover the engine evaluation and transition construction across the whole collector run. The separate state-size estimate peaked at 3,120 bytes of shallow per-field storage across two cameras, excluding shared rule and context records. The estimate may count aliased evidence snapshots more than once. Two 10 s windows compared draining successful negative host results with processing them. Both kept recording, indexing, and inference active. CPU is process user plus system time over the nominal window, with 100% equal to one logical processor. Working sets are peak sampled RSS and aggregate peaks use simultaneous samples.

| 10 s window | Samples | Python CPU / MiB | Aggregate CPU / MiB |
| --- | ---: | --- | --- |
| Drain results | 20 | 12.66% / 47.88 | 63.75% / 316.71 |
| Evaluate events | 20 | 8.91% / 47.94 | 70.00% / 317.47 |

Publisher CPU rose from 40.63% to 54.69% between the two short windows. The approximate 0.06 MiB change in the shared Python working set and aggregate CPU differences do not isolate the engine's resource cost. The recorded call latency and bounded retained state are the more direct measurements.

**Focused verification.** Individual `py -u -B -m unittest discover -s tests -p <pattern> -v` runs passed event confirmation 11/11 (0.004 s), common model host 10/11 (0.560 s), selection 4/4 (0.027 s), detector input 11/13 (1.266 s), recording 18/18 (3.642 s), live index 13/13 (7.036 s), and historical HTTP 14/14 (7.821 s). The focused skips were opt-ins. The included large-archive gate registered live footage in 166.80 ms during the same held probe. No existing assertions were changed.

**Default verification.** Full Windows discovery passed 295/338 in 297.373 s with 38 opt-in and five platform skips. It ran separately after the opt-in trial. The large-archive gate again passed, with a 166.93 ms live registration during the 150 ms held probe. The Chromium playback and authorization checks passed. Syntax parsing covered four edited or added Python files. Whitespace, scope and credential-pattern checks passed. Cleanup found no remaining measured processes or disposable fixture directories.

| Gate | Windows feasibility verdict |
| --- | --- |
| EC-1 | **PASS.** Validated model-independent rule, context, finding and immutable transition contracts. |
| EC-2 | **PASS.** Confirmation requires both a distinct observation minimum and elapsed monotonic time. |
| EC-3 | **PASS.** Sustained positives update one event. Reopening after closure produces a new ID. |
| EC-4 | **PASS.** Brief negatives stayed pending. Valid negatives closed at the one-second boundary once the minimum count held. |
| EC-5 | **PASS.** A failed live inference supplied no negative evidence. The active event closed as evidence unavailable after the delivery-aware timeout. |
| EC-6 | **PASS.** Deterministic tests rejected malformed, foreign, duplicate, regressing, stale and previous-context evidence. Live decoder recovery and host replacement kept their event identities separate. |
| EC-7 | **PASS.** The injected-clock 2, 5 and 10 fps scenarios obeyed the same temporal thresholds with small cadence differences. |
| EC-8 | **PASS.** Two independent cameras, capped state, immutable provenance and bounded transition batches were verified. Sampled shallow state peaked at 3,120 bytes. |
| EC-9 | **PASS.** Both recorder processes stayed up and published two indexed exports each. All four passed strict decoding. Authenticated ranges succeeded and unauthenticated requests were denied. |
| EC-10 | **PASS.** Focused, opt-in and full default suites passed with declared skips. Syntax, whitespace, scope and cleanup checks passed. |

**Verdict and traceability.** Increment 1 passes bounded Windows event-confirmation feasibility. The transitions support future CLP-1 / VT-5 clip processing and SYS-6 / VT-7 notification timing. Formal DET-1 / VT-3 accuracy, CLP-1 / VT-5, SYS-6 / VT-7, SEC-2 / VT-8, storage verification and Raspberry Pi behavior remain open. NET-2 retains the 5 ± 1 fps baseline. The next bounded increment should verify a local transition store on disposable fixtures, including idempotent delivery and open-event recovery after restart, before attempting recording association.

**Reproduction.** Use the local media tools and Python listed above. Keep the opt-in run and default suite separate. Logs are under `$env:TEMP/lavn-event-confirmation` on the development host.

```powershell
py -B -m unittest discover -s tests -p test_event_confirmation.py -v
$env:LAVN_RUN_EVENT_CONFIRMATION = '1'
py -u -B -m unittest discover -s tests -p test_event_loopback.py -v
Remove-Item Env:LAVN_RUN_EVENT_CONFIRMATION
py -u -B -m unittest discover -s tests -v
```

### P3 Phase 3B Increment 4 experimental model selection and operating profiles

**Configuration.** `experiments.model_selection.experimental_registry` binds the two pinned local FP32 artifacts from host-owned directories. Omit the model ID for provisional NanoDet or explicitly choose `nanodet` or `yolox-s`. Each activation resolves a frozen `SelectedModel` with the trusted model ID and version, pinned artifact digest, read-only validated parameters, configured runtime, default-selection flag, requested rate and effective profile. The model-specific validators still govern backend and inference parameters. Unknown models, unsupported settings, and profile mismatches raise validation errors. Missing or substituted weights fail activation with `initialization_failed` through the existing host. The fixture registry and prior adapter defaults are available through their existing entry points.

| Model | Default delivered profile | Supported explicit rates | Default inference backend |
| --- | --- | --- | --- |
| NanoDet | 640 × 360 RGB24 at 5 fps | 5 and 10 fps | ONNX Runtime CPU |
| YOLOX-S | 640 × 360 RGB24 at 5 fps | 2 and 5 fps | OpenCV DNN CPU |

The existing experimental `DetectorProfile` bounds remain 1–20 fps and at most 691,200 bytes per image. An explicit rate must be supported by the selected adapter. The real-model registry derives a new profile on a rate change and checks the entire effective profile against the activation slot, including image format, frame limit and deadlines. The original image and rate compatibility check still applies to fixed adapters. The reader's freshness and stall deadlines are recalculated with `max(0.8, 2.5 / rate)` and `max(1.5, 4 / rate)` seconds. The host's separate maximum result age is 800 ms for these negotiated models.

| Effective rate | Detector freshness | Decoder stall | Host admission guard | Result age limit |
| --- | ---: | ---: | ---: | ---: |
| 2 fps | 1.25 s | 2.0 s | 300 ms | 800 ms |
| 5 fps | 0.8 s | 1.5 s | 120 ms | 800 ms |
| 10 fps | 0.8 s | 1.5 s | 60 ms | 800 ms |

The caller resolves the selection, builds the reader slot using `selection.profile`, and creates a host with the same model request. One reader and one model worker per camera keep one pending input, one in-flight frame and one pending result, with the existing two-worker registry cap. A coordinated profile change closes the old reader and host before creating a new slot and model activation. The existing activation and generation identities gate result publication and retrieval. The independent recorder keeps its own process and configuration. Native inference cancellation remains cooperative. The 5 ± 1 fps approved NET-2 baseline governs formal verification. The exploratory rates describe sampling requests and carry no sustainable throughput guarantee.

**Recovered verification.** The pre-change gate `py -B -m unittest discover -s tests -p test_live_recording_index.py -k test_large_archive_yields_to_live_notifications_and_uses_bounded_work -v` passed in 6.268 s before Increment 4 edits. It reconciled 180 old rows in batches of four and registered live footage in 183.30 ms during a 150 ms held probe. The first execution also passed the four focused model-selection tests in 0.034 s. The resumed run kept the existing changes and reran the focused gate against the final implementation as part of the regression series. Earlier Increment 3 performance logs remain separate.

**Focused verification.** Individual `py -u -B -m unittest discover -s tests -p <pattern> -v` runs passed 4/4 configuration (0.048 s), 10/11 common host (0.599 s), 11/13 detector input (1.985 s), 1/6 NanoDet (0.055 s), 3/10 YOLOX-S (0.229 s), 18/18 recording (3.756 s), 13/13 live index (7.449 s) and 14/14 historical HTTP (8.420 s). Focused skips were declared opt-ins. The included unchanged large-archive gate measured live registration in 166.75 ms during the 150 ms held probe. The separate real-model `quality` and `equivalence` trials passed 6/6 in 3.879 s and 1/1 in 4.295 s. No earlier live assertions were weakened.

**Default verification.** The full `py -u -B -m unittest discover -s tests -v` suite ran separately after the opt-in trials. It passed 284/326 in 313.418 s, with 37 declared opt-in skips and five platform skips for Windows handle sharing, symlink permissions and POSIX link behavior. The unchanged large-archive gate passed again with 166.68 ms live registration during the 150 ms held probe. Chromium historical playback and authorization checks passed. Syntax checks covered seven edited or added Python files. Whitespace, production scope and credential-pattern checks passed. Cleanup found zero remaining measured trial processes and zero disposable fixture directories. Local logs are under `$env:TEMP/lavn-operating-i4`.

**Method.** Windows build 26300 on Ryzen 5 7520U, Python 3.12.2, FFmpeg/FFprobe 9.1 and MediaMTX 1.23.0. The live trials use the same pinned models, ONNX Runtime CPU 1.23.2, two intra-op threads, sequential execution and disabled spinning as Increment 3. Every trial prepares two 72 s 1920 × 1080 H.264 clips at 20 fps from the same public portraits. An 11-bit frame index is drawn in a narrow top stripe before encoding. Each window is shorter than the marker period. The normal detector filter selects existing frames by media time. The evidence hook reads the marker after admission and verifies uniqueness within the window and for retrieved results linked by generation and sequence. Marker timestamps and admission counter snapshots can differ at a window edge.

The tests run a 60 s recording-and-admission baseline after both readers reach at least 20 admissions plus three seconds of warm-up. A separate 60 s inference window starts after both hosts are ready and eight seconds of model warm-up. A current result must complete and be retrieved inside the window and pass the host freshness and generation checks. CPU is sampled process user plus system time over the nominal window. One logical processor is 100%. Divide aggregate CPU by eight for the logical host utilization. Peak working sets are sampled every 500 ms, with aggregate RSS taken from the largest simultaneous sum. The Python working set and CPU include both model hosts and the trial harness.

**Throughput.** Counts are exact and rates in parentheses use the 60 s window. Camera A and B follow source order. Recorded person and current counts were equal in every inference window. The marker totals come from an observed-time window while counters come from snapshots. This explains the one-sample differences in the recording-only ten-fps run and active mixed run. The ten-fps inference completed 600 per camera by finish timestamp and retrieved 599 per camera within the window. The host counter deltas both reported 599 completions and retrievals, with zero stale completions, retrieval expiries or unread replacements. The five-fps baseline retained the target of at least 300 current results per camera without rounding.

| Trial | Window | Camera | Configured fps | Admitted (fps) | Completed (fps) | Current (fps) | Person results | Unread replacements | Stale completions | Retrieval expiry | Distinct admitted markers | Distinct current markers |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| NanoDet 5 + 5 | baseline | A | 5 | 300 (5.00) | 0 (0.00) | 0 (0.00) | 0 | 0 | 0 | 0 | 300 | 0 |
| NanoDet 5 + 5 | baseline | B | 5 | 300 (5.00) | 0 (0.00) | 0 (0.00) | 0 | 0 | 0 | 0 | 300 | 0 |
| NanoDet 5 + 5 | inference | A | 5 | 300 (5.00) | 300 (5.00) | 300 (5.00) | 300 | 0 | 0 | 0 | 300 | 300 |
| NanoDet 5 + 5 | inference | B | 5 | 301 (5.02) | 300 (5.00) | 300 (5.00) | 300 | 0 | 0 | 0 | 301 | 300 |
| NanoDet 10 + 10 | baseline | A | 10 | 599 (9.98) | 0 (0.00) | 0 (0.00) | 0 | 0 | 0 | 0 | 599 | 0 |
| NanoDet 10 + 10 | baseline | B | 10 | 601 (10.02) | 0 (0.00) | 0 (0.00) | 0 | 0 | 0 | 0 | 600 | 0 |
| NanoDet 10 + 10 | inference | A | 10 | 600 (10.00) | 600 (10.00) | 599 (9.98) | 599 | 0 | 0 | 0 | 600 | 599 |
| NanoDet 10 + 10 | inference | B | 10 | 600 (10.00) | 600 (10.00) | 599 (9.98) | 599 | 0 | 0 | 0 | 600 | 599 |
| NanoDet 10 + YOLOX-S 2 | baseline | A | 10 | 600 (10.00) | 0 (0.00) | 0 (0.00) | 0 | 0 | 0 | 0 | 600 | 0 |
| NanoDet 10 + YOLOX-S 2 | baseline | B | 2 | 121 (2.02) | 0 (0.00) | 0 (0.00) | 0 | 0 | 0 | 0 | 121 | 0 |
| NanoDet 10 + YOLOX-S 2 | inference | A | 10 | 595 (9.92) | 596 (9.93) | 596 (9.93) | 596 | 0 | 0 | 0 | 596 | 596 |
| NanoDet 10 + YOLOX-S 2 | inference | B | 2 | 119 (1.98) | 118 (1.97) | 118 (1.97) | 118 | 0 | 0 | 0 | 119 | 118 |

**Latency.** Min / median / nearest-rank p95 / max in milliseconds. Completion counts give the host service and completion-age sample sizes, and current counts give retrieval-age sample sizes. Adapter-stage sample sizes can differ at the window edge. Short stages can share a timestamp at this Windows clock resolution.

| Trial | Camera | Init ms | Host service ms | Forward ms | Completion age ms | Retrieval age ms |
| --- | --- | --- | --- | --- | --- | --- |
| NanoDet 5 + 5 | A | 156 | 31 / 47 / 63 / 110 | 15 / 31 / 47 / 94 | 31 / 47 / 63 / 110 | 31 / 47 / 63 / 110 |
| NanoDet 5 + 5 | B | 187 | 31 / 47 / 63 / 110 | 15 / 31 / 47 / 94 | 31 / 47 / 63 / 110 | 31 / 47 / 63 / 110 |
| NanoDet 10 + 10 | A | 203 | 31 / 47 / 63 / 140 | 15 / 47 / 47 / 125 | 31 / 47 / 63 / 140 | 31 / 47 / 63 / 140 |
| NanoDet 10 + 10 | B | 203 | 31 / 47 / 63 / 140 | 15 / 47 / 47 / 125 | 31 / 47 / 63 / 140 | 31 / 47 / 63 / 156 |
| NanoDet 10 + YOLOX-S 2 | A | 234 | 31 / 47 / 63 / 218 | 15 / 32 / 62 / 140 | 31 / 47 / 78 / 218 | 31 / 47 / 78 / 218 |
| NanoDet 10 + YOLOX-S 2 | B | 359 | 312 / 344 / 437 / 609 | 296 / 328 / 437 / 609 | 312 / 344 / 468 / 609 | 312 / 344 / 468 / 625 |

**Resources.** Each cell is CPU as percent of one logical processor / peak sampled working set in MiB. Two entries correspond to the two camera processes in order. The ten-fps NanoDet run used 184.3% of one logical CPU and 450.0 MiB aggregate RSS under inference, compared with 89.8% and 355.2 MiB at five fps. The mixed trial used 226.6% and 478.0 MiB. Peak RSS measurements include the experiment processes. The three short steady windows on marked portraits characterize these Windows fixtures and leave sustained model capacity and representative scene performance open.

| Trial | Window | Samples | Python | Relay | Publishers A / B | Recorders A / B | Decoders A / B | Aggregate |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| NanoDet 5 + 5 | baseline | 120 | 3.1 / 56.5 | 2.1 / 39.8 | 0.7 / 21.3 · 0.6 / 21.3 | 0.4 / 23.1 · 0.5 / 23.0 | 7.2 / 43.5 · 7.1 / 43.4 | 21.8 / 271.2 |
| NanoDet 5 + 5 | inference | 120 | 67.9 / 145.3 | 3.3 / 39.3 | 0.8 / 21.1 · 0.7 / 20.9 | 0.5 / 22.7 · 0.5 / 22.7 | 8.1 / 42.9 · 8.1 / 42.4 | 89.8 / 355.2 |
| NanoDet 10 + 10 | baseline | 120 | 4.7 / 57.6 | 3.6 / 39.9 | 0.8 / 21.2 · 0.6 / 21.8 | 0.8 / 23.2 · 0.9 / 23.2 | 11.4 / 44.2 · 11.4 / 43.6 | 34.2 / 272.5 |
| NanoDet 10 + 10 | inference | 120 | 158.1 / 145.7 | 3.2 / 40.0 | 1.0 / 36.4 · 0.7 / 36.6 | 0.6 / 37.9 · 0.5 / 37.8 | 9.8 / 58.8 · 10.4 / 58.9 | 184.3 / 450.0 |
| NanoDet 10 + YOLOX-S 2 | baseline | 120 | 3.9 / 57.2 | 2.4 / 38.6 | 0.3 / 21.4 · 0.3 / 21.6 | 0.3 / 23.2 · 0.4 / 23.5 | 7.6 / 44.0 · 5.8 / 43.6 | 21.1 / 271.9 |
| NanoDet 10 + YOLOX-S 2 | inference | 120 | 202.4 / 253.6 | 4.0 / 39.9 | 1.3 / 21.9 · 1.4 / 21.9 | 0.6 / 23.2 · 0.6 / 23.3 | 8.8 / 49.5 · 7.4 / 46.4 | 226.6 / 478.0 |

**Activation trace.** The measured runtime was ONNX Runtime CPU 1.23.2 for both models. The exact FP32 digests are in the Increment 3 record below and in each trial's activation log. The NanoDet threshold and NMS settings were 0.35 and 0.60. YOLOX-S used 0.35 and 0.50 with all supported classes. Camera A and B correspond to `camera-1` and `camera-2`.

| Trial | Camera | Model | Version | Activation | Selection | Override fps |
| --- | --- | --- | --- | --- | --- | --- |
| NanoDet 5 + 5 | camera-1 | nanodet | 2022nov-fp32-5bfd470 | a0080bc38821453d9a04283217bf634e | Default | Omitted |
| NanoDet 5 + 5 | camera-2 | nanodet | 2022nov-fp32-5bfd470 | 7e3e220b25244e5bbebcee2a0b4991a5 | Default | Omitted |
| NanoDet 10 + 10 | camera-1 | nanodet | 2022nov-fp32-5bfd470 | 8735d9aab4ba41a983abad914917132c | Default | 10 |
| NanoDet 10 + 10 | camera-2 | nanodet | 2022nov-fp32-5bfd470 | 74b61082697d4ca08cef880a78b8bdd9 | Explicit | 10 |
| NanoDet 10 + YOLOX-S 2 | camera-1 | nanodet | 2022nov-fp32-5bfd470 | 2e3903807b844923b66aa9a0c950ce3d | Explicit | 10 |
| NanoDet 10 + YOLOX-S 2 | camera-2 | yolox-s | 2022nov-fp32 | 8ba7f65985e94cc99769ec53f433f8d8 | Explicit | 2 |

**Integration and isolation.** The marked live cases passed in 173.571 s, 171.040 s and 188.834 s in trial order. Each camera published two finalized segments per measured window, and all 24 measured exports passed the existing strict H.264 decode, 1920 × 1080 and 18–22 fps checks. The historical range endpoint returned 401 before sign-in and 206 with the MP4 signature after sign-in for both cameras while inference was active. The fixture checked single-slot buffering and monotonic result identities. Interrupting source A invalidated its generation and reconnecting resumed forwards. The peer's generation stayed at 2 in all trials and its completion count advanced.

| Trial | Window | Camera | Indexed | Publication spacing s |
| --- | --- | --- | --- | --- |
| NanoDet 5 + 5 | baseline | A | 2 | 29.953 |
| NanoDet 5 + 5 | baseline | B | 2 | 29.953 |
| NanoDet 5 + 5 | inference | A | 2 | 30.141 |
| NanoDet 5 + 5 | inference | B | 2 | 30.141 |
| NanoDet 10 + 10 | baseline | A | 2 | 30.094 |
| NanoDet 10 + 10 | baseline | B | 2 | 29.938 |
| NanoDet 10 + 10 | inference | A | 2 | 29.469 |
| NanoDet 10 + 10 | inference | B | 2 | 29.484 |
| NanoDet 10 + YOLOX-S 2 | baseline | A | 2 | 30.047 |
| NanoDet 10 + YOLOX-S 2 | baseline | B | 2 | 30.125 |
| NanoDet 10 + YOLOX-S 2 | inference | A | 2 | 29.953 |
| NanoDet 10 + YOLOX-S 2 | inference | B | 2 | 29.937 |

In the mixed trial, a three-fps NanoDet request raised a validation error while the original reader and host stayed in place. The subsequent 10 → 5 fps detector-only restart withheld a pending old result, closed its reader and host and produced a current result with new activation `c0a886ffd56244c99a04d37af01fd479` and generation 3. The peer activation and generation stayed the same. Both original recorder PIDs stayed alive and each indexed a new segment after the detector restart. A separate publisher outage advanced camera A from generation 3 to 4 and left the peer operational.

| Gate | Windows feasibility verdict |
| --- | --- |
| MC-1 | **PASS.** NanoDet is the provisional default. Explicit NanoDet and YOLOX-S selections, model options and their provenance are validated. Unknown IDs are rejected. |
| MC-2 | **PASS.** Configuration and effective profiles are immutable. The host rejects incompatible image, rate or deadline combinations for negotiated adapters. |
| MC-3 | **PASS.** The two- and ten-fps profiles use recalculated detector deadlines. The real-model host holds the independent 800 ms result limit. |
| MC-4 | **PASS.** Real-model defaults and fixed synthetic adapter entry points continue to work through the common registry and host. Prior benchmark assertions remain in place. |
| MC-5 | **PASS.** In the mixed 60 s window, NanoDet delivered 596 and YOLOX-S delivered 118 current results with distinct camera, model, activation and source identities. The peer continued during camera A's source outage and detector restart. |
| MC-6 | **PASS.** Unsupported options and rates failed validation. Missing models failed activation and released capacity. A pending result from the retired activation was withheld, with current results attributed only to the replacement activation and source generation. |
| MC-7 | **PASS.** Both five-fps NanoDet cameras delivered exactly 300 distinct current results per 60 s, within 800 ms. |
| MC-8 | **PASS.** Timed ten-fps and mixed-rate windows reported measured throughput, CPU, memory, latency and frame disposition. The dual ten-fps result was 599 per camera. |
| MC-9 | **PASS.** Both recorders published and indexed in all windows. Strict decode and authorized ranges passed, and unauthorized ranges were rejected. Both original recorder processes indexed after the mixed detector-only restart. |
| MC-10 | **PASS.** Focused, opt-in and full default evidence passed with declared skips. Syntax, whitespace, scope and fixture cleanup checks passed. |

**Verdict.** Increment 4 passes Windows feasibility. Start a separate, bounded event-confirmation feasibility increment on disposable fixtures using the existing current-result contract. Raspberry Pi profile characterization can proceed independently. Production model selection, Pi inference and storage behavior, formal NET-2 / VT-2, DET-1 / VT-3, DET-3 / VT-4 and SEC-2 / VT-8 remain open. The approved NET-2 baseline is 5 ± 1 fps. Production capture UTC stays unknown, RM-7 stays PARTIAL PASS and production automatic retention deletion remains disabled.

**Reproduction.** Reuse the pinned public fixtures and isolated dependency environment described in Increments 2A and 3. Put the documented Windows media tools on PATH. Run each invocation to completion before starting another.

```powershell
$yolo = Join-Path $env:TEMP 'lavn-yolox-2022nov'
$nano = Join-Path $env:TEMP 'lavn-nanodet-i3'
$trialPython = Join-Path $env:TEMP 'lavn-yolox-2a/venv/Scripts/python.exe'
& $trialPython -B -m experiments.run_yolox_trial quality $yolo --nanodet-directory $nano
& $trialPython -B -m experiments.run_yolox_trial equivalence $yolo
foreach ($phase in @('five-fps', 'ten-fps', 'mixed-rates')) {
    & $trialPython -B -m experiments.run_yolox_trial $phase $yolo --backend onnxruntime --nanodet-directory $nano
}
py -B -m unittest discover -s tests -v
```

### P3 Phase 3B Increment 3 NanoDet and multi-model compatibility

**Scope.** Windows feasibility for SYS-1 / SYS-2, SYS-3, SYS-4 / DET-3 and NET-2. The existing trusted registry explicitly selects `nanodet` or `yolox-s` per activation. Both use the validated 640 × 360 RGB24 detector delivery at 5 fps, with different native model tensors and the same 800 ms result age limit. The experimental trace reports camera, activation ID, model ID, version, artifact SHA-256, backend and validated configuration. The ordinary host, bounded buffers, generation tracking, recorder, indexer and playback authorization carry both model types. Production capture UTC stays unknown. Raspberry Pi characterization, formal requirements verification and production model selection remain open.

**LM-1 artifact verified.** OpenCV Zoo revision `5bfd47077350a726ad440dd7bd1e1e35e8ebcfb2` publishes `object_detection_nanodet_2022nov.onnx`, 3,800,954 bytes, LFS SHA-256 `4b82da9944b88577175ee23a459dce2e26e6e4be573def65b1055dc2d9720186`. The downloaded FP32 bytes matched both values. The Apache-2.0 package credits Sri Siddarth Chakaravarthy and OpenCV's GSoC 2022 project. The original NanoDet project is by RangiLyu and contributors. The adapter loads the same bytes it checks. [Pinned OpenCV Zoo revision](https://huggingface.co/opencv/object_detection_nanodet/tree/5bfd47077350a726ad440dd7bd1e1e35e8ebcfb2) · [Apache-2.0 license](https://huggingface.co/opencv/object_detection_nanodet/blob/5bfd47077350a726ad440dd7bd1e1e35e8ebcfb2/LICENSE) · [NanoDet upstream project](https://github.com/RangiLyu/nanodet)

**Exported graph.** The inspection used ONNX 1.20.1, typing-extensions 4.15.0 and ml-dtypes 0.5.4 as disposable inspection tools. The file reports PyTorch 1.7, IR 6, standard opset 11, 225 nodes and 158 embedded initializers without external data. The graph declares 159 inputs including those weights. ONNX Runtime exposes the image tensor as the only required input and the weights as 158 overridable initializers. The adapter feeds only that image tensor and reports runtime errors, with the per-initializer warnings suppressed. The old export can constrain constant folding. The pinned graph exported three output levels despite the upstream Python reference listing a fourth stride. The actual six FP32 output tensors are queried and requested by name.

| Tensor | FP32 dimensions | Meaning |
| --- | --- | --- |
| `input.1` | [1, 3, 416, 416] | BGR normalized image |
| `792`, `795` | [1, 2704, 80], [1, 2704, 32] | Stride 8 class probabilities and box logits |
| `814`, `817` | [1, 676, 80], [1, 676, 32] | Stride 16 class probabilities and box logits |
| `836`, `839` | [1, 169, 80], [1, 169, 32] | Stride 32 class probabilities and box logits |

**Adapter contract.** Resize with area interpolation into a centered black 416 × 416 letterbox. Convert RGB24 to BGR and subtract (103.53, 116.28, 123.675) then divide by (57.375, 57.12, 58.395). The graph scores the 80 COCO classes directly. The decoder checks the six shapes, FP32 type, finite values and probability bounds. It uses the top class per anchor and at most 1,000 candidates per level. For each box edge it uses the expected value of eight softmax bins times the stride, relative to the stride-grid center. It clips to the tensor, applies the reference's class-agnostic NMS, then undoes the letterbox, clips to the delivered image and rounds outward to half-open pixel edges. The common cap is 16 findings. NanoDet defaults to confidence 0.35 and NMS 0.60. YOLOX-S retains its existing defaults. ONNX Runtime CPU 1.23.2 shares the prior sequential two-intra-op, one-inter-op, spinning-disabled configuration with YOLOX-S, including full graph optimization and disabled provider fallback.

**LM-3 / LM-4 reference and smoke verified.** OpenCV DNN 4.12.0.88 ran the hash-pinned `nanodet.py` and `demo.py` reference on the existing two public portraits and generated 114-gray empty scene. The predeclared limits were two pixels per box edge and 0.001 absolute confidence, with matching labels and counts. All three input blobs matched exactly. Box edges differed by at most one pixel and reported confidences by at most 3.28 × 10⁻⁷. Each expected person spanned the predeclared point and width range. The empty fixture gave zero findings from both. The extra person box on the Collins portrait and secondary tie on the Hopper portrait appeared in both the reference and the adapter.

| NanoDet finding | Reference confidence | Adapter confidence | Adapter delivered edges |
| --- | ---: | ---: | --- |
| Collins person | 0.780330122 | 0.780330062 | [144, 8, 393, 354] |
| Collins extra person box | 0.441838086 | 0.441837788 | [135, 2, 209, 242] |
| Hopper person | 0.897388577 | 0.897388577 | [163, 10, 473, 353] |
| Hopper tie | 0.452343404 | 0.452343076 | [299, 251, 341, 311] |

**LM-5 independent person annotations.** Three public-domain NASA images were selected and their visible person boxes annotated before inference. The crew portrait has three people and partial overlap. The quarantine scene has six annotations for the three window-obscured astronauts, the large foreground visitor and two partially visible spectators. Blue Marble is a nonempty negative for people. The sources, byte hashes and delivered boxes are pinned in [the test](../tests/test_nanodet_adapter.py). Images were fitted inside 640 × 360 with common gray padding. Both candidates used CPU ONNX Runtime, confidence 0.35 and NMS IoU 0.60 for this quality comparison. Each used its own suppression semantics. Person findings were sorted by descending confidence and matched once to the highest-IoU unmatched visible person at IoU ≥ 0.50. Other labels were recorded separately because the annotations cover only people. [Apollo 11 crew](https://commons.wikimedia.org/wiki/File:Apollo_11_Crew.jpg) · [Apollo 11 quarantine](https://commons.wikimedia.org/wiki/File:Apollo_11_crew_in_quarantine.jpg) · [Blue Marble](https://commons.wikimedia.org/wiki/File:The_Blue_Marble,_AS17-148-22727.jpg)

| Fixture | Model | Matched / missed / false person findings | Matched IoUs | Other labels |
| --- | --- | --- | --- | --- |
| Crew | YOLOX-S | 3 / 0 / 0 | 0.952, 0.974, 0.978 | chair |
| Crew | NanoDet | 3 / 0 / 0 | 0.898, 0.931, 0.893 | umbrella |
| Quarantine | YOLOX-S | 3 / 3 / 0 | 0.792, 0.933, 0.652 | tv |
| Quarantine | NanoDet | 3 / 3 / 2 | 0.931, 0.731, 0.517 | tv |
| Blue Marble | YOLOX-S | 0 / 0 / 0 | — | orange |
| Blue Marble | NanoDet | 0 / 0 / 0 | — | vase |

Both missed the left astronaut through the window and the two spectator annotations. NanoDet's unmatched person scores were 0.356 and 0.354. The mean matched IoU was 0.880 for YOLOX-S and 0.817 for NanoDet on six matches each. Blue Marble drew an orange label from YOLOX-S and a vase label from NanoDet, although the scene contains neither object. These nine person annotations provide a feasibility check only. Formal DET-1 / VT-3 remains open.

**Benchmark method.** Windows build 26300, Ryzen 5 7520U (four cores and eight logical processors), Python 3.12.2, FFmpeg/FFprobe 9.1 and MediaMTX 1.23.0. The trials ran serially after the default regression. Each isolated process tested one instance and then two instances. A 200 ms offer cadence and three-second warm-up preceded each 28 s measurement. For each live trial, two disposable 1080p20 H.264 RTSP publishers replayed clips of the same public portraits into independent 30 s recording workers and detector readers. A 60 s baseline began three seconds after both readers reached 20 admissions. The 60 s inference window began eight seconds after both hosts were ready and after each completed at least three forwards. Model activation used `nanodet/2022nov-fp32-5bfd470` and `yolox-s/2022nov-fp32`. The mixed trial assigned NanoDet to A and YOLOX-S to B.

Admissions and expiry use counter deltas. Completion counts use monotonic completion timestamps. Current results must have completed and been retrieved within the window and passed the host's 800 ms guard. Both harnesses reject duplicate or regressing frame identities and check result provenance. Positive person results and valid empty results are counted separately. Window boundary counts can differ by one. CPU is sampled process user plus system time divided by the nominal window, with 100% representing one logical processor. Divide by eight for the share of logical host capacity. Working set is peak sampled RSS, with the aggregate calculated as the peak simultaneous sum. Python includes both model instances in dual and live trials. Those shared counters describe the process and cannot be attributed to a single camera. The sampler runs roughly every 500 ms. The Windows monotonic clock resolution rounds some short stages to zero.

**Regression evidence.** The unchanged gate `py -B -m unittest discover -s tests -p test_live_recording_index.py -k test_large_archive_yields_to_live_notifications_and_uses_bounded_work -v` passed in 4.995 s. It used 180 old rows and batch size four, with a 178.33 ms live registration during the 150 ms held probe. Focused discovery passed NanoDet 1/6 (0.043 s), YOLOX-S 3/10 (0.181 s), model adapter 10/11 (0.546 s), detector input 11/13 (1.329 s), recording 18/18 (3.365 s), live index 13/13 (7.681 s) and historical HTTP 14/14 (8.633 s). All focused skips were opt-ins. Full default discovery passed 280/319 in 295.070 s with 34 opt-in and five platform skips. The six NanoDet opt-in fixture and lifecycle cases passed in 2.476 s. The existing YOLOX runtime-equivalence case passed in 3.670 s. Increment 2A's OpenCV YOLOX live performance failure remains in the evidence below.

The final NanoDet and YOLOX functional reruns passed 6/6 in 2.442 s and 7/7 in 8.293 s respectively. The second command used `LAVN_RUN_REAL_MODEL=1`, `LAVN_YOLOX_BACKEND=onnxruntime`, `LAVN_YOLOX_DIR` pointing at the public fixtures and `& $TrialPython -B -m unittest discover -s tests -p test_yolox_adapter.py -v -k YoloxConfigTests -k test_actual_host -k test_ort_initialization -k test_output_validation -k test_public_fixtures`. Full default discovery preceded the final NanoDet version-label edit. NanoDet's final functional and timed trials used the version recorded in this section. AST parsing, whitespace and scope checks passed. The cleanup check found zero remaining measured trial processes and zero disposable loopback fixture directories. Raw logs and pinned public fixtures are under `$env:TEMP/lavn-nanodet-i3`.

**Throughput.** Each row reports counts and rates in its measured window. Camera A and B follow source order. In the mixed trial A ran NanoDet and B ran YOLOX-S.

| Trial model(s) | Window | Camera | Admitted (fps) | Completed (fps) | Current (fps) | Person results | Empty results | Unread replaced | Stale completions | Expired before retrieval | Init ms |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| YOLOX-S | Single | A | 140 (5.00) | 96 (3.43) | 96 (3.43) | 96 | 0 | 44 | 0 | 0 | 265.0 |
| YOLOX-S | Dual | A | 140 (5.00) | 65 (2.32) | 65 (2.32) | 65 | 0 | 75 | 0 | 0 | 265.0 |
| YOLOX-S | Dual | B | 140 (5.00) | 65 (2.32) | 65 (2.32) | 65 | 0 | 75 | 0 | 0 | 265.0 |
| NanoDet | Single | A | 140 (5.00) | 140 (5.00) | 140 (5.00) | 140 | 0 | 0 | 0 | 0 | 141.0 |
| NanoDet | Dual | A | 140 (5.00) | 140 (5.00) | 140 (5.00) | 140 | 0 | 0 | 0 | 0 | 63.0 |
| NanoDet | Dual | B | 140 (5.00) | 140 (5.00) | 140 (5.00) | 140 | 0 | 0 | 0 | 0 | 63.0 |
| YOLOX-S | Live baseline | A | 299 (4.98) | 0 (0.00) | 0 (0.00) | 0 | 0 | 0 | 0 | 0 | — |
| YOLOX-S | Live baseline | B | 299 (4.98) | 0 (0.00) | 0 (0.00) | 0 | 0 | 0 | 0 | 0 | — |
| YOLOX-S | Live inference | A | 299 (4.98) | 144 (2.40) | 144 (2.40) | 144 | 0 | 155 | 0 | 0 | 610.0 |
| YOLOX-S | Live inference | B | 297 (4.95) | 145 (2.42) | 145 (2.42) | 145 | 0 | 152 | 0 | 0 | 610.0 |
| NanoDet | Live baseline | A | 300 (5.00) | 0 (0.00) | 0 (0.00) | 0 | 0 | 0 | 0 | 0 | — |
| NanoDet | Live baseline | B | 300 (5.00) | 0 (0.00) | 0 (0.00) | 0 | 0 | 0 | 0 | 0 | — |
| NanoDet | Live inference | A | 300 (5.00) | 300 (5.00) | 300 (5.00) | 300 | 0 | 0 | 0 | 0 | 219.0 |
| NanoDet | Live inference | B | 300 (5.00) | 301 (5.02) | 300 (5.00) | 300 | 0 | 0 | 0 | 0 | 219.0 |
| Mixed | Live baseline | A | 300 (5.00) | 0 (0.00) | 0 (0.00) | 0 | 0 | 0 | 0 | 0 | — |
| Mixed | Live baseline | B | 300 (5.00) | 0 (0.00) | 0 (0.00) | 0 | 0 | 0 | 0 | 0 | — |
| Mixed | Live inference | A | 300 (5.00) | 300 (5.00) | 300 (5.00) | 300 | 0 | 0 | 0 | 0 | 266.0 |
| Mixed | Live inference | B | 300 (5.00) | 199 (3.32) | 199 (3.32) | 199 | 0 | 100 | 0 | 0 | 266.0 |

**Latency.** Min / median / nearest-rank p95 / max in milliseconds. The completed count supplies the sample size for host service and age at completion. The current count supplies the sample size for age at retrieval. Adapter-stage and host counts may differ by a sample at the boundary.

| Trial model(s) | Window | Camera | Prep | Forward | Post | Host service | Completion age | Retrieval age |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| YOLOX-S | Single | A | 0 / 0 / 16 / 16 | 265 / 281 / 297 / 313 | 0 / 0 / 16 / 16 | 266 / 297 / 313 / 313 | 281 / 390 / 484 / 500 | 281 / 390.5 / 484 / 500 |
| YOLOX-S | Dual | A | 0 / 0 / 16 / 16 | 328 / 407 / 516 / 562 | 0 / 0 / 16 / 31 | 328 / 421 / 531 / 578 | 375 / 516 / 656 / 734 | 375 / 516 / 672 / 734 |
| YOLOX-S | Dual | B | 0 / 15 / 16 / 16 | 343 / 406 / 531 / 547 | 0 / 0 / 16 / 16 | 359 / 407 / 547 / 563 | 359 / 532 / 672 / 687 | 375 / 532 / 672 / 687 |
| NanoDet | Single | A | 0 / 0 / 0 / 16 | 31 / 31 / 32 / 47 | 0 / 0 / 0 / 16 | 31 / 31 / 47 / 47 | 31 / 31 / 47 / 47 | 31 / 32 / 47 / 47 |
| NanoDet | Dual | A | 0 / 0 / 16 / 16 | 31 / 47 / 78 / 79 | 0 / 0 / 16 / 16 | 31 / 62 / 78 / 109 | 31 / 62 / 78 / 109 | 46 / 62 / 78 / 109 |
| NanoDet | Dual | B | 0 / 0 / 16 / 16 | 31 / 47 / 63 / 94 | 0 / 0 / 16 / 16 | 31 / 62 / 78 / 94 | 31 / 62 / 78 / 94 | 31 / 62 / 78 / 109 |
| YOLOX-S | Live inference | A | 0 / 0 / 16 / 16 | 344 / 391 / 453 / 531 | 0 / 0 / 16 / 16 | 359 / 406.5 / 469 / 546 | 375 / 485 / 610 / 672 | 391 / 500 / 625 / 672 |
| YOLOX-S | Live inference | B | 0 / 0 / 16 / 16 | 343 / 391 / 453 / 485 | 0 / 0 / 16 / 16 | 359 / 406 / 484 / 516 | 359 / 547 / 610 / 750 | 375 / 547 / 610 / 750 |
| NanoDet | Live inference | A | 0 / 15 / 16 / 31 | 15 / 32 / 63 / 125 | 0 / 0 / 16 / 16 | 31 / 47 / 79 / 140 | 31 / 47 / 79 / 140 | 31 / 47 / 93 / 140 |
| NanoDet | Live inference | B | 0 / 15 / 16 / 32 | 15 / 31 / 63 / 110 | 0 / 0 / 16 / 16 | 31 / 47 / 79 / 125 | 31 / 47 / 79 / 125 | 31 / 47 / 79 / 125 |
| Mixed | Live inference | A | 0 / 0 / 16 / 16 | 15 / 31 / 47 / 63 | 0 / 0 / 16 / 16 | 31 / 46 / 47 / 63 | 31 / 46 / 47 / 63 | 31 / 47 / 62 / 63 |
| Mixed | Live inference | B | 0 / 0 / 16 / 16 | 265 / 296 / 313 / 375 | 0 / 0 / 16 / 32 | 281 / 297 / 328 / 375 | 281 / 391 / 484 / 516 | 281 / 406 / 485 / 516 |

**Resources.** Each entry is CPU as percent of one logical processor / peak sampled working set in MiB. The two entries in a per-camera process column correspond to cameras A and B, respectively.

| Trial model(s) | Window | Samples | Python | Relay | Publisher A / B | Recorder A / B | Detector A / B | Aggregate |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| YOLOX-S | Single | 56 | 190.6 / 215.3 | — | — | — | — | 190.6 / 215.3 |
| YOLOX-S | Dual | 56 | 348.7 / 358.0 | — | — | — | — | 348.7 / 358.0 |
| NanoDet | Single | 56 | 35.4 / 105.1 | — | — | — | — | 35.4 / 105.1 |
| NanoDet | Dual | 56 | 106.3 / 138.4 | — | — | — | — | 106.3 / 138.4 |
| YOLOX-S | Live baseline | 120 | 6.4 / 57.5 | 4.5 / 38.7 | 1.5 / 21.8 · 1.7 / 21.8 | 1.0 / 23.4 · 1.0 / 23.3 | 13.1 / 43.6 · 13.2 / 43.4 | 42.3 / 272.4 |
| YOLOX-S | Live inference | 120 | 361.8 / 365.7 | 5.2 / 39.0 | 1.3 / 21.8 · 1.3 / 22.1 | 1.0 / 23.4 · 1.1 / 23.3 | 16.0 / 49.7 · 15.5 / 46.4 | 403.3 / 590.4 |
| NanoDet | Live baseline | 120 | 6.9 / 56.8 | 4.8 / 38.5 | 1.6 / 21.7 · 1.6 / 21.9 | 0.8 / 23.4 · 1.2 / 23.4 | 12.1 / 43.5 · 11.8 / 43.7 | 40.7 / 272.4 |
| NanoDet | Live inference | 120 | 83.4 / 143.0 | 4.1 / 39.0 | 1.1 / 21.8 · 1.2 / 21.9 | 0.8 / 23.4 · 0.9 / 23.3 | 10.9 / 43.4 · 11.1 / 43.6 | 113.5 / 357.0 |
| Mixed | Live baseline | 120 | 3.5 / 57.8 | 2.6 / 39.0 | 0.6 / 21.8 · 0.8 / 21.8 | 0.4 / 23.4 · 0.3 / 23.4 | 4.8 / 43.6 · 4.6 / 43.5 | 17.6 / 272.8 |
| Mixed | Live inference | 120 | 223.4 / 253.4 | 4.6 / 38.6 | 1.4 / 21.7 · 1.8 / 21.8 | 0.7 / 23.4 · 0.7 / 23.5 | 9.3 / 43.5 · 9.1 / 43.5 | 251.1 / 468.5 |

**NanoDet change against matched YOLOX-S.** Deltas below use the unrounded rates and latencies. Aggregate CPU was 81.4% lower in the single-instance window, 69.5% lower in the dual-instance window and 71.9% lower in live dual inference. Corresponding peak simultaneous working sets fell 51.2%, 61.3% and 39.5%. The finite sample and repeated still scenes limit generalization to active surveillance and different host hardware.

| Window and camera | Completed fps | Current fps | Median forward ms | Median host service ms |
| --- | --- | --- | --- | --- |
| Single A | +1.57 (+45.8%) | +1.57 (+45.8%) | -250.0 (-89.0%) | -266.0 (-89.6%) |
| Dual A | +2.68 (+115.4%) | +2.68 (+115.4%) | -360.0 (-88.5%) | -359.0 (-85.3%) |
| Dual B | +2.68 (+115.4%) | +2.68 (+115.4%) | -359.0 (-88.4%) | -345.0 (-84.8%) |
| Live inference A | +2.60 (+108.3%) | +2.60 (+108.3%) | -359.0 (-91.8%) | -359.5 (-88.4%) |
| Live inference B | +2.60 (+107.6%) | +2.58 (+106.9%) | -360.0 (-92.1%) | -359.0 (-88.4%) |

**Live outcome.** NanoDet met LM-9 with exactly 300 current person results per camera in 60 s at 300 admissions each. It replaced zero unread frames and expired zero results before retrieval. Camera B had 301 completions by the finish-timestamp definition and 300 retrievals counted in the window. Its host counter delta was 300 completions and 300 retrievals. The boundary difference does not contribute an extra current result. Maximum retrieval ages were 140 ms and 125 ms, respectively, under the unchanged 800 ms guard. Throughput in this five-fps experiment was limited by the supplied cadence. The live YOLOX-S baseline admitted 299 and 297 frames and replaced 155 and 152 unread inputs. Its 391 ms median forward still exceeded the 200 ms admission interval. With mixed assignments NanoDet maintained 300 current results and YOLOX-S delivered 199. All counted results contained a person finding.

**Integration verified on disposable loopback.** The two-model YOLOX-S, two-model NanoDet and mixed trials passed in 152.573, 148.980 and 149.200 seconds respectively. Each camera indexed two finalized segments per window. Inference-window publication spacing was within 34 s for each camera in all three trials. Each run strictly decoded eight exports and checked H.264 at 1920 × 1080 and 18–22 fps. Each recorder retained its original process through the measured windows. Historical ranges returned 401 before sign-in and 206 with the MP4 signature after sign-in, while inference was still running. Each reader admitted within the 4–6 fps NET-2 baseline in both windows. Input and output slots stayed bounded and the test checked monotonic result identities, camera and activation provenance and unknown capture UTC. After interrupting camera A, its reader generation advanced from 1 to 3 and completed new forwards, while camera B remained on generation 2 and kept completing inferences. The NanoDet held-forward test separately verified actual old-generation result rejection. Missing and substituted artifact, injected initialization and malformed output tests exercised failure and same-camera capacity recovery. Native forward calls retain cooperative cancellation semantics and may outlast the requested join. These trials provide no target-device process-isolation evidence.

| Gate | Windows feasibility verdict |
| --- | --- |
| LM-1 | **PASS.** Verified FP32 artifact provenance, size, SHA-256, Apache-2.0 license, graph metadata and CPU session compatibility. |
| LM-2 | **PASS.** Explicit registry selection uses the existing host. The host rejects incompatible detector slots and the adapter rejects unsupported settings. |
| LM-3 | **PASS.** Input blobs match exactly, with reference boxes within one pixel and confidence deltas inside the predeclared tolerance. |
| LM-4 | **PASS.** Both expected people found and no findings in the empty fixture. The additional Collins box and Hopper tie were recorded. |
| LM-5 | **PASS.** Reported matched and missed annotations, false person findings, other labels and localization with pinned public fixtures. |
| LM-6 | **PASS.** The mixed live trial verified isolated camera/model/activation identities at 300 and 199 current person results. |
| LM-7 | **PASS.** Invalid artifacts, initialization failure, malformed output, generation invalidation and cooperative cleanup verified. |
| LM-8 | **PASS.** Matched single, dual and live trials measured counts, latencies and sampled resources under the previous CPU limits. |
| LM-9 | **PASS.** Both NanoDet cameras delivered exactly 300 current results in 60 s while staying inside 800 ms. |
| LM-10 | **PASS.** Recording, indexing, strict decode and authorized playback passed in all live assignments. Default and focused regressions passed with declared skips. |

**Verdict.** Increment 3 passes Windows feasibility. Advance NanoDet to provisional model-selection evaluation and model-dependent operating-profile configuration. Measure useful throughput and detection quality on Raspberry Pi before selecting the production default. Keep the 5 ± 1 fps formal NET-2 baseline and the 800 ms experimental freshness limit. Formal DET-1 / VT-3, DET-3 / VT-4, SEC-2 / VT-8, Raspberry Pi performance and storage, and physical-camera and capture-UTC verification remain open. RM-7 remains a PARTIAL PASS and production automatic retention is disabled.

**Reproduction.** Use the isolated Python 3.12.2 environment and exact dependency pins in Increment 2A below, including ONNX Runtime CPU 1.23.2, NumPy 2.2.6, OpenCV Headless 4.12.0.88 and psutil 7.2.2. Use the public YOLOX fixture directory from Increment 2. FFmpeg/FFprobe 9.1 and MediaMTX 1.23.0 must be on PATH for live trials. Chrome and Node enable the existing browser regression. Download the additional artifacts manually to a disposable directory. Runtime code loads local files only.

```powershell
$YoloDir = Join-Path $env:TEMP 'lavn-yolox-2022nov'
$NanoDir = Join-Path $env:TEMP 'lavn-nanodet-i3'
$TrialPython = Join-Path $env:TEMP 'lavn-yolox-2a/venv/Scripts/python.exe'
New-Item -ItemType Directory -Force $NanoDir | Out-Null
$Zoo = 'https://huggingface.co/opencv/object_detection_nanodet/resolve/5bfd47077350a726ad440dd7bd1e1e35e8ebcfb2'
foreach ($TrialFile in @('object_detection_nanodet_2022nov.onnx', 'nanodet.py', 'demo.py', 'LICENSE')) {
    curl.exe -fLsS "$Zoo/$TrialFile" -o "$NanoDir/$TrialFile"
    if ($LASTEXITCODE) { throw "Acquisition failed for $TrialFile" }
}
curl.exe -fLsS 'https://upload.wikimedia.org/wikipedia/commons/3/3d/Apollo_11_Crew.jpg' -o "$NanoDir/apollo-crew.jpg"
curl.exe -fLsS 'https://upload.wikimedia.org/wikipedia/commons/a/af/Apollo_11_crew_in_quarantine.jpg' -o "$NanoDir/apollo-quarantine.jpg"
curl.exe -fLsS 'https://upload.wikimedia.org/wikipedia/commons/thumb/7/70/The_Blue_Marble%2C_AS17-148-22727.jpg/500px-The_Blue_Marble%2C_AS17-148-22727.jpg' -o "$NanoDir/blue-marble.jpg"
Get-FileHash -Algorithm SHA256 "$NanoDir/object_detection_nanodet_2022nov.onnx"
py -B -m unittest discover -s tests -v
& $TrialPython -B -m experiments.run_yolox_trial quality $YoloDir --nanodet-directory $NanoDir
& $TrialPython -B -m experiments.run_yolox_trial equivalence $YoloDir
& $TrialPython -B -m experiments.run_yolox_trial yolox-isolated $YoloDir --backend onnxruntime
& $TrialPython -B -m experiments.run_yolox_trial nanodet-isolated $YoloDir --nanodet-directory $NanoDir
& $TrialPython -B -m experiments.run_yolox_trial live $YoloDir --backend onnxruntime
& $TrialPython -B -m experiments.run_yolox_trial nanodet-live $YoloDir --nanodet-directory $NanoDir
& $TrialPython -B -m experiments.run_yolox_trial mixed-live $YoloDir --nanodet-directory $NanoDir
```

### P3 Phase 3B Increment 2A matched CPU inference runtime comparison

**Implemented and scoped.** The trusted YOLOX registry accepts `backend="onnxruntime"` explicitly. Its default is `"opencv"`. Both load the same verified bytes of the 35,858,002-byte FP32 artifact pinned in Increment 2. The ONNX Runtime session loads the verified in-memory graph and checks its sole FP32 `images` input (1 × 3 × 640 × 640), sole FP32 `output` (1 × 8400 × 85), provider and absence of overridable initializers. The SHA-256 pin limits loading to this graph and the CPU session validates and initializes its operators. The same adapter handles RGB preprocessing, output and probability validation, COCO scoring, class-aware suppression, delivered-image geometry and the 16-finding cap. Each camera owns its own network or session. The common host retains its one pending frame and result, generation checks, host-owned provenance and 800 ms result age limit. Production capture UTC remains unknown. No production dependency was added.

**Runtime configuration.** OpenCV 4.12.0.88 uses DNN CPU, two configured OpenCV threads and OpenCL disabled. ONNX Runtime CPU 1.23.2 uses only `CPUExecutionProvider`, sequential graph execution, two intra-op threads per session, one inter-op thread, `ORT_ENABLE_ALL` graph optimization and disabled intra- and inter-op spinning. Session fallback is disabled at construction. OpenCV continues to supply shared image operations and NMS. These are comparable configured CPU budgets. OpenCV threading is process-wide and ONNX Runtime creates a pool per session. The measurements do not pin workers to specific cores or attribute the shared process resource counters to individual instances. [ONNX Runtime threading settings](https://onnxruntime.ai/docs/performance/tune-performance/threading.html) · [ONNX Runtime Python API](https://onnxruntime.ai/docs/api/python/api_summary.html)

**Method.** Windows build 26300, AMD Ryzen 5 7520U (four physical cores and eight logical processors), Python 3.12.2, FFmpeg/FFprobe 9.1 and MediaMTX 1.23.0. Each backend ran serially in a fresh trial process for each suite. The one- and two-instance isolated windows reused the same public delivered images, offered every 200 ms to the camera slots, with three seconds of warm-up and 28 seconds of measurement per condition. Each live trial used two disposable 1080p20 H.264 loopback publishers, streaming the same portraits, and the same 640 × 360 RGB24 detector profile at 5 fps. The baseline warmed both readers to at least 20 admissions and waited three more seconds before measuring 60 seconds with recording, indexing and sampling active. The inference phase measured another 60 seconds after both hosts were ready for eight seconds and had completed at least three forwards apiece. The 30 s stream-copy segment target, credential scope, recorder workers and index behavior came from the existing loopback fixture.

**Counting and resource measurements.** Admissions, unread replacements and discards before retrieval are counter deltas. Completions are assigned by finish timestamp. A current result requires a completion and retrieval inside the window and passage of the host's unchanged 800 ms guard. Counts can differ by one at a window edge. Duration is wall-clock monotonic time. Windows process user plus system CPU deltas use the first and last samples taken approximately every 500 ms, divided by the full nominal window. One fully used logical processor is 100%. Divide by eight for percent of host logical capacity. This sampling leaves up to approximately one interval outside the CPU delta. Per-process working set is peak sampled RSS. Aggregate working set is the largest simultaneous sum of sampled process RSS values and can count shared pages multiple times. Cold initialization includes checking and loading the artifact and may include a first runtime import. The first native forward can also pay setup costs. Native calls can outlast cooperative cancellation. The disposable runner has a separate process-tree deadline and supplies no production OS-level model isolation.

**Numerical equivalence verified.** The predeclared limits were two delivered-image pixels per edge and 0.001 absolute confidence, with matching labels and counts. Person boxes had to contain the predeclared points and span 40–450 pixels in width. Both runtimes met the limits at confidence 0.35 and NMS 0.50. No raw candidate scores crossed 0.35 on any of the 8,400-row outputs. The secondary tie finding on the Hopper portrait was outside the two expected person detections and appeared in both runtimes. The three-fixture comparison passed in 4.549 s.

| Fixture / finding | OpenCV confidence | ONNX Runtime confidence | Absolute confidence delta | Delivered edges, identical in both |
| --- | ---: | ---: | ---: | --- |
| Collins / person | 0.944007814 | 0.944007754 | 5.96 × 10⁻⁸ | [150, 11, 396, 358] |
| Hopper / person | 0.953760207 | 0.953760147 | 5.96 × 10⁻⁸ | [172, 9, 476, 359] |
| Hopper / tie | 0.544292569 | 0.544291854 | 7.15 × 10⁻⁷ | [296, 246, 343, 293] |
| Generated empty | Zero findings | Zero findings | — | — |

The maximum raw objectness × top-class confidence deltas across all grid rows were 1.67 × 10⁻⁶ for Collins, 6.02 × 10⁻⁶ for Hopper and 3.26 × 10⁻⁸ for the empty fixture.

**Regression sequence.** Before editing, the unchanged `py -B -m unittest discover -s tests -p test_live_recording_index.py -k test_large_archive_yields_to_live_notifications_and_uses_bounded_work -v` gate passed in 5.346 s. It reconciled 180 old rows in batches of four and registered live footage in 167.05 ms during a 150 ms held probe. Focused discovery passed 3/9 YOLOX, 10/11 common-adapter and 11/13 detector-input cases in 0.240, 0.507 and 1.184 s, respectively, with the remaining cases skipped as opt-ins. Full default `py -B -m unittest discover -s tests -v` passed 279/310 in 301.969 s with Chrome and all local media tools available. The 31 skips were 26 opt-in cases and five platform cases for Windows handle sharing, symlink permissions or native POSIX links. The final focused rerun covered the backend assertions that were finalized after default discovery.

The OpenCV runtime suite passed 7/9 in 73.136 s with equivalence and ORT fault injection skipped. The initial ORT runtime suite completed both benchmark windows in its 71.607 s run and reported one test error because a new fault-injection assertion queried the wrong telemetry key. The focused rerun used the host's existing `inference_failed` counter and checked the typed failure and empty findings. All eight selected functional cases passed in 12.372 s, including the corrected check, fixture equivalence, generation and output validation. The benchmark logic and the earlier benchmark samples are unaffected by that test correction. The separately enabled synthetic common-adapter and detector-input suites passed 11/11 in 92.358 s and 13/13 in 254.021 s, respectively. The unchanged mixed detector test saw 120 admissions in the 12 s 10 fps slow-consumer window.

AST syntax checks covered all four edited Python files. `git diff --check` and the production-scope and credential review passed. The cleanup check found zero remaining measured Python, FFmpeg or MediaMTX processes and zero disposable test fixture directories. The isolated environment and run logs were kept for reproduction.

**Throughput and frame disposition.** Counts and rates use the window durations above. ORT is ONNX Runtime. Camera A and B refer to the order of the two disposable sources.

| Backend | Window | Camera | Admitted (fps) | Completed (fps) | Current (fps) | Unread replaced | Stale completions | Expired before retrieval | Init ms |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| OpenCV | Single | A | 140 (5.00) | 36 (1.29) | 11 (0.39) | 104 | 25 | 0 | 94.0 |
| OpenCV | Dual | A | 140 (5.00) | 30 (1.07) | 0 (0.00) | 110 | 30 | 0 | 110.0 |
| OpenCV | Dual | B | 140 (5.00) | 30 (1.07) | 0 (0.00) | 110 | 30 | 0 | 141.0 |
| ORT | Single | A | 140 (5.00) | 91 (3.25) | 91 (3.25) | 49 | 0 | 0 | 156.0 |
| ORT | Dual | A | 140 (5.00) | 59 (2.11) | 58 (2.07) | 81 | 0 | 1 | 343.0 |
| ORT | Dual | B | 140 (5.00) | 59 (2.11) | 58 (2.07) | 81 | 1 | 0 | 343.0 |
| OpenCV | Live baseline | A | 300 (5.00) | 0 (0.00) | 0 (0.00) | 0 | 0 | 0 | — |
| OpenCV | Live baseline | B | 300 (5.00) | 0 (0.00) | 0 (0.00) | 0 | 0 | 0 | — |
| OpenCV | Live inference | A | 300 (5.00) | 69 (1.15) | 0 (0.00) | 231 | 69 | 0 | 203.0 |
| OpenCV | Live inference | B | 299 (4.98) | 69 (1.15) | 0 (0.00) | 231 | 69 | 0 | 219.0 |
| ORT | Live baseline | A | 300 (5.00) | 0 (0.00) | 0 (0.00) | 0 | 0 | 0 | — |
| ORT | Live baseline | B | 300 (5.00) | 0 (0.00) | 0 (0.00) | 0 | 0 | 0 | — |
| ORT | Live inference | A | 300 (5.00) | 139 (2.32) | 139 (2.32) | 160 | 0 | 0 | 671.0 |
| ORT | Live inference | B | 300 (5.00) | 140 (2.33) | 140 (2.33) | 160 | 0 | 0 | 671.0 |

**Latency.** Values are min / median / nearest-rank p95 / max in milliseconds. The completion count is the sample size for service, age at completion and forward time. The current count is the sample size for age at retrieval. Windows clock granularity rounds some short stages to zero.

| Backend | Window | Camera | Prep | Forward | Post | Host service | Completion age | Retrieval age |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| OpenCV | Single | A | 0 / 0 / 16 / 16 | 703 / 735 / 922 / 1062 | 0 / 0 / 16 / 16 | 718 / 750 / 937 / 1078 | 718 / 860 / 1094 / 1172 | 718 / 766 / 797 / 797 |
| OpenCV | Dual | A | 0 / 0 / 16 / 16 | 781 / 883 / 1141 / 1141 | 0 / 0 / 16 / 16 | 797 / 898.5 / 1141 / 1141 | 891 / 1000 / 1250 / 1282 | — |
| OpenCV | Dual | B | 0 / 0 / 16 / 32 | 781 / 875 / 1125 / 1125 | 0 / 0 / 16 / 16 | 782 / 898.5 / 1125 / 1141 | 828 / 1000 / 1203 / 1203 | — |
| ORT | Single | A | 0 / 0 / 16 / 16 | 265 / 297 / 344 / 422 | 0 / 0 / 16 / 16 | 281 / 297 / 360 / 437 | 281 / 406 / 516 / 578 | 281 / 406 / 516 / 578 |
| ORT | Dual | A | 0 / 0 / 16 / 16 | 328 / 438 / 625 / 687 | 0 / 0 / 16 / 16 | 343 / 453 / 641 / 719 | 375 / 563 / 735 / 797 | 375 / 570.5 / 734 / 766 |
| ORT | Dual | B | 0 / 0 / 16 / 16 | 344 / 453 / 625 / 687 | 0 / 0 / 16 / 16 | 359 / 469 / 641 / 687 | 375 / 578 / 719 / 844 | 375 / 578.5 / 704 / 750 |
| OpenCV | Live inference | A | 0 / 0 / 16 / 16 | 812 / 844 / 1000 / 1110 | 0 / 0 / 16 / 16 | 828 / 859 / 1015 / 1125 | 859 / 984 / 1110 / 1296 | — |
| OpenCV | Live inference | B | 0 / 0 / 16 / 16 | 812 / 844 / 1000 / 1141 | 0 / 0 / 16 / 16 | 828 / 860 / 1015 / 1157 | 859 / 984 / 1110 / 1375 | — |
| ORT | Live inference | A | 0 / 0 / 16 / 16 | 359 / 406 / 500 / 578 | 0 / 0 / 16 / 31 | 375 / 422 / 531 / 610 | 406 / 516 / 672 / 750 | 406 / 516 / 672 / 750 |
| ORT | Live inference | B | 0 / 0 / 16 / 16 | 359 / 406 / 500 / 609 | 0 / 0 / 16 / 16 | 375 / 421.5 / 516 / 609 | 390 / 531 / 656 / 766 | 390 / 532 / 656 / 782 |

**CPU and working set.** Each cell is CPU as percent of one logical processor / peak working set in MiB. For two-process cells, the first reading is camera A and the second is camera B.

| Backend | Window | Samples | Python | Relay | Publisher A / B | Recorder A / B | Detector A / B | Aggregate |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| OpenCV | Single | 56 | 139.1 / 323.5 | — | — | — | — | 139.1 / 323.5 |
| OpenCV | Dual | 56 | 235.0 / 576.1 | — | — | — | — | 235.0 / 576.1 |
| ORT | Single | 56 | 186.0 / 226.2 | — | — | — | — | 186.0 / 226.2 |
| ORT | Dual | 56 | 322.4 / 372.5 | — | — | — | — | 322.4 / 372.5 |
| OpenCV | Live baseline | 120 | 6.3 / 57.3 | 3.7 / 39.1 | 1.5 / 21.5 · 1.6 / 21.7 | 0.8 / 23.2 · 0.7 / 23.4 | 9.9 / 43.5 · 10.1 / 43.4 | 34.5 / 271.2 |
| OpenCV | Live inference | 120 | 243.5 / 570.7 | 3.6 / 39.0 | 1.1 / 21.5 · 1.0 / 21.9 | 0.7 / 23.3 · 0.7 / 23.7 | 8.7 / 43.5 · 8.8 / 49.5 | 268.2 / 792.4 |
| ORT | Live baseline | 120 | 5.7 / 56.9 | 3.6 / 38.2 | 1.4 / 21.7 · 1.6 / 21.7 | 0.7 / 23.6 · 0.7 / 23.4 | 9.7 / 43.6 · 9.8 / 43.6 | 33.3 / 272.2 |
| ORT | Live inference | 120 | 355.9 / 363.5 | 4.8 / 39.9 | 1.4 / 21.8 · 1.5 / 21.8 | 1.0 / 23.6 · 0.8 / 23.4 | 13.4 / 43.6 · 13.6 / 43.4 | 392.5 / 577.7 |

**Matched change with ONNX Runtime.** Positive throughput differences mean more completions or current results. Relative current throughput is undefined for an OpenCV baseline of zero.

| Window and camera | Completed fps | Current fps | Median forward ms | Median host service ms |
| --- | --- | --- | --- | --- |
| Single A | +1.96 (+152.8%) | +2.86 (+727.3%) | -438.0 (-59.6%) | -453.0 (-60.4%) |
| Dual A | +1.04 (+96.7%) | +2.07 (zero baseline) | -445.0 (-50.4%) | -445.5 (-49.6%) |
| Dual B | +1.04 (+96.7%) | +2.07 (zero baseline) | -422.0 (-48.2%) | -429.5 (-47.8%) |
| Live inference A | +1.17 (+101.4%) | +2.32 (zero baseline) | -438.0 (-51.9%) | -437.0 (-50.9%) |
| Live inference B | +1.18 (+102.9%) | +2.33 (zero baseline) | -438.0 (-51.9%) | -438.5 (-51.0%) |

Aggregate CPU rose by 46.9 points (+33.7%) in the isolated single-instance window, 87.3 points (+37.2%) in the isolated dual-instance window and 124.3 points (+46.4%) in the live inference window. Corresponding peak simultaneous working sets fell by 97.3 MiB (−30.1%), 203.7 MiB (−35.3%) and 214.7 MiB (−27.1%). Live inference used 33.5% of logical host capacity with OpenCV and 49.1% with ONNX Runtime. This was a single serial pair of trials with two still-image publishers. Run order, power state, clock resolution and the repeated scenes limit generalization.

**Live recording, retrieval and recovery verified on loopback.** Each backend indexed two new finalized segments per camera in each 60 s window. With inference active, publication gaps were 30.016 and 30.000 s for OpenCV and 29.891 and 29.890 s for ONNX Runtime, within the 34 s fixture limit. Each run strictly decoded all eight exports and checked H.264, 1920 × 1080, 18–22 fps and unknown capture UTC. Both original recorder children stayed active through the measurement windows. For each camera, the historical range endpoint returned 401 without authentication and 206 with the MP4 signature after authentication during inference. Admissions of 299–300 frames per camera in 60 s fell within the 4–6 fps NET-2 baseline. The test verified one-slot input and result bounds and capped telemetry. In each publisher fault, camera A advanced from detector generation 1 to 3 and resumed completions. Camera B stayed on generation 2 and continued to complete inferences. The fault timing exposed no pending result in either run. The separate held-forward case deterministically verified invalidation of a genuine old-generation forward, replacement of an unread input and correct host attribution of the latest replacement.

**Performance criterion failed.** ONNX Runtime returned current person findings for all 139 and 140 live forwards, with max retrieval ages of 750 and 782 ms, respectively. The target was 300 current results per camera in 60 s. Both cameras admitted 300 frames and replaced 160 unread inputs each. The 406 ms median forward dominated the roughly 422 ms median service time and exceeded the 200 ms admission period. The exact five-fps admission count supplied the minimum input budget for RC-7. Admission counts can vary by a frame at a window edge. OpenCV reproduced the historical current-person failure under the unchanged assertion, with no current result and 69 stale completions per camera. ONNX Runtime passed the live fixture's current-person check in 154.029 s. The OpenCV fixture ran for 152.494 s and failed that check after exercising the recording, playback, source-recovery and cleanup assertions.

| Gate | Windows feasibility verdict |
| --- | --- |
| RC-1 | **PASS.** Both loaders use the same verified FP32 bytes with the existing size and SHA-256 pin. Missing, pointer and same-size substituted files failed through both registry selections. |
| RC-2 | **PASS.** Explicit trusted selection initialized the CPU-only session with validated graph metadata and fallback disabled. Injected initialization failure produced no result and same-camera worker capacity was available for the next activation. |
| RC-3 | **PASS.** Both expected people, the empty scene, labels, box edges, confidences and candidate threshold checks met the predeclared limits. |
| RC-4 | **PASS.** Verified malformed output, finite FP32 validation, class-aware suppression, the finding cap, bounded slots, generation invalidation, provenance and cooperative cleanup. |
| RC-5 | **PASS.** Matched 28 s single- and dual-host measurements and separate 60 s live windows report throughput, latency and resources for both runtimes. |
| RC-6 | **PASS.** Both cameras recorded, published, indexed, passed strict export decoding and served authorized historical ranges with admission inside the NET-2 baseline during both synthetic trials. |
| RC-7 | **FAIL.** ONNX Runtime returned 139 and 140 of the required 300 current results per camera in 60 seconds. |
| RC-8 | **PASS for functional regressions.** The default suite and scoped functional opt-ins passed with declared skips. The existing OpenCV opt-in current-person performance assertion reproduced its failure. |

**Verdict.** Increment 2A is a PARTIAL PASS. Retain ONNX Runtime as an experimental comparator. The tested CPU configuration of YOLOX-S FP32 falls short as the default candidate. The next bounded comparison should test one genuinely lighter or quantized model under the same controls. Synthetic Windows results partially demonstrate NET-2 and exercise SYS-1 / SYS-2, SYS-3 and the experimental SYS-4 / DET-3 contract. Formal VT-2, DET-1 / VT-3, DET-3 / VT-4, SEC-2 / VT-8 and Raspberry Pi inference, storage and process isolation remain open.

**Reproduction.** Use the public fixtures and pinned downloads listed in Increment 2 below. Install the trial dependencies into a separate virtual environment and put FFmpeg, FFprobe and MediaMTX on PATH. Run each command to completion before starting the next. The `equivalence` command runs both runtimes.

```powershell
$FixtureDir = Join-Path $env:TEMP 'lavn-yolox-2022nov'
$TrialDir = Join-Path $env:TEMP 'lavn-yolox-2a'
py -m venv "$TrialDir/venv"
$TrialPython = "$TrialDir/venv/Scripts/python.exe"
& $TrialPython -m pip install --only-binary=:all: numpy==2.2.6 opencv-python-headless==4.12.0.88 python-dotenv==1.2.1 psutil==7.2.2 onnxruntime==1.23.2 coloredlogs==15.0.2 flatbuffers==26.12.11 humanfriendly==10.1 mpmath==1.3.0 packaging==26.4 protobuf==7.37.1 pyreadline3==5.0.5 sympy==1.14.0
& $TrialPython -B -m experiments.run_yolox_trial equivalence $FixtureDir
& $TrialPython -B -m experiments.run_yolox_trial runtime $FixtureDir --backend opencv
& $TrialPython -B -m experiments.run_yolox_trial runtime $FixtureDir --backend onnxruntime
& $TrialPython -B -m experiments.run_yolox_trial live $FixtureDir --backend opencv
& $TrialPython -B -m experiments.run_yolox_trial live $FixtureDir --backend onnxruntime
```

The scoped functional rerun used `LAVN_YOLOX_BACKEND=onnxruntime`, `LAVN_RUN_REAL_MODEL=1`, `LAVN_RUN_YOLOX_EQUIVALENCE=1` and `LAVN_YOLOX_DIR` pointing at the public fixtures. Its command was `& $TrialPython -u -B -m unittest discover -s tests -p test_yolox_adapter.py -v -k YoloxConfigTests -k test_actual_host -k test_matched_fixture -k test_ort_initialization -k test_output_validation -k test_public_fixtures`. The synthetic suite commands and flags are listed in Increment 2 below. Local run logs are under `$env:TEMP/lavn-yolox-2a`.

### P3 Phase 3B Increment 2 real YOLOX-S adapter

**Scope.** Windows feasibility for SYS-1 / SYS-2, SYS-3, SYS-4 / DET-3 and NET-2. The provisionally evaluated adapter requests packed 640 × 360 RGB24 at the approved 5 ± 1 fps baseline and uses a separate FP32 tensor. Formal VT-2, DET-1 / VT-3, DET-3 / VT-4 and Raspberry Pi capacity remain open. Production capture UTC remains unknown and RM-7 remains a PARTIAL PASS.

**Artifact and runtime.** Official OpenCV Zoo YOLOX-S package, revision `78c368f74ce73ee28fc7a1be418a598c71b58b52`, original `object_detection_yolox_2022nov.onnx`, 35,858,002 bytes. Verified against the published LFS SHA-256 `c5c2d13e59ae883e6af3b45daea64af4833a4951c92d116ec270d9ddbe998063`. The Zoo directory publishes Apache-2.0 and credits OpenCV contributor Sri Siddarth Chakaravarthy. The underlying YOLOX work is by Zheng Ge and colleagues at Megvii. Examining the ONNX graph reports FP32 `images` [1, 3, 640, 640] and FP32 `output` [1, 8400, 85]. The adapter checks the same bytes it loads, and the tested host uses Windows build 26300, Python 3.12.2, a Ryzen 5 7520U (four cores, eight logical processors), and OpenCV DNN CPU with two configured OpenCV threads and OpenCL off. [Pinned Zoo package](https://huggingface.co/opencv/object_detection_yolox/tree/78c368f74ce73ee28fc7a1be418a598c71b58b52) · [Published LFS metadata](https://huggingface.co/api/models/opencv/object_detection_yolox/revision/78c368f74ce73ee28fc7a1be418a598c71b58b52?blobs=true) · [Apache-2.0 license](https://huggingface.co/opencv/object_detection_yolox/blob/78c368f74ce73ee28fc7a1be418a598c71b58b52/LICENSE) · [Upstream YOLOX](https://github.com/Megvii-BaseDetection/YOLOX)

**Contract.** The explicit registry binding chooses the local artifact. Settings are `confidence` (0.35), `nms` (0.50), and `classes` (all classes by default, or comma-separated COCO labels). Thresholds accept 0.01–0.99. The adapter resizes proportionally, fills lower/right padding with 114 and sends contiguous RGB FP32 NCHW without normalization. It decodes the grid with strides 8, 16 and 32 and scores each row as objectness times its highest class probability. It rejects malformed and nonfinite tensors, bounds decoding to 8,400 rows and findings to 16, skips boxes outside the delivered image, suppresses on floating-point width/height per class, then emits deterministic, clipped half-open pixel edges. Source sensor mapping is unverified. The host retains one pending input and result plus one in-flight frame per camera and 1,024 timing records per host. Native forward calls can outlast cooperative cancellation. The disposable trial runner enforces a process-tree deadline separately.

**Public smoke fixtures.** The predeclared expectation was a person overlapping delivered-image point (310, 122) in the Eileen Collins image and (320, 115) in the Grace Hopper portrait, with a width between 40 and 450 pixels. The two public-domain portraits were fitted inside a 640 × 360 delivered image. A generated 114-gray image had zero expected detections. The pinned Python demo and adapter agreed on tensor input, scores, classes and coordinates within one pixel after rounding. The upstream demo passed corner coordinates to an API documented for width and height. The independent comparison ran its original script and then supplied the width/height conversion before NMS. The three fixture counts agreed in both runs. The decoder tests independently cover overlapping same-class and cross-class boxes, padding, clipping, filters, score products, malformed tensors and the limit of 16. [NASA portrait via scikit-image](https://scikit-image.org/docs/0.25.x/api/skimage.data.html#skimage.data.astronaut) · [Hopper portrait, U.S. Navy](https://commons.wikimedia.org/wiki/File:Grace_Hopper.jpg) · [OpenCV DNN NMS API](https://docs.opencv.org/4.12.0/d6/d0f/group__dnn.html)

| Fixture | Result at confidence 0.35 and NMS 0.50 |
| --- | --- |
| Eileen Collins | Person 0.9440, delivered edges [150, 11, 396, 358]. |
| Grace Hopper | Person 0.9538, [172, 9, 476, 359]. The secondary tie label (0.5443) visually overlaps her uniform neckwear and was outside the predeclared smoke expectations. |
| Generated empty | Zero findings. |

Both expected people were detected and the empty fixture gave no false detection. Early smoke runs through the real-time host sometimes aged out even after warming. The fixture correctness check evaluates the same adapter directly. The independent host benchmarks below retain the 800 ms limit. Annotated copies of the two public fixtures are disposable.

**CPU benchmark.** The isolated Windows process fed one 5 fps slot, then two 5 fps slots concurrently, with three seconds of warm-up and 28 seconds of measurement in each condition. Resource readings were sampled every 500 ms (56 samples per condition). CPU percentages use one logical core as 100%. Working set is the peak sampled Python process RSS, including the hosts and runtime. Cold initialization was 140 ms for the single host and 125/140 ms for the two concurrent hosts, including the artifact check and network loading. A first native forward can pay additional setup cost. Each distribution below uses min / median / nearest-rank p95 / max in milliseconds. The observed clock resolution makes very short stages round to zero.

| Configuration | Forward completions | Current results | Preprocessing | Forward | Postprocessing | Total service | Completion age |
| --- | ---: | ---: | --- | --- | --- | --- | --- |
| Single | 31 (1.11/s) | 3 (0.11/s) | 0 / 0 / 16 / 16 | 719 / 875 / 1157 / 1250 | 0 / 0 / 16 / 16 | 719 / 890 / 1187 / 1250 | 734 / 984 / 1297 / 1297 |
| Dual, camera A | 28 (1.00/s) | 0 | 0 / 0 / 16 / 16 | 781 / 953 / 1282 / 1328 | 0 / 0 / 16 / 16 | 797 / 961 / 1297 / 1344 | 828 / 1032 / 1406 / 1469 |
| Dual, camera B | 28 (1.00/s) | 0 | 0 / 0 / 16 / 16 | 782 / 962 / 1281 / 1359 | 0 / 0 / 16 / 16 | 782 / 969 / 1281 / 1359 | 922 / 1063 / 1422 / 1547 |

The three single-host retrieval ages were 750 / 750 / 797 / 797 ms. The host discarded 28 single-host completions and all 56 dual completions as aged. Sampled CPU was 131.1% and 226.3% respectively, with peak working sets of 324.6 and 574.7 MiB. The 15-second pilot yielded 19 single-host completions and missed the pilot's 20-sample gate, so the measurement window was extended to 28 seconds to report latency distributions. Steady inference has a clear performance deficit against the proposed five current results per second per camera.

**Two-camera recording and inference.** Two disposable 1080p20 H.264 publishers looped clips made from the licensed positive fixtures. FFmpeg/FFprobe 9.1 and MediaMTX 1.23.0 served loopback only. The fixture waited for both readers to admit at least 20 samples, added three seconds of baseline warm-up, and measured 60 seconds. The model phase began after both hosts completed three warm-up forwards and ran for another 60 seconds. Cold initialization for the two hosts took 109 and 140 ms. Both phases used the standard 30-second recorder segments and independent dial-outs for recording and detection.

| 60 s phase and camera | Admitted / consumed / completed / current per s | Replaced input | Age discards | Inference min / median / p95 / max (ms) | Publication interval (s) | Indexed |
| --- | --- | ---: | ---: | --- | ---: | ---: |
| Baseline, camera 1 | 4.98 / 5.00 / 0 / 0 | 0 | 0 | — | 29.969 | 2 |
| Baseline, camera 2 | 5.00 / 5.02 / 0 / 0 | 0 | 0 | — | 30.125 | 2 |
| Inference, camera 1 | 5.00 / 1.08 / 1.08 / 0 | 234 | 64 at completion, 1 at retrieval | 766 / 875 / 1157 / 1375 | 30.172 | 2 |
| Inference, camera 2 | 4.95 / 1.07 / 1.08 / 0 | 232 | 65 at completion | 766 / 875 / 1265 / 1344 | 30.016 | 2 |

Admissions and consumption use counter deltas. Forward completions and their disposition use finish timestamps, so boundary counts can differ by one. The admission rates meet the 4–6 fps NET-2 baseline in this small Windows loopback test. Both cameras completed 65 forwards each. Neither produced a current person result, or any current result, within the 800 ms gate. Forward latency alone had medians of 859 and 860 ms. Aggregate CPU rose from 20.3% to 256.9% of one core, and peak simultaneous working set rose from 273.9 to 792.0 MiB. Python fixture and host CPU rose from 3.7% to 233.7%, with peak working set rising from 56.8 to 567.6 MiB. Both phases sampled approximately every 500 ms, 120 times each. CPU measures include loopback client and instrumentation costs. The still-image source favors repeatability and limits generalization to varied live scenes.

Both recorders retained their original launch throughout the measured windows. During active inference, the historical range API returned 401 before authentication and 206 with the MP4 `ftyp` signature after authentication for each archive. Stopping camera 1's publisher invalidated reader generation 1, and restarting advanced it to generation 3 and resumed completions. Camera 2 stayed in generation 2 and kept completing inferences. The actual loopback fault had no pending result to invalidate and exposed no current result after recovery at the real-time age limit. A separate controlled-clock lifecycle test isolates that generation check from inference latency.

The test decoded all eight indexed measurement-window exports with strict FFmpeg errors enabled, verified H.264 at 1920 × 1080 and 18–22 fps, and confirmed unknown capture UTC. Both model workers stopped cooperatively, and the detector, publisher and recorder processes were reaped. The opt-in loopback test still failed its final current-person condition. It ran for 149.746 seconds. The controlled-clock test held a completed real forward before host publication, switched the source generation, observed the old completion being discarded and retrieved a correctly attributed person result for the new generation. The clock control applies to this lifecycle test only.

**Regression evidence.** Before the first edit, `py -B -m unittest discover -s tests -p test_live_recording_index.py -k test_large_archive_yields_to_live_notifications_and_uses_bounded_work -v` passed unchanged in 5.433 seconds. It used 180 old rows and a batch size of four. Live registration took 172.32 ms with a held 150 ms probe. The independent environment's prior timeout remains documented in the preceding increment. The final six-case YOLOX runtime suite passed in 82.318 seconds. The opt-in synthetic adapter suite passed 11 in 99.372 seconds. The final runtime suite overlapped other regression verification. The latency and resource table uses the separate earlier run to avoid concurrent regression load.

Default Windows discovery completed 307 tests in 358.077 seconds, with 278 passing and 29 declared skips, including five new model opt-ins. It exercised the original large-archive test, recording, live indexing, and historical HTTP and Chromium playback. This run used the default Python installation without OpenCV. The opt-in detector suite finished 12 of 13 in 255.111 seconds during overlapping regression activity. The 5 fps loopback passed. The unchanged mixed 2/10 fps case observed 8.83 fps in its short slow-consumer observation window, outside 10 ± 0.5 fps. An isolated repeat of that case passed in 85.452 seconds with 120 admissions in the 12-second 10 fps window. The assertion and detector code stayed unchanged. Syntax, whitespace and production-scope checks passed. No matching trial processes or loopback fixture directories remained. The temporary model directory retained the verified artifact, test logs and two annotated public-image outputs.

| Gate | Evidence |
| --- | --- |
| RMOD-1 | **PASS.** Verified the pinned Zoo revision, FP32 size/SHA-256, Apache-2.0 provenance, runtime versions and ONNX I/O. |
| RMOD-2 | **PASS.** The same trusted registry initialized independently bound real hosts and executed actual forwards. |
| RMOD-3 | **PASS.** Tensor preprocessing and non-square geometry matched the pinned demo. Delivered coordinates matched within one pixel of rounding. |
| RMOD-4 | **PASS.** Verified score products, COCO classes, deterministic class-aware suppression, clipping, negative output, malformed tensor rejection and the 16-finding limit. |
| RMOD-5 | **PASS.** Two predeclared positive persons and the generated empty scene met their smoke expectations. The secondary tie label was recorded separately. |
| RMOD-6 | **PASS.** Missing and substituted artifact initialization failed closed, cooperative cleanup released capacity, and the controlled-clock actual-forward test verified generation separation. The faulted loopback publisher also reconnected and resumed forwards. |
| RMOD-7 | **PASS.** Single and concurrent CPU runs report stage times, age, throughput, CPU and sampled memory. The separate performance classification is **FAIL**. |
| RMOD-8 | **PARTIAL PASS.** Both real hosts completed local inference concurrently with independent recording, indexing and authenticated historical ranges. Neither returned a fresh live person finding. |
| RMOD-9 | **PARTIAL PASS.** Strict playback, bounded storage for frames and results and stale-result rejection were demonstrated under concurrent inference. Positive current-result provenance was verified in the controlled host test, with zero live current results available to check. |
| RMOD-10 | **PASS.** The default regression and existing synthetic checks passed. The mixed detector case passed on an isolated repeat. The data supports a narrowly scoped CPU performance correction before final model selection. |

**Reproduction.** From the repository root, provision a temporary experimental venv and explicitly fetch the approved files. For live verification put FFmpeg, FFprobe and MediaMTX on PATH. The runner uses independent local process deadlines of 100 seconds for runtime checks and 245 seconds for the recording test. It uses no camera configuration or existing archive. Default unittest discovery skips the opt-in cases and requires neither OpenCV nor NumPy.

```powershell
$TrialDir = Join-Path $env:TEMP 'lavn-yolox-2022nov'
py -m venv "$TrialDir/venv"
$TrialPython = "$TrialDir/venv/Scripts/python.exe"
& $TrialPython -m pip install --only-binary=:all: numpy==2.2.6 opencv-python-headless==4.12.0.88 python-dotenv==1.2.1 psutil==7.2.2
$Zoo = 'https://huggingface.co/opencv/object_detection_yolox/resolve/78c368f74ce73ee28fc7a1be418a598c71b58b52'
foreach ($TrialFile in @('object_detection_yolox_2022nov.onnx', 'demo.py', 'yolox.py', 'LICENSE')) {
    curl.exe -fLsS "$Zoo/$TrialFile" -o "$TrialDir/$TrialFile"
    if ($LASTEXITCODE) { throw "Acquisition failed for $TrialFile" }
}
curl.exe -fLsS 'https://raw.githubusercontent.com/scikit-image/scikit-image/v0.25.2/skimage/data/astronaut.png' -o "$TrialDir/astronaut.png"
curl.exe -fLsS 'https://raw.githubusercontent.com/matplotlib/matplotlib/v3.10.3/lib/matplotlib/mpl-data/sample_data/grace_hopper.jpg' -o "$TrialDir/grace_hopper.jpg"
Get-FileHash -Algorithm SHA256 "$TrialDir/object_detection_yolox_2022nov.onnx"
& $TrialPython -B -m experiments.run_yolox_trial runtime $TrialDir
& $TrialPython -B -m experiments.run_yolox_trial live $TrialDir
py -B -m unittest discover -s tests -v
```

For the unchanged synthetic model and detector opt-ins, enable `LAVN_RUN_MODEL_ADAPTER=1` or `LAVN_RUN_DETECTOR_INPUT=1` and use the matching `test_model_adapter.py` or `test_detector_input.py` discovery pattern. Set `LAVN_TEST_BROWSER` to the installed Chromium executable and put Node on PATH to include historical browser playback in the default regression.

### P3 Phase 3B Increment 1 common model adapter contract

**Scope and traceability.** The approved November 4 blueprint ties SYS-4 and DET-3 to common model loading and standardized output in VT-4. DET-1 / VT-3 needs the defined ground-truth detection benchmark. NET-2 / VT-2 retains the 5 ± 1 fps detector-input baseline. The supervisor's direct-inference direction describes a future preconfigured default model and compatible user-selected models. This increment tests the contract with fixture output. It exercises the SYS-1 / SYS-2 local boundary, independent recording operations relevant to SYS-3, and approved retrieval relevant to SEC-2. Physical cameras, Raspberry Pi capacity, and formal VT-2, VT-3, VT-4 and VT-8 are outside these checks.

**Pre-change gate.** `py -B -m unittest discover -s tests -p test_live_recording_index.py -k test_large_archive_yields_to_live_notifications_and_uses_bounded_work -v` passed on the Windows host in 4.910 s, with 180 historical rows, batches of four, and a 205.33 ms live registration during a 150 ms held probe. The review's separate run reportedly reconciled about 109 ms beyond the original eight-second deadline. That run remains a timing failure. It was not reproduced here, and its cause remains unestablished. The original index test and production behavior were preserved.

**Capability and selection.** An immutable `ModelSpec` identifies a model and version, declares its requested `DetectorProfile`, output kinds, temporal-state use and preprocessing description. `ModelAdapter` provides specification, model-specific configuration validation, initialization, generation reset, single-frame processing and cleanup. Frame bytes are the existing immutable `DetectorFrame`. Model internals can use different tensor dimensions and handle their own transforms. A registry selects a host-registered class through a stable identifier. A default uses the same validation and activation path as explicit selection. Settings are a bounded map of scalar values, validated against explicit per-model options and frozen after validation. The host checks delivered packing, dimensions and configured sampling rate against the selected profile. No motion stage is required by the interface.

| Fixture | Detector input | Configuration and output |
| --- | --- | --- |
| `fixture-object` v1, registry default | 320 × 180 packed RGB24 at 10 fps | Configurable synthetic confidence and cooperative test delay. Emits one object-style finding and a box in delivered-image coordinates. |
| `fixture-label` v1 | 320 × 180 gray8 at 2 fps | Configurable warm-up count and fault injection. Emits an empty success during warm-up and a generic label afterward. Resets its bounded warm-up counter for a fresh reader generation. |

Selecting an already registered compatible adapter is separate from accepting artifacts for an approved runtime. Executable custom adapters would require an independently designed permission and process boundary. This registry uses only host-owned factory classes. It does not resolve a user identifier to an import, load model files, or execute user-supplied code. The two fixture profiles exercise negotiation and delivery, while the existing 5 fps tests preserve the NET-2 regression.

**Lifecycle and failure policy.** The host begins inactive, reserves capacity, initializes on its own thread, and becomes ready only after initialization succeeds. It consumes only the camera's latest-frame slot and invokes generation reset before processing the first frame of a new reader epoch. The recorder and decoder admission thread invoke no model code. Two hosts per registry and one active host per camera are permitted. A registered factory returning an already active instance is rejected before initialization. Initialization or reset errors mark the activation failed and trigger cleanup. An inference exception yields a typed failure and stops that activation. Malformed output yields a typed failure and permits continued processing. Shutdown invalidates pending results immediately and signals cooperative cancellation. A join deadline returns an unsuccessful close if an adapter is still running. The registry keeps capacity reserved until cleanup completes, and retains the reservation if cleanup raises. No fallback is selected after failure. The fixture tests establish cooperative cleanup and capacity withholding. They give no guarantee of forced thread cancellation or hard containment for a real runtime.

**Result and memory contract.** Each immutable result derives camera, model version, activation identity, reader generation, sequence, image layout and timestamps from the host and delivered frame. It carries host monotonic observations for frame assembly, inference start and inference completion. Supported input source PTS and time base are passed through. Capture UTC remains unknown. A successful empty finding tuple is distinct from failure. Each result has at most 16 immutable object or generic label findings, bounded printable labels up to 64 UTF-8 bytes, optional finite confidence in [0, 1], and an optional half-open integer box for objects. Boxes use the delivered image's pixel edges and must remain inside it. A future adapter must establish any mapping from an internal tensor or to the original camera image. There is no arbitrary metadata field or retained adapter exception text. The host retains at most one pending result and one active frame per worker. Decoder slots retain at most one pending frame per camera separately. Telemetry retains at most 1,024 timing records without pixel bytes or findings. The label fixture keeps fixed-size counters and performs no batching.

Source generation and frame age are checked before inference, when accepting a completion and on one-shot result retrieval. The default result age limit is 800 ms from frame observation, in addition to the detector slot's independent freshness policy. An invalidated source or stopping activation cannot publish a current result. A result is current as of retrieval and may age afterward. The isolation tests cover old activations, cross-generation input, stale completion and retrieval, competing launches, failure during initialization/reset/inference, malformed results, and a timed-out cooperative join.

**Authorized loopback evidence.** With Windows 11 build 26300, Ryzen 5 7520U, Python 3.12.2, FFmpeg/FFprobe 9.1 and MediaMTX 1.23.0, the fixture reused the textured 1080p20 sources and the ordinary 30 s H.264 stream-copy recorders. It warmed the sources and readers for eight seconds, measured ten seconds with the recorders and readers active, then activated both adapters and measured a 60 s steady window. Set `LAVN_RUN_MODEL_ADAPTER=1` and run `py -B -m unittest discover -s tests -p test_model_adapter.py -v`.

| Fixture on final repeat | Admitted per second | Consumed per second | Valid completions per second | Replaced input frames | Inference min / median / max (ms) | Frame age at start min / median / max (ms) | Age at completion min / median / max (ms) |
| --- | ---: | ---: | ---: | ---: | --- | --- | --- |
| RGB24 object with a 240 ms cooperative delay | 9.983 | 4.000 | 4.000 | 358 | 234 / 250 / 266 | 0 / 47 / 110 | 234 / 297 / 360 |
| Gray8 label | 2.000 | 2.000 | 2.000 | 0 | 0 / 0 / 0 | 0 / 0 / 16 | 0 / 0 / 16 |

The repeat admitted 599 and 120 frames, consumed 240 and 120, and retrieved all 240 and 120 valid results completing in the window. Consumption uses the counter delta at the window boundary. Completion uses the monotonic finish time. Timing distributions contain 240 and 120 observations. Zero durations reflect the available clock resolution. These are synthetic fixture timings. The RGB input kept producing while its model worker intentionally skipped older frames.

The first model trial sampled aggregate CPU of 79.06% of one core and peak sampled working set of 335,093,760 bytes before activation. With both hosts it sampled 73.36% and 338,833,408 bytes. Python fixture CPU was 5.63% before activation and 15.34% with the hosts. On the repeat, aggregate CPU was 116.88% before and 104.17% with the hosts, with peak working sets of 335,962,112 and 338,550,784 bytes. Python fixture CPU was 27.03% and 24.01%. CPU is the sampled user-plus-system delta over the measurement window, with one logical core as 100%. Working sets were sampled roughly every 500 ms, 20 times before activation and 120 times afterward, and the aggregate peak is a simultaneous sum. Concurrent dev-host regressions, publisher scene generation, monitoring, process scheduling and shared pages contribute variance. These observations include host and fixture costs. They do not isolate real inference overhead or establish Raspberry Pi throughput.

Each camera published and indexed at least two segments before the fault check. Strict H.264 decode and measured 1080p cadence passed. Historical playback returned 401 without authorization and 206 for an approved range. In the repeat, the label fixture raised one controlled inference exception after 135 successful completions. It produced a failure envelope and stopped its host. Both recording workers retained their original launches, and the failed adapter's own detector reader kept sampling. The peer adapter stayed ready through the fault, reset when its decoder was then deliberately restarted, and returned a new-generation result. Two slow-fixture completions were intentionally discarded during reconnect and teardown. No steady-window output was invalid. The test also verifies malformed and stale outputs using deterministic fixtures. Both model workers stopped, both detectors and publishers were reaped, and both recorder processes shut down.

**Focused commands.** `py -B -m unittest discover -s tests -p test_model_adapter.py -v` passed ten deterministic cases in 0.591 s with the concurrent case skipped. The first opt-in run passed ten in 92.431 s, before adding the cleanup-failure capacity check. The final opt-in command passed all 11 in 93.668 s. The unit tests include a blocked fixture that outlasts the requested join, returns only after release, and cannot admit a replacement activation or publish its delayed result while stopping.

**Regression.** `py -B -m unittest discover -s tests -p test_detector_input.py -v` passed 11 in 1.237 s with two opt-in skips. With `LAVN_RUN_DETECTOR_INPUT=1` the unchanged suite passed all 13 in 254.509 s, including the 5 fps and mixed profiles. The original two-camera 5 fps run admitted and consumed 300 distinct frames per camera in 60 s, with all 10 s windows at 4.9–5.1 fps. Focused runs using `py -B -m unittest discover -s tests -p <pattern> -v` passed 18 recording tests (`test_recording.py`, 4.516 s), 13 live-index tests (`test_live_recording_index.py`, 8.486 s), 14 historical HTTP and browser tests (`test_recording_http.py`, 9.130 s) and seven live HLS HTTP tests (`test_live_hls_http.py`, 2.822 s). The original large-archive index test passed in the focused and full runs. `py -B -m unittest discover -s tests -v` passed 276 of 300 in 309.835 s with 24 declared platform or opt-in skips. Syntax and tracked and new-file whitespace checks passed. The cleanup check found zero matching experiment processes and zero remaining disposable detector directories.

| Gate | Evidence |
| --- | --- |
| MA-1 | **PASS.** Declared valid configuration, RGB24 and gray8 profiles, output capabilities and temporal requirements. |
| MA-2 | **PASS.** The same trusted registry selected and validated the default and alternative without dynamic loading. |
| MA-3 | **PASS.** Verified initialization, ready processing, reset, typed failures, cooperative join and cleanup. |
| MA-4 | **PASS.** Stateful label and object-style fixtures used the same host and left recorder and reader code unchanged. |
| MA-5 | **PASS.** Verified bounded findings, optional delivered-image boxes and host-controlled activation and frame provenance. |
| MA-6 | **PASS.** Slow and failing adapters used one in-flight frame and one pending result, with bounded telemetry. |
| MA-7 | **PASS.** Rejected malformed or foreign evidence, and discarded results after expiry, generation invalidation or deactivation. |
| MA-8 | **PASS.** Both readers admitted frames while both recorders published and indexed. Approved historical retrieval and strict decode passed. |
| MA-9 | **PASS.** Measured fixture resources and verified cleanup with explicit in-process security and cancellation limits. |
| MA-10 | **PASS.** The full regression passed with declared skips. First Real Default Model Integration and Benchmarking is the next milestone. |

**Overall verdict: PASS for Windows synthetic feasibility.** Capture UTC remains unknown and RM-7 remains **PARTIAL PASS**. Actual inference behavior, formal VT-2 / VT-3 / VT-4, applicable security verification, physical-camera behavior, and Raspberry Pi capacity remain open.

### P3 Phase 3A Increment 2 configurable model-agnostic detector input

**Design direction.** The supervisor prefers direct inference through a common adapter. The proposed setup wizard will offer a preconfigured default model for new users and a compatible configurable model for advanced users. Classical motion remains an optional optimization. This increment supplies only the image and scheduling boundary. NET-2 / VT-2 retains its approved 5 ± 1 fps baseline. The alternative input profiles are feasibility controls and do not change the blueprint. DET-3 / VT-4 and SYS-4 inform the future adapter boundary. Local handling, concurrent recording and authorized access retain their SYS-1 / SYS-2, SYS-3 and SEC-2 baselines.

**Pre-change gate.** `py -B -m unittest discover -s tests -p test_live_recording_index.py -k test_large_archive_yields_to_live_notifications_and_uses_bounded_work -v` passed one test in 4.754 s on the Windows development host. The test reconciled the 180-row fixture with batch size four and measured a 172.31 ms live registration with a 150 ms held probe. The independent review's timeout was not reproduced. Its cause remains unestablished. The original assertions, deadlines and index implementation were preserved.

**Profile and ownership.** `DetectorProfile` is immutable and couples a validated image format to a 1–20 fps target, frame-byte budget and bounded startup, freshness and stall deadlines. Width and height are each limited to 640 pixels with a 230,400-pixel area cap. Gray8 stores one luminance byte per pixel. RGB24 stores three tightly packed bytes in R, G, B order. There is no row padding. The maximum permitted frame budget is 691,200 bytes. Live 320 × 180 profiles hold at most 57,600 gray8 bytes or 172,800 RGB24 bytes in the one pending slot. Reader assembly can concurrently hold one mutable image buffer and an owned immutable result. Consumers hold their current frame separately. The FFmpeg filter resizes directly to the requested dimensions. The default and tested live outputs preserve 16:9. A different output aspect ratio stretches to the configured dimensions. Model-specific normalization, letterboxing and tensor conversion remain adapter responsibilities.

The frame keeps canonical camera identity, reader generation, sequence, image format and monotonic observation time after raw-frame assembly. FFmpeg rawvideo supplies no source packet PTS or time base to the envelope. Capture UTC stays unknown. Stop the reader and close the old slot before starting a new profile. A new slot receives a distinct process-scoped generation even when its camera and format match the previous slot. Closed slots invalidate pending frames, and the active slot rejects foreign generations and layouts. The synchronous verification hooks are bounded synthetic-fixture observations. Future model work belongs on a separate consumer.

**Sampling and health.** FFmpeg selects existing frames whose presentation timestamp has advanced by the configured period minus a 1 ms rounding allowance, then uses passthrough output timing. This spacing rule quantizes the sustainable rate to the source cadence. A host-time guard of 60% of the configured period drops burst arrivals without requiring an additional full-period wait. The host guard ranges from 600 ms at 1 fps to 30 ms at 20 fps. Source timestamp gaps produce gaps in samples, and host observations do not reconstruct media PTS. Freshness defaults to the larger of 0.8 s and 2.5 sample periods. Stall detection defaults to the larger of 1.5 s and four periods after the last complete selected output. The RTSP socket timeout is at least 2 s and exceeds the selected-output stall deadline by at least 0.5 s. The default startup deadline is 9 s. This preserves the gray8 5 fps deadlines and gives a healthy 1 fps profile 2.5 s freshness and 4 s before a stalled decoder is restarted. One decoder, one supervisor, two bounded pipe readers and at most eight launch attempts per camera remain the fixture limits.

**Generated evidence.** With FFmpeg/FFprobe 9.1 full build, 120 independently marked frames over six media seconds at 20 fps supplied the following distinct selected outputs. For the non-divisor profile, 20 fps source timestamps advance in 50 ms steps. A 7 fps profile must therefore wait three input ticks between selections, yielding 6.667 fps, 0.333 fps below the requested rate. This quantization is expected for this spacing rule.

| Configured fps | Distinct selected frames | Measured media fps |
| ---: | ---: | ---: |
| 1 | 6 | 1.000 |
| 2 | 12 | 2.000 |
| 5 | 30 | 5.000 |
| 7 | 40 | 6.667 |
| 10 | 60 | 10.000 |
| 20 | 120 | 20.000 |

A 20 fps request on a 4 fps source yielded all 24 supplied frames in six media seconds, with no duplicates. A one-second PTS gap produced no extra output. The existing gray8 VFR checks still selected the same 17 distinct markers at both resolutions. The 320 × 180 packed RGB samples preserved distinct markers and the red-biased and blue-biased patches measured `[255, 188, 130]` and `[80, 151, 212]` in R, G, B order. An early generated check used a width outside the test marker's equal-cell grid. The RGB check uses an aligned profile, retaining the same packing, color, boundary and identity assertions.

**Mixed-profile live result.** Two authorized 1080p20 synthetic sources ran the unchanged stream-copy and 30 s publication path in the Windows 11 build 26300 / Ryzen 5 7520U fixture with Python 3.12.2, SQLite 3.43.1 and MediaMTX 1.23.0. The sources used moving textures, neutral marker bands and colored chroma patches for the RGB reader. After eight seconds of warm-up, the 60 s measurement produced the following results. Admission and normal retrieval counts and 10 s windows agreed for each camera. Both decoders reported 1,200 decoded frames and launched only once, with zero invalid marker evidence. Camera 2 dropped one selected sample in the host guard.

| Profile | Window rates (fps) | Admitted / consumed | First valid (ms) | Host observation age min / median / max (ms) | Source marker age min / median / max (ms) |
| --- | --- | ---: | ---: | --- | --- |
| Camera 1, 320 × 180 gray8 at 2 fps | 2.0 / 2.0 / 2.0 / 2.0 / 2.0 / 2.0 | 120 / 120 | 672 | 0 / 0 / 16 | 78 / 109 / 141 |
| Camera 2, 320 × 180 RGB24 at 10 fps | 10.0 / 10.0 / 10.1 / 9.9 / 10.0 / 9.9 | 599 / 599 | 843 | 0 / 0 / 16 | 78 / 110 / 203 |

The mixed slow-consumer run paused both consumers for 1.25 s after each retrieval for a 12 s measurement. Gray8 admitted 24 and consumed ten, replacing 13. RGB24 admitted 120 and consumed ten, replacing 109. Host observation ages across each set of ten were 0 / 171.5 / 328 ms and 0 / 54.5 / 94 ms respectively. Source-marker ages were 109 / 273.5 / 437 ms and 110 / 157 / 204 ms. Both slots stayed bounded to one pending frame and ended healthy in the same reader generations. These are monotonic observation and synthetic source ages, with zero indicating clock readings equal at the available resolution. They provide no capture UTC or inference throughput claim.

Each camera indexed two finalized segments, passed strict FFmpeg decoding and actual 1080p cadence checks, and the historical endpoint returned 401 before authorization and 206 for an approved range. Publication intervals were 30.125 and 29.813 s. Neither recorder restarted. The short exclusive SQLite transaction succeeded during capture. In 121 samples at approximately 0.5 s spacing, aggregate CPU was 85.65% of one core and the simultaneous peak sampled working set was 333,242,368 bytes. The gray8 and RGB24 decoders used 6.02% and 7.66% of one core and individually peaked at 43,278,336 and 43,622,400 bytes. CPU is the user-plus-system delta divided by the 60 s window. The aggregate spans the relay, publisher, recorder, reader and test-harness processes. The Windows regression overlapped this trial. Peak sampled memory can include shared pages. The fixture's synthetic image complexity, RTSP loopback and Windows hardware give no Raspberry Pi capacity estimate.

**Original 5 fps loopback regression.** Both 60 s measurements and the original NET-2 window assertions ran. Recording alone indexed two segments per camera, with publication intervals of 29.844 and 29.953 s, aggregate CPU of 72.37% of one logical core and peak sampled working set of 253,198,336 bytes. With two gray8 readers, both cameras again indexed two segments with 29.875 s intervals. The detector delivered 300 and 299 distinct frames and matched those counts at normal retrieval. Camera 1's 10 s windows were 5.0 / 5.0 / 5.0 / 5.0 / 5.1 / 4.9 fps, and Camera 2's were 5.0 / 4.9 / 5.0 / 5.0 / 5.0 / 5.0 fps. Source-to-consumer age was 93 / 109 / 172 ms and 78 / 110 / 312 ms. Aggregate CPU was 76.61%, peak sampled working set was 341,413,888 bytes and each decoder used 5.81% and 5.55% of one core. All resource figures are observations from this workload.

In the original slow-consumer test, 60 admissions yielded ten consumptions and 49 unread replacements in 12 s, with host age 0 / 93.5 / 156 ms. An induced decoder-only failure recovered a valid frame after 1.282 s while neither recorder restarted. Source interruption cleared the pending frame, and reconnect delivered the first new marker after 1.484 s. The peer stayed in its original detector and recorder sessions. Controlled retries after the source itself was interrupted remained camera-local. The test verified child and reader teardown and strict decoding of recorded samples.

**Reproduction.** `py -B -m unittest discover -s tests -p test_detector_input.py -v` passed 11 of 13 in 1.437 s with the two live cases skipped. With `LAVN_RUN_DETECTOR_INPUT=1`, the same command passed all 13 in 256.853 s, including the original recording-only and 5 fps trial and the new mixed trial.

Focused Windows runs of `py -B -m unittest discover -s tests -p <pattern> -v` passed 13 live-index tests (`test_live_recording_index.py`, 8.515 s), 14 historical HTTP tests (`test_recording_http.py`, 9.978 s, with Chrome enabled) and seven live HLS HTTP tests (`test_live_hls_http.py`, 2.738 s). The original large-archive test passed again in the focused index suite with a 166.74 ms live registration. The detector cleanup check found zero matching processes and zero remaining disposable directories.

**Full Windows regression.** `py -B -m unittest discover -s tests -v` passed 266 of 289 in 297.760 s with 23 declared platform or opt-in skips. The original large-archive check passed in this run as well. Recording, indexing, seek, authorization, historical browser playback and retention checks passed with the declared skips. Syntax, tracked whitespace and the separate untracked-file inventory check passed. No new files were added.

| Gate | Evidence |
| --- | --- |
| CF-1 | **PASS.** Validated immutable rate, dimensions, packing, frame budget and deadline configuration. |
| CF-2 | **PASS.** Default gray8 selection and all original 4–6 fps window assertions passed. |
| CF-3 | **PASS.** Verified packed RGB byte count, order and red and blue values through generated H.264 and the live RGB reader. |
| CF-4 | **PASS.** Distinct generated and live frame markers verified. The 7 fps request measured 6.667 fps, and no samples were manufactured across VFR, a timestamp gap or a slower source. |
| CF-5 | **PASS.** The 1 fps freshness check spanned a sample interval. The live 2 fps reader delivered every window without a restart and remained current under slow consumption. |
| CF-6 | **PASS.** One pending immutable frame per slot, with bounded replacement and age during slow consumption at both rates. |
| CF-7 | **PASS.** Rejected invalid profiles, partial data, old frames after a stop-and-restart, and frames using an incompatible layout. |
| CF-8 | **PASS.** Mixed-profile readers ran alongside both recorders, the indexer and authorized retrieval. |
| CF-9 | **PASS.** Measured resource use and verified decoder and source fault isolation, child reaping and reader shutdown. |
| CF-10 | **PASS.** The complete Windows regression passed, with explicit profile and lifecycle prerequisites for a future common model adapter. |

**Overall verdict: PASS for Windows synthetic feasibility.** NET-2's approved baseline remains 5 ± 1 fps. Raspberry Pi capacity, physical-camera behavior, formal VT-2 and other applicable formal verification remain open. Production capture UTC stays unknown and RM-7 remains **PARTIAL PASS**.

### P3 Phase 3A Increment 1 detector input and bounded sampling

**Scope and traceability.** The November 4 blueprint's NET-2 / VT-2 detector-input baseline is 5 ± 1 fps. This Windows synthetic experiment tests actual admitted and consumed frames at 4–6 fps per camera with parallel recording and indexing. It supports the future DET-3 / VT-4 common input boundary without defining the model adapter. SYS-1 / SYS-2 local handling, SYS-3 concurrent ingestion, NET-1 delivery, NET-3 recovery, and SEC-2 authentication remain subject to their formal verification procedures. The experimental profile is 320 × 180 gray8, which preserves the fixture's 16:9 aspect ratio. The profile is provisional and places no grayscale constraint on a later adapter.

**Architecture and frame contract.** One loopback MediaMTX publisher per camera feeds an ordinary video-only H.264 stream-copy recorder and a separately authorized detector decoder. The recorder retains its 30 s segment target and post-rename SQLite registration. The detector retains exactly one pending frame in a camera-scoped slot. Each frozen envelope contains the canonical camera ID, monotonically advancing reader generation and sequence, dimensions, pixel format, immutable owned bytes and a monotonic timestamp taken after complete pipe assembly. Buffered assembly checks the configured byte count and rejects a partial terminal frame. Rawvideo carries neither a source PTS nor its time base, so both fields are absent in live envelopes. A detector reader generation is independent of a recorder session. Capture UTC stays unknown.

FFmpeg first applies a presentation-time `select` filter with approximately 200 ms spacing, then area downscales to grayscale. Output uses passthrough timing, so it selects existing frames without using frame-rate duplication. The reader rejects unverified marker evidence in this fixture and drops candidate frames separated by less than 120 ms of host observation time to limit burst delivery after probe or buffering delays. These host observations provide no source PTS reconstruction. Pre-selection `showinfo` counts measure reported decoded frames, and complete raw frames measure delivered selections. The fixtures verify sample identity independently using complementary luminance markers painted before encoding and wide enough to survive grayscale and resizing. The host also records when each marker was painted. Synthetic source-to-consumer age includes publisher, encoder, relay, decoder and consumer handling. Host observation-to-consumer age starts at complete raw frame assembly.

**Ownership and failure policy.** A later admission replaces an unread pending frame, and taking a frame clears it. Retained consumer bytes are immutable. The slot rejects the wrong camera, image format, duplicate or regressing sequence, prior generation, and stale or future host observations. The 800 ms fixture freshness budget expires a pending frame and exposes stale input. EOF, timeout or interruption invalidates the generation and clears its slot. The next reader starts a fresh generation. Shutdown invalidates the slot and wakes waiters. Counters distinguish admission, consumption, unread replacement, invalidation and rejection. Detector drops are separate from recording delivery and do not measure transport packet loss.

**Resource limits.** Each live slot retains at most 57,600 image bytes, or 115,200 for both. Each reader assembles one image at a time using a fixed-size scratch buffer and an immutable result. A consumer can retain its current frame while the producer assembles and replaces the pending frame, and the known fixture consumers each hold one. Test metrics retain at most 2,048 events per stream and source references at most 3,200 timestamps per publisher. Each reader uses one FFmpeg child, one supervisor, one image pipe reader and one diagnostics drain. The drain counts decode reports, discards all diagnostic text and reads chunks of at most 2,049 bytes. Startup and stalled-frame deadlines are 9 s and 1.5 s, with at most eight attempts and 0.35–1.4 s backoff. The test enforces a shared 260 s scenario deadline for orchestration, with bounded decode, child reaping and worker waits. Two FFmpeg decode threads per reader and one filter thread were used.

**Windows fixture and reproduction.** Windows 11 build 26300, AMD Ryzen 5 7520U, Python 3.12.2, SQLite 3.43.1, FFmpeg/FFprobe 9.1 full build and MediaMTX 1.23.0. Run `py -B -m unittest discover -s tests -p test_detector_input.py -v` for deterministic and generated-media verification. Set `LAVN_RUN_DETECTOR_INPUT=1` for the disposable RTSP trial. Both configurations used two 1920 × 1080, 20 fps YUV420p publishers with two x264 ultrafast threads, zero B-frames, zerolatency, one-second GOP and 2 Mbit/s rate settings. Each source included tiled luma texture and two moving textured shapes. These controlled graphics exercise motion and frame identity. Real surveillance video adds noise, complex motion, lighting changes and Wi-Fi variability. Camera-specific fixture credentials read only the corresponding loopback source. The detector uses neither the authenticated HTTP media path nor a production camera connection. The baseline and instrumented windows each measured 60 s after an eight-second warm-up. Compare the 320 × 180 live format with 640 × 360 only in the generated test. Both selected the same 17 distinct VFR source frames from 80 submitted images, with 57,600 and 230,400 bytes per sample respectively.

**First live trial.** The first complete opt-in command passed all six tests in 169.113 s. Detector admissions and normal retrieval agreed exactly in every steady window. The observer sampled 1,201 and 1,200 pre-selection decode reports, about 20 fps on both sources. Decoders delivered 301 and 300 complete selected frames, of which the host pace guard discarded one and two. Both streams had zero invalid marker evidence and zero reader relaunches during the measurement.

| Camera | Admission and normal retrieval over six consecutive 10 s windows (fps) | Admitted / read | First valid from launch (ms) | Host observation age min / median / max (ms) | Source marker age min / median / max (ms) |
| --- | --- | --- | ---: | --- | --- |
| camera-1 | 5.0 / 4.9 / 5.1 / 4.9 / 5.0 / 5.1 | 300 / 300 | 453 | 0 / 0 / 31 | 93 / 109 / 235 |
| camera-2 | 5.0 / 4.8 / 5.0 / 5.0 / 5.0 / 5.0 | 298 / 298 | 469 | 0 / 0 / 16 | 62 / 109 / 391 |

Zeros indicate that the local observation and retrieval clock readings agreed at the available resolution. The 12 s slow-consumer check used a 1.25 s processing pause, admitted 60, retrieved 10 and replaced 49 unread frames. Host age was 0 / 93.5 / 172 ms and source marker age was 109 / 195 / 296 ms across ten samples. Producer throughput remained 5 fps and the slot never held more than one unread frame.

Both ordinary recorders finalized and indexed two segments during each steady configuration, with no recorder restarts during measurement. The initial publication intervals were 29.938 / 29.922 s for the baseline and 29.922 / 29.859 s with sampling. The test verified H.264, 1920 × 1080, 18–22 fps, strict FFmpeg decoding, unauthorized HTTP 401 and approved byte-range 206. A brief exclusive SQLite transaction succeeded during capture. An induced detector-only kill restored valid input in 1.281 s while both recorders remained in their original sessions. A source pause exposed stale or unavailable input and cleared the pending frame. On source replacement, the first new marker arrived after 1.359 s in detector generation four. The peer stayed in generation one, continued sampling, and published in its original recorder session. Camera 1's recorder retried after the source interruption. The fault sequence and shutdown completed without a reader or recorder shared failure.

| First trial resource sample | Recording-only | Recording plus detectors |
| --- | ---: | ---: |
| Aggregate CPU, one-core percent | 64.43 | 87.92 |
| MediaMTX CPU | 3.28 | 4.22 |
| Both publisher processes CPU | 44.09 | 51.64 |
| Both recorder processes CPU | 1.56 | 1.69 |
| Both detector processes CPU | — | 14.11 |
| Python process CPU | 15.49 | 16.25 |
| Aggregate peak sampled working set (bytes) | 244,473,856 | 341,762,048 |
| Both detector processes peak sampled working set (bytes) | — | 93,478,912 |

CPU uses the user-plus-system time delta over 60 s, normalized so 100% represents one logical core. Working sets are sampled approximately every 0.5 s with 121 snapshots per window. Aggregate peak is a simultaneous sum. Shared pages can appear in multiple working sets. Python includes publisher scene generation, supervision, consumers, and the index writer. These are sampled Windows fixture values with no Raspberry Pi throughput implication.

**Per-process repeat.** The expanded sample ran alongside the Windows regression and is reported separately from the first trial. Both camera slots admitted and delivered 299 distinct frames in 60 s. All 10 s windows were 4.9–5.1 fps. The two decode counts were 1,199 and 1,201, and one selected output per camera was intentionally paced out. Source-marker ages were 78 / 109 / 234 ms and 93 / 110 / 219 ms. The first samples arrived in 718 and 640 ms. Two recordings per camera were indexed in both modes. Baseline publication intervals were 29.938 and 30.156 s. With detector readers they were 30.156 and 30.157 s.

| Process in repeat | Recording-only CPU % / peak MiB | Recording plus detectors CPU % / peak MiB |
| --- | ---: | ---: |
| MediaMTX | 2.32 / 38.33 | 3.80 / 39.00 |
| Camera 1 publisher | 29.45 / 51.72 | 22.94 / 53.79 |
| Camera 2 publisher | 27.73 / 50.94 | 22.45 / 54.57 |
| Camera 1 recorder | 0.36 / 25.02 | 0.73 / 25.64 |
| Camera 2 recorder | 0.42 / 24.94 | 0.49 / 25.63 |
| Camera 1 detector | — | 6.35 / 42.68 |
| Camera 2 detector | — | 5.86 / 45.50 |
| Python fixture | 11.98 / 45.91 | 18.72 / 48.61 |
| Aggregate | 72.27 / 235.60 | 81.35 / 330.21 |

All six tests passed on the expanded repeat in 168.341 s. The 12 s slow test again admitted 60 frames, delivered ten and replaced 49. Host age was 0 / 102 / 187 ms, and source-marker age was 109 / 203 / 297 ms. First valid output after the decoder-only kill took 1.266 s. First output from the new publisher generation took 1.516 s from launch. The peer remained connected, retry behavior stayed camera-local, and the explicit reader, publisher and recorder cleanup checks passed.

**Focused regression and cleanup.** The default detector suite passed five tests in 0.331 s with the opt-in live test skipped. Focused Windows runs with `py -B -m unittest discover -s tests -p <pattern> -v` passed all 13 live-index tests (`test_live_recording_index.py`, 8.586 s), all 14 historical HTTP tests (`test_recording_http.py`, 9.140 s, with Chrome enabled), and all seven live HLS HTTP tests (`test_live_hls_http.py`, 2.810 s). The cleanup check found zero remaining detector experiment processes and zero detector fixture directories.

**Full Windows regression.** `py -B -m unittest discover -s tests -v` passed 260 of 282 in 309.435 s with 22 declared platform or opt-in skips. The suite covered recording, indexing, catalog, retrieval, packet seek, playback, authorization and retention. Chrome 159.0.8154.113 and Node 24.22.0 were used for historical browser playback. Syntax and tracked and new-file whitespace checks passed.

| Gate | Evidence |
| --- | --- |
| DI-1 | **PASS.** Traceable NET-2 scope, independent decoder path, and explicit frame and clock contract. |
| DI-2 | **PASS.** Both 1080p20 sources delivered 4.8–5.1 valid fps across all measured 10 s windows in both trials. |
| DI-3 | **PASS.** Verified dimensions, gray8 sizes and distinct, advancing source markers in generated and live media. |
| DI-4 | **PASS.** Both slots retain at most one pending immutable frame. Ownership and single retrieval held across 999 unread replacements in the slot test. |
| DI-5 | **PASS.** Slow consumption preserved 5 fps admission and offered current frames with bounded age. |
| DI-6 | **PASS.** Rejected malformed and partial bytes, duplicate sequences, stale, foreign and prior-generation evidence. Actual VFR identifiers advanced without output replay. |
| DI-7 | **PASS.** Isolated a decoder-only kill from both recorders. Source interruption cleared stale input, and a new generation recovered while the peer continued. |
| DI-8 | **PASS.** Both recorders published and indexed during sampling. Strict decode and authorized retrieval passed. |
| DI-9 | **PASS.** Verified bounded slots, workers, retry and cleanup, plus comparable Windows measurements at aggregate and individual process levels. |
| DI-10 | **PASS.** The full Windows regression passed with declared skips. Tier-1 synthetic motion scoring is the next bounded increment. |

**Overall verdict: PASS for Windows synthetic feasibility.** Supports NET-2 with the tested fixture. Formal VT-2, physical-camera verification and Raspberry Pi resource testing remain open. RM-7 remains **PARTIAL PASS**. Production capture UTC stays unknown.

### P2 Phase 2E Increment 2 packet-level timing feasibility

**Scope and traceability.** The [November 4 blueprint](_ELEC490_Group1_ProjectBlueprint.pdf), §4.1 and appendix Tables 1, 3 and 4, sets the published requirements for local processing and storage (SYS-1 / SYS-2 / VT-8), concurrent ingestion (SYS-3 / VT-1), 1080p at 20 ± 2 fps with ≤1% sustained packet loss and recovery within 30 s (NET-1 / NET-3 / VT-2), 2 ± 1 minute clips with pre-roll (CLP-1 / VT-5), seven-day retention within ±1 day (STO-1 / VT-6), dashboard playback (SYS-5 / VT-9) and authentication (SEC-2 / VT-8). The blueprint has no capture-UTC accuracy threshold. PT-1 through PT-10 are engineering feasibility criteria. The fixture uses generated media and loopback RTSP/TCP. Formal verification, physical camera characterization and Raspberry Pi capacity remain open.

**Runtime and observation points.** Windows 11 build 26300 on AMD Ryzen 5 7520U, Python 3.12.2, SQLite 3.43.1 and MediaMTX 1.23.0. FFmpeg and FFprobe both reported `9.1-full_build-www.gyan.dev` built with GCC 16.2.0 (Rev6, MSYS2 project).

| Interface | Observed evidence and limitations |
| --- | --- |
| Publisher and decoded marker | Host UTC and monotonic midpoint sampled before painting the frame marker and submitting raw YUV420p to x264. The marker identifies the source generation and frame. Physical sensor exposure and camera clock accuracy are outside this fixture. |
| FFmpeg `-dump -hex` | Input packet payload plus input stream index, size and display-rounded PTS/DTS. The observer clocks receipt of the last complete hex line in the stderr reader. This time includes buffering and diagnostic transport and scheduling. Socket receipt, RTP arrival and the actual instant of packet demux are unobserved. |
| FFmpeg `-debug_ts` | Demux, timestamp-fixup and mux-path lines include integer timestamps and sizes in the tested stream-copy trace. Trace lines carry no independently verifiable payload identity. In a combined diagnostic probe, messages from separate processing threads interleaved with a hex dump. Similar time, size, number or order cannot link events. |
| FFmpeg `-stats_mux_pre` | The segment stream-copy runs emitted no statistics file. A four-frame libx264 encoding control produced four rows with file and stream index, counter, time base, PTS, DTS and size using the same format. Those rows describe the encoding control and carry no verified packet payload identity. |
| FFprobe and finalized MP4 | FFprobe gives packet extents, integer PTS/DTS, stream time base and AVC NAL-length size. `-show_data_hash` hashes raw packet representations. The test instead reads bounded MP4 packet extents and normalizes VCL data before hashing. Presentation ordering and decoded marker identity use the independent Increment 1 check. |
| Recorder publication and progress | The selected file was inspected after atomic publication. The existing callback supplies its host UTC stamp and a nearby paired clock observation. Neither is the exact final packet event. The observer never creates a `PresentationMatch`. Complete progress blocks remain useful for pacing and terminal evidence at their own observation point. |

**Independent association.** Match unique ordered VCL slice fingerprints within the same canonical camera, recorder session, source generation and video stream, then join finalized PTS to the independently decoded marker. Parse Annex B start codes and MP4 AVC length prefixes explicitly. Parameter sets, AUD, SEI and selected other non-VCL units can differ across container and RTSP depacketization, so they are excluded. Length-prefix the retained VCL data for hashing and normalize terminal zero padding across representations. Unsupported NAL types and malformed extents fail closed. This tests access-unit content, with no proof of original RTP packet identity or arbitrary H.264 packetization. Equal PTS, DTS, sizes, counts or packet order do not make a join. Exact MP4 presentation positions use integer ticks times a rational time base. Rounded demux display timestamps do not drive the join. A repeated slice fingerprint can describe multiple frames, even when the decoded markers differ. Reject ambiguity, absent records or markers, invalid observations and cross-session or cross-camera evidence. When a recorder remains active, reported uniqueness is scoped to the observed prefix. Subsequent loss or duplicates can invalidate that result.

**Generated matrix.** Run `py -B -m unittest discover -s tests -p test_packet_timing.py -v`. Each matrix source is 192 × 96 at nominal 20 fps with one-second GOPs and 60 submitted marked frames. Two B-frames are enabled where specified. VFR drops one in every five frames, giving 50/100 ms PTS gaps. Profile E adds a three-second input origin. Each profile also exercises F, three stream-copy MP4 segments with a one-second fixture target and local timestamp reset. The deterministic comparison uses source MP4 packet extents independently read through FFprobe. When the diagnostic trace was intact, its complete fingerprint multiset agreed with the source file. Malformed traces were invalidated as sessions.

| Profile | Matched / recorded | Rejected as ambiguous | First local PTS of segments (ms) |
| --- | ---: | ---: | --- |
| A, CFR, zero B-frames | 26 / 60 | 34 | 0, 0, 0 |
| B, CFR, two B-frames | 39 / 60 | 21 | 100, 0, 0 |
| C, VFR, zero B-frames | 44 / 48 | 4 | 0, 0, 0 |
| D, VFR, two B-frames | 48 / 48 | 0 | 150, 0, 0 |
| E, nonzero input origin, CFR | 26 / 60 | 34 | 0, 0, 0 |

Decode-order PTS reversed only in profiles B and D. The source-to-final cadence check agreed within the experiment's exact rational comparison after local offsets were accounted for. The three-second source origin is visible in the source file and is rebased in the segment copy. Deterministic tests also reverse observation-list order to show identity does not depend on delivery order, exercise invalid and missing evidence, reject stale or foreign sessions and marker generations, force queue and byte limits, and inject wall-clock steps in both directions without changing the host clock.

**Observation limits.** The test-only recorder launch routes diagnostics to a dedicated stderr drain and keeps the production progress parser and segment options. The drain never waits for space in the parser queue. It discards the stream once evidence is invalidated, including on malformed diagnostics, and consumes the pipe through process exit. Limits per session are 4,096 observations, 32 MiB and 400,000 accepted diagnostic lines, a 4,096-line queue, 256 bytes per line and 128 KiB per packet. The byte and line counters continue counting discarded data. A corrupt or over-budget scope loses all accepted associations. Finalized-file analysis is synchronous outside the workers, one segment at a time, with an 8 MiB file cap, 1,024 packets accepted and one overflow sentinel, and bounded subprocess times. The live waits share a 150 s fixture deadline before bounded cleanup. The FFmpeg diagnostic pipe itself can incur I/O backpressure under load. The fixture-specific overhead and limits are evidence for keeping that observer out of production.

**Paired resource observation.** Using the same 80-frame, low-detail 1080p20 source and paced segment stream copy, the baseline and instrumented control each returned four MP4s. Wall durations were 3.515 and 3.579 s. Optional local psutil sampling at about 50 ms intervals (57 samples per run) observed 46.875 and 343.750 ms of cumulative child CPU at the last samples, and peak sampled working sets of 23,883,776 and 24,133,632 bytes. Python process CPU was 0 and 390.625 ms. Zero denotes no reported increment at the available resolution. The observer parsed 149,066 diagnostic bytes and retained 80 records. Parser elapsed time was 22.867 ms, excluding pipe and queue work. These are one paired observation under concurrent regression load, with low-detail input and no final CPU or peak RSS guarantee. They give no target-device resource limit.

**Opt-in RTSP.** Set `LAVN_RUN_PACKET_TIMING=1` and run `py -B -m unittest discover -s tests -p test_packet_timing.py -v`. The 99.765 s live trial used the Increment 1 publishers, including the reordered 192 × 96 VFR source, the 1080p20 CFR peer and the 192 × 96 10 fps CFR reconnect (G). The fixture retained the production 30 s video stream-copy segment target and reset behavior. Both recorders each published and indexed two segments before terminal progress. Publication intervals between the first two were 29.984 and 30.000 s for the reordered and 1080p recorders, respectively. The first 1080p manifest span again exceeded the measured packet span by 800 ms. Both the session-relative catalog hit and historical HTTP range request succeeded. The endpoint returned 401 before sign-in and 206 on authorized playback. A brief exclusive SQLite transaction succeeded while capture continued.

| Live segment | Frames inspected | Accepted input-dump joins | Rejected | Source frame to diagnostic receipt min / median / max (ms) | Diagnostic receipt to post-rename observation min / median / max (ms) |
| --- | ---: | ---: | --- | --- | --- |
| Reordered VFR, 0 | 500 | 0 | 500 invalid observer | — | — |
| Reordered VFR, 1 | 480 | 0 | 480 invalid observer | — | — |
| 1080p20 CFR, 0 | 600 | 43 | 557 ambiguous | 47 / 93 / 1,453 | 1,297 / 13,718 / 28,937 |
| 1080p20 CFR, 1 | 600 | 45 | 555 ambiguous | 47 / 78 / 172 | 515 / 12,281 / 30,312 |
| Reconnected 10 fps CFR, 0 and graceful tail | 314 | 0 | 314 induced byte limit | — | — |
| 1080p20 CFR, graceful tail | 156 | 9 | 147 ambiguous | 78 / 94 / 188 | 765 / 4,875 / 7,875 |

Residuals above are monotonic elapsed times for the accepted matches, with UTC-versus-monotonic continuity checked for each. The first two 1080p segments had 88 matches unique within the observed prefixes. Inspection after graceful exit found nine matches in the tail. Finalized PTS minus the displayed demux PTS was −50 ms, −30,850 ms and −90,850 ms respectively for the three measured segments. Those differences describe rebasing, including the startup origin and later resets. The largest source-to-diagnostic and publication intervals include startup and segment buffering in this fixture. Physical capture uncertainty remains unknown.

The reordered session had an unreadable diagnostic record. A five-second control reproduced a FFmpeg unset-timestamp warning interleaved inside the second packet's hex line. CFR diagnostics were intact in the final live run, while an earlier run also lost a CFR diagnostic record. The diagnostic stream is therefore suitable only for conditional fixture evidence. The recorder and its source were terminated together for the abrupt variant, which yielded no terminal record. The peer continued publishing in its original session. A new recorder session and source marker generation began at sequence zero. The reconnect observer had an injected 64-byte diagnostic cap. Its recorder continued streaming and published and indexed a finalized segment plus a graceful tail. Capture UTC and its uncertainty stayed unknown throughout.

The 1080p recorder emitted 3,561,193 diagnostic bytes in 54,797 lines, retained 1,974 observations, reached a peak queue of 61 lines and used 606.019 ms of parser elapsed time. Active checks sampled 2,875.000 and 2,953.125 ms cumulative recorder CPU and working sets of 24,485,888 and 24,502,272 bytes. The malformed and overflow scopes drained 296,439 and 108,609 bytes respectively, with no retained evidence and parser times of 0.713 and 0.014 ms. All observed recorder children and observer threads stopped within cleanup bounds. Additional MP4 analysis ran on the test thread after publication and outside SQLite transactions.

**Decision.** Close Windows-only timestamp feasibility here. The tested stream-copy runtime supplies conditional demux-to-finalized access-unit evidence. It cannot provide a defensible same-packet chain spanning socket receipt, pre-mux processing and publication, or associate a progress block with a presentation endpoint. A future capture-time requirement would need a stable packet identifier and clocks at the actual receive and mux observation points, plus a separately verified source-time mapping. Only pursue that design after authorized physical-camera characterization and Raspberry Pi resource testing. A synchronized optical reference would help measure exposure-to-encoder delay, and RTCP sender-clock mapping would require verification before use. Keep capture UTC unknown and prioritize P3 detector-input feasibility next.

**Regression evidence.** `py -B -m unittest discover -s tests -p test_recording_metadata.py -v` passed 32 tests in 27.201 s. With `LAVN_RUN_CAPTURE_TIMING=1`, `py -B -m unittest discover -s tests -p test_capture_timing.py -v` passed five in 99.090 s and passed all five again in 99.707 s with the final shared fixture hook. The packet-timing default command ran five deterministic and two generated-media tests successfully in 11.935 s, with the live test skipped. The opt-in command passed all eight in 113.563 s. `py -B -m unittest discover -s tests -v` passed 255 of 276 in 303.999 s with 21 declared opt-in or platform skips. The existing recording, packet seek and decoder, historical playback, authorization and retention regressions ran. Tracked and new-file whitespace checks passed. The final cleanup check found zero matching experiment processes and zero disposable fixture directories.

The early full run found two diagnostic parse failures in generated profiles B and D in 319.929 s. These came from requiring uninterrupted logging for the generated matrix. The final matrix verifies against independently read source packets and checks the diagnostic multiset whenever available. Invalidated traces still supply no timing evidence. Early live attempts also stopped on corrupt B-frame or CFR diagnostics. The final fault checks ran through invalidation and verified that publication and indexing continued.

| Gate | Verdict |
| --- | --- |
| PT-1 | **PASS.** Tested dump, debug timestamp, mux statistics and finalized-file probe interfaces at their actual observation points. |
| PT-2 | **PASS.** Verified conditional input-dump associations for 1080p CFR and the independent generated-file joins. Classified unavailable pre-mux, live reordered and ambiguous evidence. |
| PT-3 | **PASS.** Exercised exact presentation coordinates, decode reordering, CFR/VFR, nonzero origin and segment timestamp reset. |
| PT-4 | **PASS.** Rejected repeated fingerprints, missing and malformed evidence, mixed diagnostic fragments and invalid timing observations. |
| PT-5 | **PASS.** Scoped camera, session and generation evidence. Verified a fresh sequence-zero session after interruption. |
| PT-6 | **PASS.** Identified each observed clock point, injected wall-clock steps and kept capture-time uncertainty unknown. |
| PT-7 | **PASS.** Tested bounded records, byte and queue overflow, malformed diagnostic isolation, thread drain and recorder cleanup. |
| PT-8 | **PASS.** Both recorders published and indexed during active capture. The peer continued across interruption and reconnect. |
| PT-9 | **PASS.** Capture UTC stayed unknown. Session-relative retrieval and authorization passed in loopback. The full Windows regression passed with declared skips. |
| PT-10 | **PASS.** Established a stopping point, prerequisites for further clock work and the next safe P3 increment. |

**Overall verdict: PASS for Windows synthetic feasibility.** The end-to-end packet timing chain and physical capture UTC remain unsupported. RM-7 remains **PARTIAL PASS**. Production clock and retention-age policy, capacity headroom, formal STO-1 / VT-6 and applicable security verification remain open.

### P2 Phase 2E Increment 1 capture-UTC feasibility

**Requirements.** The tracked November 4 blueprint, §3.2, §4.1 and appendix Tables 1, 3 and 4, defines local storage and processing (SYS-1 / SYS-2), concurrent wireless camera ingestion (SYS-3 / VT-1), primary media delivery at 1080p, 18–22 fps and ≤1% sustained loss and recovery within 30 s (NET-1 / NET-3 / VT-2), playable and retrievable 2 ± 1 minute event clips with pre-roll (CLP-1 / VT-5), 7 ± 1 days of retention (STO-1 / VT-6), and both live views within 5 s and stored footage access (SYS-5 / VT-9). The blueprint specifies no capture-UTC accuracy or calendar-query requirement. CT-1 through CT-10 are feasibility gates. A same-host TCP loopback run contributes engineering evidence and does not perform the wireless, target-hardware or formal V&V procedures.

**Implemented evidence contracts.**

| Contract | Evidence and limits |
| --- | --- |
| `ClockObservation`, `ProgressSample`, `ClockPolicy` | Pair host UTC and monotonic microseconds at observation. Parse a scoped, complete progress block with its frame count, optional output media time and terminal flag. The policy checks minimum observation span and media, UTC and pacing tolerances. The production watchdog only retains the latest advancing frame count and its monotonic time. Recorder output requests progress every 0.5 s, with recording diagnostics merged into the same pipe. |
| `PublishedSegment`, `PresentationMatch`, `TerminalEvidence` | The estimator needs a canonical manifest row and independently probed duration after publication, the presentation endpoint of the same output packet evidenced by a nonterminal progress block, and, for reconciliation, the actual final published segment and its connected terminal block. The caller must prove packet identity. The model checks numerical agreement and session identity, so a copied `out_time_us` can slip through if a caller asserts it as an independent match. The feasibility harness never constructs such a match. |
| `estimate_finalized_segment()` | Checks a paced window spanning the segment, allows a provisional server interval with an independently supplied match, and can reconcile it against consistent terminal evidence. A later sampling gap or clock discontinuity can leave an earlier supported interval provisional. Where terminal evidence directly contradicts the connected interval, UTC becomes unknown. |
| `estimate_session()`, `estimate_legacy_segment()` | The closed-session estimate anchors to the first usable output report after manifest, duration, terminal and clock checks. Its server clock can include steady buffering. The optional legacy estimate uses session creation plus validated relative offsets and has unmeasured startup delay. An unavailable checked estimate never falls back to the legacy path automatically. |
| `RecordingTime`, SQLite and playback | Server-estimated, legacy-estimated and unknown are existing confidence values. Provisional and reconciled are provenance for server estimates. A source reference, a host clock observation and a file publication stamp are distinct events. Capture uncertainty stays null even after reconciliation. The live index stores canonical identity, path, structure and snapshot, media duration, independently supported manifest offsets, and publication UTC after rename. Capture fields remain unset with unknown confidence. Raw progress blocks, clock observations and frame matches are absent from SQLite. Session-relative retrieval uses supported media offsets. |

**Fixture and association.** The harness reuses the two-camera MediaMTX loopback setup and the existing pre-encode pixel-marker approach. It gives each publisher generation a distinct eight-bit tag and each frame a 16-bit serial. Each bit uses complementary luminance cells. The Python publisher samples UTC in microseconds inside a pair of monotonic reads, takes the monotonic midpoint, paints the marker and writes the raw YUV420p frame to the encoder. FFmpeg encodes H.264 with x264 ultrafast, two threads and a fixed one-second GOP. The source and receiver share a host clock. Marker identity is exact when it passes the cell and source-ledger checks. The 20 fps source schedule has 50 ms spacing and host clock observations have microsecond representation with OS scheduling and sampling uncertainty. The marked instant is synthetic frame creation before the stdin write and encoding. Encoder buffering, pipe backpressure, local TCP transit, buffering within FFmpeg, and finalization contribute to elapsed time. Physical sensor timing is outside this measurement.

The offline companion keeps a three-second PTS origin, two B-frames and drops frame 2 in every group of five, yielding 50 and 100 ms presentation spacing. The live run uses a 192 × 96 source with that profile and a 650 ms delivery pause after 12 s. Its peer uses 1920 × 1080 at 20 fps with zero B-frames and zerolatency. The reconnect source starts a fresh 192 × 96, 10 fps, zero B-frame epoch. The recorder keeps its 30 s target, stream-copy and reset-per-segment timestamps. The low-detail fixture exercises frame size and rate. Encoder and playback load depend on scene complexity.

After atomic publication the inspector converts FFprobe integer ticks and video time bases using rational arithmetic. DTS must increase in packet order. It sorts unique PTS into presentation order and pairs them exactly with FFmpeg's `showinfo` PTS and decoded marker pixels. Matched frames must belong to the camera's expected publisher generation and advance uniquely. The inspector separately checks cadence within 1 ms of the first matched frame's origin and reports deviations. A cadence difference does not erase the matched marker identity, but makes a constant-offset timeline mapping unsupported. Packet duration is measured from the earliest PTS to the maximum PTS plus packet duration, with an independent recorder probe and a separate CSV interval. A three-second source origin can disappear at RTSP or segment rebasing. For reordered streams, the CSV boundary, earliest PTS and terminal output time can use different origins. An old camera session or source generation cannot anchor a reconnect. DTS, PTS and origin resets require separate checks.

**Failure policy.** Match the content using marker and packet evidence. Leave the sampled progress-to-packet join unsupported for both CFR and reordered video. A nearby PTS, a frame count, time since publication, or a complete terminal block supplies no packet identity. The estimator rejects progress rewinds within its window. The strict manifest parser rejects overlap or rewind, while row-by-row recovery preserves independently supported overlaps and withholds the suffix after a decreasing start. The progress pace residual is output-time advance minus monotonic receipt-time advance. It diagnoses pacing, batching or buffering with no direct source-to-progress latency claim. Publication delay is measured for matched source frames using the post-rename stamp and the callback's monotonic observation. Minima, medians and maxima describe the specific sample. They establish no bound on capture uncertainty. Injected forward and backward clock steps and invalid or incomplete blocks exercise rejection without changing host clocks.

**Windows measurements.** Windows 11 build 26300, Ryzen 5 7520U, Python 3.12.2, SQLite 3.43.1, FFmpeg and FFprobe 9.1 full build, MediaMTX 1.23.0. Run `py -B -m unittest discover -s tests -p test_capture_timing.py -v` for three deterministic tests and one generated MP4 test. Set `LAVN_RUN_CAPTURE_TIMING=1` for the separate two-camera RTSP trial. Its per-segment and per-session observations are emitted as JSON in the test output. The offline test matched all 48 recorded frames, preserved the 3 s origin and measured zero relative cadence residual. The existing estimator was exercised with the fixture's 1 s minimum observation span, 1 s maximum active gap, and tolerances of 10 ms for media, 50 ms for UTC-versus-monotonic drift and 250 ms for pacing. These are feasibility checks.

| Active segment | Matched frames | Source-to-publication UTC min / median / max (ms) | Source-to-callback monotonic min / median / max (ms) |
| --- | ---: | ---: | ---: |
| Reordered variable spacing, 0 | 500 | 874.467 / 16,473.018 / 32,726.338 | 875 / 16,476.5 / 32,734 |
| Reordered variable spacing, 1 | 480 | 880.787 / 15,858.132 / 30,838.398 | 891 / 15,867.5 / 30,844 |
| 1080p20 CFR, 0 | 600 | 238.948 / 15,201.288 / 30,177.396 | 234 / 15,195.5 / 30,172 |
| 1080p20 CFR, 1 | 600 | 238.050 / 15,207.424 / 30,176.518 | 234 / 15,203 / 30,172 |
| Reconnected 10 fps CFR, 0 | 300 | 460.327 / 15,417.987 / 30,357.058 | 453 / 15,406 / 30,343 |
| Reconnected 10 fps CFR, graceful tail | 10 | 271.741 / 716.589 / 1,160.621 | 266 / 711 / 1,156 |
| 1080p20 CFR, graceful tail | 146 | 186.145 / 3,823.672 / 7,433.129 | 188 / 3,836.5 / 7,438 |

The first four samples were evaluated while both original sessions were still recording. The first reordered segment's presentation-minus-source cadence residual was −100 / −100 / +0.011 ms across 500 frames. Its source-generation spacing was 15 / 47 / 703 ms across 499 intervals with the injected pause, then 16 / 47 / 125 ms across 479 intervals in the next segment. The second segment had zero relative cadence residual but began at local DTS −100 ms. Manifest spans were 31.150 and 30.000 s. Recorder-probed durations were 31.000 and 29.950 s, both beyond the existing 10 ms index agreement tolerance. B-frames and variable spacing were combined in one live profile, so the experiment does not isolate their individual effects.

Both CFR segments had zero relative cadence residual and a 30.000 s packet span (600 packets at 20 fps). The first started at local PTS/DTS 800 ms and covered CSV offsets 0–30.800 s. Its startup offsets were unsupported. The second started at local PTS/DTS zero and covered CSV offsets 30.800–60.800 s with duration agreement. The difference between manifest and first matched source offsets changed across the boundary. One constant session offset would therefore be wrong even though each segment individually preserved cadence.

| Recorder session | First usable progress after reader setup (s) | Interval count | Progress pace residual min / median / max (ms) | UTC minus monotonic advance min / median / max (ms) |
| --- | ---: | ---: | ---: | ---: |
| Reordered variable spacing | 2.360 | 122 | −365 / −15 / 100 | −8.243 / −1.224 / 14.593 |
| 1080p20 CFR | 2.828 | 186 | −31 / −15 / 50 | −7.584 / −1.024 / 15.312 |
| Reconnected 10 fps CFR | 4.265 | 54 | −16 / −15 / 85 | −5.024 / −1.506 / 14.203 |

**Recovery and terminal evidence.** The abrupt variant killed the first recorder and its source to reproduce a missing terminal report. Publisher EOF alone may let FFmpeg produce `progress=end`. The other camera published a later segment in the same session, and the restarted recorder published sequence zero with a new session and source marker generation. On graceful quit, the 10 fps reconnect and 1080p peer ended at 31.800 and 98.100 s. Both terminal progress times equaled their CSV endpoints. Both closed-session estimates still returned unknown because startup CSV spans disagreed with probed durations. The live evaluator also withheld UTC on both shutdown tails because no independent progress match was available. The existing metadata suite separately exercised valid terminal reconciliation and preservation of prior provisional evidence after a gap. The loopback catalog returned the correct session-relative hit once media offsets were supported. The HTTP media path returned 401 without a session and 206 with an approved session and byte range. A brief exclusive SQLite transaction succeeded during capture.

**Observation cost.** The live trial matched 2,636 frames in 98.890 s, with a full focused run time of 99.814 s. It retained 1,294, 1,980 and 337 source references across the three generations against a cap of 4,096 each. It retained 123, 187 and 55 reports against a cap of 256 per recorder session. The deterministic 300-block test confirmed eviction and rejection of incomplete blocks. Block parse and clock capture took 11.979, 17.654 and 4.944 ms cumulatively by session. Segment inspection accepts at most 1,024 packets and cropped frames, with one extra item allowed to detect overflow and timeouts on both subprocesses. Active-segment probe and crop-decode wall time was 205–209 ms for the small segments and 902–1,073 ms for the 1080p segments. An earlier run without the concurrent regression measured 162–170 ms and 758–760 ms respectively before reaching the startup-duration check. These durations include process startup, decode and analysis. Pi throughput and process-level resource deltas were outside the trial.

**Integration decision.** Keep a bounded, camera- and session-scoped collector off the recorder publication and SQLite paths. The installed FFmpeg RTSP help exposes transport and buffering settings. Progress and finalized packet fields used here carry no RTCP sender-report mapping. A future disposable experiment can correlate `-stats_mux_pre` or a demux/mux hook with exact packet identity and per-packet receive observations. Validate reordered presentation, resets, terminal gaps and delayed evidence before any index write. RTCP sender reports can map a sender's RTP clock to its wall clock when the sender emits credible reports. RTP alone has no UTC epoch, and sender UTC still requires camera clock and sensor-to-encoder characterization. Host receipt timestamps remain server observations. Use an instrumented existing subscription or a local trace with authorized camera inputs and a synchronized optical reference on the target device. Measure CPU, memory, and recording deadlines on Raspberry Pi before enabling any collector. Revalidate file identity and timing provenance at a future short update transaction. The current `update_recording_timing()` API preserves stored identity and publication evidence but does not establish evidentiary provenance or revalidate the file snapshot. Production retention and its age basis require separate approval.

**Regression.** `py -B -m unittest discover -s tests -p test_recording_metadata.py -v` passed 32 tests in 27.092 s, including five generated-media tests. The new focused run passed three deterministic tests, one generated-media test and one opt-in RTSP test. `py -B -m unittest discover -s tests -v` passed 248 of 268 in 273.502 s with 20 declared skips, including the separately run CT loopback test. Historical browser playback and seek ran with Chrome 159.0.8154.113 and Node 24.22.0. Tracked and new-file whitespace checks passed. Physical cameras, private recordings and deployment archives were outside all runs.

| Gate | Feasibility verdict |
| --- | --- |
| CT-1 | **PASS.** Timing contracts, available evidence, missing production inputs and blueprint traceability audited. |
| CT-2 | **PASS.** Pre-encode references independently recovered in generated MP4 and RTSP recordings. |
| CT-3 | **PASS.** Exact packet PTS and marked frame correspondence verified. Progress-to-packet correspondence classified as unsupported in all three sessions. |
| CT-4 | **PASS.** Packet decode and presentation order, nonzero origins, cadence drift and disagreeing manifest durations were measured separately. |
| CT-5 | **PASS.** Two finalized recordings evaluated and indexed per camera before either original session terminated. |
| CT-6 | **PASS.** Clock-step and progress-loss behavior exercised. The abrupt trial supplied no terminal block, and a new session could not borrow evidence from the old one. Graceful terminal agreement alone left UTC unknown. |
| CT-7 | **PASS.** Counts and elapsed-time residuals measured in both clock domains with unknown capture uncertainty. |
| CT-8 | **PASS.** Fixed observation and inspection limits checked, observer costs sampled and exclusive SQLite access demonstrated. |
| CT-9 | **PASS.** Synthetic live recording, indexing, session retrieval and protected HTTP range playback passed. The complete Windows regression passed with its declared skips. |
| CT-10 | **PASS.** Proposed an independent packet observation and physical-camera validation before enabling production timing. |

**Overall verdict: PASS for Windows synthetic feasibility.** Capture UTC and a finite capture-time uncertainty remain unsupported for these sessions. The production live index retains unknown timing. Physical-camera calibration, Raspberry Pi performance, production clock and retention-age policies, and formal V&V remain open.

### P2 Phase 2D Increment 3 experimental automated retention

**Execution and bounds.** The host must supply an explicit test publication-age policy, opt in through `MaintenanceLimits(enabled=True)`, and authorize the archive. Each deletion or recovery additionally checks authorization for the exact segment. A nonblocking Windows named mutex keyed by the pinned archive identity serializes cooperating processes, and an in-process lock rejects re-entrant or concurrent callers. The same lease covers direct cycles and the entire periodic worker lifetime. The periodic loop has an explicit cycle cap and an interruptible interval. Cancellation stops admission between pieces of work and lets a started native operation settle through the existing state machine. An unavailable lease returns a typed outcome. The host provisions the disposable archive and camera-local `.retention` directories. The recorder and HTTP entry points have no activation path.

**Selection and age.** The full inventory still withholds candidates when it cannot establish complete staging/archive evidence. A full scan for each attempt would repeatedly enumerate active staging and prevent routine cleanup. The scheduler queries only valid indexed finalized rows at or before the inclusive publication cutoff and revalidates the selected file per operation. Each camera gets at most one bounded page and one operation per visit. The hard configuration caps are 128 returned rows per camera, two operations and 512 MiB of charged logical media per cycle, with at most 256 MiB in one native operation. The charge is the selected file's logical size. Digest and revalidation passes can read that file more than once. The SQLite catalog applies its existing 150 ms query deadline and a 50 ms busy timeout. SQLite can inspect more records internally for the publication sort, so large archives may defer discovery on deadline. There is no schema change. The selector orders by publication UTC, canonical session ID and numeric sequence. It advances a per-camera cursor and wraps at the end, so a held reader or unsupported entry can be revisited without blocking later recordings. The first camera rotates between cycles, including when only one operation fits. The planner's snapshot and age rules are shared with selection and checked again by the deletion component. Staging, future, unknown, conflicting and younger publication evidence remain protected. A backward UTC reference blocks a running coordinator until its reference catches up. A durable intent independently checks its original reference and policy on restart. The in-memory clock high-water mark applies for the coordinator's lifetime.

**Journal and retries.** Before selecting new work for a camera, the coordinator opens its existing journal read-only relative to the pinned native directories, verifies its archive and camera identity, and recovers a pending intent first. A completed receipt contributes zero reclaimed bytes. Recovery checks exact row and file evidence, including the content digest, before any disposition. Reader/reservation, SQLite and file-sharing contention surface separately when classified by deletion. Busy and unavailable outcomes use per-camera capped exponential backoff. Stale or newly ineligible fresh candidates are revisited through selection. Ambiguous, unsafe, unsupported, denied, or invalidated recovery states latch for the affected camera until the operator resolves the problem and recreates the coordinator. The peer can continue. One cursor, retry deadline and blocked state per camera bound memory. Quarantine remains at one operation and one journal per camera. Selected, moved, parked and logically removed bytes are separate from sampled volume availability.

**Capacity behavior.** The normal guard keeps its strict half-allocation and shared free-space floor. The camera budgets count stage, final, manifests and parked data. SQLite has its own 96 MiB metadata allowance and shared-volume write check. Periodic age cleanup runs proactively while under budget and does not use pressure to relax eligibility. The small loopback pressure experiment uses 160 × 96, 10 fps H.264, 200 kb/s encoder settings, two-second segments, a one-second capacity polling interval, and a 20,000 B opening margin. The optional fixture restart requires two fresh checks 250 ms apart, each leaving 108,000 B in the camera's share and the recorder's free-space floor plus the SQLite allowance and 2 MiB on the volume. That camera starts a new session through normal supervision. The other camera keeps its session. Shared-floor, FFmpeg disk-full, filesystem-full and quota pauses continue to require operator action. The 108,000 B fixture threshold is informed by the prior 99,604 B maximum observed overshoot. It does not bound media growth or delivery. Retention cannot promise continuous recording at the 30,000 B drill budget, and this increment does not introduce an earlier recording stop threshold.

**Native gate and scope.** The mandatory pre-change command `py -B -m unittest discover -s tests -p test_recording_deletion.py -v` passed 19 of 21 in 4.824 s on the authorized Windows NTFS host. The unavailable symlink privilege and separately enabled browser fixture accounted for the skips. The reported WinError 6 did not reproduce. No fallback changed native rename or disposition. The smoke tests use temporary archives and synthetic media. Physical cameras, private archives, and production configuration are outside this experiment.

**Focused Windows regression.** Each used `py -B -m unittest discover -s tests -p <file> -v`. `test_retention_maintenance.py` passed 9 of 11 in 3.636 s, `test_recording_deletion.py` passed 19 of 21 in 2.678 s, `test_recording.py` passed 18 of 18 in 3.172 s, `test_ingest_cameras.py` passed 17 of 17 in 1.048 s, and `test_retention_planning.py` passed 13 of 15 in 78.472 s. The six focused skips were opt-in trials or unavailable Windows symlink creation. Git diff, new-file whitespace and Python syntax checks passed.

**Full Windows regression.** `py -B -m unittest discover -s tests -v` passed 244 of 263 in 285.715 s with 19 declared skips. The Windows 11 host used a Ryzen 5 7520U, Python 3.12.2, SQLite 3.43.1, FFmpeg/FFprobe 9.1, and MediaMTX 1.23.0. The read-only inventory scan observed 40,320 files and rows in 12.093 s after setup. The existing 200 kb/s loopback budget drill measured 107,457 B per camera against 30,000 B and 124,100 B per camera against 80,000 B. Maximum overshoot was 77,457 B across four samples with latched pauses and one launch per camera. The prior 99,604 B observation remains the larger sample.

**Opt-in scheduler trials.** With `LAVN_RUN_RETENTION_MAINTENANCE=1` and `LAVN_RUN_AUTHORIZED_LIVE=1`, `py -B -m unittest discover -s tests -p test_retention_maintenance.py -v` passed all 11 tests in 31.805 s. In the dual 1080p, 20 fps synthetic H.264 and Chromium trial, both recorders continued indexing, each adding two valid recordings during the check. Authorized historical range requests returned HTTP 206 for retained files and HTTP 404 for a completed deletion. A reader deferred deletion, a deliberate exclusive SQLite transaction produced backoff, and a parked operation recovered while both streams kept rendering. No HLS retries or recorder relaunches occurred. The listener audit found no non-loopback listener. Over 4.750 s the periodic worker ran eight cycles, examined four returned rows, attempted five operations, and removed three 35,019 B recordings. The longest cycle took 0.719 s. Observed volume changes ranged from −16,384 B to +36,864 B across four sampled attempts during concurrent writes. The held reader attempt had no volume sample. Camera usage after proactive cleanup was 2,536,237 B and 2,535,975 B of 250,000,000 B each. Forty idle cycles left the process handle count at 239.

**Prior live regressions.** With their respective opt-in flags, `test_recording_deletion.py -k two_recorders` passed RD-8 in 15.438 s. It removed 18,117 logical bytes and each recorder added two indexed segments during the measured interval. `test_retention_planning.py -k inventory_during` passed RT-8 in 12.719 s. Its 42 observations over 7.688 s withheld deletion candidates during active recording and each recorder added three indexed files. `test_authorized_live_integration.py` passed both LA tests in 213.789 s. The worst both-feed startup in 14 trials was 4.724 s against the 5 s fixture threshold. Both 1080p streams presented 20.0 fps and each added 31 indexed recordings over 61.3585 s. The session invalidation, recovery, and loopback-only checks passed. These are synthetic Windows tests. The earlier LV-8 WHEP finding remains recorded in its own section.

**Constrained trial.** The share was 425,863 B, set from a generated expired recording and a retained recording plus the specified 20,000 B opening margin. The constrained worker paused at 5.172 s. Across 99 polling observations through pause and reader release, usage peaked at 513,320 B and overshot the share by 87,457 B. Peer usage peaked at 111,201 B and staged MP4 usage across both cameras peaked at 128,970 B in the same window. The held recording remained until reader release. Reclamation completed 0.078 s later and removed 370,844 logical bytes. The recorder resumed from 143,262 B of used camera space and 517,187,313,664 B of available volume space. The two confirmation samples required at most 317,863 B of camera usage and a volume floor of 1 B plus 98 MiB of headroom. SQLite occupied 16,384 B at observation. The resumed camera opened a new indexed session and the peer kept its original launch. The retained recording remained byte-identical. Shared-floor pressure and persistent insufficient headroom were exercised with simulated storage readings. The trial establishes recovery for a camera-budget pause under these inputs, while the periodic guard still permits overshoot.

| ID | Verdict | Evidence |
| --- | --- | --- |
| RM-1 | PASS | Pre-integration authorized Windows NTFS suite passed with expected skips. WinError 6 did not reproduce. |
| RM-2 | PASS | Explicit enablement and lease contention tested across processes. Cycle limits, cancellation, and interval ownership exercised. |
| RM-3 | PASS | Finalized evidence checked during ongoing recording. The full inventory still withheld candidates with active staging. |
| RM-4 | PASS | Interrupted intent recovered before a new same-camera operation. Torn or mismatched intent preserved, with peer work allowed. |
| RM-5 | PASS | Reader and SQLite contention exercised with bounded backoff and fair rotation. Stale evidence reselected. |
| RM-6 | PASS | Inclusive cutoff and simulated advancement exercised. Younger, uncertain, invalid and linked evidence preserved. |
| RM-7 | PARTIAL PASS | Proactive cleanup and camera-local pause demonstrated. Shared-floor checks were simulated. The low-budget and constrained trials still overshot their camera shares. |
| RM-8 | PASS | Fixture camera-budget recovery verified with two fresh samples, hysteresis and a new camera session. Shared-floor, disk-full and quota recovery require the operator. |
| RM-9 | PASS | Parked, moved, removed and observed volume bytes were reported separately. Receipts did not double-count reclamation. |
| RM-10 | PASS | Both synthetic recorders and SQLite continued during maintenance. Held playback, authorized ranges, HLS rendering and idle handle counts passed. |
| RM-11 | PASS | Full Windows regression passed with declared skips. Existing security and live evidence retains the original scope in the sections below. |
| RM-12 | PASS | The production recorder and HTTP entry points do not enable maintenance or the optional restart hook. |

**Overall Increment 3 verdict: PARTIAL PASS.** The disposable Windows retention and logical-budget resume experiments passed. The recorder overshot its byte allocation before pausing, and shared-volume pressure was simulated. Capacity enforcement depends on measured operating headroom. Production age-policy approval, safe destructive POSIX support, power-loss durability, and formal STO-1 / VT-6 remain separate.

### P2 Phase 2D Increment 2 recoverable recording deletion

**Execution boundary and revalidation.** Disposable fixtures call this internal component directly or through the Increment 3 coordinator. Each call requires a matching existing index and catalog, trusted authorization for the exact identity, an explicit UTC reference, and a test retention horizon. Service startup and the browser, recorder and CLI entry points do not call it. The test age check inherits the planner's inclusive publication cutoff. Production interpretation of the blueprint's seven-day target and ±1-day tolerance remains unapproved. Capture estimates cannot substitute for missing publication evidence.

The component holds the archive, finalized directory, pre-provisioned camera-local quarantine directory, index directory and database through verified NTFS handles. It verifies the candidate's full file snapshot against the live handle, the current indexed evidence against the same file, the archive and database identities, the full row fingerprint and fresh publication eligibility. It rechecks the row before persisting intent and immediately before the native move. The file must have one link and the canonical finalized name. Windows native handle and path timestamp conventions match the existing planner's creation/change handling. The intent also binds a streaming SHA-256 digest of the selected bytes to recovery, including a restart before a post-rename snapshot is available. Digest reads are limited to a single recording of at most 256 MiB, with a 1 MiB read buffer. The digest establishes continuity from intent, and metadata remains the evidence from publication and planning to the start of this operation.

**Reader and writer coordination.** An in-process gate keyed by archive identity tracks both in-flight and opened managed media handles across access instances. A reservation protects one identity while other recordings remain openable. The existing per-instance two-open limit and Windows sharing restrictions still apply. Busy deletion and reader requests release their reservations or slots. This gate does not coordinate another process or privileged host activity. Windows rejects conflicting file handles in the native operation, and unverified backends, including POSIX for this increment, fail closed.

The existing SQLite v2 table retains the canonical identity and metadata and changes only the matching `validation_state` to `missing`. The conditional write compares the complete expected row inside an immediate writer transaction. A missing row is accepted only when its full fingerprint equals the intended result. A second short writer transaction confirms the committed missing state and checks the original path before native removal. No SQLite transaction spans hashing or the quarantine rename. Catalog listing can briefly show the prior state between rename and commit. Managed opens are reserved during that interval and report unavailable media if an interruption left the old path absent. Reconciliation walks finalized paths, so it cannot rediscover the parked original.

| Durable evidence | Transition and recovery rule |
| --- | --- |
| No intent | No media move has been authorized for this operation. Revalidate a new request before writing its intent. An orphaned quarantine entry blocks progress. |
| Flushed intent | The journal binds the original row and file, destination UUID, directory identities and digest. Move only the current verified target by handle, using a relative destination and failing on collision. Recovery may resume an intact original or match a uniquely parked original. |
| Parked snapshot | Recheck the quarantined file, original absence and exact index row. Commit the transition to missing. If interrupted after the commit, a matching missing-row fingerprint is sufficient to resume. |
| Flushed indexed marker | Recheck the missing row and parked object before removal. If the object is absent on recovery and the missing row and empty original path agree, record completion. |
| Flushed completion | A repeated request returns the recorded completion with zero newly removed bytes. A subsequent operation may retire the completed receipt. |

The journal is a 4 KiB append-only file during one operation. Each camera retains one journal slot and at most one managed quarantine object. Unknown entries, two occupied names, incompatible rows, torn records or changed identities stop the operation and preserve the available media. Recovery never restores over an occupied original or removes a different file. The bounded completion receipt distinguishes the current intentional deletion from an ordinary missing row. An older row can remain missing after its receipt is retired. Fault injection and abrupt process termination establish the tested recovery behavior. Filesystem power-loss durability and administrator resistance remain unevaluated. [Microsoft handle-relative rename information](https://learn.microsoft.com/en-us/windows-hardware/drivers/ddi/ntifs/ns-ntifs-_file_rename_information).

**Capacity accounting.** A quarantine is kept under the same camera directory that the existing guard already counts. The inventory reports quarantine and journal bytes separately. The result distinguishes selected, moved, currently quarantined and newly removed logical bytes, with before and after free-volume observations when available. Moving a file leaves its logical bytes charged to the camera. Even removal does not prove that the same number of physical bytes became available. The existing pause rules and check cadence remain in effect.

An additional disposable Python harness selected 131,072 logical bytes. It observed 131,072 camera bytes before the move, 131,837 while quarantined with its journal, and 786 after confirmed removal. The recovery call reported 131,072 removed logical bytes. Available volume space increased by 131,072 bytes in that sample. The matching values are a single volume observation and do not establish a reclaim guarantee.

**Focused and interruption evidence.** On Windows with Python 3.12.2, `py -B -m unittest discover -s tests -p test_recording_deletion.py -v` passed 19 of 21 tests in 3.504 s. One skip was the separately enabled live check. Windows ordinary symlink creation was unavailable with error 1314. Junctions, hard links, root and database replacement, equal-size replacement, collisions, unavailable index evidence, and SQLite contention were exercised. The interruption cases covered before and after intent, directly after the native move, after its checkpoint, after SQLite commit, and after removal. A separately invoked Python subprocess exited abruptly immediately after the move and a new component completed recovery. A same-size edit with its modification time restored in that gap and a torn journal both preserved the quarantined data. A separate reconciliation run marked the expected row missing while the original remained parked, left the unrelated row unchanged, and allowed recovery to confirm the transition. A row change after intent also left the original in place.

The focused managed-media command `py -B -m unittest discover -s tests -p test_recording_media.py -v` passed 22 of 23 tests in 1.453 s. The remaining case was POSIX-only. The focused retention command `py -B -m unittest discover -s tests -p test_retention_planning.py -v` passed 13 of 15 tests in 76.248 s, including a 40,320-file scan in 11.734 s. The initial deletion run had two assertions that assigned the fixture's original index offsets rather than changing them. The corrected negative tests changed the offsets and verified refusal. The first live run also exposed a generic unavailable result for an exclusive catalog read lock. The corrected mapping returns the typed busy result without creating an intent or moving a file.

**Concurrent synthetic evidence.** With MediaMTX 1.23.0, FFmpeg/FFprobe 9.1, Node 24.22 and Chromium 159, set `LAVN_RUN_AUTHORIZED_LIVE=1` and `LAVN_RUN_DELETION_LIVE=1` and run `py -B -m unittest discover -s tests -p test_recording_deletion.py -v -k two_recorders`. The final test passed in 15.389 s on the Windows fixture. It selected structurally checked old MP4s before capture, observed the active planner withholding candidates, and explicitly revalidated the old target after capture began. A managed reader and an exclusive SQLite lock caused separate busy outcomes. During the 4.688 s observed deletion window both 1080p20 streams kept rendering, both recorders retained their launch counts, and each camera indexed two additional recordings. The target's 18,117 logical bytes were removed. Its historical path returned 404. The unrelated old recording and both cameras' current recordings returned valid 206 MP4 ranges. Active session directories and manifest prefixes survived, and the listed fixture sockets stayed on loopback.

| ID | Windows development criterion | Result |
| --- | --- | --- |
| RD-1 | Fresh finalized identity and eligibility | **PASS.** Changed metadata and files, missing evidence, younger publication, future and contradictory timestamps were refused. |
| RD-2 | Filesystem safety | **PASS for tested NTFS paths.** Verified no-overwrite relative rename, single-link and provenance checks, junction rejection and replacement refusal. Ordinary symlink creation was unavailable. |
| RD-3 | Managed readers | **PASS.** Tested existing readers and in-flight opens, reserved targets, unrelated readers, and lease release after errors and interruption. |
| RD-4 | Recoverable transitions | **PASS.** Restarted across the defined faults, including an actual abrupt process exit after rename. |
| RD-5 | Ambiguous recovery | **PASS.** Preserved data on collisions, changes to the original or parked media, torn evidence and incompatible rows. |
| RD-6 | Index consistency | **PASS.** Conditional transition to missing, bounded busy return, exact post-commit checks, repeated recovery and live-time refusal were verified. |
| RD-7 | Capacity accounting | **PASS.** Quarantined files and journals stayed charged. Logical removal was reported only after the file was absent. |
| RD-8 | Recording, indexing and playback isolation | **PASS for the disposable concurrent test.** Both recorder workers and both live feeds continued. Unrelated historical range delivery remained available. |
| RD-9 | Existing regressions | **PASS.** The final full Windows suite passed with the existing catalog deadlines, capacity guard and historical playback checks intact. |
| RD-10 | Explicit execution only | **PASS.** Disposable fixtures use an explicit authorized operation and test horizon. Existing service entry points do not invoke deletion. |

**Full Windows regression.** `py -B -m unittest discover -s tests -v` passed 235 of 252 tests in 273.673 s with 17 declared skips. The 40,320-row catalog traversal passed in 1.843 s, the retention inventory repeated in 14.860 s, and historical Chromium playback passed its 401 and 206 checks. The existing capacity guard drill again observed a maximum 77,457-byte overshoot in the synthetic fixture. Syntax and whitespace checks passed.

**Verdict.** RD-1 through RD-10 passed in the tested Windows NTFS development scope. Destructive support on POSIX and durability under filesystem or power loss remain unverified. Formal STO-1 / VT-6, the production age and protection policy, and Raspberry Pi validation remain open. The next increment should test bounded selection, scheduling and capacity-guard interaction on disposable archives, including the conditions under which a live inventory is complete enough to select a fresh candidate.

### P2 Phase 2D Increment 1 read-only storage retention planning

**Approved requirement.** The November 4 blueprint Table 1 states that STO-1 retains at least 7 ± 1 days of recorded footage. VT-6 uses simulated intervals and verifies seven-day rolling footage within tolerance, including removal of expired footage and preservation of retained footage. Section 5.1 sizes for eight days at an assumed decimal 2 Mb/s per stream. Two streams require 302.4 GB at seven days and 345.6 GB at eight days before allowances. A binary GiB is 1,073,741,824 bytes and a decimal GB is 1,000,000,000 bytes. Measured camera bitrates, target usable storage, and the production age basis remain to be established. [Approved blueprint](_ELEC490_Group1_ProjectBlueprint.pdf).

**Current recording capacity guard.** `LAVN_RECORD_MAX_BYTES` is the configured logical recording allocation. The recorder gives each of the two camera slots `max_bytes // 2` and leaves the peer's share unused when only one camera records. Regular file names under each camera count toward that camera's share, including staged and finalized files, manifests and other regular files. The shared volume check pauses recording at or below `LAVN_RECORD_MIN_FREE_BYTES`. Recorder checks skip linked entries and tolerate file disappearance in a scan. An unavailable or unreadable directory raises a camera-local error and retries, and the pinned root identity and volume checks reject changed roots and nested volumes. Capacity or disk-full detection latches a camera pause until service restart. The prior two-run fixture observed up to 99,604 bytes of budget overshoot after buffered and finalized writes. This is an observation rather than a portable safety bound.

Live indexing separately uses a 96 MiB default allowance, limits the SQLite database to approximately one third of that allowance by page count, and requires reported free space greater than `max(64 MiB, recording_floor) + index_allowance` to write. The planner reports this existing index-write threshold separately from the recorder floor. It counts observed SQLite, rollback journal and related index files once, outside the per-camera guard usage. Files in the archive with unexpected names are reported separately and remain part of observed archive consumption. Current free volume space already reflects occupying data. The forward capacity calculation starts with a supplied usable allocation before the reserves and adds explicit overhead, the free-space floor and the index allowance only once.

**Inventory contract.** Build an internal `RetentionPlanner` with an explicit absolute dedicated archive root, a `RecordingConfig`, one or two canonical camera identities, and optional live-index status. The inventory observes logical byte totals by camera and for the root as a whole. It distinguishes indexed and unindexed or unconfirmed finalized files, active or abandoned or unknown staged media, manifests, index storage, and unclassified files. It also counts indexed validation states and the reason each ineligible indexed row was excluded. Tombstone-like missing index states and filesystem-confirmed absences are separate from unsafe or unavailable observations. An explicit complete set of active sessions is required to distinguish abandoned staging from uncertain activity. Pass an empty set only when the capture supervisor is known to be stopped or its session set is known to be empty.

The inventory holds validated directory handles. Windows enumerates by handle and uses relative no-follow metadata opens, and POSIX uses descriptor-relative enumeration and stat. It checks stable archive identities, rejects links and reparse points and rejects unexpected devices and Linux nested mounts. Windows metadata is matched to recorded file identity, size, modification time and the applicable creation/change field. Indexed records must have a valid matching snapshot and exactly one hard link to be eligible. Logical bytes are counted per directory entry as in the existing guard. Multiple links can therefore count several names for the same storage, and the planner never uses those files as reclaim candidates. Logical bytes are neither measured physical allocation nor guaranteed space recovered. [Windows directory information API](https://learn.microsoft.com/en-us/windows/win32/api/winbase/ns-winbase-file_id_both_dir_info).

**Publication-age policy.** Supply an explicit UTC reference instant. The provisional default expires a valid indexed finalized file when its recorded publication stamp is at or before the reference minus seven days. Publication and capture estimates remain separate. Session creation, filesystem times, and session media offsets do not supply age. Missing or nonpositive publication evidence, future publication, a known clock discontinuity, and capture estimates ending after publication exclude the file. Unknown capture alone does not disqualify otherwise sufficient publication evidence. Staged, unindexed, invalid, unverified, missing, changed, unsafe and unclassified files remain protected. All output is provisional planning evidence. The team still needs to decide how capture-age uncertainty and the approved tolerance apply before any deletion policy.

**Bounds and consistency.** Plan scans cap file/directory entries and catalog rows at 250,000 each, depth at 12, SQLite pages at 200 rows, and output at 256 candidates per request. Windows directory enumeration uses 64 KiB blocks. The catalog reads are short rollback-mode read-only transactions with the existing 150 ms page budget. Native filesystem calls are synchronous. Namespace traversal and candidate evaluation do not inspect media bytes or invoke FFprobe. Candidate ordering is camera, session, and numeric sequence. A continuation identity rescans a fresh observation, retaining aggregate totals across the full sample. The planner compares directory and index signatures before and after the sample, checks optionally supplied live-index state, and reports active or unspecified staging activity, missing evidence and scan limits explicitly. Incomplete observations return observed partial totals with issue codes and withhold candidates. They do not serve as a consistent inventory snapshot or a deletion authorization. Candidate pages are not archival snapshots across calls.

**Capacity decisions.** The pure estimate rounds each stream's bitrate-times-duration up to whole bytes and marks rates measured, synthetic or assumed. It reports required bytes, surplus or shortfall, and whether expected media fits each camera's strict half-allocation in the supplied policy. The supplied overhead is a shared sizing assumption. Per-camera estimates cover stream bytes, so camera-local staging, manifests and overshoot still need headroom within each allocation. For current pressure an observed candidate byte total can be sufficient in logical terms, insufficient to recover the headroom, or indeterminate. Candidate totals are never used to shorten retention. The volume and index pressure assessments describe different existing guards on one shared volume and do not add together.

**Windows focused evidence.** `py -B -m unittest discover -s tests -p test_retention_planning.py -v` passed 13 of 15 tests in 97.041 s on the Ryzen 5 7520U host with Python 3.12.2. One skip was the separately enabled live check. The other was the unavailable Windows directory-symlink creation capability. Actual Windows junction and hard-link tests passed. The cross-volume rejection branch was also exercised with a mocked mount observation. The scale case used 40,320 disposable files and catalog rows, with 20,160 files per camera. It observed all 362,880 logical media bytes in 14.609 s after fixture setup, with 202 SQLite pages, at most 200 rows per page, and 12 returned candidates. A smaller repeated-paging case verified stable canonical order and invariant totals. The source and index snapshots and hashes were unchanged across read-only planning in the small accounting fixture, and the index hash was unchanged in the scale fixture.

**Synthetic recorder evidence.** With FFmpeg/FFprobe 9.1 and MediaMTX 1.23.0 on PATH, set `LAVN_RUN_RETENTION_LIVE=1` and run `py -B -m unittest discover -s tests -p test_retention_planning.py -v -k inventory_during`. The single test passed in 14.465 s. The planner took 40 observations during an approximately seven-second window while both 160 × 96, 10 fps synthetic recorder workers remained running. Each camera gained four valid indexed two-second recordings. Live observations reported incomplete staging activity and withheld candidates. After graceful recorder stop, the complete inventory contained no expired recordings. A separate synchronized unit test published and registered a file in the middle of a scan and verified the resulting change flags, conditional output, and stable settled plan.

| ID | Development criterion | Result |
| --- | --- | --- |
| RT-1 | Per-camera and aggregate accounting | **PASS.** Exact logical-byte tests over empty, one-camera and two-camera archives. |
| RT-2 | Distinct storage categories | **PASS.** Finalized and staging categories, manifests, index usage and unexpected data verified. |
| RT-3 | Timestamp evidence | **PASS.** Mocked publication and capture evidence exercised future, missing, contradictory and clock-uncertain cases. |
| RT-4 | Cutoff behavior | **PASS.** One microsecond older and exactly at the cutoff were eligible. One microsecond younger was protected. |
| RT-5 | File safety | **PASS for tested Windows paths.** Junctions, hard links, changed identities, incomplete paths and unconfirmed states were protected. Windows symlink creation was unavailable. |
| RT-6 | Capacity shortfalls | **PASS.** Integer estimates and strict guard thresholds reported sufficient-in-logical-terms, insufficient, or indeterminate capacity without changing the cutoff. |
| RT-7 | Bounded representative scale | **PASS.** 40,320 files and rows, 200-row page bound, and bounded deterministic results. |
| RT-8 | Recorder and index concurrency | **PASS.** Controlled mid-scan publication and live two-recorder checks passed. |
| RT-9 | Source and index preservation | **PASS.** Read-only fixture comparisons and hash checks passed. |
| RT-10 | Existing recording, retrieval, security and playback regression | **PASS.** The full Windows suite passed with its catalog deadlines and assertions intact. |

**Full Windows regression.** `py -B -m unittest discover -s tests -v` passed 216 of 231 tests in 286.658 s with 15 declared platform and opt-in skips. The scale case repeated in 15.172 s. The catalog's separate 40,320-row traversal passed in 1.985 s over 202 pages under its existing limits. The storage-limit drill preserved the pause behavior and observed a maximum 77,457-byte overshoot across four camera samples. The earlier 99,604-byte observation remains the larger historical sample. Both are fixture measurements. Python syntax, Git diff and new-file whitespace checks passed.

**Verdict.** RT-1 through RT-10 passed within the tested Windows development scope. STO-1 and VT-6 remain open for approved age semantics, coordinated deletion, sustained footage availability, and target storage and Pi validation. The next increment should exercise a recoverable file/index transition on disposable recordings, with fresh identity and age checks, coordination with publication and managed media readers, and invalidation, retry and restart tests before enabling deletion.

### P2 Phase 2C Increment 3B.1 relay credential and reader isolation

**Trust boundary.**

| Actor | Current enforced access | Scope and limits |
| --- | --- | --- |
| Unauthenticated browser | Static viewer assets and sign-in endpoint. The application denies live playlists and objects. | Direct fixture relay master and RTSP reads require relay credentials. |
| Authenticated browser with camera grants | The application cookie and whole-camera grant gate the selected camera's playlists and objects. | Public references select a mapping after the application authorizes the request. The browser receives neither a relay Basic credential nor a private relay reference. |
| LAVN HTTP app and HLS delivery | The app verifies browser origin, session, and camera grant. Its in-process HLS component holds a relay reader credential and private HLS references. | These components share the Python process. The test harness that starts the fixture also generates the disposable credentials. |
| Publisher | MediaMTX permits publication to the configured camera paths. | The publisher's allowance comes from MediaMTX internal authentication. FFmpeg receives the credential in its RTSP argument. |
| Recorder | MediaMTX permits reads of the configured camera paths. The recorder writes and indexes footage in the disposable archive. | Its relay reader credential can also obtain HLS. The fixture sends the secret to the recorder supervisor on its private stdin pipe, and recorder FFmpeg receives it in an RTSP argument. |
| Relay | Internal authentication protects the configured paths. The relay owns its account configuration and HLS session state. | RTSP/TCP and HLS bind to loopback. These bindings restrict network reach and permit same-host connections. |
| Unrelated local process | It can connect to loopback and must satisfy the application's or relay's checks to obtain media. | The fixture runs under one OS account with ordinary temporary-directory permissions. Same-account process, configuration, and handle isolation remain unverified. |
| Privileged administrator | Host privilege is outside the browser and relay trust boundaries. | A privileged administrator may inspect local credentials, process state, or media. |

**Installed relay authorization.** The audit used MediaMTX 1.23.0 with the 3B internal rules and two active synthetic 1080p20 sources. The following status codes were the same on both configured paths. The credentials and session references were regenerated for each run.

| Relay credential | RTSP publish (ANNOUNCE) | RTSP read (DESCRIBE) | HLS master | Media playlist, init, part, complete segment with this credential alone | Same four objects with this reader's own fresh reference |
| --- | ---: | ---: | ---: | ---: | ---: |
| Publisher | 200 | 401 | 401 | 401 each | Unavailable to this role |
| Recorder | 401 | 200 | 200 | 401 each | 200 each |
| HLS delivery | 401 | 200 | 200 | 401 each | 200 each |
| Missing or incorrect | 401 | 401 | 401 | 401 each | Unavailable without an issued reference |

Actual FFmpeg publishers supplied both sources and the independent recorder workers registered valid footage. Both reader roles also completed SETUP and PLAY and received RTP on both paths. For every role on the unconfigured path, RTSP ANNOUNCE and DESCRIBE returned 400, the HLS master returned 500, and each child object returned 401. Internal rules scope privileges by action, path and allowed IP. Separate accounts that share the `read` action have the same protocol permissions on these paths. Internal rules can narrow which paths each reader receives. They expose no protocol selector for a shared path. MediaMTX documents a protocol field for its external HTTP authorization callback, which would require an added policy integration and separate verification of capability handling. The fixture retained internal authentication. [MediaMTX authentication](https://mediamtx.org/docs/features/authentication).

**Session references.** MediaMTX issues a private reference from the authorized master bootstrap. In the installed runtime, a fresh private reference alone returned 200 for the same camera's media playlist, initialization object, partial segment and complete segment. Moving the reference to the peer path returned 401, including requests using the peer camera's actual media object names. After both muxers closed on idle with publishers still online, the stale private media reference returned 404. A private reference therefore acts as a bearer capability over available media on its own path. Keeping it confidential is required even when the relay's master is authenticated.

LAVN substitutes a public random value, checks the development session and camera grant, then resolves only a matching camera and public value in memory. The private value appeared in neither the tested app playlists nor browser assets. The direct master request and requests with public values returned 401, including with the browser's development bearer token and app cookie. The same public value returned 404 on the peer at LAVN even with a grant for both cameras. A clock-controlled test verified the app's 120-second sliding idle deadline, rejection at expiration, and least-recently-used eviction at 64 entries. Expired entries are removed on lookup or replacement. This app deadline is distinct from relay muxer cleanup and does not revoke copies of an upstream capability held elsewhere.

**Credential propagation.** Two publisher FFmpeg and two recorder FFmpeg command lines contained their respective RTSP credential. CIM queried only eight fixture-owned command lines. The relay, recorder supervisor, Chromium and its Node bridge had no credential in their arguments. The previous synthetic supervisor launch supplied the recorder password in a dedicated environment variable and removed it before launching the media children. The fixture now passes that value using the existing private stdin pipe before sending control commands. At launch the inspected processes inherited no fixture password. The supervisor's launch observer also found the recorder secret absent from its children’s effective environments and from probe arguments. The private pipe removes a copy from the launch environment. It provides no additional Windows service-account boundary, and the recorder FFmpeg argument still contains the secret.

The file check found the three relay passwords in the generated relay YAML. It found no audited backend password, Basic header, or private HLS reference in the sampled raw fixture logs, sanitized diagnostics or other scanned fixture files outside the browser profile. The browser profile and process memory were outside the file-scan claim. The browser necessarily uses the development login credential and cookie, while the HLS delivery component uses its separate relay credential. The synthetic fixture's successful runs provide no guarantee about raw diagnostics under every failure or outside the fixture.

**In-flight authorization.** Live HLS now rechecks the session cookie and camera grant immediately before committing a successful protected response. A deterministic test held a media playlist reload at the relay, then rotated the session or revoked the camera grant. A completed upstream 200 became 401 or 403 at the application, with no playlist body sent. The next request failed at admission without reaching the relay. Fetches already admitted can still use the existing upstream deadline and worker slot. Revocation after the final check can race with response transmission. Bytes already sent or buffered in a browser remain outside server control. Chromium stops and clears the player when it receives 401 or 403. This remains a process-scoped development session.

**Proposed Raspberry Pi deployment obligation.** Use separate least-privilege identities for the relay, recorder/indexer, and HTTP application. If a local publisher is needed, grant its identity publication only. Keep the relay configuration and camera/relay credential files outside the repository and archive, readable only by their intended service owner and administrators. Evaluate systemd credential files on the installed Pi OS release and avoid passing secret values through inherited environment variables or unnecessary children. Keep recorder write access to the archive and index, grant the HTTP identity the read-only access it needs, and give the relay and publisher no archive access. Preserve loopback relay bindings and authentication. Evaluate an ingest path that can consume credentials without a credential-bearing command line. Until that is available, verify what an unrelated unprivileged identity and each neighboring service identity can see through `/proc` and other process inspection interfaces. Test their file and listener access as well. Rotate credentials with a coordinated relay and client restart, verify old private references and app sessions fail, and verify both recorders resume indexing. Power availability still gates Pi validation. No services, accounts, firewall rules, or OS settings were changed for this audit. [systemd credential and execution settings](https://www.freedesktop.org/software/systemd/man/latest/systemd.exec.html#Credentials).

**Playback comparison.** The repeat used the same Windows 26300 / Ryzen 5 7520U setup, MediaMTX 1.23.0, FFmpeg/FFprobe 9.1, Chromium 159.0.8154.113 and hls.js 1.7.5 with two 1080p20 synthetic sources. Both feeds were visible within 5 s in all 14 authenticated starts. First use was 4.815 s. The ten active-muxer runs had a 0.384 s median and 0.472 s maximum. The three post-idle runs had a 4.566 s median and 4.682 s maximum. The comparable 3B medians were 0.291 s and 1.821 s, with maxima of 0.435 s and 4.410 s. The higher idle median comes from three trials and does not isolate the effect of the authorization change. The 61.54 s viewing window held 20.00 fps per camera while indexing 31 valid recordings per camera. Browser-measured median live request duration was 107 ms versus 40.2 ms in 3B, and median blocking reload was 199.5 ms versus 198.8 ms. These are end-to-end samples that include relay wait and browser work.

Camera 1 and camera 2 showed their new source markers 4.362 s and 2.740 s after relaunch, compared with 1.678 s and 1.800 s in 3B and the 30 s feasibility target. Their new recording sessions each supplied two valid indexed files within 9.840 s and 4.916 s, respectively. The peer continued rendering during each outage. Historical session discovery and range playback worked during sustained live viewing. The HLS listener checks passed before playback, at first frames, during sustained playback, during each outage and restoration, and after closing the players. Fixture processes, listeners, and temporary files were removed at teardown.

**Audit criteria.**

| ID | Windows development audit result |
| --- | --- |
| RI-1 | **PASS.** Documented the app, relay and OS boundaries, including same-account and privileged-host limits. |
| RI-2 | **PASS.** Tested both configured paths and an unconfigured path on installed MediaMTX, with publisher, recorder, HLS reader, absent and incorrect credentials. |
| RI-3 | **PASS.** Denied direct media access with public references and browser credentials. Both-grant requests using a peer's public reference were also denied by LAVN. |
| RI-4 | **PASS.** Verified the same-path private bearer capability, its rejection on the peer and after idle muxer close, and the app's expiry and eviction behavior. |
| RI-5 | **PASS.** Characterized fixture-owned launches, eight OS command lines, 40 observed recorder/probe launches, and temporary file exposure without putting values in audit output. Deployment process isolation remains open. |
| RI-6 | **PASS.** Verified denial at admission and before committing protected bytes after a blocked upstream request. Retained the browser's 401 and 403 cleanup tests. |
| RI-7 | **PASS.** Recorded proposed Pi service and credential checks. Implementation and target verification remain deferred. |
| RI-8 | **PASS.** Repeated authorized viewing, bounded HTTP delivery, independent recording, indexing, historical range playback and strict HLS socket checks. |

**Reproduction and evidence.** Use the Windows tools and local browser configuration listed in Increment 3B. Run `py -B -m unittest discover -s tests -p test_live_hls_http.py -v` for the seven focused HTTP cases, which passed in 3.435 s. Set `LAVN_RUN_AUTHORIZED_LIVE=1` and `LAVN_RUN_RELAY_AUDIT=1`, then run `py -B -m unittest discover -s tests -p test_relay_isolation_audit.py -v`. The final installed-relay audit passed in 55.862 s. With the authorized-live flag still enabled, run `py -B -m unittest discover -s tests -p test_authorized_live_integration.py -v`. Both authorized browser cases passed in 220.565 s. Test output records status codes, credential categories and timing without credential values.

With `LAVN_RUN_LIVE=1`, the unchanged `py -B -m unittest discover -s tests -p test_live_loopback.py -v -k strict_browser_udp_listener_boundary` check reproduced the WHEP LV-8 failure in 5.716 s, with six Chromium UDP sockets bound outside loopback. This is separate from the passing HLS socket audit. JavaScript syntax checks passed for six viewer and browser harness files.

**Windows regression.** The isolated `py -B -m unittest discover -s tests -v` rerun passed 203 of 216 tests in 186.451 s, with 13 declared skips. An earlier concurrent run reported one error in the existing 40,320-row catalog traversal test. The separate `py -B -m unittest discover -s tests -p test_recording_catalog.py -v -k full_40320` run passed in 3.326 s, and the full rerun also traversed all 40,320 rows in 202 pages. No catalog code or thresholds changed for the retry. Git diff and new-file whitespace checks passed.

**Verdict.** The Windows development audit passed RI-1 through RI-8. No blocking browser-level bypass was observed. Trusted backend reader permissions overlap on the configured paths. Protecting the private relay references and RTSP arguments remains a target deployment obligation. Resume the remaining P2 requirements while Pi isolation and formal SYS-1 / SYS-2 / SEC-2 / VT-8 verification remain deferred.

### P2 Phase 2C Increment 3B authorized low-latency HLS

**Authorization policy.** An explicitly provided `LiveHLS` configuration enables the isolated viewer at `/live`. The existing recording CLI remains historical-only. The browser signs in at `POST /api/session` and uses its existing process-scoped development cookie. `GET /api/live` lists only configured live cameras covered by whole-camera grants. Each media request rechecks the trusted session and grant before opening a relay connection. A missing or invalid session returns 401 and a missing grant returns 403 regardless of whether the source is online. Exact-recording grants retain their historical scope. The viewer clears its players on 401 or 403, releases them on navigation, and renders only the authorized list. It uses the installed MediaMTX hls.js 1.7.5 asset verified by SHA-256. Only the live page adds `blob:` to its CSP media sources for MSE. hls.js runs without a blob worker on that page.

**Route and relay.** `GET /api/live/{camera}/{resource}` supports `index.m3u8`, `video1_stream.m3u8`, the observed 12-hex-prefix `video1_init.mp4`, `video1_part<N>.mp4`, and `video1_seg<N>.mp4` objects. Playlist URI lines and MAP, PART, and PRELOAD-HINT attributes must use the expected relative names. `gap.mp4` is a local 404 placeholder for the relay's declared gaps. Media HEAD returns 405 and media Range returns 400 after authorization. Success returns the original playlist or video media type with `Cache-Control: no-store`. The media playlist accepts bounded `_HLS_msn`, `_HLS_part` with a sequence, and `_HLS_skip=YES|v2`. Unexpected syntax, headers, and redirect responses cannot change the upstream destination.

MediaMTX 1.23.0 uses separate disposable publisher, recorder, and HTTP delivery accounts limited to the fixture paths. RTSP/TCP and HLS listen on IPv4 loopback, and other relay listeners are disabled. Internal read permissions span RTSP and HLS for the listed paths, so keep both reader credentials server-side. The relay's media session UUID is itself an upstream credential. To keep it out of the browser, LAVN sends the installed runtime's fixed cookie-free master bootstrap request and substitutes a random, camera-scoped reference in every exported playlist. LAVN resolves that reference only after authorization. Browser cookies, browser authorization headers, upstream cookies, and challenges stay on their respective sides. This design retains MediaMTX's installed session mechanism and avoids following its bootstrap redirect or relying on CORS. Same-host privileged inspection, fixture RTSP arguments, and production separation of the relay and service remain outside the proof.

**Resource bounds.** Four simultaneous live requests are allowed across the service, with at most two per camera and a 503 response on saturation. This leaves four of the service's eight workers outside admitted live transfers. Live delivery borrows neither of the two historical file slots and uses no SQLite transaction. Relay connection and request writes have a 0.5 s socket limit, reads have a 7 s idle limit, and the upstream fetch has an 8 s total budget within the existing 20 s HTTP deadline. These budgets cover the observed sub-five-second startup cases and the 200 ms HLS part cadence. Body limits are 64 KiB for playlists and 4 MiB for a media object. A stalled or disconnected transfer releases its upstream connection and admission slots within the applicable deadline. The session table is bounded to 64 references with a two-minute idle validity window. Media bodies are buffered per request and discarded after delivery. The server keeps the verified player asset in memory.

**Reproduction.** On Windows put FFmpeg, FFprobe, MediaMTX and Node on PATH. Set `LAVN_TEST_BROWSER` to the local Chromium executable. For deterministic HTTP checks run `py -B -m unittest discover -s tests -p test_live_hls_http.py -v`. Run `py -B -m unittest discover -s tests -p test_recording_http.py -v` for the historical HTTP and browser checks. Set `LAVN_RUN_AUTHORIZED_LIVE=1` and run `py -B -m unittest discover -s tests -p test_authorized_live_integration.py -v` for the authenticated live experiment. The fixture creates fresh credentials, two synthetic sources, a browser profile, and disposable recording storage. It reads no physical-camera configuration or existing archive.

**SYS-5 / VT-9 feasibility.** Windows build 26300 on an AMD Ryzen 5 7520U ran Python 3.12.2, MediaMTX 1.23.0, bundled hls.js 1.7.5, FFmpeg/FFprobe 9.1, Node 24.22.0 and Chromium 159.0.8154.113. The 1920 × 1080 input was synthetic H.264 at 20 fps, a one-second GOP, zero B-frames and a 2 Mbit/s encoder setting. Both RTSP publishers were already online. A requestVideoFrameCallback recorded first render per camera from navigation with a valid cookie. In the same runtime run, one-camera sign-in submission to discovery took 187 ms, including the DevTools poll. Full relay and publisher cold startup was outside this increment's measurement.

| Trial | Muxer state at navigation | Camera 1 (ms) | Camera 2 (ms) | Both (ms) |
| --- | --- | ---: | ---: | ---: |
| 1 | First use | 4,636 | 2,204 | 4,636 |
| 1 | Active | 219 | 219 | 219 |
| 2 | Active | 202 | 268 | 268 |
| 3 | Active | 435 | 402 | 435 |
| 4 | Active | 430 | 347 | 430 |
| 5 | Active | 413 | 363 | 413 |
| 6 | Active | 397 | 397 | 397 |
| 7 | Active | 270 | 204 | 270 |
| 8 | Active | 163 | 213 | 213 |
| 9 | Active | 180 | 264 | 264 |
| 10 | Active | 311 | 245 | 311 |
| 1 | After idle shutdown | 1,755 | 1,821 | 1,821 |
| 2 | After idle shutdown | 1,392 | 1,308 | 1,392 |
| 3 | After idle shutdown | 1,829 | 4,410 | 4,410 |

All 14 starts met the 5 s feasibility threshold. The ten active-muxer starts had a 290.5 ms median and 435 ms maximum for both feeds. The three starts after confirmed idle muxer shutdown had a 1,821 ms median and 4,410 ms maximum. Publishers remained online during idle cleanup. The experiment does not prewarm muxers.

**Sustained playback and isolation.** In 61.39 s of continuous viewing, camera 1 presented 20.04 fps and camera 2 presented 20.08 fps. The fixture indexed 31 and 32 valid two-second MP4s, respectively, with no recorder restart during the interval. The historical session API succeeded and a historical range request returned 206 and MP4 data while another historical handle was open. SQLite accepted a brief exclusive lock during active viewing. The four-request mocked blocking-reload test independently verified 503 overload, successful historical discovery and range delivery, and release after timeouts and client disconnects.

| Metric | Camera 1 | Camera 2 |
| --- | ---: | ---: |
| Synthetic frame age, min / median / max (ms) | 1,223 / 1,617 / 1,665 | 1,241 / 1,627.5 / 1,681 |
| Buffered ahead, min / median / max (ms) | 1,071 / 1,360 / 1,501 | 1,005 / 1,352 / 1,469 |
| New marker from publisher relaunch (ms) | 1,678 | 1,800 |
| Two new valid recovered-session recordings from relaunch (ms) | 5,839 | 5,826 |
| Peer frames during outage through viewer recovery | 169 | 162 |

The content-age estimator compares a 100 ms synthetic clock marker painted before encoding with the host time at browser sampling. It has the marker's quantization and an unmeasured compositor sampling delay. Browser resource timings covered 1,296 authorized live requests, including 648 part requests, from navigation through the sustained sample. End-to-end proxy request durations were 2.0 / 40.2 / 1,494.5 ms (min / median / max). Blocking playlist reloads were 43.5 / 198.8 / 354.8 ms. These durations include relay wait and browser overhead. Both recovery trials passed the 30 s feasibility threshold and each peer kept rendering without a reconnect or recorder relaunch. The fixture waited for two valid recordings from each recovered source before proceeding.

**Process and socket sample.** Over the same 61.39 s, one-core CPU usage and end-sample working sets were 9.1% / 40.6 MiB for the HTTP host, 5.2% / 56.8 MiB for MediaMTX, 36.0% / 725.7 MiB for Chromium, and 5.9% / 94.5 MiB for the recorder group. The two synthetic publishers used 27.1% and 26.7% of one core. Reported group working sets sum process samples, which may share pages. The classified `netstat -ano` snapshots showed two relay TCP listeners, one HTTP listener, and one DevTools listener, all loopback. No non-loopback bound sockets or established TCP endpoints appeared at startup, first frames, sustained viewing, either outage, either recovery, or player teardown. The relay had four established TCP endpoints before viewing and after player teardown, five during sustained playback, and six at first frames and each recovered snapshot. Cleanup verified muxer release, process exit, closed fixture ports, and temporary-directory removal. This is a process socket audit, with no packet capture or formal deployment egress verification.

| Acceptance criterion | Increment 3B verdict |
| --- | --- |
| LA-1 | **Verified.** Actual relay master, media playlist, initialization object, part, and complete segment returned through the authorized origin. |
| LA-2 | **Verified.** Per-resource 401/403 checks work for missing and invalidated sessions and other-camera grants. Mock relay counts showed zero upstream calls on denials. Chromium cleared players after both session invalidation and grant revocation. |
| LA-3 | **Verified.** Exact-recording-only grants received 403 for every media category and an empty live camera list in the deterministic tests and the installed-runtime smoke test. |
| LA-4 | **Verified for the fixture.** Direct unauthenticated HLS and RTSP media access was denied. Browser-facing references could not open relay media directly. MediaMTX credentials stay server-side. |
| LA-5 | **Verified.** Deterministic HTTP checks rejected malformed paths and queries, cross-camera references, unsafe playlist URI lines and attributes, redirects, excess sizes and unexpected types. |
| LA-6 | **Verified.** Chromium rendered through the same-origin route, including 648 part requests and blocking reloads. Explicit delta updates using `YES` and `v2` succeeded against MediaMTX. |
| LA-7 | **Verified for Windows synthetic feasibility.** 14 of 14 starts met the 5 s threshold, including three observed idle-muxer restarts. |
| LA-8 | **Verified for Windows synthetic feasibility.** New markers rendered in 1.678 s and 1.800 s after relaunch, with independent viewer and recorder recovery. |
| LA-9 | **Verified for the bounded tests.** Saturation and timed-out or disconnected transfers released their slots. Live viewing, indexed publication, historical discovery, and range playback continued concurrently. |
| LA-10 | **Verified for the sampled fixture.** Loopback socket ownership and deterministic teardown checks passed. WHEP LV-8 remains a separate finding. |
| LA-11 | **Verified.** Historical playback and authorization passed. The full Windows regression passed and the SQLite schema and historical APIs were preserved. |
| LA-12 | **Verified.** Uses the installed runtime, existing media tools, and the standard library with synthetic sources and disposable archives. |

**Focused checks.** The deterministic live HTTP suite passed all five tests in 2.862 s. The historical HTTP suite passed all 14 tests, including Chromium, in 9.914 s. Its 20-range handle measurement was 205 to 205, within the existing baseline-plus-one threshold. An earlier focused run sampled before request workers exited and failed that measurement. The test now waits for the HTTP workers before both handle samples. The authorized browser suite passed both tests in 211.870 s. The final repeat of `py -B -m unittest discover -s tests -p test_authorized_live_integration.py -v -k runtime_scope` passed in 12.332 s, including exact-recording-only access and denial of direct access to the cookie-free master bootstrap.

**Windows regression.** `py -B -m unittest discover -s tests -v` passed 201 of 213 tests in 213.901 s with three platform-specific and nine opt-in skips. The historical browser test was enabled with `LAVN_TEST_BROWSER`. JavaScript syntax, tracked diff, and new-file whitespace checks passed.

**Legacy opt-in checks.** With `LAVN_RUN_COMPARE=1`, `py -B -m unittest discover -s tests -p test_live_transport_comparison.py -v` passed all six comparison tests in 297.287 s. With `LAVN_RUN_LIVE=1`, `py -B -m unittest discover -s tests -p test_live_loopback.py -v -k strict_browser_udp_listener_boundary` reproduced the WHEP LV-8 failure in 5.448 s. The unchanged assertion detected six Chromium UDP sockets bound outside loopback.

**Verdict.** Increment 3B passed LA-1 through LA-12 in the development Windows loopback fixture. Physical cameras, Raspberry Pi performance, production identity and session management, deployed security isolation, and formal SYS-1 / SYS-2 / SEC-2 / VT-8, SYS-5 / VT-9, and NET-1 / NET-3 / VT-2 verification remain open. The next development increment is to verify process-level separation of relay credentials and capture readers with disposable sources.

### P2 Phase 2C Increment 3A.1 browser socket controls and low-latency HLS

**Boundary controls.** On Windows, the comparison harness used Chrome 159.0.8154.113 with disposable profiles and the WHEP experiment's launch settings. Four process/browser control cases covered blank, static, authorized historical MP4 playback, and WHEP. Windows `netstat -ano` snapshots were filtered to experiment PIDs and classified without recording interface addresses. CIM process metadata identified Chromium's network service. The control sequence sampled startup and idle, a first rendered frame and ongoing playback for media, and post-close state. This sampled bound endpoints and established TCP endpoints. UDP remote endpoints were unreported by `netstat`. No packet capture was taken.

| Control | Before initialization | First frame or load | Sustained / idle | After player closure |
| --- | --- | --- | --- | --- |
| Chromium blank | 0 non-loopback binds | — | 0 | — |
| Loopback static page | — | 0 | 0 | — |
| Authorized disposable historical MP4 | 0 | 0 | 0 | 0 |
| Two WHEP peers | 0 | 6 wildcard UDP binds | 6 wildcard UDP binds | 0 at both checks |

All observed non-loopback UDP binds in the controls belonged to Chromium's network service and occurred while WHEP was active. The MediaMTX relay TCP listeners and negotiated WHEP candidate pairs were loopback. Socket creation alone provides no evidence that media crossed the host boundary. The original LV-8 assertion remains in the opt-in WHEP suite and still fails on this build.

**HLS runtime and configuration.** The separate low-latency HLS experiment pins RTSP/TCP, the HLS HTTP listener, the viewer, and DevTools to IPv4 loopback. MediaMTX 1.23.0 disables WebRTC, RTMP, SRT, MoQ, and administrative services for this run. Its installed runtime serves hls.js 1.7.5 locally. The fixture uses that asset in memory and adds no package to LAVN. Chromium verified Media Source Extensions support and rendered through hls.js. The configuration uses on-demand muxers, seven in-memory fMP4 segments, a one-second segment target, 200 ms parts, and ten-second idle muxer cleanup. The pilot playlist advertised blocking reload, a 0.5 s part hold-back, and a 200 ms part target. IDR cadence constrains segment boundaries, and one frame falls every 50 ms in this input. The player requests a 1.5 s live sync target and bounds back buffering and reconnect retries. Browser buffer and relay target settings are distinct from measured content age. [MediaMTX HLS configuration](https://mediamtx.org/docs/references/configuration-file), [hls.js Apache 2.0 license](https://github.com/video-dev/hls.js/blob/master/LICENSE).

**Fixture and measurement.** The two HLS sources retain the WHEP fixture's 1920 × 1080, 20 fps, constrained-baseline H.264, 2 Mbit/s setting, one-second GOP, and zero B-frames. Both comparison sources paint the host clock into synthetic frames before encoding using a 100 ms Gray-coded time marker. Frame callbacks measure first rendering from page navigation. Live-age samples compare the marker in the decoded frame with the same host clock at browser sampling time. Quantization limits precision to 100 ms, and sampling adds an unmeasured compositor delay. The proxy measures synthetic pre-encode-to-view age and establishes no physical capture UTC. A preliminary calculation from source PTS and publisher launch time yielded negative WHEP values and was superseded by the shared-clock method. The short WHEP freshness control uses the original WHEP browser and transport logic.

**Reproduction.** Set `LAVN_TEST_BROWSER` to the installed Chromium binary and `LAVN_RUN_COMPARE=1`; make MediaMTX, FFmpeg/FFprobe and Node available on PATH. Run `py -B -m unittest discover -s tests -p test_live_transport_comparison.py -v`. The baseline controls can be selected with `-k network_baselines`. Use `LAVN_RUN_COMPARE=0` and `LAVN_RUN_LIVE=0` for the standard Windows regression. The comparison creates only disposable fixtures.

**HLS warm startup.** Both publishers and recorders were already running. Each trial created new browser players and unloaded them afterward. The first viewer also started the on-demand muxers. The subsequent viewers reused the still-hot relay muxers. Rendered dimensions were 1920 × 1080 in each trial. First-frame times are relative to viewer navigation, in milliseconds. FPS is a short compositor-counter sample after both streams appeared.

| Trial | Camera 1 | Camera 2 | Both | Presented fps 1 / 2 |
| --- | ---: | ---: | ---: | ---: |
| 1 | 4,630 | 4,746 | 4,746 | 20.62 / 20.62 |
| 2 | 266 | 333 | 333 | 20.63 / 21.29 |
| 3 | 261 | 344 | 344 | 21.30 / 21.30 |
| 4 | 254 | 320 | 320 | 20.63 / 20.63 |
| 5 | 284 | 284 | 284 | 21.28 / 19.95 |
| 6 | 356 | 256 | 356 | 20.62 / 20.62 |
| 7 | 273 | 390 | 390 | 20.63 / 20.63 |
| 8 | 388 | 288 | 388 | 20.63 / 20.63 |
| 9 | 269 | 353 | 353 | 20.63 / 20.63 |
| 10 | 263 | 313 | 313 | 20.64 / 20.64 |
| Min / median / max | 254 / 271 / 4,630 | 256 / 326.5 / 4,746 | 284 / 348.5 / 4,746 | — |

All ten met the five-second feasibility target. The first viewer paid the on-demand muxer startup cost. The subsequent viewers could consume already generated parts. These startup times are separate from the measured age of the content in those parts.

**HLS cold startup.** Each trial used a fresh relay, profile, and pair of publishers. The viewer opened before either publisher. All startup values are milliseconds. The video was 1920 × 1080 on every trial. Short compositor FPS samples use the same post-first-frame method as the warm trials.

| Trial | Relay ready | Viewer to publisher launch | Relay announced 1 / 2 after launch | First render 1 / 2 / both | Presented fps 1 / 2 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 1 | 281 | 146 | 157 / 162 | 4,492 / 4,359 / 4,492 | 20.63 / 21.30 |
| 2 | 282 | 204 | 142 / 197 | 4,428 / 4,511 / 4,511 | 20.63 / 21.30 |
| 3 | 266 | 180 | 239 / 302 | 4,436 / 4,436 / 4,436 | 21.30 / 20.63 |

Camera 1 first render min / median / max was 4,428 / 4,436 / 4,492 ms. Camera 2 was 4,359 / 4,436 / 4,511 ms. Both feeds were visible in 4,436 / 4,492 / 4,511 ms. Prior WHEP startup min / median / max for both feeds was 848 / 896 / 3,183 ms warm and 2,156 / 2,321 / 3,564 ms cold. The warm HLS median reflects reusable muxers, and the cold cases include creating them.

**Sustained HLS and isolation.** Chromium presented 20.06 and 20.11 fps for 60.02 s. Each recorder added 31 valid indexed MP4s in both nominal 60 s windows and kept the same process launch count. Inventory sampling has two-second segment granularity and includes measurement overhead. Historical range delivery used the second historical media slot while a handle occupied the first. SQLite accepted a brief exclusive lock while both HLS players were active. The relay kept one upstream publisher per source. Chromium's playback page reported 626 blocking-reload requests and 650 part requests, all resource requests to IPv4 loopback.

**Freshness and buffering.** From ten HLS samples the pre-encode-to-view age was 1,626 / 1,654 / 1,957 ms on camera 1 and 1,578 / 1,653 / 1,975 ms on camera 2 (minimum / median / maximum). Browser buffered-ahead readings were 1,351–1,797 ms across both videos. In six WHEP samples, the same clock method gave 87 / 121 / 157 ms and 69 / 118 / 160 ms. The WHEP media element reported zero buffered-ahead time, which does not measure WebRTC's internal jitter buffer. Fast starts on an already-hot HLS muxer can still show roughly 1.65 s old content.

**Independent HLS recovery.** Each outage had a newly colored restored source. Time to announce, render and index is measured from replacement publisher launch. Each recovered recorder added two valid finalized MP4s in one new session before the other publisher was stopped.

| Interrupted feed | Outage detected | Source down | Relay announced | First changed frame | Two valid indexed clips | Peer frames / max sampled age |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Camera 1 | 3,017 ms | 5,128 ms | 89 ms | 4,208 ms | 7,831 ms | 182 / 94 ms |
| Camera 2 | 3,015 ms | 5,088 ms | 90 ms | 4,201 ms | 7,805 ms | 175 / 94 ms |

The unaffected recorders kept their launch counts, and the unaffected HLS videos kept presenting during each interruption. Both recovery times met the 30 s threshold. The earlier WHEP independent drills reached new frames in 1.673 and 1.607 s, and new indexed clips in 8.906 and 8.803 s. Closing HLS unloaded both players. Both idle muxers closed, all six tracked root processes exited, and all four listener ports closed. The bounded snapshots found no non-loopback HLS binds before playing, at first frames, during sustained playback, or after the players closed.

**Windows resource observations.** The host uses an AMD Ryzen 5 7520U with eight logical CPUs, Python 3.12, FFmpeg/FFprobe 9.1, MediaMTX 1.23.0, Chrome 159.0.8154.113, and Node 24.22.0. Instrumented HLS windows for recording only, ten viewer cycles, and sustained viewing spanned 60.92 s, 27.47 s, and 61.00 s respectively.

| Windows sample | Relay CPU / MiB / handles | Recorder group CPU / MiB / handles | Chrome CPU / MiB / handles | Aggregate CPU / MiB / handles |
| --- | --- | --- | --- | --- |
| HLS study recording only | 1.9% / 38.6 / 181 | 3.8% / 94.4 / 972 | 0.7% / 420.0 / 4,269 | 50.9% / 702.1 / 6,208 |
| HLS after ten viewer cycles | 6.0% / 56.5 / 183 | 4.9% / 94.2 / 975 | 38.0% / 1,303.4 / 6,588 | 104.1% / 1,603.2 / 8,532 |
| HLS with recording | 4.3% / 57.3 / 193 | 4.5% / 94.2 / 971 | 27.4% / 1,204.2 / 6,729 | 86.8% / 1,504.9 / 8,679 |
| Prior WHEP with recording | 4.0% / 56.1 / 258 | 4.1% / 93.6 / 988 | 15.0% / 698.4 / 4,612 | 65.2% / 997.1 / 6,641 |

CPU is percent of one logical CPU and uses surviving-process CPU-time deltas. Working sets are summed and can double-count shared pages. Aggregate process counts were 15 when idle and 21 in the active HLS samples. Chrome process counts were eight when idle and 14 when active, versus eight in the prior WHEP sustained sample. The two publishers used 25.4% and 25.2% of one logical CPU during sustained HLS. The extra source clock overlay and differences between runs limit attribution to transport alone. These results do not size Raspberry Pi deployment.

**Transport decision.** Prefer low-latency HLS provisionally on the observed Windows Chromium build. The choice rests on strict loopback socket observations combined with startup, rendering, recovery, and recorder isolation. Native Chromium WHEP provided fresher live pictures and faster cold starts and recovery in the observed trials. Its strict socket failure is unresolved. HLS used MSE with the installed hls.js runtime. Native HLS, other browser builds, and Safari were outside this run. MediaMTX provides compressed remuxing and there is no extra upstream publisher or transcoder. A future authorized HLS route needs to apply the camera grant to every playlist, init object, part, and segment, preserve blocking reload, and keep the relay behind the server boundary. WHEP would instead need to authorize peer creation and bind later signaling and teardown to the same authenticated session and camera. Pi throughput, memory, browser performance, on-target authorization, physical NET-1 loss and formal SYS-5 / VT-9, NET-3 / VT-2, SYS-1 / SYS-2, and SEC-2 / VT-8 remain open. [MediaMTX browser playback](https://mediamtx.org/docs/read/web-browsers).

| Criterion | Windows synthetic evidence |
| --- | --- |
| LC-1 | Verified. Blank, static, and historical playback controls were clear. The WHEP-only wildcard UDP binds disappeared at peer closure. |
| LC-2 | Verified. Two compositor-observed 1080p HLS feeds sustained about 20 fps for at least 60 s. |
| LC-3 | Verified. All ten independent HLS viewer starts met five seconds. |
| LC-4 | Verified. Both changed source markers arrived within 30 s after restoration. |
| LC-5 | Verified. Each unaffected feed kept presenting frames and its recorder kept the same launch count. |
| LC-6 | Verified. Valid MP4 publication and indexing continued, authorized range playback returned 206, and SQLite could briefly acquire an exclusive lock. |
| LC-7 | Verified for HLS at the sampled phases. WHEP failed the same strict bound-socket criterion. |
| LC-8 | Verified for the bounded sample. Measured browser buffering and source age, process resources, player destruction, muxer cleanup and fixture teardown. |
| LC-9 | Verified. Existing local tools and runtime asset only. The production pipeline and dependency manifests stayed intact. |
| LC-10 | Verified. Existing experimental and regression coverage was preserved, and both candidates were compared against the retained thresholds. |

**Regression and verdict.** The Windows default run passed 196 of 206 tests in 183.640 s with three platform-specific and seven opt-in skips. With `LAVN_RUN_COMPARE=1`, all six comparison tests passed in 285.350 s, including HLS startup, sustained playback and isolation, socket controls, and the corrected WHEP freshness measurement. A fresh HLS fixture also verified expected listener ownership before playback, at first frames, during playback, and after shutdown, including removal of the temporary fixture. The unchanged WHEP LV-8 test (`-k strict_browser_udp_listener_boundary` with `LAVN_RUN_LIVE=1`) reproduced all six non-loopback UDP sockets and failed. JavaScript syntax checks and tracked and new-file whitespace checks passed. Increment 3A.1 is a **PASS** for provisional HLS feasibility on this Windows loopback fixture. WHEP LV-8 remains open.

### P2 Phase 2C Increment 3A concurrent live transport feasibility

**Experiment.** The isolated page in `experiments/live_loopback/` presents two synthetic cameras. The Windows test harness uses one FFmpeg RTSP publisher per camera and one MediaMTX relay on loopback. The production recorder workers consume the two relay paths over RTSP/TCP and the existing live writer indexes the finalized MP4s. The browser reads the same published streams over WebRTC/WHEP. There are no extra upstream source subscriptions and no transport transcoder. The historical browser and its authorization boundary are separate.

**Transport choice.** MediaMTX WHEP provides a native Chromium WebRTC receiver using compressed H.264. This avoids HLS segment buffering and a JavaScript HLS playback dependency for these tests. HLS remains a fallback experiment if a target browser or FFmpeg encoder configuration cannot negotiate a viable H.264 profile. The chosen TCP ICE transport keeps every relay listener on explicit IPv4 loopback and removes UDP listeners from this experiment. TCP head-of-line effects under loss and LAN or Raspberry Pi resource use still need measurement. WebRTC handles decode and rendering in the browser. An application watchdog and independently bounded WHEP retries recover when a source or peer stops supplying frames. [MediaMTX WebRTC compatibility](https://mediamtx.org/docs/read/webrtc), [MediaMTX configuration](https://mediamtx.org/docs/references/configuration-file).

**Input and measurements.** Each publisher uses paced `testsrc2` at 1920 × 1080 and 20 fps, H.264 constrained baseline, YUV 4:2:0, no B-frames, one-second fixed GOP, x264 ultrafast/zerolatency, two encoder threads, and 2 Mbit/s target and maximum bitrate with a 2 Mbit VBV buffer. Colored source markers distinguish the two inputs and are changed when a publisher is restored. The browser uses `requestVideoFrameCallback` as compositor-bound frame evidence and checks the marker pixels on the rendered video. Startup is measured from the page navigation time origin. Source start and announcement times are measured on the same Windows host. These measurements describe viewer startup and synthetic recovery. They provide no calibrated capture-to-display measurement. [Browser frame callback](https://developer.mozilla.org/en-US/docs/Web/API/HTMLVideoElement/requestVideoFrameCallback).

**Network boundary.** The experiment binds its HTTP viewer, RTSP relay, WHEP HTTP and ICE/TCP, and Chromium debugging to loopback. The relay disables UDP ICE, HLS, RTMP, SRT, MoQ, and administrative listeners. The browser uses an empty ICE server list, advertises only loopback TCP candidates, and rejects other candidates in the relay answer. Windows `netstat` verifies actual endpoint ownership. MediaMTX logs separately verify the negotiated TCP candidate pairs at both ends. Chromium still opens auxiliary non-loopback UDP sockets once WebRTC starts, despite the disposable profile's IP-handling settings. The strict browser socket check fails on this build. Local relay bindings and selected TCP pairs do not establish the absence of browser UDP activity. A subsequent live prototype should authorize the camera grant before creating a media session, bind follow-up operations to the same authenticated context, and keep direct relay access out of the client boundary.

**Reproduction.** Put FFmpeg, FFprobe, MediaMTX, and Node on PATH, set `LAVN_TEST_BROWSER` to the installed Chromium executable, and opt in with `LAVN_RUN_LIVE=1`. Run `py -B -m unittest discover -s tests -p test_live_loopback.py -v`. All publishers, recorders, archives, configuration, and browser profiles in this experiment are disposable. The existing regression suite skips the long transport experiment without opt-in.

**Runtime.** Windows development host with an AMD Ryzen 5 7520U, eight logical CPUs, Python 3.12, FFmpeg/FFprobe 9.1, MediaMTX 1.23.0, Chrome 159.0.8154.113, and Node 24.22.0. The recorder test harness used two-second MP4 segmentation to make publication and recovery observable in bounded windows. Production recorder and catalog code were reused.

**Warm startup.** The publishers and recorder workers were running before every navigation. Each trial negotiated two new peers. Time from viewer navigation to the first compositor-bound frame, in milliseconds:

| Trial | Camera 1 | Camera 2 | Both |
| --- | ---: | ---: | ---: |
| 1 | 3,183 | 3,000 | 3,183 |
| 2 | 1,536 | 1,503 | 1,536 |
| 3 | 884 | 868 | 884 |
| 4 | 859 | 809 | 859 |
| 5 | 798 | 848 | 848 |
| 6 | 850 | 900 | 900 |
| 7 | 912 | 929 | 929 |
| 8 | 827 | 877 | 877 |
| 9 | 863 | 896 | 896 |
| 10 | 896 | 879 | 896 |
| Min / median / max | 798 / 873.5 / 3,183 | 809 / 887.5 / 3,000 | 848 / 896 / 3,183 |

All ten met the strict five-second synthetic SYS-5 / VT-9 startup target. Both preceding runs also met it in all ten attempts. One stopped at the strict browser-socket check. The next completed the sustained windows but failed the callback cadence assertion before recovery. The current sampler records compositor-presented frames separately and reads marker pixels on the first frame of a peer and once per second thereafter.

**Cold startup.** Each trial started a fresh relay and opened the viewer before launching either publisher. Online announcement times are relative to publisher launch. The other viewer columns are relative to the navigation time origin. All values are milliseconds.

| Trial | Relay ready | Publisher launch | Cameras online 1 / 2 | First frames 1 / 2 / both |
| --- | ---: | ---: | ---: | ---: |
| 1 | 281 | 1,809 | 185 / 265 | 3,564 / 3,481 / 3,564 |
| 2 | 282 | 1,484 | 95 / 117 | 2,056 / 2,156 / 2,156 |
| 3 | 266 | 1,662 | 93 / 120 | 2,238 / 2,321 / 2,321 |

**Sustained recorder and indexer isolation.** The recording-only and concurrent-view windows each added 31 structurally valid indexed MP4s per camera. Browser presentation counters measured 19.95 and 19.99 fps over 60.03 s. JavaScript callback rates were 17.32 and 17.49/s, so callback invocation count alone would have understated presentation cadence. Both probed MP4s were constrained-baseline H.264, 1920 × 1080, 20/1 fps, and had no B-frames. Stream bitrate was 2.052 and 2.046 Mbit/s in the probed files. Strict FFmpeg decode passed for both clips. Neither recorder restarted during the viewing window or ten viewer open/close trials. Authorized historical range requests returned 206 while the live viewer was running and one historical handle was held open.

**Windows resource samples.** CPU is expressed as a percentage of one logical CPU. Working sets are summed process snapshots and can include shared pages. The recorder group includes the supervisor and its worker processes. CPU estimates exclude child processes that retired between samples. A per-process breakdown is printed by the test.

| Window | Relay CPU / MiB / handles | Recorder group CPU / MiB / handles | Chrome CPU / MiB / handles | Measured aggregate CPU / MiB / handles |
| --- | --- | --- | --- | --- |
| Recording only, 61.44 s including sample overhead | 2.4% / 37.6 / 184 | 3.9% / 93.0 / 972 | 3.7% / 425.0 / 4,295 | 54.9% / 704.5 / 6,234 |
| Ten connection cycles, 13.94 s | 30.0% / 47.2 / 256 | 5.0% / 93.5 / 972 | 46.2% / 840.9 / 4,772 | 144.7% / 1,130.5 / 6,783 |
| Concurrent live and recording, 61.05 s including sample overhead | 4.0% / 56.1 / 258 | 4.1% / 93.6 / 988 | 15.0% / 698.4 / 4,612 | 65.2% / 997.1 / 6,641 |

Each sample counted 15 processes across those groups and both source publishers, including eight Chrome processes. The two synthetic publishers used 20.7% and 21.4% of one CPU during the concurrent window. All 20 WHEP sessions created by the ten warm trials closed. Chrome's working set rose after the repeated connects and fell during the subsequent sustained window. These snapshots characterize this Windows run and do not establish a long-run memory bound.

**Independent recovery.** An earlier sequence started the camera 2 outage as soon as the camera 1 browser recovered and observed another camera 1 recorder launch during the new outage. The independent retest starts each outage with both cameras indexed and waits for two valid indexed clips in one newly recovered recorder session before interrupting the other feed. Both unaffected recorders kept their original launch counts during their respective drills. The browser recognized a changed source color after restoration. Source-online, first-frame, and recorder-ready times are relative to launching the replacement publisher.

| Interrupted feed | Outage detected | Source down | Source online | First new frame | Two valid indexed clips | Peer frames during outage and playback recovery | Max sampled peer frame age |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Camera 1 | 1,573 ms | 3,668 ms | 105 ms | 1,673 ms | 8,906 ms | 105 | 65 ms |
| Camera 2 | 1,542 ms | 3,610 ms | 142 ms | 1,607 ms | 8,803 ms | 104 | 85 ms |

Both browser recoveries met the 30-second feasibility target. The independent retest observed four negotiated loopback TCP pairs, closure of all 12 created WHEP sessions including retries, and exit of all six tracked root processes. The browser UDP socket finding remains unresolved. This is synthetic SYS-5 / VT-9 and NET-3 / VT-2 evidence. NET-1 fixture resolution and cadence were measured, with sustained packet loss and physical-camera verification still open.

**Regression note.** The first complete Windows run reported 193 passes, six skips, and one failure. The existing historical Chrome test did not await the page's initial sign-in state before starting its unauthorized media probe. The expected 401 observation timed out. The test now waits for the sign-in state before starting that probe, using its original 401 assertion and production HTTP authorization path.

**Final regression and disposition.** The Windows rerun of `py -B -m unittest discover -s tests -v` passed 194 of 200 tests in 185.368 s, with three POSIX-only skips and three opt-in live cases skipped. The historical Chrome and two-feed recorder isolation tests passed. The opt-in measurement run passed the cold-start and configuration cases. Its socket audit failed, and its overlapping recovery case was followed by the successful separated recovery retest described above. JavaScript syntax and tracked and untracked whitespace checks passed. LV-1 through LV-7, LV-9 and LV-10 were demonstrated in the scoped Windows experiments. LV-8 failed the strict socket boundary. Overall verdict is **PARTIAL PASS**.

### P2 Phase 2C Increment 2 session-aware recording browser

**Run locally.** Use the same loopback service and token prompt described in Increment 2C.1. After sign-in, select a camera, a session, and a recording. Separate previous and next buttons page through sessions and recordings. The selected segment panel shows its canonical session and sequence, human-readable duration, session-relative interval, validation state, capture UTC confidence, and publication UTC. Session identifiers are labels for grouping. The page displays only the selected segment's stored interval and preserves unknown offsets.

| Added GET route | Response |
| --- | --- |
| `/api/cameras/{camera}/sessions?limit=20&cursor=...` | `items` with canonical `camera_id` and `session_id`, plus `next_cursor` or `null`. |
| `/api/cameras/{camera}/sessions/{session}/segments?limit=20&cursor=...` | `items` with the same identity, duration, interval, validation, and timing fields as the camera-wide listing, plus `next_cursor` or `null`. |

**Authorization and paging.** The HTTP adapter authenticates before either discovery route retrieves metadata. Whole-camera grants reuse the catalog's `list_sessions()` and `list_segments()` keyset queries. For exact-recording grants, the adapter looks up only configured identities. A session appears after at least one permitted row is observed. An existing and an absent session outside the grant both return 403. The page limit is 20. Restricted session listing checks at most 20 identities per request. It can return an empty page with a continuation when none of the checked approved identities have an indexed row. The adapter signs opaque cursors per server instance and binds them to the operation, camera, session and grant scope. Reused cursors outside that scope return 400. Existing camera-wide listing and original MP4 delivery routes retain their response formats. The two-media-handle limit still applies.

**Browser state.** Changing the camera, session, or page clears the previous selection and unloads its video. A navigation revision and canceled metadata fetches prevent late responses from overwriting the current UI. Non-valid entries remain inspectable as metadata and never start media. When native playback fails, the page checks the same authorized endpoint with HEAD to distinguish stale authorization, unavailable recordings, and temporary service failures. A 401 clears the protected UI and returns to sign-in. Temporary failures offer a retry in the current selection. The browser uses its native controls and serves the selected file through existing single-range delivery.

**Focused Windows verification.** With Chrome enabled through `LAVN_TEST_BROWSER`, `py -B -m unittest discover -s tests -p test_recording_http.py -v` passed all 14 checks in 8.633 s. The API cases covered unknown offsets and capture UTC, distinct validation states, unauthorized existing and absent sessions, out-of-scope cursors, and the restricted 20-lookup budget. Chrome used generated H.264 fixtures with 21 sessions and 21 segments in the first session. It exercised both pagers, an empty approved camera, an unverified segment, late responses after camera and session switches, media 503 retry, and media 401 reauthentication with protected state cleared. It paused playback at 0.31 s, sought to seven seconds, and resumed past 7.31 s. Native media requests returned 401 before sign-in and 206 after.

**Complete Windows verification.** `py -B -m unittest discover -s tests -v` ran 196 tests in 186.410 s. There were 193 passes, three POSIX-only skips, and zero failures. Chrome and the MediaMTX isolation drill ran. Both synthetic cameras finalized and indexed new recordings in 1.062 s while a partial HTTP MP4 response was held. Both existing timing-sensitive recording and index tests passed. `git diff --check` and Node syntax checks for both JavaScript files passed. There were no new untracked files to check.

**Scope and follow-up.** Supports local historical browsing under SYS-1 / SYS-2 with the existing prototype authorization boundary. Formal SEC-2 / VT-8, LAN deployment and live streaming remain open. The next Windows development step can be a separate disposable two-feed browser transport experiment measuring first-frame latency and recorder/indexer isolation. On-device verification remains gated by the Raspberry Pi power supply.

### P2 Phase 2C Increment 1 local HTTP recording playback

**Run locally.** Start against an existing disposable archive on Windows. Open `http://127.0.0.1:8765/` in a current H.264-capable browser, enter the same local development token, and select a camera and recording. Use the video controls to play, pause, resume, and seek to a later position. The page separately labels publication UTC and unknown capture UTC.

```powershell
py -B scripts/recording_http.py --root 'C:\path\to\disposable-archive' --camera LAVN-Camera-01
```

Supply a randomly generated token of 32–128 URL-safe characters at the hidden prompt. Repeat `--camera` for a whole-camera grant or use `--recording CAMERA SESSION SEQ` to authorize exact recordings. Stop the local service with Ctrl+C. The archive and configured grants are operator inputs; requests supply canonical identity components only.

**Access boundary.** Python's standard-library HTTP adapter binds to IPv4 loopback only. The exact Host and Origin are checked, cross-origin browser fetch metadata is rejected even for another loopback port, and the service emits no CORS permission. Sign-in exchanges the operator token for a process-scoped random `HttpOnly`, `SameSite=Strict` cookie scoped to `/api/`. The cookie is valid for that service lifetime. The server creates the trusted authorization context and applies the same grant to discovery and playback. The service is intended for one trusted local development operator. The HTTP cookie has host-level scope rather than port-level isolation, so use a dedicated browser profile if other loopback services are in use. Production identity, account lifecycle, TLS, rate limiting by identity, and the formal SEC-2 / VT-8 deployment checks remain open. [MDN cookie scope](https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Set-Cookie), [MDN fetch metadata](https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Sec-Fetch-Site).

| Route | Response |
| --- | --- |
| `GET /`, `GET /playback.js` | Same-origin sign-in and playback assets without private recording data. |
| `POST /api/session` | Authenticating bearer header and exact Origin, with no request body. Success issues the session cookie. |
| `GET /api/cameras` | Camera identities authorized by the host configuration. |
| `GET /api/cameras/{camera}/recordings?limit=20&cursor=...` | Up to 20 entries and an optional next cursor. Camera-wide grants use catalog keyset pages. Exact grants page through the approved identities and look up only those records. Entries include canonical identity, validation, duration, session offsets, capture confidence and provenance, and separate publication UTC. Sequence is encoded as a decimal string to preserve the full identity range in JavaScript. |
| `GET /api/media/{camera}/{session}/{sequence}` | Original MP4 bytes. HTTP 200 for a complete response or 206 for an accepted single range. |
| `HEAD /api/media/{camera}/{session}/{sequence}` | The full GET headers with no body. Range is ignored on HEAD. |

**Delivery and limits.** Each delivery uses `RecordingMediaAccess.open_recording` and borrows the verified handle. The SQLite transaction closes before transmission. The adapter streams the original file in 64 KiB chunks with a full response or one closed, open-ended, or suffix range. Malformed ranges return 400. Multiple ranges, unsupported units, and unsatisfiable ranges return 416 with the complete length only after authorization. The adapter supplies no range validators and answers `If-Range` with the complete representation. Native browser seeking stays within the selected MP4 and is independent of the exact packet and decoder verification paths. Access errors use sanitized JSON codes, and a busy catalog or exhausted media slot returns 503. The server permits eight HTTP workers, with a three-second socket idle limit and a 20-second request deadline. Media access retains its two-open limit, so parallel browser ranges may receive 503. It verifies the file snapshot before sending each chunk and on borrowed-handle exit. If evidence changes once headers are committed, the response terminates. A check cannot recall bytes already sent and metadata checks do not prove byte immutability. The request deadline governs socket I/O and does not preempt native filesystem calls. [RFC 9110 range semantics](https://www.rfc-editor.org/rfc/rfc9110.html#name-range-requests).

**Focused verification.** `py -B -m unittest discover -s tests -p test_recording_http.py -v` passed all ten checks in 6.418 s on Windows using FFmpeg 9.1, Chrome 159.0.8154.113, and Node 24 for DevTools automation. The browser used a disposable ten-second trailing-`moov` H.264 recording. It paused at about 0.29 s, sought to seven seconds, and resumed past 7.31 s. DevTools observed two native range requests and media statuses 401 before sign-in and 206 after sign-in. Twenty 32-byte loopback ranges took 0.219 s, with 208 process handles before and after. The held-transfer test acquired an exclusive SQLite lock while a media response was active. The slow-client test used a shortened 0.8 s deadline and a 12 MiB fixture and verified media-slot release for timeout and disconnect. A separate worker-cap test filled all eight request slots and verified deadline cleanup for incomplete headers. To include the browser regression, set `LAVN_TEST_BROWSER` to the installed Chromium executable and make Node 22 or newer available. Neither is an HTTP service dependency.

**Recorder and indexer isolation.** `py -B -m unittest discover -s tests -p test_recording_faults.py -k http_delivery -v` passed in 7.072 s on Windows using MediaMTX 1.23.0. The server sent the first 4 KiB of an older recording and held the remaining body during observation. Both synthetic cameras finalized and indexed new files in 1.063 s, within the test's eight-second wait, and neither recorder restarted. The HTTP response completed with its original byte count after release. This supports synthetic SYS-3 / VT-1 isolation. The test used loopback addresses and disposable recordings.

**Complete Windows regression.** `py -B -m unittest discover -s tests -v` ran 192 tests in 185.164 s with 189 passing, three POSIX-only skips, and zero failures. Chrome playback and HTTP isolation ran in the full suite. Both cameras finalized and indexed new recordings in 1.375 s during the partial-response hold. Twenty range transfers took 0.265 s with 213 process handles before and after. Both existing timing-sensitive tests that had failed on the initial Increment 3C run passed here. Their original assertions were retained. The focused development runs exposed Windows socket deadline and overload-response edge cases that were corrected before the final suite. Tracked and new-file whitespace checks passed.

### P2 Phase 2B Increment 3C managed-handle decoder verification

**API and ownership.** `verify_decoded_target(opened, resolution, ffmpeg=...)` consumes an authorized `OpenedRecording` and an actual `PacketSeekResolution` issued for that open. An equal descriptor from another open or a manually constructed or replaced resolution cannot authorize a decode. The caller owns the file, and the host supplies the trusted FFmpeg executable. The decoder uses the existing exclusive borrow with before-and-after snapshot checks and cursor restoration. FFmpeg receives the read-only descriptor through `-fd 0 -i fd:`. The forced MOV demuxer disables external data references and absolute external paths, with `fd` as the only input protocol. The child receives no recording path. SQLite is outside the operation. [FFmpeg descriptor protocol](https://ffmpeg.org/ffmpeg-protocols.html#fd), [FFmpeg input seeking and timestamp options](https://ffmpeg.org/ffmpeg.html).

**Seek and evidence policy.** Compute `(keyframe_pts - origin_pts) × time_base` exactly, floor to integer microseconds, and format the argument as seconds with six decimal places. Use origin-relative input `-ss` and preserve decoded timestamps with `-copyts`, passthrough frame timing, the demuxer time base, and no muxer timestamp shifting. The trim ends before the tick after the target. Verification requires the first framehash PTS to match the anchor, strictly increasing output presentation timestamps in the expected time base, and the final PTS to equal the exact target. The frozen `DecoderVerification` carries the recording identity, requested local time, origin and time base, keyframe PTS/DTS, seek argument, expected and actual target PTS, SHA-256 frame hash, and inspected frame count. Capture UTC is unchanged. No frames are returned or stored.

**Failures and limits.** `DecoderVerificationError` subclasses distinguish an unavailable resource, mismatched resolution, unsupported runtime, no frames, a missed target, unexpected timestamps, malformed output, decoder failure, timeout, and resource limits. The existing closed, busy, and changed-file errors still apply. The five-second execution budget is followed by child cleanup. The shared runner kills and reaps unsuccessful children and joins the output reader. It retains at most 256 KiB of combined decoder output and diagnostics. The decoder checks up to 1,024 output frames, with one extra frame allowed to detect overflow, and uses the packet resolver's bounded input. FFmpeg uses one decoder, filter, and encoder thread, a 3,840 × 2,160 pixel-count ceiling, and a 32 MiB per-allocation limit. These are application and FFmpeg limits. Codec preroll or reorder buffering may decode additional frames internally, and no OS-level RSS, CPU, or kill-latency quota is applied. Published errors omit child diagnostics.

**Generated-media verification.** Windows FFmpeg/FFprobe 9.1 verified exact target hashes against independent continuous decode. At 1/10,240 s, the zero-origin fast-start and trailing-`moov` examples reached PTS 14,336 from anchor 10,240. The reordered nonzero-origin file reached PTS 34,816 from anchor 30,720 and origin 20,480. Its absolute seek with `-seek_timestamp 1 -ss 3` exited zero without frames and raised `DecoderNoFrames`. The relative `-ss 1` reached the target through three output frames. The variable-spacing example reached PTS 2,048 from anchor 0. At 1/90,000 s, the fractional anchor PTS 51,051 was floored to 567,233 µs and the decoded target PTS 57,057 matched the reference. Two 30.030 s stream-copy segments from a 29.97 fps H.264 source each contained 900 packets at 1/90,000 s. The first reached PTS 195,195 from anchor 186,186 and origin 6,006. The second reached PTS 189,189 from anchor 180,180 and origin 0. Each target required four output frames and matched continuous decoding.

**Focused verification.** `py -B -m unittest discover -s tests -p test_recording_decoder.py -v` passed 10 of 11 Windows tests in 10.167 s, with the POSIX-only open-file mutation case skipped. The four short-media decodes took 93–140 ms each. Sixteen repeated decodes took 1.765 s with 167 process handles before and after. A separate 16-operation trial on the nonzero-origin fixture peaked at 55,677 bytes of Python-traced allocations, excluding FFmpeg memory. The fixture held an exclusive SQLite lock throughout the child operation and guarded against path reopening. In the focused loopback drill, both cameras finalized and indexed new files in 1.422 s during 13 decodes of an older file, within the eight-second publication threshold for the synthetic SYS-3 / VT-1 drill.

**POSIX verification.** Ubuntu WSL ran the decoder, packet seek, and media access suites separately with `python3 -B -m unittest discover -s tests -p` and their respective file patterns. The suites passed 37 of 47 tests with ten skips because Linux FFmpeg and FFprobe were unavailable. The post-child snapshot check caught a modification to the open file, and the native POSIX leaf symlink and open-handle mutation cases passed. The intended Raspberry Pi OS build and storage volume still need direct verification of seekable `fd:`, timestamp handling, and local decode performance.

**Complete Windows regression.** `py -B -m unittest discover -s tests -v` passed 178 of 181 tests in 180.806 s with three POSIX-only skips. The first run had two failures in existing timing-sensitive fixtures, one index recovery timeout and one capture-time evidence mismatch. Both passed on the serial rerun with their original assertions. In the passing run, short-media decodes took 46–63 ms, and 16 repeated decodes took 0.843 s with 178 process handles before and after. Both loopback cameras finalized and indexed new recordings in 1.407 s during ten decodes of an older MP4 with the original recorders still running. All evidence used disposable fixtures. Tracked and new-file whitespace checks passed.

### P2 Phase 2B Increment 3B packet timestamp and keyframe resolution

**API and ownership.** Call `resolve_packet_seek(opened, plan, ffprobe=...)` with the authorized `OpenedRecording` and a `SeekPlan` made from that exact open's descriptor by `plan_seek`. Another open of the same indexed recording needs its own plan. The resolver recomputes the plan to verify its timing fields. The caller owns the file handle for the entire operation, and the host supplies the trusted FFprobe executable. An exclusive borrow rejects a competing inspection on that handle and coordinates with close. The borrow restores the original file offset and checks the opened file's snapshot and single-link status before and after inspection. The underlying stream is unbuffered so the Python cursor tracks the kernel offset shared by the child. The SQLite lookup has already ended when inspection begins.

**Inspection boundary and limits.** FFprobe receives the authorized file as stdin via `-fd 0 fd:`, including MP4s with the `moov` atom after `mdat`. The only allowed protocol is `fd`. The forced MOV demuxer runs with external references and absolute external paths disabled. The child sees no archive path, and its diagnostic stream is discarded. The MP4 reader checks the container, edit list, and sample table through the same handle before starting FFprobe. Limits are 256 MiB input, 8 MiB `moov` payload and per FFprobe allocation, 256 scanned boxes per level, 8,192 packets, and 4 MiB retained subprocess output. Inspection has a five-second budget plus child cleanup, with at most two simultaneous authorized opens per shared media service. The child and its stdout reader are joined on completion and on failure. The FFprobe allocation limit applies per block. Linux and Windows builds still need OS-level resource governance if deployed against untrusted uploads. [FFmpeg fd protocol](https://ffmpeg.org/ffmpeg-protocols.html#fd), [FFmpeg MOV demuxer options](https://ffmpeg.org/ffmpeg-formats.html#mov_002fmp4_002f3gp).

**Supported evidence.** The supported layout is a single-track, unfragmented H.264 MP4 with a standard sample size table and one media-data box. Edits are either absent or a unit-rate media edit with an optional leading empty edit. The demuxed origin and span must corroborate the edit within one movie tick. Packet count must match the sample table and reported frame count. Packet byte extents must fit inside `mdat`. Missing timestamps or durations, non-increasing DTS, discard or corrupt flags, and overlapping presentation intervals fail explicitly. The effective stream start must equal the first presented PTS, and the last packet's presentation interval must end at the stream duration boundary. Negative DTS and B-frame packet order are supported.

**Timestamp and anchor policy.** For time base `b` in seconds per tick, the requested tick is exactly `origin_pts + local_us / (1_000_000 × b)`. The target is the unique packet whose half-open interval `[PTS, PTS + duration)` contains that tick in presentation order. Between distinct presentation timestamps this uses the earlier packet only where its reported duration covers the request. A gap or exclusive end raises `PacketPositionUnrepresentable`. The keyframe is the greatest eligible PTS at or before the target PTS among packets at or before the target in decode order. The frozen `PacketSeekResolution` carries the selected identity, requested local position, stream index, rational time base, origin, stream duration, target and keyframe PTS/DTS, and signed difference in microseconds between the resolved presentation position and the request. Packet timestamps have no capture UTC interpretation.

**Typed failures.** `PacketSeekError` subclasses distinguish an unavailable media resource, mismatched plan, unsupported packet evidence, missing or ambiguous presentation mapping, missing keyframe, unrepresentable position, timeout, limits, and an unavailable or failing FFprobe. The existing access errors `MediaHandleClosed`, `MediaHandleBusy`, and `RecordingChanged` report closed, already borrowed, and detectably changed files. An eligible packet key flag identifies a candidate anchor. Decoded-frame accuracy still depends on the codec and decoder.

**Generated-media verification.** On Windows with FFmpeg/FFprobe 9.1, the two-second zero-origin fast-start and trailing-`moov` fixtures mapped 1,450,000 local µs to target PTS 14,336 and keyframe PTS 10,240 at time base 1/10,240 s. The trailing-`moov` fixture with B-frames and a nonzero origin of 20,480 mapped the same request to target PTS 34,816 and keyframe PTS 30,720. Both targets were 50,000 µs before the request. Independent FFprobe packet output agreed, including target DTS. A variable-spacing fixture mapped 500,000 local µs to PTS 2,048 in an extended packet interval with keyframe PTS 0. In a separate fixture check, the three decoded frames from each of the two reordered fixtures' resolved anchors through the targets matched continuous decode hashes. Increment 3C verifies decoding through the managed handle.

**Focused and POSIX results.** `py -B -m unittest discover -s tests -p test_recording_packet_seek.py -v` passed 12 checks with one POSIX-only skip on Windows. Generated fixture inspections took 62–78 ms per call in that run. Sixteen repeated inspections took 1.235 s with 167 process handles before and after. A separate 16-inspection run of the nonzero-origin fixture used 61,997 bytes of peak Python-traced allocations, excluding FFprobe child memory. Both synthetic cameras finalized and indexed new MP4s in 1.422 s while 28 inspections of an older recording ran, meeting the fixture's eight-second publication window for SYS-3 / VT-1 isolation. Ubuntu WSL passed 31 of 36 applicable packet-seek and file-safety checks, with five cases skipped because FFmpeg and FFprobe were unavailable. The POSIX test detected a modification made to an already-open file. Safe seekable `fd:` support is unverified on Raspberry Pi OS. A runtime without that support fails closed.

**Complete Windows regression.** `py -B -m unittest discover -s tests -v` ran 169 tests in 158.338 s with 167 passing and two POSIX-only skips. Generated fixture inspections took 31–47 ms. Sixteen repeated inspections took 0.704 s and the process handle count stayed at 183. Both synthetic cameras finalized and indexed new recordings in 1.844 s during 41 inspections of an older MP4, with the original recorder processes still running. The physical cameras and December 27 archive were outside this verification. `git diff --check` and a separate whitespace check of the new files passed.

### P2 Phase 2B Increment 3A secure recording access and seek planning

**Interfaces.** The host shares a single `RecordingMediaAccess(catalog, authorize=policy)` per catalog and supplies a trusted request context to `open_recording(SegmentId(...), context)`. The service validates the identity against the configured camera names, calls the policy with the context, identity, and `read_recording` operation, then reserves a slot and consults the catalog. Access requires an explicit `AuthorizationDecision.ALLOW`. Missing context or policy, a policy exception, and an unrecognized policy result all fail closed before recording lookup. The host is responsible for establishing the trusted context.

**Result and ownership.** `OpenedRecording` owns the read-only file and exposes the immutable `MediaDescriptor(identity, media, duration_us, validation, capture, published_utc_us)`. The descriptor retains the indexed capture confidence and provenance, including unknown capture UTC, and carries publication UTC separately. Use a context manager or call the idempotent `close()`. Access to the stream is internal to trusted media code and valid for that context. Two slots per shared service cover in-flight opens and live managed files. Transient ancestor handles close before handoff. File handles and slots are released on failure and context exit. The private catalog lookup selects metadata and opening evidence together and closes its read-only transaction before any MP4 is opened. The opener runs no probes or reconciliation.

**File safety.** The opener derives the finalized path from the selected canonical identity. It rejects links, special files, multiple hard links, and recording components on another volume. An indexed `valid` state must be backed by a usable file snapshot. Volume, file identity, size, and modification time must match the stored evidence, preserving the index policy for ctime-only changes. Repeated path and handle checks verify stability during opening, and the catalog location is checked again before handoff. On Windows, path and handle queries can report different ctime values. The opener compares the shared identity, size, and modification time across both queries and checks each query's full snapshot separately for change.

**Platform scope.** Windows uses single-component `NtCreateFile` opens rooted in held directory handles. It inspects native handle attributes and volume/file IDs and refuses reparse points. Directory handles disallow delete sharing during opening, and the file handle shares read access only. POSIX traverses with directory-relative `os.open`, `O_DIRECTORY`, and `O_NOFOLLOW`, then checks the resulting file descriptor with `fstat`. Unsupported filesystems or missing primitives fail closed. The reader pins the catalog and archive root identity. Camera and finalized directory identity are checked during opening because the index does not store their historical identities. Metadata fingerprints cannot prove bytes are unchanged if relevant metadata and identity are preserved. On POSIX an authorized file remains bound to its inode and another writer with suitable permissions may still change that inode after handoff. [Microsoft NtCreateFile](https://learn.microsoft.com/en-us/windows/win32/api/winternl/nf-winternl-ntcreatefile), [GetFileInformationByHandleEx](https://learn.microsoft.com/windows/win32/api/winbase/nf-winbase-getfileinformationbyhandleex), [FILE_ID_INFO](https://learn.microsoft.com/en-us/windows/desktop/api/winbase/ns-winbase-file_id_info).

**Seek planning.** `plan_seek(descriptor, SeekRequest(domain, position_us))` returns a frozen `SeekPlan(identity, domain, requested_position_us, local_position_us, duration_us, session_media)` for one selected segment. Session-relative positions must fall inside the stored half-open interval and produce a segment offset within the independently supported duration after subtracting the interval start. Segment-relative positions are checked directly against `[0, duration_us)` and can be planned when session offsets are unknown. Both use integer microseconds. When duration and interval disagree, an unrepresentable position raises a typed error. Overlaps require the caller to select one identity. Increment 3B resolves packet PTS and a candidate keyframe from this plan.

**Typed boundary.** `MediaAccessError` subclasses distinguish authorization denial and unavailability (`MediaAuthorizationDenied`, `MediaAuthorizationUnavailable`), absent rows (`RecordingNotIndexed`), ineligible rows or missing media (`RecordingMissing`, `RecordingInvalid`, `RecordingUnverified`), insufficient provenance (`RecordingProvenanceUnavailable`), changed files (`RecordingChanged`), unsafe locations (`UnsafeMediaLocation`), OS failures (`MediaOpenUnavailable`), resource limits (`MediaResourceLimit`), and closed handles (`MediaHandleClosed`). `MediaInternalError` covers unexpected open failures and logs the exception class without storage paths. Catalog exceptions map as follows.

| Catalog exception | Media exception |
| --- | --- |
| `InvalidArgument` | `InvalidMediaIdentity` |
| `CatalogBusy` | `MediaCatalogBusy` |
| `CatalogUnavailable` | `MediaCatalogUnavailable` |
| `CatalogReplaced` | `MediaCatalogReplaced` |
| `CatalogIncompatible` | `MediaCatalogIncompatible` |
| `QueryBudgetExceeded` | `MediaCatalogTimeout` |

`SeekPlanningError` subclasses are `InvalidSeekRequest`, `SeekSelectionRequired`, `SeekOffsetsUnknown`, `SeekOutOfRange`, `SeekPositionUnrepresentable`, and `SeekMediaUnavailable`.

**Focused verification.** The Windows media tests passed 22 checks with one POSIX-only skip. A generated two-second H.264 file opened in 15.43 ms. Replacing it after catalog lookup with a different file of the same size, duration, and modification time raised `RecordingChanged`. A separate sequence of 100 opens took 0.726 s with 171 process handles before and after, and each closed descriptor rejected `fstat`. An exclusive SQLite lock returned `MediaCatalogBusy` in 316.0 ms, and opening succeeded after release. These are fixture measurements. The SQLite timeout and cooperative budget cannot preempt a Windows native lock wait.

**Complete Windows regression.** `py -B -m unittest discover -s tests -v` ran 156 tests in 161.490 s with 155 passing and the POSIX-only leaf-symlink case skipped. Python 3.12.2 used SQLite 3.43.1, FFmpeg/FFprobe 9.1 and MediaMTX 1.23.0. The generated MP4 opened in 5.57 ms, the 100-open run took 0.316 s with 181 process handles before and after, and an exclusive SQLite lock returned the typed busy error in 318.3 ms. In the new loopback test, both cameras finalized and indexed another segment within 1.062 s of the start of observation with the earlier recording handle still open. The test's limit was 8 s and both workers retained their original process launch counts. This supports synthetic SYS-3 / VT-1 isolation. The physical cameras and December 27 archive were outside this test. `git diff --check` passed.

**POSIX verification.** `wsl -d Ubuntu -- python3 -B -m unittest discover -s tests -p test_recording_media.py` passed 22 checks in 0.870 s with one skip for the generated-H.264 fixture because Linux FFmpeg and FFprobe were unavailable. The POSIX parent-link and leaf-link substitutions were rejected. The 100-open trial took 0.205 s and held the observed descriptor count at four. Exclusive SQLite lock contention returned the typed error in 51.4 ms. Raspberry Pi OS and the intended recording volume still need verification.

### P2 Phase 2B Increment 2 session-relative catalog queries

**Implemented.** `query_media(SessionRef(...), MediaInterval(start_us, end_us), page=...)` returns every indexed interval with `media_start_us < end_us` and `media_end_us > start_us` across numeric sequence pages. It preserves all validation states and the stored timing metadata. `inspect_media_coverage(...)` independently groups all intersecting endpoint events before counting candidates and structurally valid candidates. Both responses include evidence for session presence, unknown-offset count, leading or internal sequence holes, reported extent, and advisory index freshness. A valid zero-length window returns an empty result without SQLite work. The reader rejects reversed, negative, non-integer, and out-of-range bounds.

**Coverage and bounds.** `reported` spans have one or more known candidates, including overlapping and nonvalid rows. A span with zero candidates is `uncovered_reported` only inside the observed extent of a known session with no detected sequence or offset uncertainty and an observed-current index. Otherwise it is `indeterminate` with reasons. A gap in the reported timeline does not establish media loss. The 24-hour coverage window and 4,096-intersecting-row projection limit return explicit indeterminate outcomes when exceeded. The reader uses one extra row to detect a candidate overflow and avoids sweeping any incomplete candidate set. The default page contains at most 100 hits or spans and the maximum is 200. Cursor authentication binds operation, camera, session, window and continuation to the pinned reader. Coverage continuation recomputes the original window so intervals active at the resume point contribute to the counts. Each page has its own SQLite read snapshot, and coverage computation runs after closing the SQLite connection.

**Windows contention investigation.** Using SQLite 3.43.1 on a disposable catalog, a local `py -B -` diagnostic timed eight calls each with no writer lock, an independent `BEGIN IMMEDIATE` writer, and an independent `BEGIN EXCLUSIVE` writer in the same process. Idle calls took 0.896–2.041 ms and reserved-lock calls took 0.846–1.172 ms. Under the exclusive lock, the first database read (`PRAGMA application_id`) took 322.045–347.381 ms and the call returned `CatalogBusy` in 322.737–348.507 ms. Connection open took 0.142–0.460 ms, deferred `BEGIN` took 0.002–0.006 ms, and harness setup and cleanup took 0.055–0.124 ms. The application browse statement was never reached. The configured 50 ms SQLite busy timeout and 150 ms cooperative progress-handler budget cannot impose a wall-clock deadline on a native lock wait. No reader-latency change or recorder/writer change was needed for this finding.

**Synthetic scale and concurrency.** The Windows regression fixture used 40,320 metadata rows for two cameras at 30 s per segment. A late-session search returned 201 hits in two pages of 200 and one in 50.6 ms end-to-end across both calls. A 24-hour coverage sweep returned one span in 32.7 ms end-to-end. Its 2,880-row SQL projection and fetch took 12.7 ms when measured separately. `EXPLAIN QUERY PLAN` used the existing camera/session key with no temporary sort. An isolated 4,096-candidate overlap sweep peaked at 990 KiB in Python allocation tracing, excluding the input projection and SQLite memory. Tests verified that a concurrent writer could not split a hit page from its session evidence. Both loopback cameras also continued publishing during the existing held-read drill. All measurements used disposable fixtures on Windows.

**Regression.** `py -B -m unittest discover -s tests -v` passed all 132 tests in 156.967 s with SQLite 3.43.1, FFmpeg/FFprobe 9.1 and MediaMTX 1.23.0. Thirteen new tests cover exact boundaries, overlaps and gaps, sparse and unknown metadata, limits and authenticated continuation, a concurrent writer, typed lock contention, and equivalence after rebuilding an index from generated H.264 media. Existing read-only and synthetic recorder/indexer fault tests passed. `git diff --check` passed.

**Retrieval follow-up.** Increment 3A revalidates the selected file at open time, and Increment 3B maps the planned position onto the selected segment's packet timeline. The December 27 physical-camera archive was outside the retrieval tests.

### P2 Phase 2B Increment 1 read-only recording catalog

**Public interface.** Construct `RecordingCatalog(approved_root, camera_ids=..., status_provider=...)` for an existing local archive outside Git. `get_recording(SegmentId(...))` returns a `Lookup` whose `entry=None` means no indexed row. An indexed `missing`, `invalid`, or `unverified` row remains visible. `list_recordings(camera_id, page=...)`, `list_sessions(camera_id, page=...)`, and `list_segments(SessionRef(...), page=..., offsets="all"|"unknown")` return bounded `Page` results. Recording entries expose structured canonical identity, stored media interval and duration, validation state, capture confidence and provenance, and separately stored publication UTC. Session entries are camera/session references. The catalog observes indexed rows and does not inspect whether the corresponding MP4 can currently be opened.

**SQLite and cursor semantics.** The reader opens the pinned existing database with `mode=ro` and `query_only`, checks the SQLite application ID and schema version, and refuses WAL headers or sidecars before opening SQLite. The reader validates the archive root, index directory, database and journal paths and checks for replacement. It uses one short read transaction per request. The recorder, writer, reconciliation and schema remain unchanged. Pages default to 100 and accept 1–200 entries. The reader fetches at most one extra row to detect continuation. It seeks on session and sequence for camera browsing, session ID for session discovery, and numeric sequence for session browsing. The cursor is authenticated with a per-reader key, scoped to operation, camera, session, and offset filter, and tied to the reader's pinned database. Reopening the reader expires its cursors. Concurrent writes may change later pages. Each page observes its own SQLite snapshot.

**Resource limits and evidence.** Share one catalog per service. It admits at most two concurrent reads, configures a SQLite busy timeout of up to 50 ms, and applies a 150 ms cooperative query budget. Native filesystem or SQLite lock calls can outlast that budget before control returns. Typed errors distinguish lock contention, budget exhaustion, unsafe or unavailable storage, replacement, incompatible data, and invalid arguments or cursors. A supplied in-process status provider is sampled outside read slots and transactions. Its evidence can be observed current, incomplete, or unknown. A standalone reader defaults to unknown freshness. Camera threads remain outside the catalog, and SQLite contention can temporarily delay background index commits.

**Focused Windows evidence.** `py -B -m unittest discover -s tests -p test_recording_catalog.py -v` passed 13 tests in 4.196 s with SQLite 3.43.1. Traversal of 40,320 synthetic rows across two cameras and two sessions per camera took 1.891 s across 202 pages, with at most 200 returned entries per page and exactly-once ordering. `EXPLAIN QUERY PLAN` on the actual lookup and browse statements reported index searches and no temporary sort. The instrumented long SQL statement was interrupted in 156 ms. A separate lock diagnostic confirmed a 50 ms SQLite busy setting, but direct SQLite access under a native Windows exclusive lock took 323.61 ms to return `SQLITE_BUSY`. The catalog returned `CatalogBusy` in 328.4 ms under that lock. These timings describe synthetic Windows fixtures.

**Full Windows regression.** `py -B -m unittest discover -s tests -v` passed 119 tests in 142.454 s with SQLite 3.43.1, FFmpeg/FFprobe 9.1 and MediaMTX 1.23.0. In the added isolation drill, both synthetic H.264 RTSP feeds published during an intentionally held 1.328 s catalog read transaction. After release, the catalog reported a budget error and the background index caught up. This supports synthetic SYS-3 / VT-1 fault isolation. It is not a catalog latency sample or a Raspberry Pi result. `git diff --check` passed. The December 27 physical-camera archive was outside this test.

**Retrieval follow-up.** Increment 2 adds session-relative interval and coverage queries. Catalog presence does not establish current file availability or complete archive coverage. Capture UTC can remain unknown. Target-volume validation, Raspberry Pi performance, and formal V&V remain open.

### P2 Phase 2A Increment 2C independent manifest recovery

**Implemented.** Offline reconciliation previously discarded the entire manifest when a strict whole-session check rejected an overlap. `parse_manifest()` and `parse_manifest_prefix()` retain that strict behavior for timing callers. `recover_manifest_rows()` separately validates complete newline-terminated rows and keys evidence by canonical sequence. It reports unavailable input, rejected rows, ambiguous duplicate claims, incomplete tails, and the first reset sequence. A malformed row with a recognizable canonical name can make another claim for that same sequence ambiguous. Missing sequences and malformed rows leave unrelated evidence intact.

Recovery compares the starts of uniquely supported rows in sequence order. Nondecreasing starts preserve exact offsets across adjacency, overlaps of any size, and forward jumps. A decreasing start marks a reset and withholds offsets from that sequence onward, even if a later start catches up. There is no overlap-size threshold. A row can supply offsets only for the same camera, session and exact finalized segment, after an independent structural probe with duration agreement within 10 ms. The 4 MiB manifest limit and one-session cache remain in use. Existing file-replacement safeguards still govern whether offsets can be attached. In particular, a previously cataloged file with an unknown offset and an existing snapshot does not automatically adopt a possibly stale manifest offset on a subsequent scan. Fresh rebuild equivalence assumes the supplied media and manifests describe the same original recordings.

**Physical-camera archive regression.** On Windows with FFprobe 9.1, copied only the 34 MP4s and two manifests from the December 27 disposable archive into a temporary root. The original SQLite index was read with `mode=ro&immutable=1`. A local `py -B -` harness ran `RecordingIndex.reconcile()` twice, starting with no database in the copy. Both passes returned 34 structurally valid rows. The fresh index matched all 34 live-index identities, paths, durations, and offset pairs, with 34 unique identities and paths and SQLite integrity `ok`. Camera 01 kept ten overlaps and a +383.612 ms jump. Camera 02 kept two overlaps and a +340.911 ms jump. Both retained manifests still failed the strict parser. All 34 capture intervals stayed unknown and all 34 publication timestamps stayed unset in the rebuilt index. The harness took 10.312 s including copies, comparisons, reconciliation and temporary cleanup before the final original hash check. Before-and-after SHA-256 checks matched for all 38 original archive files and for all 36 copied media and manifest files. The cameras were not contacted during this regression.

**Windows regression.** `py -B -m unittest discover -s tests -v` passed all 105 tests in 138.999 s with FFmpeg/FFprobe 9.1 and MediaMTX 1.23.0. The six new tests cover strict parsing, malformed and duplicate rows, missing sequences, an incomplete tail, overlaps and jumps, rewind handling, manifest size bounds, and an idempotent rebuild with generated H.264 media. The updated interruption test verifies that a restarted scan restores supported offsets. Existing tests covered two-camera fault isolation, trusted index registration without a second probe, and stale provenance on replacement. `git diff --check` passed.

**Retrieval implication.** Fresh index recovery now supports the same session-relative evidence as live indexing on the smoke archive. Begin the retrieval contract with explicit overlapping candidates, uncovered intervals, and unknown capture UTC. The archive shows fixture-level media-time discontinuities. Their camera and transport causes, validated UTC mapping, Raspberry Pi behavior and formal V&V remain open.

### P2 Phase 2A Increment 2B live recording index

**Publication and registration.** Recording mode enables indexing by default. `--no-recording-index` disables live registration and startup recovery for the run. Each camera keeps its existing manifest and file-close gate and same-volume rename. After a successful rename, it emits a notification with the canonical path, identity, the relevant completed manifest row, the observed host publication UTC, and the structural probe's duration and file snapshot. Existing targets, staged media, and failed publications emit no event. `register_publication(event)` accepts only evidence that matches the finalized path and file snapshot before and during the catalog write. It reuses the publication probe's H.264 and packet-table checks. Unsupported or changed evidence causes registration to fail and schedules independent reconciliation. Duplicate notifications preserve one row. Validated session-relative offsets are recorded when the manifest row matches the file's segment identity and its duration within 10 ms. UTC capture fields remain unknown until calibrated timing evidence is available.

**Validation and schema.** The recorder and indexer share the parser that checks H.264, positive duration, the declared video packet count, the first key packet, corruption flags, and packet extents within the file. A catalog state of `valid` means these structural MP4 checks passed. The [strict decode procedure](#offline-dts-investigation-and-decode-procedure) can separately verify the full video stream. Schema version 2 stores an internal file snapshot using volume and file identity, size, and modification and change times. This lets startup recovery skip already validated, unchanged files without reprobing them. The version 1 upgrade is transactional. The offline `reconcile()` entry point continues to inspect finalized media independently.

**File replacement and timing.** Reconciliation compares the previous and observed snapshots even when file size and media duration agree. A change to volume, file identity, size, or modification time is reported as a conflict. The row records the observed file's structural state and clears the original capture UTC, publication UTC, and session-relative offsets. Subsequent passes keep those offsets unknown because the retained manifest describes the original recording. The MP4 stays intact. Temporary absence or an unavailable probe keeps the original snapshot available for comparison when no replacement is observed. A change-time-only update preserves timing after structural revalidation when identity, size, and modification time agree. Previously accepted rows without a baseline snapshot lose unsupported provenance on first independent observation. Snapshot checks cannot detect every edit that preserves identity, size, and modification time, or retrospectively identify replacements accepted by older code.

**Queue, recovery and shutdown.** One ingestion-owned daemon opens the database independently of camera startup. Both cameras submit to a shared 64-entry queue with nonblocking enqueue. Overflow drops the newest notification and marks the inventory incomplete. Live notifications are serviced before the next historical unit. `reconciliation_steps(page_size=...)` streams directory entries, pages catalog rows by identity, and yields between units with short transactions outside probes. The daemon defaults to batches of eight units and yields between batches. A local advisory lock in `.index/` serializes scans across index instances. Missing checks begin only after the corresponding camera directory was completely enumerated and each path's absence is confirmed. An already-started historical probe can delay a live database lookup while both recorders continue publishing. An interrupted pass keeps committed rows and starts over on retry, skipping snapshots already known to match. The manifest cache retains at most one session of size-limited evidence.

The worker exposes the reconciliation phase, queued and in-flight registrations, dropped notifications, and errors without opening SQLite. `status.current` requires a complete reconciliation phase and zero queued and in-flight registrations. `status.degraded` describes an incomplete scan or recovery state, so a healthy worker can be busy while the catalog is awaiting a write.

Database errors and unavailable camera directories use the normal 5 s retry delay. Consecutive passes that finish with only unverified files back off from 5 s to 10 s, then double up to 300 s. The scan stays incomplete during the wait. Live work wakes the worker immediately, and newly lost notifications bring recovery forward to the normal delay. Database locks, full-disk errors, corruption, and unavailable directories are reported through sanitized diagnostics. A corrupt database is preserved for operator recovery. After the camera workers finish FFmpeg cleanup and final publication, the supervisor stops scheduling historical work and allows up to 2.5 s for the queue to drain. The daemon may still be finishing its current I/O when the bounded join expires. Finalized files survive and are eligible for the next startup pass or offline reconciliation. The existing camera byte budgets and the index's separate 96 MiB allowance remain in effect. Concurrent disk activity and the existing camera budget overshoot still need target-volume measurements.

**Synthetic verification.** On Windows x64 with Python 3.12.2, SQLite 3.43.1, FFmpeg/FFprobe 9.1 and MediaMTX 1.23.0, the loopback drill used two generated 160×96, 10 fps H.264 feeds with 2 s segments and a two-entry queue. Each camera published at least two segments during a 4.875 s injected hold on one historical probe. Overflow was logged and recovery caught up. A 1.750 s SQLite write lock left both workers publishing, with two additional MP4s indexed within 0.125 s of release. Eight successful trusted registration calls took 5.551–64.856 ms. Instrumentation confirmed one recorder probe and zero additional index probes for the selected normal live segment from each camera. Shutdown took 0.594 s with a corrupt index and 1.313 s with the database locked and one camera retrying. Restart recovered orphaned segments, and reconnection produced an independently indexed camera session. These observations support SYS-3 / VT-1 and NET-3 / VT-2 fault isolation in the synthetic fixture.

In the focused Windows run, `py -B -m unittest discover -s tests -p test_live_recording_index.py -v` passed nine tests in 5.814 s. A 180-file mock archive with batches of four started its worker in 1.07 ms. One enqueue took 24.40 µs and its row appeared after 171.53 ms, including a 150 ms injected hold on the current historical probe. With an isolated four-entry full queue, 10,000 rejected notifications added 1,896 bytes of peak Python allocations measured by `tracemalloc`. This sample excludes whole-process and FFprobe memory. A 60 ms test join budget returned in 78 ms with reconciliation still held and an event queued. On Ubuntu WSL x86-64 with Python 3.12.3 and SQLite 3.45.1, `python3 -B -m unittest discover -s tests -p test_live_recording_index.py -v` passed the same nine focused tests in 3.950 s. See [the focused fixtures](../tests/test_live_recording_index.py) and [RTSP drill](../tests/test_recording_faults.py) for assertions and inputs.

**Original 2B regression.** `py -B -m unittest discover -s tests -v` passed all 93 tests in 130.787 s on Windows. The four recording-budget samples still showed a maximum overshoot of 99,604 bytes at a 30,000-byte per-camera budget. `git diff --check` passed. The verification used generated or mocked inputs and temporary storage throughout.

**Targeted review regression.** The focused Windows command `py -B -m unittest discover -s tests -p '*recording_index.py' -v` passed all 33 tests in 8.456 s with FFmpeg/FFprobe 9.1. Independent FFprobe validation confirmed that two different generated H.264 MP4s could have the same byte size and 2 s duration. Reconciliation reported one conflict and one structurally valid file, cleared the old timing, and preserved the replacement's bytes. Tests also covered an in-place edit whose first probe was unverified, a blocked live registration following a complete scan, three injected transient database failures, and a persistent unverified file with test retry delays of 50, 100, 200, and 200 ms. Live registration continued during the retry wait, a later valid probe restored current status, and shutdown woke the waiting worker.

The full Windows command `py -B -m unittest discover -s tests -v` passed all 99 tests in 132.510 s with FFmpeg/FFprobe 9.1 and MediaMTX 1.23.0. In the two-camera loopback drill, both feeds kept publishing under database corruption, queue overflow and write-lock contention. The monitored trusted live registrations used the recorder's existing probe. The four camera-budget samples still overshot, by as much as 68,723 bytes in this run. `git diff --check` passed. The synthetic evidence supports a supervised physical-camera indexing smoke test on a disposable archive. Physical-camera indexing, Pi behavior, and formal verification remain open.

**Retrieval readiness.** Live inventory can provide stable segment identities and media offsets for retrieval work. Time-range retrieval still needs a policy for unknown capture UTC, cross-session gaps, and validated clock evidence, especially with reordered video. Seven-day retention, physical-camera verification of this increment, and Pi performance remain open.

### P2 Phase 2A Increment 2A offline recording index

**Offline interface.** From the repository root, make `scripts/` available on Python's import path and construct `RecordingIndex(root)` with the existing absolute recording root. The default camera IDs are the two LAVN camera directory names. Use a dedicated local, unsynced volume outside Git with access limited to the operating account. Sync services and mapped network volumes require operator checks. The index uses one `<recording root>/.index/recordings.sqlite3` for both cameras. SQLite `application_id` identifies the LAVN database and `user_version` identifies its schema. Initialization creates the current schema transactionally in an empty database. A foreign or unsupported schema raises `IndexSchemaError`.

The `recordings` table uses `(camera_id, session_id, segment_seq)` as its primary key and makes `relative_path` unique. Rows store media start, end, and duration, nullable capture start/end UTC and publication UTC, confidence, source, issue and provisional flag, codec, size, and validation state. Time values use integer microseconds. Unknown capture UTC stores two SQL NULLs and an issue. An estimate retains its provenance and provisional status. Publication UTC is optional caller evidence and remains distinct from capture UTC. The schema supports `valid`, `missing`, `invalid`, and `unverified` file states.

| Python interface | Contract |
| --- | --- |
| `register_recording(metadata, file_info)` | Accepts the existing `SegmentMetadata` and a `FileInfo` with the canonical finalized root-relative path, optional size/codec, and optional publication time. Rechecks H.264 structure and file size and returns a `RecordingRecord`. Exact retries are idempotent. Path or supported file-fact conflicts raise an error. Existing timing is preserved on repeat registration. |
| `get_recording(camera_id, session_id, segment_seq)` | Returns a `RecordingRecord` by identity or `None`. |
| `list_recordings(camera_id=None, session_id=None)` | Returns all matching states ordered by camera, session, and numeric sequence. |
| `update_recording_timing(segment_id, timing)` | Replaces the existing row's timing with the supplied `RecordingTime`. Supports updates to or from unknown UTC and raises `KeyError` if the segment is absent. |
| `reconcile()` | Inspects only canonical filenames under configured camera `finalized/` directories. Reports scanned and unavailable cameras, valid/invalid/unverified observations, newly missing rows, and conflicts. Use offline with the recorder stopped. |

**Reconciliation.** FFprobe checks the video packet table, including H.264, positive duration, the declared sample count, first key packet, corruption flags, and packet extents. The probe uses the local file protocol and disables external data references. Damaged MP4s are invalid, while unavailable probes and unsafe or inaccessible candidates are unverified. On discovery, a retained `completed.csv` can supply session offsets when its complete rows are consistent and the segment span agrees with the probed duration within 10 ms. Staging media, noncanonical names, file modification times and filename UTC stamps provide no capture-time evidence. Existing accepted offsets and UTC metadata take precedence for unchanged files. The [2B replacement policy](#p2-phase-2a-increment-2b-live-recording-index) applies when the snapshot changes. Reconciliation leaves file contents intact.

**Crash and storage policy.** Probing and directory enumeration run outside write transactions. SQLite uses short per-row transactions with DELETE rollback journaling, full synchronization and a 250 ms default lock timeout. An interrupted run can resume with earlier commits intact. The open index verifies recording-root, index-directory, and database identity. Missing status requires a completed directory scan and a confirming absence check. A missing or unsafe camera directory is reported as unavailable. Directory checks reject links, Windows junctions, and unexpected nested volumes, and file checks reject hard links and detect observed replacements. Run on an access-controlled archive because path checks and separate filesystem and SQLite operations cannot make a mutable filesystem snapshot atomic. Rebuilding from a fresh database recovers inventory and surviving manifest offsets. Preserve a local SQLite backup or retained timing evidence to recover richer metadata.

The configurable index allowance defaults to 96 MiB, separate from the camera budgets. SQLite's main-file page limit uses at most a third of the allowance, leaving space for rollback journaling. Writes are refused when free space is at or below the allowance plus a configurable 64 MiB floor. SQLite lock and storage errors surface to the offline caller. The allowance is enforced through SQLite page limits and a free-space check. The existing recorder budget overshoot remains open.

**Focused verification.** `py -B -m unittest discover -s tests -p test_recording_index.py -v` passed all 18 tests in 1.848 s on Windows with Python 3.12.2, SQLite 3.43.1 and FFmpeg/FFprobe 9.1. The suite indexed a generated 2 s H.264 MP4 and classified its truncated copy as invalid. An abrupt child-process exit left no committed partial row, and reconciliation recovered the orphan. Lock contention, injected storage exhaustion, SQLite page-cap exhaustion, and absent or replaced storage preserved committed inventory. On Ubuntu under WSL x86-64, `python3 -B -m unittest discover -s tests -p test_recording_index.py -v` ran 18 tests in 0.990 s with Python 3.12.3 and SQLite 3.45.1. All 17 non-media tests passed and the generated MP4 test was skipped because FFmpeg and FFprobe were unavailable. See [the index tests](../tests/test_recording_index.py) for exact fixture inputs and assertions.

**Windows regression run.** `py -B -m unittest discover -s tests -v` passed all 83 tests in 100.354 s with FFmpeg/FFprobe 9.1 and MediaMTX 1.23.0. All recording, timing, and synthetic RTSP loopback tests passed. The four loopback capacity samples still showed a maximum 99,604-byte overshoot at a 30,000-byte camera budget. No live-camera or private-recording inputs were used. `git diff --check` passed, and comparison with HEAD confirmed both production recording scripts were unchanged.

**Traceability.** The Increment 2A fixtures established standalone index behavior and support SYS-1 / SYS-2 local storage and future CLP-1 / VT-5 and STO-1 / VT-6 verification. Increment 2B extends this evidence to live synthetic ingestion. Formal V&V, time-range retrieval, seven-day retention, and Raspberry Pi verification remain open.

### P2 Phase 2A Increment 1B active-session metadata on Windows

`py -B -m unittest discover -s tests -v` passed all **65 tests in 105.994 s**, including 11 Increment 1B tests, with FFmpeg/FFprobe 9.1 and MediaMTX 1.23.0. Evidence is in [the metadata tests](../tests/test_recording_metadata.py) and the Windows suite output.

`parse_manifest_prefix()` accepts complete CSV rows in a growing manifest and skips an unfinished tail row. It validates the completed sequence and timeline. `parse_manifest_row()` remains available for a single row. A CSV row describes media offsets. The caller supplies a `PublishedSegment` with the row and the probed duration only after the existing recorder publication gate succeeds.

`estimate_finalized_segment()` always preserves the published segment's identity, offsets, and duration. With sufficient evidence, its confidence is `server_estimated` with `provisional_progress` provenance. It requires a paced observation window covering the interval, agreement between manifest span and probed duration, and a `PresentationMatch` that independently pairs a progress report with the presentation endpoint of the corresponding packet. Missing, late, reordered, or discontinuous evidence inside the local window can leave UTC unknown. Passage of time or the segment number cannot substitute for a packet match. Unbounded capture-time uncertainty is represented by a null uncertainty value.

The same segment can be reevaluated when observations arrive. `TerminalEvidence` can confirm the estimate as `reconciled_progress` when the observations connect to the actual last finalized segment and agree with terminal progress. A conflicting endpoint on that connected timeline can change the result to `unknown`. A missing terminal report, sampling gap, or later clock break leaves an already supported local estimate provisional. These outcomes do not remove published files or invalidate independently supported segments. The original closed-session `estimate_session()` path remains available.

**Synthetic evidence.** With FFmpeg/FFprobe 9.1 on Windows, a paced 96×64 H.264 fixture at 10 fps used the existing publication gate with a 2 s segmentation target and 1.5 s keyframes. At 4.600 s of FFmpeg media progress in the focused run, segment 1 covering **3.000–4.500 s** was already published while FFmpeg was still running. The fixture matched a progress report to an independently probed endpoint at **3.100 s**, using the one-output-frame-per-packet relationship of this no-B-frame input. At normal completion, terminal progress and the manifest agreed at **6.300 s**, confirming the prior estimate. In a separate forced FFmpeg exit, both published MP4s survived without `progress=end`, the next file stayed staged, and the supported interval stayed provisional.

Deterministic tests also cover disconnect and reconnect evidence, late progress, local clock jumps and resets, B-frame-style clock mismatch, an isolated duration mismatch, and independent windows in a long session. The earlier real B-frame fixture still rejects the progress-to-CSV mapping. The fixture's packet correspondence and tolerances do not establish a general live RTSP method or exact camera capture UTC.

**Timing follow-up.** Live estimation still needs trustworthy packet association and a validated timing policy on the deployed FFmpeg build, particularly for reordered video. Until that evidence exists, the index can register safely published files with unknown UTC. These tests support future CLP-1 / VT-5 and STO-1 / VT-6 work without establishing formal compliance.

### P2 Phase 2A Increment 1 synthetic timing experiments on Windows

`py -B -m unittest discover -s tests -v` passed all **54 tests in 94.878 s**, including **17 new metadata tests** and the existing MediaMTX 1.23.0 loopback tests. Evidence is in [the fixture and assertions](../tests/test_recording_metadata.py) and the Windows suite output.

The experiments used FFmpeg and FFprobe 9.1 with generated 96×64 H.264 at 10 fps. Each copied video through the segment muxer into MP4 with `-reset_timestamps 1`, `-segment_list_type csv`, and `-progress pipe:1` at 0.5 s intervals. The 66 s offline case used the production 30 s target and a 1.6 s keyframe interval. The shorter paced cases used `-re`, a 2 s target, and a 1.5 s keyframe interval. The harness took UTC and monotonic observations when each complete progress block arrived. FFprobe separately inspected MP4 durations and local packet PTS/DTS.

| Fixture | Observed timing | Model result |
| --- | --- | --- |
| Fast offline, no B-frames | 66.000 s of media in 0.063 s elapsed in the focused run. The sole progress block ended at 66.000 s, matching the CSV end. Segment durations were 30.400, 30.400, and 5.200 s. The first packet in each MP4 had local PTS/DTS zero, even when its CSV start was nonzero. | `unknown`. Media-time agreement alone supplied no paced clock anchor. |
| Paced, no B-frames | Terminal progress and CSV end agreed at 6.300 s. FFprobe durations were 3.000, 1.500, 1.500, and 0.300 s. Between the first and last progress observations, media advanced 5.300 s, host UTC advanced 5.196 s, and the monotonic clock advanced 5.203 s in the focused run. | `server_estimated` under the fixture tolerances. The first usable progress observation provided a server-output clock anchor. |
| New paced session, graceful `q` | Fresh CSV and packet timelines started at zero. The focused run ended with a 1.100 s tail and agreeing terminal progress/CSV end at 4.100 s. Short-tail duration varies with when FFmpeg handles the quit request. | `server_estimated` with its own observations. Old-session progress was rejected. |
| Paced, two B-frames | Terminal progress was 6.100 s and CSV end was 6.500 s, a 400 ms mismatch. The first CSV interval was 3.200 s and FFprobe reported 3.000 s of media. Later MP4s began at PTS zero with negative DTS. | `unknown`. The experiment rejects a universal progress-to-CSV mapping under these muxer options. |

The model checks a closed session's sequence, CSV spans against actual probed durations, terminal media clock agreement, and progress versus both monotonic elapsed time and UTC. The test policy requires at least three progress blocks spanning at least 1 s, with tolerances of 10 ms for media agreement, 50 ms for UTC-versus-monotonic drift, and 250 ms for media-versus-monotonic pacing. These are fixture settings. Missing evidence, unexpected resets, clock jumps, and non-real-time processing leave the UTC interval unknown. A caller can explicitly request a lower-confidence `legacy_estimated` interval from the session creation stamp and a validated manifest row. Steady buffering can pass the pacing checks, so capture-time uncertainty stays unknown. Host timestamps are observations of FFmpeg output, and UTC file publication remains a separate event for a future recorder integration.

These timing-model checks established the closed-session baseline for future CLP-1 / VT-5 and STO-1 / VT-6 work. Increment 1B adds the separate active-session path described above. Calibration on live RTSP and Raspberry Pi OS remains outstanding.

### December 25, 2026 physical-camera recovery tests on Windows

The Windows development laptop recorded two physical Tapo C120 cameras concurrently over RTSP/TCP `/stream1`. One camera was power-cycled per run, with one run per camera. All times are local. The operator recorded the power events, and the other times come from the ingestion log.

| Event | Evidence source | Camera 01 power-cycle run | Camera 02 power-cycle run |
| --- | --- | --- | --- |
| Ingestion started | Application log | 19:28:15.764 | 19:41:56.828 |
| Both cameras initially streaming | Application log | 19:28:18.134 | 19:41:59.226 |
| Power disconnected from the camera under test | Manual observation | 19:31:26.511 | 19:42:52.138 |
| Camera under test logged unavailable | Application log | 19:31:33.478 | 19:42:58.027 |
| Power restored to the camera under test | Manual observation | 19:32:16.898 | 19:43:25.381 |
| Camera under test logged streaming again | Application log | 19:32:41.567 | 19:43:49.155 |
| Ingestion stopped gracefully | Application log | 19:32:59.120 | 19:44:04.340 |

| Measured interval | Camera 01 | Camera 02 |
| --- | ---: | ---: |
| Power disconnect to unavailable log | 6.967 s | 5.889 s |
| Power disconnect to power restoration | 50.387 s | 33.243 s |
| Power restoration to streaming log | 24.669 s | 23.774 s |

**Observed outcomes.** In both runs, the affected camera's progress stalled, the watchdog triggered an automatic retry, and the camera resumed streaming without an application restart. Camera 02 continued reporting frame progress during Camera 01's outage, and Camera 01 did the same during Camera 02's outage. One finalized post-recovery MP4 from each affected camera passed the [strict FFmpeg decode check](#offline-dts-investigation-and-decode-procedure) with exit code `0`. Both runs ended in graceful application shutdown.

**Verification limits.** Power removal to the unavailable log exceeded the blueprint's 5 s loss-report target in both runs. The log follows worker cleanup, and the watchdog measures time since the last advancing frame report. The loss-report acceptance definition still needs confirmation. Both cameras logged resumed streaming within 30 s of manual power restoration. RTSP port 554 reachability was unmeasured, so camera boot and software reconnection time cannot be separated. Peer frame counters kept advancing, and their finalized archives still need a gap and timestamp-continuity review. The Windows runs provide functional evidence for SYS-3 / VT-1 and NET-3 / VT-2. Formal verification and Raspberry Pi 5 recovery testing remain open.

### First physical-camera recording trial on Windows

On **December 25, 2026**, the Windows development laptop recorded two physical Tapo C120s concurrently using RTSP/TCP `/stream1`. The run lasted approximately **7 min 52 s**, from **18:02:14 to 18:10:05 local time**. Both streams advanced throughout the run. The ingestion logs showed zero camera restarts or storage pauses, and the service reported a graceful shutdown.

| Camera | Finalized MP4s | Archive size | Frames decoded in the subsequent offline check |
| --- | ---: | ---: | ---: |
| LAVN-Camera-01 | 16 | 27.52 MiB | 9,416 |
| LAVN-Camera-02 | 16 | 41.92 MiB | 9,415 |

Camera 01's first segment was H.264 at **2560×1440**, lasted **30.076844 s**, had a reported average rate of approximately **19.95 fps**, and was **1,862,322 bytes**. This trial partially demonstrates SYS-3 / VT-1 concurrent recording on Windows. NET-1 stays open because the primary resolution differs from the specified 1920×1080. The trial did not measure sustained real-time delivery or packet loss, and neither camera was physically interrupted.

### Offline DTS investigation and decode procedure

**Observed.** FFprobe 9.1 inspected the video packets in all 32 finalized files and decoded-frame timestamps in early, middle, and final segments from each camera. Stored packet PTS and DTS were strictly increasing, with no missing, duplicate, or backward timestamps. Every segment started on a keyframe at PTS/DTS zero with a **1/90,000 s** time base. All 32 files decoded end to end with FFmpeg 9.1, with zero decoder errors or frame-count mismatches. Two seeks in each of the six representative files returned the requested five frames. A three-segment stream-copy assembly per camera also passed, with strictly increasing output DTS in the in-memory MP4s.

**Cause of the warning.** The earlier `ffmpeg -v error -i "PATH_TO_RECORDING.mp4" -f null -` check reproduced the DTS messages in all six representative clips. On Camera 01's first clip, the default decoded-frame output used a 1/20 s clock and rounded input ticks 49,500–49,508 to the same output tick, 11. The null muxer reported `11 >= 11`. Keeping the demuxer time base removed the warnings on the same clips. The stored timestamps remained ordered and the decoder reported no errors. The evidence supports leaving the recorder and the existing files as they are.

Use this strict decode check for finalized recordings:

```text
ffmpeg -nostdin -v error -xerror -err_detect explode -i "PATH_TO_RECORDING.mp4" -map 0:v:0 -fps_mode:v passthrough -enc_time_base:v demux -f null -
```

The command avoids the default decoded-frame-to-null timestamp rounding and preserves the recorded cadence for the decode check. Exit code `0` means FFmpeg completed the check successfully. Uninterrupted recording, real-time frame delivery, network packet loss, and correct wall-clock timing require separate evidence. Production publication checks the packet table and file structure, without decoding every frame or explicitly checking timestamp ordering. [Recording publication code](../scripts/recording.py)

**Unresolved cadence.** The representative median timestamp interval was approximately **50 ms**. Across the archive, intervals ranged from **one 90 kHz tick** to approximately **488 ms**. The stored spacing could cause brief holds and bursts during playback. Playback smoothness and whether the uneven timing originated at the camera, during RTP handling, or during MP4 writing remain unverified.

### Phase 1B recording resilience checks on Windows

On Windows x64, `py -B -m unittest discover -s tests -v` passed **37 tests in 76.925 s** with FFmpeg and FFprobe 9.1 and MediaMTX 1.23.0 on PATH. The loopback fixture uses two FFmpeg H.264 publishers at 160×96 and 10 fps with 1 s keyframes and a 200 kb/s encoder target. It overrides the segment target to 2 s and leaves the production 1 s capacity check and 4 s steady-state watchdog in place. A TCP relay blocks delivery to one recorder without closing its socket. The suite uses temporary directories and no camera settings.

- **SYS-3 / NET-3, synthetic:** The peer published after the affected feed disconnected, stalled, raised a simulated publication permission error, and had its FFmpeg child killed after rollover. The peer kept its original process. Publisher relaunch to a new finalized file took **5.500 s**, and relay cutoff to the stall retry log took **6.515 s**, including cleanup before logging. Both are single loopback observations. The service restarted with unique session IDs. SHA-256 checks preserved the archive byte for byte, 26 pre-restart and four post-restart MP4s decoded end to end, and unconfirmed old tails stayed staged.
- **Shutdown:** Native Ctrl+C was generated only in the service's private Windows console. Windows SIGTERM used Python signal delivery into the installed handler. Both exited cleanly. The file-based test verified graceful FFmpeg quit published the active segment, and the loopback test verified forced termination left the unconfirmed tail staged.
- **Publication and storage faults:** A truncated MP4 with an intact header and first packet stayed staged. Unit tests covered missing directories, the shared free-space floor, and injected filesystem and FFmpeg disk-full errors. Permission failure was also injected during the loopback run.
- **STO-1 capacity guard, synthetic:** In four camera samples across two service runs, the 30,000-byte per-camera budgets reached **97,305 and 129,604 bytes**, and the 80,000-byte budgets reached **139,442 and 139,454 bytes**. Maximum observed overshoot was **99,604 bytes** against a 100,000-byte fixture ceiling. Counts include staged and finalized data and manifests after shutdown. Each camera logged the pause and launched only once during its run, including 5.1 s of observation after both paused. Buffering and finalization can affect overshoot. Treat the result as a fixture observation, not a portable upper bound or a retention result.

Evidence is in [the RTSP fault tests](../tests/test_recording_faults.py), [the recording tests](../tests/test_recording.py), and the Windows suite output. These were synthetic tests. The later physical-camera trial is documented above. Pi OS, POSIX signal delivery, actual disk exhaustion, and formal V&V remain untested.

### Phase 1A recording checks on Windows

With FFmpeg and FFprobe 9.1 on PATH, `py -B -m unittest discover -s tests -v` passed all 31 tests. The suite included the existing ingestion tests, new recording mocks and storage tests, and two real FFmpeg tests with local generated media:

- **Concurrent recording:** Two workers each stream-copied a 66 s, 96×64 H.264 test input with a 4 s keyframe interval. Each published three MP4 files of **32.0 s, 28.0 s, and 6.0 s**. All six decoded end to end with FFmpeg, and FFprobe confirmed H.264 and 96×64 for each.
- **Graceful stop:** A separate paced 6 s source showed the active file stayed outside `finalized/` before stop. The worker then published one shorter MP4 that decoded end to end.

The smoke tests substituted local inputs for RTSP. They did not exercise physical cameras, real network recovery, Raspberry Pi OS, or formal VT-2, VT-5, or VT-6.

### Reliability hardening checks on Windows

| Check | Reported result | Evidence and limits |
| --- | --- | --- |
| SYS-3 / NET-3 unit tests | **17 passed, zero failures** in 1.113 s using `py -B -m unittest discover -s tests -v`. | [Tracked tests](../tests/test_ingest_cameras.py) cover reader initialization, startup and pipe failure, child launch and exit, initial and stalled progress, bounded cleanup, retry and cancellation, signal handling, and isolation of a retrying camera from its healthy peer. These tests use mocks and synthetic inputs. |
| Local subprocess smoke test | **Passed.** Two real local Python child processes were reaped and both progress pipes closed. One child reported progress before cancellation. The other exercised an injected reader startup failure. | A temporary Windows harness substituted local child processes for FFmpeg. The hardening task output reported both cases. This test exercised OS process and pipe cleanup without RTSP traffic. |

The hardening task also reported passing `--help` checks for both ingestion and probe CLIs. That task's checks were Windows-only and used no physical cameras. The later live recording trial is documented above.

### Historical camera and RTSP tests before hardening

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
- **Capture independent of inference:** Recording uses the existing compressed video path and adds no RTSP subscription. A future bounded detection branch should prefer the newest frame and skip stale frames without blocking capture.
- **Detection source is open:** A 640×360 secondary feed may reduce per-frame decode/model-input cost relative to the primary, but adds a subscription and WLAN traffic if primary capture runs concurrently. Sampling the primary avoids another session but entails primary decoding and possibly resizing. Compare accuracy, Pi CPU/temperature, and end-to-end freshness before choosing. The detection input remains **5 ± 1 fps** as the test baseline, with a proposed configurable target of 5 fps by default. A raw ~20 fps secondary feed is not a decimated model input.
- **Blueprint not revised:** The observed 2560×1440 primary is not the specified 1920×1080 profile. Investigate whether 1080p can be configured and verified on the cameras; if not, take any profile or requirement change through team review. Downscaling locally would change the output but not prove that camera transport delivered the specified profile, and would add processing cost. Also review overlapping prototype labels in the blueprint: Table 1 allocates NET-2/NET-3 to P2, while Table 4 groups them under P1/VT-2. Track by requirement and test ID.
- **Keep diagnostics local and sanitized:** The scripts avoid printing raw FFmpeg error text or credentialed URLs. Local process inspection may still expose child command arguments to sufficiently privileged users. A more informative but sanitized diagnostic channel is a proposed improvement, not current behavior.

## 5. Requirements Verification

| Requirement / test | Baseline | Current evidence and status |
| --- | --- | --- |
| SYS-3 / VT-1 | Concurrent streams from at least two wireless ONVIF cameras over the local WLAN | **Partially demonstrated:** both physical primary RTSP feeds recorded concurrently on Windows, and the healthy camera continued reporting frame progress in each power-cycle run. Peer archive continuity, ONVIF discovery, operation without external services, and the target Pi remain unverified. |
| NET-1 / VT-2 | 1920×1080 primary, 20 ± 2 fps, ≤1% sustained packet loss | **Open:** live recordings were 2560×1440. The reported file rate is media metadata. Sustained delivery and packet loss remain unmeasured. |
| NET-2 / VT-2 | Decimated detection input at 5 ± 1 fps per VT-2 | **Partially demonstrated:** the Increment 1A application fixture admitted 50 distinct frames per camera in a 10 s Windows synthetic window. Target hardware, sustained camera input, and formal verification remain open. |
| NET-3 / VT-2 | Re-establish a lost stream within 30 s | **Partially demonstrated on Windows:** both physical cameras recovered automatically. Manual power restoration to the streaming log took 24.669 s and 23.774 s. Power removal to the unavailable log took 6.967 s and 5.889 s, exceeding the separate 5 s loss-report target in both runs. The loss-report acceptance definition, RTSP reachability timing, and Pi 5 behavior remain open. |
| SYS-4, DET-3 / VT-4; DET-1 / VT-3 | Selectable models through a common adapter; default-model benchmark. Table 4 summarizes ≥90% true positives; Table 1 includes a ±5% expression. | **Deferred:** implement/test default and alternative models without engine changes; confirm benchmark acceptance interpretation before formal sign-off. §4 specifies 100 pre-labeled clips. |
| CLP-1 / VT-5; STO-1 / VT-6 | 2 ± 1-minute event clips including pre-roll; seven-day rolling retention within stated tolerance | **Partially demonstrated:** live MP4 publication and offline adjacent-segment assembly succeeded. Phase 2D exercises rolling publication-age cleanup in a disposable Windows archive. Event clips, pre-roll, production age semantics, and target-volume budget overshoot validation remain open. |
| SYS-1, SYS-2, SEC-2 / VT-8 | On-prem processing/storage, no video sent to internet-hosted services, authenticated dashboard | **Partially demonstrated:** a disposable application session gated same-origin HLS, exact and whole-camera recording access, and scoped durable inbox snapshots. Audited fixture sockets stayed on loopback. Target deployment egress and production authentication remain open. |
| SYS-5 / VT-9 | Both live dashboard feeds within 5 s | **Partially demonstrated:** the Increment 1A timing gate passed with both 1080p feeds advancing at 594 ms on the warm Windows Live entry. The separate cold HLS observation was 4.969 s. Physical cameras and target-platform capacity remain open. |
| SYS-6 / VT-7; SYS-7 / VAL-1 | Event notification within 30 s of confirmation; setup within 5 min and integrated residential workflow | **Partially demonstrated for SYS-6:** all five authorized fixture events passed the enforced gate at 344–812 ms. Residential setup and integrated validation remain open. |

## 6. Current Repository State

**Implementation baseline for this handoff.** Phase 3E Increment 1 builds on the separately committed Phase 3D notification checkpoint at `1c0fff8`. The application tests use temporary archives and event stores, synthetic publishers, and disposable browser profiles.

```text
LAVN/
  .env.example                     # tracked names/template only
  .gitignore
  .vscode/settings.json
  AGENTS.md
  README.md
  requirements.txt
  experiments/
    authorized_live/
    live_hls/
    live_loopback/
  docs/
    _ELEC490_Group1_ProjectBlueprint.pdf
    DEVELOPMENT_HANDOFF.md
    CHANGELOG.md
  scripts/
    camera_config.py
    probe_cameras.py
    ingest_cameras.py
    recording.py
    retention_planning.py
    retention_maintenance.py
    recording_deletion.py
    recording_metadata.py
    recording_index.py
    live_recording_index.py
    recording_catalog.py
    recording_media.py
    recording_packet_seek.py
    recording_decoder.py
    recording_http.py
    recording_http_ui/
    live_hls.py
    _recording_media_process.py
    _recording_media_windows.py
  tests/
    test_ingest_cameras.py
    test_recording.py
    test_retention_planning.py
    test_retention_maintenance.py
    test_recording_deletion.py
    test_recording_faults.py
    test_recording_metadata.py
    test_recording_index.py
    test_live_recording_index.py
    test_recording_catalog.py
    test_recording_media_queries.py
    test_recording_media.py
    test_recording_packet_seek.py
    test_recording_decoder.py
    test_recording_http.py
    test_live_hls_http.py
    test_authorized_live_integration.py
    test_live_transport_comparison.py
    test_live_loopback.py
    recording_http_browser.mjs
```

The local `.env`, `.venv/`, and Python caches are ignored; `recordings/` is also excluded by policy. Provide the existing private camera settings separately on the Pi, not through Git. Install FFmpeg and FFprobe on PATH (on Raspberry Pi OS: `sudo apt install ffmpeg`). With the target virtual environment activated:

```text
python -m pip install -r requirements.txt
python scripts/probe_cameras.py --stream stream2
python scripts/probe_cameras.py --stream stream1 --duration 60
python scripts/ingest_cameras.py --stream stream1
```

The 60 s primary probe and continuous primary run are proposed for Pi bring-up. Stop the foreground supervisor with Ctrl+C, or send SIGTERM on Raspberry Pi OS. The unit-test command is in the [README](../README.md#run-the-unit-tests).

## 7. Problems and Unresolved Questions

- Can both C120s produce a native 1080p primary profile without sacrificing acceptable cadence or reliability? Are both profiles stable when opened together on each camera?
- Verify playback smoothness and trace the source of uneven frame spacing. The offline DTS diagnosis establishes output-clock rounding as the cause of the warning without locating the origin of the stored cadence.
- Why did the live secondary probes omit the timestamp-derived rate: incomplete timestamps, out-of-order values, or another validation condition? The retained output does not distinguish these cases. Use a sanitized instrumented test if the timestamp behavior matters.
- Define “sustained packet loss” operationally before VT-2: specify capture point, denominator, time window, and whether the metric counts TCP retransmissions or another agreed network-layer event. Report transport retransmission, visible frame gaps, and application outages separately; none can be inferred from an average FPS.
- Confirm the acceptance definition for the 5 s loss report. In the next recovery drill, record when RTSP port 554 becomes reachable and compare that with the first advancing-video log. Check the healthy camera's finalized archive across each outage for gaps and timestamp continuity.
- Evaluate false-stall risk from keyframe wait, buffering, jitter, or slow reconnects; FFmpeg progress is sampled, not a per-frame arrival timestamp. Current generic errors cannot distinguish many authentication, network, and media failures. Confirm the restart/shutdown path on Raspberry Pi OS.
- Verify on the Pi that signal-driven shutdown reaps both FFmpeg children. The CLI reports a failure if it cannot confirm cleanup, and bounded waits cannot guarantee an OS-level process exit.
- Repeat limit and missing-volume checks on the intended recording volume. The **99,604-byte** maximum observed overshoot is acceptable temporarily for supervised development with headroom. It is not a proven maximum and must be addressed or bounded before STO-1 / VT-6 verification. Unpublished tails and manifests consume storage until manually reviewed.
- Check actual Pi resources, bitrate, usable storage capacity, and write endurance before promising retention. The blueprint's storage sizing assumes approximately 2 Mb/s per primary stream; present camera bitrate is unmeasured. Define retention/deletion behavior and crash-safe segment finalization before enabling unattended writes.
- Decide what ONVIF functionality is required in the shipped product versus tested for VT-1, and how offline/local-only operation, access control, and notification delivery will be verified.

## 8. Recommended Next Development Steps

| Priority | Task and dependency | Proposed acceptance evidence |
| --- | --- | --- |
| 1 | Verify a thin Tauri desktop shell against the disposable application after toolchain approval. | Exercise WebView2 HLS for both marked feeds, same-origin sign-in and revocation, window lifecycle, and layout at representative desktop sizes. Keep the React and Python integration boundary unchanged during the trial. |
| 2 | Deploy on the Raspberry Pi 5 and verify physical recovery and model profiles. | Check camera profiles, ONVIF discovery, 1080p and inference capacity, and POSIX SIGTERM cleanup. Measure useful detection throughput with recording active before choosing production model settings. Agree on the VT-2 loss method and outage protocol. Measure sustained cadence and loss against 18–22 fps and ≤1%, record RTSP reachability and first advancing video, and check peer archive continuity. Evaluate the 5 s loss-report target separately from the 30 s recovery criterion. |
| 3 | Verify retention capacity and relay isolation on the target. | Measure actual bitrate, usable storage, buffered and staged growth, and write endurance. Establish operating headroom and validate least-privilege deployment. Evaluate safe POSIX deletion and power-loss recovery on disposable target storage as separate work before any production activation or formal VT-6. |
| 4 | Revisit source timing when authorized camera and target testing are available. | Characterize sender clock and exposure-to-encoder delay with a synchronized optical reference. Use a packet audit hook or trace only if a capture-time requirement justifies it. |
| 5 | Build event clips, authentication, notifications, and dashboard features as upstream interfaces stabilize. | Execute VT-5 through VT-9 as applicable, the model benchmark, and VAL-1. Demonstrate offline core operation and keep captured video on premises. |

**Next milestone.** Establish desktop runtime feasibility with a thin Tauri shell and WebView2 using the existing synthetic application fixture. Continue to use NanoDet as the provisional experimental selection and YOLOX-S as a reference. The formal NET-2 baseline remains 5 ± 1 fps. Raspberry Pi inference, storage behavior and process isolation, physical-camera recovery, formal detection accuracy and security verification remain open.
