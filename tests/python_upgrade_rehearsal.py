"""Explicit offline lab, never a deployment entry point. See the Python upgrade acceptance guide."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import zipfile
from unittest.mock import Mock, call

import pytest

from deploy.slots import gateway_bundle as gateways, host, independent, provision, runtime_build
from deploy.slots import runtime_identity as runtime
from deploy.slots.coordinator import identities, read_json
from shared.release_slot import ReleaseBlocked
from tests.mysql_migrated_database import database  # noqa: F401
from tests.test_slot_runtime_builds import REPO, _artifacts, _encoded, _sha
from tests.test_slot_runtime_lifecycle import A, B, C, _advance, _installed, _kit, _platform, _prepare
from tests.test_slot_sqlite_runtime import _snapshot


OLD = Path("/usr/local/bin/python3.10")
NEW = Path("/usr/bin/python3.10")
WHEELS = Path("/opt/wheels")
CATALOG = Path("/opt/approved-wheels.json")
SERVICES = ("agent", "console")


def _stage(home, monkeypatch, media):
    """Build a disposable original service pair from both exact repository locks."""
    for module in (host, provision):
        monkeypatch.setattr(module, "HOME", home)
        monkeypatch.setattr(module, "ROOT", home / ".boyi-deploy/v3")
    monkeypatch.setattr(host, "RELEASES", home / "releases")
    stage = home / ".boyi-deploy/release-test"
    stage.mkdir(mode=0o700, parents=True)
    for path in (*runtime.LOCKS, *independent.RECEIPT_FILES):
        (home / path).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(REPO / path, home / path)
    scripts = ("verify_locked_environment.py", "run_migrations.py", "migration_connection.py",
               "migration_055_domain_databases.py", "scheduled_write_window.py")
    shared = [p.relative_to(REPO) for p in (REPO / "shared").rglob("*.py") if p.name != "secrets.py"]
    migrations = [p.relative_to(REPO) for p in (REPO / "agent/migrations").glob("*.sql")]
    assert migrations
    for path in (*runtime.LOCKS, *(f"agent/scripts/{name}" for name in scripts), *migrations, *shared):
        (stage / path).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(REPO / path, stage / path)
    (home / "agent/agent/tms_runtime").mkdir(parents=True)
    for kind, state in gateways.STATE.items():
        (home / state).mkdir(mode=0o700, parents=True)
        for name, contents in gateways._members(kind, lambda p: (REPO / p).read_bytes()).items():
            (stage / name).parent.mkdir(parents=True, exist_ok=True)
            (stage / name).write_bytes(contents)
    locks = runtime.lock_digests(home, home, home=home)
    key = runtime.joint_digest(locks)
    old = home / ".boyi-venvs" / ("runtime-deps-" + key)
    old.mkdir(parents=True, mode=0o700)
    # The underlying wheel collection is reviewed before the lab and mounted read-only.
    # Exercise the production selection checks before using any wheel, even for v1.
    initial = _artifacts(home, stage, OLD, reviewed_media=media)
    approved, pins = runtime_build._approved_artifacts(home, stage, locks, initial.digest)
    runtime_build.install(old, approved, pins)
    (old / runtime.LEGACY_MARKER).write_text(key + "\n")
    (old / runtime.LEGACY_MARKER).chmod(0o600)
    for service in SERVICES:
        (home / service / ".venv").symlink_to(old)
    _kit(stage)
    return stage, old, locks


def _receivers(home, sha, expected, locks):
    """Only prepare/verify. No unit installation, credential loader, main or serve."""
    for kind, state in gateways.STATE.items():
        package = home / "gateways" / kind / sha
        files = gateways._members(kind, lambda p: (REPO / p).read_bytes())
        digest = gateways._source(kind, sha, files, locks)["source_digest"]
        before = _snapshot(home / state)
        meta = gateways.prepare_bundle(kind, sha, digest, home=home)
        assert Path(meta["venv"]) == expected and (package / state).readlink() == home / state
        assert gateways.verify_bundle(package, home=home, expected=digest) == meta
        assert _snapshot(home / state) == before


def _checked_platform(*args):
    platform = _platform(*args)
    platform._migration = Mock(wraps=host.Host._migration.__get__(platform))
    platform.preflight = Mock(wraps=host.Host.preflight.__get__(platform))
    return platform


def _assert_read_only_checks(platform, prior_sha, prior_env):
    assert platform._migration.call_args_list == [
        call("--check"), call("--check", selected=(host.RELEASES / prior_sha, prior_env / "bin/python")),
        call("--check-running-protected-writes"),
        call("--check-scheduled-write-window", "--scheduled-write-window-before-minutes", "60",
             "--scheduled-write-window-after-minutes", "45"),
    ]
    platform.start.assert_not_called()


def test_two_builds_with_the_real_locks(tmp_path, monkeypatch, request):
    assert Path(sys.executable).resolve() == OLD and not OLD.samefile(NEW)
    assert all(os.statvfs(p).f_flag & os.ST_RDONLY and not p.is_symlink() for p in (WHEELS, CATALOG))
    assert all(p.is_file() and not p.is_symlink() and p.suffix == ".whl" for p in WHEELS.iterdir())
    raw = CATALOG.read_bytes()
    catalog = json.loads(raw)
    if not isinstance(catalog, dict) or _encoded(catalog) != raw or set(catalog) != {p.name for p in WHEELS.iterdir()}:
        pytest.fail("lab_wheel_catalog_invalid")
    media = WHEELS, catalog
    # Check the lab before resolving the module fixture, which creates a UUID test DB.
    if (os.getenv("RUN_MYSQL_INTEGRATION"), os.getenv("V3_ISOLATED_MYSQL"), os.getenv("AGENT_DB_HOST"),
            os.getenv("AGENT_DB_PORT"), os.getenv("AGENT_DB_NAME")) != (
            "1", "1", "127.0.0.1", "33330", "agent_control_plane_test"):
        pytest.fail("isolated_mysql_required")
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    migrated = request.getfixturevalue("database")
    monkeypatch.setenv("AGENT_DB_NAME", migrated.database)
    stage, old, locks = _stage(tmp_path, monkeypatch, media)
    before = _snapshot(old)
    links = [tmp_path / name / ".venv" for name in SERVICES]
    retained = [(p.lstat().st_ino, p.readlink()) for p in links]
    assert _prepare(stage, A, operation="prepare") == old
    provision.prepare(_checked_platform(stage, A, old))
    (stage / "_infrastructure/control").rename(host.ROOT)
    first = identities(host.ROOT, read_json(host.ROOT / "current.json"))
    assert not (host.ROOT / "previous.json").exists()
    _installed(A, old)
    _receivers(tmp_path, A, old, locks)

    approval = _artifacts(tmp_path, stage, NEW, reviewed_media=media)
    _prepare(stage, B, scope="agent", error="runtime_requires_shared")
    _prepare(stage, A, error="release_tree_conflict")
    assert list(old.parent.iterdir()) == [old] and _snapshot(old) == before
    new = _prepare(stage, B)
    old_facts, new_facts = [runtime.check_sqlite(path, locks, home=tmp_path) for path in (old, new)]
    assert new_facts.locks == old_facts.locks and new_facts.build.executable_sha256 != old_facts.build.executable_sha256
    assert new_facts.source == "base" and new_facts.artifact_rule is None
    versions = tuple(fact.build.version.split()[0] for fact in (old_facts, new_facts))
    assert (versions, old_facts.source) in {
        (("3.10.19", "3.10.20"), "base"),
        (("3.10.20", "3.10.20"), "builtin"),
    }
    assert (new / "bin/python").resolve() == NEW and (old / "bin/python").resolve() == OLD
    sealed = _snapshot(new)
    # Recovery uses the historical single-lock CLI. Exercise the maintenance pair CLI separately.
    for venv, snapshot in ((old, before), (new, sealed)):
        result = subprocess.run(
            [venv / "bin/python", "-IB", stage / "agent/scripts/verify_locked_environment.py",
             "--check-pair", *(stage / path for path in runtime.LOCKS), "--python-version", "3.10"],
            env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "PIP_CONFIG_FILE": os.devnull},
            cwd="/", stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=60,
        )
        assert (result.returncode, result.stdout == b"locked_environment=ok python=3.10 lock=pair\n") == (0, True)
        if _snapshot(venv) != snapshot:
            pytest.fail("lab_pair_check_changed_environment")
    second = _advance(first, B)
    candidate = _checked_platform(stage, B, new)
    candidate.prepare(first, second, SERVICES)
    _assert_read_only_checks(candidate, A, old)
    _installed(B, new)
    _receivers(tmp_path, B, new, locks)

    # A fresh SHA can reuse an already sealed runtime without its installation media.
    approval.folder.rename(tmp_path / "disconnected")
    assert _prepare(stage, C) == new
    original_digest = _plugin_zip(tmp_path, "old", "1.0.0")
    replacement_digest = _plugin_zip(tmp_path, "new", "1.0.1")
    _consumers(tmp_path, old, "old", "new", original_digest)
    installed = _snapshot(tmp_path / "old")
    _consumers(tmp_path, new, "new", "old", replacement_digest)
    replacement = _snapshot(tmp_path / "new")
    _consumers(tmp_path, old, "old", "new", original_digest)
    assert _snapshot(tmp_path / "old") == installed and _snapshot(tmp_path / "new") == replacement
    # The separate empty database has no migration ledger. Never apply a pending
    # change during slot preparation, even when the old interpreter is healthy.
    with monkeypatch.context() as empty:
        empty.setenv("AGENT_DB_NAME", "agent_control_plane_test")
        blocked = _checked_platform()
        with pytest.raises(ReleaseBlocked, match="^migration_requires_maintenance$"):
            blocked.prepare(second, _advance(second, A), SERVICES)
        blocked._migration.assert_called_once_with("--check")
        blocked.preflight.assert_not_called()
        blocked.start.assert_not_called()
    rollback = _checked_platform()
    rollback.prepare(second, _advance(second, A), SERVICES)
    _assert_read_only_checks(rollback, B, new)
    assert rollback.python == old / "bin/python"
    assert not any(p.start.called for p in (candidate, rollback))
    _installed(A, old)
    _receivers(tmp_path, A, old, locks)
    assert _snapshot(old) == before and _snapshot(new) == sealed
    assert [(p.lstat().st_ino, p.readlink()) for p in links] == retained


def _plugin_zip(home, label, version):
    """New test releases from the same reviewed sample and a hash-locked, offline dependency."""
    from agent.automation_plugins import developer_v2
    from tests.test_slot_runtime_builds import _wheel

    plugin = "upgrade_sample"
    manifest = developer_v2._minimal_manifest(plugin_id=plugin, name="Sample", version=version)
    wheel = home / "samplelib-1-py3-none-any.whl"
    if not wheel.exists():
        _wheel(wheel, "samplelib")
    requirement = "payload/requirements.lock"
    bundled = f"payload/wheelhouse/{wheel.name}"
    manifest["runtime"].update(requirements_lock=requirement, wheelhouse=[bundled])
    with zipfile.ZipFile(home / f"{label}.zip", "x") as archive:
        archive.writestr("manifest.json", json.dumps(manifest, sort_keys=True))
        archive.writestr("payload/main.py", (
            'import samplelib, sys\n'
            'assert samplelib.PROBE and sys.prefix == "/plugin/venv"\n'
            'assert samplelib.__file__.startswith("/plugin/venv/")\n'
            'print("fixture-ready")\n'
        ))
        archive.writestr("payload/boyi_plugin_sdk.py", developer_v2._SDK_SOURCE_PATH.read_bytes())
        archive.writestr(requirement, f"samplelib==1 --hash=sha256:{_sha(wheel.read_bytes())}\n")
        archive.writestr(bundled, wheel.read_bytes())
    return _sha((home / f"{label}.zip").read_bytes())


def _consumers(home, venv, label, other, digest):
    child = subprocess.run(
        [venv / "bin/python", "-B", "-m", "tests.python_upgrade_consumer", home, B, label, other],
        env={"PATH": "/usr/bin:/bin", "HOME": str(home), "LANG": "C.UTF-8", "PYTHONPATH": f"{REPO / 'agent'}:{REPO}",
             "PYTHONDONTWRITEBYTECODE": "1", "PYTHONNOUSERSITE": "1", "PIP_CONFIG_FILE": os.devnull},
        cwd=REPO, timeout=150, input=digest.encode("ascii"), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
    )
    sequence = [b"_check_pair", b"_gone_link", b"_plugin", b"verified"]
    stages = [v for v in child.stdout.splitlines() if v in sequence]
    if child.returncode != 0 or stages != sequence:
        pytest.fail(f"lab_consumer_unverified role={label} stages={len(stages)}")


@pytest.mark.parametrize(("python", "tag", "site_disabled_uses_venv"), [
    (OLD, "310", False), (NEW, "310", False),
    (Path("/usr/bin/python3.12"), "312", False),
    (Path("/opt/proposal/bin/python3.14"), "314", True),
], ids=("original", "replacement", "control-312", "proposal-314"))
def test_actual_prefix_and_minor_gates(tmp_path, python, tag, site_disabled_uses_venv):
    from deploy.slots import sqlite_runtime as sqlite
    from tests.test_slot_sqlite_runtime import _locks

    locks = _locks(tmp_path, (tmp_path, tmp_path))
    key = runtime.joint_digest(locks)
    root = tmp_path / ".boyi-venvs" / ("runtime-deps-" + key)
    root.mkdir(mode=0o700, parents=True)
    base = python.parent.parent

    def run(executable, *args, injected=False):
        env = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "HOME": str(tmp_path)}
        if injected:
            env["PYTHONHOME"] = str(base)
        return subprocess.run([executable, "-B", *args], cwd=tmp_path, env=env,
                              capture_output=True, timeout=20, stdin=subprocess.DEVNULL)

    assert run(python, "-I", "-m", "venv", "--copies", "--without-pip", root).returncode == 0
    (root / runtime.LEGACY_MARKER).write_text(key + "\n")
    copied = root / "bin/python"
    before = _snapshot(tmp_path)
    status, data = sqlite._run(root, "layout")
    assert status == 0 and data["soabi"].startswith(f"cpython-{tag}-")
    assert data["origin"] == "built-in" or data["origin"].endswith(data["suffix"])
    # Even successful in-memory SQLite transactions do not grant production admission.
    check = 'import runpy,sys; assert runpy.run_path(sys.argv[1])["_query"]()'
    assert run(copied, "-I", "-S", "-c", check, sqlite.__file__).returncode == 0
    probe = (
        'import sys; assert sys.base_prefix == sys.argv[1] and sys.prefix == sys.argv[2]; '
        'assert not sys.flags.no_site or not any(p.endswith("site-packages") for p in sys.path)'
    )
    for injected in (False, True):
        expected = root if site_disabled_uses_venv else base
        assert run(copied, "-s", "-S", "-c", probe, base, expected, injected=injected).returncode == 0
        assert run(copied, "-s", "-c", probe, base, root, injected=injected).returncode == 0
    build = sqlite.Build(data["implementation"], data["version"], _sha(copied.read_bytes()),
                         data["platform"], data["machine"], data["soabi"], data["suffix"])
    if tag == "310":
        sqlite.require_supported_build(build)
        assert runtime.check_sqlite(root, locks, home=tmp_path).build == build
    else:
        with pytest.raises(ValueError, match="^sqlite_abi_mismatch$"):
            sqlite.require_supported_build(build)
        with pytest.raises(ValueError, match="^sqlite_untrusted_interpreter$"):
            runtime.check_sqlite(root, locks, home=tmp_path)
        verifier = REPO / "agent/scripts/verify_locked_environment.py"
        agent, console = (tmp_path / path for path in runtime.LOCKS)
        for args in ((agent,), (console,), ("--check-pair", agent, console)):
            denied = run(copied, "-I", verifier, *args)
            assert denied.returncode == 1 and not denied.stdout
            assert b"python: expected 3.10, installed " in denied.stderr
        for entry in gateways.ENTRY.values():
            denied = run(copied, "-I", "-c", gateways._PROBE, entry)
            assert denied.returncode == 1 and denied.stderr.endswith(b"RuntimeError: unexpected_interpreter\n")
    assert _snapshot(tmp_path) == before


# Only the child sees the replaced file or the absent extension, never the host.
_FAULT = r"""
import sys
from pathlib import Path
from deploy.slots import receipt_runtime as site, runtime_identity as runtime
home, current, target = map(Path, sys.argv[1:])
locks = runtime.lock_digests(home, home, home=home)
starts = []
sys.addaudithook(lambda event, args: starts.append(event) if event == "subprocess.Popen" else None)
def expect(reason, operation):
    try:
        operation()
    except ValueError as exc:
        assert str(exc) == reason
    else:
        raise AssertionError("expected refusal")
if (target / runtime.READY).is_file():
    expect("runtime_build_mismatch", lambda: runtime.check_sqlite(target, locks, home=home))
    assert not starts
else:
    info = target.stat()
    identity = f"{info.st_dev}:{info.st_ino}"
    expect("sqlite_missing", lambda: runtime.check_sqlite(target, locks, home=home, new_identity=identity))
    expect("sqlite_abi_mismatch", lambda: site.ensure_channel_sqlite(
        target, current, locks=locks, home=home, new_identity=identity))
    assert len(starts) == 2
print("refused")
"""


@pytest.mark.parametrize("fault", ["changed_base", "missing_extension"])
def test_real_base_faults_do_not_repair_or_rebind(tmp_path, fault):
    from tests.test_slot_runtime_builds import _base, _ready
    from tests.test_slot_sqlite_runtime import _venv

    stage, old, locks = _base(tmp_path)
    if fault == "changed_base":
        media = _artifacts(tmp_path, stage, OLD)
        target, _ = _ready(tmp_path, stage, media, OLD)
        assert runtime.check_sqlite(target, locks, home=tmp_path).source in {"builtin", "base"}
        source, mount = NEW, OLD
        # A locally compiled prefix and a distro prefix can have different owners.
        # Preserve the original ownership so this drill isolates the byte change.
        if NEW.stat().st_uid != OLD.stat().st_uid:
            source = tmp_path / "replacement"
            shutil.copyfile(NEW, source)
            source.chmod(0o755)
        assert source.stat().st_uid == OLD.stat().st_uid
    else:
        target, _ = _venv(tmp_path, locks, NEW, ready=False, name="runtime-deps-v2-" + "a" * 64 + "-" + "b" * 32)
        mount = NEW.parent.parent / "lib/python3.10/lib-dynload"
        assert len(list(mount.glob("_sqlite3.*.so"))) == 1
        source = tmp_path / "no-extension"
        shutil.copytree(mount, source, ignore=shutil.ignore_patterns("_sqlite3.*.so"))
    before = _snapshot(tmp_path)
    paths = ("/usr", "/bin", "/lib", "/lib64", "/etc/ld.so.cache", REPO / "agent/deploy", REPO / "agent/scripts",
             REPO / "shared")
    command = ["/usr/bin/bwrap", "--unshare-all", "--die-with-parent", "--new-session", "--dev", "/dev", "--proc", "/proc"]
    for path in paths:
        command.extend(("--ro-bind", path, path))
    # Keep the lab tree writable so an unintended repair would be observable.
    command.extend(("--bind", tmp_path, tmp_path, "--ro-bind", source, mount, "--chdir", "/",
                    NEW, "-B", "-S", "-c", _FAULT, tmp_path, old, target))
    result = subprocess.run(command, env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8",
                            "PYTHONPATH": f"{REPO / 'agent'}:{REPO}"}, timeout=30, capture_output=True)
    assert (result.returncode, result.stdout == b"refused\n") == (0, True)
    assert _snapshot(tmp_path) == before
