#![cfg_attr(not(test), windows_subsystem = "windows")]

use std::{
    env,
    net::{Ipv4Addr, SocketAddr, TcpStream},
    path::PathBuf,
    time::Duration,
};
use tauri::{
    webview::{NewWindowResponse, PermissionResponse, WebviewWindowBuilder},
    Url, WebviewUrl,
};
use windows_sys::Win32::UI::WindowsAndMessaging::{MessageBoxW, MB_ICONERROR, MB_OK};

const TITLE: &str = "LAVN — Home Surveillance";
const LOOPBACK_PREFIX: &str = "http://127.0.0.1:";
const MEDIA_ARGUMENTS: &str = "--no-proxy-server --disable-quic \
    --disable-background-networking --disable-sync --disable-component-update \
    --webrtc-ip-handling-policy=disable_non_proxied_udp \
    --disable-features=MediaRouter,DialMediaRouteProvider,WebRtcHideLocalIpsWithMdns \
    --host-resolver-rules=\"MAP * ~NOTFOUND, EXCLUDE 127.0.0.1\"";

fn fixture_origin(endpoint: &str) -> Option<Url> {
    let port_text = endpoint.strip_prefix(LOOPBACK_PREFIX)?;
    let port = port_text.parse::<u16>().ok()?;
    if port < 1024 || port.to_string() != port_text {
        return None;
    }
    Url::parse(endpoint).ok()
}

fn allows_navigation(origin: &Url, destination: &Url) -> bool {
    origin.origin() == destination.origin()
        && destination.scheme() == "http"
        && destination.username().is_empty()
        && destination.password().is_none()
}

fn failure(message: &str) -> std::process::ExitCode {
    let title: Vec<u16> = TITLE.encode_utf16().chain([0]).collect();
    let text: Vec<u16> = message.encode_utf16().chain([0]).collect();
    // The owned, NUL-terminated buffers remain valid until the modal dialog returns.
    unsafe {
        MessageBoxW(
            std::ptr::null_mut(),
            text.as_ptr(),
            title.as_ptr(),
            MB_OK | MB_ICONERROR,
        );
    }
    std::process::ExitCode::FAILURE
}

fn browser_arguments() -> Option<String> {
    // Refuse inherited WebView2 overrides so ordinary launches do not inherit debugging
    // switches or a profile/runtime from an unrelated application.
    if env::vars_os().any(|(name, _)| {
        name.to_string_lossy()
            .to_uppercase()
            .starts_with("WEBVIEW2_")
    }) {
        return None;
    }
    let arguments = MEDIA_ARGUMENTS.to_owned();
    #[cfg(feature = "fixture-automation")]
    let arguments = {
        if let Some(value) = env::var_os("LAVN_DESKTOP_CDP_PORT") {
            let port = value
                .to_str()?
                .parse::<u16>()
                .ok()
                .filter(|port| *port >= 1024)?;
            format!(
                "{arguments} --remote-debugging-address=127.0.0.1 --remote-debugging-port={port}"
            )
        } else {
            arguments
        }
    };
    Some(arguments)
}

fn main() -> std::process::ExitCode {
    let Some(origin) = env::var("LAVN_DESKTOP_ORIGIN")
        .ok()
        .and_then(|value| fixture_origin(&value))
    else {
        return failure("Start LAVN through the disposable application fixture.");
    };
    let Some(profile) = env::var_os("LAVN_DESKTOP_PROFILE")
        .map(PathBuf::from)
        .filter(|path| path.is_absolute() && path.is_dir())
    else {
        return failure("The disposable WebView2 profile directory is unavailable.");
    };
    let Some(arguments) = browser_arguments() else {
        return failure("The WebView2 fixture settings are invalid.");
    };
    let socket = SocketAddr::from((Ipv4Addr::LOCALHOST, origin.port().expect("validated port")));
    if TcpStream::connect_timeout(&socket, Duration::from_secs(2)).is_err() {
        return failure(
            "The local LAVN application is unavailable. Restart the fixture and open LAVN again.",
        );
    }

    let app = tauri::Builder::default()
        .setup(move |app| {
            let approved = origin.clone();
            WebviewWindowBuilder::new(app, "main", WebviewUrl::External(origin))
                .title(TITLE)
                .inner_size(1440.0, 900.0)
                .min_inner_size(640.0, 480.0)
                .center()
                .prevent_overflow()
                .data_directory(profile)
                .devtools(false)
                .browser_accelerator_keys(false)
                .general_autofill_enabled(false)
                .additional_browser_args(&arguments)
                .on_navigation(move |destination| allows_navigation(&approved, destination))
                .on_new_window(|_, _| NewWindowResponse::Deny)
                .on_permission_request(|_, _| PermissionResponse::Deny)
                .on_download(|_, _| false)
                .build()?;
            Ok(())
        })
        .run(tauri::generate_context!());
    match app {
        Ok(()) => std::process::ExitCode::SUCCESS,
        Err(_) => failure("LAVN could not initialize the Windows WebView2 runtime."),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn accepts_only_canonical_fixture_origins() {
        assert!(fixture_origin("http://127.0.0.1:49210").is_some());
        for endpoint in [
            "http://127.0.0.1",
            "https://127.0.0.1:49210",
            "http://localhost:49210",
            "http://127.0.0.2:49210",
            "http://[::1]:49210",
            "http://127.1:49210",
            "http://127.0.0.1:0",
            "http://127.0.0.1:80",
            "http://127.0.0.1:65536",
            "http://127.0.0.1:049210",
            "http://127.0.0.1:+49210",
            "http://127.0.0.1:49210/",
            "http://127.0.0.1:49210?x",
            "http://127.0.0.1:49210#x",
            "http://127.0.0.1:49210@other.invalid",
            " http://127.0.0.1:49210",
        ] {
            assert!(fixture_origin(endpoint).is_none(), "{endpoint}");
        }
    }

    #[test]
    fn restricts_navigation_to_http_on_the_approved_origin() {
        let origin = fixture_origin("http://127.0.0.1:49210").unwrap();
        assert!(allows_navigation(
            &origin,
            &origin.join("/settings").unwrap()
        ));
        for destination in [
            "http://127.0.0.1:49211/",
            "https://127.0.0.1:49210/",
            "http://127.0.0.1.invalid:49210/",
            "http://user@127.0.0.1:49210/",
            "blob:http://127.0.0.1:49210/uuid",
            "about:blank",
            "file:///app",
        ] {
            assert!(
                !allows_navigation(&origin, &Url::parse(destination).unwrap()),
                "{destination}"
            );
        }
    }
}
