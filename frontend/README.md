# LAVN application prototype

The React application provides a fixture sign-in, the Live workspace, and a global notification panel. Events, Playback, Cameras, and Settings have route foundations. Playback links appear for live cameras with a separate recording grant. Historical discovery and MP4 ranges use the existing backend interface. Recording status, daily activity totals, system health telemetry, and storage metrics remain unavailable in the UI.

## Build and verify on Windows

Run from the repository root. Use Node 24.22 and npm 10.5, or versions compatible with the lockfile and Vite. Keep the generated `dist` folder local.

```powershell
npm.cmd --prefix frontend ci --ignore-scripts
npm.cmd --prefix frontend run typecheck
npm.cmd --prefix frontend run build
py -B -m unittest discover -s tests -p "test_application_http.py" -v
```

The integrated trial uses the existing FFmpeg, FFprobe, MediaMTX 1.23.0, Python dependencies, Node, and a local Chromium executable. Ensure these tools are on PATH and set `LAVN_TEST_BROWSER` to Chromium's executable path. The trial provisions a temporary archive, relay, event and inbox databases, and an isolated browser profile. It signs in through the React form with generated fixture keys. Set an evidence directory to retain synthetic screenshots.

```powershell
$env:LAVN_RUN_APPLICATION = "1"
$env:LAVN_APPLICATION_EVIDENCE = "docs/evidence/phase-3e"
py -B -m unittest discover -s tests -p "test_application_integration.py" -v
Remove-Item Env:LAVN_RUN_APPLICATION,Env:LAVN_APPLICATION_EVIDENCE
```

The fixture constructs the application through `serve_application` in `experiments/application_http.py`. It owns the lifecycle of the server and passes its disposable catalog, authorized HLS adapter, durable recipient service, trusted principal configuration, and camera labels. Labels and zones travel with authorized data. The static bundle contains no camera inventory. The adapter binds to an ephemeral loopback port and serves the Vite build and APIs on that origin. The Vite development server is unnecessary for the integration workflow.

## Structure and boundary

- `src/main.tsx` contains the authenticated React Router shell, camera views, and Base UI notification dialog. Tailwind v4 and shared CSS tokens define the espresso and amber materials. Space Grotesk and Lucide are bundled. The [Liqui Design reference](https://github.com/leefanv/liqui-design) informed the material treatment. The implementation uses original CSS.
- `src/api.ts` owns bounded polling and the session-view checks for authorized snapshots. The view identifier is bound to the opaque HttpOnly cookie on the server. It carries no authority on its own. Route and session changes abort obsolete work, and the session key and protected data stay out of browser storage.
- `src/player.tsx` uses the hash-checked HLS.js asset supplied by the loopback relay through the adapter. It polls the authorized source generation, destroys the player and clears its media on change or loss of evidence, and requires advancing frame callbacks before showing Live. After ordinary buffering it revalidates the same generation before presenting advancing frames again. Focus, route changes, sign-out and page exit release unused players and cancel their status polls.
- The application adapter serves the known SPA routes and a bounded set of hashed build assets. It reuses the existing host and origin checks, protected cache policy, loopback listener, managed recording ranges and mediated HLS delivery. App grants for live inventory, exact or whole-camera historical access, event camera scope and recipient access are resolved on the server. Current event-level decisions remain part of the durable inbox policy. The inbox is a bounded receipt snapshot.

The frontend uses browser APIs and same-origin HTTP in both runtimes. The [Windows desktop fixture](../desktop/README.md) builds a thin Tauri wrapper around this same application adapter and Vite build. The development handoff records the separate WebView2 feasibility results.

The application fixture configures MediaMTX 1.23.0 HLS plus a separate authenticated control listener bound to IPv4 loopback. The adapter verifies RTSP source lifecycle and muxer identity through bounded local reads. Only a generation identifier reaches an authorized client. Use the focused three-reconnect-per-runtime trial with the Chromium and desktop environment variables from the existing fixture instructions.

```powershell
$env:LAVN_RUN_SOURCE_GENERATION = "corrected"
py -B -m unittest discover -s tests -p test_live_generation.py -v
Remove-Item Env:LAVN_RUN_SOURCE_GENERATION
```
