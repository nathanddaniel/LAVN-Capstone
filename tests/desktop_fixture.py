"""Own one compiled Tauri process, its disposable profile, and a WebView2 observer."""

from contextlib import contextmanager
from ctypes import wintypes
import ctypes
import json
import os
from pathlib import Path
import socket
import struct
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from urllib.request import ProxyHandler, build_opener

try:
    import psutil
except ImportError:
    psutil = None

from notification_browser_fixture import observe_pages
from fixture_sockets import SocketCollector, report_violations


DESKTOP_ENABLED = os.name == "nt" and os.environ.get("LAVN_RUN_DESKTOP") == "1"
ROOT = Path(__file__).resolve().parents[1]
TITLE = "LAVN — Home Surveillance"


def wait_for(predicate, description, timeout=10):
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        value = predicate()
        if value:
            return value
        sleep(.05)
    raise AssertionError(description)


class NativeWindow:
    def __init__(self, process, port, started, expected_exit):
        self.process = process
        self.root_process = psutil.Process(process.pid)
        self.port = port
        self.started = started
        self.expected_exit = expected_exit
        self.owned = {}
        self.hwnd = None
        self.user = ctypes.WinDLL("user32", use_last_error=True)
        self.user.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        for function in (self.user.IsIconic, self.user.IsZoomed, self.user.IsWindowVisible):
            function.argtypes = (wintypes.HWND,)
        self.user.GetWindowTextW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
        self.user.GetClassNameW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
        self.user.GetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int)
        self.user.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))

    def windows(self):
        handles = {}
        callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        @callback_type
        def collect(hwnd, _):
            pid = wintypes.DWORD()
            self.user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            caption = 0x00C00000
            if (pid.value == self.process.pid and self.user.IsWindowVisible(hwnd)
                    and self.user.GetWindowLongW(hwnd, -16) & caption == caption):
                title = ctypes.create_unicode_buffer(256)
                self.user.GetWindowTextW(hwnd, title, len(title))
                handles[hwnd] = title.value
            return True

        if not self.user.EnumWindows(collect, 0):
            raise ctypes.WinError(ctypes.get_last_error())
        return handles

    def unavailable_dialog(self):
        class_name = ctypes.create_unicode_buffer(32)
        self.user.GetClassNameW(self.hwnd, class_name, len(class_name))
        return class_name.value == "#32770"

    def capture(self, path):
        dpi = self.user.SetThreadDpiAwarenessContext
        dpi.argtypes, dpi.restype = (wintypes.HANDLE,), wintypes.HANDLE
        previous = dpi(ctypes.c_void_p(-4))
        assert previous, "could not use physical window coordinates for capture"
        try:
            self._capture_window(path)
        finally:
            dpi(previous)

    def _capture_window(self, path):
        from PIL import Image

        # PrintWindow targets the owned HWND. Screen capture can include windows above it.
        gdi = ctypes.WinDLL("gdi32", use_last_error=True)
        handle = wintypes.HANDLE
        signatures = (
            (self.user.GetWindowRect, (wintypes.HWND, ctypes.POINTER(wintypes.RECT)), wintypes.BOOL),
            (self.user.GetWindowDC, (wintypes.HWND,), handle),
            (self.user.ReleaseDC, (wintypes.HWND, handle), ctypes.c_int),
            (self.user.PrintWindow, (wintypes.HWND, handle, wintypes.UINT), wintypes.BOOL),
            (gdi.CreateCompatibleDC, (handle,), handle),
            (gdi.CreateCompatibleBitmap, (handle, ctypes.c_int, ctypes.c_int), handle),
            (gdi.SelectObject, (handle, handle), handle),
            (gdi.DeleteObject, (handle,), wintypes.BOOL),
            (gdi.DeleteDC, (handle,), wintypes.BOOL),
            (gdi.GetDIBits, (handle, handle, wintypes.UINT, wintypes.UINT,
                             ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT), ctypes.c_int),
        )
        for function, arguments, result in signatures:
            function.argtypes, function.restype = arguments, result
        rectangle = wintypes.RECT()
        assert self.hwnd in self.windows() and self.user.GetWindowRect(self.hwnd, ctypes.byref(rectangle))
        width, height = rectangle.right - rectangle.left, rectangle.bottom - rectangle.top
        assert 1 <= width <= 8192 and 1 <= height <= 8192
        source = self.user.GetWindowDC(self.hwnd)
        memory = gdi.CreateCompatibleDC(source)
        bitmap = gdi.CreateCompatibleBitmap(source, width, height)
        try:
            assert source and memory and bitmap, "fixture window capture could not allocate a bitmap"
            previous = gdi.SelectObject(memory, bitmap)
            try:
                assert previous and self.user.PrintWindow(self.hwnd, memory, 2), "fixture window capture failed"
            finally:
                if previous:
                    gdi.SelectObject(memory, previous)
            header = ctypes.create_string_buffer(struct.pack(
                "<IiiHHIIiiII", 40, width, -height, 1, 32, 0, 0, 0, 0, 0, 0,
            ))
            pixels = ctypes.create_string_buffer(width * height * 4)
            assert gdi.GetDIBits(memory, bitmap, 0, height, pixels, header, 0) == height
            Image.frombytes("RGB", (width, height), pixels.raw, "raw", "BGRX").save(path)
        finally:
            if bitmap:
                gdi.DeleteObject(bitmap)
            if memory:
                gdi.DeleteDC(memory)
            if source:
                self.user.ReleaseDC(self.hwnd, source)

    def remember_children(self):
        try:
            if self.process.poll() is None and self.root_process.is_running():
                for child in self.root_process.children(recursive=True):
                    self.owned[child.pid] = child
        except psutil.NoSuchProcess:
            pass
        return set(self.owned)

    def command(self, command, condition):
        if not self.user.PostMessageW(self.hwnd, 0x0112, command, 0):
            raise ctypes.WinError(ctypes.get_last_error())
        wait_for(condition, "native window did not enter the requested state")

    def audit(self, *, debug):
        self.remember_children()
        collector = SocketCollector(psutil)
        collector.track(self.process, "tauri", descendants="webview2", ports=(self.port,) if debug else ())
        timestamp, records = collector.sample()
        assert not report_violations(timestamp, records, "native-window-audit"), "non-loopback desktop socket"
        children = [owner for owner in collector.live() if owner.role == "webview2"]
        assert any(owner.executable.lower() == "msedgewebview2.exe" for owner in children), "missing WebView2 child"
        listeners = [row for row, _ in records if row["state"] in ("LISTEN", "BOUND")]
        assert all(row["ownership"] == "owned" and row["transport"] == "TCP"
                   and row["local_port"] == self.port for row in listeners), "unexpected desktop listener"
        assert bool(listeners) == debug, "unexpected desktop debugging socket state"
        return len(children), len(listeners)

    def close(self):
        self.remember_children()
        if self.process.poll() is None and self.hwnd:
            self.user.PostMessageW(self.hwnd, 0x0010, 0, 0)
        try:
            result = self.process.wait(timeout=5)
            if self.hwnd:
                assert result == self.expected_exit, f"unexpected desktop exit status: {result}"
        finally:
            if self.process.poll() is None:
                self.process.kill()
                self.process.wait(timeout=5)
            _, alive = psutil.wait_procs(self.owned.values(), timeout=15)
            for child in alive:
                try:
                    child.kill()
                except psutil.NoSuchProcess:
                    pass
            _, remaining = psutil.wait_procs(alive, timeout=5)
            assert not remaining, f"owned WebView2 processes remain: {[child.pid for child in remaining]}"
            assert not alive, f"owned WebView2 processes required forced cleanup: {[child.pid for child in alive]}"


@contextmanager
def native_window(origin, *, debug=True, expected_exit=0, socket_collector=None):
    if psutil is None:
        raise RuntimeError("Install the existing Windows fixture's psutil dependency")
    variable = "LAVN_DESKTOP_EXE" if debug else "LAVN_DESKTOP_ORDINARY_EXE"
    executable = Path(os.environ[variable]).resolve(strict=True)
    with TemporaryDirectory(prefix="lavn-native-profile-") as profile:
        with socket.socket() as reservation:
            reservation.bind(("127.0.0.1", 0))
            port = reservation.getsockname()[1]
        environment = {key: value for key, value in os.environ.items() if not key.upper().startswith("WEBVIEW2_")}
        environment.update(LAVN_DESKTOP_ORIGIN=origin, LAVN_DESKTOP_PROFILE=profile,
                           LAVN_DESKTOP_CDP_PORT=str(port))
        started = monotonic()
        process = subprocess.Popen([str(executable)], env=environment, cwd=ROOT)
        window = NativeWindow(process, port, started, expected_exit)
        try:
            if socket_collector is not None:
                socket_collector.track(process, "tauri" if debug else "tauri-ordinary", descendants="webview2",
                                       ports=(port,) if debug else ())
            def main_handle():
                if process.poll() is not None:
                    raise AssertionError("native executable exited before showing its window")
                return next((hwnd for hwnd, title in window.windows().items() if title == TITLE), None)

            window.hwnd = wait_for(main_handle, "native LAVN window was not created", 15)
            yield window
        finally:
            window.close()
    assert not Path(profile).exists(), "disposable WebView2 profile was retained"


@contextmanager
def desktop_pages(origin, *, socket_collector=None):
    with native_window(origin, socket_collector=socket_collector) as window:
        opener = build_opener(ProxyHandler({}))

        def target_ready():
            owned = window.remember_children()
            if not any(connection.pid in owned and connection.status == psutil.CONN_LISTEN
                       and connection.laddr == ("127.0.0.1", window.port)
                       for connection in psutil.net_connections(kind="tcp")):
                return False
            try:
                with opener.open(f"http://127.0.0.1:{window.port}/json/list", timeout=.5) as response:
                    targets = json.load(response)
            except (OSError, ValueError):
                return False
            return any(target.get("type") == "page" and target.get("url", "").startswith(origin + "/")
                       for target in targets)

        wait_for(target_ready, "owned WebView2 DevTools target unavailable", 12)
        window.audit(debug=True)
        with observe_pages(window.port, window.process.pid, origin=origin, socket_collector=socket_collector) as pages:
            pages.native = window
            yield pages
