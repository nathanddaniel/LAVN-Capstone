# LAVN — Repository Instructions for Coding Agents

These instructions apply to the entire LAVN repository. Follow more specific instructions in nested `AGENTS.md` files when present. Treat each user request as a bounded engineering task; do not interpret this document as authorization to implement the entire roadmap.

## Project and operating constraints

LAVN (Local Area Video Network for Home Surveillance) is an ELEC 490/498 engineering capstone: two Tapo C120 Wi-Fi IP cameras send video to a local server (target deployment: Raspberry Pi). Planned capabilities include concurrent ingestion, local recording/retention, a user-selectable computer-vision model, event clips/notifications, and an authenticated local web dashboard.

- **Local-first is a design constraint.** Core capture, inference, storage, and viewing must work without a third-party video-processing or storage service. Never send real camera footage, frames, credentials, or derived sensitive metadata to cloud APIs.
- Do not introduce internet port forwarding, publicly exposed RTSP endpoints, or external video telemetry. Do not modify router/firewall settings without explicit authorization.
- Camera provisioning through the manufacturer's app does **not** prove local-only operation. Verify and report network behavior separately.
- Prioritize a working, testable two-camera prototype over speculative features or premature infrastructure.

## Sources of truth and requirement traceability

Consult only documents relevant to the task, in this order:

1. The actual code, tests, and configuration currently in the repository for **what is implemented**.
2. The latest team-approved ELEC 490/498 blueprint for **what must be achieved**; prefer the November 4, 2026 LAVN blueprint if present, unless a newer approved revision supersedes it.
3. Approved architecture/design decisions and recorded requirement changes in `docs/`, if present.
4. `docs/DEVELOPMENT_HANDOFF.md`, if present, for historical context and test evidence. A handoff is not proof that the current code still behaves as described.

Never assume any referenced file exists; inspect the repository first. If a reference is missing or documents conflict, flag the conflict and make a minimal, reversible choice rather than inventing a decision. Do not silently redefine approved acceptance criteria. Associate relevant changes and tests with the corresponding requirement IDs in descriptions, test names, or documentation.

Key blueprint requirements to preserve until formally revised:

| ID | Baseline requirement / verification concern |
| --- | --- |
| SYS-1 / SYS-2 | On-premises processing/storage; no captured video sent to internet-hosted services |
| SYS-3 | Concurrent ingestion from at least two wireless ONVIF cameras |
| NET-1 | Primary stream: 1920 × 1080 at 20 ± 2 fps and no more than 1% sustained packet loss |
| NET-2 | Detection input: 5 ± 1 fps baseline |
| NET-3 | Restore a lost camera stream within 30 seconds |
| DET-1 | At least 90% true-positive detection rate on the defined benchmark |
| DET-3 / SYS-4 | User-selectable detection models through a stable adapter interface, without changes to the engine core |
| CLP-1 | Event clips of 2 ± 1 minutes, including pre-roll |
| STO-1 | Seven-day rolling footage retention within specified tolerance |
| SYS-5 | Both live feeds visible on dashboard within 5 seconds |
| SYS-6 | Notification within 30 seconds of confirmed event |
| SEC-2 | Dashboard access requires authentication |

**Important open design distinction:** The team favors configuring the detection input rate for the selected model and available compute resources. This is a design direction, not an automatic replacement for NET-2's current 5 ± 1 fps baseline. Surface any formal requirement change for team approval and preserve baseline tests until updated.

## Camera identities and current evidence

- `LAVN-Camera-01`: Tapo C120, setup-network/MAC suffix `0A7D`.
- `LAVN-Camera-02`: Tapo C120, setup-network/MAC suffix `0A84`.
- The current implementation and measured primary/secondary stream results are documented in `docs/DEVELOPMENT_HANDOFF.md`. Read that document and inspect the working code before using its findings. Keep measurements and changing project status there, not in this instruction file.
- Stream characterization and Windows/synthetic ingestion tests do not by themselves establish Raspberry Pi performance or formal NET-1/NET-2/NET-3 compliance.

Do not treat historical test results as current test outcomes. Report measurements with the command, duration, hardware, sample size, and limitations when available.

## Architecture and implementation rules

- Keep camera/network ingestion independent of detection-model selection and of the UI.
- Preserve a high-quality video path for recording/playback and a separate configurable sampled/decoded-frame path for inference; detection performance must not determine recording quality.
- Use bounded frame buffers/queues with explicit backpressure or frame-dropping policies. Prefer current frames for real-time inference over an accumulating queue of stale frames.
- Handle camera disconnects, timeouts, cancellation, and reconnection without blocking the other camera. Use bounded retries/backoff, cleanup, and observable stream-health state.
- Support independently configured cameras; do not assume identical addresses, passwords, codecs, resolutions, or network quality.
- Keep model adapters behind documented input/output contracts; models may require different input sizes and sustainable frame rates. Benchmark on target hardware instead of guessing.
- Keep software modular, but do not add new services, frameworks, databases, or dependencies unless the task and testable benefit justify them. Prefer existing repository patterns.
- For RTSP probing, distinguish reported media frame rate from observed delivery rate; when using RTSP over TCP, do not claim a packet-loss figure from frame count alone.

## Security, privacy, and secrets

- Camera IPs and credentials are installation-specific. Load local-development values from environment variables or an ignored `.env` file; commit only a sanitized `.env.example`.
- Never read aloud, print, paste into chat, commit, test-snapshot, or include real secrets in logs, error messages, diffs, generated documentation, or terminal summaries. Redact RTSP URLs containing credentials.
- Before adding files, check `.gitignore`; inspect `git status` and staged diffs for secret exposure. Never commit `.env`, recordings, real camera imagery, or other private surveillance data.
- Recognize that a password-containing RTSP URL passed as a process argument may be visible to local process-inspection tools. Flag this limitation and improve it for production; do not falsely describe `.env` alone as complete protection.
- Do not reset devices, change camera firmware/accounts, alter Wi-Fi or router configuration, or interrupt running surveillance feeds without explicit user approval.
- Use synthetic, sanitized, or user-approved fixtures for repeatable tests. Avoid cloud-based AI assistants or remote logging that might ingest private footage.

## Working with the repository

1. Inspect relevant files and `git status` before editing. Preserve user changes and existing behavior outside the task.
2. State the immediate goal, affected components, assumptions, and the acceptance criterion before a substantial change. For cross-subsystem or security-sensitive changes, outline a concise plan and relevant trade-offs.
3. Implement the smallest coherent change. Favor readable Python, descriptive names, type hints where helpful, explicit exceptions/timeouts, and standard-library tools where reasonable. Match existing formatting, packaging, and test conventions.
4. Add or update focused tests for new behavior. Prefer mocked RTSP clients, prerecorded synthetic samples, and deterministic fixtures in routine tests. Treat live-camera tests as integration tests that depend on hardware/network availability.
5. Run the applicable commands present in the repository, such as its documented test/lint commands. Do not claim tests passed if tools, hardware, or dependencies are unavailable; report what was and was not run.
6. Inspect the final diff, check for accidental secrets, and summarize changed files, observed results, limitations, and next steps. Do not make commits, push, open PRs, or change dependencies unless the user requests or the task explicitly requires it.

Use documented repository commands rather than guessing them. If `scripts/probe_cameras.py` and `requirements.txt` exist, likely starting commands on Windows are `py -m pip install -r requirements.txt` and `py scripts/probe_cameras.py`; check the files before running. Never print the `.env` file to inspect configuration.

## Validation and reporting standards

For every claimed verification result, identify:

- Requirement/test ID (e.g., `NET-1`, `VT-2`).
- Exact method/tool, input conditions, and test duration.
- Observed value(s) versus acceptance threshold.
- Status: **verified**, **partially demonstrated**, **not tested**, or **failed**.
- Limitations and evidence location (test file, command output, or report path).

Keep **unit tests**, **live-camera integration tests**, and **formal V&V** separate. Success in VLC or a short FFprobe probe is not formal passage of SYS-3/NET-1/NET-2/NET-3. Do not fabricate measurements or quietly weaken requirements to make tests pass.

## Collaboration and scope management

- Treat the user as the technical decision-maker. Challenge unsupported assumptions respectfully with evidence and a concrete alternative.
- Ask only when a decision is consequential and cannot be safely inferred; otherwise proceed with a stated assumption and a reversible implementation.
- Prefer explanations that state **what changed, why, evidence, trade-offs, and the next test**.
- For larger architecture changes, document the decision and its impact on requirement IDs in the appropriate design document; don't turn this `AGENTS.md` into a daily status log.
- Follow the mandatory documentation policy below; update the handoff and changelog as part of each completed implementation task rather than waiting for a separate request.


## Mandatory development documentation policy

**Purpose:** Maintain an accurate current-state handoff and a chronological engineering audit trail. Documentation is part of completing a development task; it is not a substitute for code, tests, or Git history.

### Files and responsibilities

- **`AGENTS.md` (this file):** Stable engineering instructions and working practices. Change only when project-level rules or approved constraints change. Do **not** use as a daily work log.
- **`docs/DEVELOPMENT_HANDOFF.md`:** The **current** implementation and verification snapshot. Update affected sections to reflect the actual repository state, current test evidence, known limitations, blockers, and prioritized next steps. Correct stale statements instead of appending contradictory summaries. Preserve relevant historical evidence or link to the changelog before removing it.
- **`docs/CHANGELOG.md`:** **Append-only history** of completed changes. Create if missing; add one concise dated entry per completed implementation task (not one per saved file). Preserve all prior entries and use the established format. It is acceptable to group tightly related changes performed in one task.
- **Official blueprint and approved design decisions:** Define requirements and approved changes. Do not amend the official requirements just to match implementation or tests; flag needed revisions and record them as proposed until approved.

### When updates are required

For **every completed task that changes** application or test code, configuration templates, dependencies, service interfaces, deployment infrastructure, or observable system behavior:

1. **Inspect the final code diff and run the applicable checks** (or state explicitly why checks were not run).
2. **Update `docs/DEVELOPMENT_HANDOFF.md`** with the accurate current behavior, changed files/components, evidence, verification status, outstanding problems, and next priority. Revise only affected sections; don't rewrite the entire document gratuitously.
3. **Append an entry to `docs/CHANGELOG.md`** with the date, task summary, files changed, rationale, relevant requirement/test IDs, tests/results or “not run,” and remaining risks or follow-ups.
4. **Review both documentation changes alongside the code** for technical accuracy, consistency, and exposed secrets.
5. **Report documentation updates in the final response** with the code changes, test outcomes, limitations, and remaining actions.

For **documentation-only changes**, update the relevant document and append a changelog entry when the change establishes or materially revises engineering policy, system decisions, or requirements traceability. Typo fixes do not need a changelog entry.

For **read-only inspection, discussion, or planning**, do not change the handoff or changelog unless explicitly requested. For **unsuccessful or interrupted tasks**, do not claim completion; if code changes remain in the worktree, record their unfinished status in the handoff before finishing, and create a changelog entry only when a coherent change is actually completed.

### Evidence and traceability rules

- Clearly label each statement as **implemented**, **verified**, **partially demonstrated**, **simulated**, **proposed**, **not tested**, or **failed**, as appropriate. Do not infer formal acceptance from smoke tests, unit tests, media metadata, or historical summaries.
- For measurement claims, record applicable `SYS-*`, `NET-*`, `DET-*`, `VT-*`, or other requirement IDs; the device/platform; command or procedure; sample/duration; observed results; acceptance threshold; and evidence location when available. Never fabricate evidence or silently change numerical targets.
- For decisions changing interfaces, behavior, or architectural boundaries, state the reason, alternative considered, and consequences. Mark team approval status clearly when the blueprint has not been revised.
- Never include camera passwords, tokens, raw credentialed RTSP URLs, private `.env` values, identifiable home footage, or sensitive local data in documents or examples. Use placeholders; inspect staged changes before any explicitly authorized commit.

### Git and completion boundary

- Updating documentation does **not** authorize committing, pushing, opening a PR, changing the Git remote, or modifying project requirements. Follow the user's explicit Git instructions.
- Do not silently skip required documentation to save time. If a required file is missing, create it; if it is unavailable or cannot be safely updated, explain the blocker in the final response and leave the task clearly marked incomplete.
- Before declaring a code-changing task **complete**, verify that code, applicable tests, `docs/DEVELOPMENT_HANDOFF.md`, and `docs/CHANGELOG.md` are consistent with one another. Instructions improve consistency but are not automatic enforcement; a reviewer should check the diff.
