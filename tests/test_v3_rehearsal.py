"""Opt-in isolated release drills. No systemd, production paths, secrets or database.

V3_NGINX must point to an executable. Nginx listens only on temporary loopback
ports. Each small archive carries a real SlotControl and standalone simulated
HTTP services. The Agent's exclusive lock is a local file lock in this test.
The bound-runtime cases also use synthetic wheels and the real staged CLI,
installed runtime checks and retirement logic. No external services are used.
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
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from deploy import release_archive
from deploy.slots import cli, coordinator as control, host, release_references as refs, retirement, route
from deploy.slots.coordinator import Coordinator, atomic_json, identities, manifest, read_json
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
    assert sys.prefix == json.loads(Path("../release.json").read_bytes())["venv"]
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


def _worker_payload(sha):
    code = inspect.getsource(worker).encode() + b"\nworker()\n"
    return {
        "agent": {"worker.py": code, "agent/tms_runtime/__init__.py": b"", "feishu/__init__.py": b"", "build-id": sha.encode()},
        "console": {"worker.py": code, "build-id": sha.encode()},
        "shared": {"__init__.py": b"", "release_slot.py": (REPO / "shared/release_slot.py").read_bytes()},
    }


def stage_package(home, sha):
    """Build synthetic tar members, then use the production checksum and safe unpacker."""
    stage = home / ("stage-" + sha)
    stage.mkdir(mode=0o700)
    payload = _worker_payload(sha)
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

    @staticmethod
    def _empty_runtime(home, monkeypatch):
        for name, value in {
            "HOME": home, "ROOT": home / "control", "RELEASES": home / "releases",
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
        return venv

    def __init__(self, home, monkeypatch, pool, *, venv=None):
        a, b, c, d, self.agent, self.console = reserve_ports(6)
        self.ports = {"agent": {"A": a, "B": b}, "console": {"A": c, "B": d}}
        monkeypatch.setattr(host, "PORTS", self.ports)
        if venv is None:
            venv = self._empty_runtime(home, monkeypatch)
        super().__init__(None, None, venv)
        self.python = venv / "bin/python"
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

    def _migration(self, *args, selected=None):
        if selected is not None:
            assert args == ("--check",) and selected[0].parent == host.RELEASES
        if args == ("--check",):
            return "migration_check=ok pending=0"
        if args == ("--check-running-protected-writes",):
            return "protected_write_quiesce=ok running_writes=0"
        assert args[0] == "--check-scheduled-write-window"
        assert (args[2], args[4]) == (("1", "1") if self.emergency else ("60", "45"))
        return "scheduled_write_window=ok checked_schedules=0"

    def is_inactive(self, target):
        return target.address not in self.slots and not target.address.exists()

    def assert_inactive(self, target):
        assert self.is_inactive(target)

    def check_pid(self, target, pid):
        process = self.slots[target.address]
        assert process.pid == pid and process.poll() is None
        self.observe_slot_memory(target, pid)

    def start(self, target):
        self.assert_inactive(target)
        tree = host.RELEASES / target.sha
        process = subprocess.Popen(
            [self.python, "-B", "worker.py", json.dumps(target.target()),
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


class BoundRuntimeHost(IsolatedHost):
    """Route real workers using the installed release pairs, including during recovery."""

    verify_rollback_environment = host.Host.verify_rollback_environment

    def check_infrastructure(self):
        # The drill owns a private proxy and its children, never systemd.
        self.verify_route(self.coordinator.current())

    def services(self, home, references, bundles):
        return {t.address: refs._Service(self.slots[t.address].pid, host.RELEASES / t.sha / t.service)
                for t in self.coordinator.current().values()}

    def processes(self):
        # Only inspect the test controller and the two workers we launched.
        return [Path("/proc") / str(pid) for pid in (os.getpid(), *(p.pid for p in self.slots.values()))]

    def execute(self, operation, *, stage=None, sha=None, scope="shared"):
        from tests.test_slot_runtime_lifecycle import _prepare, _release_lock

        self.coordinator = Coordinator(host.ROOT, self)
        self.stage, self.sha = stage, sha
        with _release_lock() as lock:
            self.venv = _prepare(stage, sha, scope=scope, lock=lock) if stage else None
            cli.execute(SimpleNamespace(operation=operation, scope=scope, sha=sha), self.coordinator)
        record = read_json(self.coordinator.journal)
        assert record["phase"] == "complete" and record["independent_ok"] is True
        assert record["old"] == read_json(self.coordinator.previous)
        assert record["new"] == manifest(self.coordinator.current())
        assert record["started"] == record["activation_attempts"]
        assert self.python == host.verified_pair(self.coordinator.current())[0] / "bin/python"
        for key, future in self.writes:
            future.result(timeout=6)
            assert (host.ROOT / ("write-" + key)).is_file()
        self.verify_live(self.coordinator.current())
        return record


def _runtime_stage(source, sha, *changed):
    stage = host.ROOT.parent / f"release-{sha[:12]}-20261230000000"
    shutil.copytree(source, stage, ignore=shutil.ignore_patterns("_infrastructure", "_rollback"))
    for name in changed:
        (stage / name / "build-id").write_text(sha)
    return stage


@pytest.fixture
def bound_runtime(monkeypatch, capsys):
    """Install v1, publish the first additive v2 pair, then take its build media offline."""
    from tests.test_slot_runtime_builds import _artifacts
    from tests.test_slot_runtime_lifecycle import A, B, _bootstrap
    from tests.test_slot_sqlite_runtime import PYTHONS, _snapshot

    parent = REPO / ".task_tmp/v3"
    parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="pair-", dir=parent) as temp, ThreadPoolExecutor() as pool, ExitStack() as stack:
        home = Path(temp)
        payload = _worker_payload(A)
        payload["console"]["services/release.py"] = b"STATIC_ARCHIVE_PROTOCOL = 1\n"
        seed, old, original = _bootstrap(home, monkeypatch, payload=payload)
        platform = BoundRuntimeHost(home, monkeypatch, pool, venv=old)
        stack.callback(platform.close)
        monkeypatch.setattr(cli, "ROOT", host.ROOT)
        monkeypatch.setattr(refs, "_services", platform.services)
        monkeypatch.setattr(refs, "_PROC", SimpleNamespace(iterdir=platform.processes))
        (host.ROOT / "console-grants").mkdir(mode=0o700)
        links = [home / name / ".venv" for name in ("agent", "console")]
        link_ids = [(p.lstat().st_ino, p.readlink()) for p in links]
        first = Coordinator(host.ROOT, platform).current()
        for target in first.values():
            platform.start(target)
        platform.route(first)
        # A real open descriptor protects A even after it leaves both registries.
        stack.enter_context((host.RELEASES / A / "release.json").open("rb"))
        shared = _runtime_stage(seed, B, "agent", "console")
        (shared / "agent/requirements.lock").write_text("agent==1\nextra==1\n")
        approved = _artifacts(home, shared, PYTHONS[-1])
        both = platform.execute("publish", stage=shared, sha=B)
        assert both["epoch"] == 2 and both["old"] == manifest(first)
        assert "slot_cleanup=complete releases=0" in capsys.readouterr().out
        selected = platform.venv
        assert selected != old
        sealed = _snapshot(selected)
        approved.folder.rename(home / "offline")
        monkeypatch.setattr(platform, "start", Mock(wraps=platform.start))
        monkeypatch.setattr(platform, "_migration", Mock(wraps=platform._migration))
        yield platform, shared, both, old, selected
        assert _snapshot(old) == original and _snapshot(selected) == sealed
        assert [(p.lstat().st_ino, p.readlink()) for p in links] == link_ids


def _lose_first_activation_reply(monkeypatch, after_delivery=None):
    attempts = []

    def deliver(target, action="status", **kwargs):
        if action == "activate":
            attempts.append((target.service, target.epoch))
        reply = slot_request(target, action, **kwargs)
        if action == "activate" and len(attempts) == 1:
            if after_delivery:
                after_delivery()
            raise ReleaseBlocked("ack_lost")
        return reply

    monkeypatch.setattr(control, "slot_request", deliver)
    return attempts


def test_v2_reader_upgrade_lost_ack_and_reverse_handover(bound_runtime, monkeypatch, capsys):
    """Bridge two trusted kits without rewriting installed releases or restarting independent services."""
    from tests import test_slot_runtime_lifecycle as lifecycle
    from tests.test_slot_reader_upgrade import SLOTS, reviewed_controller, write_kit

    platform, stage, _, _, selected = bound_runtime
    controller, original, successor = reviewed_controller(host.HOME, monkeypatch)
    c, d, e = (key * 40 for key in "cde")

    def candidate(sha, kit):
        release = _runtime_stage(stage, sha, "agent", "console")
        shutil.copyfile(controller, release / SLOTS / "host.py")
        write_kit(release / SLOTS, kit)
        return release

    # Both current and previous must carry the exact authorizing controller.
    platform.execute("publish", stage=candidate(c, original), sha=c)
    changed = candidate(e, successor)
    lifecycle._prepare(changed, e, error="runtime_upgrade_required")
    assert not (host.RELEASES / e).exists()
    bridge = platform.execute("publish", stage=candidate(d, original), sha=d)
    assert bridge["epoch"] == 4
    write_kit(controller.parent, successor)
    lifecycle._prepare(changed, e, scope="agent", error="runtime_requires_shared")
    platform.start.reset_mock()
    broken = host.ROOT / "sqlite_runtime.py"
    attempts = _lose_first_activation_reply(monkeypatch, lambda: broken.write_bytes(successor[broken.name]))
    with pytest.raises(ReleaseBlocked, match="^runtime_upgrade_required$"):
        platform.execute("publish", stage=changed, sha=e)
    manager = platform.coordinator
    pending = read_json(manager.journal)
    assert pending["phase"] == "activating" and pending["activation_attempts"] == ["agent"]
    assert manifest(manager.current()) == bridge["new"] and platform.start.call_count == 2
    assert attempts == [("agent", 5)]
    platform._migration.reset_mock()
    # Only the fixture kit is repaired. Resolve must neither rebuild nor re-activate the Agent.
    write_kit(host.ROOT, original)
    result = platform.execute("resolve")
    assert result["epoch"] == 5 and result["old"] == bridge["new"]
    assert attempts == [("agent", 5), ("console", 5)] and platform.start.call_count == 2
    platform._migration.assert_not_called()
    for kit in (original, successor):
        write_kit(host.ROOT, kit)
        for sha in (d, e):
            lifecycle._installed(sha, selected)
    rollback = platform.execute("rollback")
    assert rollback["epoch"] == 6 and rollback["scope"] == "shared"
    assert {row["sha"] for row in rollback["new"].values()} == {d}
    assert attempts == [("agent", 5), ("console", 5), ("agent", 6), ("console", 6)]
    assert platform.python == selected / "bin/python" and platform.start.call_count == 4
    assert "reason=unconfirmed_control_request" in capsys.readouterr().out


def test_shared_rollback_reconciles_only_the_unsent_console_activation(bound_runtime, monkeypatch, capsys):
    """Do not infer failure or replay the writer while either binding is unverifiable."""
    from tests.test_slot_runtime_lifecycle import A, B

    platform, _, both, old, _ = bound_runtime
    lock = host.RELEASES / B / "agent/requirements.lock"
    pristine = lock.read_bytes()
    attempts = _lose_first_activation_reply(monkeypatch, lambda: lock.write_bytes(pristine + b"drift==1\n"))
    with pytest.raises(ReleaseBlocked, match="^release_digest_mismatch$"):
        platform.execute("rollback")
    manager = platform.coordinator
    pending = read_json(manager.journal)
    assert pending["phase"] == "activating" and pending["activation_attempts"] == ["agent"]
    assert pending["started"] == ["agent", "console"] and attempts == [("agent", 3)]
    assert manifest(manager.current()) == both["new"] and read_json(manager.previous) == both["old"]
    candidates = identities(host.ROOT, pending["new"])
    assert slot_request(candidates["agent"])["state"] == "active"
    assert slot_request(candidates["console"])["state"] == "prepared"
    assert slot_request(manager.current()["agent"])["state"] == "released"
    assert "slot_cleanup=" not in capsys.readouterr().out
    # Restore only the damaged fixture. A fresh controller must re-read both
    # bindings, confirm the real writer and finish without another migration.
    lock.write_bytes(pristine)
    platform._migration.reset_mock()
    restored = platform.execute("resolve")
    platform._migration.assert_not_called()
    assert restored["scope"] == "shared" and restored["epoch"] == 3
    assert restored["new"] == {key: dict(value, epoch=3) for key, value in both["old"].items()}
    assert restored["old"] == both["new"] and platform.python == old / "bin/python"
    assert platform.start.call_count == 2 and attempts == [("agent", 3), ("console", 3)]
    assert sorted(p.read_text() for p in host.ROOT.glob("write-*")) == [A, B]
    assert "slot_cleanup=" not in capsys.readouterr().out


@pytest.mark.parametrize(("service", "late_reference"), [("agent", False), ("console", True)])
def test_bound_runtime_split_rollback_and_retirement(bound_runtime, monkeypatch, capsys, service, late_reference):
    """Exercise same-build reuse, lost ACK, rollback and the next publish's retirement in one history."""
    from tests.test_slot_runtime_lifecycle import A, B, C
    from tests.test_slot_sqlite_runtime import _snapshot

    platform, shared, both, old, selected = bound_runtime
    attempts = _lose_first_activation_reply(monkeypatch)
    split = platform.execute("publish", stage=_runtime_stage(shared, C, service), sha=C, scope=service)
    output = capsys.readouterr().out
    assert "reason=unconfirmed_control_request" in output and "slot_cleanup=" not in output
    assert split["scope"] == service and split["epoch"] == 3 and platform.venv == selected
    peer = "console" if service == "agent" else "agent"
    assert split["new"][service]["sha"] == C and split["new"][peer] == both["new"][peer]
    assert attempts == [(service, 3)]

    # Only the inactive half of B has drifted. Abort before migration, start or freeze.
    target_lock = host.RELEASES / B / service / "requirements.lock"
    pristine = target_lock.read_bytes()
    target_lock.write_bytes(pristine + b"drift==1\n")
    previous_writes = list(platform.writes)
    runtime_files = _snapshot(old.parent)
    active = platform.coordinator.current()
    status = [slot_request(t) for t in active.values()]
    platform._migration.reset_mock()
    with pytest.raises(ReleaseBlocked, match="^release_digest_mismatch$"):
        platform.execute("rollback")
    manager = platform.coordinator
    aborted = read_json(manager.journal)
    assert aborted["phase"] == "aborted" and aborted["started"] == aborted["activation_attempts"] == []
    assert manager.current() == active and read_json(manager.previous) == both["new"]
    assert [slot_request(t) for t in active.values()] == status
    assert platform.start.call_count == 1 and attempts == [(service, 3)] and platform.writes == previous_writes
    platform._migration.assert_not_called()
    assert target_lock.read_bytes() == pristine + b"drift==1\n" and _snapshot(old.parent) == runtime_files
    platform.verify_live(active)
    target_lock.write_bytes(pristine)

    # A structurally valid but unrelated previous SHA must not redirect a
    # rollback or cause a stale aborted transaction to be reported as restored.
    assert aborted["previous_before"] == both["new"]
    changed = read_json(manager.previous)
    changed[service]["sha"] = A
    atomic_json(manager.previous, changed)
    evidence = {p: (p.stat().st_ino, p.read_bytes()) for p in (manager.journal, manager.previous, manager.registry)}
    capsys.readouterr()
    for operation in ("resolve", "rollback"):
        with pytest.raises(ReleaseBlocked, match="^registry_changed$"):
            platform.execute(operation)
        output = capsys.readouterr().out
        assert "slot_transaction=" not in output and "slot_registry=" not in output and "slot_cleanup=" not in output
        assert all((p.stat().st_ino, p.read_bytes()) == info for p, info in evidence.items())
        assert [slot_request(t) for t in active.values()] == status
        assert platform.start.call_count == 1 and attempts == [(service, 3)] and platform.writes == previous_writes
        platform._migration.assert_not_called()
        platform.verify_live(active)
    atomic_json(manager.previous, both["new"])
    restored = platform.execute("rollback")
    assert "slot_cleanup=" not in capsys.readouterr().out
    assert restored["old"] == split["new"] and restored["scope"] == service
    assert restored["new"][service] == dict(both["new"][service], epoch=4)
    assert restored["new"][peer] == both["new"][peer]
    assert (host.RELEASES / C).is_dir()

    # Only a new publish may retire C. A real descriptor acquired between the
    # two censuses must defer removal without replaying the completed switch.
    censuses = []
    with ExitStack() as handles:
        def collect(path):
            seen = refs.collect_references(path)
            if not censuses and late_reference:
                handles.enter_context((host.RELEASES / C / "release.json").open("rb"))
            censuses.append(seen)
            return seen

        monkeypatch.setattr(retirement, "collect_references", collect)
        next_sha = "d" * 40
        final = platform.execute("publish", stage=_runtime_stage(shared, next_sha, peer), sha=next_sha, scope=peer)
    output = capsys.readouterr().out
    assert final["epoch"] == 5 and final["old"] == restored["new"]
    assert final["new"][service] == restored["new"][service] and final["new"][peer]["sha"] == next_sha
    assert len(censuses) == 2 and host.RELEASES / C not in censuses[0]
    assert all({old, selected, host.RELEASES / A} <= seen for seen in censuses)
    if late_reference:
        assert "slot_cleanup=deferred reason=retirement_unverified" in output
        assert host.RELEASES / C in censuses[1] and (host.RELEASES / C).is_dir()
    else:
        assert "slot_cleanup=complete releases=1" in output and not (host.RELEASES / C).exists()
    assert platform.start.call_count == 3 and attempts == [(service, 3), (service, 4), (peer, 5)]
    assert sorted(p.read_text() for p in host.ROOT.glob("write-*")) == (
        [B, B, C] if service == "agent" else [B, next_sha])
