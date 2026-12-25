# LAVN — Engineering Change Log

This is the chronological record of **completed** engineering changes to LAVN. Codex and other contributors must follow the documentation policy in the repository root `AGENTS.md`.

- **This file records change history.** For the latest implementation status, verification matrix, unresolved questions, and next tasks, see [`DEVELOPMENT_HANDOFF.md`](DEVELOPMENT_HANDOFF.md).
- Add **one dated entry per completed implementation task**, rather than an entry for every edited file or command. Keep entries newest-first under **Completed Changes**; never erase older entries.
- For every entry, distinguish tests actually run from proposed tests. Include requirement IDs where applicable. Never include `.env` values, camera credentials, token-bearing URLs, or private video.
- Git commit IDs may be added after an explicitly authorized commit, but are not required for the entry itself.

## Completed Changes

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
