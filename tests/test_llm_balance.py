"""Recheck the active account without invoking a billable model or changing versions."""
import asyncio
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from agent import llm_client, llm_settings
from agent.llm_client import LLMClient, ModelBalanceError
from agent.llm_settings import LLMSettingsError, RuntimeLLMConfig, check_deepseek_balance

CONFIG = RuntimeLLMConfig("deepseek", "fake-model", "fixture", "database", 9)
AVAILABLE = {"available": True, "totals": {"CNY": "12.34"}}


def _client(monkeypatch, *, blocked=True):
    monkeypatch.setattr(llm_client, "environment_runtime_config", lambda: None)
    repo = Mock()
    repo.active_config.return_value = CONFIG
    repo.runtime_descriptor.return_value = ({"provider": CONFIG.provider, "model_id": CONFIG.model_id,
                                             "source": "database", "config_version_id": 9,
                                             "activated_at": 1, "balance_blocked": blocked}, True)
    client = LLMClient()
    asyncio.run(client.bind_repository(repo))
    return client, repo


def _http(monkeypatch, response):
    def handler(request):
        assert request.method == "GET" and str(request.url) == "https://api.deepseek.com/user/balance"
        if isinstance(response, Exception):
            raise response
        return response

    real = httpx.AsyncClient
    monkeypatch.setattr(llm_settings.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(handler), **kw))


@pytest.mark.parametrize("available,amount", [(True, "12.34"), (False, "0.00"), (False, "-0.03")])
def test_official_balance_projection(monkeypatch, available, amount):
    _http(monkeypatch, httpx.Response(200, json={"is_available": available, "balance_infos": [
        {"currency": "CNY", "total_balance": amount, "discard": "private"}]}))
    assert asyncio.run(check_deepseek_balance(CONFIG)) == {"available": available, "totals": {"CNY": amount}}


@pytest.mark.parametrize("response", [
    httpx.Response(200, json={"is_available": True, "balance_infos": []}),
    httpx.Response(200, json={"is_available": "false", "balance_infos": [{}]}),
    httpx.Response(200, json={"is_available": True, "balance_infos": [{"currency": "CNY", "total_balance": "NaN"}]}),
    httpx.Response(200, json={"is_available": True, "balance_infos": [{"currency": "CNY", "total_balance": "0"}]}),
    httpx.Response(200, text="private"), httpx.Response(403, text="private"),
    httpx.Response(302, headers={"location": "https://example.invalid/"}), httpx.Response(500, text="private"),
    httpx.ReadTimeout("private"), httpx.ConnectError("private"),
])
def test_failed_check_never_unlocks_or_leaks_provider_data(monkeypatch, response):
    client, repo = _client(monkeypatch)
    _http(monkeypatch, response)
    with pytest.raises(LLMSettingsError) as failure:
        asyncio.run(client.refresh_balance(actor="admin"))
    assert "private" not in str(failure.value) and client.public_status()["balance_blocked"]
    repo.record_balance_change.assert_not_called()


def test_automatic_recovery_stops_polling_and_does_not_replay(monkeypatch):
    client, repo = _client(monkeypatch)
    probe = AsyncMock(return_value=AVAILABLE)
    monkeypatch.setattr(llm_client, "check_deepseek_balance", probe)
    call = AsyncMock(return_value={"content": "ok"})
    monkeypatch.setattr(client, "_call", call)
    asyncio.run(client.recover_balance())
    asyncio.run(client.recover_balance())
    probe.assert_awaited_once_with(CONFIG)
    call.assert_not_called()
    assert client.public_status()["health"] == "ready"
    assert repo.record_balance_change.call_args.kwargs == {"actor": "system", "blocked": False}
    assert asyncio.run(client.chat([]))["content"] == "ok"
    assert asyncio.run(client.refresh_balance(actor="admin"))["changed"] is False
    assert probe.await_count == 2 and repo.record_balance_change.call_count == 1


def test_pauses_on_empty_balance_and_preserves_other_errors(monkeypatch):
    client, repo = _client(monkeypatch, blocked=False)
    client._last_error = "unrelated failure"
    probe = AsyncMock(side_effect=[{"available": False, "totals": {"CNY": "0.00"}}, AVAILABLE])
    monkeypatch.setattr(llm_client, "check_deepseek_balance", probe)
    assert asyncio.run(client.refresh_balance(actor="admin"))["changed"]
    with pytest.raises(ModelBalanceError) as error:
        asyncio.run(client.chat([]))
    assert not error.value.attempted
    assert asyncio.run(client.refresh_balance(actor="admin"))["changed"]
    assert not client.public_status()["balance_blocked"] and client.public_status()["health"] == "error"
    assert [c.kwargs["blocked"] for c in repo.record_balance_change.call_args_list] == [True, False]


def test_uncommitted_recovery_stays_blocked(monkeypatch):
    client, repo = _client(monkeypatch)
    repo.record_balance_change.side_effect = RuntimeError("private")
    monkeypatch.setattr(llm_client, "check_deepseek_balance", AsyncMock(return_value=AVAILABLE))
    with pytest.raises(LLMSettingsError, match="未能保存"):
        asyncio.run(client.refresh_balance(actor="admin"))
    assert client.public_status()["balance_blocked"]


def test_reactivation_and_other_providers_reject_stale_balance(monkeypatch):
    client, repo = _client(monkeypatch)

    async def replace(_config):
        repo.runtime_descriptor.return_value = ({"provider": "glm", "model_id": "other", "config_version_id": 10,
                                                 "balance_blocked": True}, True)
        await client.reload_config()
        return AVAILABLE

    probe = AsyncMock(side_effect=replace)
    monkeypatch.setattr(llm_client, "check_deepseek_balance", probe)
    with pytest.raises(LLMSettingsError, match="已改变"):
        asyncio.run(client.refresh_balance(actor="admin"))
    assert asyncio.run(client.refresh_balance(actor="admin")) == {"checked": False}
    assert client.public_status()["balance_blocked"]
    repo.record_balance_change.assert_not_called()
    probe.assert_awaited_once()


def test_late_check_does_not_override_a_new_402(monkeypatch):
    client, repo = _client(monkeypatch, blocked=False)
    error = RuntimeError()
    error.status_code = 402
    monkeypatch.setattr(client, "_call", AsyncMock(side_effect=error))

    async def declined(_config):
        with pytest.raises(ModelBalanceError):
            await client.chat([])
        return AVAILABLE

    monkeypatch.setattr(llm_client, "check_deepseek_balance", declined)
    with pytest.raises(LLMSettingsError, match="已改变"):
        asyncio.run(client.refresh_balance(actor="admin"))
    assert client.public_status()["balance_blocked"]
    assert repo.record_balance_change.call_count == 1 and repo.record_balance_change.call_args.kwargs["blocked"]


def test_balance_route_uses_only_verified_super_admin(monkeypatch):
    from types import SimpleNamespace

    import main

    check = AsyncMock(return_value={"checked": False})
    monkeypatch.setattr(main, "agent_core", SimpleNamespace(llm=SimpleNamespace(refresh_balance=check)))
    principal = {"actor_type": "console_admin", "actor_id": "17", "roles": ["admin"],
                 "display_name": "test", "authenticated_by": "mysql_admin_session"}
    request = SimpleNamespace(state=SimpleNamespace(console_principal=principal))
    with pytest.raises(main.OrchestrationError, match="超级管理员"):
        asyncio.run(main.internal_refresh_llm_balance(request))
    check.assert_not_called()
    principal["roles"] = ["super_admin"]
    assert asyncio.run(main.internal_refresh_llm_balance(request))["data"] == {"checked": False}
    check.assert_awaited_once_with(actor="17")


@pytest.mark.parametrize("held", (True, False))
def test_automatic_monitor_respects_release_hold(monkeypatch, held):
    from types import SimpleNamespace

    import main

    check = AsyncMock()
    sleep = AsyncMock(side_effect=asyncio.CancelledError)
    monkeypatch.setattr(main, "agent_core", SimpleNamespace(llm=SimpleNamespace(recover_balance=check)))
    monkeypatch.setattr(main, "scheduler_release_hold_requested", lambda: held)
    monkeypatch.setattr(main.asyncio, "sleep", sleep)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(main._monitor_llm_balance())
    sleep.assert_awaited_once_with(60)
    assert check.await_count == int(not held)
