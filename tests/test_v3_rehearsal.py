"""Opt-in isolated release drills. No systemd, production paths, secrets or database.

V3_NGINX must point to an executable. Nginx listens only on temporary loopback
ports. Each small archive carries a real SlotControl and standalone simulated
HTTP services. The Agent's exclusive lock is a local file lock in this test.
"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import hashlib
import hmac
import http.client
import inspect
import io
import json
import math
import os
from pathlib import Path
import secrets
import signal
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time

import pytest

from deploy import release_archive
from deploy.slots import host, route
from deploy.slots.coordinator import Coordinator, atomic_json, manifest, read_json
from shared.release_slot import ReleaseBlocked, SlotIdentity, slot_request

pytestmark = pytest.mark.skipif(not os.getenv("V3_NGINX"), reason="set V3_NGINX for isolated release drills")
REPO = Path(__file__).resolve().parents[1]


def worker():
    """Packaged into each isolated release and run in a separate interpreter."""
    import fcntl
    import hmac
    import http.client
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import json
    import os
    from pathlib import Path
    import signal
    import sys
    import threading
    import time
    from shared.release_slot import SlotControl, SlotIdentity

    target, root, role, port, stable_port = sys.argv[1:]
    identity = SlotIdentity(root=Path(root), role=role, **json.loads(target))
    assert Path("build-id").read_text() == identity.sha
    lock = (identity.root / "writer").open("a")
    owner = False
    started = role == "active"
    writer = identity.root / "writer"

    def evidence():
        owner_id = writer.read_text().strip()
        return {"owner_id": int(owner_id) if owner_id else None, "session_id": os.getpid(),
                "owns_lock": owner, "business_started": started, "wechat_ready": owner, "channel_modes": 3}

    def transition(action):
        nonlocal owner, started
        if action in ("release", "activate", "reacquire"):
            started = action != "release"
        if identity.service == "agent" and action in ("promote", "reacquire", "release"):
            acquire = action != "release"
            if acquire:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                writer.write_text(str(os.getpid()))
            else:
                writer.write_text("")
                fcntl.flock(lock, fcntl.LOCK_UN)
            owner = acquire

    if role == "active":
        transition("reacquire")
    gate = SlotControl(identity, blockers=lambda: {}, transition=transition, evidence=evidence)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def answer(self, body):
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path == "/health" and identity.service == "agent":
                proof = hmac.digest(os.environ["DRILL_KEY"].encode(), identity.sha.encode(), "sha256").hex()
                self.answer(json.dumps(dict(release_sha=identity.sha, owner=owner, proof=proof)).encode())
            elif gate.enter():
                try:
                    if self.path == "/hold-read":
                        (identity.root / "reading").touch()
                        deadline = time.monotonic() + 2
                        while not (identity.root / "unblock").exists() and time.monotonic() < deadline:
                            time.sleep(0.01)
                    self.answer(identity.sha.encode())
                finally:
                    gate.leave()
            else:
                self.send_error(503)

        def do_POST(self):
            if not gate.enter():
                self.send_error(503)
                return
            try:
                body = self.rfile.read(int(self.headers["Content-Length"]))
                if identity.service == "agent":
                    assert owner and len(body) == 32 and body.isalnum()
                    with (identity.root / ("write-" + body.decode())).open("xb") as result:
                        result.write(identity.sha.encode())
                    self.answer(body)
                else:
                    client = http.client.HTTPConnection("127.0.0.1", int(stable_port), timeout=6)
                    try:
                        client.request("POST", "/work", body)
                        response = client.getresponse()
                        assert response.status == 200
                        self.answer(response.read())
                    finally:
                        client.close()
            finally:
                gate.leave()

    with ThreadingHTTPServer(("127.0.0.1", int(port)), Handler) as server:
        signal.signal(signal.SIGTERM, lambda *_: threading.Thread(target=server.shutdown).start())
        gate.start()
        try:
            server.serve_forever(poll_interval=0.02)
        finally:
            gate.close()


def stage_package(home, sha):
    """Build synthetic tar members, then use the production checksum and safe unpacker."""
    stage = home / ("stage-" + sha)
    stage.mkdir(mode=0o700)
    code = inspect.getsource(worker).encode() + b"\nworker()\n"
    payload = {
        "agent": {"worker.py": code, "agent/tms_runtime/__init__.py": b"", "feishu/__init__.py": b"", "build-id": sha.encode()},
        "console": {"worker.py": code, "build-id": sha.encode()},
        "shared": {"__init__.py": b"", "release_slot.py": (REPO / "shared/release_slot.py").read_bytes()},
    }
    for service in ("agent", "console"):
        payload[service]["requirements.lock"] = b"# empty drill environment\n"
    archive = stage / release_archive.ARCHIVE
    with tarfile.open(archive, "x:gz") as stream:
        for scope, files in payload.items():
            members = {f"{scope}/{name}": src for name, src in files.items()}
            members[f"_manifests/{scope}.txt"] = ("\n".join(files) + "\n").encode()
            for path, data in members.items():
                member = tarfile.TarInfo(path)
                member.size = len(data)
                stream.addfile(member, io.BytesIO(data))
    release_archive.unpack(stage, release_archive.digest(archive))
    (stage / "_rollback").mkdir(mode=0o700)
    return stage


def wait_for(check, *, timeout=6):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            if check():
                return
        except (OSError, http.client.HTTPException, ReleaseBlocked):
            pass
        time.sleep(0.01)
    raise AssertionError("isolated service did not reach the expected state")


def reserve_ports(count):
    with ExitStack() as stack:
        sockets = [stack.enter_context(socket.socket()) for _ in range(count)]
        for sock in sockets:
            sock.bind(("127.0.0.1", 0))
        return [s.getsockname()[1] for s in sockets]


class IsolatedHost(host.Host):
    """Use real Host.prepare and digests, with simulated migration and process managers."""

    def __init__(self, home, monkeypatch, pool):
        a, b, c, d, self.agent, self.console = reserve_ports(6)
        self.ports = {"agent": {"A": a, "B": b}, "console": {"A": c, "B": d}}
        for name, value in {
            "HOME": home, "ROOT": home / "control", "RELEASES": home / "releases", "PORTS": self.ports,
        }.items():
            monkeypatch.setattr(host, name, value)
        host.ROOT.mkdir(mode=0o700)
        (home / "agent/agent/tms_runtime").mkdir(parents=True)
        (home / "agent/feishu").mkdir()
        digest = hashlib.sha256(b"# empty drill environment\n").hexdigest()
        key = hashlib.sha256(f"agent={digest}\nconsole={digest}\n".encode()).hexdigest()
        venv = home / ".boyi-venvs" / ("runtime-deps-" + key)
        # Match remote_release.sh, which resolves the base before creating the venv.
        base = Path(sys.executable).resolve(strict=True)
        subprocess.run([base, "-I", "-B", "-m", "venv", "--without-pip", venv], timeout=20, check=True)
        (venv / ".boyi-requirements.sha256").write_text(key + "\n")
        super().__init__(None, None, venv)
        self.nginx = Path(os.environ["V3_NGINX"]).resolve(strict=True)
        self.master = None
        self.slots = {}
        self.key = secrets.token_hex(32)
        self.pool = pool
        self.writes = []
        self.next = None

    def check_clock(self):
        # This host has no production NTP service. V4 tests cover the actual gate.
        return None

    def independent_snapshot(self, slots, incoming=None):
        # This isolated proxy drill has no systemd receivers or public receipt process.
        return "1" * 64

    def verify_rollback_environment(self, after):
        assert self.python == self.venv / "bin/python"
        assert all((host.RELEASES / item.sha / "release.json").exists() for item in after.values())

    def _migration(self, *args):
        if args == ("--check",):
            return "migration_check=ok pending=0"
        if args == ("--check-running-protected-writes",):
            return "protected_write_quiesce=ok running_writes=0"
        assert args[0] == "--check-scheduled-write-window"
        assert (args[2], args[4]) == (("1", "1") if self.emergency else ("60", "45"))
        return "scheduled_write_window=ok checked_schedules=0"

    def assert_inactive(self, target):
        assert target.address not in self.slots and not target.address.exists()

    def check_pid(self, target, pid):
        process = self.slots[target.address]
        assert process.pid == pid and process.poll() is None
        self.observe_slot_memory(target, pid)

    def start(self, target):
        self.assert_inactive(target)
        tree = host.RELEASES / target.sha
        process = subprocess.Popen(
            [self.venv / "bin/python", "-B", "worker.py", json.dumps(target.target()),
             host.ROOT, target.role, str(self.ports[target.service][target.slot]), str(self.agent)],
            cwd=tree / target.service, env={"PYTHONPATH": str(tree), "DRILL_KEY": self.key},
            stdout=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
        )
        self.slots[target.address] = process
        wait_for(lambda: target.address.is_socket() and slot_request(target)["pid"] == process.pid)

    def stop(self, target):
        process = self.slots[target.address]
        process.terminate()
        assert process.wait(timeout=5) == 0
        del self.slots[target.address]
        self.assert_inactive(target)

    def signed_health(self, target):
        data = json.loads(host.request(self.ports["agent"][target.slot], "/health"))
        assert data["owner"] and data["release_sha"] == target.sha
        assert data["proof"] == hmac.digest(self.key.encode(), target.sha.encode(), "sha256").hex()

    def children(self):
        pid = self.master.pid
        return {int(child) for child in Path(f"/proc/{pid}/task/{pid}/children").read_text().split()}

    def route(self, slots):
        rendered = route.render(slots["agent"].slot, slots["console"].slot, self.ports, self.agent)
        config = host.HOME / "nginx.conf"
        config.write_text(f"""
daemon off;
worker_processes 1;
pid nginx.pid;
error_log logs/error.log warn;
events {{ worker_connections 256; }}
http {{
    access_log off;
    client_body_temp_path body;
    proxy_temp_path proxy;
    fastcgi_temp_path fastcgi;
    uwsgi_temp_path uwsgi;
    scgi_temp_path scgi;
    {rendered}
    server {{
        listen 127.0.0.1:{self.console};
        location / {{
            proxy_next_upstream off;
            proxy_pass http://boyi_console;
        }}
    }}
}}
""")
        (host.HOME / "logs").mkdir(exist_ok=True)
        command = [self.nginx, "-p", str(host.HOME) + "/", "-e", host.HOME / "logs/error.log", "-c", config]
        subprocess.run([*command, "-q", "-t"], check=True, timeout=5)
        self.old_workers = route.worker_ids(self.master.pid) if self.master else set()
        if self.master:
            self.master.send_signal(signal.SIGHUP)
        else:
            self.master = subprocess.Popen(command)
        # A single new route response does not prove all old workers have
        # closed their listening sockets. Do not release waiting requests yet.
        route.wait_closed(self.old_workers)
        self.verify_route(slots)

    def verify_route(self, slots):
        expected = (slots["agent"].slot + slots["console"].slot).encode()
        wait_for(lambda: host.request(self.agent, "/_boyi_slot_pair").strip() == expected)

    def verify_live(self, slots):
        assert json.loads(host.request(self.agent, "/health"))["release_sha"] == slots["agent"].sha
        expected = slots["console"].sha
        assert host.request(self.console, "/login").decode() == expected
        assert host.request(self.agent, "/_boyi_console_slot",
                            upstream=self.ports["console"][slots["console"].slot]).decode() == expected

    def drain_connections(self):
        wait_for(lambda: not self.old_workers.intersection(self.children()))

    def write_once(self, key):
        client = http.client.HTTPConnection("127.0.0.1", self.console, timeout=8)
        try:
            client.request("POST", "/work", key)
            response = client.getresponse()
            assert response.status == 200 and response.read() == key.encode()
        finally:
            client.close()

    def last_guard(self):
        super().last_guard()
        # Start exactly one user write *after* the active Console freezes.
        # It must wait there, cross the stable agent route, and commit once.
        key = secrets.token_hex(16)
        future = self.pool.submit(self.write_once, key)
        self.writes.append((key, future))
        old = self.coordinator.current()["console"]
        wait_for(lambda: slot_request(old)["waiting"] >= 1, timeout=3)

    def bootstrap(self):
        sha = hashlib.sha1(b"initial").hexdigest()
        host.materialize(stage_package(host.HOME, sha), sha, self.venv)
        slots = {s: SlotIdentity(s, "A", sha, "active", host.ROOT, 1) for s in ("agent", "console")}
        for target in slots.values():
            self.start(target)
        self.route(slots)
        self.verify_live(slots)
        self.coordinator = Coordinator(host.ROOT, self)
        atomic_json(self.coordinator.registry, manifest(slots))

    def close(self):
        processes = list(self.slots.values())
        if self.master:
            processes.append(self.master)
        for process in processes:
            if process.poll() is None:
                process.terminate()
        for process in processes:
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)


def test_twenty_complete_releases_with_continuous_traffic_and_rollback(monkeypatch):
    parent = REPO / ".task_tmp/v3/console"
    parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="r-", dir=parent) as tmp, ThreadPoolExecutor() as pool:
        platform = IsolatedHost(Path(tmp), monkeypatch, pool)
        done = threading.Event()
        reads, timings, deferred = [], [], []

        def traffic():
            while not done.is_set():
                start = time.monotonic()
                body = host.request(platform.console, "/login").decode()
                reads.append((body, int((time.monotonic() - start) * 1000)))
                done.wait(0.02)

        try:
            platform.bootstrap()
            client = pool.submit(traffic)
            for index in range(22):
                rollback = index in (10, 21)
                platform.emergency = index >= 11
                mode = "rollback" if rollback else ("emergency" if platform.emergency else "normal")
                coordinator = platform.coordinator
                previous = coordinator.current()["console"].sha
                start = time.monotonic()
                offset = len(reads)
                if rollback:
                    sha = read_json(coordinator.previous)["console"]["sha"]
                    platform.stage = None
                else:
                    sha = hashlib.sha1(f"build-{index}".encode()).hexdigest()
                    platform.stage = stage_package(host.HOME, sha)
                platform.sha = sha
                # A real overlapping read may veto a freeze. Record this as an
                # aborted attempt, prove the old route and owner survived,
                # then schedule a distinct drill for the same archive.
                for attempt in range(4):
                    try:
                        with platform.watch_memory():
                            record = coordinator.run(sha, "shared", rollback=rollback)
                        break
                    except ReleaseBlocked as exc:
                        if (attempt == 3 or str(exc) not in ("business_busy", "slot_busy", "late_admission")
                                or len(platform.writes) != index):
                            raise
                        if coordinator.journal.exists():
                            assert read_json(coordinator.journal)["phase"] in ("complete", "aborted")
                        current = coordinator.current()
                        assert all(t.sha == previous for t in current.values())
                        platform.verify_route(current)
                        platform.signed_health(current["agent"])
                        deferred.append({"case": index, "reason": str(exc)})
                        time.sleep(0.01)
                assert record["phase"] == "complete" and read_json(coordinator.journal) == record
                assert all(t.sha == sha for t in coordinator.current().values())
                key, write = platform.writes[-1]
                write.result(timeout=6)
                assert (host.ROOT / ("write-" + key)).read_text() == sha
                assert len(list(host.ROOT.glob("write-*"))) == index + 1
                assert len(platform.slots) == 2
                observed = {row[0] for row in reads[offset:]}
                assert observed == {previous, sha}
                assert {"slot_warm_agent", "slot_warm_console", "slot_route", "slot_retire"} <= coordinator.timings.keys()
                assert platform.memory_stats["samples"] >= 2
                timings.append(dict(mode=mode, total_ms=round((time.monotonic() - start) * 1000),
                                    phases=coordinator.timings, minimum_mib=platform.minimum_mib,
                                    memory=platform.memory_stats,
                                    handover_ms=record["handover_ms"], reads=len(reads) - offset))
            done.set()
            client.result(timeout=5)
            assert len(platform.writes) == 22
            for mode in ("normal", "emergency"):
                values = sorted(t["handover_ms"] for t in timings if t["mode"] == mode)
                assert len(values) == 10 and values[math.ceil(len(values) * .95) - 1] <= 5000
            print("v3_drill=" + json.dumps(dict(runs=timings, deferred=deferred, reads=len(reads), max_read_ms=max(t[1] for t in reads),
                                                writes=len(platform.writes)), separators=(",", ":")))
        finally:
            done.set()
            platform.close()


@pytest.mark.parametrize("emergency", [False, True])
def test_active_request_defers_handover_without_starting_a_candidate(monkeypatch, emergency):
    parent = REPO / ".task_tmp/v3/console"
    parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="r-", dir=parent) as tmp, ThreadPoolExecutor() as pool:
        platform = IsolatedHost(Path(tmp), monkeypatch, pool)
        platform.emergency = emergency
        try:
            platform.bootstrap()
            manager = platform.coordinator
            old = manager.current()
            reader = pool.submit(host.request, platform.console, "/hold-read")
            try:
                wait_for(lambda: (host.ROOT / "reading").exists())
                with pytest.raises(ReleaseBlocked, match="business_busy"):
                    manager.run("b" * 40, "shared")
                assert not manager.journal.exists() and len(platform.slots) == 2
                assert manager.current() == old
                platform.verify_route(old)
                platform.signed_health(old["agent"])
            finally:
                (host.ROOT / "unblock").touch()
            assert reader.result(timeout=4).decode() == old["console"].sha
            platform.verify_live(old)
        finally:
            platform.close()
