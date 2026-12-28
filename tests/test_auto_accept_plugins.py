"""融辉订单 / 韵达调拨件自动接单插件（2026-12-03）：主程序接口、插件流程、真实 ZIP 与“每隔 N 分钟”定时。"""
from contextlib import contextmanager
from copy import deepcopy
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent.automation_plugins.auto_accept_connectors_v2 import build_auto_accept_connectors
from agent.automation_plugins.auto_accept_handlers import (
    ACCEPT_ACTION, NOTIFY_ACTION, PENDING_ACTION, ROLE, TOOL, AutoAcceptPorts, build_auto_accept_handler_map,
)
from agent.automation_plugins.configuration import normalize_project_schedule
from agent.automation_plugins.connector_registry import ConnectorRegistry
from agent.automation_plugins.core_adapter import CoreBrokerInvocationContext
from agent.automation_plugins.errors import PluginConflictError, PluginExecutionError
from agent.automation_plugins.manifest_v2 import AutomationPluginManifestV2
from agent.automation_plugins.service_v2_contract import ServiceV2ProjectContract
from service_v2_plugins._shared.boyi_plugin_sdk import BrokerCallResult
from service_v2_plugins.auto_accept_ronghui_orders_v2.payload import accept_engine
from shared.automation_plugin_repository import (
    _normalized_project_schedule, _schedule_expressions, _schedule_from_rows,
)
from tests.service_v2_production_protocol_support import PackagedConnectorHost
from tests.test_automation_plugin_connector_runtime_v2 import _AccountResolver

ROOT = Path(__file__).resolve().parents[1] / "agent/service_v2_plugins"
PACKAGES = ("auto_accept_ronghui_orders_v2", "auto_accept_yunda_transfers_v2")


def test_both_packages_ship_the_same_engine_and_entrypoint():
    for name in ("accept_engine.py", "main.py"):
        first, second = ((ROOT / package / "payload" / name).read_bytes() for package in PACKAGES)
        assert first == second, name


# -- 插件流程（假主程序）----------------------------------------------------------------------

def item(external_id, *, slot=0, blocked="", confirm="是否确认接单？"):
    return {"slot": slot, "external_id": external_id, "title": f"待接单 {external_id}", "content": "寄件人：张三",
            "source_label": "代取件 · 待接单（大祥站）", "blocked": blocked, "confirm": confirm}


class FakeHost:
    def __init__(self, items, *, accounts=None, outcomes=None):
        self.items = items
        self.accounts = accounts or [{"slot": 0, "system": "ronghui", "ok": True, "error": "", "count": len(items)}]
        self.outcomes = outcomes or {}
        self.accepted = []
        self.notices = []
        self.state = None
        self.version = 0
        self.sent = True

    def broker(self, operation, *, action, role, arguments):
        assert role == "__system__"
        if operation == "storage.kv":
            if action == "get":
                data = {"found": self.state is not None, "value": deepcopy(self.state), "version": self.version}
            else:
                assert arguments["expected_version"] == self.version
                self.state, self.version = deepcopy(arguments["value"]), self.version + 1
                data = {"stored": True, "version": self.version, "content_sha256": "0" * 64}
            return BrokerCallResult(data, host_evidence_ref=f"kv-{action}-{self.version}")
        assert arguments["service"] == "connector.boyi.auto_accept@1" and action == arguments["operation"]
        body = arguments["arguments"]
        if action == "pending":
            data = {"accounts": deepcopy(self.accounts), "items": deepcopy(self.items)}
        elif action == "accept":
            self.accepted.append(body["external_id"])
            data = self.outcomes.get(body["external_id"], {"state": "accepted", "message": ""})
        else:
            self.notices.append(body["text"])
            data = {"sent": self.sent}
        return BrokerCallResult(data, host_evidence_ref=f"{action}-{len(self.accepted)}-{len(self.notices)}")


def run(host, arguments=None):
    client, result = accept_engine.run(arguments or {}, host.broker, label="融辉订单")
    return client, result


def test_accepts_new_orders_reminds_blocked_once_and_remembers():
    host = FakeHost([item("O1"), item("O2", blocked="风火递订单需先确认收费，请到原页手动接单。"),
                     item("O3")], outcomes={"O3": {"state": "gone", "message": "PROBLEM_NOT_FOUND"}})
    client, result = run(host)
    assert result["status"] == "SUCCESS", result
    assert host.accepted == ["O1", "O3"] and client.write_started
    assert result["data"] | {} and {k: result["data"][k] for k in ("accepted", "manual", "gone")} == {
        "accepted": 1, "manual": 1, "gone": 1}
    notice = host.notices[0]
    assert "【自动接单】融辉订单已接 1 单" in notice and "O1" in notice
    assert "【需要手动接单】" in notice and "先确认收费" in notice and "O3" not in notice
    assert host.state["handled"] == {"O1": "accepted", "O2": "manual", "O3": "gone"}
    # 下一轮同样的单不再接、不再提醒，也不再写存储
    version = host.version
    client, result = run(host)
    assert host.accepted == ["O1", "O3"] and len(host.notices) == 1 and host.version == version
    assert result["data"]["skipped"] == 3 and not client.write_started


def test_extra_confirm_requires_manual_acceptance_without_a_write():
    host = FakeHost([item("T1", confirm="该调拨件为特殊区域，可能有加收。是否确认接单？")])
    _, result = run(host)
    assert not host.accepted and result["data"]["manual"] == 1
    assert "需要手动接单" in host.notices[0] and "可能有加收" in host.notices[0]
    run(host)
    assert not host.accepted and len(host.notices) == 1


def test_not_started_retries_then_reports_once_and_never_after():
    host = FakeHost([item("O1")], outcomes={"O1": {"state": "not_started", "message": "AUTH_REQUIRED"}})
    for _ in range(2):
        _, result = run(host, {"max_not_started_passes": 3})
        assert result["status"] == "SUCCESS" and result["data"]["retry_later"] == 1 and not host.notices
    _, result = run(host, {"max_not_started_passes": 3})
    assert result["status"] == "FAILED" and result["error"]["code"] == "WRITE_OUTCOME_UNKNOWN"
    assert "连续 3 轮没能开始接单" in host.notices[0]
    run(host, {"max_not_started_passes": 3})
    assert len(host.accepted) == 3 and len(host.notices) == 1


def test_unknown_write_is_reported_and_not_retried():
    host = FakeHost([item("O1")], outcomes={"O1": {"state": "failed", "message": "接单已提交，但读回的订单状态不是待揽收"}})
    _, result = run(host)
    assert result["status"] == "FAILED" and "不会自动重试" in host.notices[0]
    run(host)
    assert host.accepted == ["O1"]


def test_read_failures_alert_once_on_the_third_pass_and_keep_memory():
    host = FakeHost([item("O1")])
    run(host)
    host.items = []
    host.accounts = [{"slot": 0, "system": "ronghui", "ok": False, "error": "登录已失效", "count": 0}]
    for _ in range(4):
        _, result = run(host)
        assert result["status"] == "FAILED" and result["error"]["code"] == "SOURCE_READ_FAILED"
    alerts = [text for text in host.notices if "连续 3 轮读取待接单失败" in text]
    assert len(alerts) == 1 and "登录已失效" in alerts[0]
    assert host.state["handled"] == {"O1": "accepted"}  # 读不全时不忘记旧单
    host.accounts = [{"slot": 0, "system": "ronghui", "ok": True, "error": "", "count": 0}]
    run(host)
    assert host.state == {"handled": {}, "tries": {}, "failing": 0}


def test_notice_not_sent_is_a_warning_and_state_is_saved_first():
    host = FakeHost([item("O1")])
    host.sent = False
    _, result = run(host)
    assert result["status"] == "SUCCESS" and result["data"]["notified"] is False
    assert any("飞书提醒没有发出" in text for text in result["warnings"])
    assert host.state["handled"] == {"O1": "accepted"}


def test_invalid_settings_stop_before_reading():
    host = FakeHost([item("O1")])
    _, result = run(host, {"max_not_started_passes": 0})
    assert result["status"] == "FAILED" and result["error"]["code"] == "SETTINGS_INVALID" and not host.accepted


# -- 主程序接口 -----------------------------------------------------------------------------

def message_item(external_id, account_id, *, platform="ronghui", blocked=""):
    return {"title": f"待接单 {external_id}", "content": "寄件人：张三", "source_label": "代取件 · 待接单（大祥站）",
            "actions": {"platform": platform, "account_id": account_id, "item": {"external_id": external_id},
                        "specs": [{"kind": "order" if platform == "ronghui" else "transfer", "operation": "accept",
                                   "blocked": blocked, "confirm": "是否确认接单？"}]}}


class Ports:
    def __init__(self):
        self.pending = {"acct-a": [message_item("O1", "acct-a")], "acct-b": RuntimeError("登录已失效")}
        self.results = {}
        self.accepts = []
        self.notices = []

    def describe(self, account_id):
        return {"account_id": account_id, "system": "ronghui", "session_profile": f"profile-{account_id}"}

    def read(self, descriptor):
        value = self.pending[descriptor["account_id"]]
        if isinstance(value, Exception):
            raise value
        return value

    def accept(self, descriptor, external_id):
        self.accepts.append((descriptor["account_id"], descriptor["session_profile"], external_id))
        return self.results.get(external_id, {"ok": True, "verified": True})

    def build(self):
        return build_auto_accept_handler_map(AutoAcceptPorts(
            describe_account=self.describe, read_pending=self.read, accept=self.accept,
            notify=lambda text: self.notices.append(text) or True), cursor_secret=b"k" * 32)


def ctx(action, accounts=("acct-b", "acct-a")):
    return CoreBrokerInvocationContext(automation_id="auto", plugin_version="1.0.0", tool_name=TOOL,
                                       operation=action[0], action=action[1], role=ROLE, account_ids=accounts)


def test_pending_reports_each_account_and_never_exposes_account_ids():
    ports = Ports()
    result = ports.build()[PENDING_ACTION](ctx(PENDING_ACTION), {})
    assert [a["ok"] for a in result["accounts"]] == [True, False]  # 按账号 ID 排序：acct-a 是 slot 0
    assert result["accounts"][1]["error"] == "登录已失效"
    assert [(i["slot"], i["external_id"]) for i in result["items"]] == [(0, "O1")]
    assert "acct-" not in json.dumps({k: v for k, v in result.items() if k != "evidence_ref"}, ensure_ascii=False)


def test_pending_rejects_items_of_another_account():
    ports = Ports()
    ports.pending["acct-b"] = [message_item("O9", "acct-x")]
    with pytest.raises(PluginExecutionError) as error:
        ports.build()[PENDING_ACTION](ctx(PENDING_ACTION), {})
    assert error.value.code == "BROKER_SOURCE_INVALID"


@pytest.mark.parametrize("raw,state", [
    ({"ok": True, "verified": True}, "accepted"),
    ({"ok": True}, "failed"),
    ({"ok": False, "error_code": "AUTH_REQUIRED", "status": "auth_required"}, "not_started"),
    ({"ok": False, "error_code": "REPLY_RULE_REJECTED", "error": "需先确认收费"}, "manual"),
    ({"ok": False, "error_code": "PROBLEM_NOT_FOUND"}, "gone"),
    ({"ok": False, "error_code": "WRITE_OUTCOME_UNKNOWN"}, "failed"),
])
def test_accept_maps_the_business_result(raw, state):
    ports = Ports()
    ports.results["O1"] = raw
    result = ports.build()[ACCEPT_ACTION](ctx(ACCEPT_ACTION), {"slot": 0, "external_id": "O1"})
    assert result["state"] == state
    assert ports.accepts == [("acct-a", "profile-acct-a", "O1")]


@pytest.mark.parametrize("arguments", [{"slot": 2, "external_id": "O1"}, {"slot": 0, "external_id": " O1"},
                                       {"slot": True, "external_id": "O1"}, {"slot": 0}])
def test_accept_rejects_bad_arguments(arguments):
    with pytest.raises(PluginExecutionError):
        Ports().build()[ACCEPT_ACTION](ctx(ACCEPT_ACTION), arguments)


def test_context_and_notice_validation():
    handlers = Ports().build()
    with pytest.raises(PluginExecutionError, match="context"):
        handlers[ACCEPT_ACTION](ctx(PENDING_ACTION), {"slot": 0, "external_id": "O1"})
    with pytest.raises(PluginExecutionError):
        handlers[NOTIFY_ACTION](ctx(NOTIFY_ACTION), {"text": "x" * 4001})
    assert handlers[NOTIFY_ACTION](ctx(NOTIFY_ACTION), {"text": "提醒"})["sent"] is True


# -- 真实 ZIP --------------------------------------------------------------------------------

class KVPackagedHost(PackagedConnectorHost):
    """The isolated host plus an in-memory managed KV, as the production repository stores it."""

    documents = {}

    @contextmanager
    def unit_of_work(self):
        with super().unit_of_work() as uow:
            def get_document(automation_id, collection, key):
                return self.documents.get((automation_id, collection, key))

            def put_document(automation_id, collection, key, document, *, expected_document_version, **_):
                current = self.documents.get((automation_id, collection, key))
                assert (current["document_version"] if current else 0) == expected_document_version
                row = {"retention_state": "ACTIVE", "document_json": document,
                       "document_version": expected_document_version + 1,
                       "document_sha256": hashlib.sha256(json.dumps(document, sort_keys=True).encode()).hexdigest()}
                self.documents[(automation_id, collection, key)] = row
                return row

            uow.automation_plugins.get_plugin_document = get_document
            uow.automation_plugins.put_plugin_document = put_document
            uow.commit = lambda: None
            yield uow


@pytest.mark.parametrize("package,system", [("auto_accept_ronghui_orders_v2", "ronghui"),
                                            ("auto_accept_yunda_transfers_v2", "yunda")])
def test_real_zip_accepts_and_notifies_through_the_host_connector(tmp_path, monkeypatch, package, system):
    from agent.automation_plugins.developer_v2 import build_service_v2_package
    monkeypatch.setattr("tests.service_v2_production_protocol_support.build_plugin_zip", build_service_v2_package)
    ports = Ports()
    ports.describe = lambda account_id: {"account_id": account_id, "system": system, "session_profile": "isolated"}
    ports.pending = {"isolated-acct": [message_item("X1", "isolated-acct", platform=system)]}
    registry = ConnectorRegistry(build_auto_accept_connectors(ports.build()))
    context = CoreBrokerInvocationContext(automation_id=f"isolated-{system}", plugin_version="1.0.0",
        tool_name=package, operation="service.invoke", action="run", role="__system__",
        account_bindings={"accept_source": ("isolated-acct",)})
    KVPackagedHost.documents = {}
    host = KVPackagedHost(tmp_path, package, registry, context, account_resolver=_AccountResolver(system=system))
    result = host.execute({}, operation="run", entrypoint="scheduler")
    assert result["status"] == "SUCCESS", result
    assert result["meta"]["write_outcome"] == "WRITE_VERIFIED"
    assert ports.accepts == [("isolated-acct", "isolated", "X1")] and "X1" in ports.notices[0]
    assert "isolated-acct" not in json.dumps(result, ensure_ascii=False)
    # 第二轮：存储里记得 X1，不再接、不再提醒
    result = host.execute({}, operation="run", entrypoint="console")
    assert result["status"] == "SUCCESS" and result["meta"]["write_outcome"] == "NOT_APPLIED"
    assert len(ports.accepts) == 1 and len(ports.notices) == 1


# -- 每隔 N 分钟定时 --------------------------------------------------------------------------

def _scheduling(package):
    manifest = AutomationPluginManifestV2.from_mapping(json.loads((ROOT / package / "manifest.json").read_text()))
    return ServiceV2ProjectContract.from_manifest(manifest).scheduling


def test_only_plugins_declaring_an_interval_cron_offer_interval_schedules():
    assert "interval" in _scheduling("auto_accept_ronghui_orders_v2")["allowed_kinds"]
    assert "interval" not in _scheduling("sync_ronghui_route_status_v2")["allowed_kinds"]


def test_interval_schedule_round_trips_to_one_cron_row():
    scheduling = _scheduling("auto_accept_yunda_transfers_v2")
    schedule = normalize_project_schedule({"kind": "interval", "times": ["5"], "enabled": True}, scheduling)
    assert schedule == {"kind": "interval", "times": ["5"], "enabled": True}
    assert _normalized_project_schedule(schedule) == schedule
    assert _schedule_expressions(schedule) == ("*/5 * * * *",)
    assert _schedule_from_rows([{"cron_expression": "*/5 * * * *", "enabled": 1}]) == schedule
    # 历史“每 15 分钟”仍按每天 96 个时间点读
    assert _schedule_from_rows([{"cron_expression": "*/15 * * * *", "enabled": 1}])["kind"] == "daily_times"
    for bad in (["15"], ["7"], ["5", "10"], []):
        with pytest.raises(PluginConflictError):
            normalize_project_schedule({"kind": "interval", "times": bad, "enabled": True}, scheduling)
    with pytest.raises(PluginConflictError):
        normalize_project_schedule({"kind": "interval", "times": ["5"], "enabled": True},
                                   _scheduling("sync_ronghui_route_status_v2"))


def test_interval_schedule_with_daily_window_round_trips_to_two_cron_rows():
    """2026-12-03 用户：每天 8 点-20 点每隔 5 分钟运行（两端都运行）。"""
    scheduling = _scheduling("auto_accept_yunda_transfers_v2")
    schedule = normalize_project_schedule(
        {"kind": "interval", "times": ["5", "08:00", "20:00"], "enabled": True}, scheduling)
    assert schedule == {"kind": "interval", "times": ["5", "08:00", "20:00"], "enabled": True}
    assert _normalized_project_schedule(schedule) == schedule
    rows = _schedule_expressions(schedule)
    assert rows == ("*/5 8-19 * * *", "0 20 * * *")
    for order in (rows, rows[::-1]):
        assert _schedule_from_rows([{"cron_expression": row, "enabled": 1} for row in order]) == schedule
    one_hour = {"kind": "interval", "times": ["10", "09:00", "10:00"], "enabled": False}
    assert _schedule_expressions(one_hour) == ("*/10 9 * * *", "0 10 * * *")
    assert _schedule_from_rows([{"cron_expression": r, "enabled": 0} for r in _schedule_expressions(one_hour)]) == one_hour
    # 两个普通“每天指定时间”不会被误读成时段
    assert _schedule_from_rows([{"cron_expression": "0 8 * * *", "enabled": 1},
                                {"cron_expression": "0 20 * * *", "enabled": 1}])["kind"] == "daily_times"
    for bad in (["5", "20:00", "08:00"], ["5", "08:00", "08:00"], ["5", "08:30", "20:00"], ["5", "08:00"],
                ["5", "08:00", "24:00"]):
        with pytest.raises(PluginConflictError):
            normalize_project_schedule({"kind": "interval", "times": bad, "enabled": True}, scheduling)


def test_window_cron_rows_fire_only_inside_the_window():
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo
    from apscheduler.triggers.cron import CronTrigger

    zone = ZoneInfo("Asia/Shanghai")
    fires = set()
    for row in ("*/5 8-19 * * *", "0 20 * * *"):
        trigger = CronTrigger.from_crontab(row, timezone="Asia/Shanghai")
        moment = datetime(2026, 12, 4, 0, 0, tzinfo=zone) - timedelta(seconds=1)
        while True:
            moment = trigger.get_next_fire_time(None, moment + timedelta(seconds=1))
            if moment.date().day != 4:
                break
            fires.add(moment.strftime("%H:%M"))
    assert min(fires) == "08:00" and max(fires) == "20:00"
    assert "19:55" in fires and "20:05" not in fires and "07:55" not in fires
    assert len(fires) == 12 * 12 + 1


@pytest.mark.parametrize("patch", [
    {"Special_Area_Code": "A"}, {"Ext_Field4": "镇上自提"}, {"Order_Source": None},
    {"Accept_Fee": "0.01"}, {"Remark": "请到付"}, {"Replace_Status_Code": "1"},
    {"Info_Fee": ""}, {"Order_Source": "unknown"}, {"Order_Id": None}, {"Special_Area_Code": None},
    {"Freight": 5}, {"description": "同意减免"}, {"Remark": "索 赔"}, {"details": [{"returnFee": "10.00"}]},
])
def test_server_denies_extra_fees_even_for_an_old_package(monkeypatch, patch):
    from agent.tms_runtime.scripts import original_page_processing as page
    from plugin_core_adapters.auto_accept import build_production_auto_accept_handler_map

    current = {"Replace_Id": "T1", "Order_Id": "X1", "Order_Source": "690", "Ext_Field4": "", "Special_Area_Code": "",
               "Replace_Status_Code": "0", **patch}
    monkeypatch.setattr(page, "_transfer_row", lambda *_: current)
    attempted = []
    monkeypatch.setattr(page, "_inms", lambda *_a, **_k: attempted.append(1))

    def action(params):
        assert params["payload"] == {"automatic": True}
        try:
            return page.run("yunda", "process", object(), params)
        except page.ProcessingError as exc:
            return {"ok": False, "error_code": exc.code}

    handlers = build_production_auto_accept_handler_map(
        cursor_secret=b"m" * 32, customer_action=action,
        describe_account=lambda aid: {"account_id": aid, "system": "yunda", "session_profile": "isolated"})
    result = handlers[ACCEPT_ACTION](ctx(ACCEPT_ACTION), {"slot": 0, "external_id": "T1"})
    assert result["state"] == "manual" and not attempted


@pytest.mark.parametrize("change", [None, "gone", "identity", "wrong_state", "duplicate"])
def test_transfer_needs_positive_acceptance_evidence_and_no_replay(monkeypatch, change):
    from agent.tms_runtime.scripts import original_page_processing as page
    original = {"Replace_Id": "T1", "Order_Id": "order-1", "Order_Source": "690", "Ext_Field4": "",
                "Special_Area_Code": "", "Replace_Status_Code": "0", "Info_Fee": 0}
    matched = {**original, "Replace_Status_Code": "1"}
    if change == "identity":
        matched["Order_Id"] = "order-2"
    if change == "wrong_state":
        matched["Replace_Status_Code"] = "2"
    sent = []

    def read(_, state):
        if state == "0":
            return [] if sent else [original]
        assert state == "1"
        return [] if change == "gone" else [matched, matched] if change == "duplicate" else [matched]

    def post(_, url, data):
        sent.append(data["Replace_Id[]"])
        return {"status": "1"}

    monkeypatch.setattr(page, "_transfer_rows", read)
    monkeypatch.setattr(page, "_inms", post)
    if change:
        with pytest.raises(page.ProcessingError):
            page._transfer_accept(None, {"external_id": "T1"}, {"automatic": True})
    else:
        assert page._transfer_accept(None, {"external_id": "T1"}, {"automatic": True})["verified"]
    assert sent == [["T1"]]


@pytest.mark.parametrize("patch", [{"ORDER_TYPE": "风火递"}, {"ORDER_TYPE": "万邦平台"},
                                   {"ORDER_TYPE": ""}, {"REMARK": "需要代收货款"}, {"COD_AMOUNT": 25}])
def test_automatic_ronghui_acceptance_rechecks_the_original_row(monkeypatch, patch):
    from agent.tms_runtime.scripts import original_page_processing as page
    row = {"TX_LOGISTIC_ID": "O1", "STATUS": 4, "PREPARE_SITE": "本站", "ORDER_TYPE": "普通订单", **patch}
    monkeypatch.setattr(page, "_user_info", lambda _: {"loginSiteName": "本站"})
    monkeypatch.setattr(page.base, "_resolve_ronghui_page_context", lambda *_: {})
    monkeypatch.setattr(page, "_order_row", lambda *_: row)
    monkeypatch.setattr(page, "_save", lambda *_: pytest.fail("blocked order reached save"))
    with pytest.raises(page.ProcessingError) as error:
        page._order_accept(None, {"external_id": "O1"}, {"automatic": True})
    assert error.value.code == "REPLY_RULE_REJECTED"


def _pending_ronghui_pickup():
    # FIND_TAB_UNITE_ORDERS already includes the cost and weight fees before acceptance.
    return {
        "TX_LOGISTIC_ID": "DQ_TEST_01", "CREATE_DATE": "2026-01-01 10:00:00",
        "ORDER_TYPE": "代取件", "ORDER_TYPE_TEXT": "代取件", "STATUS": 4, "STATUS_TEXT": "待接单",
        "PREPARE_SITE": "测试站", "PREPARE_SITE_CODE": "S1", "STATUS_OLD": None, "BL_CANCEL": 0, "IS_URGENT": 0,
        "PICKUP_FEE": 12.34, "ERRAND_FEE": 5, "PAY_TYPE": "现金", "INSURANCE": 100,
        "PICKUP_DISTANCE_FEE": 0, "SUM_FEE": 0, "FREIGHT": 0, "TO_PAYMENT": 0,
        "PACKEDFEE": None, "GOODS_PAYMENT": None, "FHD_FEE": None, "WB_FEE": None,
        "URGENT_FEE_DEDUCTED": None, "FEE_WEIGHT": None, "BILL_FREIGHT": None, "TOPAYMENT": None,
        "PAYMENT_TYPE": None, "PACK_FEE": None, "RETURNBILL_FEE": None, "SERVE_FEE": None,
        "TOTAL_PICKUP": None, "OTHER_FEE2": None, "OTHER_FEES_DKH": None, "INSURANCE_VALUE": None,
        "REMARK": "请提前联系", "MESSAGE": None,
    }


def test_ronghui_pickup_distinguishes_existing_costs_from_fee_confirmation():
    from shared.automatic_pickups import evidence
    from shared.automatic_service_rules import requires_review
    from shared.original_page_actions import automatic_accept_block

    row = _pending_ronghui_pickup()
    assert requires_review(row)  # no exception for replies or other types of business
    assert not automatic_accept_block("ronghui", row)
    preview = evidence("ronghui", row)
    assert preview["state"] == "ready"
    assert preview["digest"] != evidence("ronghui", {**row, "ERRAND_FEE": 5.25})["digest"]
    assert row == _pending_ronghui_pickup()
    for key, value in row.items():
        if value is None and key != "MESSAGE":
            for changed in ({**row, key: 1}, {k: v for k, v in row.items() if k != key}):
                assert automatic_accept_block("ronghui", changed), key
                assert evidence("ronghui", changed)["state"] != "ready", key


@pytest.mark.parametrize("change", [
    {"ORDER_TYPE": "小程序"}, {"ORDER_TYPE": "风火递"}, {"ORDER_TYPE": "万邦平台"}, {"STATUS": 1},
    {"STATUS_OLD": 4}, {"BL_CANCEL": 1}, {"IS_URGENT": 1}, {"PREPARE_SITE_CODE": ""},
    {"PICKUP_FEE": -1}, {"ERRAND_FEE": False}, {"PICKUP_FEE": None}, {"ERRAND_FEE": "不明"},
    {"ERRAND_FEE": float("inf")}, {"PICKUP_FEE": float("nan")}, {"FREIGHT": 3}, {"SUM_FEE": None},
    {"PICKUP_DISTANCE_FEE": 10}, {"TO_PAYMENT": 1}, {"PAY_TYPE": "到付"}, {"COD_AMOUNT": 1},
    {"REMARK": "加收搬运费"}, {"MESSAGE": "请协商价格"}, {"OTHER": [{"PICKUP_FEE": 6}]},
    {"EXTRA_FEE": None}, {"SERVE_FEE": ""}, {"IS_URGENT": False},
])
def test_ronghui_pickup_keeps_manual_review_for_ambiguous_or_additional_charges(change):
    from shared.automatic_pickups import evidence
    from shared.original_page_actions import automatic_accept_block

    row = {**_pending_ronghui_pickup(), **change}
    assert automatic_accept_block("ronghui", row)
    assert evidence("ronghui", row)["state"] != "ready"


@pytest.mark.parametrize("case", [
    "accepted", "changed_site", "blacklisted", "unknown", "query_failed", "surcharge", "bad_readback",
])
def test_ronghui_pickup_checks_site_before_claim_and_only_writes_acceptance(monkeypatch, case):
    from unittest.mock import Mock
    from agent.tms_runtime.scripts import original_page_processing as page

    row = _pending_ronghui_pickup()
    if case == "changed_site":
        row["PREPARE_SITE_CODE"] = "OTHER"
    if case == "surcharge":
        row["SERVE_FEE"] = 2
    after = {**row, "STATUS": 1, "STATUS_TEXT": "待揽收"}
    if case == "bad_readback":
        after["PREPARE_SITE_CODE"] = "OTHER"
    monkeypatch.setattr(page, "_user_info", lambda _: {"loginSiteName": "测试站", "loginSiteCode": "S1", "loginEmpName": "测试员"})
    monkeypatch.setattr(page.base, "_resolve_ronghui_page_context", lambda *_: {})
    monkeypatch.setattr(page, "_order_row", Mock(side_effect=[row, after]))
    monkeypatch.setattr(page, "_page_now", lambda: "2026-01-01 10:05:00")
    find = Mock(return_value={"blacklisted": [{"SITE_CODE": "S1"}], "unknown": {"rows": []}}.get(case, []))
    if case == "query_failed":
        find.side_effect = page.base.CustomerServiceProblemError("SOURCE_QUERY_FAILED", "查询失败")
    monkeypatch.setattr(page, "_find", find)
    reserve, save = Mock(), Mock(return_value={"success": True})
    monkeypatch.setattr(page, "_save", save)
    item = {"external_id": row["TX_LOGISTIC_ID"]}

    if case == "accepted":
        assert page._order_accept(None, item, {"automatic": True}, before_send=reserve)["verified"]
    else:
        with pytest.raises(page.ProcessingError) as caught:
            page._order_accept(None, item, {"automatic": True}, before_send=reserve)
        assert caught.value.code == ("WRITE_OUTCOME_UNKNOWN" if case == "bad_readback" else "REPLY_RULE_REJECTED")
    if case in {"changed_site", "surcharge"}:
        find.assert_not_called()
    else:
        find.assert_called_once_with(None, {}, "FIND_TAB_PICKUP_BLACKLIST",
                                     {"SITE_CODE": "S1", "IS_DEL": 0, "START_DATE1": "2026-01-01 10:05:00"},
                                     include_total=True)
    if case in {"accepted", "bad_readback"}:
        reserve.assert_called_once_with(row)
        save.assert_called_once()
        assert save.call_args.args[2] == [("TAB_UNITE_ORDERS_UPT", [{
            "TX_LOGISTIC_ID": row["TX_LOGISTIC_ID"], "STATUS": 1, "MODIFY_SITE": "测试站",
            "MODIFY_DATE": "2026-01-01 10:05:00", "MODIFIER": "测试员",
        }])]
    else:
        reserve.assert_not_called()
        save.assert_not_called()
