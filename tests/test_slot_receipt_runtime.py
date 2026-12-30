"""An installed slot may add Agent and Console dependencies without altering the independent site."""
from __future__ import annotations

from dataclasses import replace
import hashlib
from pathlib import Path
import shutil
import subprocess
import sys
import sysconfig

import pytest

from deploy.slots import receipt_runtime as runtime
from deploy.slots import release_references as refs
from deploy.slots import sqlite_runtime as sqlite
from shared.release_slot import ReleaseBlocked


ROOT = Path(__file__).resolve().parents[1]


def environment(home, tree):
    hashes = [hashlib.sha256((tree / name).read_bytes()).hexdigest() for name in runtime.LOCKS]
    key = hashlib.sha256(f"agent={hashes[0]}\nconsole={hashes[1]}\n".encode()).hexdigest()
    venv = home / ".boyi-venvs" / ("runtime-deps-" + key)
    (venv / "bin").mkdir(mode=0o700, parents=True)
    venv.chmod(0o700)
    marker = venv / ".boyi-requirements.sha256"
    marker.write_text(key + "\n")
    marker.chmod(0o600)
    python = venv / "bin/python"
    python.write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
    python.chmod(0o700)
    return venv


@pytest.fixture
def deployment(tmp_path):
    stage = tmp_path / "stage"
    for tree in (tmp_path, stage):
        for name, content in zip(runtime.LOCKS, ("one==1\ntwo==2\n", "web==1\n")):
            lock = tree / name
            lock.parent.mkdir(parents=True)
            lock.write_text(content)
            lock.chmod(0o600)
    (stage / "agent/requirements.lock").write_text("one==1\ntwo==2\nthree==3\n")
    original = environment(tmp_path, tmp_path)
    new = environment(tmp_path, stage)
    for name in ("agent", "console"):
        (tmp_path / name / ".venv").symlink_to(original, target_is_directory=True)
    verifier = stage / "agent/scripts/verify_locked_environment.py"
    verifier.parent.mkdir()
    verifier.write_text(
        "import sys\nfrom pathlib import Path\n"
        "assert sys.flags.isolated and sys.dont_write_bytecode\n"
        "assert sys.argv[1:] == ['/dev/stdin', '--python-version', '3.10']\n"
        "home = Path(__file__).parents[3]\n"
        "assert Path(sys.argv[1]).read_bytes() == b'one==1\\ntwo==2\\nweb==1\\n'\n"
        "for name in ('agent', 'console'):\n"
        "    assert not (home / name / 'broken').exists()\n"
        "    (home / name / 'verified').touch(exist_ok=False)\n"
        "print('locked_environment=ok python=3.10 lock=stdin')\n"
    )
    return stage, original, new


def test_strict_addition_verifies_both_original_locks_without_switching_links(tmp_path, deployment):
    stage, original, new = deployment
    runtime.verify_isolation(stage, new, home=tmp_path)
    for name in ("agent", "console"):
        assert (tmp_path / name / "verified").exists()
        assert (tmp_path / name / ".venv").readlink() == original


@pytest.mark.parametrize("change", [
    "one==1\n", "one==1\ntwo==3\nthree==3\n", "one==1\ntwo==2\n# comment\n",
    "one==1\ntwo==2\nONE==1\n", "one==1\ntwo==2\nthree>=3\n",
])
def test_rejects_non_additive_or_invalid_locks(tmp_path, deployment, change):
    stage, _, new = deployment
    (stage / "agent/requirements.lock").write_text(change)
    with pytest.raises(ValueError, match="not_additive|duplicate package|exact name"):
        runtime.verify_isolation(stage, new, home=tmp_path)


@pytest.mark.parametrize("change", [
    "original_marker", "candidate_marker", "candidate_alias", "wrong_candidate",
    "agent_link", "console_link", "missing_link", "agent_verification", "console_verification", "console_lock",
])
def test_rejects_unproven_runtime_or_link(tmp_path, deployment, change):
    stage, original, new = deployment
    if change.endswith("_marker"):
        venv = original if change == "original_marker" else new
        (venv / ".boyi-requirements.sha256").write_text("0" * 64)
    elif change == "candidate_alias":
        new.rename(tmp_path / "other")
        new.symlink_to(original, target_is_directory=True)
    elif change == "wrong_candidate":
        new = original
    elif change.endswith("_link"):
        link = tmp_path / ("agent" if change == "agent_link" else "console") / ".venv"
        link.unlink()
        if change != "missing_link":
            link.symlink_to(new, target_is_directory=True)
    elif change.endswith("_verification"):
        (tmp_path / change.split("_")[0] / "broken").touch()
    else:
        (stage / "console/requirements.lock").write_text("web==2\n")
    expected = ReleaseBlocked if change.endswith("_verification") else ValueError
    with pytest.raises(expected):
        runtime.verify_isolation(stage, new, home=tmp_path)


@pytest.mark.parametrize("services", [("console",), ("agent", "console")])
def test_console_and_joint_additions_require_full_isolation(tmp_path, deployment, services):
    stage, old, _ = deployment
    if "agent" not in services:
        (stage / "agent/requirements.lock").write_bytes((tmp_path / "agent/requirements.lock").read_bytes())
    (stage / "console/requirements.lock").write_text("web==1\nextra==2\n")
    new = environment(tmp_path, stage)
    assert runtime.verify_isolation(stage, new, home=tmp_path) == old
    for service in ("agent", "console"):
        assert (tmp_path / service / ".venv").readlink() == old
        assert (tmp_path / service / "verified").is_file()


@pytest.mark.parametrize(("operation", "change", "allowed", "proof_called"), [
    ("prepare", "same", True, False), ("prepare", "agent", False, False),
    ("prepare", "same_broken", False, False), ("publish", "same_broken", False, False),
    ("prepare", "console", False, False), ("prepare", "both", False, False),
    ("publish", "same", True, False), ("publish", "source", False, False),
    ("publish", "console", True, True), ("publish", "agent", True, True),
    ("publish", "both", True, True), ("publish", "failed_proof", False, True),
])
def test_shell_gate_requires_original_site_and_successful_proof(tmp_path, deployment, operation, change, allowed, proof_called):
    stage, original, new = deployment
    source = "console/receipt_share_server.py"
    (tmp_path / source).write_text("site")
    (stage / source).write_text("changed" if change == "source" else "site")
    if change in {"same", "same_broken", "console"}:
        (stage / "agent/requirements.lock").write_bytes((tmp_path / "agent/requirements.lock").read_bytes())
    if change in {"console", "both"}:
        (stage / "console/requirements.lock").write_text("web==1\nextra==2\n")
    (original / "bin/python").write_text(
        '#!/bin/bash\n[[ "$1" == -B && "$2" == -m && "$3" == deploy.slots.runtime_build '
        '&& "$4" == "' + operation + '" && "$5" == fixture && "$6" == shared ]] || exit 2\n'
        'if [[ "$7" == read-only ]]; then touch read_only_called; else touch proof_called; fi\n'
        + ("exit 1\n" if change in {"failed_proof", "same_broken"} else f"echo {new.name}\n")
    )
    script = (ROOT / "agent/deploy/slots/publish.sh").read_text()
    gate = script.split("\nRELEASE_STAGE=slot_dependencies\n", 1)[1].split("\nrelease_lap\n", 1)[0]
    command = ('set -euo pipefail\nSTAGE_ROOT="$1"; VENV_ROOT="$(dirname "$2")"; BOYI_SLOT_OPERATION="$3"\n'
               'declare -A PYTHON_BINS=([agent]="$4/bin/python")\nRELEASE_SHA=fixture\nTARGETS_CSV=shared\n'
               'RECEIPT_SHARE_FILES=(console/receipt_share_server.py)\n' + gate.replace("/home/boyce", str(tmp_path))
               + '\n[[ "$RELEASE_VENV" == "$2" ]]; touch finished\n')
    result = subprocess.run(["bash", "-c", command, "check", stage, new, operation, original], capture_output=True, timeout=5)
    assert (result.returncode == 0) is allowed
    assert (stage / "proof_called").exists() is proof_called
    assert (stage / "read_only_called").exists() is (change in {"same", "same_broken"})
    assert (stage / "finished").exists() is allowed
    assert (b"slot_receipt_runtime=isolated" in result.stdout) is (allowed and proof_called)
    if not allowed:
        assert b"INDEPENDENT_SERVICE_REQUIRES_MAINTENANCE" in result.stderr
    if change == "source":
        assert b"detail=RECEIPT_SOURCE_CHANGED" in result.stderr
    if operation == "prepare" and change in {"agent", "console", "both"}:
        assert b"detail=INITIAL_LOCK_MISMATCH" in result.stderr


@pytest.mark.parametrize("case", [
    "available", "missing", "corrupt_source", "wrong_abi", "existing", "link",
    "current", "previous", "preparing", "broken_import", "failed_probe", "reused", "no_journal",
    "no_previous", "locked", "unreadable", "late_reference", "changed_site", "changed_inode",
    "late_existing", "wrong_owner", "already_marked", "available_no_history", "changed_source", "changed_target",
    "post_wrong_origin", "post_wrong_build", "post_wrong_version", "abi_mismatch", "unexpected_42", "wrong_manager",
])
def test_only_missing_sqlite_is_provisioned_in_unused_candidate(tmp_path, deployment, monkeypatch, case):
    import json

    stage, original, candidate = deployment
    site = Path("lib/python3.10/site-packages")
    filename = "_sqlite3" + sysconfig.get_config_var("EXT_SUFFIX")
    source, target = (env / site / filename for env in (original, candidate))
    source.parent.mkdir(parents=True)
    target.parent.mkdir(parents=True)
    binary = b"test extension"
    source.write_bytes(binary)
    source.chmod(0o600)
    monkeypatch.setattr(sqlite, "LEGACY", replace(sqlite.LEGACY, sha256=hashlib.sha256(binary).hexdigest()))
    for root in (candidate, original):
        python = root / "bin/python"
        python.unlink()
        if case == "wrong_abi" and root == candidate:
            shutil.copy2(Path(sys.executable).resolve(), python)
        else:
            python.symlink_to(Path(sys.executable).resolve())
        (root / "pyvenv.cfg").write_text(f"home = {sys.base_prefix}/bin\ninclude-system-site-packages = false\n")
    if case == "corrupt_source":
        source.write_bytes(b"unverified")
    if case == "existing":
        target.write_bytes(b"preserve")
    if case == "link":
        target.symlink_to(source)
    control = tmp_path / ".boyi-deploy/v3"

    def save(path, value):
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        path.write_text(json.dumps(value))
        path.chmod(0o600)

    save(control / "handover.json", {"phase": "preparing" if case == "preparing" else "aborted"})
    for index, kind in enumerate(("current", "previous")):
        sha = str(index) * 40
        save(control / f"{kind}.json", {name: dict(service=name, slot="AB"[index], sha=sha, epoch=1)
                                       for name in ("agent", "console")})
        save(tmp_path / "releases" / sha / "release.json", {"venv": str(candidate if case == kind else original)})

    if case in {"no_previous", "available_no_history"}:
        (control / "previous.json").unlink()
    if case in {"no_journal", "available_no_history"}:
        (control / "handover.json").unlink()
    marker = candidate / ".boyi-requirements.sha256"
    identity = ""
    if case not in {"reused", "available", "available_no_history"}:
        info = candidate.stat()
        identity = "1:2" if case == "wrong_owner" else f"{info.st_dev}:{info.st_ino}"
        if case != "already_marked":
            marker.unlink()

    calls, checks = [], []

    def lock(root):
        assert root == control
        if case == "locked":
            raise ReleaseBlocked("missing_release_lock")

    def collect(home):
        assert home == tmp_path
        checks.append(home)
        assert not target.exists()
        if case == "unreadable":
            raise ReleaseBlocked("release_references_unverified")
        if len(checks) == 2:
            if case == "late_reference":
                return {candidate}
            if case == "changed_site":
                target.parent.rename(tmp_path / "previous-site")
                target.parent.mkdir()
            if case == "changed_inode":
                candidate.rename(tmp_path / "previous-venv")
                target.parent.mkdir(parents=True)
            if case == "changed_source":
                source.rename(tmp_path / "previous-source")
                source.write_bytes(binary)
            if case == "late_existing":
                target.write_bytes(b"preserve")
        return {original}

    monkeypatch.setattr(refs, "require_release_lock", lock)
    monkeypatch.setattr(refs, "collect_references", collect)

    def probe(args, **kwargs):
        root = args[0].parent.parent
        assert root in (candidate, original)
        assert args[:5] == [root / "bin/python", "-I", "-B", "-S", Path(sqlite.__file__).resolve()]
        assert kwargs["timeout"] == 15 and set(kwargs["env"]) == {"PATH", "LANG"}
        is_candidate = root == candidate
        supplied = target.is_file() and is_candidate
        origin = str(root / site / filename)
        if is_candidate and (case.startswith("available") or case == "post_wrong_origin" and supplied):
            origin = "built-in"
        elif is_candidate and not supplied:
            origin = None
        if args[5] == "layout":
            if is_candidate:
                calls.append(args)
            stdlib = Path(sysconfig.get_path("stdlib"))
            values = dict(
                executable=str(root / "bin/python"), base=sys.base_prefix, stdlib=str(stdlib), site=str(root / site),
                implementation="cpython", version=sys.version, platform=sysconfig.get_platform(),
                machine=runtime.os.uname().machine, soabi=sysconfig.get_config_var("SOABI"),
                suffix=sysconfig.get_config_var("EXT_SUFFIX"), origin=origin,
                wrapper=str(stdlib / "sqlite3/__init__.py"),
            )
            if case == "abi_mismatch" and not is_candidate or case == "post_wrong_build" and supplied:
                values["version"] += " different build"
            if case == "unexpected_42" and is_candidate:
                values["origin"] = "built-in"
            code = 42 if origin is None else 0
            if is_candidate and case == "broken_import":
                code = 1
        else:
            assert args[5] == "query"
            values = dict(origin=origin, sqlite_version="3.40.0" if supplied and case == "post_wrong_version" else "3.41.1")
            code = 1 if supplied and case == "failed_probe" else 0
        return subprocess.CompletedProcess(args, code, stdout=json.dumps(values).encode())

    if case == "changed_target":
        link = runtime.os.link

        def replace_after_link(*args, **kwargs):
            link(*args, **kwargs)
            replacement = tmp_path / "replaced"
            replacement.write_bytes(binary)
            replacement.replace(target)

        monkeypatch.setattr(runtime.os, "link", replace_after_link)
    monkeypatch.setattr(runtime.subprocess, "run", probe)
    if case == "wrong_manager":
        monkeypatch.setattr(runtime.sys, "version_info", (3, 11))

    def supply():
        return runtime.ensure_channel_sqlite(candidate, original, home=tmp_path, new_identity=identity,
                                             locks=runtime.lock_digests(stage, stage, home=tmp_path))

    if case.startswith("available") or case == "missing":
        facts = supply()
        assert facts.source == ("external" if case == "missing" else "builtin")
        assert len(calls) == (2 if case == "missing" else 1)
        assert len(checks) == (2 if case == "missing" else 0)
    elif case in {"no_journal", "no_previous", "late_existing"}:
        with pytest.raises(FileExistsError if case == "late_existing" else FileNotFoundError):
            supply()
    else:
        with pytest.raises((ValueError, ReleaseBlocked)):
            supply()
    if case in {"late_reference", "changed_inode", "changed_site", "changed_source"}:
        assert len(checks) == 2
    if case == "wrong_manager":
        assert not checks and not target.exists()
    if case == "reused":
        assert not checks and marker.is_file()
    if identity and case != "already_marked":
        assert not marker.exists()
    if case == "missing":
        # Model a historical v1 marker. Reuse must run a fresh proof and leave
        # the artifact, marker and directory untouched.
        marker.write_text(candidate.name.removeprefix("runtime-deps-") + "\n")
        identity = ""
        before = [(p.stat().st_ino, p.stat().st_mtime_ns) for p in (candidate, marker, target.parent, target)]
        assert supply() == facts
        assert len(checks) == 2 and len(calls) == 3
        assert before == [(p.stat().st_ino, p.stat().st_mtime_ns) for p in (candidate, marker, target.parent, target)]
    if case == "changed_target":
        assert len(calls) == 1
    if case in {"missing", "failed_probe", "changed_target"} or case.startswith("post_wrong"):
        assert target.read_bytes() == binary and target.stat().st_nlink == 1
    elif case in {"existing", "late_existing"}:
        assert target.read_bytes() == b"preserve"
    elif case == "link":
        assert target.is_symlink()
    else:
        assert not target.exists()


def test_only_own_unmarked_build_can_enter_isolation_proof(tmp_path, deployment):
    stage, old, new = deployment
    identity = f"{new.stat().st_dev}:{new.stat().st_ino}"
    with pytest.raises(ValueError, match="invalid_new_environment"):
        runtime.verify_isolation(stage, new, home=tmp_path, new_identity=identity)
    (new / ".boyi-requirements.sha256").unlink()
    with pytest.raises(FileNotFoundError):
        runtime.verify_isolation(stage, new, home=tmp_path)
    assert runtime.verify_isolation(stage, new, home=tmp_path, new_identity=identity) == old


@pytest.mark.parametrize(("failure", "detail"), [
    ("agent_dependencies_not_additive", "LOCK_NOT_ADDITIVE"),
    ("original_environment_mismatch", "ORIGINAL_LINK_INVALID"),
    ("sqlite_abi_mismatch", "SQLITE_ABI_MISMATCH"),
    ("sqlite_digest_mismatch", "SQLITE_DIGEST_MISMATCH"),
    ("channel_environment_in_use", "SQLITE_CANDIDATE_IN_USE"),
    ("sqlite_reprobe_failed", "SQLITE_REPROBE_FAILED"),
    ("fixture-private/output", "EVIDENCE_UNVERIFIED"),
])
def test_release_error_is_a_fixed_detail_not_child_output(tmp_path, deployment, monkeypatch, capsys, failure, detail):
    stage, original, new = deployment
    monkeypatch.setattr(runtime.sys, "prefix", str(original))

    def refuse(*args, **kwargs):
        raise ValueError(failure)

    if failure in {"agent_dependencies_not_additive", "original_environment_mismatch"}:
        monkeypatch.setattr(runtime, "verify_isolation", refuse)
    else:
        monkeypatch.setattr(runtime, "ensure_channel_sqlite", refuse)
    (new / ".boyi-requirements.sha256").unlink()
    identity = f"{new.stat().st_dev}:{new.stat().st_ino}"
    assert runtime.main(stage, new, identity, read_only=False, home=tmp_path) == 1
    error = capsys.readouterr().err
    assert f"detail={detail}\n" in error
    assert "fixture-private" not in error and str(tmp_path) not in error


@pytest.mark.parametrize("case", ["approved", "unexpected_missing", "late_reference"])
def test_new_generation_sqlite_write_checks_manifest_and_census_then_reuses_read_only(tmp_path, monkeypatch, case):
    from unittest.mock import Mock
    from deploy.slots import runtime_build as builder, runtime_identity as identity
    from tests.test_slot_runtime_builds import _approve, _artifacts, _base
    from tests.test_slot_sqlite_runtime import PYTHONS, _snapshot, _venv

    stage, original, _ = _base(tmp_path)
    (stage / "agent/requirements.lock").write_text("agent==1\nextra==1\n")
    initial = _artifacts(tmp_path, stage, PYTHONS[0])
    manifest = initial.manifest
    binary = b"synthetic extension, never imported"
    monkeypatch.setattr(sqlite, "LEGACY", replace(sqlite.LEGACY, sha256=hashlib.sha256(binary).hexdigest()))
    if case != "unexpected_missing":
        manifest["sqlite"].update(source="external", rule=sqlite.LEGACY.rule_id, module_sha256=sqlite.LEGACY.sha256)
    manifest["generation"] += 1
    approved = _approve(tmp_path, stage, manifest, initial.folder)
    locks = manifest["locks"]
    identity.validate_manifest(manifest, locks, approved.digest)
    name = "runtime-deps-v2-" + approved.digest + "-" + "a" * 32
    candidate, site = _venv(tmp_path, locks, PYTHONS[0], ready=False, name=name)
    info = candidate.stat()
    new_id = f"{info.st_dev}:{info.st_ino}"
    target = site / ("_sqlite3" + manifest["build"]["suffix"])
    source = original / target.relative_to(candidate)
    source.write_bytes(binary)
    before = _snapshot(original)
    actual = sqlite._run

    def probe(root, mode, *args):
        path = root / target.relative_to(candidate)
        if mode == "layout":
            _, data = actual(root, mode)
            return (0 if path.exists() else 42), dict(data, origin=str(path) if path.exists() else None)
        assert path.read_bytes() == binary and args[-1] == sqlite.LEGACY.sha256
        return 0, dict(origin=str(path), sqlite_version=manifest["sqlite"]["version"])

    monkeypatch.setattr(sqlite, "_run", probe)
    census = Mock(side_effect=[None, ReleaseBlocked("channel_environment_in_use") if case == "late_reference" else None])
    monkeypatch.setattr(runtime, "require_unused_environment", census)

    def supply():
        return runtime.ensure_channel_sqlite(candidate, original, home=tmp_path, locks=locks,
                                             new_identity=new_id, approved=manifest)
    if case != "approved":
        with pytest.raises((ValueError, ReleaseBlocked), match="runtime_sqlite_mismatch|channel_environment_in_use"):
            supply()
        assert census.call_count == (2 if case == "late_reference" else 0)
        assert not target.exists() and not (candidate / identity.READY).exists()
    else:
        facts = supply()
        assert census.call_count == 2 and facts.source == "external"
        assert not (candidate / identity.READY).exists()
        monkeypatch.setattr(builder, "require_release_lock", Mock())
        builder.seal(tmp_path, candidate, new_id, manifest)
        sealed = _snapshot(candidate)
        assert identity.check_sqlite(candidate, locks, home=tmp_path) == facts
        assert _snapshot(candidate) == sealed and census.call_count == 2
    assert before == _snapshot(original)
