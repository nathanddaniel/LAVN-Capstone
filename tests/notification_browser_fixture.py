"""Bounded interactive Chromium fixture for independent DOM observations."""

from contextlib import contextmanager
import json
from os import environ
from pathlib import Path
from queue import Empty, Full, Queue
import shutil
import subprocess
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic, sleep

from notification_http_fixture import COOKIE


BROWSER_AVAILABLE = bool(environ.get("LAVN_TEST_BROWSER") and shutil.which("node"))


class BrowserPages:
    def __init__(self, driver, lines, browser_pid):
        self.driver, self.lines, self.browser_pid = driver, lines, browser_pid

    def _response(self):
        try:
            line = self.lines.get(timeout=5)
            if not line:
                raise RuntimeError("DevTools observer exited")
            data = json.loads(line)
        except (Empty, ValueError):
            raise RuntimeError("DevTools observer did not return a bounded response") from None
        if "error" in data:
            raise RuntimeError(data["error"])
        return data

    def call(self, operation, **parameters):
        self.driver.stdin.write(json.dumps(dict(operation=operation, **parameters)) + "\n")
        self.driver.stdin.flush()
        return self._response().get("value")

    def open(self, page, origin, cookie=None):
        return self.call("open", page=page, origin=origin, cookieName=COOKIE, cookie=cookie)

    def switch(self, page, cookie):
        return self.call("session", page=page, cookieName=COOKIE, cookie=cookie)

    def evaluate(self, page, expression):
        return self.call("eval", page=page, expression=expression)

    def inspect(self, *pages):
        return self.call("inspect", pages=pages)


@contextmanager
def browser_pages(*, loopback_media=False):
    with TemporaryDirectory(prefix="lavn-notification-browser-profile-") as profile:
        media_options = [
            "--no-proxy-server", "--disable-quic", "--webrtc-ip-handling-policy=disable_non_proxied_udp",
            "--disable-features=MediaRouter,DialMediaRouteProvider,WebRtcHideLocalIpsWithMdns",
        ] if loopback_media else []
        browser = subprocess.Popen([
            environ["LAVN_TEST_BROWSER"], "--headless=new", "--remote-debugging-port=0",
            f"--user-data-dir={profile}", "--no-first-run", "--disable-background-networking",
            "--disable-component-update", "--disable-sync", "--disable-background-timer-throttling",
            "--disable-backgrounding-occluded-windows", "--disable-renderer-backgrounding",
            "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1", *media_options, "about:blank",
        ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            port_file = Path(profile) / "DevToolsActivePort"
            deadline = monotonic() + 8
            while not port_file.is_file() and browser.poll() is None and monotonic() < deadline:
                sleep(.025)
            if not port_file.is_file():
                raise RuntimeError("Chromium did not open DevTools")
            port = port_file.read_text(encoding="ascii").splitlines()[0]
            with observe_pages(port, browser.pid) as pages:
                yield pages
        finally:
            try:
                browser.wait(timeout=3)
            except subprocess.TimeoutExpired:
                browser.kill()
                browser.wait(timeout=8)


@contextmanager
def observe_pages(port, pid, *, origin=None, socket_collector=None):
    script = Path(__file__).with_name("notification_browser.mjs")
    command = ["node", str(script), str(port)]
    if origin:
        command.append(origin)
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, text=True, encoding="utf8") as driver:
        if socket_collector is not None:
            try:
                socket_collector.track(driver, "cdp-observer")
            except Exception:
                driver.kill()
                raise
        lines = Queue(2)
        reader_stop = Event()

        def offer(line):
            while not reader_stop.is_set():
                try:
                    lines.put(line, timeout=.1)
                    return True
                except Full:
                    continue
            return False

        def read():
            while line := driver.stdout.readline(16384):
                if not offer(line.rstrip()):
                    return
            offer(None)

        reader = Thread(target=read, name="fixture-devtools-observer")
        reader.start()
        pages = BrowserPages(driver, lines, pid)
        try:
            if pages._response() != {"ready": True}:
                raise RuntimeError("DevTools observer did not start")
            yield pages
        finally:
            reader_stop.set()
            driver.stdin.close()
            try:
                driver.wait(timeout=3)
            except subprocess.TimeoutExpired:
                driver.kill()
                driver.wait(timeout=5)
            reader.join(2)
            if reader.is_alive():
                raise RuntimeError("DevTools observer did not stop")
