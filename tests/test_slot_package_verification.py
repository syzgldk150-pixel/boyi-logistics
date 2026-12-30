"""One set of installed versions and one pip check per shared-environment proof."""
from __future__ import annotations

from pathlib import Path
import io
import json
import os
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from deploy.slots import host
from scripts import verify_locked_environment as verifier
from shared.release_slot import ReleaseBlocked
from tests.test_release_boundaries import _run_sourced_release_harness
from tests.test_slot_sqlite_runtime import _snapshot


@pytest.fixture
def split(tmp_path):
    a = tmp_path / "old/agent/requirements.lock"
    c = tmp_path / "new/console/requirements.lock"
    for lock in (a, c):
        lock.parent.mkdir(parents=True)
    a.write_bytes(b"\xef\xbb\xbf# header\r\nShared_Pkg==1\r\nopenai==2\r\n")
    c.write_bytes(b"shared.pkg==1\nopenpyxl==3\n")
    return a, c


@pytest.mark.parametrize("fault", [
    "none", "agent_missing", "console_drift", "duplicate", "python", "import", "pip", "conflict",
    "bad_pin", "empty", "repeat_service",
])
def test_maintenance_pair_scans_once_and_preserves_all_gates(monkeypatch, split, capsys, fault):
    a, c = split
    installed = [("shared-pkg", "1"), ("OpenAI", "2"), ("openpyxl", "3")]
    if fault == "agent_missing":
        del installed[1]
    elif fault == "console_drift":
        installed[2] = ("openpyxl", "4")
    elif fault == "duplicate":
        installed.append(("Shared_Pkg", "1"))
    elif fault == "conflict":
        c.write_bytes(b"shared-pkg==2\n")
    elif fault == "bad_pin":
        a.write_bytes(b"openai>=2\n")
    elif fault == "empty":
        a.write_bytes(b"# no pins\n")
    elif fault == "repeat_service":
        c = a
    version = "0.0" if fault == "python" else "3.10"
    scans = Mock(return_value=[SimpleNamespace(metadata={"Name": name}, version=v) for name, v in installed])
    imports = Mock(return_value=["bad import"] if fault == "import" else [])
    pip = Mock(return_value=SimpleNamespace(returncode=int(fault == "pip"), stdout="fixture", stderr=""))
    monkeypatch.setattr(verifier.importlib.metadata, "distributions", scans)
    monkeypatch.setattr(verifier, "check_deferred_imports", imports)
    monkeypatch.setattr(verifier.subprocess, "run", pip)
    monkeypatch.setattr(sys, "argv", ["verify", "--check-pair", str(a), str(c), "--python-version", version])
    invalid = fault in ("conflict", "bad_pin", "empty", "repeat_service")
    assert verifier.main() == (2 if invalid else int(fault != "none"))
    assert scans.call_count == int(not invalid)
    assert imports.call_count == int(fault in ("none", "import", "pip"))
    if imports.called:
        assert set(imports.call_args.args[0]) == {"openai", "openpyxl", "shared-pkg"}
    assert pip.call_count == int(fault in ("none", "pip"))
    if pip.called:
        assert pip.call_args.args[0] == [sys.executable, "-IB" if sys.flags.isolated else "-B", "-m", "pip", "check"]
    assert ("locked_environment=ok" in capsys.readouterr().out) == (fault == "none")


def test_isolated_cli_checks_the_same_packages_in_its_pip_child(tmp_path, split):
    root = tmp_path / "venv"
    subprocess.run([sys.executable, "-IB", "-m", "venv", root], check=True, timeout=60, capture_output=True)
    python = root / "bin/python"
    version = subprocess.check_output(
        [python, "-IB", "-c", "from importlib.metadata import version; print(version('pip'))"],
        text=True, timeout=15,
    ).strip()
    for lock in split:
        lock.write_text(f"pip=={version}\n")
    # A dependency error outside the selected venv is visible only to a non-isolated caller.
    extra = tmp_path / "outside/unrelated_fixture-1.dist-info"
    extra.mkdir(parents=True)
    (extra / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: unrelated-fixture\nVersion: 1\nRequires-Dist: missing-fixture-only\n"
    )
    env = {"PATH": os.defpath, "LANG": "C.UTF-8", "PIP_CONFIG_FILE": os.devnull,
           "PYTHONNOUSERSITE": "1", "PYTHONPATH": str(extra.parent)}

    def check(flags):
        return subprocess.run(
            [python, flags, verifier.__file__, "--check-pair", *split],
            cwd=tmp_path, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=60,
        )

    before = _snapshot(tmp_path)
    ordinary = check("-B")
    assert ordinary.returncode == 1 and b"locked_environment=pip-check-failed" in ordinary.stderr
    assert b"unrelated-fixture" in ordinary.stderr
    isolated = check("-IB")
    assert isolated.returncode == 0 and isolated.stdout == b"locked_environment=ok python=3.10 lock=pair\n"
    assert _snapshot(tmp_path) == before


def test_receiver_pins_only_do_not_import_business_modules_or_run_pip(monkeypatch, split, capsys):
    body = json.dumps({f"{path.parent.name}/{path.name}": path.read_bytes().decode() for path in split})
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=io.BytesIO(body.encode())))
    monkeypatch.setattr(sys, "argv", ["verify", "--check-pins-stdin"])
    installed = [("shared_pkg", "1"), ("openai", "2"), ("openpyxl", "3")]
    scans = Mock(return_value=[SimpleNamespace(metadata={"Name": name}, version=v) for name, v in installed])
    forbidden = Mock(side_effect=AssertionError("receiver pin check exceeded its role"))
    monkeypatch.setattr(verifier.importlib.metadata, "distributions", scans)
    monkeypatch.setattr(verifier, "check_deferred_imports", forbidden)
    monkeypatch.setattr(verifier.subprocess, "run", forbidden)
    assert verifier.main() == 0 and capsys.readouterr().out == "locked_pins=ok\n"
    assert scans.call_count == 1 and not forbidden.called


def test_exact_legacy_verifier_receives_one_merged_lock_without_writing_files(tmp_path, split, monkeypatch):
    venv = tmp_path / "venv"
    (venv / "bin").mkdir(parents=True)
    (venv / "bin/python").symlink_to(sys.executable)
    script = tmp_path / "old/agent/verifier.py"
    # Match the existing single positional lock CLI, including its stable success line.
    script.write_text(
        "from pathlib import Path\nimport sys, os\n"
        "assert sys.flags.isolated and sys.dont_write_bytecode\n"
        "assert sys.argv[1:] == ['/dev/stdin', '--python-version', '3.10']\n"
        "assert not os.getenv('PYTHONPATH') and os.environ['PIP_CONFIG_FILE'] == os.devnull\n"
        "pins = Path(sys.argv[1]).read_text().splitlines()\n"
        "assert sorted(pins) == ['openai==2', 'openpyxl==3', 'shared-pkg==1']\n"
        "print('locked_environment=ok python=3.10 lock=stdin')\n"
    )
    calls = Mock(wraps=subprocess.run)
    monkeypatch.setattr(host.sp, "run", calls)
    before = _snapshot(tmp_path)
    host.verify_packages(venv, script, split)
    assert calls.call_count == 1 and _snapshot(tmp_path) == before


@pytest.mark.parametrize("fault", ["conflict", "omitted", "same_lock", "symlink", "bad_output", "exit", "timeout"])
def test_unproven_pair_never_retries_or_uses_a_single_service(tmp_path, split, monkeypatch, fault):
    a, c = split
    paths = (a, c)
    if fault == "conflict":
        c.write_text("Shared-Pkg==99\n")
    elif fault == "omitted":
        paths = (a,)
    elif fault == "same_lock":
        paths = (a, a)
    elif fault == "symlink":
        c.unlink()
        c.symlink_to(a)
    child = Mock(return_value=SimpleNamespace(stdout="unverified result\n", returncode=0))
    if fault == "exit":
        child.side_effect = subprocess.CalledProcessError(1, ["private fixture"])
    elif fault == "timeout":
        child.side_effect = subprocess.TimeoutExpired(["private fixture"], 60)
    monkeypatch.setattr(host.sp, "run", child)
    before = _snapshot(tmp_path)
    with pytest.raises(ReleaseBlocked, match="^runtime_lock_conflict$|^host_operation_failed$"):
        host.verify_packages(tmp_path, Path(verifier.__file__), paths)
    assert child.call_count == int(fault in ("bad_output", "exit", "timeout"))
    assert _snapshot(tmp_path) == before


def test_maintenance_shell_dispatches_both_locks_together_and_respects_failure():
    result = _run_sourced_release_harness(r"""
        function check_interpreter() {
            printf "%s\n" "$*" >>"$stage_root/calls"
            return "$code"
        }
        code=0
        verify_dependency_locks check_interpreter verifier a c
        code=1
        if verify_dependency_locks check_interpreter verifier a c; then exit 3; fi
        cat "$stage_root/calls"
    """)
    assert result.returncode == 0
    assert result.stdout.strip().splitlines() == ["-I -B verifier --check-pair a c --python-version 3.10"] * 2
