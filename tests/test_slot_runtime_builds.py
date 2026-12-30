"""Hermetic runtime-policy drills. No operator inputs, network or production digests."""
from __future__ import annotations

from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace
from unittest.mock import Mock
import zipfile

import pytest

from deploy.slots import host, runtime_identity as runtime
from shared.release_slot import ReleaseBlocked
from tests.test_slot_sqlite_runtime import PYTHONS, _locks, _snapshot, _venv


REPO = Path(__file__).resolve().parents[1]
SHA = "b" * 40


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _encoded(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":")).encode() + b"\n"


def _wheel(path, name):
    """A minimal, synthetic platform-independent wheel."""
    info = name + "-1.dist-info/"
    contents = {
        name + ".py": b"PROBE = True\n",
        info + "METADATA": f"Metadata-Version: 2.1\nName: {name}\nVersion: 1\n".encode(),
        info + "WHEEL": b"Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
    }
    contents[info + "RECORD"] = "".join(n + ",,\n" for n in (*contents, info + "RECORD")).encode()
    with zipfile.ZipFile(path, "w") as out:
        for entry, data in contents.items():
            out.writestr(entry, data)
    return _sha(path.read_bytes())


def _artifacts(home, stage, python, *, generation=1, reviewed_media=None):
    locks = runtime.lock_digests(stage, stage, home=home)
    sample = home / ("sample-" + os.urandom(4).hex())
    sample.mkdir(mode=0o700)
    root, _ = _venv(sample, locks, python)
    facts = runtime.check_sqlite(root, locks, home=sample)
    if reviewed_media is None:
        folder = sample / "artifacts"
        folder.mkdir(mode=0o700)
        wheels = {}
        for path in runtime.LOCKS:
            for text in (stage / path).read_text().splitlines():
                name = text.split("==")[0]
                wheel = name + "-1-py3-none-any.whl"
                wheels[wheel] = _wheel(folder / wheel, name)
    else:
        # Do not derive the approved wheel digests from the files under test.
        folder, wheels = reviewed_media
    manifest = dict(protocol=2, generation=generation, locks=locks, python=str(python), build=asdict(facts.build),
                    sqlite=dict(source=facts.source, version=facts.sqlite_version, rule=facts.artifact_rule,
                                module_sha256=_sha(facts.origin.read_bytes()) if facts.origin else None),
                    wheels=wheels)
    return _approve(home, stage, manifest, folder)


def _approve(home, stage, manifest, wheels):
    raw = _encoded(manifest)
    digest = _sha(raw)
    path = home / ".boyi-deploy/runtime-artifacts" / digest
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    shutil.copytree(wheels, path)
    (path / "manifest.json").write_bytes(raw)
    policy = stage / "agent/deploy/slots/runtime_policy.json"
    policy.parent.mkdir(parents=True, exist_ok=True)
    policy.write_bytes(_encoded(dict(protocol=2, manifest_sha256=digest)))
    return SimpleNamespace(manifest=manifest, digest=digest, folder=path)


def _base(home):
    locks = _locks(home, (home, home))
    old, _ = _venv(home, locks, PYTHONS[0])
    for service in ("agent", "console"):
        (home / service / ".venv").symlink_to(old)
    stage = home / ".boyi-deploy/release-test"
    stage.mkdir(mode=0o700, parents=True)
    _locks(home, (stage, stage))
    script = Path("agent/scripts/verify_locked_environment.py")
    (stage / script).parent.mkdir()
    shutil.copyfile(REPO / script, stage / script)
    return stage, old, locks


def _ready(home, stage, approved, python):
    name = "runtime-deps-v2-" + approved.digest + "-" + "a" * 32
    root, _ = _venv(home, approved.manifest["locks"], python, ready=False, name=name)
    info = root.stat()
    record = dict(protocol=2, name=name, manifest=approved.manifest, device=info.st_dev, inode=info.st_ino,
                  lock_digest=runtime.joint_digest(approved.manifest["locks"]))
    raw = _encoded(record)
    marker = root / ".boyi-runtime.json"
    marker.write_bytes(raw)
    marker.chmod(0o600)
    binding = dict(protocol=2, manifest_sha256=approved.digest, ready_sha256=_sha(raw))
    return root, dict(venv=str(root), runtime=binding)


@pytest.mark.parametrize("change", ["none", "marker", "link", "policy", "aliased", "swapped", "downgrade", "wrong_python"])
def test_one_immutable_binding_controls_both_reader_and_launcher(tmp_path, change):
    stage, old, locks = _base(tmp_path)
    approved = _artifacts(tmp_path, stage, PYTHONS[0])
    root, meta = _ready(tmp_path, stage, approved, PYTHONS[0])
    meta["shared"] = "e" * 64
    trees = dict.fromkeys(("agent", "console"), stage)
    data = dict.fromkeys(trees, meta)
    marker = root / ".boyi-runtime.json"
    if change == "marker":
        marker.unlink()
    if change == "link":
        os.link(marker, tmp_path / "second")
    if change == "policy":
        (stage / "agent/deploy/slots/runtime_policy.json").write_text('{"protocol":1}')
    if change == "aliased":
        name = root.name
        root.rename(tmp_path / "other")
        shutil.copytree(tmp_path / "other", root.parent / name, symlinks=True)
    if change == "swapped":
        meta["runtime"]["ready_sha256"] = "e" * 64
    if change == "downgrade":
        del meta["runtime"]
    if change == "wrong_python":
        (root / "bin/python").unlink()
        (root / "bin/python").symlink_to("/bin/false")
    before = _snapshot(tmp_path)
    if change == "none":
        assert runtime.check_release(tmp_path, trees, data) == root
        assert runtime.environment(tmp_path, locks) == old
        assert runtime.environment(tmp_path, locks, candidate=root) == root
    else:
        with pytest.raises((ValueError, OSError)):
            runtime.check_release(tmp_path, trees, data)
    assert before == _snapshot(tmp_path)


def _builder(home, monkeypatch):
    from deploy.slots import runtime_build as builder

    stage, old, locks = _base(home)
    controls = Mock(return_value=None)
    monkeypatch.setattr(builder, "verify_controllers", controls)
    monkeypatch.setattr(builder, "require_release_lock", Mock())
    monkeypatch.setattr(builder, "verify_management", Mock(return_value=old))

    def prepare(sha=SHA, scope="shared", operation="publish"):
        return builder.prepare_runtime(stage, sha=sha, scope=scope, operation=operation, home=home)

    return SimpleNamespace(prepare=prepare, stage=stage, old=old, locks=locks, module=builder, controls=controls)


def test_same_build_reused_different_build_coexists_and_old_environment_is_untouched(tmp_path, monkeypatch):
    job = _builder(tmp_path, monkeypatch)
    old = _snapshot(job.old)
    first = _artifacts(tmp_path, job.stage, PYTHONS[0])
    root = job.prepare()
    assert runtime.V2_NAME.fullmatch(root.name)[1] == first.digest
    assert not (root / runtime.LEGACY_MARKER).exists()
    assert (root / runtime.READY).is_file()
    assert runtime.check_sqlite(root, job.locks, home=tmp_path).build.executable_sha256 == first.manifest["build"]["executable_sha256"]
    before = _snapshot(root)
    assert job.prepare(sha="c" * 40) == root
    assert _snapshot(root) == before
    other = _artifacts(tmp_path, job.stage, PYTHONS[-1], generation=1 if len(PYTHONS) > 1 else 2)
    second = job.prepare(sha="d" * 40)
    assert first.digest != other.digest and second != root and second != job.old
    assert (second / "bin/python").resolve() == PYTHONS[-1]
    assert _snapshot(root) == before and _snapshot(job.old) == old
    for name in ("agent", "console"):
        assert (tmp_path / name / ".venv").readlink() == job.old
    assert job.controls.call_count == 3


@pytest.mark.parametrize("change", [
    "bad_wheel", "wheel_link", "missing_wheel", "bad_manifest", "wrong_base", "missing_pin", "bad_source",
    "untrusted_wheel", "different_locks", "old_controller", "manager", "same_sha", "policy_missing",
])
def test_unapproved_build_never_reaches_creation(tmp_path, monkeypatch, change):
    job = _builder(tmp_path, monkeypatch)
    package = _artifacts(tmp_path, job.stage, PYTHONS[0])
    wheel = next(package.folder.glob("*.whl"))
    if change == "bad_wheel":
        wheel.write_bytes(b"interrupted download")
    elif change == "wheel_link":
        os.link(wheel, tmp_path / "alias")
    elif change == "missing_wheel":
        wheel.unlink()
    elif change == "bad_manifest":
        (package.folder / "manifest.json").write_text("{}")
    elif change in ("wrong_base", "missing_pin", "bad_source", "untrusted_wheel"):
        if change == "wrong_base":
            package.manifest["build"]["executable_sha256"] = "1" * 64
        if change == "missing_pin":
            package.manifest["wheels"].pop(wheel.name)
        if change == "bad_source":
            package.manifest["python"] = "/bin/false"
        if change == "untrusted_wheel":
            package.manifest["wheels"]["../untrusted.whl"] = "2" * 64
        _approve(tmp_path, job.stage, package.manifest, package.folder)
    elif change == "different_locks":
        (job.stage / "agent/requirements.lock").write_text("different==1\n")
    elif change == "old_controller":
        job.controls.side_effect = ReleaseBlocked("runtime_upgrade_required")
    elif change == "manager":
        job.module.verify_management.side_effect = ReleaseBlocked("invalid_management_environment")
    elif change == "same_sha":
        tree = tmp_path / "releases" / SHA
        tree.mkdir(mode=0o700, parents=True)
        (tree / "release.json").write_text(json.dumps({"venv": str(job.old)}))
        (tree / "release.json").chmod(0o600)
    elif change == "policy_missing":
        (job.stage / runtime.POLICY).unlink()
    before = _snapshot(tmp_path)
    install = Mock(side_effect=AssertionError("install attempted"))
    monkeypatch.setattr(job.module, "install", install)
    with pytest.raises((ValueError, OSError, ReleaseBlocked)) as exc:
        job.prepare()
    expected = {
        "bad_wheel": "runtime_wheel_unverified", "wheel_link": "runtime_wheel_unverified",
        "missing_wheel": "runtime_wheel_unverified", "bad_manifest": "runtime_manifest_invalid",
        "wrong_base": "runtime_base_mismatch", "missing_pin": "runtime_wheel_unpinned",
        "bad_source": "sqlite_untrusted_interpreter", "untrusted_wheel": "runtime_manifest_invalid",
        "different_locks": "agent_dependencies_not_additive", "old_controller": "runtime_upgrade_required",
        "manager": "invalid_management_environment", "same_sha": "release_tree_conflict",
        "policy_missing": "runtime_policy_invalid",
    }
    assert str(exc.value) == expected[change]
    assert before == _snapshot(tmp_path)
    install.assert_not_called()


@pytest.mark.parametrize("failure", ["install", "verification", "late_failure"])
def test_failed_build_never_becomes_ready_or_reused_on_retry(tmp_path, monkeypatch, failure):
    job = _builder(tmp_path, monkeypatch)
    _artifacts(tmp_path, job.stage, PYTHONS[0])
    with monkeypatch.context() as patch:
        target = {"install": "install", "verification": "verify_packages", "late_failure": "seal"}[failure]
        patch.setattr(job.module, target, Mock(side_effect=ReleaseBlocked("simulated_interruption")))
        with pytest.raises(ReleaseBlocked, match="simulated_interruption"):
            job.prepare()
    residual, = (tmp_path / ".boyi-venvs").glob("runtime-deps-v2-*")
    assert not (residual / runtime.READY).exists()
    before = _snapshot(residual)
    retry = job.prepare()
    assert retry != residual and (retry / runtime.READY).is_file()
    assert _snapshot(residual) == before and not (residual / runtime.LEGACY_MARKER).exists()


def test_invalid_ready_environment_is_not_overwritten_or_rebound(tmp_path, monkeypatch):
    job = _builder(tmp_path, monkeypatch)
    package = _artifacts(tmp_path, job.stage, PYTHONS[0])
    ready, meta = _ready(tmp_path, job.stage, package, PYTHONS[0])
    tree = tmp_path / "releases" / SHA
    tree.mkdir(mode=0o700, parents=True)
    (tree / "release.json").write_text(json.dumps(meta))
    (tree / "release.json").chmod(0o600)
    (ready / runtime.READY).unlink()
    before = _snapshot(tmp_path)
    with pytest.raises((ValueError, OSError, ReleaseBlocked)):
        job.prepare()
    assert _snapshot(tmp_path) == before


def _readers(home, *trees):
    control = home / ".boyi-deploy/v3"
    control.mkdir(parents=True, mode=0o700, exist_ok=True)
    for target in [control] + [tree / "agent/deploy/slots" for tree in trees]:
        target.mkdir(parents=True, exist_ok=True)
        for name in (*runtime.BOOT_FILES, "host.py"):
            shutil.copyfile(REPO / "agent/deploy/slots" / name, target / name)
    return control


@pytest.mark.parametrize("changed", ["none", "installed", "active", "previous", "missing", "symlink", "obsolete", "fake_tag"])
def test_bridge_must_be_installed_and_readable_by_both_controllers(tmp_path, changed):
    stage, _, _ = _base(tmp_path)
    active, previous = (tmp_path / "releases" / (key * 40) for key in "ac")
    trees = [stage, active, previous]
    control = _readers(tmp_path, *trees)
    if changed == "installed":
        (control / "launch.py").write_text("# older launcher\n")
    elif changed == "active":
        (active / "agent/deploy/slots/host.py").write_text("# no reader capability\n")
    elif changed == "fake_tag":
        (previous / runtime.POLICY.parent / "host.py").write_text('"""\nRUNTIME_PROTOCOL = 2\n"""\n')
    elif changed == "obsolete":
        driver = previous / runtime.POLICY.parent / "host.py"
        driver.write_text(driver.read_text() + "\nRUNTIME_PROTOCOL = 1\n")
    elif changed == "previous":
        (previous / "agent/deploy/slots/runtime_identity.py").write_text("# previous\n")
    elif changed in ("missing", "symlink"):
        helper = control / "sqlite_runtime.py"
        helper.unlink()
        if changed == "symlink":
            helper.symlink_to(REPO / "agent/deploy/slots/sqlite_runtime.py")
    before = _snapshot(tmp_path)
    if changed == "none":
        runtime.require_readers(tmp_path, trees)
    else:
        with pytest.raises(ValueError, match="runtime_upgrade_required"):
            runtime.require_readers(tmp_path, trees)
    assert before == _snapshot(tmp_path)


def test_ready_executable_must_match_before_probing_or_running_packages(tmp_path, monkeypatch):
    from deploy.slots import sqlite_runtime

    stage, _, locks = _base(tmp_path)
    approved = _artifacts(tmp_path, stage, PYTHONS[0])
    manifest = approved.manifest
    manifest["build"]["executable_sha256"] = "0" * 64
    wrong = _approve(tmp_path, stage, manifest, approved.folder)
    candidate, _ = _ready(tmp_path, stage, wrong, PYTHONS[0])
    execute = Mock(side_effect=AssertionError("mismatched interpreter started"))
    monkeypatch.setattr(sqlite_runtime, "_run", execute)
    before = _snapshot(tmp_path)
    with pytest.raises(ValueError, match="runtime_build_mismatch"):
        runtime.check_sqlite(candidate, locks, home=tmp_path)
    assert not execute.called and _snapshot(tmp_path) == before


@pytest.mark.parametrize("invalid", ["previous_missing", "registry_drift", "incompatible_controller", "busy", "lost_journal"])
def test_controller_history_must_be_complete_before_build(tmp_path, monkeypatch, invalid):
    from deploy.slots import host, runtime_build
    from deploy.slots.coordinator import atomic_json

    stage, old, _ = _base(tmp_path)
    package = _artifacts(tmp_path, stage, PYTHONS[0])
    releases = tmp_path / "releases"
    current, previous = releases / SHA, releases / ("a" * 40)
    control = _readers(tmp_path, stage, current, previous)
    def pair(tree, epoch):
        return {s: dict(service=s, sha=tree.name, slot="A" if epoch == 1 else "B", epoch=epoch)
                for s in ("agent", "console")}
    active, rollback = pair(current, 2), pair(previous, 1)
    atomic_json(control / "current.json", active)
    if invalid != "previous_missing":
        atomic_json(control / "previous.json", rollback)
    if invalid == "incompatible_controller":
        (previous / runtime.POLICY.parent / "host.py").write_text("RUNTIME_PROTOCOL = 1\n")
    atomic_json(control / "handover.json", dict(phase="routing" if invalid == "busy" else "complete",
                                              scope="shared", epoch=2, old=rollback,
                                              new=rollback if invalid == "registry_drift" else active))
    if invalid == "lost_journal":
        (control / "handover.json").unlink()
    checker = Mock(python=old / "bin/python")
    monkeypatch.setattr(runtime_build, "Host", lambda *args: checker)
    monkeypatch.setattr(host, "RELEASES", releases)
    before = _snapshot(tmp_path)
    with pytest.raises((ValueError, ReleaseBlocked), match="runtime_upgrade_required|handover_unfinished|registry_changed"):
        runtime_build.verify_controllers(tmp_path, stage, "publish", "shared", package.digest, package.manifest["locks"])
    assert before == _snapshot(tmp_path)


def test_nonadditive_manifest_refused_before_install(tmp_path, monkeypatch):
    job = _builder(tmp_path, monkeypatch)
    (job.stage / "agent/requirements.lock").write_text("replacement==1\n")
    _artifacts(tmp_path, job.stage, PYTHONS[0])
    install = Mock(side_effect=AssertionError("non-additive wheel install"))
    monkeypatch.setattr(job.module, "install", install)
    before = _snapshot(tmp_path)
    with pytest.raises(ValueError, match="agent_dependencies_not_additive"):
        job.prepare()
    install.assert_not_called()
    assert _snapshot(tmp_path) == before


@pytest.mark.parametrize("invalid", ["unknown_rule", "wrong_module", "bad_abi", "version", "wrong_type"])
def test_invalid_approval_never_authorizes_writes(tmp_path, monkeypatch, invalid):
    job = _builder(tmp_path, monkeypatch)
    setup = _artifacts(tmp_path, job.stage, PYTHONS[0])
    sql, build = setup.manifest["sqlite"], setup.manifest["build"]
    if invalid == "unknown_rule":
        sql.update(source="external", rule="other", module_sha256="0" * 64)
    elif invalid == "wrong_module":
        sql.update(source="external", rule="receipt-v1-8ffd8c5e", module_sha256="0" * 64)
    elif invalid == "bad_abi":
        build["soabi"] = "cpython-311-x86_64-linux-gnu"
    elif invalid == "version":
        build["version"] = "3.11.0 unapproved"
    else:
        sql["version"] = True
    _approve(tmp_path, job.stage, setup.manifest, setup.folder)
    install = Mock(side_effect=AssertionError("unapproved manifest reached install"))
    monkeypatch.setattr(job.module, "install", install)
    before = _snapshot(tmp_path)
    with pytest.raises((ReleaseBlocked, ValueError), match="runtime_manifest_invalid|sqlite_abi_mismatch"):
        job.prepare()
    install.assert_not_called()
    assert before == _snapshot(tmp_path)


def test_legacy_marker_and_record_shapes_are_exact(tmp_path, monkeypatch):
    job = _builder(tmp_path, monkeypatch)
    policy = job.stage / runtime.POLICY
    policy.parent.mkdir(parents=True)
    policy.write_bytes(_encoded(dict(protocol=1)))
    marker = job.old / runtime.LEGACY_MARKER
    marker.write_bytes(marker.read_bytes() + b"\n")
    before = _snapshot(tmp_path)
    with pytest.raises(ValueError, match="invalid_gateway_environment"):
        runtime.environment(tmp_path, job.locks)
    assert _snapshot(tmp_path) == before
    tree = tmp_path / "releases" / SHA
    tree.mkdir(mode=0o700, parents=True)
    (tree / "release.json").write_text('{"runtime":"malformed"}')
    (tree / "release.json").chmod(0o600)
    with pytest.raises(ReleaseBlocked, match="release_tree_conflict"):
        job.prepare()


def test_recheck_readers_before_publishing_immutable_binding(tmp_path, monkeypatch):
    stage, old, _ = _base(tmp_path)
    prepared = _artifacts(tmp_path, stage, PYTHONS[0])
    selected, _ = _ready(tmp_path, stage, prepared, PYTHONS[0])
    current = tmp_path / "releases" / ("a" * 40)
    control = _readers(tmp_path, stage, current)
    (control / "launch.py").write_text("old controller\n")
    monkeypatch.setattr(host, "HOME", tmp_path)
    monkeypatch.setattr(host, "ROOT", control)
    monkeypatch.setattr(host, "RELEASES", current.parent)
    target = host.Host(stage, SHA, selected)
    target.python = old / "bin/python"
    target.select_runtime = target.verify_rollback_environment = Mock()
    store = Mock(side_effect=AssertionError("incompatible reader reached materialization"))
    monkeypatch.setattr(host, "materialize", store)
    before = {"agent": SimpleNamespace(sha=current.name)}
    after = {"agent": SimpleNamespace(sha=SHA)}
    snapshot = _snapshot(tmp_path)
    with pytest.raises(ReleaseBlocked, match="runtime_upgrade_required"):
        target.prepare(before, after, ("agent", "console"))
    assert not store.called and _snapshot(tmp_path) == snapshot


def test_explicit_rebuild_allocates_a_new_final_path_and_leaves_both_scripts_usable(tmp_path, monkeypatch):
    job = _builder(tmp_path, monkeypatch)
    approved = _artifacts(tmp_path, job.stage, PYTHONS[0])
    first = job.prepare()
    before = _snapshot(first)
    new = _approve(tmp_path, job.stage, approved.manifest | {"generation": 2}, approved.folder)
    second = job.prepare(sha="d" * 40)
    assert new.digest != approved.digest and first != second
    for root in first, second:
        result = subprocess.run([root / "bin/pip", "--version"], cwd="/", capture_output=True, timeout=15,
                                env={"PATH": "/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1",
                                     "PIP_CONFIG_FILE": os.devnull}, check=True)
        assert os.fsencode(root / "lib") in result.stdout
        runtime.check_sqlite(root, job.locks, home=tmp_path)
    assert _snapshot(first) == before


@pytest.mark.parametrize("python", PYTHONS, ids=str)
def test_v2_unapproved_sqlite_never_reaches_the_import_probe(tmp_path, monkeypatch, python):
    from deploy.slots import sqlite_runtime

    stage, _, locks = _base(tmp_path)
    setup = _artifacts(tmp_path, stage, python)
    setup.manifest["sqlite"].update(source="base", module_sha256="a" * 64)
    wrong = _approve(tmp_path, stage, setup.manifest, setup.folder)
    candidate, _ = _ready(tmp_path, stage, wrong, python)
    run = Mock(wraps=sqlite_runtime._run)
    monkeypatch.setattr(sqlite_runtime, "_run", run)
    before = _snapshot(tmp_path)
    with pytest.raises(ValueError, match="runtime_sqlite_mismatch"):
        runtime.check_sqlite(candidate, locks, home=tmp_path)
    assert [c.args[1] for c in run.call_args_list] == ["layout"]
    assert before == _snapshot(tmp_path)


def test_unusable_fresh_environment_never_runs_package_verifier_or_writes_marker(tmp_path, monkeypatch):
    job = _builder(tmp_path, monkeypatch)
    _artifacts(tmp_path, job.stage, PYTHONS[0])

    def broken(venv, *_):
        (venv / "bin").mkdir()
        (venv / "bin/python").symlink_to("/bin/false")
        (venv / "pyvenv.cfg").write_text("broken")

    monkeypatch.setattr(job.module, "install", broken)
    verifier = Mock(side_effect=AssertionError("untrusted interpreter ran verifier"))
    monkeypatch.setattr(job.module, "verify_packages", verifier)
    before = _snapshot(job.old)
    with pytest.raises(ValueError, match="sqlite_untrusted_interpreter"):
        job.prepare()
    assert not verifier.called and _snapshot(job.old) == before
    assert not list(job.old.parent.glob("*/.boyi-runtime.json"))


@pytest.mark.parametrize("residue", ["ready", "dangling", "v2_path"])
def test_maintenance_never_seals_v2_or_a_conflicting_record(tmp_path, residue):
    script = (REPO / "agent/deploy/remote_release.sh").read_text()
    definitions = script[script.index("verified_dependency_marker() {"):script.index("build_release_virtualenvs() {")]
    digest = "a" * 64
    venv = tmp_path / ("runtime-deps-" + ("v2-" + digest + "-" + "f" * 32 if residue == "v2_path" else digest))
    venv.mkdir(mode=0o700)
    if residue == "ready":
        (venv / runtime.READY).write_bytes(b"do not touch")
    elif residue == "dangling":
        (venv / runtime.READY).symlink_to(tmp_path / "not-present")
    before = _snapshot(venv)
    command = definitions + """
set -euo pipefail
VENV_ROOT="$1"
RELEASE_VENV="$2"
DEPENDENCY_HASH="$3"
RELEASE_LOCK_FILE="$1/release.lock"
exec 9>"$RELEASE_LOCK_FILE"
flock -n 9
NEW_VENV_ID="$(stat -c '%d:%i' -- "$RELEASE_VENV")"
finish_release_virtualenv
"""
    result = subprocess.run(["bash", "-c", command, "test", tmp_path, venv, digest], capture_output=True, timeout=5)
    assert result.returncode == 1
    assert _snapshot(venv) == before and not (venv / runtime.LEGACY_MARKER).exists()


@pytest.mark.parametrize(("error", "reason"), [
    (ReleaseBlocked("runtime_upgrade_required"), "runtime_upgrade_required"),
    (ReleaseBlocked("release_tree_conflict"), "release_tree_conflict"),
    (ValueError("agent_dependencies_not_additive"), "LOCK_NOT_ADDITIVE"),
    (ValueError("sqlite_digest_mismatch"), "SQLITE_DIGEST_MISMATCH"),
    (OSError("/private/path"), "runtime_unverified"),
    (AttributeError("sensitive details"), "runtime_unverified"),
])
def test_runtime_failure_reports_only_fixed_codes(monkeypatch, capsys, error, reason):
    from deploy.slots import runtime_build

    action = Mock(side_effect=error)
    monkeypatch.setattr(runtime_build, "prepare_runtime", action)
    assert runtime_build.main(["publish", SHA, "shared", "read-only"]) == 1
    action.assert_called_once()
    assert capsys.readouterr() == ("", f"slot_runtime=blocked reason={reason}\n")


@pytest.mark.parametrize(("fault", "reason"), [
    ("spelling", "LOCK_NOT_ADDITIVE"), ("active_changed", "runtime_changed"),
    ("stage_changed", "runtime_changed"), ("symlink", "runtime_unverified"),
    ("missing", "runtime_unverified"), ("duplicate", "runtime_unverified"),
    ("conflict", "runtime_lock_conflict"),
])
def test_current_diff_uses_only_verified_split_locks_and_preserves_original_gate(tmp_path, monkeypatch, capsys,
                                                                              fault, reason):
    from deploy.slots import runtime_build as builder
    from deploy.slots.coordinator import atomic_json

    stage, old, _ = _base(tmp_path)
    control = _readers(tmp_path, stage)
    (stage / runtime.POLICY).write_bytes(_encoded(dict(protocol=1)))
    prior = {name: dict(service=name, sha="a" * 40, slot="A", epoch=1) for name in ("agent", "console")}
    active = dict(prior, console=dict(prior["console"], sha="b" * 40, slot="B", epoch=2))
    atomic_json(control / "current.json", active)
    atomic_json(control / "previous.json", prior)
    atomic_json(control / "handover.json", dict(old=prior, new=active, scope="console", epoch=2, phase="complete"))
    trees = [tmp_path / "releases" / target["sha"] for target in active.values()]
    live = _locks(tmp_path, trees)  # Each tree contains only its own service's lock.
    current = trees[1] / "console/requirements.lock"
    proposed = stage / "agent/requirements.lock"
    proposed.write_text("# reformatted\nAgent==1\n")
    if fault == "active_changed":
        current.write_text("private-data==2\n")
    elif fault in ("missing", "symlink"):
        current.unlink()
        if fault == "symlink":
            current.symlink_to(tmp_path / "console/requirements.lock")
    elif fault == "duplicate":
        proposed.write_text("private.name==1\nprivate_Name==1\n")
    elif fault == "conflict":
        proposed.write_text("agent==1\nCONSOLE==2\n")

    def select_runtime(_slots):
        if fault == "stage_changed":
            proposed.write_text("private-data==2\n")
        return SimpleNamespace(locks=tuple(live.items()))

    checker = Mock(python=old / "bin/python", select_runtime=select_runtime)
    choose = Mock(side_effect=AssertionError("unverified input reached runtime selection"))
    monkeypatch.setattr(builder, "Host", lambda *_: checker)
    monkeypatch.setattr(builder, "_choose", choose)
    monkeypatch.setattr(builder, "require_release_lock", Mock())
    monkeypatch.setattr(builder, "verify_management", Mock(return_value=old))
    prepare = builder.prepare_runtime
    monkeypatch.setattr(builder, "prepare_runtime", lambda _, **kw: prepare(stage, home=tmp_path, **kw))
    before = _snapshot(old.parent)
    assert builder.main(["publish", "c" * 40, "shared", "additive"]) == 1
    output = capsys.readouterr()
    lines = output.err.splitlines()
    assert not output.out and lines.pop() == f"slot_runtime=blocked reason={reason}"
    if fault == "spelling":
        assert lines == [
            f"slot_dependency_diff=locked from=current to=candidate scope={name} "
            f"lock={status} added=0 removed=0 version_changed=0"
            for name, status in (("agent", "changed"), ("console", "same"), ("combined", "changed"))
        ]
    else:
        assert not lines
    assert not choose.called and _snapshot(old.parent) == before
