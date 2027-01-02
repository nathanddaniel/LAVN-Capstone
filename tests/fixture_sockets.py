"""Metadata-only socket attribution for disposable Windows fixture processes."""

from collections import Counter
from dataclasses import asdict, dataclass
from ipaddress import ip_address, ip_network
import json
import os
from pathlib import Path
import socket
import subprocess
from tempfile import mkdtemp
from threading import Event, RLock, Thread
from time import monotonic_ns


_PRIVATE = tuple(map(ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")))
_TCP_STATES = {
    "LISTEN", "ESTABLISHED", "SYN_SENT", "SYN_RECV", "FIN_WAIT1", "FIN_WAIT2",
    "TIME_WAIT", "CLOSE", "CLOSE_WAIT", "LAST_ACK", "CLOSING", "DELETE_TCB",
}


def classify(host):
    if not isinstance(host, str):
        return "unknown"
    try:
        value = ip_address(host.split("%", 1)[0])
    except ValueError:
        return "unknown"
    value = getattr(value, "ipv4_mapped", None) or value
    if value.is_unspecified:
        return "wildcard"
    if value.is_loopback:
        return "loopback"
    if value.is_link_local:
        return "link-local"
    if any(value in network for network in _PRIVATE):
        return "private-network"
    if value.is_global and not (value.is_multicast or value.is_reserved):
        return "public"
    return "unknown"


def endpoint(value):
    if isinstance(value, tuple) and len(value) == 2:
        host, port = value
        if isinstance(host, str) and type(port) is int and 0 <= port <= 65535:
            return host, port
    return None, None


@dataclass(frozen=True)
class Owner:
    pid: int
    created: float
    role: str
    executable: str
    parent_pid: int | None
    parent_created: float | None = None


def ownership(owner, before, after):
    """Resolve an observed PID against both sides of the socket-table read."""
    if owner is None:
        return "ambiguous"
    if before == after == owner.created:
        return "owned"
    if before is not None and before == after:
        return "unrelated"
    return "ambiguous"


def assess(row, owners, before, after, fixture_ports=()):
    owner = owners.get(row.pid)
    if owner is None and row.pid not in (0, None):
        return None
    local_host, local_port = endpoint(row.laddr)
    peer_host, peer_port = endpoint(row.raddr)
    if owner is None and not any(
            port in fixture_ports and classify(host) == "loopback"
            for host, port in ((local_host, local_port), (peer_host, peer_port))):
        return None
    attribution = ownership(owner, before.get(row.pid), after.get(row.pid))
    if attribution == "unrelated":
        return None
    protocol = {socket.SOCK_STREAM: "TCP", socket.SOCK_DGRAM: "UDP"}.get(row.type, "unknown")
    state = "BOUND" if protocol == "UDP" else row.status
    local, remote = classify(local_host), classify(peer_host)
    reason = None
    if protocol == "unknown" or (protocol == "TCP" and (not isinstance(state, str) or state not in _TCP_STATES)):
        reason = "unclassifiable-record"
    elif (protocol == "UDP" or state == "LISTEN") and local != "loopback":
        reason = "non-loopback-binding"
    elif state == "ESTABLISHED" and (local, remote) != ("loopback", "loopback"):
        reason = "non-loopback-established"
    return {
        "pid": row.pid, "owner": asdict(owner) if owner else None, "ownership": attribution,
        "created_before": before.get(row.pid), "created_after": after.get(row.pid),
        "transport": protocol, "state": state if reason != "unclassifiable-record" else "unknown",
        "local": local, "remote": remote, "local_port": local_port, "remote_port": peer_port,
        "violation": reason,
    }, peer_host


class SocketCollector:
    def __init__(self, psutil):
        self.psutil = psutil
        self.owners = {}
        self.trees = {}
        self.ports = set()
        self.lock = RLock()

    def _created(self, pid):
        try:
            # A new handle avoids cached creation time on an earlier instance.
            return self.psutil.Process(pid).create_time()
        except self.psutil.Error:
            return None

    def _remember(self, process, role, parent=None):
        created = process.create_time()
        parent_pid = process.ppid()
        if parent and (parent.pid != parent_pid or parent.created > created):
            return None
        owner = Owner(process.pid, created, role, process.name(), parent_pid,
                      parent.created if parent else self._created(parent_pid))
        if self._created(process.pid) != created:
            return None
        self.owners[process.pid] = owner
        return owner

    def track(self, process, role, *, descendants=None, ports=()):
        with self.lock:
            pid = process if isinstance(process, int) else process.pid
            owner = self._remember(self.psutil.Process(pid), role)
            if owner is None or (hasattr(process, "poll") and process.poll() is not None):
                raise RuntimeError(f"fixture process exited while registering {role}")
            if descendants:
                self.trees[pid] = (owner, descendants)
            self.ports.update(ports)

    def _snapshot(self):
        identities = {pid: self._created(pid) for pid in self.owners}
        for pid, (root, child_role) in self.trees.items():
            if identities[pid] != root.created:
                continue
            try:
                children = self.psutil.Process(pid).children(recursive=True)
            except self.psutil.Error:
                continue
            # Validate each parent link against an incarnation seen in this walk.
            tree = {pid: root}
            for child in children:
                try:
                    parent = tree.get(child.ppid())
                    if parent is None or self._created(parent.pid) != parent.created:
                        continue
                    owner = self._remember(child, child_role, parent)
                    if owner:
                        tree[child.pid] = owner
                        identities[child.pid] = owner.created
                except self.psutil.Error:
                    continue
        return identities

    def sample(self):
        with self.lock:
            before = self._snapshot()
            timestamp = monotonic_ns()
            table = self.psutil.net_connections(kind="inet")
            after = self._snapshot()
            return timestamp, [finding for row in table
                               if (finding := assess(row, self.owners, before, after, self.ports)) is not None]

    def live(self):
        with self.lock:
            return [owner for owner in self.owners.values() if self._created(owner.pid) == owner.created]

    def webview_subtype(self, entry):
        owner = entry["owner"]
        if (os.name != "nt" or entry["ownership"] != "owned" or not owner
                or owner["executable"].lower() != "msedgewebview2.exe"):
            return None
        pid, created = owner["pid"], owner["created"]
        if self._created(pid) != created:
            return "unavailable"
        # WMI returns only the PID for the exact subtype flag. It never returns argv.
        query = (f"SELECT ProcessId FROM Win32_Process WHERE ProcessId={pid} "
                 "AND CommandLine LIKE '%--utility-sub-type=network.mojom.NetworkService%'")
        try:
            probe = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                                    f'(Get-CimInstance -ErrorAction Stop -Query "{query}").ProcessId'],
                                   capture_output=True, text=True, check=True, timeout=3)
            if probe.stdout.strip() == str(pid) and self._created(pid) == created:
                return "network-service"
        except (OSError, subprocess.SubprocessError):
            pass
        return "unclassified-webview2"


def summarize(records):
    grouped = Counter((entry["owner"]["role"] if entry["ownership"] == "owned" else "ambiguous",
                       entry["transport"], "LISTENING" if entry["state"] == "LISTEN" else entry["state"],
                       entry["local"], entry["remote"])
                      for entry, _ in records)
    return [dict(role=role, transport=transport, state=state, local=local, remote=remote, count=count)
            for (role, transport, state, local, remote), count in sorted(grouped.items())]


def private_peer_log():
    # Restrict the empty temp directory before writing any network address.
    directory = Path(mkdtemp(prefix="lavn-ni-private-"))
    if directory.resolve().is_relative_to(Path(__file__).resolve().parents[1]):
        directory.rmdir()
        raise RuntimeError("private peer evidence requires a temp directory outside the checkout")
    if os.name == "nt":
        command = """
        $ErrorActionPreference = 'Stop'
        $folder = $env:LAVN_NI_PRIVATE_FOLDER
        $acl = Get-Acl -LiteralPath $folder
        $acl.SetAccessRuleProtection($true, $false)
        foreach ($rule in @($acl.Access)) { [void]$acl.RemoveAccessRuleSpecific($rule) }
        $sid = [Security.Principal.WindowsIdentity]::GetCurrent().User
        $permission = [Security.AccessControl.FileSystemAccessRule]::new(
            $sid, 'FullControl', 'ContainerInherit,ObjectInherit', 'None', 'Allow')
        $acl.AddAccessRule($permission)
        Set-Acl -LiteralPath $folder -AclObject $acl
        """
        try:
            subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
                           env=os.environ | {"LAVN_NI_PRIVATE_FOLDER": str(directory)}, check=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=8)
        except (OSError, subprocess.SubprocessError):
            directory.rmdir()
            raise
    return directory / "peers.jsonl"


def report_violations(timestamp, records, stage):
    unexpected = [(entry, peer) for entry, peer in records if entry["violation"]]
    findings = [entry for entry, _ in unexpected]
    if findings:
        print(json.dumps({"unexpected_fixture_sockets": findings, "stage": stage,
                          "monotonic_ns": timestamp}), flush=True)
        if any(peer for _, peer in unexpected):
            artifact = private_peer_log()
            with artifact.open("w", encoding="utf-8") as stream:
                for entry, peer in unexpected:
                    stream.write(json.dumps({"peer": peer, "stage": stage, "monotonic_ns": timestamp, **entry}) + "\n")
            print(json.dumps({"private_peer_artifact": str(artifact)}), flush=True)
    return findings


class SocketMonitor:
    def __init__(self, collector, *, interval=.25, sample_limit=400):
        self.collector = collector
        self.interval, self.sample_limit = interval, sample_limit
        self.stage = "fixture-start"
        self.samples = Counter()
        self.roles = Counter()
        self.socket_count = 0
        self.ambiguous_count = 0
        self.violation_count = 0
        self.failures = []
        self.seen = set()
        self.peer_log = None
        self.stopping = Event()
        self.capture_lock = RLock()
        self.max_gap_ns = 0
        self.last_sample_at = None

    def mark(self, stage):
        self.stage = stage

    def checkpoint(self, stage):
        self.mark(stage)
        self._capture(stage)

    def __enter__(self):
        self.started = monotonic_ns()
        self.thread = Thread(target=self._run, name="fixture-socket-sampler", daemon=True)
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.stopping.set()
        self.thread.join(12)
        if self.thread.is_alive():
            raise AssertionError("socket sampler did not exit")

    def _run(self):
        try:
            for _ in range(self.sample_limit):
                self._capture()
                if self.stopping.wait(self.interval):
                    return
            self.failures.append("sample limit reached")
        except Exception as error:
            self.failures.append(type(error).__name__)

    def _capture(self, stage=None):
        with self.capture_lock:
            stage = stage or self.stage
            timestamp, records = self.collector.sample()
            if self.last_sample_at is not None:
                self.max_gap_ns = max(self.max_gap_ns, timestamp - self.last_sample_at)
            self.last_sample_at = timestamp
            self.samples[stage] += 1
            self.socket_count += len(records)
            for entry, peer in records:
                self.ambiguous_count += entry["ownership"] == "ambiguous"
                if entry["ownership"] == "owned":
                    self.roles[entry["owner"]["role"]] += 1
                if entry["violation"]:
                    self.violation_count += 1
                    self._report(entry, peer, stage, timestamp)

    def _report(self, entry, peer, stage, timestamp):
        key = (stage, json.dumps(entry, sort_keys=True), peer)
        if key in self.seen or len(self.seen) >= 128:
            return
        self.seen.add(key)
        evidence = {"stage": stage, "monotonic_ns": timestamp, **entry}
        print(json.dumps({"unexpected_fixture_socket": evidence}), flush=True)
        if subtype := self.collector.webview_subtype(entry):
            evidence["webview_subtype"] = subtype
            print(json.dumps({"socket_process_subtype": subtype, "pid": entry["pid"],
                              "monotonic_ns": timestamp}), flush=True)
        if peer:
            if self.peer_log is None:
                self.peer_log = private_peer_log()
            with self.peer_log.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps({"peer": peer, **evidence}) + "\n")

    def summary(self):
        return {"seconds": round((monotonic_ns() - self.started) / 1e9, 3),
                "interval_seconds": self.interval, "samples": dict(self.samples),
                "max_sample_gap_ms": round(self.max_gap_ns / 1e6, 2), "owned_records_by_role": dict(self.roles),
                "socket_records": self.socket_count, "ambiguous_records": self.ambiguous_count,
                "violations": self.violation_count, "collection_errors": self.failures,
                "private_peer_artifact": str(self.peer_log) if self.peer_log else None}
