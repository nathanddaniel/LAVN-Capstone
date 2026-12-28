# LAVN — ELEC 490 Technical Development Handoff

**Status.** P2 Phase 2B Increment 3A adds authorized local opening of a selected finalized recording and segment-local seek planning. Packet timestamps and keyframes are the next playback dependency. The Phase 2A December 27 Windows smoke archive supplied 34 recordings and offset pairs for an earlier rebuild on a temporary copy. Raspberry Pi 5 deployment, sustained performance, and formal verification remain open.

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
| [scripts/live_recording_index.py](../scripts/live_recording_index.py) | Background service for bounded publication notifications, prioritized live registration, startup recovery, and bounded shutdown. |
| [tests/test_ingest_cameras.py](../tests/test_ingest_cameras.py) | Standard-library unit tests for SYS-3 / NET-3 worker behavior, using mocks and synthetic inputs without physical cameras or credentials. |
| [tests/test_recording.py](../tests/test_recording.py) | Configuration, publication, capacity, and worker tests plus optional FFmpeg tests for playable segments, graceful finalization, and truncated-file rejection. |
| [tests/test_recording_faults.py](../tests/test_recording_faults.py) | Opt-in MediaMTX loopback tests for two recording workers, fault recovery, shutdown, restart, and storage-budget overshoot. |
| [tests/test_recording_metadata.py](../tests/test_recording_metadata.py) | Deterministic timestamp and parser tests plus optional generated H.264 experiments with FFmpeg and FFprobe. |
| [tests/test_recording_index.py](../tests/test_recording_index.py) | Temporary archive tests for SQLite durability, reconciliation, path safety, and structural MP4 validation. |
| [tests/test_live_recording_index.py](../tests/test_live_recording_index.py) | Temporary archive tests for migration, trusted evidence, loss recovery, queue and scan bounds, and shutdown. |
| [tests/test_recording_media.py](../tests/test_recording_media.py) | Disposable media-access and seek fixtures, generated H.264 replacement verification, and native filesystem safety tests. |
| [README.md](../README.md), [.env.example](../.env.example), [.gitignore](../.gitignore), [requirements.txt](../requirements.txt) | Run instructions, tests and traceability; variable-name template with no camera credentials; exclusions for the private environment file, virtual environment, caches and recordings; dependency pin range `python-dotenv>=1.0,<2`. |

**Camera-local recovery.** FFmpeg reports progress about every 0.5 s and Python polls every 0.25 s. The watchdog allows 10 s for initial progress and 4 s without progress after startup. A child launch failure, child exit, progress reader startup or pipe failure, or watchdog timeout retries only the affected camera. Retry delays are 1, 2, 4, then 5 s, with a reset to 1 s after an attempt with at least 10 s of advancing video. Healthy workers report advancing frame counts every 30 s.

**Child cleanup and service shutdown.** Cleanup covers reader initialization and startup. Recording children get a graceful quit request over private stdin and up to 2 s to exit. If needed, cleanup falls back to force termination and waits up to 2 s, repeating once on timeout. Null mode goes directly to the existing force-termination path. Started readers own their pipes and have a 1 s join timeout. Ctrl+C and SIGTERM use the same shared stop path. Unconfirmed cleanup or an unexpected worker failure still stops the service with exit status 1.

**Recording lifecycle.** Each camera writes video-only MP4 with stream copy into a unique UTC-session-and-UUID directory under `.staging/`. The segment muxer targets 30 s on source keyframes. Publication requires a complete manifest row and evidence the writer moved to the next segment or exited. A bounded FFprobe check verifies H.264, positive duration, an initial key packet, the declared sample count, and that every video packet fits within the file and has no reported corruption. A same-volume rename publishes the segment under that camera's `finalized/` directory. Shutdown checks up to two remaining manifest entries. Unconfirmed files stay staged, including tails left by forced termination. Earlier sessions are preserved without automatic salvage or deletion. The packet checks can reject detectable truncation and structural corruption. They do not decode every recorded frame during production.

**Storage limits.** Recording is opt-in and requires an existing absolute local root outside the repository, a finite byte budget, and a free-space floor. Half the configured byte budget is reserved per camera. The guard counts staged and finalized data and checks directory availability and shared volume free space before launch and about once per second during capture. A camera pauses until service restart when it reaches its allocation, observes the shared floor, or receives a recognized filesystem-full or quota error. Raw FFmpeg diagnostics stay out of logs. Recoverable directory and permission failures keep the existing camera-local backoff. A shared volume problem can affect both cameras. Polling and finalization can overshoot these thresholds, so budget headroom and keep the recording root on a private, unsynced volume. See [configuration](../README.md#enable-local-recording).

**Deferred capabilities.** Capture-UTC queries, packet-level seeking and playback, seven-day retention and pruning, audio, inference, events, the dashboard, and a Pi service unit remain open.

## 3. Implementation Checks and Historical Camera Testing

### P2 Phase 2B Increment 3A secure recording access and seek planning

**Interfaces.** The host shares a single `RecordingMediaAccess(catalog, authorize=policy)` per catalog and supplies a trusted request context to `open_recording(SegmentId(...), context)`. The service validates the identity against the configured camera names, calls the policy with the context, identity, and `read_recording` operation, then reserves a slot and consults the catalog. Access requires an explicit `AuthorizationDecision.ALLOW`. Missing context or policy, a policy exception, and an unrecognized policy result all fail closed before recording lookup. The host is responsible for establishing the trusted context.

**Result and ownership.** `OpenedRecording` owns the read-only file and exposes the immutable `MediaDescriptor(identity, media, duration_us, validation, capture, published_utc_us)`. The descriptor retains the indexed capture confidence and provenance, including unknown capture UTC, and carries publication UTC separately. Use a context manager or call the idempotent `close()`. Access to the stream is internal to trusted media code and valid for that context. Two slots per shared service cover in-flight opens and live managed files. Transient ancestor handles close before handoff. File handles and slots are released on failure and context exit. The private catalog lookup selects metadata and opening evidence together and closes its read-only transaction before any MP4 is opened. The opener runs no probes or reconciliation.

**File safety.** The opener derives the finalized path from the selected canonical identity. It rejects links, special files, multiple hard links, and recording components on another volume. An indexed `valid` state must be backed by a usable file snapshot. Volume, file identity, size, and modification time must match the stored evidence, preserving the index policy for ctime-only changes. Repeated path and handle checks verify stability during opening, and the catalog location is checked again before handoff. On Windows, path and handle queries can report different ctime values. The opener compares the shared identity, size, and modification time across both queries and checks each query's full snapshot separately for change.

**Platform scope.** Windows uses single-component `NtCreateFile` opens rooted in held directory handles. It inspects native handle attributes and volume/file IDs and refuses reparse points. Directory handles disallow delete sharing during opening, and the file handle shares read access only. POSIX traverses with directory-relative `os.open`, `O_DIRECTORY`, and `O_NOFOLLOW`, then checks the resulting file descriptor with `fstat`. Unsupported filesystems or missing primitives fail closed. The reader pins the catalog and archive root identity. Camera and finalized directory identity are checked during opening because the index does not store their historical identities. Metadata fingerprints cannot prove bytes are unchanged if relevant metadata and identity are preserved. On POSIX an authorized file remains bound to its inode and another writer with suitable permissions may still change that inode after handoff. [Microsoft NtCreateFile](https://learn.microsoft.com/en-us/windows/win32/api/winternl/nf-winternl-ntcreatefile), [GetFileInformationByHandleEx](https://learn.microsoft.com/windows/win32/api/winbase/nf-winbase-getfileinformationbyhandleex), [FILE_ID_INFO](https://learn.microsoft.com/en-us/windows/desktop/api/winbase/ns-winbase-file_id_info).

**Seek planning.** `plan_seek(descriptor, SeekRequest(domain, position_us))` returns a frozen `SeekPlan(identity, domain, requested_position_us, local_position_us, duration_us, session_media)` for one selected segment. Session-relative positions must fall inside the stored half-open interval and produce a segment offset within the independently supported duration after subtracting the interval start. Segment-relative positions are checked directly against `[0, duration_us)` and can be planned when session offsets are unknown. Both use integer microseconds. When duration and interval disagree, an unrepresentable position raises a typed error. Overlaps require the caller to select one identity. Actual packet PTS, keyframe lookup, and decode begin in Increment 3B.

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

**Retrieval follow-up.** Increment 3A consumes a catalog identity and revalidates the file at open time. Increment 3B will map the planned position onto the selected segment's packet timeline. The December 27 physical-camera archive was outside the retrieval tests.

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
| SYS-1, SYS-2, SEC-2 / VT-8 | On-prem processing/storage, no video sent to internet-hosted services, authenticated dashboard | **Local output and file access implemented:** the recorder and SQLite index use the local recording volume, and an injected host policy gates media opening. Deployment egress and dashboard authentication remain untested. |
| SYS-5 / VT-9; SYS-6 / VT-7; SYS-7 / VAL-1 | Live dashboard feeds within 5 s; event notification within 30 s of confirmation; setup within 5 min and integrated residential workflow | **Deferred:** the associated end-to-end capabilities are not implemented. |

## 6. Current Repository State

**Implementation baseline for this handoff.** Phase 2B builds on the Phase 2A index and manifest recovery tracked in `4eeadff`. The retrieval tests use temporary archives and synthetic records and feeds.

```text
LAVN/
  .env.example                     # tracked names/template only
  .gitignore
  .vscode/settings.json
  AGENTS.md
  README.md
  requirements.txt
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
| 1 | Implement Increment 3B packet-level seeking using the managed media handle. | Map segment-local offsets to actual PTS and seekable keyframes, including generated files with nonzero first timestamps. Repeat file safety checks on Raspberry Pi OS and the intended recording volume. |
| 2 | Validate clock evidence and unknown-time policy for capture-UTC retrieval. | Verify live RTSP packet association across reordered video and reconnects before enabling capture-UTC queries. |
| 3 | Deploy on the Raspberry Pi 5 and verify physical recovery. | Check camera profiles, ONVIF discovery, 1080p feasibility, and POSIX SIGTERM cleanup. Agree on the VT-2 loss method and outage protocol. Measure sustained cadence and loss against 18–22 fps and ≤1%, record RTSP reachability and first advancing video, and check peer archive continuity. Evaluate the 5 s loss-report target separately from the 30 s recovery criterion. |
| 4 | Implement retention and storage-capacity management. | Measure camera bitrate and usable Pi storage. Bound or mitigate recording-budget overshoot before verifying STO-1 / VT-6, and check that retention preserves intended recordings. |
| 5 | Prototype the detector input separately from recording, then define the common model adapter. | Verify that the 5 fps default reaches 4–6 fps at the detection input under concurrent load. Check frame age and recording performance with a slow model. Compare primary sampling with the secondary source and test two compatible models. |
| 6 | Build event clips, authentication, notifications, and dashboard features as upstream interfaces stabilize. | Execute VT-5 through VT-9 as applicable, the model benchmark, and VAL-1. Demonstrate offline core operation and keep captured video on premises. |

**Next milestone.** Verify packet-level timestamp and keyframe mapping for the selected recording. Pi 5 recovery and sustained operation remain deployment verification priorities. NET-2 stays open until a detection sampler can be tested.
