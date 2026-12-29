# LAVN — ELEC 490 Technical Development Handoff

**Status.** P2 Phase 2C Increment 3B.1 audits relay credentials and reader isolation for the same-origin, camera-scoped development HLS path. The disposable Windows fixture uses two synthetic H.264 sources, two independent recorders, the SQLite index, and the authorized historical HTTP service. The WHEP wildcard UDP finding remains open. Production identity, deployment isolation, formal verification, and Raspberry Pi testing remain pending.

**Evidence:** Current behavior is based on the tracked source and tests. The live trial evidence comes from the reported run and ingestion logs. Offline findings come from the subsequent read-only FFprobe and FFmpeg inspection. Earlier VLC, probe, and loopback results are preserved below and in the [changelog](CHANGELOG.md). The [project blueprint](_ELEC490_Group1_ProjectBlueprint.pdf), especially §4 and appendix Tables 1 and 3–6, remains the requirements baseline.

## 1. Project Overview

LAVN (Local Area Video Network for Home Surveillance) is an ELEC 490 residential surveillance system designed to keep core video capture, processing, storage, and access on the premises. The intended system connects two wireless IP cameras to a Raspberry Pi and provides local recording, playback, live views, a user-selectable compatible detection model, event clips with pre-roll, notifications, and an authenticated web dashboard. Cloud video processing and storage are outside the project scope.

- **Installed:** Two Tapo C120 cameras on the residential WLAN: LAVN-Camera-01 (MAC suffix 0A7D) and LAVN-Camera-02 (0A84). Local Tapo Camera Accounts were configured before this work. A Windows machine running VS Code and PowerShell is the verified development host.
- **Implemented stack:** Python 3.10+ per the README; the Windows test environment used Python 3.12.2, `python-dotenv`, and FFmpeg/FFprobe 9.1 from the Windows WinGet installation. VLC was used in the earlier handoff. ONVIF discovery is not implemented.
- **Target:** Raspberry Pi running Raspberry Pi OS. The blueprint discusses local recording storage, FFmpeg, Wireshark, and future model tooling such as OpenCV/YOLO and a Coral USB accelerator. These are design or validation resources, not additional dependencies of the current Python prototype. Pi deployment and performance have not been demonstrated.

Camera feeds reach two independent FFmpeg workers over RTSP/TCP. The workers publish local MP4s when recording is enabled and use a null sink otherwise. The local catalog supports browsing and authorized file opening. A sampled detection path and event handling are planned.

## 2. Implementation Status

| File | Responsibility |
| --- | --- |
| [scripts/camera_config.py](../scripts/camera_config.py) | Reads the existing root `.env` independently of the working directory. Environment variables override file values; explicit `--stream` wins over `LAVN_STREAM`, with `stream1` as the fallback when neither is set. Validates the two sets of required fields and IP literals, percent-encodes the credential fields without dotenv interpolation, and constructs port-554 RTSP URLs. Both cameras use the selected profile. |
| [scripts/probe_cameras.py](../scripts/probe_cameras.py) | Replaces the earlier interactive/hard-coded probe. Runs one FFprobe subprocess per camera in parallel over TCP, requests a media interval (15 s by default), selects the first video track, and returns JSON with codec, dimensions, rates, frame count, and monotonic whole-probe time. It calculates an optional timestamp rate only when a complete, ordered, nonzero-span timestamp sequence is available. Timeout is the requested interval plus 30 s; either feed failing produces a nonzero script exit. |
| [scripts/ingest_cameras.py](../scripts/ingest_cameras.py) | Runs one FFmpeg child per camera and copies the first video track to MP4 segments when enabled or to a null sink by default. Maintains frame-progress monitoring, camera-local retry and backoff, and bounded shutdown. |
| [scripts/recording.py](../scripts/recording.py) | Validates recording settings, allocates separate camera sessions, checks the camera budget and shared free space, and publishes readable, closed H.264 MP4 segments. |
| [scripts/recording_metadata.py](../scripts/recording_metadata.py) | Segment identities and durations, strict timing validation, independent manifest-row recovery, and server timing estimates. Live capture-time estimation remains pending. |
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
| [tests/test_relay_isolation_audit.py](../tests/test_relay_isolation_audit.py) | Opt-in installed-relay permission matrix, private-reference behavior, and credential exposure checks limited to disposable fixture processes and artifacts. |
| [README.md](../README.md), [.env.example](../.env.example), [.gitignore](../.gitignore), [requirements.txt](../requirements.txt) | Run instructions, tests and traceability; variable-name template with no camera credentials; exclusions for the private environment file, virtual environment, caches and recordings; dependency pin range `python-dotenv>=1.0,<2`. |

**Camera-local recovery.** FFmpeg reports progress about every 0.5 s and Python polls every 0.25 s. The watchdog allows 10 s for initial progress and 4 s without progress after startup. A child launch failure, child exit, progress reader startup or pipe failure, or watchdog timeout retries only the affected camera. Retry delays are 1, 2, 4, then 5 s, with a reset to 1 s after an attempt with at least 10 s of advancing video. Healthy workers report advancing frame counts every 30 s.

**Child cleanup and service shutdown.** Cleanup covers reader initialization and startup. Recording children get a graceful quit request over private stdin and up to 2 s to exit. If needed, cleanup falls back to force termination and waits up to 2 s, repeating once on timeout. Null mode goes directly to the existing force-termination path. Started readers own their pipes and have a 1 s join timeout. Ctrl+C and SIGTERM use the same shared stop path. Unconfirmed cleanup or an unexpected worker failure still stops the service with exit status 1.

**Recording lifecycle.** Each camera writes video-only MP4 with stream copy into a unique UTC-session-and-UUID directory under `.staging/`. The segment muxer targets 30 s on source keyframes. Publication requires a complete manifest row and evidence the writer moved to the next segment or exited. A bounded FFprobe check verifies H.264, positive duration, an initial key packet, the declared sample count, and that every video packet fits within the file and has no reported corruption. A same-volume rename publishes the segment under that camera's `finalized/` directory. Shutdown checks up to two remaining manifest entries. Unconfirmed files stay staged, including tails left by forced termination. Earlier sessions are preserved without automatic salvage or deletion. The packet checks can reject detectable truncation and structural corruption. They do not decode every recorded frame during production.

**Storage limits.** Recording is opt-in and requires an existing absolute local root outside the repository, a finite byte budget, and a free-space floor. Half the configured byte budget is reserved per camera. The guard counts staged and finalized data and checks directory availability and shared volume free space before launch and about once per second during capture. A camera pauses until service restart when it reaches its allocation, observes the shared floor, or receives a recognized filesystem-full or quota error. Raw FFmpeg diagnostics stay out of logs. Recoverable directory and permission failures keep the existing camera-local backoff. A shared volume problem can affect both cameras. Polling and finalization can overshoot these thresholds, so budget headroom and keep the recording root on a private, unsynced volume. See [configuration](../README.md#enable-local-recording).

**Deferred capabilities.** Production authentication and live and historical deployment, LAN access, seven-day retention, capture-UTC calibration, audio, inference, events, the integrated dashboard, and formal system verification remain open.

## 3. Implementation Checks and Historical Camera Testing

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
| NET-2 / VT-2 | Decimated detection input at 5 ± 1 fps per VT-2 | **Not implemented:** no sampler or detection input. Verify actual rate and frame age under concurrent capture/model load. |
| NET-3 / VT-2 | Re-establish a lost stream within 30 s | **Partially demonstrated on Windows:** both physical cameras recovered automatically. Manual power restoration to the streaming log took 24.669 s and 23.774 s. Power removal to the unavailable log took 6.967 s and 5.889 s, exceeding the separate 5 s loss-report target in both runs. The loss-report acceptance definition, RTSP reachability timing, and Pi 5 behavior remain open. |
| SYS-4, DET-3 / VT-4; DET-1 / VT-3 | Selectable models through a common adapter; default-model benchmark. Table 4 summarizes ≥90% true positives; Table 1 includes a ±5% expression. | **Deferred:** implement/test default and alternative models without engine changes; confirm benchmark acceptance interpretation before formal sign-off. §4 specifies 100 pre-labeled clips. |
| CLP-1 / VT-5; STO-1 / VT-6 | 2 ± 1-minute event clips including pre-roll; seven-day rolling retention within stated tolerance | **Foundational recording demonstrated:** live MP4 publication and offline adjacent-segment assembly succeeded. Event clips, pre-roll and rolling retention remain deferred. The observed budget overshoot must be addressed or bounded before STO-1 / VT-6 verification. |
| SYS-1, SYS-2, SEC-2 / VT-8 | On-prem processing/storage, no video sent to internet-hosted services, authenticated dashboard | **Partially demonstrated:** the local development session and a whole-camera grant gate each synthetic live HLS object. The authorized historical path still supports its existing exact-recording grants. Target deployment egress and production authentication remain open. |
| SYS-5 / VT-9 | Both live dashboard feeds within 5 s | **Partially demonstrated:** Windows loopback HLS trials use first rendered frames from synthetic 1080p sources. See the Increment 3B timings above. Physical cameras, target-platform capacity, and the integrated dashboard remain open. |
| SYS-6 / VT-7; SYS-7 / VAL-1 | Event notification within 30 s of confirmation; setup within 5 min and integrated residential workflow | **Deferred:** the associated end-to-end capabilities are not implemented. |

## 6. Current Repository State

**Implementation baseline for this handoff.** The authorized live increment builds on the HLS comparison tracked in `2eae9a0`. Retrieval and live tests use temporary archives and synthetic records and feeds.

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
| 1 | Resume remaining P2 requirements and validate clock evidence and unknown-time policy for capture-UTC retrieval. | Verify live RTSP packet association across reordered video and reconnects before enabling capture-UTC queries. |
| 2 | Track relay credential and process isolation as a target deployment obligation. | Verify least-privilege service identities, credential and archive permissions, argument exposure, and listener reachability when Pi testing becomes available. |
| 3 | Deploy on the Raspberry Pi 5 and verify physical recovery. | Check camera profiles, ONVIF discovery, 1080p feasibility, and POSIX SIGTERM cleanup. Agree on the VT-2 loss method and outage protocol. Measure sustained cadence and loss against 18–22 fps and ≤1%, record RTSP reachability and first advancing video, and check peer archive continuity. Evaluate the 5 s loss-report target separately from the 30 s recovery criterion. |
| 4 | Implement retention and storage-capacity management. | Measure camera bitrate and usable Pi storage. Bound or mitigate recording-budget overshoot before verifying STO-1 / VT-6, and check that retention preserves intended recordings. |
| 5 | Prototype the detector input separately from recording, then define the common model adapter. | Verify that the 5 fps default reaches 4–6 fps at the detection input under concurrent load. Check frame age and recording performance with a slow model. Compare primary sampling with the secondary source and test two compatible models. |
| 6 | Build event clips, authentication, notifications, and dashboard features as upstream interfaces stabilize. | Execute VT-5 through VT-9 as applicable, the model benchmark, and VAL-1. Demonstrate offline core operation and keep captured video on premises. |

**Next milestone.** Return to the remaining P2 requirements. Raspberry Pi seek, decode, playback, live transport, and deployment isolation verification remain gated by power availability.
