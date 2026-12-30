# LAVN — Engineering Change Log

This is the chronological record of **completed** engineering changes to LAVN. Codex and other contributors must follow the documentation policy in the repository root `AGENTS.md`.

- **This file records change history.** For the latest implementation status, verification matrix, unresolved questions, and next tasks, see [`DEVELOPMENT_HANDOFF.md`](DEVELOPMENT_HANDOFF.md).
- Add **one dated entry per completed implementation task**, rather than an entry for every edited file or command. Keep entries newest-first under **Completed Changes**; never erase older entries.
- For every entry, distinguish tests actually run from proposed tests. Include requirement IDs where applicable. Never include `.env` values, camera credentials, token-bearing URLs, or private video.
- Git commit IDs may be added after an explicitly authorized commit, but are not required for the entry itself.

## Completed Changes

### 2026-12-30 — Compare CPU runtimes for the pinned YOLOX-S model

- **Files.** Updated `experiments/yolox_adapter.py`, `experiments/run_yolox_trial.py`, `tests/test_yolox_adapter.py`, `tests/test_yolox_loopback.py` and the development handoff. ONNX Runtime CPU 1.23.2 is an explicit experimental selection. OpenCV DNN remains the default. Both use the same verified FP32 weights, image handling, confidence and suppression, host lifecycle and 800 ms result limit.
- **Evidence.** Both backends found the two expected people and produced no findings on the empty fixture. All delivered box edges matched and no raw score crossed the confidence threshold. In matched 60 s live Windows windows, OpenCV produced zero current results on either camera. ONNX Runtime produced 139 and 140 current results with median forwards of 406 ms versus 844 ms for OpenCV. Both ONNX Runtime inputs admitted 300 frames. Both runtimes exercised independent recording, indexing, strict export decoding, authenticated playback and source recovery. The [handoff](DEVELOPMENT_HANDOFF.md#p3-phase-3b-increment-2a-matched-cpu-inference-runtime-comparison) includes the per-camera measurements, resource samples, complete dependency pins and reproduction commands.
- **Verification.** The pre-change index gate passed in 5.346 s. Default discovery passed 279/310 with 31 declared skips. Both opt-in synthetic suites passed (11/11 adapter and 13/13 detector). The existing OpenCV live performance assertion failed again. A new fault-injection test initially queried the wrong telemetry key. The corrected functional rerun passed 8/8, including initialization failure, malformed output, generation, and equivalence checks.
- **Traceability and follow-up.** Increment 2A is a PARTIAL PASS. RC-7 failed the target of 300 current results per camera in 60 s. Retain ONNX Runtime for controlled comparisons and evaluate one lighter or quantized candidate in a separate increment. Formal NET-2 / VT-2, DET-1 / VT-3, DET-3 / VT-4, SEC-2 / VT-8 and Raspberry Pi performance remain open. Increment 2 and RM-7 remain PARTIAL PASS.

### 2026-12-30 — Benchmark the first real YOLOX-S adapter

- **Files.** Added `experiments/yolox_adapter.py`, `experiments/run_yolox_trial.py`, `tests/test_yolox_adapter.py` and `tests/test_yolox_loopback.py`. Updated the development handoff and changelog.
- **Decision and evidence.** Bound the pinned OpenCV Zoo FP32 artifact through the existing trusted registry and used an isolated OpenCV DNN CPU runtime. Both predeclared public-image person detections and the empty scene matched the independent reference. Single and dual Windows host trials showed that the forward pass dominated service time. In the dual live run, both hosts completed 65 forwards in 60 seconds and neither returned a current result at 800 ms. Detector admission remained at 5.00 and 4.95 fps. Each recorder indexed two segments during inference, and both passed authenticated historical range retrieval and strict H.264 export validation.
- **Verification.** The unchanged pre-change archive gate passed in 5.433 s. The final YOLOX runtime suite passed six tests and the synthetic adapter suite passed 11. The default Windows regression passed 278 of 307 in 358.077 s with 29 declared skips, including five new model opt-ins. The mixed-rate detector case observed 8.83 fps during overlapping regression activity and passed on an isolated repeat at 10.0 fps. The actual-model loopback failed only its current-person condition after verifying recording, playback and source recovery. Syntax, whitespace, production-scope and fixture cleanup checks passed.
- **Traceability and follow-up.** P3 Phase 3B Increment 2 is a PARTIAL PASS for Windows feasibility. The five-current-results/s target failed for both cameras. Prioritize one scoped CPU performance correction and repeat the matched recording and inference benchmark. Formal NET-2 / VT-2, DET-1 / VT-3, DET-3 / VT-4, physical cameras and Raspberry Pi performance remain open. Production capture UTC stays unknown and RM-7 remains PARTIAL PASS.

### 2026-12-29 — Verify the common model adapter and lifecycle with trusted fixtures

- **Files.** Added `experiments/model_adapter.py` and `tests/test_model_adapter.py`. Updated the development handoff and changelog.
- **Decision and evidence.** A trusted registry selects immutable model specifications and validated settings. Per-camera workers consume the existing latest-frame slots and validate bounded results with host-controlled provenance. In the 60 s repeat, the RGB object fixture admitted 599 frames and completed 240 results with 358 input replacements. The gray8 label fixture completed all 120 admitted frames. Decoder reconnection and an induced adapter failure preserved both recorder launches and authorized retrieval.
- **Verification.** The unchanged pre-change index gate passed in 4.910 s. The model suite passed ten deterministic cases with one opt-in skip in 0.591 s, and the final opt-in run passed 11 in 93.668 s. The unchanged opt-in detector suite passed 13 in 254.509 s. Focused recording, indexing and playback checks passed 52 tests. The full Windows regression passed 276 of 300 in 309.835 s with 24 declared skips. Syntax and whitespace checks passed.
- **Traceability and follow-up.** MA-1 through MA-10 pass for Windows synthetic feasibility under the experimental SYS-4 / DET-3 adapter contract. Start P3 Phase 3B Increment 2 with a real default model and benchmark. Preserve NET-2, unknown production capture UTC and the RM-7 PARTIAL PASS. Formal V&V, physical cameras and Raspberry Pi capacity remain open.

### 2026-12-29 — Generalize experimental detector input profiles

- **Files.** Updated `experiments/detector_input.py`, `tests/test_detector_input.py`, and the development documentation.
- **Decision and evidence.** Added immutable 1–20 fps gray8 and packed RGB24 profiles, bounded frame sizes and period-aware selection, host pacing and health deadlines. The approved 5 ± 1 fps baseline stays in place. Two authorized 1080p20 sources delivered 120 gray8 samples at 2 fps and 599 RGB24 samples near 10 fps over 60 s while both recorders published and indexed. Generated 7 fps selection yielded 6.667 fps because a 20 fps source advances in 50 ms ticks.
- **Verification.** The unchanged pre-change index gate passed one test in 4.754 s. Focused detector tests passed 11 with two opt-in skips in 1.437 s. Both opt-in cases and all focused detector tests passed in 256.853 s. The focused live-index and HTTP playback suites passed 34 tests, and the full Windows regression passed 266 of 289 in 297.760 s with 23 declared skips. Syntax, whitespace and detector cleanup checks passed.
- **Traceability and follow-up.** CF-1 through CF-10 pass for Windows synthetic feasibility. The next bounded increment is P3 Phase 3B Increment 1, Common Model Adapter Contract and Lifecycle Feasibility, under the proposed direct-inference direction. Formal VT-2, physical cameras and Raspberry Pi capacity remain open. RM-7 remains PARTIAL PASS and production capture UTC stays unknown.

### 2026-12-29 — Verify bounded detector frame sampling with two synthetic feeds

- **Files.** Added `experiments/detector_input.py` and `tests/test_detector_input.py` and updated the development handoff and changelog.
- **Decision and evidence.** Independently decode each authorized disposable source, select distinct frames by presentation time, and hand off one provisional 320 × 180 gray8 frame per camera. The two 1080p20 feeds delivered 4.8–5.1 valid fps in consecutive 10-second windows while recording and indexing. The slow consumer retrieved ten of 60 admitted frames in 12 s with 49 unread replacements. Decoder-only failure and source reconnect preserved peer operation.
- **Verification.** Default detector tests passed five with one opt-in skip in 0.331 s. Both opt-in trials passed six tests, in 169.113 and 168.341 s. Focused live-index, historical HTTP and live HLS HTTP suites passed 13, 14 and seven tests respectively. The full Windows regression passed 260 of 282 in 309.435 s with 22 declared skips. Syntax, whitespace and fixture cleanup checks passed.
- **Traceability and follow-up.** DI-1 through DI-10 pass for Windows synthetic feasibility supporting NET-2. Prototype standalone Tier-1 motion scoring next. Formal VT-2, physical-camera behavior and Raspberry Pi capacity remain open. RM-7 remains PARTIAL PASS and production capture UTC stays unknown.

### 2026-12-29 — Verify conditional packet timing associations

- **Files.** Added `tests/test_packet_timing.py`, added a post-inspection test hook to `tests/test_capture_timing.py`, and updated the development handoff and changelog.
- **Decision and evidence.** Exact H.264 VCL evidence joined 97 live 1080p20 input dumps to finalized packets and independent source markers within observed windows. The generated matrix matched 183 of 276 source-file packets and withheld the rest as ambiguous. The reordered live dump was invalidated. The reconnect recorder published and indexed after its observer overflowed. FFmpeg 9.1 produced no pre-mux statistics in stream copy, so capture UTC remains unknown.
- **Verification.** Metadata passed 32 tests in 27.201 s. The original capture-timing suite passed five in 99.707 s with the final fixture hook and its live test enabled. The packet-timing default suite passed seven with one opt-in skip in 11.935 s. The opt-in run passed eight in 113.563 s. The full Windows regression passed 255 of 276 in 303.999 s with 21 declared skips. Tracked and new-file whitespace checks passed. The handoff records the individual PT-1 through PT-10 verdicts, resource costs and timing distributions.
- **Traceability and follow-up.** PASS for synthetic feasibility. Close Windows-only timing investigation and move next to P3 detector-input and frame-sampling feasibility. Further source-clock and packet-observation work depends on authorized camera and Raspberry Pi tests. RM-7 remains PARTIAL PASS. Formal STO-1 / VT-6, applicable security verification, and production clock and retention-age policy remain open.

### 2026-12-29 — Evaluate capture-UTC evidence with marked synthetic recordings

- **Files.** Added `tests/test_capture_timing.py` and updated the development handoff and changelog.
- **Decision and evidence.** Observe bounded complete progress blocks and independently recover pre-encode frame IDs from finalized MP4 packets and decoded PTS. The 98.890 s Windows loopback run matched 2,636 frames across seven segments. Both recorders published and indexed during capture. The first recorder reconnected into a new session while the peer continued. Some CSV spans exceeded the measured media duration, including 800 ms at CFR startup. Progress did not identify its corresponding packet in any live configuration. Capture UTC stayed unknown in SQLite.
- **Verification.** Metadata regression passed 32 tests in 27.092 s. The focused run passed three deterministic tests, one generated-media test and one opt-in two-camera timing trial in 99.814 s. The full Windows regression passed 248 of 268 tests in 273.502 s with 20 declared skips. Tracked and new-file whitespace checks passed. See the handoff for fixture settings, residual distributions and CT-1 through CT-10.
- **Traceability and follow-up.** PASS for synthetic feasibility under CT-1 through CT-10, supporting local recording work toward CLP-1 / VT-5 and STO-1 / VT-6. Evaluate session-scoped packet observations, then characterize camera clock and exposure timing on the target. RM-7 remains PARTIAL PASS. Production clock and age policy, capacity headroom, safe POSIX deletion, Raspberry Pi tests and formal V&V remain open.

### 2026-12-29 — Schedule retention and recover camera budget in disposable Windows archives

- **Files.** Added `scripts/retention_maintenance.py` and `tests/test_retention_maintenance.py`. Extended the existing planner, deletion component and Windows helper with bounded finalized selection, journal inspection, typed contention and an archive lease. Updated the recorder guard and supervision to support a fixture-only budget recovery hook.
- **Decision.** Preserve the full inventory's completeness contract and select live candidates by publication age and current finalized-file evidence. Recover a camera's existing intent before selecting new work, rotate the first camera and back off on transient contention. Keep normal recorder and HTTP startup free of automatic maintenance.
- **Evidence.** Mandatory native gate passed 19 of 21 tests, with two declared skips and no WinError 6. Full Windows regression passed 244 of 263 in 285.715 s with 19 skips. All focused and applicable live reruns passed with their declared skips. The 11-test opt-in scheduler run passed in 31.805 s. Both recorders kept indexing and HLS kept rendering while the scheduler removed 105,057 logical bytes and deferred an open reader. The pressured camera overshot its allocation by 87,457 B before pausing, then restarted in a fresh session after reclamation and two headroom checks. The peer kept its initial launch. Syntax and whitespace checks passed.
- **Traceability.** RM-1 through RM-12 are recorded in the handoff. Overall PARTIAL PASS because observed writes can overshoot the capacity threshold and shared-floor behavior was simulated. Production age-policy approval, capture-UTC calibration, target storage and Raspberry Pi validation, safe POSIX deletion, power-loss durability, and formal STO-1 / VT-6 remain open.

### 2026-12-29 — Recoverably remove a selected recording from a disposable archive

- **Files.** Added `scripts/recording_deletion.py` and disposable deletion and recovery tests. Extended the existing Windows helper with handle-based no-overwrite rename and removal. Added an archive-scoped managed-reader reservation in `scripts/recording_media.py`, mapped its busy outcome in the existing HTTP adapter, and extended `scripts/retention_planning.py` with index and quarantine evidence.
- **Decision.** Revalidate the authorized target and its publication age before journaling and moving it. Use one bounded journal slot per camera and a same-volume quarantine. Conditionally mark the exact v2 row missing before removing the verified file. Preserve parked media when recovery is ambiguous. No service entry point enables deletion.
- **Verification.** RD-1 through RD-10 passed in the Windows NTFS fixture. Focused deletion passed 19 of 21 tests, including abrupt-process recovery. Media and retention checks passed with platform skips. The separately enabled two-recorder and browser test passed in 15.389 s, preserving unrelated historical access and continued indexing. The final full suite passed 235 of 252 tests in 273.673 s with 17 declared skips. Syntax and whitespace checks passed.
- **Traceability.** STO-1 / VT-6 remain open. The existing pause guard still counts parked media and the journal. Prototype bounded live selection, retry and capacity-guard interaction on disposable archives before enabling automation. Production age semantics, power-loss durability and Raspberry Pi verification remain deferred.

### 2026-12-29 — Plan recording retention and capacity without modifying the archive

- **Files.** Added `scripts/retention_planning.py` and focused and opt-in tests in `tests/test_retention_planning.py`. Extended the Windows native helper with handle-relative directory enumeration and metadata opens. Updated the handoff with the inventory and capacity contracts.
- **Policy.** Report logical bytes for indexed and unconfirmed finalized media, stage data, manifests, index files and unexpected storage. Plan only provisional expiration of valid finalized files with a matching snapshot and sufficient publication evidence. Use the seven-day STO-1 target as the default. Capacity pressure leaves the age threshold intact and reports insufficient headroom when applicable.
- **Verification.** RT-1 through RT-10 passed within the Windows development scope. The focused suite passed 13 of 15 tests with two declared skips, including unavailable Windows symlink creation. The junction and hard-link checks passed. The scale run observed 40,320 recordings in 14.609 s with at most 200 rows per page and 12 returned candidates. The opt-in two-recorder test passed and each camera added four valid indexed recordings. The full Windows run passed 216 of 231 tests in 286.658 s with 15 declared skips. Syntax and whitespace checks passed.
- **Follow-up.** The pause guard's measured maximum overshoot in this run was 77,457 bytes. Safe deletion coordination, index consistency, the production age policy, and target storage and Pi verification remain open. The next increment should validate a recoverable file/index transition in disposable fixtures before enabling deletion.

### 2026-12-28 — Audit relay credentials and reader isolation

- **Files.** Updated `scripts/recording_http.py` to recheck live authorization before committing protected responses. Updated the authorized-live and recorder fixtures to pass the disposable recorder password over their existing private stdin pipe. Added `tests/test_relay_isolation_audit.py` and deterministic expiry, eviction, and in-flight revocation checks in `tests/test_live_hls_http.py`.
- **Findings.** Both relay reader credentials permit RTSP and HLS on both configured paths. A fresh private HLS reference permits same-path media retrieval without a second credential check. Browser-facing references and development credentials received 401 at the relay. Fixture process checks still found the corresponding RTSP credentials in the publisher and recorder FFmpeg arguments. The Pi isolation plan and limits are in the handoff.
- **Verification.** RI-1 through RI-8 passed in the Windows synthetic scope. Seven focused HTTP tests, the installed-relay audit, and two authorized browser cases passed. The isolated full run passed 203 of 216 tests in 186.451 s with 13 declared skips. An earlier concurrent run reported a catalog traversal error. The focused catalog retest and full rerun passed. JavaScript syntax and whitespace checks passed. The separate WHEP LV-8 check reproduced six Chromium UDP sockets outside loopback.
- **Traceability.** All 14 starts met the synthetic SYS-5 feasibility threshold, with a higher post-idle median than 3B. Both NET-3 synthetic recoveries completed within 30 s, and independent recorder publication, indexing and authorized historical range delivery passed. Resume the remaining P2 requirements. Pi deployment isolation and formal SYS-1 / SYS-2 / SEC-2 / VT-8 verification remain deferred.

### 2026-12-28 — Authorize camera-scoped low-latency HLS over loopback

- **Files.** Added `scripts/live_hls.py`, `experiments/authorized_live/`, and focused live HTTP and Windows browser integration tests. Extended `scripts/recording_http.py` and reused the existing HLS player and synthetic fixture helpers. Synchronized the historical HTTP handle-count test with worker cleanup and updated the handoff.
- **Decision.** Gate every live HLS request on the local development session and an explicit whole-camera grant. Protect the MediaMTX relay with disposable path-scoped credentials and substitute camera-scoped references for relay sessions. Limit upstream time, response size, and concurrency so historical playback retains worker and recording-handle capacity.
- **Verification.** LA-1 through LA-12 passed for the synthetic Windows fixture. Five live HTTP and 14 historical HTTP tests passed. Both authorized live integration tests and the final direct-relay and exact-recording smoke test passed. The full Windows regression passed 201 of 213 tests in 213.901 s with 12 declared skips. All six legacy comparison tests passed. The unchanged WHEP LV-8 test reproduced its six non-loopback Chromium UDP sockets. JavaScript syntax and whitespace checks passed.
- **Feasibility.** All 14 authenticated starts met the five-second SYS-5 threshold, including three starts following idle muxer shutdown. The two feeds averaged 20.04 and 20.08 presented fps over 61.39 s while 31 and 32 valid MP4s were indexed. The NET-3 synthetic recovery times were 1.678 s and 1.800 s, with an uninterrupted peer and passing loopback socket snapshots.
- **Follow-up.** WHEP LV-8, production relay and credential isolation, formal SEC-2 and target hardware verification remain open. The next increment is a process-isolation check with disposable streams.

### 2026-12-28 — Isolate Chromium socket activity and compare low-latency HLS

- **Files.** Added the disposable page in `experiments/live_hls/` and comparison harness in `tests/test_live_transport_comparison.py`. Updated the development handoff.
- **Decision.** Keep the WHEP experiment and strict socket assertion intact. Compare Chromium controls and HLS using classified process socket snapshots. Use the installed MediaMTX hls.js asset and compressed synthetic RTSP feeds in the HLS experiment. Record first rendered frames separately from content age.
- **Feasibility.** PASS for the Windows loopback comparison, LC-1 through LC-10. All ten warm HLS trials rendered both feeds within 5 s, with a 0.349 s median and a 4.746 s maximum. The first trial started the on-demand muxers. Each camera added 31 valid indexed recordings with and without live viewing. Both changed source markers rendered within 4.21 s of publisher relaunch. The HLS socket snapshots were clear. Chromium opened six wildcard network-service UDP sockets only during the WHEP control and closed them after peer shutdown. WHEP LV-8 remains failed.
- **Verification.** Windows regression passed 196 of 206 tests with ten declared skips. All six comparison tests passed with opt-in enabled. The pre-encode host-clock marker corrected a startup-origin error in the initial WHEP freshness measurement. JavaScript syntax and tracked and new-file whitespace checks passed.
- **Traceability and follow-up.** Prefer low-latency HLS provisionally. Retain SYS-5 / VT-9 and NET-3 / VT-2 thresholds. Prototype camera-scoped HLS request authorization next. Physical-camera NET-1 transport testing, production SEC-2 / VT-8, and Raspberry Pi verification remain open.

### 2026-12-28 — Measure synthetic concurrent live viewing over loopback WHEP

- **Files.** Added the disposable page and DevTools bridge in `experiments/live_loopback/` and its opt-in Windows harness in `tests/test_live_loopback.py`. Synchronized the existing historical browser test with its initial sign-in reset and updated the development handoff.
- **Decision.** Use installed MediaMTX to deliver existing compressed H.264 paths to a browser over ICE/TCP while retaining independent RTSP/TCP recorder readers. Test startup and recovery using rendered frame callbacks and changed source markers. Verify server bindings and browser sockets separately.
- **Feasibility.** Partial pass. The last startup series met the five-second target in all ten warm trials, with a 0.896 s median and a 3.183 s maximum. Each camera added 31 validated indexed files in both timed recording windows. The isolated recovery retest reached new browser frames in 1.673 s and 1.607 s with no unaffected recorder restart. Chromium auxiliary non-loopback UDP sockets failed the strict listener audit. The relay, viewer, and negotiated media stayed on loopback TCP.
- **Regression.** The final Windows suite passed 194 of 200 tests in 185.368 s with six declared skips. The historical Chrome test passed after the initial sign-in reset was awaited. JavaScript syntax and whitespace checks passed. Compare low-latency HLS with the same listener audit and startup threshold before selecting a delivery transport for deployment.
- **Traceability.** Synthetic SYS-5 / VT-9 startup and NET-3 / VT-2 recovery use the blueprint thresholds. NET-1 evidence covers the fixture's resolution and cadence. Sustained packet loss, physical cameras, Raspberry Pi capacity, and formal verification remain open.

### 2026-12-28 — Browse authorized recording sessions and segments

- **Files.** Extended `scripts/recording_http.py`, the HTML and JavaScript in `scripts/recording_http_ui/`, `tests/test_recording_http.py`, and `tests/recording_http_browser.mjs`. Updated the development handoff.
- **Decision.** Add camera-to-session and session-to-segment navigation using the catalog for whole-camera grants and bounded approved-identity lookups for exact grants. Scope HTTP continuation cursors to the service, operation, camera, session, and configured grant. Clear obsolete playback and metadata on navigation, and handle expired sessions and temporary failures in the browser.
- **Verification.** The 14 focused tests passed, including Chrome navigation, both pagers, playback and seeking, simulated 503 retry, and 401 reauthentication. The full Windows suite passed 193 of 196 tests in 186.410 s with three POSIX-only skips. Both MediaMTX feeds finalized and indexed new recordings in 1.062 s during a held partial HTTP response. Whitespace and JavaScript syntax checks passed.
- **Traceability and follow-up.** Supports local historical browsing under SYS-1 / SYS-2. Formal SEC-2 / VT-8 and live-streaming verification remain open. Raspberry Pi verification is deferred until its power supply is available.

### 2026-12-28 — Deliver authorized MP4 recordings to a local browser

- **Files.** Added `scripts/recording_http.py`, the assets in `scripts/recording_http_ui/`, `tests/test_recording_http.py`, and `tests/recording_http_browser.mjs`. Extended `tests/test_recording_faults.py` with an HTTP transfer isolation drill and updated the development handoff.
- **Decision.** Bind HTTP to loopback, exchange a development token for a local browser session, and enforce trusted camera and recording grants before discovery or media access. Reuse the read-only catalog and authorized handles for native MP4 browsing and bounded single-range delivery.
- **Verification.** Windows passed 189 of 192 tests in 185.164 s with three POSIX-only skips. The two previously timing-sensitive tests passed. Chrome played, paused, sought and resumed a generated H.264 recording, with 401 before authorization and 206 after. Twenty range transfers took 0.265 s with 213 process handles before and after. Both loopback cameras published and indexed in 1.375 s during a partial HTTP response. Tracked and new-file whitespace checks passed.
- **Traceability and follow-up.** Supports Windows development evidence for SYS-1 / SYS-2 and synthetic SYS-3 / VT-1 isolation. Formal SEC-2 / VT-8, production authentication, and deployment remain open. Raspberry Pi verification is deferred until its power supply is available.

### 2026-12-28 — Verify exact decoded targets through authorized recording handles

- **Files.** Added `scripts/recording_decoder.py`, `scripts/_recording_media_process.py`, and `tests/test_recording_decoder.py`. Updated `scripts/recording_packet_seek.py` to bind issued evidence to its originating open and share the bounded child runner. Extended `tests/test_recording_faults.py` with decoder isolation and updated the development handoff.
- **Decision.** Pass the authorized descriptor to FFmpeg, floor the exact segment-relative keyframe time to microseconds for input seeking, and require exact decoded anchor and target timestamps before returning SHA-256 frame evidence. An absolute seek that exits zero with no frames fails explicitly. The caller retains the managed file through bounded child execution, cursor restoration, and snapshot verification.
- **Verification.** The serial Windows suite passed 178 of 181 tests in 180.806 s with three POSIX-only skips. Two existing timing fixtures failed on the first run and passed on the rerun. Generated targets matched continuous-decode hashes, including both 30.030 s stream-copy segments. Sixteen decodes took 0.843 s with 178 process handles before and after. Both loopback cameras published and indexed new MP4s in 1.407 s during ten decodes. Ubuntu WSL passed 37 focused tests with ten FFmpeg-dependent skips. Tracked and new-file whitespace checks passed.
- **Traceability and follow-up.** Supports SYS-1 / SYS-2 local access and synthetic SYS-3 / VT-1 recorder and indexer isolation. No capture, storage, catalog, or schema changes. Verify the decoder on Raspberry Pi OS with the intended FFmpeg build, recording volume, and concurrent synthetic ingest load.

### 2026-12-28 — Resolve packet timestamps and preceding keyframes on authorized recordings

- **Files.** Added `scripts/recording_packet_seek.py` and `tests/test_recording_packet_seek.py`. Extended `scripts/recording_media.py` with an exclusive, position-restoring borrow and per-open seek-plan binding. Expanded `tests/test_recording_faults.py` to repeatedly inspect an older recording while both loopback cameras publish and index. Updated the development handoff.
- **Decision.** Feed the authorized descriptor to FFprobe with the seekable `fd:` protocol and bound probe input, output, sample count, and execution. Select the containing presentation interval and the greatest preceding keyframe PTS that also precedes the target in decode order. Reject unsupported edits, ambiguous intervals, uncovered requests, and changed file metadata.
- **Verification.** The full Windows run passed 167 of 169 tests in 158.338 s with two POSIX-only skips. Generated fixtures covered zero and nonzero origins, B-frame reordering, variable timing, both metadata layouts, and matching decode hashes from candidate anchors. Sixteen inspections took 0.704 s with 183 process handles before and after. Both loopback cameras published and indexed new MP4s in 1.844 s during 41 inspections. Ubuntu WSL passed 31 checks with five FFmpeg-dependent skips. Tracked and new-file whitespace checks passed.
- **Traceability and follow-up.** Supports local media access under SYS-1 / SYS-2 and synthetic isolation under SYS-3 / VT-1. The recorder, catalog APIs, index writer, and SQLite v2 schema are unchanged. Next verify one decoder path using the managed descriptor, including support on Raspberry Pi OS.

### 2026-12-28 — Authorize local recording access and plan segment-relative seeks

- **Files.** Added `scripts/recording_media.py`, `scripts/_recording_media_windows.py`, and `tests/test_recording_media.py`. Extended `scripts/recording_catalog.py` with a private snapshot lookup and `tests/test_recording_faults.py` with a held-media isolation drill. Updated the development handoff.
- **Decision.** Require the host's explicit policy decision before catalog lookup. Return a managed read-only handle after handle-relative traversal and verification against the stored file snapshot. A shared service holds up to two media resources. The seek planner uses exact half-open integer microsecond bounds for one selected segment. The SQLite v2 schema and recorder/index writer are unchanged.
- **Verification.** Windows ran 156 tests in 161.490 s with 155 passing and one POSIX-only skip. The generated H.264 open took 5.57 ms and rejected a same-size, same-duration replacement. One hundred opens took 0.316 s with 181 process handles before and after. An exclusive lock returned typed busy in 318.3 ms, and both loopback cameras finalized and indexed new files in 1.062 s with an earlier MP4 held open. Ubuntu WSL passed 22 focused tests and skipped the generated-media fixture because Linux FFmpeg and FFprobe were unavailable. `git diff --check` passed.
- **Traceability and follow-up.** Supports local access under SYS-1 / SYS-2 and synthetic two-camera isolation under SYS-3 / VT-1. Increment 3B will map local offsets to packet timestamps and seekable keyframes. Raspberry Pi OS and the target recording volume still need verification. All Increment 3A evidence uses disposable fixtures.

### 2026-12-27 — Query session-relative recording intervals and coverage

- **Files.** Extended `scripts/recording_catalog.py`, added `tests/test_recording_media_queries.py`, and updated the development handoff and changelog.
- **Decision.** Keep exact half-open offsets and all matching states within a camera session. Report overlaps by counting active intervals, classify unestablished coverage as indeterminate, and bound coverage windows, candidate lists, and keyset pages. The schema and writer remain unchanged.
- **Windows verification.** All 132 tests passed in 156.967 s with SQLite 3.43.1, FFmpeg/FFprobe 9.1 and MediaMTX 1.23.0. On a 40,320-row fixture, a 24-hour coverage call took 32.7 ms end-to-end and its projection took 12.7 ms separately. The 4,096-candidate sweep used 990 KiB of traced Python allocations, excluding its input rows and SQLite memory. `git diff --check` passed.
- **Contention.** Eight exclusive-lock trials returned typed busy errors in 322.737–348.507 ms. The first SQLite read consumed nearly all the delay. The cooperative statement budget cannot preempt the native wait. The recorder and writer fault tests maintained synthetic two-camera isolation under SYS-3 / VT-1.
- **Follow-up.** Supports local catalog access under SYS-1 / SYS-2. Secure media opening and segment-local seeking come next. Capture-UTC retrieval, current file availability checks and Pi performance remain open.

### 2026-12-27 — Add a read-only recording catalog for identity browsing

- **Files.** Added `scripts/recording_catalog.py` and `tests/test_recording_catalog.py`, extended `tests/test_recording_faults.py`, and updated the development handoff and changelog.
- **Decision.** Add a dedicated reader for existing SQLite v2 rollback databases. Exact lookup and bounded camera, session, and segment pages expose canonical identities and stored timing evidence. Authenticated keyset cursors bind scope to the pinned reader. No recorder or index writer changes.
- **Evidence.** All 119 Windows tests passed in 142.454 s with FFmpeg/FFprobe 9.1 and MediaMTX 1.23.0. A synthetic 40,320-row catalog traversed in 202 pages with a maximum of 200 returned entries. Both loopback cameras published during an intentionally held 1.328 s read. The 50 ms SQLite busy setting did not cap native Windows lock latency. `git diff --check` passed.
- **Traceability and follow-up.** Supports local access under SYS-1 / SYS-2 and synthetic SYS-3 / VT-1 fault isolation. Session-relative queries, current file availability checks, capture-UTC retrieval and target-hardware verification remain open.

### 2026-12-27 — Recover recording offsets from independent manifest rows

- **Files.** Updated `scripts/recording_metadata.py`, `scripts/recording_index.py`, their test modules, and the development documentation.
- **Decision.** Preserve strict whole-session timing validation. Offline reconciliation uses complete canonical rows keyed by sequence, with independent media-duration agreement within 10 ms. It withholds duplicate claims and the suffix beginning at a decreasing start. It preserves exact offsets across gaps and overlaps without generating UTC. Recorder and schema interfaces remain unchanged.
- **Physical archive regression.** On a temporary copy of the December 27 smoke archive, two reconciliation passes each found 34 valid rows. All 34 original identities, paths, durations and media offset pairs matched. Both overlap/jump patterns survived, UTC fields stayed unset, and no duplicates appeared. SHA-256 checks confirmed that all 38 original archive files were unchanged.
- **Windows validation.** `py -B -m unittest discover -s tests -v` passed all 105 tests in 138.999 s with FFmpeg/FFprobe 9.1 and MediaMTX 1.23.0. This includes six new tests, a strengthened interrupted-recovery test, and the existing recorder and live-index fault tests. `git diff --check` passed.
- **Traceability and follow-up.** Supports local inventory under SYS-1 / SYS-2 and the recording foundations for CLP-1 / VT-5 and STO-1 / VT-6. Retrieval work can define overlap, uncovered interval and unknown-UTC behavior. Clock calibration, Raspberry Pi verification and formal V&V remain open.

### 2026-12-26 — Correct live index provenance, status, and retries

- **Files.** Updated `scripts/recording_index.py`, `scripts/live_recording_index.py`, their test modules, and the development documentation. Preserved the recorder, ingestion supervisor, queue capacity, schema version, and shutdown budget.
- **Provenance.** Reconciliation now compares the saved snapshot before merging file facts. A replacement clears capture UTC, publication UTC, and session offsets, and reports a conflict alongside the observed structural state. Temporary absence keeps the prior snapshot for later comparison. A change-time-only update can retain timing after structural revalidation when the file identity, size, and modification time agree.
- **Status and retries.** Track queue depth and the registration in progress so reconciliation can be complete while the catalog is still catching up. Keep the normal retry for transient storage or database errors. Space out consecutive file-only unverified results up to five minutes while continuing to service live registrations.
- **Focused validation.** All 33 index tests passed on Windows in 8.456 s with FFmpeg/FFprobe 9.1. A real same-size, same-duration H.264 replacement kept its original bytes and received fresh structural classification and unknown timing. Deterministic tests held a registration, recovered from three transient failures, exercised capped retries and file recovery, and shut down while waiting to retry.
- **Full regression.** `py -B -m unittest discover -s tests -v` passed all 99 tests in 132.510 s on Windows with FFmpeg/FFprobe 9.1 and MediaMTX 1.23.0. Two-camera loopback fault tests and `git diff --check` passed. The observed recorder-budget overshoot remains open.
- **Traceability and follow-up.** Continues SYS-1 / SYS-2 local storage and synthetic SYS-3 / VT-1 and NET-3 / VT-2 failure isolation. Snapshot metadata can miss edits preserving file identity, size, and modification time. Physical-camera smoke testing, Pi verification, and formal V&V remain open.

### 2026-12-26 — Index finalized recordings during ingestion

- **Files.** Added `scripts/live_recording_index.py` and `tests/test_live_recording_index.py`. Updated `scripts/recording.py`, `scripts/recording_index.py`, `scripts/ingest_cameras.py`, `tests/test_recording.py`, `tests/test_recording_faults.py`, the README, and the development handoff.
- **Decision.** Enqueue only after the existing atomic publication. The background indexer reuses structural evidence, retains unknown capture UTC, and prioritizes live notifications between reconciliation units. A bounded queue, scan lock, and bounded shutdown keep metadata work off the camera path. Schema version 2 migrates existing rows and stores a snapshot so startup recovery can skip unchanged MP4s.
- **Synthetic evidence.** Two local RTSP feeds kept publishing through database corruption, a held historical probe, queue overflow, and a SQLite lock. Recovery indexed missed files, and a reconnect created a separately indexed session. The selected live segments needed no second FFprobe. Eight successful registration calls took 5.551–64.856 ms. Catch-up after a 1.750 s lock took 0.125 s. See the handoff for sample conditions, notification latency, memory and shutdown measurements.
- **Validation.** `py -B -m unittest discover -s tests -v` passed all 93 tests in 130.787 s on Windows with FFmpeg/FFprobe 9.1 and MediaMTX 1.23.0. The nine focused live-index tests passed on Ubuntu WSL in 3.950 s. `git diff --check` passed.
- **Follow-up.** Supports SYS-1 / SYS-2 local storage and synthetic SYS-3 / VT-1 and NET-3 / VT-2 fault isolation. Time-range retrieval needs a policy for unknown UTC and validated live clock evidence. CLP-1 / VT-5, STO-1 / VT-6, the observed recorder budget overshoot, and Raspberry Pi verification remain open.

### 2026-12-25 — Add the offline SQLite recording index

- **Files.** Added `scripts/recording_index.py` and `tests/test_recording_index.py`. Updated the development handoff and this changelog.
- **Decision.** Use a versioned SQLite catalog for both cameras on the private recording volume. A camera/session/sequence key and a unique root-relative path preserve inventory identity. Nullable UTC intervals let registration succeed before timing evidence arrives. Use short rollback-journal transactions and a separate configurable metadata allowance.
- **Reconciliation.** Inspect finalized MP4s and rebuild missing rows from filenames, structural FFprobe validation, and usable retained manifests. Keep accepted timing evidence, report conflicts and unavailable volumes, and leave video files intact.
- **Focused validation.** All 18 index tests passed on Windows in 1.848 s with FFmpeg/FFprobe 9.1, including generated MP4 and truncation checks. Ubuntu WSL passed 17 of 18 in 0.990 s, with the generated MP4 test skipped because FFmpeg and FFprobe were unavailable. Crash rollback, orphan recovery, concurrent two-camera registration, missing-volume handling, and lock and storage errors were exercised with temporary archives.
- **Regression validation.** On Windows, `py -B -m unittest discover -s tests -v` passed all 83 tests in 100.354 s with FFmpeg/FFprobe 9.1 and MediaMTX 1.23.0. `git diff --check` passed. Both production recording scripts match HEAD.
- **Traceability and follow-up.** Supports SYS-1 / SYS-2 local storage and provides foundations for CLP-1 / VT-5 and STO-1 / VT-6. Increment 2B will connect registration after publication and verify that index failures cannot block either recorder. Time-range retrieval, retention, the recorder budget overshoot, Raspberry Pi verification, and formal V&V remain open.

### 2026-12-25 — Model timestamps for finalized recordings during active sessions

- **Files.** Updated `scripts/recording_metadata.py`, `tests/test_recording_metadata.py`, the handoff, and this changelog.
- **Decision.** Validate complete manifest prefixes separately from publication. Evaluate caller-confirmed finalized segments with local progress observations and an independently matched presentation timestamp. Keep unsupported UTC unknown, mark supported active estimates provisional, and reconcile against a connected terminal record. Preserve the existing closed-session estimator and recorder.
- **Synthetic evidence.** The existing publication gate exposed a completed MP4 before FFmpeg exited. Normal completion confirmed the provisional interval. A forced FFmpeg exit left published MP4s intact and the unfinished tail staged without a terminal record. Deterministic tests covered reconnects, local clock faults, late evidence, and timing disagreement.
- **Validation.** `py -B -m unittest discover -s tests -v` passed all 65 tests in 105.994 s on Windows with FFmpeg/FFprobe 9.1 and MediaMTX 1.23.0.
- **Follow-up.** This increment supports segment inventory for future SQLite integration. Live RTSP packet association, capture UTC uncertainty, Raspberry Pi OS behavior, and CLP-1 / VT-5 and STO-1 / VT-6 verification remain open.

### 2026-12-25 — Model recording timestamps and test FFmpeg clock alignment

- **Files.** Added `scripts/recording_metadata.py` and `tests/test_recording_metadata.py`. Updated this changelog and the handoff.
- **Decision.** Validate completed CSV rows and whole progress blocks in a standalone model. Return a server-side UTC estimate only when a closed session's media clock and paced host observations agree. Keep a separate opt-in legacy estimate and an explicit unknown result. The production recording pipeline remains unchanged.
- **Synthetic evidence.** On Windows with FFmpeg/FFprobe 9.1, paced no-B-frame fixtures aligned with the CSV, including a short final segment after graceful quit. A 66 s offline fixture had matching media endpoints without a usable server clock anchor. A paced B-frame fixture ended at 6.100 s in progress and 6.500 s in the CSV, so the mapper rejected the clock relationship.
- **Validation.** `py -B -m unittest discover -s tests -v` passed all 54 tests in 94.878 s with FFmpeg/FFprobe 9.1 and MediaMTX 1.23.0. The suite used temporary generated media and loopback fixtures.
- **Traceability and follow-up.** This is groundwork for CLP-1 / VT-5 and STO-1 / VT-6. Approve live timing evidence and unknown-time handling before index integration. Camera capture UTC, live RTSP timing calibration, Pi portability results, SQLite, retrieval, and retention remain open.

### 2026-12-25 — Validate bilateral physical-camera disconnection and automatic recovery

- **Activity.** Verification and documentation. Updated the handoff, README, and changelog. No application code changed.
- **Configuration.** Two physical Tapo C120 cameras recorded concurrently over RTSP/TCP `/stream1` on the Windows development laptop. One camera was power-cycled per run.
- **Results.** Camera 01 logged unavailable 6.967 s after power removal and resumed streaming 24.669 s after power restoration. Camera 02 took 5.889 s and 23.774 s, respectively. In each run, the peer continued reporting frame progress, recovery required no application restart, one finalized post-recovery MP4 passed strict FFmpeg decoding with exit code `0`, and ingestion shut down gracefully.
- **Traceability and limits.** The runs provide partial functional evidence for SYS-3 / VT-1 and NET-3 / VT-2. Both unavailable-log intervals exceeded the 5 s loss-report target, whose acceptance definition remains open. RTSP port reachability, peer archive continuity, and Pi 5 recovery remain unverified. NET-1's resolution mismatch, uneven recorded cadence, and the STO-1 / VT-6 storage-budget bound remain open.

### 2026-12-25 — Verify the first live recordings and investigate FFmpeg DTS warnings

- **Activity.** Verification and documentation. Updated `docs/DEVELOPMENT_HANDOFF.md`, `README.md`, and this changelog.
- **Live trial.** From 18:02:14 to 18:10:05 local time on Windows, both Tapo C120s recorded concurrent RTSP/TCP `/stream1` feeds with no logged restarts or storage pauses and a reported graceful shutdown. Each camera finalized 16 MP4s, totaling 27.52 MiB for Camera 01 and 41.92 MiB for Camera 02.
- **Offline investigation.** All 32 files had strictly increasing packet PTS/DTS on a 90 kHz clock and decoded without errors or frame-count mismatches. Representative seeks and adjacent-segment assembly passed. The DTS warning came from rounding in the decoded-frame null output. The preferred check now uses `-fps_mode:v passthrough -enc_time_base:v demux`. The results support leaving the recorder and existing MP4s as they are.
- **Traceability and follow-up.** SYS-3 / VT-1 is partially demonstrated on Windows. NET-1 / VT-2 remains open at 2560×1440 against the 1920×1080 baseline, with sustained delivery and packet loss unmeasured. Physical recovery, cadence and playback smoothness, Pi 5 performance, and formal V&V remain open. The 99,604-byte synthetic budget overshoot still requires a bound or mitigation before STO-1 / VT-6.

### 2026-12-25 — Harden recording under RTSP and storage faults

- **Files.** Updated `scripts/ingest_cameras.py`, `scripts/recording.py`, `tests/test_recording.py`, `README.md`, `docs/DEVELOPMENT_HANDOFF.md`, and this changelog. Added `tests/test_recording_faults.py`.
- **Decision.** Check the complete MP4 video packet table before publication so a readable first packet cannot hide a truncated tail. Detect missing session directories, latch recording pauses on recognized disk-full or quota failures, and keep raw diagnostics private. Preserve independent RTSP supervision and the existing staging layout.
- **Validation.** On Windows, `py -B -m unittest discover -s tests -v` passed all 37 tests in 76.925 s with FFmpeg/FFprobe 9.1 and MediaMTX 1.23.0. For SYS-3 and NET-3, loopback disconnect, silent stall, injected permission error, and forced FFmpeg exit preserved peer publication. Native Windows Ctrl+C and Python-delivered SIGTERM stopped cleanly. The suite decoded 26 clips from before the restart and four after it. Publisher relaunch to publication took 5.500 s. Relay cutoff to the retry log took 6.515 s.
- **Storage evidence.** The four per-camera budget samples across two loopback runs demonstrated observable pauses without FFmpeg relaunch. Maximum overshoot was 99,604 bytes with a 30,000-byte budget in this fixture. Missing paths, ENOSPC, and corrupted MP4s were tested with temporary storage, mocks, or synthetic media. STO-1 rolling retention and formal VT-2 remain open.
- **Next.** Supervised Windows recording with the physical cameras and adequate storage headroom. Native POSIX signals, real disk exhaustion, Raspberry Pi operation, and formal V&V were not tested. Production publication validates container and packet structure without decoding every frame.

### 2026-12-25 — Add Phase 1A local recording

- **Files.** Added `scripts/recording.py` and `tests/test_recording.py`. Updated `scripts/ingest_cameras.py`, `scripts/camera_config.py`, `.env.example`, `README.md`, `docs/DEVELOPMENT_HANDOFF.md`, and this changelog.
- **Decision.** Reuse one supervised FFmpeg child per camera and preserve null mode. Record video-only MP4 at a 30 s target with stream copy. Publish manifest-confirmed H.264 segments after a bounded FFprobe check. Divide the finite byte budget equally between the cameras so one recorder cannot consume the other's allocation. Pause on capacity limits and retain footage for manual review.
- **Traceability.** Supports SYS-1/SYS-2 local storage, SYS-3 concurrent ingestion and NET-3 recovery foundations. Provides the recording foundation for CLP-1 / VT-5 and STO-1 / VT-6. Acceptance criteria are unchanged.
- **Validation.** On Windows with WinGet FFmpeg and FFprobe 9.1 on PATH, `py -B -m unittest discover -s tests -v` passed 31 tests with zero failures or skips in 4.270 s. Two workers each produced fully decodable H.264 MP4 files of 32.0 s, 28.0 s, and 6.0 s from a synthetic 66 s source. A separate paced synthetic run confirmed graceful-stop publication. Both CLI help checks passed.
- **Limitations and follow-up.** Live camera, RTSP fault drills for the recording mode, Raspberry Pi 5, and formal V&V were not run. Forced stops can leave unreadable tails in staging. Capacity checks are sampled and can overshoot. Phase 1B should exercise abrupt disconnect, stalled RTSP, OS-level shutdown, filesystem errors and quota behavior, and measure bitrate and storage demand.

### 2026-12-25 — Harden P1 ingestion worker cleanup and fault isolation

- **Files changed.** Modified `scripts/ingest_cameras.py` and added `tests/test_ingest_cameras.py` in commit `8708dce`.
- **Rationale and change.** A progress-reader startup failure could bypass FFmpeg cleanup, and an exception escaping one worker could stop both cameras. Cleanup now covers reader startup, bounds child waits and reader joins, and retries recoverable failures on the affected camera with the existing backoff. SIGINT and SIGTERM use a shared stop path. Unconfirmed cleanup or an unexpected worker failure stops the service with a nonzero exit.
- **Traceability.** SYS-3 / VT-1 for concurrent ingestion and camera fault isolation. NET-3 / VT-2 for stream recovery. Formal acceptance criteria are unchanged.
- **Validation.** On Windows, `py -B -m unittest discover -s tests -v` reported 17 passing tests, zero failures, and 1.113 s elapsed. A separate local Python subprocess smoke test confirmed that two children were reaped and their pipes closed after cancellation or injected reader startup failure. Both ingestion and probe `--help` checks passed.
- **Remaining limitations.** Live-camera tests of the hardened build, Raspberry Pi OS tests, and formal VT-2 were not run. Verify physical-camera recovery, watchdog behavior, and signal-driven cleanup on the Pi. Credentials in child process arguments remain visible to authorized local process inspection.
- **Documentation.** This synchronization updates `docs/DEVELOPMENT_HANDOFF.md`, `docs/CHANGELOG.md`, and `README.md` with the reported verification and current operating behavior.

### 2026-12-25 — Establish mandatory development documentation policy

- **Type:** Documentation/process change; no application behavior changed.
- **Files:** `AGENTS.md` (revised); `docs/CHANGELOG.md` (created).
- **Reason:** Require a maintained current-state handoff and a chronological record of completed work, verification, and outstanding risks.
- **Requirements:** Project-wide traceability; no formal functional requirement revised.
- **Validation:** Markdown files prepared and reviewed for consistency; no camera, Python, or Raspberry Pi tests were run for this documentation-only change.
- **Status / follow-up:** Add these files to the repository. Existing implementation and tests predating this policy are recorded in `docs/DEVELOPMENT_HANDOFF.md`; this log does **not** retroactively claim that those tasks were re-run or verified.

## Entry template (copy for future completed tasks)

<!--
### YYYY-MM-DD — Concise task title

- **Type:** Feature / fix / tests / refactor / deployment / documentation.
- **Files:** `path/to/file.py` (modified), `path/to/test.py` (added).
- **Reason / decision:** What changed, why, and notable trade-offs.
- **Requirements / tests:** NET-3, VT-2 (as applicable), or "none".
- **Validation:** Exact commands and observed outcomes; explicitly state anything not run.
- **Limitations / follow-up:** Open risks and next steps.
- **Commit:** Optional; add only after committed.
-->
