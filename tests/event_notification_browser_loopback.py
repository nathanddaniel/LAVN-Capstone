"""Independent host-clock Chromium presentation observations during recording."""

from collections import defaultdict
from threading import Event, Thread
from time import monotonic_ns

from test_notification_browser import sign_in, visible, wait_for
from test_recording_http import request
from test_yolox_adapter import distribution
from experiments.event_notifications import Notification
from experiments.event_persistence import EventReadStatus, read_committed_event
from experiments.event_recipients import DeliveryKey
from event_recipient_loopback import _A, _B
from notification_browser_fixture import browser_pages
from notification_http_fixture import COOKIE, MAX_RESPONSE, POLL_MS, PREFIX, serve_notifications


_LABELS = {"A": _A, "B": _B}
_COUNT_ADDS = """
(() => {
  window.presentationAdds = [];
  new MutationObserver(changes => {
    for (const change of changes)
      for (const node of change.addedNodes)
        if (node.dataset?.notification) window.presentationAdds.push(node.dataset.notification);
  }).observe(document.querySelector("#notifications"), {childList:true});
  return true;
})()
"""


class BrowserTrial:
    def __init__(self, case, recipient_trial, psutil):
        self.case, self.trial, self.psutil = case, recipient_trial, psutil
        self.stop = Event()
        self.errors = []
        self.observed = {}
        self.sampled = 0
        self.expected = {"A": (recipient_trial.first, 4), "B": (recipient_trial.second, 1)}

    def start(self, cleanup):
        cleanup.callback(lambda: self.case.assertEqual(self.server.socket.fileno(), -1))
        self.server = cleanup.enter_context(serve_notifications(self.trial.pipeline, self.trial.contexts))
        self.pages = cleanup.enter_context(browser_pages())
        self.cookies = {label: sign_in(self.server, recipient) for label, recipient in _LABELS.items()}
        for label, cookie in self.cookies.items():
            self.pages.open(label, self.server.origin, cookie)
        wait_for(lambda: all(row["status"] == "No notifications"
                             for row in self.pages.inspect(*_LABELS).values()), "both empty recipient pages")
        for label in _LABELS:
            self.case.assertTrue(self.pages.evaluate(label, _COUNT_ADDS))
        self.thread = Thread(target=self._observe, name="fixture-notification-presentation")
        self.thread.start()
        cleanup.callback(self.close)

    def close(self):
        self.stop.set()
        self.thread.join(6)
        self.case.assertFalse(self.thread.is_alive())

    def verify_session_isolation(self, historical, media_path, historical_headers):
        status, _, _ = request(self.server, "GET", PREFIX + "inbox", {"Cookie": historical_headers["Cookie"]})
        self.case.assertEqual(status, 401)
        status, _, _ = request(historical, "GET", media_path, {"Cookie": f"{COOKIE}={self.cookies['A']}"})
        self.case.assertEqual(status, 401)

    def _observe(self):
        try:
            while not self.stop.is_set():
                pages = self.pages.inspect(*_LABELS)
                now = monotonic_ns()
                for label, snapshot in pages.items():
                    for confirmation, text in visible(snapshot).items():
                        event_id = confirmation.removesuffix(":confirmed")
                        key = DeliveryKey(event_id, _LABELS[label])
                        if key in self.observed:
                            continue
                        self.case.assertLess(len(self.observed), 8)
                        camera, _, _ = self.trial.events[event_id]
                        self.case.assertEqual(camera, self.expected[label][0])
                        self.case.assertEqual(text, f"Event confirmed · {camera}")
                        state = read_committed_event(self.trial.source, event_id).status
                        finalized = next((self.trial.archive / camera / "finalized").glob("*.mp4"), None) is not None
                        self.observed[key] = now, state, finalized
                self.sampled += 1
                self.stop.wait(.08)
        except Exception as error:
            self.errors.append(error)

    def verify(self):
        wanted = set()
        for label, (camera, count) in self.expected.items():
            self.case.assertEqual(len(self.trial.seen[camera]), count)
            wanted.update(DeliveryKey(event, _LABELS[label]) for event in self.trial.seen[camera])
        wait_for(lambda: bool(self.errors) or wanted <= set(self.observed),
                 "all expected browser presentations", seconds=8)
        self.close()
        if self.errors:
            raise self.errors[0]
        self.case.assertEqual(self.observed.keys(), wanted)
        final = self.pages.inspect(*_LABELS)
        for label, recipient in _LABELS.items():
            keys = {key.confirmation for key in wanted if key.recipient == recipient}
            self.case.assertEqual(set(visible(final[label])), keys)
            added = self.pages.evaluate(label, "window.presentationAdds")
            self.case.assertCountEqual(added, keys)
        times = defaultdict(list)
        early = set()
        matrix = defaultdict(list)
        responses = list(self.server.responses)
        latency = [duration for _, _, _, _, duration, _ in responses]
        intervals = []
        for recipient in _LABELS.values():
            starts = [when - duration for context, final, when, _, duration, _ in responses
                      if context is self.trial.contexts[recipient] and not final]
            intervals.extend(b - a for a, b in zip(starts, starts[1:]))
        self.case.assertTrue(intervals)
        self.case.assertGreaterEqual(min(intervals), (POLL_MS - 25) * 1_000_000)
        self.case.assertLessEqual(max(row[-1] for row in responses), MAX_RESPONSE)
        for key, (presented, state, finalized) in self.observed.items():
            camera, ordinal, confirmation = self.trial.events[key.event_id]
            receipt = self.trial.receipts[key][0]
            release = min(when for context, final, when, returned, _, _ in responses
                          if context is self.trial.contexts[key.recipient] and final and key.confirmation in returned)
            self.case.assertLessEqual(confirmation, receipt)
            self.case.assertLessEqual(receipt, presented)
            self.case.assertLessEqual(release, presented)
            self.case.assertLessEqual(presented - confirmation, 30_000_000_000)
            times["confirmation_to_inbox"].append(receipt - confirmation)
            times["confirmation_to_http_release"].append(release - confirmation)
            times["inbox_to_visible"].append(presented - receipt)
            times["confirmation_to_visible"].append(presented - confirmation)
            times["http_release_to_visible"].append(presented - release)
            name = next(label for label, recipient in _LABELS.items() if recipient == key.recipient)
            matrix[name].append((ordinal + 1, round((presented - confirmation) / 1e6, 1)))
            if state is EventReadStatus.OPEN and not finalized:
                early.add(camera)
        self.case.assertEqual(early, {self.trial.first, self.trial.second})
        process = self.psutil.Process(self.pages.browser_pid)
        rss = []
        for child in [process, *process.children(recursive=True)]:
            try:
                rss.append(child.memory_info().rss)
            except self.psutil.Error:
                continue
        return {"timing_ms": {label: distribution(values) for label, values in times.items()},
                "presentation_matrix": {label: sorted(rows) for label, rows in matrix.items()},
                "open_before_finalization": sorted(early), "poll_interval_ms": distribution(intervals),
                "http_response_preparation_ms": distribution(latency), "successful_responses": len(responses),
                "requests": self.server.requests, "max_response_bytes": max(row[-1] for row in responses),
                "observations": self.sampled, "chromium_processes": len(rss), "chromium_rss_bytes": sum(rss)}
