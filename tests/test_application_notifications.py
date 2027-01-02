"""AC-1 through AC-5 browser checks against the built React workspace and durable inbox."""

from contextlib import closing, contextmanager
import json
import sqlite3
from time import monotonic
import unittest
from unittest.mock import patch

from test_application_http import RelayFixture
from test_event_persistence import IDENTITY
from test_event_recipients import A, B, BOTH, C
from test_notification_browser import InboxFixture, SECOND, THIRD, wait_for
from experiments.application_http import DIST, Principal, serve_application
from experiments.event_recipients import DeliveryKey, Grant, InboxSnapshot, InboxStatus
import notification_browser_fixture as browser
import test_recording_media as media_fixture
from recording_catalog import RecordingCatalog


SURFACES = (".recent", ".notification-dialog")


@unittest.skipUnless(browser.BROWSER_AVAILABLE, "set LAVN_TEST_BROWSER and build the React frontend")
class ApplicationNotifications(InboxFixture, unittest.TestCase):
    @staticmethod
    def open_pages(_origin):
        return browser.browser_pages()

    @contextmanager
    def workspace(self, *, panel=True, clock=monotonic):
        self.assertTrue((DIST / "index.html").is_file(), "build the React frontend first")
        archive = media_fixture.RecordingMediaTests()
        archive.setUp()
        self.addCleanup(archive.doCleanups)
        principals = {"both": Principal(event_cameras=BOTH, recipient=self.contexts[C]),
                      "second": Principal(event_cameras=BOTH, recipient=self.contexts[B])}
        catalog = RecordingCatalog(archive.root, camera_ids=tuple(sorted(BOTH)))
        with serve_application(catalog, RelayFixture(), self.pipeline, principals, clock=clock) as server, \
                self.open_pages(server.origin) as pages:
            self.server, self.pages = server, pages
            pages.call("open", page="app", origin=server.origin, path="/live")
            self.login("both")
            if panel:
                self.click('[aria-label="Notifications"]')
                wait_for(lambda: self.evaluate("Boolean(document.querySelector('.notification-dialog'))"), "global panel")
            yield
        self.assertEqual(server.socket.fileno(), -1)

    def evaluate(self, expression):
        return self.pages.evaluate("app", expression)

    def click(self, selector):
        self.assertTrue(self.evaluate(f"document.querySelector({json.dumps(selector)}).click(); true"))

    def login(self, name):
        wait_for(lambda: self.evaluate("Boolean(document.querySelector('#access-key:enabled'))"), "sign-in form")
        self.evaluate(f"""
            (() => {{
                const input = document.querySelector("#access-key");
                input.value = {json.dumps(self.server.tokens[name])};
                input.form.requestSubmit();
            }})()
        """)
        wait_for(lambda: self.evaluate("Boolean(document.querySelector('.recent'))"), "Live workspace")

    def rows(self, surface):
        return self.evaluate(f"""Array.from(document.querySelectorAll({json.dumps(surface + ' [data-notification]')}),
            row => [row.dataset.notification, row.dataset.notificationPresentation ?? null])""")

    def expect_keys(self, *identities, surfaces=SURFACES):
        wanted = {identity + ":confirmed" for identity in identities}
        for surface in surfaces:
            def matches():
                keys = [key for key, _ in self.rows(surface)]
                return len(keys) == len(wanted) and set(keys) == wanted
            wait_for(matches, f"authorized keys in {surface}")

    def assert_scrubbed(self):
        for surface in SURFACES:
            self.assertEqual(self.rows(surface), [])
            self.assertTrue(self.evaluate(f"""(() => {{
                const surface = document.querySelector({json.dumps(surface)});
                return !/(Event confirmed|camera-[12]|[0-9a-f]{{32}}:confirmed)/.test(surface.innerHTML)
                    && !surface.querySelector('[data-camera], [data-notification-presentation]')
                    && [...surface.querySelectorAll('.notice-list li')].every(row =>
                        row.hidden && row.getClientRects().length === 0 && row.textContent === '' && row.attributes.length === 1);
            }})()"""))

    def expect_unavailable(self):
        wait_for(lambda: self.evaluate(f"""{json.dumps(SURFACES)}.every(selector =>
            document.querySelector(selector).textContent.includes("Notifications temporarily unavailable."))"""),
            "both notification surfaces unavailable")
        self.assertIn("Local session active", self.evaluate("document.querySelector('.server-state').textContent"))
        self.assert_scrubbed()

    def assert_durable(self, recipient, *events):
        path = self.registry.root / f"{recipient}.sqlite3"
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as database:
            keys = {key for key, in database.execute("SELECT key FROM receipt")}
        self.assertEqual(keys, {DeliveryKey(event, recipient).encode() for event in events})

    def observe_presentations(self):
        self.evaluate("""
            window.presentations = {};
            for (const surface of [".recent", ".notification-dialog"]) {
                const root = document.querySelector(surface);
                const observed = { added: [], fresh: [], slots: new Map() };
                window.presentations[surface] = observed;
                new MutationObserver(records => {
                    const fresh = new Set();
                    for (const record of records) {
                        for (const node of record.addedNodes) {
                            const key = node.dataset?.notification;
                            if (key) observed.added.push(key);
                            if (node.dataset?.notificationPresentation === "new") fresh.add(node);
                            for (const row of node.querySelectorAll?.('[data-notification]') ?? []) {
                                observed.added.push(row.dataset.notification);
                                if (row.dataset.notificationPresentation === "new") fresh.add(row);
                            }
                        }
                        const row = record.target;
                        const key = row.dataset?.notification;
                        if (key && record.attributeName === "data-notification-presentation" &&
                            row.dataset.notificationPresentation === "new") fresh.add(row);
                        if (key && !observed.slots.has(key)) observed.slots.set(key, row);
                    }
                    for (const row of fresh) observed.fresh.push(row.dataset.notification);
                }).observe(root, { childList: true, subtree: true, attributes: true,
                    attributeFilter: ['data-notification', 'data-notification-presentation'] });
                for (const row of root.querySelectorAll('[data-notification]'))
                    observed.slots.set(row.dataset.notification, row);
            }
        """)

    def test_same_receipts_keep_presentation_identity_after_outage(self):
        self.event()
        self.deliver()
        with self.workspace():
            self.expect_keys(IDENTITY)
            self.observe_presentations()
            with patch.object(self.pipeline, "browse_inbox", return_value=InboxSnapshot(InboxStatus.UNAVAILABLE)):
                self.expect_unavailable()
            self.expect_keys(IDENTITY)
            identical = self.evaluate(f"""{json.dumps(SURFACES)}.map(surface => {{
                const old = window.presentations[surface];
                const row = document.querySelector(surface + ' [data-notification]');
                return [old.slots.get(row.dataset.notification) === row, old.added, old.fresh];
            }})""")
            self.assertEqual(identical, [[True, [], []], [True, [], []]])
            self.assert_durable(C, IDENTITY)

    def wait_for_polls(self):
        count = """performance.getEntriesByType('resource').filter(
            entry => entry.name.endsWith('/api/notification/inbox')).length"""
        initial = self.evaluate(count)
        wait_for(lambda: self.evaluate(count) >= initial + 4, "two further healthy poll cycles")

    def assert_no_released_rows(self):
        self.assertEqual(self.evaluate(f"""{json.dumps(SURFACES)}.map(surface => {{
            const observed = window.presentations[surface];
            return [observed.added, observed.fresh];
        }})"""), [[[], []], [[], []]])

    def hold_inbox_response(self, ordinal):
        # Hold real response bytes after HTTP release, independently of native fetch cancellation.
        self.evaluate("""
            (() => {
                const original = window.fetch;
                let release;
                const paused = new Promise(resolve => { release = resolve; });
                const gate = window.inboxGate = { release, arrived: false, delivered: false };
                let count = 0;
                let armed = false;
                window.fetch = async (path, options) => {
                    if (path === "/api/session" && !options?.method) armed = true;
                    const hold = armed && path === "/api/notification/inbox" && ++count === %d;
                    const response = await original(path, options);
                    if (!hold) return response;
                    const bytes = await response.arrayBuffer();
                    gate.arrived = true;
                    window.fetch = original;
                    await paused;
                    gate.delivered = true;
                    return new Response(bytes, { status: response.status, headers: response.headers });
                };
            })()
        """ % ordinal)
        wait_for(lambda: self.evaluate("window.inboxGate.arrived"), "held authorized inbox response")

    def release_response(self):
        self.evaluate("window.inboxGate.release()")
        wait_for(lambda: self.evaluate("window.inboxGate.delivered"), "old response delivered to its caller")

    def test_recovery_with_new_receipt_and_revocation_in_both_surfaces(self):
        self.event()
        self.event(SECOND, "camera-2")
        self.deliver()
        with self.workspace():
            self.expect_keys(IDENTITY, SECOND)
            self.observe_presentations()
            self.wait_for_polls()
            with patch.object(self.pipeline, "browse_inbox", return_value=InboxSnapshot(InboxStatus.UNAVAILABLE)):
                self.expect_unavailable()
                self.event(THIRD)
                self.deliver()
                self.registry.change(C, Grant(BOTH, excluded=frozenset({SECOND})))
                self.assert_durable(C, IDENTITY, SECOND, THIRD)
            self.expect_keys(IDENTITY, THIRD)
            self.wait_for_polls()
            self.assertEqual(self.evaluate(f"""{json.dumps(SURFACES)}.map(surface => {{
                const old = window.presentations[surface];
                const rows = [...document.querySelectorAll(surface + ' [data-notification]')];
                return [old.slots.get("{IDENTITY}:confirmed") === rows.find(row =>
                         row.dataset.notification === "{IDENTITY}:confirmed"), old.added, old.fresh,
                         old.slots.get("{SECOND}:confirmed").isConnected];
            }})"""), [[True, [THIRD + ":confirmed"], [THIRD + ":confirmed"], False]] * 2)
            self.registry.change(C, Grant(BOTH))
            self.expect_keys(IDENTITY, SECOND, THIRD)
            self.assertEqual(self.evaluate(f"""{json.dumps(SURFACES)}.map(surface =>
                window.presentations[surface].fresh)"""), [[THIRD + ":confirmed"]] * 2)
            self.assert_durable(C, IDENTITY, SECOND, THIRD)

    def test_revocation_between_staged_response_and_revalidation(self):
        self.event()
        self.deliver()
        with self.workspace():
            self.expect_keys(IDENTITY)
            self.hold_inbox_response(1)
            try:
                self.registry.change(C, Grant(BOTH, excluded=frozenset({IDENTITY})))
            finally:
                self.release_response()
            wait_for(lambda: self.evaluate(f"""{json.dumps(SURFACES)}.every(selector =>
                document.querySelector(selector).textContent.includes('No authorized notifications.'))"""),
                "revocation in the final snapshot")
            self.assert_scrubbed()
            self.assert_durable(C, IDENTITY)

    def test_outage_retains_at_most_eight_anonymous_slots_per_surface(self):
        identities = [f"{index:032x}" for index in range(10, 20)]
        for identity in identities:
            self.event(identity)
            self.deliver()
        with self.workspace():
            self.expect_keys(*identities[-8:])
            with patch.object(self.pipeline, "browse_inbox", return_value=InboxSnapshot(InboxStatus.UNAVAILABLE)):
                self.expect_unavailable()
                self.assertEqual(self.evaluate(f"""{json.dumps(SURFACES)}.map(surface =>
                    document.querySelectorAll(surface + ' .notice-list li').length)"""), [8, 8])
            self.expect_keys(*identities[-8:])
            self.assert_durable(C, *identities)

    def test_late_response_after_principal_replacement_cannot_restore_receipts(self):
        self.event()
        self.event(SECOND, "camera-2")
        self.deliver()
        with self.workspace():
            self.expect_keys(IDENTITY, SECOND)
            self.hold_inbox_response(2)
            try:
                self.assertEqual(self.evaluate(f"""(async () => {{
                    const response = await fetch("/api/session", {{ method: "POST",
                        headers: {{ Authorization: "Bearer " + {json.dumps(self.server.tokens['second'])} }} }});
                    const channel = new BroadcastChannel("lavn-session");
                    channel.postMessage("changed");
                    channel.close();
                    return response.status;
                }})()"""), 200)
                self.login("second")
                self.click('[aria-label="Notifications"]')
                self.expect_keys(SECOND)
                self.observe_presentations()
            finally:
                self.release_response()
            self.wait_for_polls()
            self.expect_keys(SECOND)
            self.assert_no_released_rows()
            self.assertFalse(self.evaluate(f"document.body.innerHTML.includes('{IDENTITY}:confirmed')"))
            self.assert_durable(C, IDENTITY, SECOND)
            self.assert_durable(B, SECOND)

    def test_late_response_after_route_teardown_and_logout(self):
        self.event()
        self.deliver()
        with self.workspace(panel=False):
            self.expect_keys(IDENTITY, surfaces=(".recent",))
            self.hold_inbox_response(2)
            try:
                self.click('a[href="/events"]')
                wait_for(lambda: self.evaluate("!document.querySelector('.recent')"), "route teardown")
                self.registry.change(C, Grant(BOTH, excluded=frozenset({IDENTITY})))
                self.click('a[href="/live"]')
                self.click('[aria-label="Notifications"]')
                wait_for(lambda: self.evaluate("document.querySelector('.recent').textContent.includes('No authorized notifications.')"),
                         "fresh authorization on Live remount")
                wait_for(lambda: self.evaluate("Boolean(document.querySelector('.notification-dialog'))"), "global panel")
                self.observe_presentations()
            finally:
                self.release_response()
            self.wait_for_polls()
            self.assert_scrubbed()
            self.assert_no_released_rows()
            self.click('[aria-label="Close notifications"]')
            self.registry.change(C, Grant(BOTH))
            self.expect_keys(IDENTITY, surfaces=(".recent",))
            self.hold_inbox_response(2)
            try:
                self.click(".sign-out")
                wait_for(lambda: self.evaluate("Boolean(document.querySelector('#access-key:enabled'))"), "logout")
            finally:
                self.release_response()
            self.assertTrue(self.evaluate("!document.querySelector('.application, [data-notification]')"))
            self.assert_durable(C, IDENTITY)
