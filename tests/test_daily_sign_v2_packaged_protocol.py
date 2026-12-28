"""Real isolated package + real MySQL, with deterministic platform test servers."""
from copy import deepcopy
import base64
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
import os
import pytest
from contextlib import asynccontextmanager
from unittest.mock import Mock

from agent.automation_plugins.connector_registry import ConnectorRegistry
from agent.automation_plugins.core_adapter import CoreBrokerInvocationContext
from agent.automation_plugins.daily_sign_connectors_v2 import build_daily_sign_connectors
from plugin_core_adapters.daily_sign_ports import build_daily_sign_port_handlers
from tests.direct_invocation_fixture import direct_repository  # noqa: F401
from tests.service_v2_production_protocol_support import PackagedConnectorHost
from tools import daily_sign_store as store
from service_v2_plugins.sync_daily_should_sign_v2.payload.business.daily_sign_sync_tool import SHEET_HEADERS
from tests.daily_sign_format_fixture import SheetFormats
from shared.driver_publication import load_publication
from tests.driver_publication_fixture import publish_driver_sheet


@pytest.mark.parametrize("resource_busy", [True, False])
def test_packaged_start_rejection_is_not_an_unknown_write(tmp_path, monkeypatch, resource_busy):
    from agent.automation_plugins.broker import LocalBrokerCapabilityIssuer
    from agent.orchestration.models import OrchestrationError

    start = Mock(side_effect=RuntimeError("acknowledgement lost"))
    accounts, resources = BoundAccounts(), BoundResources()
    ports = build_daily_sign_port_handlers(
        account_manager=accounts, store=SimpleNamespace(start_sync_run=start),
        resource_reader=resources.read,
    )
    registry = ConnectorRegistry(build_daily_sign_connectors(ports))
    context = CoreBrokerInvocationContext(
        automation_id="isolated-daily-sign", plugin_version="2.0.4",
        tool_name="sync_daily_should_sign_v2", operation="service.invoke", action="run", role="__system__",
        account_bindings={"daily_sign_r13": ("test-r13",), "daily_sign_tms": ("test-tms",)},
        resource_bindings={"daily_sign_sheet": "test-sheet", "daily_sign_bitable": "test-bitable"},
    )
    if resource_busy:
        original_init = LocalBrokerCapabilityIssuer.__init__

        @asynccontextmanager
        async def reject_before_write(_prepared, **_resolved):
            raise OrchestrationError("EXECUTION_RESOURCE_BUSY", "Resource is in use")
            yield  # pragma: no cover

        def issuer_init(self, *args, **kwargs):
            original_init(self, *args, **kwargs)
            self.host_operation_guard = reject_before_write

        monkeypatch.setattr(LocalBrokerCapabilityIssuer, "__init__", issuer_init)
    host = PackagedConnectorHost(tmp_path, "sync_daily_should_sign_v2", registry, context,
                                 account_resolver=accounts, resource_resolver=resources)
    result = host.execute({}, operation="run")
    assert result["status"] == "FAILED", result
    assert result["error"]["code"] == ("EXECUTION_RESOURCE_BUSY" if resource_busy else "WRITE_OUTCOME_UNKNOWN"), result
    if resource_busy:
        start.assert_not_called()
        assert not host.receipts
    else:
        start.assert_called_once()
        assert len(host.receipts) == 1


class BoundAccounts:
    def require_active_binding_descriptor(self, account_id, allowed_systems=None):
        system = {"test-r13":"r13", "test-tms":"ronghui"}[account_id]
        assert allowed_systems is None or system in allowed_systems
        return {"account_id":account_id, "system":system}

    def resolve_role_account_params(self, values, **_):
        assert values["r13_account_id"] == "test-r13"
        return values


class BoundResources:
    def require_active(self, *, resource_id, allowed_kinds):
        kind = {"test-sheet":"feishu_sheet", "test-bitable":"feishu_bitable"}[resource_id]
        assert kind in allowed_kinds
        return {"resource_id":resource_id, "kind":kind}

    def read(self, resource_id, *, kind, fields):
        self.require_active(resource_id=resource_id, allowed_kinds=[kind])
        values = {"spreadsheet_token":"test-sheet-target", "range":"test-sheet-tab!A2:L10"} if kind == "feishu_sheet" else {"base_token":"test-base", "table_id":"test-table"}
        assert all(field in values for field in fields)
        return values


class FeishuTables:
    def __init__(self, *, corrupt=False):
        self.records = []
        self.sheet = [list(SHEET_HEADERS)] + [[""]*12 for _ in range(9)]
        self.calls = []
        self.corrupt = corrupt
        self.formats = SheetFormats()

    def __call__(self, name, values):
        self.calls.append(name)
        if name in {"read_sheet_formats", "write_sheet_format"}:
            return self.formats(name, values)
        if name == "list_fields":
            return {"items":[{"field_id":f"field-{index}", "field_name":field, "type":2 if field in {"货物件数", "到货件数"} else 1} for index, field in enumerate(SHEET_HEADERS)]}
        if name == "list_records":
            items = [{**deepcopy(row), "data": list(row["fields"].values())} for row in self.records]
            return {"ok":True, "identity":"bot", "items":items,
                "data":{"items":items, "has_more":False, "query_context":{"revision":{"id":"test"}}}}
        if name == "write_records":
            self.records = [{"record_id":f"record-{index}", **deepcopy(row)} for index,row in enumerate(values["records"])]
            if self.corrupt:
                self.records[0]["fields"]["到货件数"] = 999
            return {"ok":True, "written":len(self.records),
                "results":[{"result":{"data":{"record":{"fields":row["fields"]}}}} for row in self.records]}
        if name in {"read_sheet", "write_sheet", "clear_sheet"}:
            from tools.phase7_sync_common import parse_a1_range
            info = parse_a1_range(values["range"])
            assert info["sheet"] == "test-sheet-tab"
            start, end = info["start_row"]-1, info["end_row"]
            if name == "read_sheet":
                return {"ok":True, "identity":"bot", "data":{"spreadsheetToken":values["spreadsheet_token"],
                    "valueRange":{"range":values["range"], "majorDimension":"ROWS", "values":deepcopy(self.sheet[start:end])}}}
            rows = values["values"] if name == "write_sheet" else [[""]*12 for _ in range(end-start)]
            self.sheet[start:end] = deepcopy(rows)
            return {"ok":True, "range":values["range"], "results":[{"data":{"spreadsheetToken":values["spreadsheet_token"]}}]}
        raise AssertionError(f"Unexpected Feishu operation {name}")


class LegacyFeishuTables(FeishuTables):
    """An old schema and one obsolete synthetic row, isolated from all live tables."""

    def __init__(self):
        super().__init__()
        self.fields = super().__call__("list_fields", {})["items"]
        self.calls.clear()
        self.fields = [row for row in self.fields if row["field_name"] != "到货件数"]
        self.date = next(row for row in self.fields if row["field_name"] == "规划应签收时间")
        self.date["field_name"] = "R13应签收时间"
        self.records.append({"record_id": "old", "fields": {"运单编号": "R00000000000"}})

    def __call__(self, name, values):
        if name == "write_records":
            existing = self.records[:]
            result = super().__call__(name, values)
            self.records.extend(existing)
            return result
        if name not in {"list_fields", "create_field", "update_field", "delete_records"}:
            return super().__call__(name, values)
        self.calls.append(name)
        if name == "list_fields":
            return {"items": deepcopy(self.fields)}
        if name == "update_field":
            assert values["field_id"] == self.date["field_id"]
            assert values["field_name"] == "规划应签收时间"
            self.date["field_name"] = values["field_name"]
        elif name == "create_field":
            assert values["field_name"] == "到货件数" and values["type"] == 2
            self.fields.append({"field_id": "new", "field_name": values["field_name"], "type": 2})
        else:
            assert values["record_ids"] == ["old"]
            self.records = [row for row in self.records if row["record_id"] not in values["record_ids"]]
        return {"ok": True}


@pytest.mark.parametrize("failed_source", ["/get_qianshou", "/customer_service_problem", "wrong_site"])
def test_daily_sign_source_failure_verifies_only_failed_run_records(tmp_path, direct_repository, monkeypatch, failed_source):  # noqa: F811
    from agent.automation_plugins.daily_sign_failure_proof import is_verified_daily_sign_failure
    from agent.automation_plugins.execution import PluginExecutionRouter

    assert os.environ["AGENT_DB_HOST"] == "127.0.0.1" and os.environ["AGENT_DB_NAME"].endswith("_test")
    monkeypatch.setattr(store, "business_now", lambda: datetime(2026, 9, 11, 12))
    store.save_arrival_stat_snapshot(date(2026, 9, 10), [{"tracking_number": "R00021000001",
        "destination_station": "邵阳大祥S站", "expected_quantity": 3, "arrived_quantity": 2,
        "goods_name": "隔离货物", "package_type": "纸箱", "delivery_method": "派送"}])
    accounts, resources, tables = BoundAccounts(), BoundResources(), FeishuTables()
    source_calls = []

    def tms(endpoint, values):
        source_calls.append(endpoint)
        if endpoint == "/customer_service_problem" and failed_source == "wrong_site":
            return {"data": {"source_site_code": "7390004", "rows": [],
                             "stats": {"total_authoritative": True, "total": 0, "returned": 0}}}
        if endpoint == failed_source:
            return {"ok": False, "error_code": "SOURCE_QUERY_FAILED", "message": "Source query failed"}
        assert endpoint == "/get_qianshou"
        return {"data": [{"billNumberMain": "R00021000001", "isSigns": 0, "dispatchMode": "派送",
                          "planSignTime": "2026-09-11 23:59:59", "pcs": 3}]}

    ports = build_daily_sign_port_handlers(account_manager=accounts, store=store, tms=tms,
        feishu=tables, resource_reader=resources.read)
    context = CoreBrokerInvocationContext(automation_id="isolated-daily-sign", plugin_version="2.0.4",
        tool_name="sync_daily_should_sign_v2", operation="service.invoke", action="run", role="__system__",
        account_bindings={"daily_sign_r13": ("test-r13",), "daily_sign_tms": ("test-tms",)},
        resource_bindings={"daily_sign_sheet": "test-sheet", "daily_sign_bitable": "test-bitable"})
    host = PackagedConnectorHost(tmp_path, "sync_daily_should_sign_v2", ConnectorRegistry(build_daily_sign_connectors(ports)),
        context, account_resolver=accounts, resource_resolver=resources)
    result = host.execute({"days": 1, "problem_retry_attempts": 1}, operation="run")
    assert source_calls == (["/get_qianshou"] if failed_source == "/get_qianshou" else ["/get_qianshou", "/customer_service_problem"])
    expected_error = "SOURCE_SITE_MISMATCH" if failed_source == "wrong_site" else "SOURCE_QUERY_FAILED"
    assert result["status"] == "FAILED" and result["error"]["code"] == expected_error, result
    assert not tables.calls
    assert len(host.receipts) == 2
    proof = dict(plugin_id=host.manifest.plugin_id, result=result,
        started_mutating_call_count=len(host.receipts), host_call_observations=host.observations)
    assert is_verified_daily_sign_failure(**proof), host.observations
    assert host.verified_outcome.accepted is False
    assert host.verified_outcome.code == expected_error
    assert host.verification_settlements[-1]["outcome"].value == "WRITE_VERIFIED"
    router = object.__new__(PluginExecutionRouter)
    monkeypatch.setattr(router, "_observe_started_mutating_calls", lambda *_: None)
    monkeypatch.setattr(router, "_observe_host_call_observations", lambda *_: None)
    state = {"started_mutating_call_count": len(host.receipts), "host_call_observations": host.observations}
    assert router._govern_started_write_failure(host.resolved_capability, result,
        token="test", execution_state=state) == result
    for field, value in [("verified", False), ("run_id", "another-run"), ("status", "success"), ("record_count", 1)]:
        observations = deepcopy(host.observations)
        observations[-1]["result"]["value"][field] = value
        assert not is_verified_daily_sign_failure(**{**proof, "host_call_observations": observations})
    assert not is_verified_daily_sign_failure(**{**proof, "started_mutating_call_count": 3})
    assert not is_verified_daily_sign_failure(**{**proof, "plugin_id": "another-plugin"})
    assert not is_verified_daily_sign_failure(**{**proof, "host_call_observations": host.observations[:-1]})


@pytest.mark.parametrize("count,corrupt", [(514,False), (2,True), (2,False), (8,False), (3,False), (4,False), (5,False), (6,False), (7,False)])
def test_daily_sign_zip_calculates_and_publishes_verified_mysql_snapshot(tmp_path, direct_repository, monkeypatch, count, corrupt):  # noqa: F811
    assert os.environ["AGENT_DB_HOST"] == "127.0.0.1" and os.environ["AGENT_DB_NAME"].endswith("_test")
    # This UUID database belongs only to this test module. Reset its daily-sign
    # inputs between scenarios so the corruption case has no historical data.
    with store._connect() as connection, connection.cursor() as cursor:
        for table in ("daily_sign_ledger", "waybill_problem_events", "waybill_sign_events", "waybill_sign_verification_state"):
            cursor.execute(f"DELETE FROM {table}")
    monkeypatch.setattr(store, "business_now", lambda: datetime(2026,9,11,12))
    arrivals = [{"tracking_number":code, "destination_station":"邵阳大祥S站", "expected_quantity":3,
        "arrived_quantity":2, "goods_name":"隔离货物", "package_type":"纸箱", "delivery_method":"派送",
        "recipient_address":"湖南省邵阳市大祥区隔离测试路1号"} for code in (f"R{21000000+index:011d}" for index in range(1,count+1))]
    historical = count == 2 and not corrupt
    identity = base64.b64encode(b"\xff" * 16).decode()
    problem = {"external_id":identity, "waybill_no":"R00021000002", "problem_type":"少货/分批",
        "registered_at":"2026-09-10 12:00:00", "registered_site":"邵阳大祥S站", "source_direction":"registered",
        "account_id":"host-private-account", "raw":{"FILE_PATH":"/host/private/attachment"}}
    if historical:
        arrivals[0]["recipient_address"] = "/湖南省邵阳市隔离测试路1号"
        store.upsert_problem_events([{"source":"ronghui_problem:abcdef123456", "external_id":identity,
            "tracking_number":"R00021000002", "problem_type":"少货/分批",
            "registered_at":"2026-09-10 12:00:00", "upload_complete":True,
            "before_cutoff":True, "postpones_sign":False, "payload":problem}])
    manual_problem_type = {4: "客户拒收/拒付费用", 5: "客户原因要求自提", 6: "改派送地址", 7: "隔离测试新增顺延类型"}.get(count)
    if count == 7:
        # Change only the ZIP's business policy. The unchanged real Host must
        # preserve the new decision through MySQL, verification and both sinks.
        from service_v2_plugins._shared import daily_sign_package
        original = daily_sign_package.daily_sign_business_files

        def package_with_new_type(repository):
            entries = original(repository)
            key = "payload/business/daily_sign_rules.py"
            needle = b"MANUAL_POSTPONE_TYPES = frozenset({"
            assert entries[key].count(needle) == 1
            entries[key] = entries[key].replace(needle, needle + ('"' + manual_problem_type + '",').encode())
            return entries

        monkeypatch.setattr(daily_sign_package, "daily_sign_business_files", package_with_new_type)
    if manual_problem_type:
        arrivals[0]["arrived_quantity"] = 3
    store.save_arrival_stat_snapshot(date(2026,9,10), arrivals)
    # The first unsigned waybill can be absent today but retain its known count.
    store.save_arrival_stat_snapshot(date(2026,9,11), arrivals[1:] if historical else arrivals)
    source_calls = []
    # These are historical ledger inputs. The separate same-day query must never overwrite them.
    problem_rows = [problem] if historical else [
        {**problem, "external_id": f"problem-{index}", "waybill_no": row["tracking_number"]}
        for index, row in enumerate(arrivals[:80])
    ] if count == 514 else []
    if count == 3 or manual_problem_type:
        problem_rows = [{**problem, "waybill_no":"R00021000001", "registered_at":"2026-09-11 09:31:03"}]
        if manual_problem_type:
            problem_rows[0]["problem_type"] = manual_problem_type
    if not historical and problem_rows:
        store.upsert_problem_events([{
            **row, "source": "ronghui_problem:abcdef123456",
            "tracking_number": row["waybill_no"], "upload_complete": True,
            "before_cutoff": True, "postpones_sign": bool(manual_problem_type),
        } for row in problem_rows])

    def registered(number, identifier, **overrides):
        return {**problem, "waybill_no": number, "external_id": identifier,
                "registered_at": "2026-09-11 09:35:00", **overrides}

    today = []
    if count == 514:
        # The latest problem for bill 2 is from another site. Its valid local record
        # is on page 2. Bill 1 has only an unrelated local self-pickup record.
        today = [
            registered("R00021000001", "pickup", problem_type="开单为自提件"),
            registered("R00021000002", "other", registered_site="其他网点", registered_at="2026-09-11 11:30:00"),
            *(registered(row["tracking_number"], f"today-{i}") for i, row in enumerate(arrivals[2:200])),
            registered("R00021000002", "local", problem_type="预约进仓"),
        ]

    def tms(endpoint, values):
        source_calls.append(endpoint)
        if endpoint == "/customer_service_problem":
            request = values["params"]
            assert request["account_id"] == "test-tms"
            assert request["direction"] == "registered" and request["action"] == "query"
            filters = request["filters"]
            assert filters["date_from"] == filters["date_to"] == store.business_now().date().isoformat()
            assert filters["start_time"] == "00:00:00" and filters["end_time"] == "12:00:00"
            size = filters["page_size"]
            assert size == 200
            start = (filters["page"] - 1) * size
            page = today[start:start + size]
            return {"data": {"source_site_code": "7390017", "rows": page, "stats": {"total_authoritative": True, "total": len(today),
                                                       "site_hidden": 0, "returned": len(page)}}}
        if endpoint == "/get_qianshou":
            assert values["r13_account_id"] == "test-r13"
            assert values["include_history"] is True
            current = arrivals[:2] if count == 8 else arrivals
            due = "2026-01-01 23:59:59" if count == 8 else "2026-09-11 23:59:59"
            return {"data":[{"billNumberMain":row["tracking_number"],
                "planSignTime": "2026-09-12 23:59:59" if count == 514 and row is current[-2] else due,
                "isSigns":0, "problemType":"开单为自提件" if count == 514 and row is current[0] else "原页问题",
                "problemRegisterDate":"2026-09-10 12:00:00",
                "problemCause":"原页内容", "problemRegisterSite":"原页网点", "goodsName":"原页货物",
                "packTypeDesc":"纸箱", "pcs":row["expected_quantity"], "dispAddress":"原页地址",
                "dispatchMode":"自提" if count == 514 and row is current[-1] else "派送"} for row in current]}
        raise AssertionError(endpoint)

    accounts, resources = BoundAccounts(), BoundResources()
    legacy = count == 2 and not corrupt
    tables = LegacyFeishuTables() if legacy else FeishuTables(corrupt=corrupt)
    reviewed = build_daily_sign_port_handlers(account_manager=accounts, store=store, tms=tms, feishu=tables, resource_reader=resources.read)
    registry = ConnectorRegistry(build_daily_sign_connectors(reviewed))
    context = CoreBrokerInvocationContext(automation_id="isolated-daily-sign", plugin_version="2.0.0", tool_name="sync_daily_should_sign_v2",
        operation="service.invoke", action="run", role="__system__",
        account_bindings={"daily_sign_r13": ("test-r13",), "daily_sign_tms": ("test-tms",)},
        resource_bindings={"daily_sign_sheet":"test-sheet", "daily_sign_bitable":"test-bitable"})
    host = PackagedConnectorHost(tmp_path, "sync_daily_should_sign_v2", registry, context, account_resolver=accounts, resource_resolver=resources)
    arguments = {"days": 1}
    if count == 514:
        arguments.update(source_start="2026-08-01 00:00:00", source_end="2026-09-11 12:00:00")
    result = host.execute(arguments, operation="run")
    expected_calls = ["/get_qianshou"] + ["/customer_service_problem"] * (2 if count == 514 else 1)
    assert source_calls == expected_calls, result.get("error")
    def read_publication():
        with store._connect() as connection, connection.cursor() as cursor:
            return load_publication(cursor, store.business_now().replace(tzinfo=timezone(timedelta(hours=8))))

    if corrupt:
        # The ledger commit succeeded, but the write outcome is unknown, so the run remains open.
        meta, bills = read_publication()
        assert meta["state"] == "syncing" and meta["message"] and not bills
        assert result["status"] == "FAILED" and result["error"]["code"] == "WRITE_OUTCOME_UNKNOWN", result
        assert tables.calls.count("write_records") == 1
        assert "write_sheet" not in tables.calls
        assert result["meta"]["write_outcome"] == "WRITE_OUTCOME_UNKNOWN"
        return
    assert result["status"] == "SUCCESS", (result.get("error"), source_calls, tables.calls)
    assert len(tables.records) == (2 if count == 8 else count)
    if legacy:
        assert tables.calls[:4] == ["list_fields", "update_field", "create_field", "list_fields"]
        assert tables.calls.count("delete_records") == 1
        assert tables.calls.index("write_records") < tables.calls.index("delete_records") < max(
            index for index, name in enumerate(tables.calls) if name == "list_records"
        )
        assert all(row["record_id"] != "old" for row in tables.records)
    record_fields = {row["fields"]["运单编号"]: row["fields"] for row in tables.records}
    sheet_rows = {row[0]: row for row in tables.sheet[1:] if row[0]}
    assert record_fields["R00021000001"]["到货件数"] == arrivals[0]["arrived_quantity"]
    assert sheet_rows["R00021000001"][-1] == arrivals[0]["arrived_quantity"]
    state = store.load_daily_sign_state()
    assert not state["ledger"]["R00021000002"]["tms_signed"]
    assert len(state["ledger"]) == len(tables.records)
    diagnostics = result["data"]["diagnostics"]
    assert diagnostics["sheet_format_readback"]["verified"]
    assert diagnostics["sheet_format_readback"]["range"] == f"A2:L{len(tables.records)+1}"
    assert diagnostics["secondary_sources"]["status"] == "problems_only"
    assert diagnostics["problems_complete"] and not diagnostics["signs_complete"]
    assert diagnostics["problem_rows"] == len(today)
    assert len(tables.formats.rules) == 2
    by_color = {rule["properties"]["style"]["back_color"]: rule for rule in tables.formats.rules}
    assert set(by_color) == {"#F76964", "#FFFF00"}
    for rule in by_color.values():
        assert rule["properties"]["ranges"] == [f"A2:L{len(sheet_rows) + 1}"]
    red = by_color["#F76964"]
    assert diagnostics["sheet_format_readback"]["alert_rule_id"] == red["rule_id"]
    assert diagnostics["sheet_format_readback"]["alert_background_color"] == "#F76964"
    expected_red = set(sheet_rows)
    if count == 514:
        expected_red -= {r["tracking_number"] for r in arrivals[1:200]}
        expected_red -= {r["tracking_number"] for r in arrivals[-2:]}
        assert sheet_rows["R00021000001"][2] == "开单为自提件"
        assert sheet_rows["R00021000001"][10] == "派送"
        assert sheet_rows["R00021000002"][2] == "原页问题"
    assert diagnostics["alert_rows"] == diagnostics["sheet_format_readback"]["alert_count"] == len(expected_red)
    meta, published = read_publication()
    assert meta["state"] == "ready" and meta["redColor"] == "#F76964" and meta["yellowColor"] == "#FFFF00"
    assert [row["sheetCells"] for row in published.values()] == list(sheet_rows.values())
    assert {no for no, row in published.items() if row["signClass"] == "due"} == expected_red
    assert {no for no, row in published.items() if row["sheetColor"] == "red"} == expected_red
    if count == 514:
        assert published["R00021000002"]["signClass"] == "exempt"
        assert published["R00021000002"]["sheetColor"] == "yellow"
        future = published[arrivals[-2]["tracking_number"]]
        assert future["signClass"] == "future" and future["sheetColor"] == "yellow"
        assert future["sheetCells"][1] == "2026-09-12 23:59:59"
        assert published[arrivals[-1]["tracking_number"]]["signClass"] == "pickup"
    assert all(len(row) == 12 for row in sheet_rows.values())
    red_formula = red["properties"]["attrs"][0]["formula"][0].replace('"&"', '')
    assert {code for code in sheet_rows if f"|{code}|" in red_formula} == expected_red
    assert state["ledger"]["R00021000001"]["arrived_quantity"] == arrivals[0]["arrived_quantity"]
    if count == 3 or manual_problem_type:
        assert record_fields["R00021000001"]["问题件类型"] == "原页问题"
        assert sheet_rows["R00021000001"][2] == "原页问题"
        assert state["ledger"]["R00021000001"]["system_sign_due_at"] == datetime(2026,9,12,23,59,59)
        assert record_fields["R00021000003"]["规划应签收时间"] == "2026-09-11 23:59:59"
    if count == 3 and not manual_problem_type:
        assert state["ledger"]["R00021000001"]["arrival_status"] == "partial"
        assert state["ledger"]["R00021000001"]["completion_date"] is None
    if manual_problem_type:
        stored_events = state["problems"]["R00021000001"]
        assert len(stored_events) == 1
        assert stored_events[0]["problem_type"] == manual_problem_type
        assert stored_events[0]["postpones_sign"]
    if historical:
        assert state["ledger"]["R00021000001"]["recipient_address"] == "原页地址"
        assert any(row["external_id"] == identity for row in state["problems"]["R00021000002"])
    if count == 514:
        assert sum(len(rows) for rows in state["problems"].values()) == len(problem_rows)
    if count == 8:
        assert not state["sign_verifications"]
        assert diagnostics["arrival_rows"] == 4  # Two requested identities, two days each.
        assert record_fields["R00021000001"]["规划应签收时间"] == "2026-01-01 23:59:59"
        calls_before = len(tables.calls)
        second = host.execute(arguments, operation="run")
        assert second["status"] == "SUCCESS", second.get("error")
        assert source_calls == expected_calls * 2
        assert not set(tables.calls[calls_before:]) & {"write_records", "write_sheet", "clear_sheet", "write_sheet_format"}
        assert second["data"]["diagnostics"]["sheet_written"] == 0
        assert second["data"]["diagnostics"]["sheet_unchanged"] is True
        # Only the TMS data changes. The plugin must refresh existing rules without rewriting either table.
        today.append(registered("R00021000001", "new-local"))
        calls_before = len(tables.calls)
        third = host.execute(arguments, operation="run")
        assert third["status"] == "SUCCESS", third.get("error")
        assert source_calls == expected_calls * 3
        assert not set(tables.calls[calls_before:]) & {"write_records", "write_sheet", "clear_sheet"}
        assert "write_sheet_format" in tables.calls[calls_before:]
        assert len(tables.formats.rules) == 2
        updated = next(row for row in tables.formats.rules if row["rule_id"] == red["rule_id"])
        formula = updated["properties"]["attrs"][0]["formula"][0]
        assert "R00021000002" in formula and "R00021000001" not in formula
        assert third["data"]["diagnostics"]["alert_rows"] == 1
        assert read_publication()[1]["R00021000001"]["signClass"] == "exempt"
        # The unsigned list and all twelve displayed columns stay the same overnight.
        # Yesterday's valid issue must no longer suppress the warning.
        monkeypatch.setattr(store, "business_now", lambda: datetime(2026, 9, 12, 12))
        today.clear()
        calls_before = len(tables.calls)
        next_day = host.execute(arguments, operation="run")
        assert next_day["status"] == "SUCCESS", next_day.get("error")
        assert source_calls == expected_calls * 4
        assert next_day["data"]["diagnostics"]["alert_rows"] == 2
        assert read_publication()[1]["R00021000001"]["signClass"] == "due"
        assert not set(tables.calls[calls_before:]) & {"write_records", "write_sheet", "clear_sheet"}
        assert "write_sheet_format" in tables.calls[calls_before:]
        assert len(tables.formats.rules) == 2
        assert red in tables.formats.rules
    assert set(diagnostics["timings_seconds"]) == {
        "start_run", "r13_query", "problem_query", "scoped_state_read", "build_rows",
        "persistence_and_readback", "bitable_sync", "sheet_sync"}
    assert all(value >= 0 for value in diagnostics["timings_seconds"].values())
    assert result["meta"]["write_outcome"] == "WRITE_VERIFIED"


def test_scoped_state_reads_only_selected_waybills_and_keeps_latest_corrections(direct_repository, monkeypatch):  # noqa: F811
    assert os.environ["AGENT_DB_HOST"] == "127.0.0.1" and os.environ["AGENT_DB_NAME"].endswith("_test")
    monkeypatch.setattr(store, "business_now", lambda: datetime(2026, 9, 11, 12))
    rows = [{"tracking_number": code, "destination_station": "邵阳大祥S站",
        "expected_quantity": 3, "arrived_quantity": 3} for code in ("SELECTED", "UNRELATED")]
    store.save_arrival_stat_snapshot(date(2026, 9, 10), rows)
    store.save_arrival_stat_snapshot(date(2026, 9, 11), [{**row, "arrived_quantity": 0} for row in rows])
    scoped = store.load_daily_sign_state(tracking_numbers=["SELECTED", "SELECTED", "MISSING"])
    assert set(scoped["arrivals"]) == {"SELECTED"}
    assert [row["arrived_quantity"] for row in scoped["arrivals"]["SELECTED"]] == [3, 0]
    assert scoped["arrival_source_proof"]["complete"] is True
    for key in ("ledger", "problems", "signs", "sign_verifications"):
        assert set(scoped[key]) <= {"SELECTED", "MISSING"}
    empty = store.load_daily_sign_state(tracking_numbers=[])
    assert empty["arrival_source_proof"]["complete"] is True
    assert all(not empty[key] for key in ("ledger", "arrivals", "problems", "signs", "sign_verifications", "target_station_codes"))
    assert "UNRELATED" in store.load_daily_sign_state()["arrivals"]


def test_driver_publication_rejects_partial_or_mixed_releases(direct_repository):  # noqa: F811
    now = datetime(2026, 12, 25, 13, tzinfo=timezone(timedelta(hours=8)))
    assert os.environ["AGENT_DB_HOST"] == "127.0.0.1" and os.environ["AGENT_DB_NAME"].endswith("_test")
    with store._connect(autocommit=False) as connection, connection.cursor() as cur:
        orders = {f"EXAMPLE-{i}": "due" if i < 13 else "exempt" if i < 15 else "pickup" for i in range(18)}
        orders["EXAMPLE-0"] = dict(signClass="due", due="2026-12-18 23:59:59", arrived=0)
        orders["EXAMPLE-13"] = dict(signClass="exempt", arrived=None)
        publish_driver_sheet(cur, orders, now)
        meta, bills = load_publication(cur, now, locking=True)
        assert meta["state"] == "ready" and list(bills) == list(orders)
        assert bills["EXAMPLE-0"]["sheetCells"][11] == 0 and bills["EXAMPLE-0"]["sheetColor"] == "red"
        assert bills["EXAMPLE-13"]["sheetCells"][11] == "无数据" and bills["EXAMPLE-13"]["sheetColor"] == ""
        assert sum(row["signClass"] == "due" for row in bills.values()) == 13
        assert sum(row["signClass"] == "exempt" for row in bills.values()) == 2
        assert sum(row["signClass"] == "pickup" for row in bills.values()) == 3
        assert load_publication(cur, now + timedelta(days=1))[0]["state"] == "unavailable"
        for mutation in [
            "UPDATE daily_sign_sync_runs SET status='failed' ORDER BY id DESC LIMIT 1",
            "UPDATE daily_sign_sync_runs SET degraded=1 ORDER BY id DESC LIMIT 1",
            "UPDATE daily_sign_sync_runs SET problems_complete=0 ORDER BY id DESC LIMIT 1",
            """UPDATE daily_sign_sync_runs SET diagnostics_json=JSON_REMOVE(diagnostics_json,
                '$.sheet_format_readback.verified') ORDER BY id DESC LIMIT 1""",
            "UPDATE daily_sign_ledger SET last_seen_r13_at=last_seen_r13_at-INTERVAL 1 SECOND LIMIT 1",
            """UPDATE daily_sign_ledger SET calculation_trace=JSON_SET(calculation_trace,
                '$.driver_publication.signClass','pickup') WHERE tracking_number='EXAMPLE-0'""",
            "UPDATE daily_sign_ledger SET calculation_trace=NULL LIMIT 1",
            "DELETE FROM daily_sign_ledger LIMIT 1",
        ]:
            cur.execute("SAVEPOINT before_mutation")
            cur.execute(mutation)
            meta, bills = load_publication(cur, now)
            assert meta["state"] == "unavailable" and meta["message"] and not bills
            cur.execute("ROLLBACK TO SAVEPOINT before_mutation")
        cur.execute("INSERT INTO daily_sign_sync_runs (run_id,started_at,status) VALUES (UUID(),%s,'running')",
                    (now.replace(tzinfo=None),))
        assert load_publication(cur, now)[0]["state"] == "syncing"
        publish_driver_sheet(cur, {}, now)
        meta, bills = load_publication(cur, now)
        assert meta["state"] == "ready" and not bills
        connection.rollback()
