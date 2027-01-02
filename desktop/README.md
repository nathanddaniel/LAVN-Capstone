# LAVN Windows desktop feasibility fixture

This Tauri v2 executable opens the existing React application in a native Windows window. The Python fixture owns the application adapter, media pipelines, stores and ephemeral loopback origin. WebView2 loads the adapter directly, and all application requests use the same origin and server-managed session model as the browser. The Tauri build references the existing Vite distribution directory. The executable uses Windows window controls with the title `LAVN — Home Surveillance`.

## Build

Use an x64 Windows desktop with the MSVC Rust toolchain, Visual Studio C++ build tools, a Windows SDK and WebView2 Runtime. The verified toolchain versions and evidence are in the [development handoff](../docs/DEVELOPMENT_HANDOFF.md). Cargo pins Tauri 2.13.1 and tauri-build 2.8.1, and the lockfile pins transitive dependencies. Run from the repository root with the approved toolchain available in the current terminal.

To use the workspace-local installation from this trial, set the paths in the current PowerShell session.

```powershell
$toolchain = Join-Path (Get-Location) ".lavn-desktop-toolchain"
$env:CARGO_HOME = Join-Path $toolchain "cargo"
$env:RUSTUP_HOME = Join-Path $toolchain "rustup"
$env:Path = "$env:CARGO_HOME\bin;$env:Path"
```

```powershell
npm.cmd --prefix frontend ci --ignore-scripts
npm.cmd --prefix frontend run build
cargo fmt --manifest-path desktop/Cargo.toml -- --check
cargo test --manifest-path desktop/Cargo.toml --locked --features fixture-automation
cargo clippy --manifest-path desktop/Cargo.toml --locked --all-targets --all-features -- -D warnings
cargo build --manifest-path desktop/Cargo.toml --locked --features fixture-automation
Copy-Item -LiteralPath desktop/target/debug/lavn-desktop.exe -Destination desktop/target/debug/lavn-desktop-automation.exe
cargo build --manifest-path desktop/Cargo.toml --locked
```

The second build produces the ordinary `lavn-desktop.exe`. The fixture launches both builds using an explicitly supplied adapter origin and an existing, freshly allocated profile directory. Start it through the harness so the Python process owns the synthetic backend and the profile lifecycle.

## Launch and verify

Use the existing Windows media test toolchain with FFmpeg, FFprobe and MediaMTX 1.23.0 on the current terminal's PATH. The native harness uses Node, Python and psutil. Pillow is needed only when retaining native window captures. Run in an interactive Windows session for native window operations.

```powershell
$env:LAVN_RUN_DESKTOP = "1"
$env:LAVN_DESKTOP_EXE = (Resolve-Path desktop/target/debug/lavn-desktop-automation.exe).Path
$env:LAVN_DESKTOP_ORDINARY_EXE = (Resolve-Path desktop/target/debug/lavn-desktop.exe).Path
$env:LAVN_DESKTOP_EVIDENCE = "docs/evidence/phase-3e-desktop"
py -B -m unittest discover -s tests -p test_desktop_integration.py -v
Remove-Item Env:LAVN_RUN_DESKTOP,Env:LAVN_DESKTOP_EXE,Env:LAVN_DESKTOP_ORDINARY_EXE,Env:LAVN_DESKTOP_EVIDENCE
```

The harness independently observes rendered video markers, durable receipt presentation, native window state and process sockets. The existing Chromium regression can still be launched separately using the [frontend instructions](../frontend/README.md).

The focused [source-generation trial](../frontend/README.md) uses the same compiled automation executable. Recovery is implemented in the shared React application and the disposable loopback adapter. The relay's private control listener stays with the Python fixture.

For the bounded native network diagnostic, set the two executable paths above and run the single lifecycle case.

~~~powershell
$env:LAVN_RUN_NATIVE_ISOLATION = "1"
py -B -m unittest discover -s tests -p test_native_isolation.py -v
Remove-Item Env:LAVN_RUN_NATIVE_ISOLATION
~~~

The sampler reads socket and process metadata at approximately 250 ms intervals and at lifecycle checkpoints. Process creation identities bracket each socket-table read. Terminal summaries use address classes and port numbers. If a violation warrants exact peer data, it is kept in a restricted user-local temporary directory outside the checkout. Sampling can miss transient connections between reads.

## Process and privilege boundary

The desktop accepts only the canonical `http://127.0.0.1:<port>` origin supplied by the fixture, with an explicit non-system port. It checks that the endpoint accepts a loopback connection before opening WebView2. The fixture launcher is the trust boundary for identifying which process owns that endpoint. The executable restricts later navigation to the same origin and rejects popups, permission requests and downloads. The remote page receives no Tauri capabilities, plugins or application-defined IPC commands. The application adapter continues enforcing its own origin and authorization checks.

Only the automation build recognizes the harness-generated CDP port. The harness confirms that a WebView2 child of the launched executable owns the loopback listener before attaching the existing independent DOM observer. Closing the window ends that WebView2 client session. Explicit logout invalidates the server-side session. A session can remain valid on the server until its 180-second lifetime expires after a window close. A new disposable profile starts with no application cookie.

[Tauri Windows prerequisites](https://v2.tauri.app/start/prerequisites/#windows) · [Tauri capabilities](https://v2.tauri.app/security/capabilities/) · [Tauri WebDriver options](https://v2.tauri.app/develop/tests/webdriver/) · [Microsoft WebView2 debugging](https://learn.microsoft.com/en-us/microsoft-edge/webview2/how-to/debug-visual-studio-code#using-an-environment-variable).
