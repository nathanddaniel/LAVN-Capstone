"""EC-9 disposable RTSP integration using actual trusted model host results."""

from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
import json
import os
from secrets import token_urlsafe
import sqlite3
import subprocess
from sys import getsizeof
from threading import Event, Lock, Thread
from time import monotonic, monotonic_ns, perf_counter_ns, sleep
import unittest
from unittest.mock import patch
from uuid import uuid4

import test_detector_input as detector
import test_recording_faults as faults
import test_recording_http as historical
from test_yolox_adapter import distribution
from camera_config import Camera
from experiments.detector_input import DetectorProfile, DetectorReader, InputState, LatestFrame
from experiments.event_confirmation import ClosureReason, EventConfirmation, EventRule, SourceContext
from experiments.event_notifications import DISPATCH_NS, NotificationWorker, SinkResult
from experiments.event_persistence import EventDelivery, EventReadStatus, EventStore, StoreOutcome, read_committed_event
from experiments.model_adapter import Finding, FindingKind, HostState, ModelSpec, ResultFailure, TrustedRegistry
import ingest_cameras as ingest
from live_recording_index import LiveRecordingIndex
import recording
from recording_catalog import RecordingCatalog
from recording_http import DevelopmentGrant
from recording_index import RecordingIndex
from recording_media import AuthorizationDecision


@unittest.skipUnless(os.environ.get("LAVN_RUN_EVENT_CONFIRMATION") == "1"
                     and faults.FFMPEG and faults.FFPROBE and faults.MEDIAMTX and detector.psutil,
                     "enable LAVN_RUN_EVENT_CONFIRMATION with FFmpeg, FFprobe, MediaMTX and psutil")
class EventLoopbackTests(unittest.TestCase):
    setUp = detector.DetectorInputLiveTests.setUp
    wait = detector.DetectorInputLiveTests.wait
    listener_ready = detector.DetectorInputLiveTests.listener_ready
    publisher = detector.DetectorInputLiveTests.publisher
    url = detector.DetectorInputLiveTests.url
    archived = detector.DetectorInputLiveTests.archived
    verify_export = detector.DetectorInputLiveTests.verify_export

    def test_confirm_clear_fail_and_replace_while_both_recorders_run(self):
        self.run_confirmation_fixture(persist=False)

    @unittest.skipUnless(os.environ.get("LAVN_RUN_EVENT_PERSISTENCE") == "1",
                         "enable LAVN_RUN_EVENT_PERSISTENCE for SQLite delivery and contention")
    def test_persist_and_replay_while_both_recorders_run(self):
        self.run_confirmation_fixture(persist=True)

    @unittest.skipUnless(os.environ.get("LAVN_RUN_EVENT_NOTIFICATIONS") == "1",
                         "enable LAVN_RUN_EVENT_NOTIFICATIONS for the local test sink")
    def test_notifications_dispatch_while_both_recorders_run(self):
        self.run_confirmation_fixture(persist=True, notify=True)

    @unittest.skipUnless(os.environ.get("LAVN_RUN_EVENT_RECIPIENTS") == "1",
                         "enable LAVN_RUN_EVENT_RECIPIENTS for the authorized recipient fixture")
    def test_authorized_recipient_receipts_while_both_recorders_run(self):
        self.run_confirmation_fixture(persist=True, recipients=True)

    @unittest.skipUnless(os.environ.get("LAVN_RUN_BROWSER_NOTIFICATIONS") == "1",
                         "enable LAVN_RUN_BROWSER_NOTIFICATIONS for the Chromium recipient fixture")
    def test_browser_notification_presentation_while_both_recorders_run(self):
        self.run_confirmation_fixture(persist=True, recipients=True, browser_notifications=True)

    def run_confirmation_fixture(self, *, persist, notify=False, recipients=False, browser_notifications=False,
                                 application=False):
        first, second = cameras = detector.CAMERAS
        expected = {
            first: ["confirmed", "cleared", "confirmed", "source_invalidated",
                    "confirmed", "context_replaced", "confirmed", "source_invalidated"],
            second: ["confirmed", "evidence_unavailable"],
        }
        cue_lock = Lock()
        cues = dict.fromkeys(cameras, "negative")
        positive = Finding(FindingKind.OBJECT, "person", .9)

        class ScriptedFixture:
            spec = ModelSpec("event-fixture", "1", "Scripted event fixture", DetectorProfile(),
                             frozenset({FindingKind.OBJECT}))

            @staticmethod
            def validate_config(config):
                if config:
                    raise ValueError("fixture accepts no options")
                return {}

            def initialize(self, config, cancel):
                pass

            def reset(self, generation):
                pass

            def process(self, frame, cancel):
                with cue_lock:
                    cue = cues[frame.camera]
                    if cue == "single":
                        cues[frame.camera] = "negative"
                if cue == "failure":
                    raise RuntimeError("scripted inference failure")
                return (positive,) if cue in ("single", "positive") else ()

            def close(self):
                pass

        rule = EventRule(FindingKind.OBJECT, "person", .8)
        engine = EventConfirmation()
        registry = TrustedRegistry((ScriptedFixture,), default=ScriptedFixture.spec.identifier)
        slots = {camera: LatestFrame(camera, ScriptedFixture.spec.profile) for camera in cameras}
        hosts = {camera: registry.host(slot) for camera, slot in slots.items()}
        readers, publishers, contexts, latest = {}, {}, {}, {}
        recorders = {camera: [] for camera in cameras}
        transitions = {camera: [] for camera in cameras}
        seen = Counter()
        decision_ns = deque(maxlen=2048)
        tick_ns = deque(maxlen=8192)
        state_peak = 0
        markers = {}
        stop, lock = Event(), Lock()
        popen = subprocess.Popen
        archive = self.root / "event-archive"
        archive.mkdir()
        persistence_ns = deque(maxlen=128)
        persistence_outcomes = Counter()
        additional_exports = []
        run_id = uuid4().hex
        event_path = self.root / "events.sqlite3"
        recipient_trial = None
        registered, accepted = {}, {}
        worker_stop = Event()
        worker_outcomes = []
        notification_lock = Lock()
        queue_samples = deque(maxlen=32)

        def queue_depth():
            uri = event_path.resolve().as_uri() + "?mode=ro"
            with closing(sqlite3.connect(uri, uri=True, timeout=.05)) as db:
                return db.execute("""
                    SELECT count(*) FROM notification_outbox WHERE status IN ('pending','in_flight','retry')
                    """).fetchone()[0]

        def local_sink(notification, deadline, cancelled):
            # Fixture-only observations. The worker's payload carries neither camera nor recording details.
            observed = read_committed_event(event_path, notification.event_id)
            if observed.status not in (EventReadStatus.OPEN, EventReadStatus.CLOSED):
                return SinkResult.RETRY
            camera = observed.event.confirmation.context.camera
            finalized = len(self.archived(index, camera))
            depth = queue_depth()
            process = detector.psutil.Process(os.getpid())
            usage = process.memory_info().rss, process.num_threads()
            now = monotonic_ns()
            if cancelled.is_set() or now >= deadline:
                return SinkResult.RETRY
            with notification_lock:
                accepted.setdefault(notification.key, (now, deadline - DISPATCH_NS, camera, finalized,
                                                      observed.status.value, len(notification.encode()), usage))
                queue_samples.append(depth)
            return SinkResult.ACCEPTED

        def verify_notifications():
            available = {item.event_id + ":confirmed": item for items in transitions.values()
                         for item in items if item.reason is None}
            self.assertEqual(len(available), 5)
            self.wait(lambda: len(accepted) == len(available), "all confirmed events accepted by the local sink")
            with closing(sqlite3.connect(event_path)) as db:
                rows = dict(db.execute("SELECT confirmation_id, attempts FROM notification_outbox WHERE status='accepted'"))
                self.assertEqual(db.execute("SELECT count(*) FROM notification_outbox").fetchone(), (5,))
            self.assertEqual(rows, dict.fromkeys(available, 1))
            self.assertEqual(set(registered), set(accepted))
            register_samples, accept_samples, dispatch_samples = [], [], []
            early = set()
            payload_sizes, usages = [], []
            for key, item in available.items():
                when, dispatch, camera, finalized, state, payload_bytes, usage = accepted[key]
                self.assertEqual(camera, item.context.camera)
                self.assertGreaterEqual(when, dispatch)
                self.assertLessEqual(when - item.confirmed_ns, 30_000_000_000)
                self.assertGreaterEqual(registered[key], item.confirmed_ns)
                if finalized == 0 and state == "open":
                    early.add(camera)
                register_samples.append(registered[key] - item.confirmed_ns)
                accept_samples.append(when - item.confirmed_ns)
                dispatch_samples.append(when - dispatch)
                payload_sizes.append(payload_bytes)
                usages.append(usage)
            self.assertEqual(early, set(cameras))
            self.assertEqual(queue_depth(), 0)
            index_uri = index.database_path.resolve().as_uri() + "?mode=ro"
            with closing(sqlite3.connect(index_uri, uri=True)) as db:
                self.assertEqual(db.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
                self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
            return {"notifications": len(available), "confirmation_to_durable_observation_ms": distribution(register_samples),
                    "confirmation_to_accept_ms": distribution(accept_samples), "dispatch_to_accept_ms": distribution(dispatch_samples),
                    "accepted_while_open_before_first_finalization": sorted(early),
                    "sampled_queue_peak": max(queue_samples), "final_queue_depth": 0,
                    "payload_bytes": max(payload_sizes), "sampled_shared_process_rss": max(rss for rss, _ in usages),
                    "sampled_shared_process_threads": max(threads for _, threads in usages)}

        class TimedStore(EventStore):
            def apply(self, run_id, transition):
                started = perf_counter_ns()
                outcome = super().apply(run_id, transition)
                persistence_ns.append(perf_counter_ns() - started)
                persistence_outcomes[outcome.value] += 1
                if notify and outcome is StoreOutcome.APPLIED and transition.reason is None:
                    registered[transition.event_id + ":confirmed"] = monotonic_ns()
                if recipient_trial is not None and outcome is StoreOutcome.APPLIED and transition.reason is None:
                    recipient_trial.committed(transition)
                return outcome

        if persist:
            event_store = TimedStore(event_path, notifications=notify or recipients)
            self.addCleanup(event_store.close)
            self.assertIs(event_store.claim(run_id), StoreOutcome.APPLIED)
            delivery = EventDelivery(event_store, run_id)

        def cue(camera, mode):
            with cue_lock:
                cues[camera] = mode

        def verify(frame):
            serial = detector.read_marker(frame.data, frame.image)
            source = publishers[frame.camera]
            if (serial >> 16 != source.tag or (serial & 65535) >= len(source.references)
                    or serial <= markers.get(frame.camera, -1)):
                return False
            markers[frame.camera] = serial
            return True

        def track(command, *args, **kwargs):
            child = popen(command, *args, **kwargs)
            if "-progress" in command:
                with lock:
                    recorders[kwargs["cwd"].parents[1].name].append(child)
            return child

        def append(batch):
            self.assertLessEqual(len(batch), len(cameras))
            if recipient_trial is not None:
                for item in batch:
                    if item.reason is None:
                        recipient_trial.expect(item)
            if persist:
                self.assertTrue(all(outcome is StoreOutcome.APPLIED for outcome in delivery.deliver(batch)))
            for item in batch:
                camera = item.context.camera
                index = len(transitions[camera])
                self.assertLess(index, len(expected[camera]))
                label = "confirmed" if item.reason is None else item.reason.value
                self.assertEqual(label, expected[camera][index])
                self.assertIsNone(item.capture_utc)
                transitions[camera].append(item)

        def register(camera):
            # Read lifecycle identity from the owned slot and host, never from results.
            state, generation, _, _ = slots[camera].snapshot()
            if state is not InputState.CURRENT:
                return False
            host = hosts[camera]
            spec = host.selection.spec
            context = SourceContext(camera, spec.identifier, spec.version, host.activation_id, generation)
            if contexts.get(camera) != context:
                append(engine.register(context, rule))
                contexts[camera] = context
            return True

        def collect(enabled):
            nonlocal state_peak
            for camera, host in hosts.items():
                if enabled and not register(camera):
                    continue
                result = host.take_result()
                if result is None or not enabled:
                    continue
                context = contexts[camera]
                # A slot may change generation between the trusted snapshot and retrieval.
                # The engine will reject that result until the next trusted registration.
                self.assertEqual((result.camera, result.model_id, result.model_version, result.activation_id),
                                 (context.camera, context.model_id, context.model_version, context.activation_id))
                if result.reader_generation != context.reader_generation:
                    self.assertFalse(engine.observe(result))
                    continue
                latest[camera] = result
                label = "failure" if result.failure else "positive" if result.findings else "negative"
                seen[camera, label] += 1
                started = perf_counter_ns()
                batch = engine.observe(result)
                decision_ns.append(perf_counter_ns() - started)
                append(batch)
            if enabled:
                started = perf_counter_ns()
                expired = engine.tick()
                tick_ns.append(perf_counter_ns() - started)
                append(expired)
                # Sample shallow owned state, excluding shared immutable rule/context records.
                owned = getsizeof(engine) + getsizeof(vars(engine)) + getsizeof(engine._cameras)
                for state in engine._cameras.values():
                    owned += getsizeof(state) + getsizeof(vars(state))
                    for item in (state.last_seen, state.run_first, state.active):
                        if item is not None:
                            owned += getsizeof(item) + getsizeof(vars(item))
                    if state.active is not None:
                        for item in (state.active.first_qualifying, state.active.confirmation, state.active.last_qualifying):
                            owned += getsizeof(item) + getsizeof(vars(item))
                state_peak = max(state_peak, owned)

        def sample(meter):
            with lock:
                recorder_pids = [items[-1].pid for items in recorders.values() if items]
            meter.sample({"python": [os.getpid()], "relay": [self.relay.pid],
                          "publishers": [source.process.pid for source in publishers.values()],
                          "recorders": recorder_pids, "decoders": [reader.snapshot()[0] for reader in readers.values()]})

        def paced_window(seconds, enabled):
            meter = detector.Resources()
            start = next_sample = monotonic()
            while (now := monotonic()) < start + seconds:
                self.assertLess(now, self.deadline)
                collect(enabled)
                if now >= next_sample:
                    sample(meter)
                    next_sample += .5
                sleep(.01)
            return meter.report(seconds)

        def await_evidence(predicate, label, timeout=10):
            def check():
                collect(True)
                return predicate()
            return self.wait(check, label, timeout)

        def change_host(camera):
            old = hosts[camera]
            self.assertTrue(old.close())
            self.assertIsNone(old.take_result())
            replacement = registry.host(slots[camera])
            hosts[camera] = replacement
            replacement.start()
            cleanup.callback(replacement.close)
            self.assertNotEqual(old.activation_id, replacement.activation_id)
            return replacement

        def run_scenario():
            cue(first, "single")
            await_evidence(lambda: seen[first, "positive"] == 1, "single isolated positive")
            before = seen[first, "negative"]
            await_evidence(lambda: seen[first, "negative"] >= before + 2, "negative observations after isolated positive")
            self.assertFalse(transitions[first])
            cue(first, "positive")
            await_evidence(lambda: len(transitions[first]) == 1, "first confirmed event")
            cue(first, "negative")
            await_evidence(lambda: len(transitions[first]) == 2, "valid negative closure")
            self.assertEqual(transitions[first][0].event_id, transitions[first][1].event_id)

            cue(first, "positive")
            cue(second, "positive")
            await_evidence(lambda: len(transitions[first]) == 3 and len(transitions[second]) == 1,
                           "independent active events")
            cue(second, "failure")
            await_evidence(lambda: seen[second, "failure"] == 1, "actual failed host result")
            self.assertIs(latest[second].failure, ResultFailure.INFERENCE)
            self.assertIs(hosts[second].state, HostState.FAILED)
            await_evidence(lambda: len(transitions[second]) == 2, "missing evidence timeout")
            self.assertEqual(transitions[second][0].event_id, transitions[second][1].event_id)
            self.assertEqual(len(transitions[first]), 3)
            cue(second, "negative")
            change_host(second)
            await_evidence(lambda: latest[second].activation_id == hosts[second].activation_id,
                           "second host resumes successful results")

            previous_context = contexts[first]
            self.assertTrue(readers[first].interrupt_decoder())
            append(engine.invalidate(contexts.pop(first)))
            def reconnected():
                result = latest[first]
                return (contexts.get(first) is not None and contexts[first].reader_generation > previous_context.reader_generation
                        and result.reader_generation == contexts[first].reader_generation and len(transitions[first]) == 5)
            # Avoid re-registering the interrupted generation before the decoder invalidates it.
            self.wait(lambda: slots[first].snapshot()[1] > previous_context.reader_generation, "new detector generation")
            await_evidence(reconnected, "confirmed event from the new detector generation")
            old_result = latest[first]
            change_host(first)
            self.assertTrue(register(first))
            self.assertFalse(engine.observe(old_result))
            await_evidence(lambda: len(transitions[first]) == 7, "new activation confirms fresh evidence")
            self.assertEqual(transitions[first][4].event_id, transitions[first][5].event_id)
            self.assertNotEqual(transitions[first][4].event_id, transitions[first][6].event_id)

        def verify_persistence():
            replays = 0
            for camera in cameras:
                for opened, closed in zip(transitions[camera][::2], transitions[camera][1::2]):
                    stored = event_store.read(opened.event_id)
                    self.assertEqual((stored.run_id, stored.confirmation, stored.terminal), (run_id, opened, closed))
                    self.assertEqual(stored.confirmation.context.camera, camera)
                    self.assertEqual(delivery.deliver((opened, closed)), (StoreOutcome.ALREADY_APPLIED,) * 2)
                    replays += 2

            retry = []
            with closing(sqlite3.connect(event_path, isolation_level=None)) as blocker:
                blocker.execute("BEGIN IMMEDIATE")
                lock_start = perf_counter_ns()
                before = {camera: {item.segment_id for item in self.archived(index, camera)} for camera in cameras}
                host_before = {camera: hosts[camera].telemetry()[0]["completed"] for camera in cameras}
                admitted_before = {camera: slots[camera].snapshot()[3]["admitted"] for camera in cameras}

                def new_exports():
                    latest_exports = {camera: [item for item in self.archived(index, camera)
                                               if item.segment_id not in before[camera]] for camera in cameras}
                    return latest_exports if all(latest_exports.values()) else None

                # Keep a reserved write lock on the event database through a fresh recorder publication.
                extra = self.wait(new_exports, "both recorders publish while event database is write-locked", 40)
                additional_exports.extend(items[0] for items in extra.values())
                publication_wait_ms = (perf_counter_ns() - lock_start) / 1e6
                for camera in cameras:
                    self.assertEqual(len(recorders[camera]), 1)
                    self.assertIsNone(recorders[camera][0].poll())
                    self.assertGreater(slots[camera].snapshot()[3]["admitted"], admitted_before[camera])
                    self.assertGreater(hosts[camera].telemetry()[0]["completed"], host_before[camera])

                def release_on_retry(delay):
                    retry.append(delay)
                    blocker.rollback()
                    sleep(delay)

                contended = EventDelivery(event_store, run_id, wait=release_on_retry)
                retry_start = perf_counter_ns()
                self.assertEqual(contended.deliver((transitions[first][0],)), (StoreOutcome.ALREADY_APPLIED,))
                retry_ms = (perf_counter_ns() - retry_start) / 1e6
                self.assertEqual(len(retry), 1)
                self.assertEqual(persistence_outcomes["busy"], 1)
                self.assertEqual(contended.pending, ())

            with closing(sqlite3.connect(event_path)) as db:
                self.assertEqual(db.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
                self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
                counts = db.execute("SELECT count(*), count(terminal_id) FROM events").fetchone()
            self.assertEqual(counts, (5, 5))
            print(json.dumps({"persistence": {"confirmed": counts[0], "terminal": counts[1], "replays": replays + 1,
                                             "apply_ms": distribution(persistence_ns), "outcomes": persistence_outcomes,
                                             "retry_ms": retry_ms, "database_bytes": event_path.stat().st_size,
                                             "write_locked_publication_wait_ms": publication_wait_ms,
                                             "new_indexed_while_event_db_locked": {c: len(items) for c, items in extra.items()}}}),
                  flush=True)

        def confirm_after_desktop_close():
            from event_recipient_loopback import _B, _C
            from experiments.event_recipients import DeliveryKey

            # The original five presentations have already been checked. Drive a new
            # confirmation through the same live model, outbox and durable inbox pipeline.
            previous = len(transitions[second])
            expected[second].extend(("confirmed", "source_invalidated"))
            recipient_trial.expected[second] += ((_B, _C),)
            contexts.pop(second)
            cue(first, "negative")
            cue(second, "positive")
            await_evidence(lambda: len(transitions[second]) == previous + 1,
                           "new backend confirmation after native close")
            confirmation = transitions[second][-1]
            append(engine.invalidate(contexts.pop(second)))
            cue(second, "negative")
            keys = [DeliveryKey(confirmation.event_id, recipient) for recipient in (_B, _C)]
            self.wait(lambda: all(key in recipient_trial.receipts for key in keys),
                      "two independently read durable receipts after native close")
            event = event_store.read(confirmation.event_id)
            self.assertEqual(event.confirmation, confirmation)
            self.assertIsNotNone(event.terminal)
            return {label: round((recipient_trial.receipts[key][0] - confirmation.confirmed_ns) / 1e6)
                    for label, key in zip(("B", "C"), keys)}

        store = recording.RecordingStore(recording.RecordingConfig(archive, 256_000_000, 1),
                                         faults.FFPROBE, on_publish=lambda item: indexer.notify(item))
        index = RecordingIndex(archive, camera_ids=cameras, ffprobe=faults.FFPROBE)
        indexer = LiveRecordingIndex(store, cameras)
        browser_trial = application_trial = None
        if recipients:
            from event_recipient_loopback import RecipientTrial

            recipient_trial = RecipientTrial(self, self.root, event_path, run_id, cameras, archive, detector.psutil,
                                             steady=browser_notifications or application)
        if browser_notifications:
            from event_notification_browser_loopback import BrowserTrial
            from notification_browser_fixture import BROWSER_AVAILABLE

            self.assertTrue(BROWSER_AVAILABLE, "configure local Chromium and Node for the requested opt-in")
            browser_trial = BrowserTrial(self, recipient_trial, detector.psutil)
        with ExitStack() as cleanup:
            indexer.start()
            cleanup.callback(indexer.shutdown)
            if recipient_trial is not None:
                recipient_trial.start(cleanup)
            if browser_trial is not None:
                browser_trial.start(cleanup)
            if notify:
                worker = NotificationWorker(event_path, local_sink)
                thread = Thread(target=lambda: worker_outcomes.append(worker.serve(worker_stop)), daemon=True)
                thread.start()

                def shutdown_worker():
                    self.assertTrue(worker.shutdown(worker_stop, thread))
                    self.assertEqual(worker_outcomes, [StoreOutcome.APPLIED])

                cleanup.callback(shutdown_worker)
            for tag, camera in enumerate(cameras, 1):
                publishers[camera] = self.publisher(camera, tag, cleanup)
            self.wait(lambda: all(len(source.references) >= 15 for source in publishers.values()), "both publishers")
            if application:
                from application_loopback import ApplicationTrial

                application_trial = ApplicationTrial(self, recipient_trial, detector.psutil, catalog=RecordingCatalog(
                    archive, camera_ids=cameras), publishers=publishers)
                application_trial.start(cleanup)
            with patch.object(subprocess, "Popen", track), ThreadPoolExecutor(2) as pool:
                jobs = []
                try:
                    for camera, slot in slots.items():
                        jobs.append(pool.submit(ingest.supervise_camera, faults.FFMPEG,
                                                Camera(camera, self.url("recorder", camera)), stop, store=store))
                        reader = DetectorReader(faults.FFMPEG, self.url(camera, camera), slot, verify=verify)
                        readers[camera] = reader
                        reader.start()
                        cleanup.callback(reader.close)
                        hosts[camera].start()
                        cleanup.callback(hosts[camera].close)
                    if application_trial is not None:
                        application_trial.warm()
                    self.wait(lambda: all(slot.snapshot()[3].get("admitted", 0) >= 15 for slot in slots.values()),
                              "both detector readers deliver distinct marked frames")
                    baseline = paced_window(10, False)
                    before = {camera: slot.snapshot()[3]["admitted"] for camera, slot in slots.items()}
                    # Matched steady resource sample before scripted model/lifecycle changes.
                    instrumented = paced_window(10, True)
                    admissions = {camera: slot.snapshot()[3]["admitted"] - before[camera]
                                  for camera, slot in slots.items()}
                    for count in admissions.values():
                        self.assertTrue(40 <= count <= 60, admissions)
                    run_scenario()
                    archived = {}
                    for camera in cameras:
                        archived[camera] = await_evidence(
                            lambda: (items if len(items := self.archived(index, camera)) >= 2 else None),
                            "both independent recorders publish and index", timeout=55)
                    self.assertTrue(all(len(items) == 1 and items[0].poll() is None for items in recorders.values()))
                    catalog = RecordingCatalog(archive, camera_ids=cameras)
                    token = token_urlsafe(24)
                    with historical.running_server(catalog, DevelopmentGrant(frozenset(cameras)), token) as server:
                        headers = historical.sign_in(server, token) | {"Range": "bytes=0-7"}
                        for camera in cameras:
                            identity = archived[camera][0].segment_id
                            path = historical.media_path(identity)
                            if recipient_trial is not None:
                                for recipient, recipient_context in recipient_trial.contexts.items():
                                    self.assertIs(server._authorize(recipient_context, identity, "read_recording"),
                                                  AuthorizationDecision.DENY)
                                    with self.assertRaises(ValueError):
                                        recipient_trial.registry.change(
                                            recipient, DevelopmentGrant(recordings=frozenset({identity})))
                            self.assertEqual(historical.request(server, "GET", path)[0], 401)
                            status, _, body = historical.request(server, "GET", path, headers)
                            self.assertEqual((status, body[4:8]), (206, b"ftyp"))
                            if browser_trial is not None:
                                browser_trial.verify_session_isolation(server, path, headers)
                    if recipient_trial is not None:
                        self.assertEqual(server.socket.fileno(), -1)
                    for camera, context in contexts.items():
                        append(engine.invalidate(context))
                        self.assertEqual([item.reason.value if item.reason else "confirmed" for item in transitions[camera]],
                                         expected[camera])
                        for opened, closed in zip(transitions[camera][::2], transitions[camera][1::2]):
                            self.assertEqual(opened.event_id, closed.event_id)
                            self.assertEqual(opened.context, closed.context)
                    if persist:
                        verify_persistence()
                    notifications_report = verify_notifications() if notify else None
                    recipient_report = recipient_trial.verify(index.database_path) if recipient_trial is not None else None
                    browser_report = browser_trial.verify() if browser_trial is not None else None
                    if application_trial is not None:
                        application_trial.recovery(cleanup, readers, recorders)
                    application_report = (application_trial.verify(archived, readers, recorders)
                                          if application_trial is not None else None)
                    if application_trial is not None and hasattr(self, "verify_after_desktop_close"):
                        application_report["after_native_close"] = self.verify_after_desktop_close(
                            application_trial, index, hosts, recorders, confirm_after_desktop_close,
                        )
                    print(json.dumps({"per_camera": {
                        camera: {"transitions": expected[camera], "counts": {k: seen[camera, k]
                                 for k in ("positive", "negative", "failure")}, "indexed": len(archived[camera]),
                                 "admitted_10_s": admissions[camera], "recorder_launches": len(recorders[camera]),
                                 "reader_launches": readers[camera].snapshot()[1]["launches"]}
                        for camera in cameras}, "observe_ms": distribution(decision_ns), "tick_ms": distribution(tick_ns),
                        "max_shallow_state_bytes": state_peak, "baseline_s": 10, "event_consumer_s": 10,
                        "baseline_resources": baseline, "event_resources": instrumented,
                        "notification": notifications_report,
                        "recipient": recipient_report,
                        "browser_notifications": browser_report,
                        **({"application": application_report} if application else {}),
                        "historical_statuses": [401, 206]}), flush=True)
                finally:
                    stop.set()
                for job in jobs:
                    job.result(timeout=15)
            for items in archived.values():
                for item in items[:2]:
                    self.verify_export(archive, item)
            for item in additional_exports:
                self.verify_export(archive, item)
        self.assertTrue(all(reader.snapshot()[0] is None for reader in readers.values()))
        self.assertTrue(all(source.process.poll() is not None and not source.thread.is_alive()
                            for source in publishers.values()))
        self.assertTrue(all(child.poll() is not None for items in recorders.values() for child in items))
        self.assertTrue(all(host.state is HostState.STOPPED and host.take_result() is None for host in hosts.values()))
