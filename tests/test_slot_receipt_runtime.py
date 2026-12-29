"""An installed slot may add Agent and Console dependencies without altering the independent site."""
from __future__ import annotations

import hashlib
from pathlib import Path
import subprocess
import sys

import pytest

from deploy.slots import receipt_runtime as runtime
from deploy.slots import release_references as refs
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
        "assert sys.argv[2:] == ['--python-version', '3.10']\n"
        "lock = Path(sys.argv[1])\n"
        "assert lock.parent.parent == Path(__file__).parents[3]\n"
        "assert not (lock.parent / 'broken').exists()\n"
        "(lock.parent / 'verified').touch()\n"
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
    with pytest.raises((ValueError, subprocess.CalledProcessError)):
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
    if change in {"same", "console"}:
        (stage / "agent/requirements.lock").write_bytes((tmp_path / "agent/requirements.lock").read_bytes())
    if change in {"console", "both"}:
        (stage / "console/requirements.lock").write_text("web==1\nextra==2\n")
    (original / "bin/python").write_text(
        '#!/bin/bash\n[[ "$1" == -B && "$2" == -m && "$3" == deploy.slots.receipt_runtime '
        '&& "$4/bin/python" != "$0" && "$5" == 1:2 ]] || exit 2\ntouch proof_called\n'
        + ("exit 1\n" if change == "failed_proof" else "exit 0\n")
    )
    script = (ROOT / "agent/deploy/slots/publish.sh").read_text()
    gate = script.split("\nbuild_release_virtualenvs\n", 1)[1].split("\nrelease_lap\n", 1)[0]
    command = ('set -euo pipefail\nSTAGE_ROOT="$1"; RELEASE_VENV="$2"; BOYI_SLOT_OPERATION="$3"\n'
               'declare -A PYTHON_BINS=([agent]="$4/bin/python")\nNEW_VENV_ID=1:2\n'
               'finish_release_virtualenv() { touch finished; }\n'
               'RECEIPT_SHARE_FILES=(console/receipt_share_server.py)\n' + gate.replace("/home/boyce", str(tmp_path)))
    result = subprocess.run(["bash", "-c", command, "check", stage, new, operation, original], capture_output=True, timeout=5)
    assert (result.returncode == 0) is allowed
    assert (stage / "proof_called").exists() is proof_called
    assert (stage / "finished").exists() is allowed
    assert (b"slot_receipt_runtime=isolated" in result.stdout) is (allowed and proof_called)
    if not allowed:
        assert b"INDEPENDENT_SERVICE_REQUIRES_MAINTENANCE" in result.stderr


@pytest.mark.parametrize("case", [
    "available", "missing", "corrupt_source", "wrong_abi", "existing", "link",
    "current", "previous", "preparing", "broken_import", "failed_probe", "reused", "no_journal",
    "no_previous", "locked", "unreadable", "late_reference", "changed_site", "changed_inode",
    "late_existing", "wrong_owner", "already_marked", "available_no_history", "changed_source", "changed_target",
])
def test_only_missing_sqlite_is_provisioned_in_unused_candidate(tmp_path, deployment, monkeypatch, case):
    import json

    stage, original, candidate = deployment
    site = Path("lib/python3.10/site-packages")
    filename = "_sqlite3" + runtime.sysconfig.get_config_var("EXT_SUFFIX")
    source, target = (env / site / filename for env in (original, candidate))
    source.parent.mkdir(parents=True)
    target.parent.mkdir(parents=True)
    binary = b"test extension"
    source.write_bytes(binary)
    source.chmod(0o600)
    monkeypatch.setattr(runtime, "_SQLITE_SHA256", hashlib.sha256(binary).hexdigest())
    if case != "wrong_abi":
        (candidate / "bin/python").unlink()
        (candidate / "bin/python").symlink_to(original / "bin/python")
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
        calls.append(args)
        assert args[:4] == [candidate / "bin/python", "-I", "-B", "-c"]
        code = 0 if case.startswith("available") or (target.exists() and case != "failed_probe") else 42
        return subprocess.CompletedProcess(args, 1 if case == "broken_import" else code)

    if case == "changed_target":
        link = runtime.os.link

        def replace_after_link(*args, **kwargs):
            link(*args, **kwargs)
            replacement = tmp_path / "replaced"
            replacement.write_bytes(binary)
            replacement.replace(target)

        monkeypatch.setattr(runtime.os, "link", replace_after_link)
    monkeypatch.setattr(runtime.subprocess, "run", probe)

    def supply():
        runtime.ensure_channel_sqlite(candidate, original, home=tmp_path, new_identity=identity)

    if case.startswith("available") or case == "missing":
        supply()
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
    if case == "reused":
        assert not checks and marker.is_file()
    if identity and case != "already_marked":
        assert not marker.exists()
    if case == "changed_target":
        assert len(calls) == 1
    if case in {"missing", "failed_probe", "changed_target"}:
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
