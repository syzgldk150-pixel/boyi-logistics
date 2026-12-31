"""Host bindings. The production service account can select only fixed units/routes."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import subprocess as sp
import tempfile
import threading
import time

from deploy.v4.transport import clock as clock_bound
from scripts.verify_locked_environment import read_pair
from shared.release_slot import ReleaseBlocked, private_directory, slot_request
from .coordinator import SERVICES, atomic_json, manifest, read_json
from . import runtime_identity as runtime
from .runtime_identity import check_sqlite, lock_digests, sqlite_reason
from .route import PORTS

RUNTIME_PROTOCOL = 2
# Empty by default. Only a reviewed shared release can pin one reversible v2 kit pair.
APPROVED_BOOT_PAIR = ()
HOME = Path("/home/boyce")
ROOT = HOME / ".boyi-deploy/v3"
RELEASES = HOME / "releases"
PROXY = "/usr/local/sbin/boyi-slot-route"

START_MIB_BY_SCOPE = {"console": 600, "agent": 750, "shared": 850}
DEFAULT_START_MIB = 1024
RUNNING_MIN_MIB = 350
START_DROP_MIB = 64
SWAP_MIB_PER_SECOND = 8


def unit(service, slot):
    if service not in SERVICES or slot not in ("A", "B"):
        raise ReleaseBlocked("invalid_unit")
    return service + ("-green" if slot == "B" else "") + ".service"


_WRITE_GUARDS = {
    "--check-scheduled-write-window": ("scheduled_write_window", "SCHEDULED_WRITE_WINDOW_ACTIVE"),
    "--check-running-protected-writes": ("protected_write_quiesce", "PROTECTED_WRITE_RUNNING"),
}


def run(*args, timeout=25, env=None, guard=None):
    try:
        return sp.run([str(x) for x in args], timeout=timeout, check=True, env=env,
                      stdout=sp.PIPE, stderr=sp.PIPE if guard else sp.DEVNULL,
                      stdin=sp.DEVNULL, text=True).stdout.strip()
    except sp.CalledProcessError as exc:
        # A value-free, exact refusal is different from a failed host command.
        # Never include stderr, arguments or a database exception in the report.
        if guard in _WRITE_GUARDS and exc.returncode == 1:
            check, reason = _WRITE_GUARDS[guard]
            match = re.fullmatch(rf"{check}=blocked reason={reason} count=([1-9][0-9]{{0,9}})\n?", exc.stderr or "")
            if match:
                raise ReleaseBlocked(f"{reason.lower()} count={match[1]}") from None
        raise ReleaseBlocked("host_operation_failed") from None
    except (sp.SubprocessError, OSError, UnicodeError):
        raise ReleaseBlocked("host_operation_failed") from None


def request(port, path, *, expected=(200,), upstream=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        conn.request("GET", path, headers={"Host": "boyi.homes", "Connection": "close"})
        response = conn.getresponse()
        data = response.read(65536)
        if upstream is not None and response.getheader("X-Boyi-Upstream") != f"127.0.0.1:{upstream}":
            raise ReleaseBlocked("wrong_console_route")
        if response.status not in expected:
            raise ReleaseBlocked("probe_failed")
        return data
    finally:
        conn.close()


def require_migrated(result):
    if result != "migration_check=ok pending=0":
        raise ReleaseBlocked("migration_requires_maintenance")


def memory_mib(info=None):
    try:
        if info is None:
            info = Path("/proc/meminfo").read_text()
        value, = re.findall(r"^MemAvailable:[ \t]+([0-9]+) kB$", info, re.M)
        return int(value) // 1024
    except (OSError, ValueError):
        raise ReleaseBlocked("memory_sample_unverified") from None


def check_budget(available, free_bytes, *, start, scope=None):
    minimum = START_MIB_BY_SCOPE.get(scope, DEFAULT_START_MIB) if start else RUNNING_MIN_MIB
    if available < minimum:
        raise ReleaseBlocked("insufficient_memory")
    if free_bytes < 5 * 1024**3:
        raise ReleaseBlocked("insufficient_disk")


class _PagingWatch:
    """Compare kernel counter deltas, never historical OOMs or allocated swap."""
    def __init__(self):
        self.previous = None
        self.busy = False

    def observe(self):
        try:
            raw = Path("/proc/vmstat").read_text()
            fields = re.findall(r"^(pswpin|pswpout|oom_kill)[ \t]+([0-9]+)$", raw, re.M)
            if len(fields) != 3:
                raise ValueError
            counters = dict(fields)
            incoming, outgoing, killed = (int(counters[k]) for k in ("pswpin", "pswpout", "oom_kill"))
            page_size = os.sysconf("SC_PAGE_SIZE")
            if page_size <= 0:
                raise ValueError
        except (OSError, ValueError, KeyError):
            raise ReleaseBlocked("memory_sample_unverified") from None
        now = time.monotonic()
        if self.previous is not None:
            then, old_in, old_out, old_killed = self.previous
            if incoming < old_in or outgoing < old_out or killed < old_killed or now < then:
                raise ReleaseBlocked("memory_sample_unverified")
            if killed > old_killed:
                raise ReleaseBlocked("oom_during_release")
            # The final watcher sample can be just microseconds after the last tick.
            if now - then < .1:
                return
            moved = (incoming - old_in + outgoing - old_out) * page_size
            busy = moved >= SWAP_MIB_PER_SECOND * 1024**2 * (now - then)
            if busy and self.busy:
                raise ReleaseBlocked("sustained_swap_pressure")
            self.busy = busy
        self.previous = now, incoming, outgoing, killed


def _check_start_budget(scope):
    # Only wait before the first candidate, never while admission is frozen.
    paging = _PagingWatch()
    high = 0
    for sample in range(3):
        if sample:
            time.sleep(.25)
        available = memory_mib()
        check_budget(available, shutil.disk_usage(HOME).free, start=True, scope=scope)
        paging.observe()
        high = max(high, available)
        if high - available >= START_DROP_MIB:
            raise ReleaseBlocked("available_memory_dropping")


def require_unmounted(tree: Path):
    """st_dev alone cannot distinguish same-device bind mounts on Linux."""
    if not tree.is_absolute() or tree.resolve(strict=True) != tree:
        raise ReleaseBlocked("unsafe_cleanup_path")
    try:
        found_root = False
        with Path("/proc/self/mountinfo").open("rb") as mounts:
            for line in mounts:
                fields = line.split()
                if len(fields) < 10 or b"-" not in fields[6:] or not fields[4].startswith(b"/"):
                    raise ReleaseBlocked("mount_table_unverified")
                raw = re.sub(rb"\\([0-7]{3})", lambda m: bytes([int(m[1], 8)]), fields[4])
                found_root |= raw == b"/"
                if Path(os.fsdecode(raw)).is_relative_to(tree):
                    raise ReleaseBlocked("mounted_cleanup_path")
        if not found_root:
            raise ReleaseBlocked("mount_table_unverified")
    except (OSError, ValueError):
        raise ReleaseBlocked("mount_table_unverified") from None


@contextmanager
def quarantine_for_removal(tree, identity, parent, *, prefix):
    """Pin the verified directory while moving it. An exception preserves quarantine."""
    def check(path):
        private_directory(path)
        require_unmounted(path)
        if not os.path.samestat(identity, path.lstat()) or not shutil.rmtree.avoids_symlink_attacks:
            raise ReleaseBlocked("retirement_unverified")

    private_directory(parent)
    check(tree)
    fd = os.open(tree, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if not os.path.samestat(identity, os.fstat(fd)):
            raise ReleaseBlocked("retirement_unverified")
        quarantine = Path(tempfile.mkdtemp(prefix=prefix, dir=parent))
        retired = quarantine / tree.name
        tree.rename(retired)
        check(retired)
        # Each caller must revalidate the original inventory at its new path.
        yield retired
        check(retired)
        shutil.rmtree(retired)
        quarantine.rmdir()
    finally:
        os.close(fd)


def boot_digest(directory, *, home=HOME):
    """Digest a whole reviewed kit, including filenames. Never approve individual files."""
    hashes = {name: runtime._hash(runtime._file(directory / name, home=home)) for name in runtime.BOOT_FILES}
    return runtime._hash(runtime._encode(hashes) + b"\n")


def require_runtime_readers(home, trees, *, shared):
    """Check the two endpoints, plus the last rollback controller during build preflight."""
    try:
        pair = APPROVED_BOOT_PAIR
        if pair == ():
            return runtime.require_readers(home, trees)
        if (type(pair) is not tuple or len(pair) != 2 or pair[0] == pair[1]
                or not all(runtime._digest(value) for value in pair)):
            raise ValueError
        control = home / ".boyi-deploy/v3"
        runtime._directory(control, home=home, private=True)
        reference = Path(__file__).resolve(strict=True)
        folders = [tree / runtime.POLICY.parent for tree in trees]
        kits = [boot_digest(folder, home=home) for folder in folders]
        observed = {*kits, boot_digest(reference.parent, home=home), boot_digest(control, home=home)}
        if not observed.issubset(pair):
            raise ValueError
        if len(observed) == 1:
            # Roll out or retire the controller approval while all kits still match.
            return runtime.require_readers(home, trees)

        # The identical, reviewed controller must authorize both directions, including
        # resolve from either side of a lost acknowledgement. Never execute a peer.
        controller = runtime._file(reference, home=home)
        if (type(RUNTIME_PROTOCOL) is not int or RUNTIME_PROTOCOL != 2
                or any(runtime.policy(tree, home=home, legacy=False) is None for tree in trees)
                or any(runtime._file(folder / "host.py", home=home) != controller for folder in folders)):
            raise ValueError
    except (OSError, ValueError, RuntimeError, TypeError, KeyError):
        raise ReleaseBlocked("runtime_upgrade_required") from None
    if not shared and kits[0] != kits[1]:
        raise ReleaseBlocked("runtime_requires_shared")


def verify_packages(venv, verifier, locks, *, home=HOME):
    """Pass one exact union to the release's own verifier, including historical single-lock CLIs."""
    try:
        versions = read_pair(locks, read_file=lambda path: runtime._file(path, home=home))
        pins = "".join(f"{name}=={version}\n" for name, version in versions.items())
        # Linux /dev/stdin preserves the original CLI without writing a lock or retrying on error.
        result = sp.run([venv / "bin/python", "-IB", verifier, "/dev/stdin", "--python-version", "3.10"],
                        input=pins.encode(), cwd="/", timeout=60, check=True, stdout=sp.PIPE, stderr=sp.DEVNULL,
                        env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "PIP_CONFIG_FILE": os.devnull,
                             "PYTHONDONTWRITEBYTECODE": "1", "PYTHONNOUSERSITE": "1"})
    except (OSError, ValueError, RuntimeError, sp.SubprocessError) as exc:
        reason = "runtime_lock_conflict" if str(exc) == "runtime_lock_conflict" else "host_operation_failed"
        raise ReleaseBlocked(reason) from None
    if result.stdout != b"locked_environment=ok python=3.10 lock=stdin\n":
        raise ReleaseBlocked("host_operation_failed")


def code_digest(directory, scope):
    """Verify the deployed allowlist, including the file names, never local configuration."""
    from deploy.release_archive import check_path
    hasher = hashlib.sha256()
    for relative in (directory / "_manifests" / (scope + ".txt")).read_text().splitlines():
        name = scope + "/" + relative
        check_path(name)
        path = directory / name
        if path.resolve() != path or not path.is_file():
            raise ReleaseBlocked("unsafe_payload")
        hasher.update(name.encode() + b"\0" + hashlib.sha256(path.read_bytes()).digest())
    return hasher.hexdigest()


def materialize(stage, sha, venv):
    """The immutable code tree is distinct from slot state and can be reused by SHA."""
    if not re.fullmatch("[0-9a-f]{40}", sha):
        raise ReleaseBlocked("invalid_release_sha")
    if venv.parent != HOME / ".boyi-venvs" or venv.resolve(strict=True) != venv:
        raise ReleaseBlocked("unverified_environment")
    dest = RELEASES / sha
    meta = {name: code_digest(stage, name) for name in (*SERVICES, "shared")}
    meta["venv"] = str(venv)
    try:
        locks = lock_digests(stage, stage, home=HOME)
        runtime.environment(HOME, locks, candidate=venv)
        meta.update(runtime.binding(HOME, venv, locks, runtime.policy(stage, home=HOME)))
    except (OSError, ValueError, KeyError, TypeError):
        raise ReleaseBlocked("runtime_binding_invalid") from None
    if "BOYI_SCOPE_FINGERPRINTS" in os.environ:
        hashes = os.environ["BOYI_SCOPE_FINGERPRINTS"].split(",")
        if len(hashes) != 3 or not all(re.fullmatch("[0-9a-f]{64}", value) for value in hashes):
            raise ReleaseBlocked("invalid_scope_fingerprints")
        meta["fingerprints"] = dict(zip(("agent", "console", "shared"), hashes))
    RELEASES.mkdir(mode=0o700, exist_ok=True)
    if RELEASES.resolve() != RELEASES:
        raise ReleaseBlocked("unsafe_release_directory")
    if not dest.exists():
        candidate = RELEASES / (".incoming-" + stage.name)
        candidate.mkdir(mode=0o700)
        for name in (*SERVICES, "shared", "_manifests"):
            shutil.copytree(stage / name, candidate / name, symlinks=True,
                            ignore=shutil.ignore_patterns("__pycache__"))
        for relative in ("agent/runtime", "agent/agent/state", "agent/agent/tms_runtime/state", "agent/feishu/state"):
            origin = HOME / relative
            if not origin.is_dir():
                origin.mkdir(mode=0o700, exist_ok=True)
            if origin.resolve() != origin:
                raise ReleaseBlocked("unsafe_runtime_path")
            (candidate / relative).symlink_to(origin, target_is_directory=True)
        atomic_json(candidate / "release.json", meta)
        candidate.rename(dest)
    if read_json(dest / "release.json") != meta:
        raise ReleaseBlocked("release_tree_conflict")
    return dest


def verify_tree(target):
    directory = RELEASES / target.sha
    digest = read_json(directory / "release.json")
    for name in (target.service, "shared"):
        if code_digest(directory, name) != digest[name]:
            raise ReleaseBlocked("release_digest_mismatch")
    return digest


def verified_pair(slots):
    """Verify the real per-service SHAs and both binding records before executing anything."""
    try:
        data = {name: verify_tree(target) for name, target in slots.items()}
        trees = {name: RELEASES / target.sha for name, target in slots.items()}
        return runtime.pair_binding(HOME, trees, data)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ReleaseBlocked(sqlite_reason(exc)) from None


def inactive(target):
    fields = run("systemctl", "show", unit(target.service, target.slot), "-p", "ActiveState",
                 "-p", "MainPID", "-p", "ControlPID", "-p", "LoadState").splitlines()
    return ({"ControlPID=0", "MainPID=0", "LoadState=loaded"} <= set(fields)
            and bool(set(fields) & {"ActiveState=inactive", "ActiveState=failed"}))


class Host:
    def __init__(self, stage, sha, venv, emergency=False):
        self.stage, self.sha, self.venv = stage, sha, venv
        self.emergency = emergency
        self.low_memory = threading.Event()
        self._memory_reason = "insufficient_memory"
        self.minimum_mib = None
        self.memory_stats = {}
        self._observed_at = {}
        self._tracking = False

    def observe_slot_memory(self, target, pid):
        """Sample the verified main PID only. Optional telemetry must not decide ownership."""
        if not self._tracking:
            return
        prefix = f"{target.service}_{target.slot.lower()}"
        now = time.monotonic()
        if now - self._observed_at.get(prefix, float("-inf")) < 1:
            return
        self._observed_at[prefix] = now
        for file, field, name in (("status", "VmHWM", "rss_hwm_kib"), ("smaps_rollup", "Pss", "pss_max_kib")):
            try:
                raw = Path(f"/proc/{pid}/{file}").read_text()
                sample = re.search(rf"^{field}:\s+(\d+) kB$", raw, re.M)
                if sample:
                    key = prefix + "_" + name
                    self.memory_stats[key] = max(self.memory_stats.get(key, 0), int(sample[1]))
            except (OSError, ValueError):
                # Missing PSS or a disappearing PID is not a zero-byte sample.
                pass

    def _sample_memory(self):
        try:
            raw = Path("/proc/meminfo").read_text()
            available = memory_mib(raw)
            self.minimum_mib = available if self.minimum_mib is None else min(self.minimum_mib, available)
            stats = self.memory_stats
            stats.setdefault("start_mib", available)
            stats["end_mib"] = available
            stats["samples"] = stats.get("samples", 0) + 1
            if available < RUNNING_MIN_MIB:
                self.low_memory.set()
            swap = dict(re.findall(r"^(SwapTotal|SwapFree):\s+(\d+) kB$", raw, re.M))
            if len(swap) == 2:
                used = int(swap["SwapTotal"]) - int(swap["SwapFree"])
                stats["swap_max_kib"] = max(stats.get("swap_max_kib", 0), used)
            self._paging.observe()
        except Exception as exc:
            if isinstance(exc, ReleaseBlocked) and str(exc) in ("oom_during_release", "sustained_swap_pressure"):
                self._memory_reason = str(exc)
            else:
                self._memory_reason = "memory_sample_unverified"
                self.memory_stats["sampling_error"] = 1
            self.low_memory.set()

    @contextmanager
    def watch_memory(self):
        stop = threading.Event()

        def sample():
            while not stop.wait(.2):
                self._sample_memory()

        self.minimum_mib = None
        self.memory_stats = {}
        self._observed_at = {}
        self._tracking = True
        self._paging = _PagingWatch()
        self._sample_memory()
        thread = threading.Thread(target=sample, daemon=True)
        thread.start()
        try:
            yield
        finally:
            stop.set()
            thread.join()
            self._sample_memory()
            self._tracking = False

    @staticmethod
    def check_clock():
        try:
            clock_bound()
        except (OSError, KeyError, ValueError, IndexError, sp.SubprocessError):
            raise ReleaseBlocked("clock_not_verified") from None

    def check_resources(self, *, start, scope=None):
        if self.low_memory.is_set():
            raise ReleaseBlocked(self._memory_reason)
        # Clock verification can block on two external commands. Never start a
        # candidate or hand over ownership against a pre-verification sample.
        if start or time.monotonic() - getattr(self, "_clock_time", float("-inf")) >= 5:
            self.check_clock()
            self._clock_time = time.monotonic()
        if start:
            _check_start_budget(scope)
        else:
            check_budget(memory_mib(), shutil.disk_usage(HOME).free, start=False)
        if self.low_memory.is_set():
            raise ReleaseBlocked(self._memory_reason)
        if (ROOT.parent / "scheduler-release.pause").exists():
            raise ReleaseBlocked("existing_hold")

    @staticmethod
    def check_observation(target, status):
        if target.service != "agent":
            return
        proof = status["evidence"]
        expected = status["state"] in ("active", "frozen", "prepared")
        if (proof.get("owns_lock") is not expected or
                (status["state"] in ("active", "prepared") and proof.get("wechat_ready") is not True) or
                (expected and (type(proof.get("session_id")) is not int
                               or proof["session_id"] != proof.get("owner_id"))) or
                proof.get("business_started") is not (status["state"] in ("active", "frozen"))):
            raise ReleaseBlocked("unconfirmed_writer")

    def check_pid(self, target, pid):
        if int(run("systemctl", "show", unit(target.service, target.slot), "-p", "MainPID", "--value")) != pid:
            raise ReleaseBlocked("slot_pid_mismatch")
        self.observe_slot_memory(target, pid)

    def check_infrastructure(self):
        run("sudo", "-n", PROXY, "--check")
        for name in SERVICES:
            for slot in ("A", "B"):
                service = unit(name, slot)
                if run("systemctl", "show", service, "-p", "WorkingDirectory", "--value") != str(HOME / name):
                    raise ReleaseBlocked("wrong_slot_directory")
                for action in ("start", "stop"):
                    run("sudo", "-n", "-l", "/usr/bin/systemctl", action, service)
        for a in "AB":
            for b in "AB":
                run("sudo", "-n", "-l", PROXY, a, b)

    def independent_snapshot(self, slots, incoming=None):
        from .independent import capture

        target = slots["agent"]
        status = slot_request(target, timeout=15)
        self.check_pid(target, status["pid"])
        self.check_observation(target, status)
        readers = [RELEASES / target.sha]
        if incoming and incoming["agent"] != target:
            readers.append(self.stage if self.stage is not None else RELEASES / incoming["agent"].sha)
        return capture(HOME, status, readers)

    def verify_recovery(self, before, after):
        # Re-observe both bindings before completing an interrupted switch.
        # Never materialize, migrate, repair or rerun a build from resolve.
        self.select_runtime(before)
        self.verify_rollback_environment(before)
        self._verify_transition(self.python.parent.parent, before, after)
        self.verify_rollback_environment(after)

    def _verify_transition(self, prior, before, after):
        self.select_runtime(after)
        if any(runtime.V2_NAME.fullmatch(p.name) for p in (prior, self.python.parent.parent)):
            require_runtime_readers(HOME, [RELEASES / pair["agent"].sha for pair in (before, after)],
                                    shared=all(before[name] != after[name] for name in SERVICES))

    def prepare(self, before, after, services):
        private_directory(ROOT)
        # A bad incumbent would leave no verified rollback pair.
        self.select_runtime(before)
        self.verify_rollback_environment(before)
        incumbent = (RELEASES / before["agent"].sha, self.python)
        prior = self.python.parent.parent
        if self.stage is not None:
            if any(runtime.V2_NAME.fullmatch(p.name) for p in (prior, self.venv)):
                require_runtime_readers(HOME, [self.stage, RELEASES / before["agent"].sha],
                                        shared=set(services) == set(SERVICES))
            materialize(self.stage, self.sha, self.venv)
            (self.stage / "_rollback").mkdir(exist_ok=True, mode=0o700)
            atomic_json(self.stage / "_rollback/slot-manifest.json", manifest(before))
        self._verify_transition(prior, before, after)
        if self.stage is None and before != after:
            self.verify_rollback_environment(after)
        # A successful handover makes the incumbent the next rollback target.
        # Prove both real Agent trees, even when the two interpreters are identical.
        require_migrated(self._migration("--check"))
        if incumbent != (RELEASES / after["agent"].sha, self.python):
            require_migrated(self._migration("--check", selected=incumbent))
        if "agent" in services:
            self.preflight("agent")

    def select_runtime(self, slots):
        """Bind the installed pair, including split-SHA releases, before migration or startup."""
        code = RELEASES / slots["agent"].sha
        venv, locks = verified_pair(slots)
        try:
            facts = check_sqlite(venv, locks, home=HOME)
        except ValueError as exc:
            raise ReleaseBlocked(sqlite_reason(exc)) from None
        self.code, self.python = code, venv / "bin/python"
        return facts

    def verify_rollback_environment(self, after):
        verifier = self.code / "agent/scripts/verify_locked_environment.py"
        verify_packages(self.python.parent.parent, verifier,
                        [RELEASES / after[name].sha / name / "requirements.lock" for name in SERVICES], home=HOME)

    def _migration(self, *args, selected=None):
        if args != ("--check",) and (selected is not None or not args or args[0] not in _WRITE_GUARDS):
            raise ReleaseBlocked("unsafe_migration_mode")
        code, python = selected if selected is not None else (self.code, self.python)
        env = dict(os.environ, MIGRATION_ENV_FILE=str(HOME / "agent/.env"),
                   PYTHONPATH=str(code) + ":" + str(code / "agent"))
        guard = args[0] if args and args[0] in _WRITE_GUARDS else None
        return run(python, "-B", code / "agent/scripts/run_migrations.py", *args, env=env, guard=guard)

    def _schedule(self, minutes_before, minutes_after):
        result = self._migration("--check-scheduled-write-window",
                                 "--scheduled-write-window-before-minutes", str(minutes_before),
                                 "--scheduled-write-window-after-minutes", str(minutes_after))
        if not re.fullmatch(r"scheduled_write_window=ok checked_schedules=\d+", result):
            raise ReleaseBlocked("scheduled_write_guard")

    def _writes(self):
        if self._migration("--check-running-protected-writes") != "protected_write_quiesce=ok running_writes=0":
            raise ReleaseBlocked("protected_writes")

    def preflight(self, scope):
        if scope != "console":
            self._writes()
            # Emergency narrows the wide window only. Always verify the actual
            # schedules, including both sides of the nearest minute boundary.
            self._schedule(*((1, 1) if self.emergency else (60, 45)))
            self.checked = time.monotonic()

    def last_guard(self):
        self._writes()
        self.check_resources(start=False)
        if time.monotonic() - self.checked > 15:
            raise ReleaseBlocked("expired_schedule_check")

    is_inactive = staticmethod(inactive)

    def assert_inactive(self, target):
        if not inactive(target):
            raise ReleaseBlocked("slot_still_live")

    def start(self, target):
        self.assert_inactive(target)
        if target.address.exists():
            node = target.address.lstat()
            if (target.address.is_symlink() or not target.address.is_socket() or node.st_uid != os.geteuid()):
                raise ReleaseBlocked("bad_control_node")
            target.address.unlink()
        atomic_json(ROOT / f"{target.service}-{target.slot}.json", target.target())
        run("sudo", "-n", "systemctl", "start", unit(target.service, target.slot))
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline:
            self.check_resources(start=False)
            if target.address.is_socket():
                try:
                    slot_request(target)
                    return
                except (ConnectionRefusedError, FileNotFoundError):
                    pass
            if inactive(target):
                raise ReleaseBlocked("warmup_failed")
            time.sleep(.2)
        raise ReleaseBlocked("warmup_timeout")

    def stop(self, target):
        run("sudo", "-n", "systemctl", "stop", unit(target.service, target.slot), timeout=90)

    def signed_health(self, target):
        port = PORTS["agent"][target.slot]
        if json.loads(request(port, "/health")).get("release_sha") != target.sha:
            raise ReleaseBlocked("wrong_release_sha")
        answer = run("bash", self.code / "agent/deploy/slots/probe.sh", self.code, target.sha, port)
        if answer != "service_identity_smoke=ok":
            raise ReleaseBlocked("candidate_identity_failed")

    def route(self, slots):
        run("sudo", "-n", PROXY, slots["agent"].slot, slots["console"].slot)

    def verify_route(self, slots):
        claim = slots["agent"].slot + slots["console"].slot
        if request(9000, "/_boyi_slot_pair").decode().strip() != claim:
            raise ReleaseBlocked("route_not_confirmed")

    def verify_live(self, slots):
        if json.loads(request(9000, "/health")).get("release_sha") != slots["agent"].sha:
            raise ReleaseBlocked("wrong_active_sha")
        request(9000, "/_boyi_console_slot", expected=(200, 302, 303),
                upstream=PORTS["console"][slots["console"].slot])

    def drain_connections(self):
        deadline = time.monotonic() + 35
        while time.monotonic() < deadline:
            if "nginx: worker process is shutting down" not in run("ps", "-C", "nginx", "-o", "args="):
                return
            time.sleep(.25)
        raise ReleaseBlocked("previous_connections_not_drained")
