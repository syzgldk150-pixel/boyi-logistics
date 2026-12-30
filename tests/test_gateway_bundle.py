"""The staged receiver can be verified and imported without its old release or any live state."""
import fcntl
import hashlib
import json
import os
import shutil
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
    # Run only the reviewed management files, with no repository or former release on sys.path.
    kit = tmp_path / "tools/agent"
    tool = kit / "deploy/slots/gateway_bundle.py"
    for source in (Path(bundle.__file__), Path(bundle.runtime.__file__),
                   Path(bundle.__file__).with_name("sqlite_runtime.py"), bundle.VERIFIER):
        target = kit / source.relative_to(REPO / "agent")
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        shutil.copyfile(source, target)
    result = subprocess.run([sys.executable, "-I", "-B", "-c", standalone, tool,
                             tmp_path, package, digest], cwd="/", capture_output=True, timeout=40)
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
    monkeypatch.setattr(bundle, "HOME", tmp_path)
    command = ["gateway_bundle.py", "verify", "--kind", kind, "--sha", SHA]
    if pinned:
        command.extend(["--source-digest", digest])
    else:
        monkeypatch.setattr(bundle.subprocess, "run", lambda *a, **k: pytest.fail("unexpected process"))
    monkeypatch.setattr(sys, "argv", command)
    bundle.main()
    output = capsys.readouterr().out
    summary = json.loads(output)
    assert summary["locks_checked"] is pinned and summary["locks_archived"] is True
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
            return f"fixture_{path.split('/')[0]}==1\n".encode()
        return (REPO / path).read_bytes()

    release, package, digest = _fixture(tmp_path, kind, sha=sha, read=read)
    metadata = json.loads((release / "release.json").read_bytes())
    legacy = Path(metadata["venv"])
    prepared = _artifacts(tmp_path, release, PYTHONS[0])
    venv, binding = _ready(tmp_path, release, prepared, PYTHONS[0])
    old_pth, = legacy.glob("lib/python3.10/site-packages/*.pth")
    (venv / old_pth.relative_to(legacy)).write_bytes(old_pth.read_bytes())
    subprocess.run(
        [venv / "bin/python", "-IB", "-m", "pip", "install", "--no-index", "--no-deps", "--no-cache-dir",
         "--no-input", "--no-compile", "--only-binary=:all:", *sorted(prepared.folder.glob("*.whl"))],
        env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "PIP_CONFIG_FILE": os.devnull},
        cwd="/", check=True, capture_output=True, timeout=30,
    )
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


@pytest.mark.parametrize("kind", ["feishu", "wechat"])
@pytest.mark.parametrize("lock", bundle.LOCKS)
def test_missing_exact_pin_blocks_prepare_even_if_pip_and_import_would_pass(tmp_path, kind, lock):
    def read(path):
        data = (REPO / path).read_bytes()
        return data + b"\nlab-synthetic-dependency==1.0\n" if path == lock else data

    _, package, digest = _fixture(tmp_path, kind, read=read)
    with pytest.raises(ValueError, match="^gateway_packages_unverified$"):
        bundle.prepare_bundle(kind, SHA, digest, home=tmp_path)
    assert not package.exists()


@pytest.mark.parametrize("kind,service", [("feishu", "agent"), ("wechat", "console")])
@pytest.mark.parametrize("drift", ["version", "missing", "ambiguous"])
def test_retired_source_cannot_hide_an_unimported_distribution_change(tmp_path, monkeypatch, kind, service, drift):
    from tests.test_slot_sqlite_runtime import _snapshot

    release, package, digest, _, venv, _ = _v2_fixture(tmp_path, kind)
    meta = bundle.prepare_bundle(kind, SHA, digest, home=tmp_path)
    release.rename(tmp_path / "retired")
    site = venv / "lib/python3.10/site-packages"
    dist = site / f"fixture_{service}-1.dist-info"
    if drift == "missing":
        dist.rename(tmp_path / "missing")
    elif drift == "version":
        file = dist / "METADATA"
        file.write_bytes(file.read_bytes().replace(b"Version: 1\n", b"Version: 2\n"))
    else:
        duplicate = site / f"fixture_{service}-2.dist-info"
        duplicate.mkdir()
        (duplicate / "METADATA").write_text(f"Metadata-Version: 2.1\nName: Fixture.{service}\nVersion: 1\n")
    # These independent packages are not imported by the SDK and have no dependents.
    subprocess.run([venv / "bin/python", "-IB", "-m", "pip", "check"], check=True,
                   env={"PATH": "/usr/bin:/bin", "PIP_CONFIG_FILE": os.devnull}, cwd="/",
                   timeout=30, capture_output=True)
    before = _snapshot(tmp_path)
    monkeypatch.setattr(bundle, "_probe", lambda *a: pytest.fail("imported before exact pins were proved"))
    assert bundle.verify_bundle(package, home=tmp_path, expected=digest) == meta
    with pytest.raises(ValueError, match="^gateway_packages_unverified$"):
        bundle._offline_probe(package, meta, home=tmp_path)
    with pytest.raises(ValueError, match="^gateway_packages_unverified$"):
        bundle.prepare_bundle(kind, SHA, digest, home=tmp_path)
    assert before == _snapshot(tmp_path)


@pytest.mark.parametrize("bad", [
    b"not-pinned>=1\n", b"# empty\n", b"lark-oapi==1.5.3\nLark_Oapi==1.5.3\n", b"lark.oapi==0\n",
])
def test_bad_or_conflicting_locks_never_reach_import_or_archive(tmp_path, monkeypatch, bad):
    def read(path):
        if path in bundle.LOCKS:
            return b"\xef\xbb\xbfLark-Oapi==1.5.3\r\n" if path.startswith("agent/") else bad
        return (REPO / path).read_bytes()

    _, package, digest = _fixture(tmp_path, "feishu", read=read)
    monkeypatch.setattr(bundle, "_probe", lambda *a: pytest.fail("import before lock check"))
    with pytest.raises(ValueError, match="^gateway_packages_unverified$"):
        bundle.prepare_bundle("feishu", SHA, digest, home=tmp_path)
    assert not package.exists() and not (tmp_path / ".boyi-deploy/gateway-locks").exists()


@pytest.mark.parametrize("retired", [False, True])
def test_historical_package_recovers_only_reviewed_lock_bytes_without_rewriting_it(
    tmp_path, retired, monkeypatch, capsys,
):
    from tests.test_slot_sqlite_runtime import _snapshot

    kind = "feishu"
    files = dict(zip(bundle.LOCKS, (b"\xef\xbb\xbfLark-Oapi==1.5.3\r\n", b"# historic\nlark_oapi==1.5.3\n")))

    def read(path):
        return files[path] if path in files else (REPO / path).read_bytes()

    release, package, digest = _fixture(tmp_path, kind, read=read)
    meta = bundle.prepare_bundle(kind, SHA, digest, home=tmp_path)
    assert bundle.archived_locks(tmp_path, meta["locks"]) == files
    archive = bundle._lock_archive(tmp_path, meta["locks"])
    archive.rename(tmp_path / "removed-archive")
    frozen = _snapshot(package)
    # Historical v1 metadata has exactly the old keys and no path to a new sidecar.
    assert set(meta) == {"protocol", "kind", "sha", "locks", "files", "source_digest", "unit_sha256", "venv"}
    assert bundle.verify_bundle(package, home=tmp_path, expected=digest) == meta
    monkeypatch.setattr(bundle, "HOME", tmp_path)
    args = ["--kind", kind, "--sha", SHA, "--source-digest", digest]
    lock_root = None
    if retired:
        release.rename(tmp_path / "retired")
        with pytest.raises(ValueError, match="gateway_locks_unavailable"):
            bundle._offline_probe(package, meta, home=tmp_path)
        with pytest.raises(ValueError, match="gateway_locks_unavailable"):
            bundle.prepare_bundle(kind, SHA, digest, home=tmp_path)
        lock_root = tmp_path / "reviewed"
        lock_root.mkdir(mode=0o700)
        for path, data in files.items():
            (lock_root / path).parent.mkdir()
            (lock_root / path).write_bytes(data)
        console = lock_root / bundle.LOCKS[1]
        console.write_bytes(b"lark_oapi==1.5.3\n")  # Equivalent package list, different pinned bytes.
        with pytest.raises(ValueError, match="gateway_locks_unverified"):
            bundle.prepare_bundle(kind, SHA, digest, home=tmp_path, lock_root=lock_root)
        console.write_bytes(files[bundle.LOCKS[1]])
        # A recovery input can only supply the two files. Never execute code from it.
        tool = lock_root / "agent/scripts/verify_locked_environment.py"
        tool.parent.mkdir()
        tool.write_text("raise AssertionError()\n")
    else:
        before = _snapshot(tmp_path)
        monkeypatch.setattr(sys, "argv", ["gateway_bundle.py", "verify", *args])
        bundle.main()
        result = json.loads(capsys.readouterr().out)
        assert result["locks_checked"] is True and result["locks_archived"] is False
        assert before == _snapshot(tmp_path)
        with pytest.raises(ValueError, match="invalid_gateway_lock_source"):
            bundle.prepare_bundle(kind, SHA, digest, home=tmp_path, lock_root=tmp_path)
    assert not archive.exists()
    if lock_root:
        args.extend(["--lock-root", str(lock_root)])
    monkeypatch.setattr(sys, "argv", ["gateway_bundle.py", "prepare", *args])
    bundle.main()
    result = json.loads(capsys.readouterr().out)
    assert result["locks_checked"] is True and result["locks_archived"] is True
    assert bundle.archived_locks(tmp_path, meta["locks"]) == files
    if not retired:
        release.rename(tmp_path / "retired")
    else:
        lock_root.rename(tmp_path / "detached")
    before = _snapshot(tmp_path)
    bundle._offline_probe(package, meta, home=tmp_path)
    assert bundle.prepare_bundle(kind, SHA, digest, home=tmp_path) == meta
    assert before == _snapshot(tmp_path) and frozen == _snapshot(package)


@pytest.mark.parametrize("change", ["changed", "missing", "extra", "link", "hardlink", "permissions", "parent-link"])
def test_corrupt_archive_cannot_be_repaired_by_falling_back_to_live_release(tmp_path, monkeypatch, change):
    from tests.test_slot_sqlite_runtime import _snapshot

    _, package, digest = _fixture(tmp_path, "wechat")
    meta = bundle.prepare_bundle("wechat", SHA, digest, home=tmp_path)
    root = bundle._lock_archive(tmp_path, meta["locks"])
    file = root / "agent.lock"
    if change == "changed":
        file.write_bytes(b"other==1\n")
    elif change == "missing":
        file.unlink()
    elif change == "extra":
        (root / "extra").touch()
    elif change == "link":
        file.symlink_to(file.rename(tmp_path / "other"))
    elif change == "hardlink":
        (tmp_path / "other").hardlink_to(file)
    elif change == "permissions":
        file.chmod(0o644)
    else:
        root.parent.symlink_to(root.parent.rename(tmp_path / "other"))
    before = _snapshot(tmp_path)
    monkeypatch.setattr(bundle.subprocess, "run", lambda *a, **kw: pytest.fail("ran with bad lock evidence"))
    with pytest.raises(ValueError):
        bundle._offline_probe(package, meta, home=tmp_path)
    with pytest.raises(ValueError):
        bundle.prepare_bundle("wechat", SHA, digest, home=tmp_path)
    assert before == _snapshot(tmp_path)


@pytest.mark.parametrize("problem", ["absent", "symlink", "old-reader", "early-exit"])
def test_exact_check_requires_a_trusted_management_tool_and_explicit_success(tmp_path, monkeypatch, problem):
    _, package, digest = _fixture(tmp_path, "feishu")
    verifier = tmp_path / "management.py"
    if problem == "symlink":
        verifier.symlink_to(bundle.VERIFIER)
    elif problem == "old-reader":
        verifier.write_text("print('locked_environment=ok')\n")
    elif problem == "early-exit":
        verifier.write_text("raise SystemExit(0)\n")
    monkeypatch.setattr(bundle, "VERIFIER", verifier)
    monkeypatch.setattr(bundle, "_probe", lambda *a: pytest.fail("unverified import"))
    reason = "gateway_verifier_unavailable" if problem in ("absent", "symlink") else "gateway_packages_unverified"
    with pytest.raises(ValueError, match=reason):
        bundle.prepare_bundle("feishu", SHA, digest, home=tmp_path)
    assert not package.exists() and not (tmp_path / ".boyi-deploy/gateway-locks").exists()


def test_interruption_before_second_lock_never_publishes_partial_evidence_or_package(tmp_path, monkeypatch):
    from tests.test_slot_sqlite_runtime import _snapshot

    release, package, digest = _fixture(tmp_path, "wechat")
    before = _snapshot(release)
    write = bundle._write

    def interrupted(path, data):
        if path.name == "console.lock":
            assert (path.parent / "agent.lock").is_file()
            raise OSError("interrupted")
        write(path, data)

    with monkeypatch.context() as m:
        m.setattr(bundle, "_write", interrupted)
        with pytest.raises(OSError, match="interrupted"):
            bundle.prepare_bundle("wechat", SHA, digest, home=tmp_path)
    assert not list((tmp_path / ".boyi-deploy/gateway-locks").iterdir())
    assert not list(package.parent.iterdir()) and before == _snapshot(release)
    meta = bundle.prepare_bundle("wechat", SHA, digest, home=tmp_path)
    assert bundle.archived_locks(tmp_path, meta["locks"]) == {p: (release / p).read_bytes() for p in bundle.LOCKS}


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
