"""An installed slot may add Console dependencies without altering the independent site."""
from __future__ import annotations

import hashlib
from pathlib import Path
import shlex
import subprocess
import sys

import pytest

from deploy.slots import receipt_runtime as runtime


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
        for name, content in zip(runtime.LOCKS, ("agent==1\n", "one==1\ntwo==2\n")):
            lock = tree / name
            lock.parent.mkdir(parents=True)
            lock.write_text(content)
            lock.chmod(0o600)
    (stage / "console/requirements.lock").write_text("one==1\ntwo==2\nthree==3\n")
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
    (stage / "console/requirements.lock").write_text(change)
    with pytest.raises(ValueError, match="not_additive|duplicate package|exact name"):
        runtime.verify_isolation(stage, new, home=tmp_path)


@pytest.mark.parametrize("change", [
    "original_marker", "candidate_marker", "candidate_alias", "wrong_candidate",
    "agent_link", "console_link", "missing_link", "agent_verification", "console_verification", "agent_lock",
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
        (stage / "agent/requirements.lock").write_text("agent==1\n# changed bytes\n")
    with pytest.raises((ValueError, subprocess.CalledProcessError)):
        runtime.verify_isolation(stage, new, home=tmp_path)


@pytest.mark.parametrize(("operation", "change", "allowed", "proof_called"), [
    ("prepare", "same", True, False),
    ("prepare", "console_add", False, False),
    ("publish", "same", True, False),
    ("publish", "source", False, False),
    ("publish", "agent", False, False),
    ("publish", "console_add", True, True),
    ("publish", "console_upgrade", False, True),
    ("publish", "failed_proof", False, True),
])
def test_shell_gate_requires_original_site_and_successful_proof(
    tmp_path, deployment, operation, change, allowed, proof_called,
):
    stage, original, new = deployment
    source = "console/receipt_share_server.py"
    (tmp_path / source).write_text("site")
    (stage / source).write_text("changed" if change == "source" else "site")
    if change == "same":
        (stage / "console/requirements.lock").write_bytes((tmp_path / "console/requirements.lock").read_bytes())
    elif change == "agent":
        (stage / "agent/requirements.lock").write_text("agent==1\nextra==1\n")
    elif change == "console_upgrade":
        (stage / "console/requirements.lock").write_text("one==1\ntwo==3\nthree==3\n")
        new = environment(tmp_path, stage)
    elif change == "failed_proof":
        (original / ".boyi-requirements.sha256").write_text("0" * 64)

    # Use the real verifier against the fixture's home in place of /home/boyce.
    probe = (
        "import sys; from pathlib import Path; from deploy.slots.receipt_runtime import verify_isolation; "
        "verify_isolation(Path.cwd(), Path(sys.argv[1]), home=Path.cwd().parent)"
    )
    (new / "bin/python").write_text(
        '#!/bin/bash\n[[ "$1" == -B && "$2" == -m && "$3" == deploy.slots.receipt_runtime '
        '&& "$4/bin/python" == "$0" ]] || exit 2\ntouch proof_called\n'
        f'export PYTHONPATH={shlex.quote(str(ROOT / "agent"))}\n'
        f'exec {shlex.quote(sys.executable)} -B -c {shlex.quote(probe)} "$4"\n'
    )
    script = (ROOT / "agent/deploy/slots/publish.sh").read_text()
    gate = script.split("\nbuild_release_virtualenvs\n", 1)[1].split("\nrelease_lap\n", 1)[0]
    command = ('set -euo pipefail\nSTAGE_ROOT="$1"; RELEASE_VENV="$2"; BOYI_SLOT_OPERATION="$3"\n'
               'RECEIPT_SHARE_FILES=(console/receipt_share_server.py)\n' + gate.replace("/home/boyce", str(tmp_path)))
    result = subprocess.run(["bash", "-c", command, "check", stage, new, operation], capture_output=True, timeout=5)
    assert (result.returncode == 0) is allowed
    assert (stage / "proof_called").exists() is proof_called
    assert (b"slot_receipt_runtime=isolated" in result.stdout) is (allowed and proof_called)
    if not allowed:
        assert b"INDEPENDENT_SERVICE_REQUIRES_MAINTENANCE" in result.stderr
