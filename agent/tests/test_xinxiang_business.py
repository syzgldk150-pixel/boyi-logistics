"""新湘对账的只读接口。只使用虚构账号和模拟的韵达响应。"""
import asyncio
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
import requests

from agent.automation_plugins.direct_invocation import DirectPluginInvocationService
from agent.identity_access import authorize_console_request
from agent.orchestration.models import OrchestrationError
from agent.tms_runtime.direct_business import DirectBusinessError
from agent.tms_runtime.errors import TMSAuthStateError
from business_composition import build_business_service
from console.services.business_calls import call_business
from plugin_core_adapters import xinxiang_query
from shared.identity_routes import console_permission


OPERATION = "xinxiang-reconciliation"
ENDPOINT = f"/internal/v1/mcp/business/{OPERATION}"
ADMIN = {"actor_type": "console_admin", "actor_id": "17", "roles": ["admin"], "authenticated_by": "mysql_admin_session"}
DAY = "2026-01-08"
PARAMS = {"target_date": DAY}
BINDING = {"account_id": "fixture-yunda", "system": "yunda", "account_purpose": "general",
           "session_profile": "test-profile"}


@pytest.fixture
def source(monkeypatch):
    lifecycle = DirectPluginInvocationService(object(), SimpleNamespace(), None, release_hold_provider=lambda: False)
    service = build_business_service(catalog=None, plugin_catalog=None, invocations=lifecycle)
    manager = Mock()
    manager.list_accounts.return_value = [{**BINDING, "is_active": True, "is_default": True}]
    manager.require_active_binding_descriptor.return_value = BINDING
    monkeypatch.setattr(xinxiang_query.account_manager, "get_account_manager", lambda: manager)
    session, read = Mock(), Mock(return_value={"date": DAY, "rows": [], "errors": []})
    connect = Mock(return_value=session)
    monkeypatch.setattr(xinxiang_query, "source_session", connect)
    monkeypatch.setattr(xinxiang_query, "query_xinxiang_day", read)

    def invoke(params=PARAMS, *, principal=ADMIN):
        return asyncio.run(service.invoke(OPERATION, params, principal=principal, request_id=str(uuid4()), timeout_sec=600))

    return SimpleNamespace(invoke=invoke, lifecycle=lifecycle, manager=manager, session=session, connect=connect, read=read)


def test_finance_view_is_required_at_both_boundaries():
    for path in ("/modules/finance/xinxiang", "/finance/xinxiang/query",
                 "/finance/xinxiang/progress", "/finance/xinxiang/export"):
        assert console_permission("GET", path) == "finance:view"
    access = SimpleNamespace(allows=lambda actor, permission: permission == "finance:view")
    authorize_console_request(access, None, ADMIN, "POST", ENDPOINT)
    with pytest.raises(OrchestrationError) as failure:
        authorize_console_request(SimpleNamespace(allows=lambda *_: False), None, ADMIN, "POST", ENDPOINT)
    assert failure.value.code == "IDENTITY_PERMISSION_DENIED"


def test_console_sends_only_the_date_and_requires_a_real_admin(source):
    app = SimpleNamespace(settings=SimpleNamespace(agent_timeout_seconds=30),
                          _normalize_browser_request_uuid=lambda _: "", _agent_request=Mock())
    assert call_business(app, OPERATION, PARAMS, trusted_context={})["status"] == 403
    app._agent_request.assert_not_called()
    call_business(app, OPERATION, PARAMS, trusted_context={"_console_principal": ADMIN}, timeout_sec=600)
    args, kwargs = app._agent_request.call_args
    assert args == ("POST", ENDPOINT)
    assert kwargs["timeout"] == 615 and kwargs["console_principal"] == ADMIN
    assert kwargs["payload"]["timeout_sec"] == 600 and kwargs["payload"]["params"] == PARAMS
    with pytest.raises(DirectBusinessError) as failure:
        source.invoke(principal={})
    assert failure.value.code == "TRUSTED_CONSOLE_ACTOR_REQUIRED"
    source.manager.list_accounts.assert_not_called()


@pytest.mark.parametrize("params", [{}, {"target_date": None}, {"target_date": "2026-02-29"},
                                    {"target_date": "2026-01-01 00:00:00"}, {**PARAMS, "account_id": "user-choice"},
                                    {**PARAMS, "picker": "other"}, {**PARAMS, "sync_nas": True}])
def test_rejects_bad_dates_and_unauthorized_overrides_before_account_lookup(source, params):
    with pytest.raises(DirectBusinessError) as failure:
        source.invoke(params)
    assert failure.value.code == "INVALID_BUSINESS_INPUT"
    source.manager.list_accounts.assert_not_called()


def test_read_is_bound_to_one_account_and_always_closed(source):
    def read(day, *, session):
        assert day == DAY and session is source.session
        with pytest.raises(OrchestrationError) as failure:
            source.lifecycle.begin_credentials_change(BINDING["account_id"])
        assert failure.value.code == "ACCOUNT_EXECUTION_BUSY"
        return {"date": DAY, "rows": [{"运单编号": "TEST-A"}], "errors": ["另一来源待核实"]}

    source.read.side_effect = read
    result = source.invoke()
    assert result == {"ok": True, "data": {"date": DAY, "account_id": BINDING["account_id"],
                                            "rows": [{"运单编号": "TEST-A"}],
                                            "errors": ["另一来源待核实"]}, "error": None}
    source.connect.assert_called_once_with(BINDING)
    source.session.close.assert_called_once_with()
    assert not source.lifecycle.release_counts()


@pytest.mark.parametrize("count", [0, 2])
def test_missing_or_ambiguous_default_account_cannot_produce_an_empty_bill(source, count):
    source.manager.list_accounts.return_value *= count
    with pytest.raises(DirectBusinessError) as failure:
        source.invoke()
    assert failure.value.code == "WAYBILL_ACCOUNT_BINDING_UNAVAILABLE"
    source.connect.assert_not_called()


def test_existing_yunda_account_without_explicit_purpose_is_general(source, monkeypatch):
    manager_type = xinxiang_query.account_manager.AutomationAccountManager
    manager = manager_type.__new__(manager_type)
    # Exercise real public-account and binding normalization without opening any account files.
    manager._load_accounts = lambda: [{"account_id": "fixture-yunda", "system": "yunda", "name": "测试网点",
                                       "is_default": True, "session_profile": "fixture_yunda"}]
    monkeypatch.setattr(xinxiang_query.account_manager, "get_account_manager", lambda: manager)
    assert source.invoke()["ok"] is True
    source.connect.assert_called_once_with({**BINDING, "session_profile": "fixture_yunda"})


def test_busy_or_wrong_account_cannot_be_used(source):
    release = source.lifecycle.begin_credentials_change(BINDING["account_id"])
    try:
        with pytest.raises(DirectBusinessError) as failure:
            source.invoke()
        assert failure.value.code == "ACCOUNT_EXECUTION_BUSY"
    finally:
        release()
    source.manager.require_active_binding_descriptor.return_value = {**BINDING, "system": "ronghui"}
    with pytest.raises(DirectBusinessError) as failure:
        source.invoke()
    assert failure.value.code == "WAYBILL_ACCOUNT_BINDING_MISMATCH"
    source.connect.assert_not_called()


def test_an_empty_day_is_distinguished_from_a_failed_query(source):
    assert source.invoke() == {"ok": True, "data": {"date": DAY, "account_id": BINDING["account_id"],
                                                     "rows": [], "errors": []}, "error": None}
    assert "account_id" not in source.read.return_value


@pytest.mark.parametrize("change", ["profile", "default"])
def test_change_of_binding_or_default_during_read_blocks_day_result(source, change):
    def read(day, *, session):
        if change == "default":
            # The original account remains valid, but no longer represents this feed.
            source.manager.list_accounts.return_value = [
                {**BINDING, "account_id": "other-yunda", "is_default": True, "is_active": True}]
            source.manager.require_active_binding_descriptor.side_effect = lambda key: {**BINDING, "account_id": key}
        else:
            source.manager.require_active_binding_descriptor.return_value = {**BINDING, "session_profile": "other"}
        return {"date": day, "rows": [{"运单编号": "TEST-A"}], "errors": []}

    source.read.side_effect = read
    with pytest.raises(DirectBusinessError) as failure:
        source.invoke()
    assert failure.value.code == "WAYBILL_ACCOUNT_BINDING_MISMATCH"
    source.session.close.assert_called_once_with()
    assert not source.lifecycle.release_counts()


@pytest.mark.parametrize("result", [None, {"date": DAY, "rows": []},
                                    {"date": "2026-01-09", "rows": [], "errors": []},
                                    {"date": DAY, "rows": ["invalid"], "errors": []},
                                    {"date": DAY, "rows": [], "errors": [], "account_id": "untrusted"},
                                    {"date": DAY, "rows": [], "errors": [""]}])
def test_rejects_incomplete_day_result(source, result):
    source.read.return_value = result
    with pytest.raises(DirectBusinessError) as failure:
        source.invoke()
    assert failure.value.code == "INVALID_BUSINESS_RESPONSE"
    source.session.close.assert_called_once_with()


@pytest.mark.parametrize("failure,code", [
    (TMSAuthStateError("AUTH_REQUIRED", "fixture detail"), "BLOCKED_LOGIN"),
    (requests.Timeout("fixture detail"), "XINXIANG_QUERY_TIMEOUT"),
    (TimeoutError("fixture detail"), "XINXIANG_QUERY_TIMEOUT"),
    (RuntimeError("fixture detail"), "XINXIANG_QUERY_FAILED"),
    (requests.ConnectionError("fixture detail"), "PLATFORM_UNREACHABLE"),
    (ValueError("fixture detail"), "PLATFORM_DATA_INVALID"),
])
def test_platform_error_does_not_leak_response_or_publish_data(source, failure, code):
    source.read.side_effect = failure
    with pytest.raises(DirectBusinessError) as exc:
        source.invoke()
    assert exc.value.code == code and "fixture detail" not in str(exc.value)
    source.session.close.assert_called_once_with()
    assert not source.lifecycle.release_counts()
