"""Local-only runtime proofs against real Python builds and adversarial probe evidence."""
from __future__ import annotations

from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from deploy.slots import cli, host, provision, receipt_runtime, runtime_identity as bundle, sqlite_runtime as sqlite
from shared.release_slot import ReleaseBlocked


PYTHONS = tuple(dict.fromkeys(p.resolve() for p in (
    Path(sys.base_prefix) / "bin/python3.10", Path("/usr/bin/python3.10"), Path("/usr/local/bin/python3.10")
) if p.is_file()))


def _locks(home, trees):
    for tree, name in zip(trees, bundle.LOCKS, strict=True):
        path = tree / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"{path.parent.name}==1\n")
        path.chmod(0o600)
    return bundle.lock_digests(*trees, home=home)


def _venv(home, locks, python, *, ready=True, name=None):
    key = hashlib.sha256("".join(f"{n.split('/')[0]}={locks[n]}\n" for n in bundle.LOCKS).encode()).hexdigest()
    root = home / ".boyi-venvs" / (name or f"runtime-deps-{key}")
    (root / "bin").mkdir(parents=True)
    root.chmod(0o700)
    (root / "bin/python").symlink_to(python)
    (root / "pyvenv.cfg").write_text(f"home = {python.parent}\ninclude-system-site-packages = false\n")
    (root / "pyvenv.cfg").chmod(0o600)
    site = root / "lib/python3.10/site-packages"
    site.mkdir(parents=True)
    site.chmod(0o700)
    if ready:
        (root / ".boyi-requirements.sha256").write_text(key + "\n")
        (root / ".boyi-requirements.sha256").chmod(0o600)
    return root, site


def _snapshot(root):
    return {p: (p.lstat().st_ino, p.lstat().st_size, p.lstat().st_mtime_ns) for p in (root, *root.rglob("*"))}


@pytest.mark.parametrize("python", PYTHONS, ids=str)
def test_real_candidate_reports_own_build_source_and_transactions_without_writes(tmp_path, python, monkeypatch):
    locks = _locks(tmp_path, (tmp_path, tmp_path))
    root, site = _venv(tmp_path, locks, python)
    expected = subprocess.check_output([
        python, "-I", "-B", "-S", "-c",
        "import sys, sqlite3, _sqlite3, sysconfig, json; print(json.dumps([sys.version, "
        "sqlite3.sqlite_version, _sqlite3.__spec__.origin, sysconfig.get_config_var('SOABI')]))",
    ], timeout=10)
    version, library, origin, soabi = json.loads(expected)
    for name in ("first.pth", "sitecustomize.py"):
        (site / name).write_text("import os; os._exit(72)\n")
    monkeypatch.setenv("PYTHONPATH", str(site))
    monkeypatch.setenv("PYTHONHOME", str(tmp_path / "untrusted"))
    before = _snapshot(tmp_path)
    first = bundle.check_sqlite(root, locks, home=tmp_path)
    assert first == bundle.check_sqlite(root, locks, home=tmp_path)
    assert first.locks == tuple(sorted(locks.items()))
    assert first.build.implementation == "cpython" and first.build.version == version
    assert first.build.platform.startswith("linux") and first.build.machine == os.uname().machine
    assert first.build.soabi == soabi and first.build.suffix == f".{soabi}.so"
    assert first.build.executable_sha256 == hashlib.sha256(python.read_bytes()).hexdigest()
    assert first.sqlite_version == library and first.site == site
    assert first.site_kind == "venv_platlib" and first.artifact_rule is None
    if origin == "built-in":
        assert first.source == "builtin" and first.origin is None
    else:
        assert first.source == "base" and first.origin == Path(origin)
    assert _snapshot(tmp_path) == before


@pytest.mark.parametrize("change", [
    "unsafe_site", "bad_digest", "symlink", "hardlink", "copied_unknown", "marker", "system_site", "missing_cfg",
])
def test_untrusted_files_block_even_when_base_has_sqlite(tmp_path, change):
    locks = _locks(tmp_path, (tmp_path, tmp_path))
    root, site = _venv(tmp_path, locks, PYTHONS[0])
    known = bundle.check_sqlite(root, locks, home=tmp_path)
    if change == "unsafe_site":
        site.rename(tmp_path / "elsewhere")
        site.symlink_to(tmp_path / "elsewhere")
    elif change == "bad_digest":
        known.target.write_bytes(b"unreviewed")
    elif change in {"symlink", "hardlink"}:
        other = tmp_path / "other"
        other.write_bytes(b"alternate")
        if change == "symlink":
            known.target.symlink_to(other)
        else:
            os.link(other, known.target)
    elif change == "copied_unknown":
        program = root / "bin/python"
        program.unlink()
        program.write_text("#!/bin/sh\nexit 0\n")
        program.chmod(0o700)
    elif change == "marker":
        (root / ".boyi-requirements.sha256").unlink()
    elif change == "system_site":
        (root / "pyvenv.cfg").write_text("include-system-site-packages = true\n")
    else:
        (root / "pyvenv.cfg").unlink()
    before = _snapshot(tmp_path)
    with pytest.raises(ValueError, match="sqlite_"):
        bundle.check_sqlite(root, locks, home=tmp_path)
    assert _snapshot(tmp_path) == before


@pytest.mark.parametrize("change", [
    "failure", "timeout", "truncated", "extra", "42_without_evidence", "success_missing",
    "unknown_origin", "bad_prefix", "site_escape", "wrong_abi", "bad_wrapper", "different_query_origin",
    "query_42", "invalid_library", "untrusted_interpreter", "wrong_arch",
])
def test_invalid_candidate_evidence_cannot_become_a_missing_module(tmp_path, change, monkeypatch):
    locks = _locks(tmp_path, (tmp_path, tmp_path))
    root, _ = _venv(tmp_path, locks, PYTHONS[0], ready=False)
    identity = f"{root.stat().st_dev}:{root.stat().st_ino}"
    _, layout = sqlite._run(root, "layout")
    calls = []

    def run(args, **kwargs):
        calls.append(args[5])
        assert args[0] == root / "bin/python" and args[1:4] == ["-I", "-B", "-S"]
        assert kwargs["stdin"] == subprocess.DEVNULL and kwargs["stderr"] == subprocess.DEVNULL
        assert kwargs["cwd"] == "/" and set(kwargs["env"]) == {"PATH", "LANG"} and kwargs["timeout"] == 15
        if change == "timeout":
            raise subprocess.TimeoutExpired("fixture-private", 15)
        if change == "truncated":
            return subprocess.CompletedProcess(args, 42, stdout=b"{")
        code = 0
        fields = dict(layout)
        if args[5] == "query":
            fields = {"origin": layout["origin"], "sqlite_version": "3.40.1"}
            if change == "different_query_origin":
                fields["origin"] = "/untrusted/fixture-private"
            elif change == "query_42":
                code = 42
            elif change == "invalid_library":
                fields["sqlite_version"] = "unknown"
        elif change == "failure":
            code = 1
        elif change == "42_without_evidence":
            code = 42
        else:
            fields.update({
                "extra": {"unexpected": "fixture-private"}, "success_missing": {"origin": None},
                "unknown_origin": {"origin": "/untrusted/fixture-private"},
                "site_escape": {"site": str(tmp_path / "outside/site-packages")},
                "bad_prefix": {"base": str(tmp_path)}, "wrong_abi": {"soabi": "cpython-311-test"},
                "bad_wrapper": {"wrapper": str(tmp_path / "sqlite3.py")},
                "wrong_arch": {"machine": "other", "platform": "linux-other"},
                "untrusted_interpreter": {"executable": str(tmp_path / "python")},
            }.get(change, {}))
        return subprocess.CompletedProcess(args, code, stdout=json.dumps(fields).encode(), stderr=b"fixture-private")

    before = _snapshot(root)
    monkeypatch.setattr(sqlite.subprocess, "run", run)
    with pytest.raises(ValueError, match="sqlite_") as exc:
        bundle.check_sqlite(root, locks, home=tmp_path, new_identity=identity, allow_missing=True)
    assert "fixture-private" not in str(exc.value) and str(root) not in str(exc.value)
    assert calls == (["layout", "query"] if change in {
        "different_query_origin", "query_42", "invalid_library"
    } else ["layout"])
    assert before == _snapshot(root)


def test_real_external_extension_is_the_only_file_added_then_reuse_is_read_only(tmp_path, monkeypatch):
    """Mask the standard extension inside a disposable, networkless child namespace."""
    binaries = [(python, module) for python in PYTHONS
                for module in (python.parent.parent / "lib/python3.10/lib-dynload").glob("_sqlite3.*.so")]
    assert binaries, "the Linux deployment suite needs a CPython 3.10 lib-dynload fixture"
    python, module = binaries[0]
    home = tmp_path / "home"
    stage = home / "stage"
    old_locks = _locks(home, (home, home))
    _locks(home, (stage, stage))
    (stage / "agent/requirements.lock").write_text("agent==1\nextra==2\n")
    new_locks = bundle.lock_digests(stage, stage, home=home)
    old, old_site = _venv(home, old_locks, python)
    new, new_site = _venv(home, new_locks, python, ready=False)
    for name in ("agent", "console"):
        (home / name / ".venv").symlink_to(old)
    # A synthetic, deliberately distinct ELF fixture. The reviewed digest in
    # the source tree and both system installations remain untouched.
    artifact = module.read_bytes() + b"offline-sqlite-test-only"
    (old_site / module.name).write_bytes(artifact)
    (old_site / module.name).chmod(0o600)
    monkeypatch.setattr(sqlite, "LEGACY", replace(sqlite.LEGACY, sha256=hashlib.sha256(artifact).hexdigest()))
    overlay = tmp_path / "dynload"
    shutil.copytree(module.parent, overlay, ignore=shutil.ignore_patterns("_sqlite3*"))
    execute = subprocess.run
    script = Path(sqlite.__file__).resolve()

    def isolated(args, **kwargs):
        assert args[4] == script and args[0].parent.parent in {old, new}
        command = ["/usr/bin/bwrap", "--unshare-all", "--die-with-parent", "--new-session",
                   "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp"]
        for p in ("/usr", "/bin", "/lib", "/lib64", "/etc/ld.so.cache", home, script):
            if Path(p).exists():
                command.extend(("--ro-bind", p, p))
        command.extend(("--ro-bind", overlay, module.parent, "--", *args))
        return execute(command, **kwargs)

    monkeypatch.setattr(sqlite.subprocess, "run", isolated)
    census = Mock()
    monkeypatch.setattr(receipt_runtime, "require_unused_environment", census)
    identity = f"{new.stat().st_dev}:{new.stat().st_ino}"
    old_before = _snapshot(old)
    before = _snapshot(new)
    # Same-lock / prepare paths have no provisioning authority, even when new.
    with pytest.raises(ValueError, match="sqlite_missing"):
        bundle.check_sqlite(new, new_locks, home=home, new_identity=identity)
    assert before == _snapshot(new)
    facts = receipt_runtime.ensure_channel_sqlite(new, old, locks=new_locks, home=home, new_identity=identity)
    assert facts.source == "external" and facts.origin == new_site / module.name
    assert facts.sqlite_version and facts.origin.read_bytes() == artifact
    assert facts.artifact_rule == "receipt-v1-8ffd8c5e"
    assert set(_snapshot(new)) - set(before) == {facts.origin}
    assert facts.origin.stat().st_nlink == 1 and census.call_count == 2
    assert _snapshot(old) == old_before
    (new / ".boyi-requirements.sha256").write_text(new.name.removeprefix("runtime-deps-") + "\n")
    (new / ".boyi-requirements.sha256").chmod(0o600)
    ready = _snapshot(home)
    assert bundle.check_sqlite(new, new_locks, home=home) == facts
    assert _snapshot(home) == ready and census.call_count == 2

    # Even a fixture with the expected digest must actually load. A corrupt
    # dynamic library cannot signal absence or trigger another provisioning.
    corrupt = b"not-a-loadable-extension"
    facts.origin.write_bytes(corrupt)
    (old_site / module.name).write_bytes(corrupt)
    monkeypatch.setattr(sqlite, "LEGACY", replace(sqlite.LEGACY, sha256=hashlib.sha256(corrupt).hexdigest()))
    ready = _snapshot(home)
    with pytest.raises(ValueError, match="sqlite_probe_failed"):
        receipt_runtime.ensure_channel_sqlite(new, old, locks=new_locks, home=home)
    assert _snapshot(home) == ready and census.call_count == 2


@pytest.mark.parametrize("role", ["check", "rollback"])
@pytest.mark.parametrize("failure", ["none", "swapped_lock", "wrong_digest", "different_venv"])
def test_check_and_rollback_prove_the_exact_two_release_locks_before_migration(
    tmp_path, role, failure, monkeypatch, capsys,
):
    control = tmp_path / "control"
    control.mkdir(mode=0o700)
    releases = tmp_path / "releases"
    monkeypatch.setattr(host, "ROOT", control)
    monkeypatch.setattr(host, "HOME", tmp_path)
    monkeypatch.setattr(host, "RELEASES", releases)
    monkeypatch.setattr(cli, "HOME", tmp_path)
    slots = {key: SimpleNamespace(sha=ch * 40, slot="A", service=key)
             for key, ch in (("agent", "a"), ("console", "b"))}
    trees = tuple(releases / t.sha for t in slots.values())
    locks = _locks(tmp_path, trees)
    root, site = _venv(tmp_path, locks, PYTHONS[0])
    if failure == "swapped_lock":
        (trees[1] / "console/requirements.lock").write_text("changed==2\n")
    elif failure == "wrong_digest":
        (site / bundle.check_sqlite(root, locks, home=tmp_path).target.name).write_bytes(b"unreviewed")

    def verify(target):
        venv = root if failure != "different_venv" or target.service == "agent" else tmp_path / "other"
        return {"venv": str(venv), "shared": "c" * 64}

    monkeypatch.setattr(host, "verify_tree", verify)
    monkeypatch.setattr(cli, "slot_request", lambda _: dict(state="active", waiting=0, blockers={}, evidence={}))
    monkeypatch.setattr(cli, "memory_mib", lambda: 4096)
    verifier = Mock()
    monkeypatch.setattr(host, "verify_packages", verifier)
    platform = host.Host(None, None, None)
    platform._migration = Mock(return_value="migration_check=ok pending=0")
    platform.verify_live = Mock()
    platform.preflight = Mock()
    manager = SimpleNamespace(current=lambda: slots, platform=platform, journal=control / "handover.json", check=Mock())

    def gate():
        if role == "check":
            cli.check(manager, "shared")
        else:
            platform.prepare(slots, slots, ("agent", "console"))

    before = _snapshot(tmp_path)
    if failure == "none":
        gate()
        platform._migration.assert_called_once_with("--check")
        platform.preflight.assert_called_once()
        if role == "check":
            assert "role=current unchecked=candidate,rollback,gateways" in capsys.readouterr().out
            verifier.assert_not_called()
        else:
            verifier.assert_called_once_with(
                root, trees[0] / "agent/scripts/verify_locked_environment.py",
                [trees[0] / "agent/requirements.lock", trees[1] / "console/requirements.lock"], home=tmp_path,
            )
    else:
        with pytest.raises(ReleaseBlocked, match="sqlite_|incompatible_shared_runtime"):
            gate()
        platform._migration.assert_not_called()
        platform.preflight.assert_not_called()
        verifier.assert_not_called()
    assert before == _snapshot(tmp_path)


@pytest.mark.parametrize("failure", ["other_home", "duplicate_home", "shadow_cfg", "inherited", "missing_home"])
def test_untrusted_startup_configuration_is_rejected_before_launch(tmp_path, failure, monkeypatch):
    locks = _locks(tmp_path, (tmp_path, tmp_path))
    root, _ = _venv(tmp_path, locks, PYTHONS[0])
    cfg = root / "pyvenv.cfg"
    if failure == "shadow_cfg":
        (root / "bin/pyvenv.cfg").symlink_to(cfg)
    elif failure == "duplicate_home":
        cfg.write_text(cfg.read_text() + "home = /untrusted/bin\n")
    elif failure == "other_home":
        cfg.write_text("home = /untrusted/bin\ninclude-system-site-packages = false\n")
    elif failure == "inherited":
        cfg.write_text(cfg.read_text() + "include-system-site-packages = true\n")
    else:
        cfg.write_text("include-system-site-packages = false\n")
    monkeypatch.setattr(sqlite, "_run", lambda *a: pytest.fail("untrusted child started"))
    with pytest.raises(ValueError, match="sqlite_untrusted_interpreter"):
        bundle.check_sqlite(root, locks, home=tmp_path)


def test_private_copy_is_authenticated_against_the_base_before_start(tmp_path):
    locks = _locks(tmp_path, (tmp_path, tmp_path))
    root, _ = _venv(tmp_path, locks, PYTHONS[0])
    expected = bundle.check_sqlite(root, locks, home=tmp_path)
    program = root / "bin/python"
    program.unlink()
    shutil.copy2(PYTHONS[0], program)
    assert not program.samefile(PYTHONS[0])
    assert bundle.check_sqlite(root, locks, home=tmp_path) == expected


@pytest.mark.parametrize("change", ["added", "replaced", "changed", "dangling_link", "valid"])
def test_masked_artifact_requires_an_unchanged_target_and_valid_original_links(tmp_path, change, monkeypatch):
    locks = _locks(tmp_path, (tmp_path, tmp_path))
    root, _ = _venv(tmp_path, locks, PYTHONS[0])
    original = bundle.check_sqlite(root, locks, home=tmp_path)
    for name in ("agent", "console"):
        (tmp_path / name / ".venv").symlink_to(tmp_path / "missing" if change == "dangling_link" else root)
    data = b"masked-test-only"
    monkeypatch.setattr(sqlite, "LEGACY", replace(sqlite.LEGACY, sha256=hashlib.sha256(data).hexdigest()))
    if change != "added":
        original.target.write_bytes(data)
    probe = sqlite._run

    def run(*args):
        result = probe(*args)
        if args[1] == "query" and change not in {"dangling_link", "valid"}:
            if change == "replaced":
                original.target.rename(tmp_path / "previous")
            original.target.write_bytes(b"changed" if change == "changed" else data)
        return result

    monkeypatch.setattr(sqlite, "_run", run)
    if change == "valid":
        assert bundle.check_sqlite(root, locks, home=tmp_path) == replace(original, artifact_rule=sqlite.LEGACY.rule_id)
    else:
        reason = "sqlite_original_link_invalid" if change == "dangling_link" else "sqlite_environment_changed"
        with pytest.raises(ValueError, match=reason):
            bundle.check_sqlite(root, locks, home=tmp_path)
        assert original.target.read_bytes() == (b"changed" if change == "changed" else data)


@pytest.mark.parametrize("operation", ["prepare", "publish"])
def test_installed_candidate_is_rechecked_before_kit_or_migration(tmp_path, monkeypatch, operation):
    sha = "b" * 40
    releases = tmp_path / "releases"
    tree = releases / sha
    locks = _locks(tmp_path, (tree, tree))
    root, _ = _venv(tmp_path, locks, PYTHONS[0])
    evidence = bundle.check_sqlite(root, locks, home=tmp_path)
    control = tmp_path / "control"
    for module in (host, provision):
        monkeypatch.setattr(module, "ROOT", control)
        monkeypatch.setattr(module, "materialize", lambda *a: tree)
    monkeypatch.setattr(host, "HOME", tmp_path)
    monkeypatch.setattr(host, "RELEASES", releases)
    monkeypatch.setattr(host, "verify_tree", lambda target: {"venv": str(root), "shared": "same"})
    stage = tmp_path / "stage"
    stage.mkdir()
    platform = host.Host(stage, sha, root)
    platform.check_resources = Mock()
    platform._migration = Mock()
    platform.preflight = Mock()
    evidence.target.write_bytes(b"changed-after-staging")
    if operation == "publish":
        control.mkdir(mode=0o700)
        slots = {s: provision.SlotIdentity(s, "A", sha, "active", control, 1) for s in ("agent", "console")}
    before = _snapshot(root)
    with pytest.raises(ReleaseBlocked, match="sqlite_digest_mismatch"):
        if operation == "prepare":
            provision.prepare(platform)
        else:
            platform.prepare(slots, slots, ("agent", "console"))
    assert _snapshot(root) == before and not (stage / "_infrastructure").exists()
    platform._migration.assert_not_called()
    platform.preflight.assert_not_called()
