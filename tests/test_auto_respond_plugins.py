"""融辉 / 韵达工单自动响应插件（2026-12-04）：主程序接口、插件流程与真实 ZIP。"""
from contextlib import contextmanager
from copy import deepcopy
import hashlib
import json
import re
from pathlib import Path

import pytest

from agent.automation_plugins.auto_respond_connectors_v2 import build_auto_respond_connectors
from agent.automation_plugins.auto_respond_handlers import (
    NOTIFY_ACTION, PENDING_ACTION, RECEIVE_ACTION, RESPOND_ACTION, ROLE, TOOL, WECHAT_ACTION, AutoRespondPorts,
    build_auto_respond_handler_map,
)
from agent.automation_plugins.connector_registry import ConnectorRegistry
from agent.automation_plugins.core_adapter import CoreBrokerInvocationContext
from agent.automation_plugins.errors import PluginExecutionError
from service_v2_plugins._shared.boyi_plugin_sdk import BrokerCallResult
from service_v2_plugins.auto_respond_ronghui_work_orders_v2.payload import respond_engine
from tests.service_v2_production_protocol_support import PackagedConnectorHost
from tests.test_automation_plugin_connector_runtime_v2 import _AccountResolver

ROOT = Path(__file__).resolve().parents[1] / "agent/service_v2_plugins"
PACKAGES = ("auto_respond_ronghui_work_orders_v2", "auto_respond_yunda_work_orders_v2")
PROMPT = "已联系投诉人响应工单诉求"
REPLY = "已联系投诉人响应工单诉求。处理人：测试员13800000000"


def test_both_packages_ship_the_same_engine_and_entrypoint():
    for name in ("respond_engine.py", "main.py"):
        first, second = ((ROOT / package / "payload" / name).read_bytes() for package in PACKAGES)
        assert first == second, name


def test_only_ronghui_requires_configured_text_and_neither_package_contains_personal_details():
    for package in PACKAGES:
        manifest = json.loads((ROOT / package / "manifest.json").read_text())
        assert manifest["config_schema"]["required"] == (["reply_text"] if "ronghui" in package else [])
        # 公开仓库：回复内容（含手机号）只在实例设置里，包里不带具体人名电话
        packaged = json.dumps(manifest, ensure_ascii=False) + "".join(
            path.read_text() for path in (ROOT / package / "payload").glob("*.py"))
        assert not re.search(r"1[3-9]\d{9}", packaged)


# -- 插件流程（假主程序）----------------------------------------------------------------------

def item(external_id, *, slot=0):
    return {"slot": slot, "external_id": external_id, "title": "延误投诉", "content": "客户催件",
            "source_label": "收到工单 · 待响应（大祥站）", "waybill_no": "YD100", "bill_code": "YD100",
            "work_type": "投诉", "work_name": "延误投诉"}


class FakeHost:
    def __init__(self, items, *, system="ronghui", outcomes=None, receive=None):
        self.items = items
        self.accounts = [{"slot": 0, "system": system, "ok": True, "error": "", "count": len(items)}]
        self.outcomes = outcomes or {}
        self.receive_result = receive or {"state": "received", "received": 0, "message": ""}
        self.calls = []
        self.responded = []
        self.notices = []
        self.wechat = []
        self.wechat_sent = True
        self.snapshots = []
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
        assert arguments["service"] == "connector.boyi.auto_respond@1" and action == arguments["operation"]
        body = arguments["arguments"]
        self.calls.append(action)
        if action == "pending":
            if self.snapshots:
                self.items = self.snapshots.pop(0)
            data = {"accounts": deepcopy(self.accounts), "items": deepcopy(self.items)}
        elif action == "receive":
            data = dict(self.receive_result)
        elif action == "respond":
            self.responded.append((body["external_id"], body["text"], body["bill_code"]))
            data = self.outcomes.get(body["external_id"], {"state": "responded", "message": ""})
        elif action == "notify_wechat":
            self.wechat.append(body["text"])
            data = {"sent": self.wechat_sent}
        else:
            assert action == "notify"
            self.notices.append(body["text"])
            data = {"sent": self.sent}
        return BrokerCallResult(data, host_evidence_ref=f"{action}-{len(self.calls)}")


def run(host, arguments=None, *, receive_first=False, reply_max=500):
    label = "韵达工单" if receive_first else "融辉工单"
    return respond_engine.run({"reply_text": REPLY, **(arguments or {})}, host.broker, label=label,
                              receive_first=receive_first, reply_max=reply_max)


def test_responds_with_the_configured_text_notifies_and_remembers():
    host = FakeHost([item("W1"), item("W2")], outcomes={"W2": {"state": "gone", "message": "PROBLEM_NOT_FOUND"}})
    client, result = run(host)
    assert result["status"] == "SUCCESS", result
    assert host.responded == [("W1", REPLY, "YD100"), ("W2", REPLY, "YD100")] and client.write_started
    notice = host.notices[0]
    assert "【工单已自动响应】融辉工单 1 张" in notice and REPLY in notice and "W1" in notice and "W2" not in notice
    assert host.state["handled"] == {"W1": "responded", "W2": "gone"}
    version = host.version
    client, result = run(host)
    assert len(host.responded) == 2 and len(host.notices) == 1 and host.version == version
    assert result["data"]["skipped"] == 2 and not client.write_started


def test_manual_and_unknown_are_reported_once_and_never_retried():
    host = FakeHost([item("W1"), item("W2")], outcomes={
        "W1": {"state": "manual", "message": "请输入正确的外呼电话"},
        "W2": {"state": "failed", "message": "已提交，但工单的处理记录和状态都没有变化"}})
    _, result = run(host)
    assert result["status"] == "FAILED" and result["error"]["code"] == "WRITE_OUTCOME_UNKNOWN"
    assert "【需要手动响应】" in host.notices[0] and "请输入正确的外呼电话" in host.notices[0]
    assert "【自动响应待核实】" in host.notices[0] and "不要重发" in host.notices[0]
    assert "自动响应没成功" not in host.notices[0] and "待核实 1" in result["data"]["message"]
    assert "响应前 · 收到工单" in host.notices[0] and "不会自动重试" in host.notices[0]
    run(host)
    assert len(host.responded) == 2 and len(host.notices) == 1


def test_not_started_retries_then_reports_once():
    host = FakeHost([item("W1")], outcomes={"W1": {"state": "not_started", "message": "AUTH_REQUIRED"}})
    for _ in range(2):
        _, result = run(host, {"max_not_started_passes": 3})
        assert result["data"]["retry_later"] == 1 and not host.notices
    run(host, {"max_not_started_passes": 3})
    assert "连续 3 轮没能开始响应" in host.notices[0]
    assert "【自动响应未开始】" in host.notices[0] and "不要重发" not in host.notices[0]


def test_yunda_receives_first_then_reads_again_and_responds():
    host = FakeHost([], system="yunda", receive={"state": "received", "received": 2, "message": ""})
    host.snapshots = [[], [item("C1"), item("C2")]]
    _, result = run(host, receive_first=True, reply_max=200)
    assert host.calls == ["pending", "receive", "pending"] + ["respond", "notify", "notify_wechat"] * 2
    assert result["data"]["received"] == result["data"]["feishu_sent"] == result["data"]["wechat_sent"] == 2
    assert host.responded == [("C1", PROMPT, "YD100"), ("C2", PROMPT, "YD100")]
    assert host.notices == host.wechat
    for key, notice in zip(("C1", "C2"), host.wechat, strict=True):
        assert all(part in notice for part in (key, "YD100", "客户催件", "派件员", "人工首次回复", PROMPT))
        assert REPLY not in notice


@pytest.mark.parametrize("visible", [True, False])
def test_yunda_only_rechecks_the_list_if_received_order_is_delayed(monkeypatch, visible):
    monkeypatch.setattr(respond_engine.time, "sleep", lambda seconds: None)
    host = FakeHost([], system="yunda", receive={"state": "received", "received": 1})
    host.snapshots = [[], [], [item("C1")] if visible else []]
    _, result = run(host, receive_first=True)
    assert host.calls.count("receive") == 1
    assert host.calls.count("pending") == (3 if visible else 4)
    assert host.calls.count("respond") == len(host.wechat) == int(visible)
    if not visible:
        assert "核对状态和权限" in host.notices[0] and result["warnings"]
        assert "已立即响应" not in host.notices[0]


@pytest.mark.parametrize("feishu,wechat", [(False, True), (True, False), (False, False)])
def test_yunda_channel_failure_never_repeats_the_response(feishu, wechat):
    host = FakeHost([item("C1")], system="yunda")
    host.sent, host.wechat_sent = feishu, wechat
    _, result = run(host, receive_first=True)
    assert result["data"]["feishu_sent"] == int(feishu) and result["data"]["wechat_sent"] == int(wechat)
    assert result["warnings"] and not result["data"]["notified"] and host.notices == host.wechat
    run(host, receive_first=True)
    assert len(host.responded) == len(host.notices) == len(host.wechat) == 1


def test_uncertain_feishu_delivery_does_not_block_wechat_or_trigger_resubmission():
    host = FakeHost([item("C1")], system="yunda")
    broker = host.broker

    def raise_on_feishu(operation, **kw):
        if kw["action"] == "notify":
            raise TimeoutError
        return broker(operation, **kw)

    host.broker = raise_on_feishu
    _, result = run(host, receive_first=True)
    assert result["error"]["code"] == "WRITE_OUTCOME_UNKNOWN"
    assert result["data"]["responded"] == result["data"]["wechat_sent"] == 1
    run(host, receive_first=True)
    assert len(host.responded) == len(host.wechat) == 1


def test_yunda_unverified_response_never_sends_success_notices():
    host = FakeHost([item("C1")], system="yunda", outcomes={"C1": {"state": "failed", "message": "待核对"}})
    _, result = run(host, receive_first=True)
    assert result["status"] == "FAILED" and not host.wechat
    assert "待核对" in host.notices[0] and "已立即响应" not in host.notices[0]
    run(host, receive_first=True)
    assert len(host.responded) == 1


def test_yunda_nothing_to_receive_reads_once():
    host = FakeHost([], system="yunda")
    _, result = run(host, receive_first=True, reply_max=200)
    assert host.calls == ["pending", "receive"] and not host.notices and result["status"] == "SUCCESS"


def test_receive_problems_alert_on_the_third_pass():
    host = FakeHost([], system="yunda", receive={"state": "manual", "received": 0, "message": "没有接单权限"})
    for _ in range(3):
        run(host, receive_first=True, reply_max=200)
    assert len(host.notices) == 1 and "连续 3 轮读取或接单出问题" in host.notices[0] and "没有接单权限" in host.notices[0]


def test_ronghui_never_receives():
    host = FakeHost([item("W1")])
    run(host)
    assert "receive" not in host.calls


def test_at_most_fifty_responses_per_run():
    host = FakeHost([item(f"W{index}") for index in range(55)])
    _, result = run(host)
    assert len(host.responded) == 50 and result["data"]["retry_later"] == 5
    run(host)
    assert len(host.responded) == 55


@pytest.mark.parametrize("arguments,code", [({"reply_text": ""}, "REPLY_TEXT_MISSING"),
                                            ({"reply_text": "x" * 201}, "REPLY_TEXT_TOO_LONG")])
def test_reply_text_must_be_set_before_anything_runs(arguments, code):
    host = FakeHost([item("W1")])
    _, result = run(host, arguments, reply_max=200)
    assert result["status"] == "FAILED" and result["error"]["code"] == code and not host.calls
    if code == "REPLY_TEXT_MISSING":
        assert "设置" in result["error"]["message"]


# -- 主程序接口 -----------------------------------------------------------------------------

def message_item(external_id, account_id, *, platform="ronghui", blocked=""):
    kind, operation = ("work_order", "respond") if platform == "ronghui" else ("cssp", "prompt_resp")
    return {"title": "延误投诉", "content": "客户催件", "source_label": "收到工单 · 待响应", "waybill_no": "YD100",
            "actions": {"platform": platform, "account_id": account_id,
                        "item": {"external_id": external_id, "BILL_CODE": "YD100", "WORK_TYPE": "投诉", "WORK_NAME": "延误投诉"},
                        "specs": [{"kind": kind, "operation": "finish", "blocked": ""},
                                  {"kind": kind, "operation": operation, "blocked": blocked}]}}


class Ports:
    def __init__(self, system="ronghui"):
        self.system = system
        self.pending = {"acct-a": [message_item("W1", "acct-a", platform=system),
                                   message_item("W2", "acct-a", platform=system, blocked="当前处理状态（已分配）不能立即响应")],
                        "acct-b": RuntimeError("登录已失效")}
        self.results = {}
        self.responds = []
        self.receives = []
        self.notices = []
        self.wechat = []

    async def notify_wechat(self, text):
        self.wechat.append(text)
        return True

    def describe(self, account_id):
        return {"account_id": account_id, "system": self.system, "session_profile": f"profile-{account_id}"}

    def read(self, descriptor):
        value = self.pending[descriptor["account_id"]]
        if isinstance(value, Exception):
            raise value
        return value

    def receive(self, descriptor):
        self.receives.append(descriptor["account_id"])
        return self.results.get("receive", {"ok": True, "verified": True, "received": {"urgent_receive": 1, "receive": 2}})

    def respond(self, descriptor, reference, text):
        self.responds.append((descriptor["account_id"], dict(reference), text))
        return self.results.get(reference["external_id"], {"ok": True, "verified": True})

    def build(self):
        return build_auto_respond_handler_map(AutoRespondPorts(
            describe_account=self.describe, read_pending=self.read, receive=self.receive, respond=self.respond,
            notify=lambda text: self.notices.append(text) or True, notify_wechat=self.notify_wechat),
            cursor_secret=b"k" * 32)


def ctx(action, accounts=("acct-b", "acct-a")):
    return CoreBrokerInvocationContext(automation_id="auto", plugin_version="1.0.0", tool_name=TOOL,
                                       operation=action[0], action=action[1], role=ROLE, account_ids=accounts)


def respond_args(**changes):
    return {"slot": 0, "external_id": "W1", "bill_code": "YD100", "work_type": "投诉", "work_name": "延误投诉",
            "text": REPLY, **changes}


def test_pending_keeps_only_respondable_orders_per_account():
    result = Ports().build()[PENDING_ACTION](ctx(PENDING_ACTION), {})
    assert [a["ok"] for a in result["accounts"]] == [True, False] and result["accounts"][1]["error"] == "登录已失效"
    assert [(i["slot"], i["external_id"], i["bill_code"]) for i in result["items"]] == [(0, "W1", "YD100")]
    assert "acct-" not in json.dumps({k: v for k, v in result.items() if k != "evidence_ref"}, ensure_ascii=False)


def test_pending_rejects_items_of_another_account():
    ports = Ports()
    ports.pending["acct-b"] = [message_item("W9", "acct-x")]
    with pytest.raises(PluginExecutionError) as error:
        ports.build()[PENDING_ACTION](ctx(PENDING_ACTION), {})
    assert error.value.code == "BROKER_SOURCE_INVALID"


@pytest.mark.parametrize("raw,state", [
    ({"ok": True, "verified": True}, "responded"),
    ({"ok": True}, "failed"),
    ({"ok": False, "error_code": "AUTH_REQUIRED", "status": "auth_required"}, "not_started"),
    ({"ok": False, "error_code": "REPLY_RULE_REJECTED", "error": "单个工单最多可响应2次!"}, "manual"),
    ({"ok": False, "error_code": "PROBLEM_NOT_FOUND"}, "gone"),
])
def test_respond_maps_the_business_result_and_passes_the_work_order_reference(raw, state):
    ports = Ports()
    ports.results["W1"] = raw
    result = ports.build()[RESPOND_ACTION](ctx(RESPOND_ACTION), respond_args())
    assert result["state"] == state
    assert ports.responds == [("acct-a", {"external_id": "W1", "BILL_CODE": "YD100", "WORK_TYPE": "投诉",
                                          "WORK_NAME": "延误投诉"}, REPLY)]


@pytest.mark.parametrize("changes", [{"slot": 2}, {"external_id": " W1"}, {"text": ""}, {"text": "x" * 501},
                                     {"bill_code": 1}])
def test_respond_rejects_bad_arguments(changes):
    with pytest.raises(PluginExecutionError):
        Ports().build()[RESPOND_ACTION](ctx(RESPOND_ACTION), respond_args(**changes))


def test_receive_only_for_yunda_and_sums_both_pools():
    with pytest.raises(PluginExecutionError):
        Ports().build()[RECEIVE_ACTION](ctx(RECEIVE_ACTION), {"slot": 0})
    ports = Ports("yunda")
    result = ports.build()[RECEIVE_ACTION](ctx(RECEIVE_ACTION), {"slot": 0})
    assert result["state"] == "received" and result["received"] == 3 and ports.receives == ["acct-a"]
    ports.results["receive"] = {"ok": False, "error_code": "WRITE_OUTCOME_UNKNOWN", "error": "待接单量没有减少"}
    assert ports.build()[RECEIVE_ACTION](ctx(RECEIVE_ACTION), {"slot": 0})["state"] == "failed"


def test_context_and_notice_validation():
    handlers = Ports().build()
    with pytest.raises(PluginExecutionError, match="context"):
        handlers[RESPOND_ACTION](ctx(PENDING_ACTION), respond_args())
    with pytest.raises(PluginExecutionError):
        handlers[NOTIFY_ACTION](ctx(NOTIFY_ACTION), {"text": "x" * 4001})
    assert handlers[NOTIFY_ACTION](ctx(NOTIFY_ACTION), {"text": "提醒"})["sent"] is True
    with pytest.raises(PluginExecutionError, match="require Yunda"):
        handlers[WECHAT_ACTION](ctx(WECHAT_ACTION), {"text": "提醒"})
    with pytest.raises(PluginExecutionError, match="arguments"):
        Ports("yunda").build()[WECHAT_ACTION](ctx(WECHAT_ACTION), {"text": "提醒", "recipient": "other"})


# -- 生产端口：交给消息中心同一处理入口的参数 ----------------------------------------------------

def test_production_ports_build_the_original_page_requests():
    from plugin_core_adapters.auto_respond import build_production_auto_respond_handler_map

    calls = []
    handlers = build_production_auto_respond_handler_map(
        cursor_secret=b"k" * 32,
        describe_account=lambda account_id: {"account_id": account_id, "system": account_id.split("-")[0],
                                             "session_profile": "p"},
        customer_action=lambda arguments: calls.append(arguments) or {"ok": True, "verified": True, "received": {}})
    handlers[RESPOND_ACTION](ctx(RESPOND_ACTION, ("ronghui-1",)), respond_args())
    handlers[RESPOND_ACTION](ctx(RESPOND_ACTION, ("yunda-1",)), respond_args())
    handlers[RECEIVE_ACTION](ctx(RECEIVE_ACTION, ("yunda-1",)), {"slot": 0})
    assert [(c["platform"], c["action"], c["kind"], c["operation"]) for c in calls] == [
        ("ronghui", "process", "work_order", "respond"), ("yunda", "process", "cssp", "prompt_resp"),
        ("yunda", "process", "cssp", "receive_all")]
    assert calls[0]["item"]["BILL_CODE"] == "YD100" and calls[0]["payload"] == {"HANDLE_CONTENT": REPLY, "automatic": True}
    assert calls[1]["payload"] == {"contact": "complainant", "dealContent": REPLY}


# -- 真实 ZIP --------------------------------------------------------------------------------

class KVPackagedHost(PackagedConnectorHost):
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


@pytest.mark.parametrize("package,system,unknown", [
    (PACKAGES[0], "ronghui", False), (PACKAGES[0], "ronghui", True), (PACKAGES[1], "yunda", False),
])
def test_real_zip_responds_and_notifies_through_the_host_connector(tmp_path, monkeypatch, package, system, unknown):
    from agent.automation_plugins.developer_v2 import build_service_v2_package
    monkeypatch.setattr("tests.service_v2_production_protocol_support.build_plugin_zip", build_service_v2_package)
    ports = Ports(system)
    if unknown:
        ports.results["X1"] = {"ok": False, "error_code": "WRITE_OUTCOME_UNKNOWN",
                               "error": "已查到本次响应记录，未能核对工单状态。"}
    ports.pending = {"isolated-acct": [message_item("X1", "isolated-acct", platform=system)]}
    ports.describe = lambda account_id: {"account_id": account_id, "system": system, "session_profile": "isolated"}
    ports.results["receive"] = {"ok": True, "verified": True, "received": {"receive": 0}}
    registry = ConnectorRegistry(build_auto_respond_connectors(ports.build()))
    version = json.loads((ROOT / package / "manifest.json").read_text())["version"]
    context = CoreBrokerInvocationContext(automation_id=f"isolated-{system}", plugin_version=version,
        tool_name=package, operation="service.invoke", action="run", role="__system__",
        account_bindings={"respond_source": ("isolated-acct",)})
    KVPackagedHost.documents = {}
    host = KVPackagedHost(tmp_path, package, registry, context, account_resolver=_AccountResolver(system=system))
    result = host.execute({"reply_text": REPLY}, operation="run", entrypoint="scheduler")
    if unknown:
        assert result["status"] == "FAILED" and result["meta"]["write_outcome"] == "WRITE_OUTCOME_UNKNOWN"
        assert "自动响应待核实" in ports.notices[0] and "已查到本次响应记录" in ports.notices[0]
        assert "不要重发" in ports.notices[0] and "自动响应没成功" not in ports.notices[0]
        host.execute({"reply_text": REPLY}, operation="run", entrypoint="console")
        assert len(ports.responds) == len(ports.notices) == 1
        return
    assert result["status"] == "SUCCESS", result
    assert result["meta"]["write_outcome"] == "WRITE_VERIFIED"
    expected = PROMPT if system == "yunda" else REPLY
    assert [(entry[0], entry[2]) for entry in ports.responds] == [("isolated-acct", expected)]
    assert expected in ports.notices[0]
    assert ports.wechat == (ports.notices if system == "yunda" else [])
    if system == "yunda":
        assert result["data"]["wechat_sent"] == result["data"]["feishu_sent"] == 1
    assert ports.receives == (["isolated-acct"] if system == "yunda" else [])
    assert "isolated-acct" not in json.dumps(result, ensure_ascii=False)
    result = host.execute({"reply_text": REPLY}, operation="run", entrypoint="console")
    assert result["status"] == "SUCCESS" and len(ports.responds) == len(ports.notices) == 1
    assert len(ports.wechat) == int(system == "yunda")


@pytest.mark.parametrize("readback", [2, 10, "lost_session"])
def test_yunda_zip_from_dated_list_through_original_page_and_notifications(tmp_path, monkeypatch, readback):
    """Only the upstream HTTP and message transports are simulated. A dateless query silently returns no rows."""
    from types import SimpleNamespace

    from agent.automation_plugins.developer_v2 import build_service_v2_package
    from agent.tms_runtime import monitoring, monitoring_window, monitoring_yunda
    from agent.tms_runtime.scripts import customer_service_problem
    from plugin_core_adapters import auto_respond

    events = []
    sent = []
    waiting = True
    submitted = False

    def response(data, status=200):
        return SimpleNamespace(status_code=status, json=lambda: data)

    def get(url, **kwargs):
        if url.endswith("/getUser"):
            return response({"code": 0, "User": {"userId": "synthetic-user"}})
        if url.endswith("/newTree"):
            return response({"data": [{"attributes": {"type": "3", "perms": "comp:sysCompDeal:" + name}}
                                      for name in ("receive", "promptResp", "firstReply")]})
        if url.endswith("/compDealPageQuery"):
            params = kwargs["params"]
            events.append("list")
            rows = []
            if not waiting and params.get("startTime") and params.get("endTime"):
                rows = [{"complaintId": "C1", "listId": "SYNTHETIC-1", "compTime": str(monitoring_window.today())}]
            return response({"rows": rows, "total": len(rows)})
        if url.endswith("/compInfo/C1"):
            events.append("readback" if submitted else "detail")
            if submitted and readback == "lost_session":
                return response({}, status=401)
            return response({"complaintId": "C1", "compStatus": readback if submitted else 10,
                             "comper": "合成投诉人", "comperPhone": "00001", "compContent": "请核实派送进度"})
        raise AssertionError("unexpected read")

    def post(url, **kwargs):
        nonlocal waiting, submitted
        if url.endswith("/receiveNumQuery"):
            return response(int(waiting))
        if url.endswith("/receive.do"):
            assert waiting and kwargs["params"] == {"receiveNum": 1}
            waiting = False
            events.append("receive")
        elif url.endswith("/promptResp.do"):
            assert not waiting and not submitted
            assert kwargs["params"] == {"complaintId": "C1", "putboundIdentity": "投诉人",
                                        "customerName": "合成投诉人", "callNumber": "00001", "dealContent": PROMPT}
            submitted = True
            events.append("prompt")
        else:
            raise AssertionError("unexpected write")
        return response({"code": 0})

    def notify(text):
        events.append("feishu")
        sent.append(text)
        return True

    async def wechat(text):
        events.append("wechat")
        sent.append(text)
        return True

    session = SimpleNamespace(get=get, post=post)
    monkeypatch.setattr(monitoring, "_open_session", lambda profile: session)
    monkeypatch.setattr(customer_service_problem, "_build_session", lambda platform, params: session)
    monkeypatch.setattr(auto_respond, "_notify", notify)
    monkeypatch.setattr("tests.service_v2_production_protocol_support.build_plugin_zip", build_service_v2_package)
    handlers = auto_respond.build_production_auto_respond_handler_map(
        cursor_secret=b"k" * 32, notify_wechat=wechat, customer_action=customer_service_problem.run_once,
        describe_account=lambda key: {"account_id": key, "system": "yunda", "session_profile": "isolated"})
    registry = ConnectorRegistry(build_auto_respond_connectors(handlers))
    version = json.loads((ROOT / PACKAGES[1] / "manifest.json").read_text())["version"]
    context = CoreBrokerInvocationContext(automation_id="isolated-yunda", plugin_version=version, tool_name=PACKAGES[1],
        operation="service.invoke", action="run", role="__system__",
        account_bindings={"respond_source": (monitoring_yunda.YUNDA_ACCOUNT_ID,)})
    KVPackagedHost.documents = {}
    host = KVPackagedHost(tmp_path, PACKAGES[1], registry, context, account_resolver=_AccountResolver(system="yunda"))
    result = host.execute({}, operation="run", entrypoint="scheduler")
    assert events[:7] == ["list", "receive", "list", "detail", "detail", "prompt", "readback"]
    if readback == 2:
        assert result["status"] == "SUCCESS" and result["data"]["responded"] == 1
        assert events[7:] == ["feishu", "wechat"] and sent[0] == sent[1]
        assert "请核实派送进度" in sent[0] and "SYNTHETIC-1" in sent[0]
    else:
        assert result["status"] == "FAILED" and result["data"]["failed"] == 1
        assert events[7:] == ["feishu"] and "不会自动重试" in sent[0]
    host.execute({}, operation="run", entrypoint="console")
    assert events.count("prompt") == events.count("feishu") == 1
    assert events.count("wechat") == int(readback == 2)
