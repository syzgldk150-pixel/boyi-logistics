"""No live accounts. Exercise MCP against the real Direct dispatcher with in-memory adapters."""
import asyncio
from contextlib import contextmanager
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from agent.automation_plugins.direct_invocation import DirectPluginInvocationService
from agent.boyi_mcp.queries import TOOLS, execute
from agent.tool_registry import ToolRegistry
from business_composition import build_business_service
from agent.tms_runtime.direct_business import DirectBusinessError, DirectBusinessService
from agent.tms_runtime import account_manager, platform_waybill_print, receipts_query, waybill_photos
from agent.tms_runtime.scripts import best_waybill_tracking, ronghui_tms_tracking, yunda_waybill_tracking

_ACTOR = {"actor_id": "mock-operator", "roles": ["admin"]}
_RH = {"platform": "ronghui", "waybill_no": "R90000000001"}
_YD = {"platform": "yunda", "waybill_no": "310000001"}
_BEST = {"platform": "best", "waybill_no": "8200000001"}
_DATES = {**_RH, "direction": "send", "date_from": "2026-12-15", "date_to": "2026-12-21"}
_SCAN = {"scan_time": "2026-12-21 10:05:00", "scan_station": "试验网点", "status": "签收", "scan_type": "签收",
         "description": "不可回显", "contact": "不可回显", "scan_user": "不可回显"}


def _run(name, params, business, **kwargs):
    return asyncio.run(execute(name, params, business=business, principal=_ACTOR, **kwargs))


def _result(data):
    return SimpleNamespace(invoke=AsyncMock(return_value={"ok": True, "data": data, "error": None}))


def _payload(target):
    number = target["waybill_no"]
    if target == _RH:
        return ronghui_tms_tracking.build_tracking_result(
            tracking_number=number, route_rows=[_SCAN], detail_row=None, child_rows=[])
    if target == _YD:
        return yunda_waybill_tracking._result_from_payload({"route_rows": [_SCAN]}, number)
    return best_waybill_tracking.build_tracking_result({"voList": [{
        "code": number, "transOrderVo": {"code": number, "acceptPhone": "不可回显", "paymentFee": "不可回显"},
        "scanList": [{"code": number, "scanCode": number, "scanTypeName": "签收",
                      "scanDate": _SCAN["scan_time"], "scanSiteName": _SCAN["scan_station"]}]}]}, number)


@pytest.mark.parametrize("target", [_RH, _YD, _BEST])
def test_tracking_real_direct_with_platform_builders(target):
    async def call_read(*, operation, handler, account_ids):
        assert operation == "tracking_query" and not account_ids
        return await handler()

    async def target_executor(operation, req, **kwargs):
        assert operation == "tracking_query" and kwargs["read_lifecycle"] is lifecycle
        assert req.params == {"provider": target["platform"], "tracking_number": target["waybill_no"],
                              "decrypt_masked": False}
        return 200, {"ok": True, "data": _payload(target)}

    lifecycle = SimpleNamespace(call_read=call_read)
    registry = MagicMock()
    registry.get_tool.return_value = {"permissions": {"required_roles": ["admin"]}}
    business = DirectBusinessService(registry=registry, invocation_service=lifecycle, target_executor=target_executor)
    result = _run("query_tracking", target, business)
    assert result == {**target, "latest_status": "签收", "scan_count": 1, "data_status": "ok",
                      "scans": [{"time": _SCAN["scan_time"], "station": "试验网点", "status": "签收"}]}
    registry.validate_input.assert_called_once()


def test_tracking_no_match_no_scans_and_mismatched_ids():
    miss = best_waybill_tracking.build_tracking_result({"voList": []}, _BEST["waybill_no"])
    assert _run("query_tracking", _BEST, _result(miss))["data_status"] == "no_data"
    no_scans = yunda_waybill_tracking._result_from_payload({"route_rows": []}, _YD["waybill_no"])
    assert _run("query_tracking", _YD, _result(no_scans))["data_status"] == "no_scans"
    for update in ({"tracking_number": "310000002"}, {"type": "ronghui_tms"},
                   {"summary": {"route_count": 2}}, {"route_rows": None}):
        with pytest.raises(ValueError, match="响应"):
            _run("query_tracking", _YD, _result({**_payload(_YD), **update}))


@pytest.mark.parametrize("name,params", [
    ("platform-waybill-print-log", _YD), ("receipts-audit", _RH), ("query_receipts", {**_DATES, "page": True}),
    ("query_receipts", {**_DATES, "date_to": "2026-12-22"}), ("query_receipts", {**_DATES, "date_to": "2026-12-01"}),
    ("query_receipts", {**_DATES, "date_to": "2026-02-30"}), ("query_receipts", {**_DATES, "platform": "best"}),
    ("query_receipts", {**_DATES, "platform": "yunda", "direction": "receive"}),
    ("query_tracking", {**_BEST, "account_id": "override"}), ("query_tracking", {**_RH, "platform": "yunda"}),
    ("query_tracking", {**_RH, "waybill_no": "https://example.invalid/"}), ("query_tracking", {"platform": "best"}),
    ("query_delivery_photos", _BEST), ("inspect_print_label", _BEST), ("inspect_print_label", {**_RH, "open_date": ""}),
])
def test_invalid_or_unavailable_input_never_dispatches(name, params):
    business = _result(None)
    with pytest.raises(ValueError):
        _run(name, params, business)
    business.invoke.assert_not_called()


def test_closed_tool_contracts_and_no_privilege_creation():
    assert {tool["name"] for tool in TOOLS} == {
        "query_tracking", "query_receipts", "query_delivery_photos", "inspect_print_label"}
    for tool in TOOLS:
        assert tool["inputSchema"]["additionalProperties"] is False
        assert not {"actor_id", "roles", "account_id", "url", "session_profile"} & tool["inputSchema"]["properties"].keys()
    business = _result(None)
    with pytest.raises(ValueError, match="权限"):
        asyncio.run(execute("query_tracking", _RH, business=business, principal={"actor_id": "x", "roles": []}))
    business.invoke.assert_not_called()


def test_receipts_pagination_scope_and_strict_projection():
    record = {**_RH, "direction": "send", "receipt_no": "RC001", "photo_count": 0, "receipt_status": "已返单",
              "audit_status": "待客方审核", "signed_confirmed": "已签收", "attachments": ["不可回显"],
              "raw_payload": {"details": "不可回显"}}
    data = {"complete": True, "pagination": {"page": 2, "page_size": 20, "total": 21}, "rows": [record]}
    business = _result(data)
    result = _run("query_receipts", {**_DATES, "page": 2}, business)
    expected = {**_DATES, "page": 2, "page_size": 20}
    expected["exact_waybill_no"] = expected.pop("waybill_no")
    assert business.invoke.call_args.args == ("receipts-query", expected)
    assert result["rows"] == [{**_RH, "direction": "send", "receipt_no": "RC001", "photo_count": 0,
                               "receipt_status": "已返单", "audit_status": "待客方审核", "signed_confirmed": "已签收"}]
    assert result["total"] == 21 and not result["has_next"] and not result["complete"]
    for bad in ({"complete": False}, {"rows": []}, {"rows": [{**record, "platform": "yunda"}]},
                {"rows": [{**record, "photo_count": None}]}, {"rows": [{**record, "waybill_no": "R90000000002"}]}):
        with pytest.raises(ValueError, match="响应"):
            _run("query_receipts", {**_DATES, "page": 2}, _result({**data, **bad}))


def test_delivery_photos_preserves_partial_failure_and_excludes_links():
    result = _run("query_delivery_photos", _YD, _result({
        **_YD, "sign_photos": ["不可回显"], "receipt_photos": [], "receipt_error": "不可回显"}))
    assert result["sign_photo_count"] == 1 and result["receipt_photo_count"] is None
    assert result["data_status"] == "partial" and "不可回显" not in str(result)
    with pytest.raises(ValueError):
        _run("query_delivery_photos", _YD, _result({**_RH, "sign_photos": [], "receipt_photos": []}))


@contextmanager
def _connection(rows, target=_YD):
    connection = MagicMock()
    cursor = connection.cursor.return_value.__enter__.return_value
    cursor.fetchall.return_value = rows
    yield connection
    sql, params = cursor.execute.call_args.args
    assert "SELECT waybill_no" in sql and "LIMIT 2" in sql and f"{target['platform']}_waybills" in sql
    assert params == (target["platform"], target["waybill_no"])


def test_label_reads_unique_binding_without_printing_or_leaking_content():
    row = {"waybill_no": _YD["waybill_no"], "status": "signed", "open_date": date(2026, 12, 20),
           "source_account_id": "synchronized-account"}
    business = _result({**_YD, "calls": [["PRINT_INITA", ["不可回显"]]]})
    result = _run("inspect_print_label", _YD, business, waybill_connection=lambda: _connection([row]))
    assert result == {**_YD, "label_ready": True, "print_requested": False, "matched_count": 1,
                      "source_account_bound": True, "voided": False, "open_date": "2026-12-20"}
    assert business.invoke.call_count == 1
    assert business.invoke.call_args.args == (
        "platform-waybill-print", {**_YD, "account_id": "synchronized-account", "open_date": "2026-12-20"})
    assert business.invoke.call_args.kwargs["principal"] is _ACTOR
    for rows in ([], [row, row], [{**row, "status": "cancelled"}], [{**row, "source_account_id": ""}],
                 [{**row, "open_date": None}]):
        with pytest.raises(ValueError):
            _run("inspect_print_label", _YD, business, waybill_connection=lambda: _connection(rows))
    assert business.invoke.call_count == 1


def test_invalid_responses_and_upstream_exceptions_never_become_empty_results():
    for failure in (DirectBusinessError("BLOCKED_LOGIN", "不可回显"), RuntimeError("不可回显"), TimeoutError()):
        business = SimpleNamespace(invoke=AsyncMock(side_effect=failure))
        with pytest.raises(ValueError) as error:
            _run("query_tracking", _RH, business)
        assert "不可回显" not in str(error.value)
    for data in (None, {}, {"ok": False, "error": "不可回显"}, {"error": "不可回显"}):
        with pytest.raises(ValueError) as error:
            _run("query_tracking", _RH, _result(data))
        assert "不可回显" not in str(error.value)


@pytest.mark.parametrize("target,direction,purpose", [
    (_RH, "send", "price"), (_RH, "receive", "price"), (_YD, "send", ""),
])
def test_exact_receipt_scope_before_pagination_respects_bound_source(monkeypatch, target, direction, purpose):
    def resolve(params, *, default_system, default_purpose):
        assert params == {} and default_system == target["platform"] and default_purpose == purpose
        return {"account_id": "bound", "session_profile": "isolated"}

    def source(params, *, platform, direction):
        assert platform == target["platform"] and params["account_id"] == "bound"
        assert not {"exact_waybill_no", "q", "waybill_no"} & params.keys()
        assert params["date_from"] == _DATES["date_from"] and params["date_to"] == _DATES["date_to"]
        row = {**target, "direction": direction, "photo_count": 0, "receipt_no": "MATCH1"}
        # All unrelated rows would otherwise appear on the first page.
        rows = [{**row, "waybill_no": "999999999", "receipt_no": f"OTHER{i}"} for i in range(26)] + [row]
        return platform, direction, rows, {"total": len(rows), "fetched": len(rows)}, []

    monkeypatch.setattr(receipts_query, "resolve_account_params", resolve)
    monkeypatch.setattr(receipts_query.receipts_sync, "_fetch_source", source)

    async def call_read(*, operation, handler, account_ids):
        return await handler()

    lifecycle = SimpleNamespace(call_read=call_read)
    business = DirectBusinessService(registry=None, invocation_service=lifecycle)
    business.register_read("receipts-query", lambda params, timeout_sec: receipts_query.query_receipts_async(
        params, timeout_sec, read_lifecycle=lifecycle))
    result = _run("query_receipts", {**_DATES, **target, "direction": direction}, business)
    assert result["complete"] and not result["has_next"] and result["total"] == len(result["rows"]) == 1
    assert result["rows"][0]["waybill_no"] == target["waybill_no"]
    assert result["rows"][0]["receipt_no"] == "MATCH1" and "OTHER" not in str(result)


def test_exact_receipts_forbid_broad_ambiguous_or_incomplete_lookup(monkeypatch):
    params = {**_DATES}
    params["exact_waybill_no"] = params.pop("waybill_no")
    monkeypatch.setattr(receipts_query, "resolve_account_params", lambda *a, **kw: {})
    for bad in ({"q": "search"}, {"platform": "all"}, {"exact_waybill_no": ""},
                {"exact_waybill_no": _RH["waybill_no"] + "0001"}):
        with pytest.raises(DirectBusinessError, match="精确"):
            receipts_query.query_receipts({**params, **bad}, read_source_boundary=lambda *a: pytest.fail("no read"))
    row = {**_RH, "receipt_no": "TEST", "direction": "send"}
    for bad in ({"direction": "receive"}, {"platform": "yunda"}, {"waybill_no": ""}):
        with pytest.raises(DirectBusinessError, match="精确"):
            receipts_query.query_receipts(params, read_source_boundary=lambda _, p, d:
                (p, d, [{**row, **bad}], {"total": 1, "fetched": 1}, []))
    empty = receipts_query.query_receipts(params, read_source_boundary=lambda _, p, d:
        (p, d, [{**row, "waybill_no": "R90000000002"}], {"total": 1, "fetched": 1}, []))
    assert empty["rows"] == [] and empty["pagination"]["total"] == 0


@pytest.mark.parametrize("target", [_RH, _YD, _BEST])
def test_tracking_dispatch_never_switches_platform_or_initiates_unmask(monkeypatch, target):
    from agent.tms_runtime import dispatch

    def resolve(params, *, default_system, default_purpose):
        assert (default_system, default_purpose) == (target["platform"], "")
        assert params["decrypt_masked"] is False
        assert not {"account_id", "session_profile", "account_purpose"} & params.keys()
        return {**params, "account_id": "bound", "session_profile": "isolated"}

    monkeypatch.setattr(dispatch, "resolve_account_params", resolve)
    monkeypatch.setattr(dispatch, "_load_callable", lambda _: lambda params: _payload(target))

    async def call_read(*, operation, handler, account_ids):
        assert account_ids == (("bound",) if operation == "tms.tracking_query" else ())
        return await handler()

    registry = MagicMock()
    registry.get_tool.return_value = {"permissions": {"required_roles": ["admin"]}}
    business = DirectBusinessService(registry=registry, invocation_service=SimpleNamespace(call_read=call_read))
    assert _run("query_tracking", target, business)["platform"] == target["platform"]


@pytest.fixture(scope="module")
def real_registry():
    return ToolRegistry()


@pytest.fixture
def composed(monkeypatch, real_registry):
    """Production Direct service, registry, account resolution and lifecycle; no source I/O."""
    class IsolatedAccounts(account_manager.AutomationAccountManager):
        def __init__(self):
            # Skip filesystem setup and any migration of saved sessions.
            self.rows = [
                {"system": platform, "account_id": platform + "_" + role, "is_active": True,
                 "account_purpose": "price" if role == "price" else "general",
                 "session_profile": platform + "_" + role, "is_default": role != "sync"}
                for platform in ("ronghui", "yunda", "best")
                for role in (("sync", "general", "price") if platform == "ronghui" else ("sync", "general"))
            ]

        def _load_accounts(self):
            return self.rows

        def private_credentials(self, account_id):
            pytest.fail("MCP must use an isolated session, never load credentials")

    monkeypatch.setattr(account_manager, "_ACCOUNT_MANAGER", IsolatedAccounts())
    invocations = DirectPluginInvocationService(object(), SimpleNamespace(), None, release_hold_provider=lambda: False)
    return build_business_service(catalog=real_registry, plugin_catalog=None, invocations=invocations)


@pytest.mark.parametrize("target", [_RH, _YD, _BEST])
def test_production_direct_tracking_registry_and_dispatch(composed, target, monkeypatch):
    from agent.tms_runtime.scripts import tracking_query

    check = MagicMock(wraps=composed.registry.validate_input)
    monkeypatch.setattr(composed.registry, "validate_input", check)
    provider = target["platform"]
    modules = {"best": best_waybill_tracking, "ronghui": ronghui_tms_tracking, "yunda": yunda_waybill_tracking}
    for platform, module in modules.items():
        monkeypatch.setattr(module, "run_once", lambda params: pytest.fail("wrong platform"))

    def read(params):
        assert params == {"tracking_number": target["waybill_no"], "provider": provider, "decrypt_masked": False,
                          "account_id": provider + "_general", "session_profile": provider + "_general"}
        return _payload(target)

    monkeypatch.setattr(modules[provider], "run_once", read)
    assert tracking_query.detect_tracking_provider(target["waybill_no"], provider) == provider
    result = _run("query_tracking", target, composed)
    assert result["latest_status"] == "签收"
    check.assert_called_once_with("tms_query", {"endpoint": "/tracking_query", "params": {
        "tracking_number": target["waybill_no"], "provider": provider, "decrypt_masked": False}})


@pytest.mark.parametrize("target", [_RH, _YD])
def test_production_direct_receipt_and_photos_use_same_provider_and_purpose(composed, target, monkeypatch):
    platform = target["platform"]
    profile = "ronghui_price" if platform == "ronghui" else "yunda_general"

    def source(params, *, platform, direction):
        assert params["session_profile"] == params["account_id"] == profile
        assert platform == target["platform"] and direction == "send"
        assert not {"q", "exact_waybill_no", "waybill_no"} & params.keys()
        records = [{**target, "direction": direction, "photo_count": 1, "receipt_no": "RC001"}]
        return platform, direction, records, {"total": 1, "fetched": 1}, []

    def photos(waybill_no, *, timeout_sec, **kwargs):
        assert waybill_no == target["waybill_no"] and 0 < timeout_sec <= 30
        if platform == "ronghui":
            assert kwargs == {"session_profile": profile}
        else:
            assert kwargs == {"account": {"account_id": profile, "session_profile": profile}}
        return {"sign_photos": [], "receipt_photos": ["不可回显"]}

    monkeypatch.setattr(receipts_query.receipts_sync, "_fetch_source", source)
    monkeypatch.setattr(waybill_photos, "_yunda_photos", photos)
    monkeypatch.setattr(waybill_photos, "_ronghui_photos", photos)
    assert _run("query_receipts", {**_DATES, **target}, composed)["total"] == 1
    result = _run("query_delivery_photos", target, composed)
    assert result["receipt_photo_count"] == 1 and result["sign_photo_count"] == 0
    assert "不可回显" not in str(result)


@pytest.mark.parametrize("target", [_RH, _YD])
def test_production_direct_label_uses_sync_binding_and_blocks_wrong_system(composed, target, monkeypatch):
    platform = target["platform"]
    row = {**target, "status": "in_transit", "source_account_id": platform + "_sync", "open_date": date(2026, 12, 15)}

    def label(session_profile, waybill_no, *args, timeout_sec):
        assert waybill_no == target["waybill_no"] and session_profile == row["source_account_id"]
        assert args == ((row["open_date"],) if platform == "yunda" else ())
        return {"calls": [["PRINT_INITA", ["不可回显"]]]}

    monkeypatch.setattr(platform_waybill_print, "yunda_label", label)
    monkeypatch.setattr(platform_waybill_print, "ronghui_label", label)
    result = _run("inspect_print_label", target, composed, waybill_connection=lambda: _connection([row], target))
    assert result["label_ready"] and not result["print_requested"]
    assert "不可回显" not in str(result)
    row["source_account_id"] = "best_sync"
    with pytest.raises(ValueError):
        _run("inspect_print_label", target, composed, waybill_connection=lambda: _connection([row], target))
