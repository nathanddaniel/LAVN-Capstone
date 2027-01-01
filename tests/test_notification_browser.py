"""Authorization, visibility, and lifecycle checks for the disposable inbox."""

from contextlib import contextmanager
from http.cookies import SimpleCookie
import json
from pathlib import Path
from queue import Queue
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic, monotonic_ns, sleep
import unittest
from unittest.mock import patch

from test_recording_http import request
from test_event_persistence import IDENTITY, RUN, confirmation
from test_event_recipients import A, B, C, D, BOTH, FIRST, configured
from experiments.event_notifications import BACKOFF_NS, DISPATCH_NS, Notification, SinkResult
from experiments.event_persistence import EventStore, StoreOutcome
from experiments.event_recipients import Grant, InboxSnapshot, InboxStatus, RecipientDelivery
import notification_browser_fixture as browser
from notification_http_fixture import COOKIE, MAX_RESPONSE, PREFIX, SESSION_SECONDS, serve_notifications


SECOND = "2" * 32
THIRD = "3" * 32


def sign_in(server, name):
    status, headers, _ = request(server, "POST", PREFIX + "session", {
        "Origin": server.origin, "Authorization": "Bearer " + server.tokens[name],
    })
    if status != 200:
        raise RuntimeError("fixture notification session rejected")
    return SimpleCookie(headers["Set-Cookie"])[COOKIE].value


def inbox(server, token=None, *, suffix="", **headers):
    if token is not None:
        headers["Cookie"] = f"{COOKIE}={token}"
    return request(server, "GET", PREFIX + "inbox" + suffix, headers)


def keys(result):
    return {item["key"] for item in json.loads(result[2])["items"]}


class InboxFixture:
    def setUp(self):
        directory = TemporaryDirectory(prefix="lavn-notification-web-test-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.source = self.root / "events.sqlite3"
        self.registry, self.contexts = configured(self.root)
        self.wall = 1000
        with EventStore(self.source, notifications=True) as store:
            self.assertIs(store.claim(RUN), StoreOutcome.APPLIED)
        self.pipeline = self.worker(create=True)

    def worker(self, **options):
        return RecipientDelivery(self.root / "recipient.sqlite3", self.source, self.registry,
                                 utc_ns=lambda: self.wall, **options)

    def event(self, identity=IDENTITY, camera="camera-1"):
        with EventStore(self.source) as store:
            self.assertIs(store.apply(RUN, confirmation(identity, camera=camera)), StoreOutcome.APPLIED)
        alert = Notification(identity)
        self.assertIs(self.pipeline.register(alert, monotonic_ns() + DISPATCH_NS, Event()), SinkResult.ACCEPTED)

    def deliver(self):
        for _ in range(8):
            report = self.pipeline.dispatch_batch(Event())
            self.assertIs(report.storage, StoreOutcome.APPLIED)
            if not report.backlog:
                return
        self.fail("recipient fixture backlog did not settle")

    def server(self, **options):
        return serve_notifications(self.pipeline, self.contexts, **options)


class NotificationHTTPTests(InboxFixture, unittest.TestCase):
    def test_session_and_grant_matrix_isolated_from_recording_and_forged_parameters(self):
        self.registry.change(C, Grant(BOTH, excluded=frozenset({THIRD})))
        self.event()
        self.event(SECOND, "camera-2")
        self.event(THIRD)
        self.deliver()
        with self.server() as server:
            tokens = {name: sign_in(server, name) for name in self.contexts}
            for token in (None, "x" * 43):
                result = inbox(server, token)
                self.assertEqual((result[0], json.loads(result[2])), (401, {"error": "authentication_required"}))
            for token in (None, "wrong"):
                headers = {"Origin": server.origin}
                if token:
                    headers["Authorization"] = "Bearer " + token
                self.assertEqual(request(server, "POST", PREFIX + "session", headers)[0], 401)
            expected = {A: (IDENTITY, THIRD), B: (SECOND,), C: (IDENTITY, SECOND)}
            for recipient, events in expected.items():
                result = inbox(server, tokens[recipient])
                self.assertEqual(result[0], 200)
                self.assertEqual(result[1]["Cache-Control"], "no-store")
                self.assertEqual(keys(result), {Notification(event).key for event in events})
                self.assertTrue(all(set(item) == {"key", "camera"} for item in json.loads(result[2])["items"]))
            denied = inbox(server, tokens[D])
            self.assertEqual((denied[0], json.loads(denied[2])), (403, {"error": "access_denied"}))
            for suffix in ("?recipient=" + B, "?key=" + Notification(SECOND).key, "/camera-2"):
                self.assertEqual(inbox(server, tokens[A], suffix=suffix)[0], 404)
            view = json.loads(inbox(server, tokens[A])[2])["view"]
            self.assertEqual(inbox(server, tokens[B], **{"X-Notification-View": view})[0], 401)
            self.assertEqual(inbox(server, tokens[A], Origin="http://invalid.test")[0], 403)
            self.assertEqual(request(server, "GET", PREFIX + "inbox",
                                     {"Cookie": "lavn_development=" + tokens[A]})[0], 401)
            for route in ("/api/cameras", "/api/media/camera-1", "/api/live/camera-1", "/api/event-artifact"):
                self.assertEqual(request(server, "GET", route, {"Cookie": f"{COOKIE}={tokens[A]}"})[0], 404)
        self.assertEqual(server.socket.fileno(), -1)

    def test_expiry_and_policy_uncertainty_hide_content_then_recover(self):
        self.event()
        self.deliver()
        now = [0]
        with self.server(clock=lambda: now[0]) as server:
            token = sign_in(server, A)
            self.assertEqual(inbox(server, token)[0], 200)
            for fault in ("allow", RuntimeError("fixture unavailable")):
                with patch.object(self.registry, "_evaluate", side_effect=[fault] if isinstance(fault, Exception) else None,
                                  return_value=fault):
                    result = inbox(server, token)
                    self.assertEqual((result[0], json.loads(result[2])), (503, {"error": "unavailable"}))
            self.assertEqual(keys(inbox(server, token)), {Notification(IDENTITY).key})
            now[0] += SESSION_SECONDS
            self.assertEqual(inbox(server, token)[0], 401)
            current = sign_in(server, A)
            server.invalidate(current)
            self.assertEqual(inbox(server, current)[0], 401)

    def test_blocked_http_request_rechecks_revocation_and_bounds_concurrency(self):
        self.event()
        self.deliver()
        with self.server() as server:
            token = sign_in(server, A)
            self.registry.change(A, Grant(frozenset()))
            self.assertEqual(keys(inbox(server, token)), set())
            self.registry.change(A, FIRST)
            entered, release = Event(), Event()
            answer = Queue(1)

            def gate():
                entered.set()
                release.wait(.7)

            server.before_release = gate
            thread = Thread(target=lambda: answer.put(inbox(server, token)))
            thread.start()
            try:
                self.assertTrue(entered.wait(.5))
                self.assertEqual(inbox(server, token)[0], 503)
                self.registry.change(A, Grant(frozenset()))
            finally:
                release.set()
                thread.join(2)
            result = answer.get_nowait()
            self.assertEqual((result[0], keys(result)), (200, set()))
            self.assertFalse(thread.is_alive())

    def test_snapshot_cap_and_transport_acceptance_without_receipt(self):
        self.event()
        stop = Event()
        halted = self.worker(before_publication=lambda _, __, cancelled: cancelled.set())
        self.assertEqual(halted.dispatch_batch(stop).outcomes, ())
        with self.server() as server:
            token = sign_in(server, A)
            self.assertEqual(keys(inbox(server, token)), set())
            self.wall += BACKOFF_NS
            self.deliver()
            self.assertEqual(keys(inbox(server, token)), {Notification(IDENTITY).key})
            identities = [f"{i:032x}" for i in range(40, 50)]
            for identity in identities:
                self.event(identity)
                self.deliver()
            result = inbox(server, token)
            self.assertLessEqual(len(result[2]), MAX_RESPONSE)
            self.assertEqual(keys(result), {Notification(identity).key for identity in identities[-8:]})
            oversized = InboxSnapshot(InboxStatus.READY, ((Notification(IDENTITY).key, "x" * MAX_RESPONSE),))
            with patch.object(self.pipeline, "browse_inbox", return_value=oversized):
                result = inbox(server, token)
            self.assertEqual((result[0], json.loads(result[2])), (503, {"error": "unavailable"}))

    def test_server_socket_deadline_does_not_pretend_to_cancel_a_blocked_callback(self):
        entered, release, returned = Event(), Event(), Event()
        with self.server() as server:
            token = sign_in(server, A)

            def slow(_final):
                entered.set()
                release.wait(3)
                returned.set()

            server.before_read = slow
            outcomes = Queue(1)

            def fetch():
                try:
                    outcomes.put(inbox(server, token)[0])
                except OSError:
                    outcomes.put("disconnected")

            thread = Thread(target=fetch)
            thread.start()
            try:
                self.assertTrue(entered.wait(.5))
                self.assertEqual(outcomes.get(timeout=1.8), "disconnected")
                self.assertFalse(returned.is_set())
            finally:
                release.set()
                thread.join(2)
            self.assertTrue(returned.wait(.5))


def wait_for(check, label, *, seconds=5):
    deadline = monotonic() + seconds
    while monotonic() < deadline:
        if value := check():
            return value
        sleep(.025)
    raise AssertionError(f"Timed out waiting for {label}")


def visible(sample):
    items = sample["items"]
    if not all(item["visible"] for item in items) or len(items) != len({item["key"] for item in items}):
        raise AssertionError("Observed hidden or duplicate rendered notification")
    return {item["key"]: item["text"] for item in items}


_GATE = """
(() => {
  const fetchOriginal = window.fetch;
  window.addedKeys = [];
  new MutationObserver(changes => {
    for (const change of changes)
      for (const node of change.addedNodes)
        if (node.dataset?.notification) window.addedKeys.push(node.dataset.notification);
  }).observe(document.querySelector("#notifications"), {childList:true});
  window.fetch = async (path, options) => {
    const result = await fetchOriginal(path, options);
    if (window.hold === (options.headers["X-Notification-View"] ? "final" : "stage") &&
        result.ok && (await result.clone().json()).items.length) {
      window.hold = null;
      await new Promise(resolve => { window.release = () => { window.release = null; resolve(); }; });
    }
    return result;
  };
  return true;
})()
"""


@unittest.skipUnless(browser.BROWSER_AVAILABLE, "requires local Chromium and Node")
class NotificationChromiumTests(InboxFixture, unittest.TestCase):
    @contextmanager
    def browser(self):
        with self.server() as server, browser.browser_pages() as pages:
            yield server, pages

    def test_visible_matrix_repeated_polling_keeps_one_presentation_and_safe_text(self):
        self.event()
        self.event(SECOND, "camera-2")
        self.deliver()
        with self.browser() as (server, pages):
            for name, recipient in zip("ABCD", (A, B, C, D)):
                pages.open(name, server.origin, sign_in(server, recipient))
            expected = {"A": {Notification(IDENTITY).key: "Event confirmed · camera-1"},
                        "B": {Notification(SECOND).key: "Event confirmed · camera-2"},
                        "C": {Notification(IDENTITY).key: "Event confirmed · camera-1",
                              Notification(SECOND).key: "Event confirmed · camera-2"},
                        "D": {}}

            def sample():
                states = pages.inspect("A", "B", "C", "D")
                return {name: visible(state) for name, state in states.items()} == expected and states["D"]["status"] == (
                    "Notification access unavailable")

            wait_for(sample, "isolated visible matrix", seconds=8)
            self.assertTrue(pages.evaluate("A", _GATE))
            before = sum(final and context is self.contexts[A] for context, final, *rest in list(server.responses))
            wait_for(lambda: sum(final and context is self.contexts[A] for context, final, *rest in list(server.responses))
                     >= before + 2, "two recurring polls")
            self.assertTrue(sample())
            self.assertEqual(pages.evaluate("A", "window.addedKeys"), [])
            self.assertEqual(pages.evaluate("C", 'document.querySelectorAll("#notifications li *").length'), 0)

    def test_transport_acceptance_alone_is_invisible_and_text_is_literal(self):
        self.event()
        stopped = Event()
        receiver = self.worker(before_publication=lambda _, __, stop: stop.set())
        self.assertEqual(receiver.dispatch_batch(stopped).outcomes, ())
        with self.browser() as (server, pages):
            pages.open("A", server.origin, sign_in(server, A))
            wait_for(lambda: pages.inspect("A")["A"]["status"] == "No notifications", "no receipt on screen")
            self.assertEqual(visible(pages.inspect("A")["A"]), {})
            self.wall += BACKOFF_NS
            self.deliver()
            item = Notification(IDENTITY).key
            wait_for(lambda: set(visible(pages.inspect("A")["A"])) == {item}, "durable receipt appears")
            # The actual reader validates the camera through the event store. Independently
            # exercise the renderer with hostile text on the trusted fixture side.
            literal = "<b>fixture</b>"
            supplied = InboxSnapshot(InboxStatus.READY, ((item, literal),))
            with patch.object(self.pipeline, "browse_inbox", return_value=supplied):
                wait_for(lambda: visible(pages.inspect("A")["A"]).get(item, "").endswith(literal), "literal text")
                self.assertEqual(pages.evaluate("A", 'document.querySelectorAll("#notifications li b").length'), 0)

    def test_queued_revocation_before_final_validation_and_recovery(self):
        with self.browser() as (server, pages):
            pages.open("A", server.origin, sign_in(server, A))
            wait_for(lambda: pages.inspect("A")["A"]["status"] == "No notifications", "empty inbox")
            pages.evaluate("A", _GATE)
            pages.evaluate("A", 'window.hold = "stage"; true')
            self.event()
            self.deliver()
            wait_for(lambda: pages.evaluate("A", "Boolean(window.release)"), "queued authorized response")
            self.registry.change(A, Grant(frozenset()))
            before = len(server.responses)
            pages.evaluate("A", "window.release(); true")
            wait_for(lambda: any(final and context is self.contexts[A] and not returned
                     for context, final, _, returned, *_ in list(server.responses)[before:]),
                     "empty revalidated response")
            self.assertEqual(visible(pages.inspect("A")["A"]), {})
            self.assertEqual(pages.evaluate("A", "window.addedKeys"), [])
            self.registry.change(A, FIRST)
            wait_for(lambda: visible(pages.inspect("A")["A"]), "restored authorized contents")
            start = monotonic()
            self.registry.change(A, Grant(frozenset()))
            wait_for(lambda: not visible(pages.inspect("A")["A"]), "displayed content removal", seconds=2)
            elapsed = monotonic() - start
            self.assertLessEqual(elapsed, 2)
            print({"notification_revocation_removal_ms": round(elapsed * 1000, 1)}, flush=True)

    def test_obsolete_session_response_invalidation_and_service_failure(self):
        self.event()
        self.event(SECOND, "camera-2")
        self.deliver()
        with self.browser() as (server, pages):
            a, b = sign_in(server, A), sign_in(server, B)
            pages.open("recipient", server.origin, a)

            def onscreen():
                return visible(pages.inspect("recipient")["recipient"])

            wait_for(onscreen, "A visible")
            pages.evaluate("recipient", _GATE)
            pages.evaluate("recipient", 'window.hold = "final"; true')
            wait_for(lambda: pages.evaluate("recipient", "Boolean(window.release)"), "A response outstanding")
            pages.switch("recipient", b)
            pages.evaluate("recipient", "window.release(); true")
            expected = Notification(SECOND).key
            wait_for(lambda: set(onscreen()) == {expected}, "B visible")
            self.assertEqual(pages.evaluate("recipient", "window.addedKeys"), [expected])
            server.invalidate(a)
            pages.evaluate("recipient", 'window.originalRow = document.querySelector("#notifications li"); true')
            with patch.object(self.pipeline, "browse_inbox", return_value=InboxSnapshot(InboxStatus.UNAVAILABLE)):
                wait_for(lambda: (s := pages.inspect("recipient")["recipient"])["status"] ==
                         "Notifications temporarily unavailable" and not visible(s), "server failure clears display")
                self.assertEqual(pages.evaluate("recipient", """
                  document.querySelector("#notifications").hidden && window.originalRow.textContent === "" &&
                  !window.originalRow.hasAttribute("data-notification")
                """), True)
            wait_for(lambda: set(onscreen()) == {expected}, "service recovery")
            self.assertEqual(pages.evaluate("recipient", """
              window.originalRow === document.querySelector("#notifications li") && window.addedKeys.length === 1
            """), True)
            entered, release = Event(), Event()

            def gate(_final):
                entered.set()
                release.wait(.7)

            server.before_read = gate
            try:
                self.assertTrue(entered.wait(1.2))
                start = monotonic()
                server.invalidate(b)
            finally:
                release.set()
                server.before_read = None
            wait_for(lambda: not onscreen(), "expired in-flight session cleared", seconds=2)
            elapsed = monotonic() - start
            self.assertLessEqual(elapsed, 2)
            self.assertEqual(pages.inspect("recipient")["recipient"]["status"], "Notification access unavailable")
            print({"notification_invalidation_removal_ms": round(elapsed * 1000, 1)}, flush=True)
