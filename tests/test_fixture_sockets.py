"""NI-1 and NI-2 checks using invented socket records and process identities."""

from collections import namedtuple
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import socket
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fixture_sockets import Owner, SocketCollector, SocketMonitor, assess, classify


Row = namedtuple("Row", "pid type status laddr raddr")
ROOT = Owner(10, 1.0, "tauri", "lavn-desktop.exe", 2)
CHILD = Owner(11, 2.0, "webview2", "msedgewebview2.exe", 10, 1.0)


def connection(local="127.0.0.1", peer="127.0.0.1", *, kind=socket.SOCK_STREAM,
               state="ESTABLISHED", pid=11):
    return Row(pid, kind, state, (local, 4040), (peer, 5050) if peer else ())


class SocketAttributionTests(unittest.TestCase):
    def test_address_classes(self):
        addresses = {
            "127.5.9.20": "loopback", "::1": "loopback", "::ffff:127.0.0.1": "loopback",
            "0.0.0.0": "wildcard", "::": "wildcard", "::ffff:0.0.0.0": "wildcard",
            "192.168.3.1": "private-network", "fd00::1": "private-network",
            "::ffff:172.24.0.10": "private-network", "169.254.1.1": "link-local",
            "fe80::1%4": "link-local", "8.8.8.8": "public", "2606:4700::1111": "public",
            "unavailable": "unknown", "ff02::1": "unknown", None: "unknown",
        }
        for address, expected in addresses.items():
            with self.subTest(address=address):
                self.assertEqual(classify(address), expected)

    def test_loopback_connections_in_both_families_are_permitted(self):
        for address in ("127.0.0.1", "::1", "::ffff:127.0.0.1"):
            entry, _ = assess(connection(address, address), {11: CHILD}, {11: 2.0}, {11: 2.0})
            self.assertIsNone(entry["violation"])
            self.assertEqual(entry["ownership"], "owned")
            self.assertEqual(entry["owner"]["parent_created"], 1.0)

    def test_strict_binding_and_established_rules(self):
        for row, expected in (
                (connection("0.0.0.0", None, state="LISTEN"), "non-loopback-binding"),
                (connection("::", None, kind=socket.SOCK_DGRAM, state="NONE"), "non-loopback-binding"),
                (connection("192.168.1.4", "192.168.1.7"), "non-loopback-established"),
                (connection(peer="8.8.8.8"), "non-loopback-established"),
                (connection(peer="missing"), "non-loopback-established"),
                (connection(peer=None), "non-loopback-established"),
                (connection(state="unexpected"), "unclassifiable-record"),
                (Row(11, None, None, None, None), "unclassifiable-record")):
            with self.subTest(row=row):
                entry, _ = assess(row, {11: CHILD}, {11: 2.0}, {11: 2.0})
                self.assertEqual(entry["violation"], expected)
                self.assertNotIn("8.8.8.8", repr(entry))

    def test_exit_reuse_and_ownerless_fixture_rows_fail_closed(self):
        row = connection(peer="8.8.8.8")
        for before, after in ((2.0, None), (2.0, 3.0), (None, 2.0)):
            entry, _ = assess(row, {11: CHILD}, {11: before}, {11: after})
            self.assertEqual((entry["ownership"], entry["violation"]), ("ambiguous", "non-loopback-established"))
        self.assertIsNone(assess(row, {11: CHILD}, {11: 3.0}, {11: 3.0}))
        self.assertIsNone(assess(row._replace(pid=12), {11: CHILD}, {}, {}))
        unknown, _ = assess(row._replace(pid=None), {}, {}, {}, fixture_ports={4040})
        self.assertEqual((unknown["ownership"], unknown["violation"]), ("ambiguous", "non-loopback-established"))

    def test_collector_revalidates_incarnation_across_socket_read(self):
        class Gone(Exception):
            pass

        identities = {10: ROOT, 11: CHILD}
        process_reads = []

        class Process:
            def __init__(self, pid):
                process_reads.append(pid)
                self.pid = pid
                if pid not in identities:
                    raise Gone()
                self.identity = identities[pid]

            def create_time(self):
                return self.identity.created

            def name(self):
                return self.identity.executable

            def ppid(self):
                return self.identity.parent_pid

            def children(self, *, recursive):
                return [Process(11)] if self.pid == 10 and identities[11].parent_pid == 10 else []

        def sockets(kind):
            self.assertEqual(kind, "inet")
            identities[11] = Owner(11, 3.0, "unrelated", "unrelated.exe", 99)
            return [connection(peer="8.8.8.8"), connection(pid=50, peer="8.8.8.8")]

        collector = SocketCollector(SimpleNamespace(Process=Process, Error=Gone, net_connections=sockets))
        collector.track(10, "tauri", descendants="webview2")
        _, records = collector.sample()
        [(entry, _)] = records
        self.assertEqual((entry["created_before"], entry["created_after"]), (2.0, 3.0))
        self.assertEqual((entry["ownership"], entry["owner"]["role"]), ("ambiguous", "webview2"))
        self.assertEqual(entry["violation"], "non-loopback-established")
        self.assertNotIn(50, process_reads)
        self.assertNotIn(99, process_reads)
        _, records = collector.sample()
        self.assertEqual(records, [])

    def test_monitor_reports_an_ambiguous_violation_and_keeps_peer_local(self):
        row = connection(peer="8.8.8.8")
        record = assess(row, {11: CHILD}, {11: 2.0}, {11: None})
        collector = SimpleNamespace(sample=lambda: (123456789, [record]),
                                    webview_subtype=lambda entry: None)
        monitor = SocketMonitor(collector)
        with TemporaryDirectory() as folder, redirect_stdout(io.StringIO()) as output:
            private = Path(folder) / "peers.jsonl"
            with patch("fixture_sockets.private_peer_log", return_value=private):
                monitor.checkpoint("reconnect-2-recovery")
                monitor.checkpoint("reconnect-2-recovery")
            self.assertEqual(monitor.violation_count, 2)
            visible = json.loads(output.getvalue())["unexpected_fixture_socket"]
            self.assertEqual((visible["stage"], visible["monotonic_ns"], visible["ownership"]),
                             ("reconnect-2-recovery", 123456789, "ambiguous"))
            self.assertNotIn("8.8.8.8", output.getvalue())
            saved = json.loads(private.read_text(encoding="utf-8"))
            self.assertEqual(saved["peer"], "8.8.8.8")
