"""Upgrade refusals that must hold even on a single-build test host."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from unittest.mock import Mock

import pytest

from agent.automation_plugins import developer_simulator_v2, developer_v2, manifest_v2
from agent.automation_plugins.errors import PluginExecutionError, PluginManifestError
from shared.release_slot import ReleaseBlocked
from tests.test_slot_runtime_builds import REPO, _approve, _artifacts, _builder, _wheel
from tests.test_slot_sqlite_runtime import PYTHONS, _snapshot


@pytest.mark.parametrize(("change", "reason"), [
    ("relocated", "sqlite_untrusted_interpreter"),
    ("changed_bytes", "runtime_base_mismatch"),
])
def test_manifest_cannot_relocate_or_replace_the_base(tmp_path, monkeypatch, change, reason):
    job = _builder(tmp_path, monkeypatch)
    media = _artifacts(tmp_path, job.stage, PYTHONS[0])
    if change == "relocated":
        # The very same bytes do not make a new prefix trustworthy.
        copied = tmp_path / "other/bin/python3.10"
        copied.parent.mkdir(parents=True)
        shutil.copyfile(PYTHONS[0], copied)
        copied.chmod(0o755)
        media.manifest["python"] = str(copied)
    else:
        # Simulate an approval for the previous file at the same path.
        media.manifest["build"]["executable_sha256"] = "0" * 64
    _approve(tmp_path, job.stage, media.manifest, media.folder)
    install = Mock(side_effect=AssertionError("unexpected environment build"))
    spawn = Mock(side_effect=AssertionError("unexpected interpreter launch"))
    monkeypatch.setattr(job.module, "install", install)
    monkeypatch.setattr(subprocess, "Popen", spawn)
    before = _snapshot(tmp_path)
    with pytest.raises((ValueError, ReleaseBlocked), match=f"^{reason}$"):
        job.prepare()
    assert _snapshot(tmp_path) == before
    assert all(os.readlink(tmp_path / name / ".venv") == str(job.old) for name in ("agent", "console"))
    install.assert_not_called()
    spawn.assert_not_called()


def test_substitution_before_lab_staging_is_not_self_approved(tmp_path, monkeypatch):
    job = _builder(tmp_path, monkeypatch)
    folder = tmp_path / "wheels"
    folder.mkdir(mode=0o700)
    catalog = {}
    for name in ("agent", "console"):
        wheel = folder / f"{name}-1-py3-none-any.whl"
        catalog[wheel.name] = _wheel(wheel, name)
    (folder / "agent-1-py3-none-any.whl").write_bytes(b"wrong media before staging")
    _artifacts(tmp_path, job.stage, PYTHONS[0], reviewed_media=(folder, catalog))
    before = _snapshot(tmp_path)
    install = Mock(side_effect=AssertionError("unverified wheel reached installer"))
    monkeypatch.setattr(job.module, "install", install)
    with pytest.raises(ReleaseBlocked, match="^runtime_wheel_unverified$"):
        job.prepare()
    install.assert_not_called()
    assert _snapshot(tmp_path) == before


@pytest.mark.parametrize("minor", ["3.12", "3.14"])
def test_authoring_and_simulator_do_not_reinterpret_installed_plugins(minor, monkeypatch):
    schema = json.loads((REPO / "agent/extension_sdk/schemas/manifest-v2.schema.json").read_text(encoding="utf-8"))
    generated = developer_v2._minimal_manifest(plugin_id="upgrade_sample", name="Sample", version="1.0.0")
    original = generated["runtime"]
    assert schema["properties"]["runtime"]["properties"]["python"]["const"] == original["python"] == "3.10"
    assert manifest_v2._validate_runtime(original) == original
    spawn = Mock(side_effect=AssertionError("no interpreter fallback"))
    monkeypatch.setattr(subprocess, "Popen", spawn)
    with pytest.raises(PluginManifestError) as error:
        manifest_v2._validate_runtime(original | {"python": minor})
    assert error.value.code == "PLUGIN_MANIFEST_INVALID"
    with pytest.raises(PluginExecutionError) as unavailable:
        developer_simulator_v2._trusted_manifest_python(minor)
    assert unavailable.value.code == "SIMULATOR_SANDBOX_UNAVAILABLE"
    assert original["python"] == "3.10"
    spawn.assert_not_called()
