"""Cold Agent startup, deferred packages, and non-blocking release telemetry."""
from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
import subprocess
import sys
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from agent import llm_settings, release_timing
from agent.llm_client import LLMClient
from scripts import probe_agent_memory, verify_locked_environment


@pytest.mark.skipif(sys.platform != "linux", reason="PSS requires Linux")
def test_agent_cold_import_uses_no_ondemand_sdk():
    raw = subprocess.check_output(
        [sys.executable, "-I", "-B", str(Path(probe_agent_memory.__file__)), "--samples", "1", "--with-dependencies"],
        timeout=70, text=True,
    )
    result = json.loads(raw)
    assert result["scope"] == "agent_main_import_only"
    sample, = result["samples"]
    assert sample["loaded"] == []
    assert 0 < sample["delta_pss_kib"] <= sample["pss_kib"]
    assert result["median"]["pss_kib"] == sample["pss_kib"]
    assert result["median"]["pss_with_dependencies_kib"] > 0


def test_offline_probe_denies_io():
    for event, args in (
        ("open", ("credentials.json", "r", 0)), ("open", (".env", "r", 0)),
        ("open", ("./scratch", "w", 1)), ("socket.connect", ()), ("subprocess.Popen", ()),
    ):
        with pytest.raises(PermissionError):
            probe_agent_memory._offline(event, args)


def test_model_request_and_candidate_test_use_separate_clients(monkeypatch):
    config = llm_settings.RuntimeLLMConfig("glm", "fixture-model", "", "database", 23)
    model = SimpleNamespace(content="ok", tool_calls=[])
    chat = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(
            create=AsyncMock(return_value=SimpleNamespace(choices=[SimpleNamespace(message=model)]))
        )),
        close=AsyncMock(),
    )
    listing = SimpleNamespace(
        models=SimpleNamespace(list=AsyncMock(return_value=SimpleNamespace(data=[SimpleNamespace(id="fixture")]))),
        close=AsyncMock(),
    )
    validation = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=AsyncMock(side_effect=[
            SimpleNamespace(choices=[SimpleNamespace(message=model)]),
            SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(tool_calls=[object()]))]),
            SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps({
                "fee_level": "unclassified", "canonical_subject": "", "reason": "fixture",
                "confidence": 0, "uncertainties": [],
            })))]),
        ]))),
        close=AsyncMock(),
    )
    factory = Mock(side_effect=[chat, listing, validation])
    monkeypatch.setitem(sys.modules, "openai", SimpleNamespace(AsyncOpenAI=factory))
    monkeypatch.setattr("agent.llm_client.environment_runtime_config", lambda: config)
    repo = Mock()
    repo.candidate_config.return_value = config
    response = asyncio.run(LLMClient().chat([], expected_config_version_id=23))
    assert response["content"] == "ok" and response["model"] == config.model_id
    compatibility = llm_settings.LLMCompatibilityService(repo)
    assert asyncio.run(compatibility.refresh_models(23)) == ["fixture"]
    repo.store_models.assert_called_once_with("glm", ["fixture"])
    assert asyncio.run(compatibility.test_candidate(23))["passed"]
    repo.record_test.assert_called_once()
    assert factory.call_count == 3
    for call in factory.call_args_list:
        assert call.kwargs == dict(api_key=config.api_key, base_url=llm_settings.PROVIDERS["glm"]["base_url"],
                                   timeout=llm_settings.PROVIDERS["glm"]["timeout"])
    chat.close.assert_awaited_once()
    listing.close.assert_awaited_once()
    validation.close.assert_awaited_once()


def test_cancel_during_sdk_import_never_creates_client(monkeypatch):
    factory = Mock()
    creator_thread = threading.get_ident()

    async def invoke():
        started = threading.Event()
        release = threading.Event()

        def load():
            assert threading.get_ident() != creator_thread
            started.set()
            assert release.wait(timeout=3)
            return factory

        monkeypatch.setattr(llm_settings, "_load_client_type", load)
        config = llm_settings.RuntimeLLMConfig("glm", "fixture", "", "database", 24)
        task = asyncio.create_task(llm_settings.create_model_client(config))
        try:
            assert await asyncio.to_thread(started.wait, 2)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        finally:
            release.set()

    asyncio.run(invoke())
    factory.assert_not_called()


@pytest.mark.parametrize("package", ["openai", "openpyxl"])
def test_incomplete_package_blocks_locked_environment(monkeypatch, package):
    monkeypatch.setitem(sys.modules, package, SimpleNamespace())
    problems = verify_locked_environment.check_deferred_imports({package: (package, "0")})
    assert problems == [f"{package}: runtime import failed (AttributeError)"]


def test_memory_diagnostics_do_not_mask_phase_failure(monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    proc = Mock()
    monkeypatch.setattr(release_timing.psutil, "Process", lambda: proc)
    proc.memory_full_info.return_value.pss = 17 * 1024
    with release_timing.release_phase("offline"):
        pass
    assert "pss_kib=17" in caplog.text
    proc.memory_full_info.side_effect = PermissionError
    with pytest.raises(ValueError, match="denied"):
        with release_timing.release_phase("blocked"):
            raise ValueError("denied")
    assert "pss_kib=unavailable" in caplog.text
