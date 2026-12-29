"""The staged receiver can be verified and imported without its old release or any live state."""
import fcntl
import hashlib
import json
import subprocess
from pathlib import Path
import sys

import pytest

from deploy.slots import gateway_bundle as bundle


REPO = Path(__file__).resolve().parents[1]
SHA = "b" * 40


def _fixture(home, kind, *, sha=SHA, read=lambda path: (REPO / path).read_bytes()):
    release = home / "releases" / sha
    release.mkdir(mode=0o700, parents=True)
    (home / ".boyi-deploy").mkdir(mode=0o700)
    (home / ".boyi-deploy/release.lock").touch(mode=0o600)
    (home / bundle.STATE[kind]).mkdir(mode=0o700, parents=True)
    data = bundle._members(kind, read)
    locks = {name: read(name) for name in bundle.LOCKS}
    for name, contents in (data | locks).items():
        member = release / name
        member.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        member.write_bytes(contents)
        member.chmod(0o644)
    hashes = {k: hashlib.sha256(v).hexdigest() for k, v in locks.items()}
    key = hashlib.sha256("".join(f"{k.split('/')[0]}={v}\n" for k, v in hashes.items()).encode()).hexdigest()
    venv = home / ".boyi-venvs" / ("runtime-deps-" + key)
    (venv / "bin").mkdir(mode=0o700, parents=True)
    venv.chmod(0o700)
    (venv / ".boyi-requirements.sha256").write_text(key + "\n")
    (venv / ".boyi-requirements.sha256").chmod(0o600)
    python = venv / "bin/python"
    python.symlink_to(Path(sys.executable).resolve())
    (venv / "pyvenv.cfg").write_text(f"home = {sys.base_prefix}/bin\ninclude-system-site-packages = false\n")
    site = venv / "lib/python3.10/site-packages"
    site.mkdir(parents=True)
    (site / "test-dependencies.pth").write_text(
        "".join(f"{path}\n" for path in sys.path if path and not Path(path).is_relative_to(REPO))
    )
    info = dict.fromkeys(("agent", "console", "shared"), "e" * 64)
    info["venv"] = str(venv)
    bundle._write(release / "release.json", json.dumps(info).encode())
    digest = bundle._source(kind, sha, data, hashes)["source_digest"]
    return release, home / "gateways" / kind / sha, digest


@pytest.mark.parametrize("kind", ["feishu", "wechat"])
def test_receiver_survives_release_removal_and_preserves_state(tmp_path, kind):
    release, package, digest = _fixture(tmp_path, kind)
    state = tmp_path / bundle.STATE[kind]
    before = state / "sentinel"
    before.write_bytes(b"unchanged")
    # A source file outside the receiver's allowlist must never enter the package.
    (release / "agent/unused.py").write_text("raise RuntimeError()")
    meta = bundle.prepare_bundle(kind, SHA, digest, home=tmp_path)
    assert meta["kind"] == kind and meta["sha"] == SHA and meta["source_digest"] == digest
    assert (package / bundle.STATE[kind]).readlink() == state
    assert not (package / "agent/unused.py").exists()
    if kind == "feishu":
        assert (package / "agent/feishu/order_events.py").is_file()
        assert not (package / "agent/feishu/order_channel.py").exists()
    assert not (package / "agent/requirements.lock").exists()
    unit = (package / f"boyi-{kind}-gateway.service").read_text()
    assert f"WorkingDirectory={package}/agent\n" in unit
    assert f"Environment=PYTHONPATH={package}:{package}/agent\n" in unit
    assert f"ReadWritePaths={state}\n" in unit
    assert "/releases/" not in unit
    ino = package.stat().st_ino
    release.rename(tmp_path / "detached")
    assert bundle.verify_bundle(package, home=tmp_path, expected=digest) == meta
    assert bundle.prepare_bundle(kind, SHA, digest, home=tmp_path) == meta
    assert package.stat().st_ino == ino
    assert list(state.iterdir()) == [before] and before.read_bytes() == b"unchanged"
    assert not list(package.rglob("__pycache__"))


def test_pre_order_cards_feishu_release_retains_its_original_allowlist():
    files = {path: b"" for path in (*bundle.COMMON, *bundle.MEMBERS["feishu"])}
    files["agent/feishu/gateway.py"] = b"from feishu import bot"
    assert bundle._members("feishu", files.__getitem__) == files


@pytest.mark.parametrize("member", ["agent/feishu/gateway.py", "agent/feishu/order_events.py", *bundle.LOCKS])
def test_source_drift_blocked_before_import(tmp_path, member, monkeypatch):
    release, package, digest = _fixture(tmp_path, "feishu")
    (release / member).write_bytes(b"different")
    monkeypatch.setattr(bundle, "_probe", lambda *args: pytest.fail("untrusted import"))
    with pytest.raises(ValueError, match="gateway_digest_mismatch"):
        bundle.prepare_bundle("feishu", SHA, digest, home=tmp_path)
    assert not package.exists()


@pytest.mark.parametrize("failure", ["source_link", "target_link", "source_venv", "marker", "import"])
def test_unsafe_or_failed_preparation_never_overwrites_existing_data(tmp_path, failure, monkeypatch):
    release, package, digest = _fixture(tmp_path, "feishu")
    if failure == "source_link":
        gateway = release / "agent/feishu/gateway.py"
        real = tmp_path / "other.py"
        gateway.rename(real)
        gateway.symlink_to(real)
    if failure == "target_link":
        package.parent.mkdir(mode=0o700, parents=True)
        package.symlink_to(release, target_is_directory=True)
    if failure == "source_venv":
        (release / "release.json").write_text('{"venv":"/untrusted"}')
    if failure == "marker":
        next((tmp_path / ".boyi-venvs").glob("*/.boyi-requirements.sha256")).write_text("0" * 64)
    if failure == "import":
        def failed_probe(*args):
            raise ValueError("offline_import_failed")
        monkeypatch.setattr(bundle, "_probe", failed_probe)
    with pytest.raises(ValueError):
        bundle.prepare_bundle("feishu", SHA, digest, home=tmp_path)
    assert (release / "agent/feishu/gateway.py").is_file()
    assert not list(package.parent.glob(".prepare-*"))
    assert not package.exists() or package.is_symlink()


@pytest.mark.parametrize("tamper", ["unit", "source", "state_link", "extra", "metadata"])
def test_unexpected_package_drift_blocks_cleanup(tmp_path, tamper, monkeypatch):
    _, package, digest = _fixture(tmp_path, "feishu")
    monkeypatch.setattr(bundle, "_probe", lambda *args: None)
    bundle.prepare_bundle("feishu", SHA, digest, home=tmp_path)
    if tamper == "state_link":
        link = package / bundle.STATE["feishu"]
        link.unlink()
        link.symlink_to(tmp_path)
    else:
        name = {"unit": "boyi-feishu-gateway.service", "source": "agent/feishu/bot.py",
                "extra": "agent/local.py", "metadata": "gateway.json"}[tamper]
        (package / name).write_bytes(b"{}")
    with pytest.raises(ValueError):
        bundle.verify_bundle(package, home=tmp_path)


def test_exclusive_release_lock_and_exact_identity(tmp_path):
    _, package, digest = _fixture(tmp_path, "wechat")
    with (tmp_path / ".boyi-deploy/release.lock").open("rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with pytest.raises(BlockingIOError):
            bundle.prepare_bundle("wechat", SHA, digest, home=tmp_path)
    with pytest.raises(ValueError, match="invalid_gateway_identity"):
        bundle.prepare_bundle("wechat", "../" + SHA, digest, home=tmp_path)
    with pytest.raises(ValueError, match="invalid_gateway_identity"):
        bundle.prepare_bundle("../wechat", SHA, digest, home=tmp_path)
    assert not package.exists()



def test_historical_group_write_only_for_exclusive_home_and_private_group(tmp_path, monkeypatch):
    from types import SimpleNamespace

    uid, gid = bundle.os.geteuid(), bundle.os.getegid()
    user = SimpleNamespace(pw_name="testowner", pw_uid=uid, pw_gid=gid)
    group = SimpleNamespace(gr_name=user.pw_name, gr_gid=gid, gr_mem=[])
    monkeypatch.setattr(bundle.runtime.pwd, "getpwuid", lambda _: user)
    monkeypatch.setattr(bundle.runtime.grp, "getgrgid", lambda _: group)
    monkeypatch.setattr(bundle.runtime.pwd, "getpwall", lambda: [user])
    monkeypatch.setattr(bundle.runtime.grp, "getgrall", lambda: [group])
    tmp_path.chmod(0o700)
    f = tmp_path / "lock"
    f.touch()
    f.chmod(0o664)
    assert bundle.owner_mode(f.stat(), home=tmp_path)
    assert not bundle.owner_mode(f.stat(), home=tmp_path, private=True)
    group.gr_mem.append("untrusted")
    assert not bundle.owner_mode(f.stat(), home=tmp_path)
    group.gr_mem.clear()
    tmp_path.chmod(0o750)
    assert not bundle.owner_mode(f.stat(), home=tmp_path)
    tmp_path.chmod(0o700)
    f.chmod(0o666)
    assert not bundle.owner_mode(f.stat(), home=tmp_path)
    f.chmod(0o664)
    monkeypatch.setattr(bundle.runtime.pwd, "getpwall", lambda: [user, SimpleNamespace(pw_uid=uid + 1, pw_gid=gid)])
    assert not bundle.owner_mode(f.stat(), home=tmp_path)


def test_digest_reads_only_pinned_git_objects_and_both_locks(monkeypatch):
    from types import SimpleNamespace

    calls = []

    def git(args, **kwargs):
        assert args[:3] == ["git", "--no-replace-objects", "cat-file"]
        assert kwargs["check"] and kwargs["timeout"] > 0
        if args[3] == "-t":
            assert args[4:] == [SHA]
            return SimpleNamespace(stdout=b"commit\n")
        assert args[3] == "blob" and args[4].startswith(SHA + ":")
        name = args[4].split(":", 1)[1]
        calls.append(name)
        return SimpleNamespace(stdout=name.encode())

    monkeypatch.setattr(bundle.subprocess, "run", git)
    files = {p: p.encode() for p in (*bundle.COMMON, *bundle.MEMBERS["feishu"])}
    locks = {p: hashlib.sha256(p.encode()).hexdigest() for p in bundle.LOCKS}
    assert bundle.source_digest("feishu", SHA) == bundle._source("feishu", SHA, files, locks)["source_digest"]
    assert set(calls) == set(files) | set(locks)
    with pytest.raises(ValueError, match="invalid_gateway_identity"):
        bundle.source_digest("feishu", "HEAD")


@pytest.mark.parametrize("kind", ["feishu", "wechat"])
def test_verified_unit_survives_template_change_or_removal(tmp_path, monkeypatch, kind):
    _, package, digest = _fixture(tmp_path, kind)
    monkeypatch.setattr(bundle, "_probe", lambda *args: None)
    meta = bundle.prepare_bundle(kind, SHA, digest, home=tmp_path)
    original = package / f"boyi-{kind}-gateway.service"
    installed = original.read_bytes()
    future = tmp_path / f"{kind}-gateway.service.example"
    future.write_bytes(b"# Future installation comment\n" + (bundle.TEMPLATES / future.name).read_bytes())
    monkeypatch.setattr(bundle, "TEMPLATES", tmp_path)
    assert bundle.render_unit(kind, SHA, Path(meta["venv"]), home=tmp_path).encode() != installed
    assert bundle.verify_bundle(package, home=tmp_path, expected=digest) == meta
    future.unlink()
    assert bundle.prepare_bundle(kind, SHA, digest, home=tmp_path) == meta
    assert original.read_bytes() == installed
    original.write_bytes(b"# Changed inside the bundle\n" + installed)
    with pytest.raises(ValueError, match="gateway_unit_mismatch"):
        bundle.verify_bundle(package, home=tmp_path)


@pytest.mark.parametrize("extra", [
    "ReadWritePaths=/tmp",
    "WorkingDirectory=/tmp",
    "Environment=PYTHONPATH=/tmp",
    "EnvironmentFile=/tmp/other",
    "ExecStartPre=/bin/true",
    "[Service]\nUser=root",
    "ProtectSystem=false",
])
def test_rehashed_unit_cannot_add_overrides_or_paths(tmp_path, monkeypatch, extra):
    _, package, digest = _fixture(tmp_path, "wechat")
    monkeypatch.setattr(bundle, "_probe", lambda *args: None)
    meta = bundle.prepare_bundle("wechat", SHA, digest, home=tmp_path)
    unit = package / "boyi-wechat-gateway.service"
    unit.write_text(unit.read_text().replace("[Install]", extra + "\n[Install]"))
    meta["unit_sha256"] = hashlib.sha256(unit.read_bytes()).hexdigest()
    (package / "gateway.json").write_text(json.dumps(meta))
    with pytest.raises(ValueError, match="invalid_gateway_template"):
        bundle.verify_bundle(package, home=tmp_path, expected=digest)


@pytest.mark.parametrize("kind", ["feishu", "wechat"])
def test_offline_import_cannot_substitute_for_sqlite_proof(tmp_path, monkeypatch, kind):
    _, package, digest = _fixture(tmp_path, kind)
    next((tmp_path / ".boyi-venvs").glob("*/pyvenv.cfg")).unlink()
    # The application import is a separate gate. It cannot bless an unproven runtime.
    monkeypatch.setattr(bundle, "_probe", lambda *args: None)
    with pytest.raises(ValueError, match="sqlite"):
        bundle.prepare_bundle(kind, SHA, digest, home=tmp_path)
    assert not package.exists()


@pytest.mark.parametrize("kind", ["feishu", "wechat"])
def test_standalone_isolated_receiver_probes_sqlite_without_its_release(tmp_path, monkeypatch, kind):
    release, package, digest = _fixture(tmp_path, kind)
    meta = bundle.prepare_bundle(kind, SHA, digest, home=tmp_path)
    release.rename(tmp_path / "retired")
    unit = package / f"boyi-{kind}-gateway.service"
    saved = (unit.read_bytes(), (package / "gateway.json").read_bytes())
    standalone = """
import runpy, sys
from pathlib import Path
tool = runpy.run_path(sys.argv[1])
home, directory = map(Path, sys.argv[2:4])
meta = tool['verify_bundle'](directory, home=home, expected=sys.argv[4])
tool['_offline_probe'](directory, meta, home=home)
"""
    result = subprocess.run([sys.executable, "-I", "-B", "-c", standalone, Path(bundle.__file__),
                             tmp_path, package, digest], capture_output=True, timeout=40)
    assert result.returncode == 0, result.stderr
    marker = Path(meta["venv"]) / "pyvenv.cfg"
    marker.unlink()
    # The reference census and metadata-only verification must never start code.
    with monkeypatch.context() as m:
        m.setattr(bundle.subprocess, "run", lambda *a, **k: pytest.fail("executed an unpinned receiver"))
        assert bundle.verify_bundle(package, home=tmp_path) == meta
    with pytest.raises(ValueError, match="sqlite"):
        bundle.prepare_bundle(kind, SHA, digest, home=tmp_path)
    assert (unit.read_bytes(), (package / "gateway.json").read_bytes()) == saved


@pytest.mark.parametrize("kind", ["feishu", "wechat"])
@pytest.mark.parametrize("change", ["origin", "version"])
def test_receiver_import_must_use_the_sqlite_runtime_verified_in_isolation(tmp_path, kind, change):
    _, package, digest = _fixture(tmp_path, kind)
    site = next((tmp_path / ".boyi-venvs").glob("*/lib/python3.10/site-packages"))
    statement = ("import _sqlite3; _sqlite3.__spec__.origin = 'different'"
                 if change == "origin" else "import sqlite3; sqlite3.sqlite_version = '0.0.0'")
    (site / "drill.pth").write_text(statement + "\n")
    with pytest.raises(ValueError, match="gateway_import_failed"):
        bundle.prepare_bundle(kind, SHA, digest, home=tmp_path)
    assert not package.exists()


@pytest.mark.parametrize("pinned", [False, True])
def test_verify_reports_which_probes_ran_without_paths(tmp_path, monkeypatch, capsys, pinned):
    kind = "wechat"
    _, package, digest = _fixture(tmp_path, kind)
    meta = bundle.prepare_bundle(kind, SHA, digest, home=tmp_path)
    reader = bundle.verify_bundle
    monkeypatch.setattr(bundle, "HOME", tmp_path)
    monkeypatch.setattr(bundle, "verify_bundle", lambda path, **kw: reader(path, home=tmp_path, **kw))
    command = ["gateway_bundle.py", "verify", "--kind", kind, "--sha", SHA]
    if pinned:
        command.extend(["--source-digest", digest])
    else:
        monkeypatch.setattr(bundle.subprocess, "run", lambda *a, **k: pytest.fail("unexpected process"))
    monkeypatch.setattr(sys, "argv", command)
    bundle.main()
    output = capsys.readouterr().out
    summary = json.loads(output)
    assert summary["sqlite_checked"] is pinned and summary["import_checked"] is pinned
    assert summary["services_changed"] == 0 and summary["venv"] == Path(meta["venv"]).name
    assert str(tmp_path) not in output and package.exists()


def test_gateway_import_guard_prevents_opening_a_database(tmp_path):
    def fixture_source(path):
        content = (REPO / path).read_bytes()
        if path == "agent/agent/runtime_config.py":
            content += b"\nimport sqlite3\nsqlite3.connect(':memory:').close()\n"
        return content

    _, package, digest = _fixture(tmp_path, "wechat", read=fixture_source)
    with pytest.raises(ValueError, match="gateway_import_failed"):
        bundle.prepare_bundle("wechat", SHA, digest, home=tmp_path)
    assert not package.exists()


def _v2_fixture(tmp_path, kind, sha=SHA):
    from tests.test_slot_runtime_builds import _artifacts, _ready
    from tests.test_slot_sqlite_runtime import PYTHONS

    def read(path):
        if path in bundle.LOCKS:
            return f"{path.split('/')[0]}==1\n".encode()
        return (REPO / path).read_bytes()

    release, package, digest = _fixture(tmp_path, kind, sha=sha, read=read)
    metadata = json.loads((release / "release.json").read_bytes())
    legacy = Path(metadata["venv"])
    prepared = _artifacts(tmp_path, release, PYTHONS[0])
    venv, binding = _ready(tmp_path, release, prepared, PYTHONS[0])
    old_pth, = legacy.glob("lib/python3.10/site-packages/*.pth")
    (venv / old_pth.relative_to(legacy)).write_bytes(old_pth.read_bytes())
    (release / "release.json").write_text(json.dumps(metadata | binding))
    return release, package, digest, legacy, venv, binding


@pytest.mark.parametrize("kind", ["feishu", "wechat"])
def test_v2_gateway_keeps_its_exact_generation_after_source_retirement(tmp_path, kind):
    release, package, digest, legacy, venv, binding = _v2_fixture(tmp_path, kind)
    meta = bundle.prepare_bundle(kind, SHA, digest, home=tmp_path)
    assert meta["runtime"] == binding["runtime"] and meta["source_digest"] == digest
    unit = package / f"boyi-{kind}-gateway.service"
    before = (unit.read_bytes(), (package / "gateway.json").read_bytes())
    assert f"ExecStart={venv}/bin/python".encode() in before[0]
    release.rename(tmp_path / "retired")
    assert bundle.verify_bundle(package, home=tmp_path) == meta
    assert bundle.prepare_bundle(kind, SHA, digest, home=tmp_path) == meta
    (venv / ".boyi-runtime.json").unlink()
    with pytest.raises((OSError, ValueError)):
        bundle.verify_bundle(package, home=tmp_path)
    assert (unit.read_bytes(), (package / "gateway.json").read_bytes()) == before
    assert (legacy / ".boyi-requirements.sha256").exists()


def test_legacy_receiver_reuse_also_requires_healthy_packages(tmp_path, monkeypatch):
    _, package, expected = _fixture(tmp_path, "wechat")
    meta = bundle.prepare_bundle("wechat", SHA, expected, home=tmp_path)
    before = (package / "gateway.json").read_bytes()
    run = bundle.subprocess.run
    def fail_check(command, **kw):
        if list(command[-2:]) == ["pip", "check"]:
            assert str(command[0]) == meta["venv"] + "/bin/python" and "-IB" in command
            return subprocess.CompletedProcess(command, 1)
        return run(command, **kw)
    monkeypatch.setattr(bundle.subprocess, "run", fail_check)
    monkeypatch.setattr(bundle, "_probe", lambda *a: pytest.fail("import before dependency check"))
    with pytest.raises(ValueError, match="gateway_packages_unverified"):
        bundle.prepare_bundle("wechat", SHA, expected, home=tmp_path)
    assert before == (package / "gateway.json").read_bytes()
