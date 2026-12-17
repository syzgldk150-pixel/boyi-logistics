"""财务“派件账单”的 Console 边界：路由、权限、白名单转发与失败原因（虚构数据）。"""
import io
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from console.app import LocalDocFlowApp
from console.routes import finance
from shared.identity_permissions import SUPER_ADMIN
from shared.identity_routes import agent_permission, business_permission, console_permission


class Handler:
    def __init__(self):
        self.wfile = io.BytesIO()
        self.status = None
        self.current_admin_user = {"id": 7, "username": "fixture"}

    def send_response(self, status):
        self.status = status

    def send_header(self, *_args):
        pass

    def end_headers(self):
        pass

    def result(self):
        return json.loads(self.wfile.getvalue())


@pytest.fixture
def app():
    app = LocalDocFlowApp.__new__(LocalDocFlowApp)
    app.settings = SimpleNamespace(agent_timeout_seconds=2, app_title="测试")
    app._mysql_console_principal = lambda *args: {"actor_id": "7"}
    return app


def test_permissions():
    assert console_permission("GET", "/modules/finance/delivery-bills") == "finance:view"
    # 手机扫码分单结算页（2026-12-02）：打开只要查看权限，分给司机、确认、结算仍按各写接口的权限。
    assert console_permission("GET", "/modules/finance/delivery-bills/scan") == "finance:view"
    assert console_permission("GET", "/finance/delivery-bills") == "finance:view"
    assert console_permission("POST", "/finance/delivery-bills/confirm") == "finance:operate"
    assert console_permission("POST", "/finance/delivery-bills/rules/trial") == "finance:operate"
    for path in ("/finance/delivery-bills/rules", "/finance/delivery-bills/settings", "/finance/delivery-bills/rules/3/retire",
                 "/finance/delivery-bills/rules/3/value-added", "/finance/delivery-bills/rules/3/effective-date",
                 "/finance/delivery-bills/rules/3/effective-date/preview",
                 "/finance/delivery-bills/rules/reprice", "/finance/delivery-bills/rules/reprice/preview"):
        assert console_permission("POST", path) == SUPER_ADMIN
        assert agent_permission("POST", "/internal/v1/admin" + path) == SUPER_ADMIN
    for suffix in ("driver-manual", "driver-edits"):
        path = "/finance/delivery-bills/" + suffix
        assert console_permission("POST", path) == agent_permission("POST", "/internal/v1/admin" + path) == "finance:operate"
    assert agent_permission("GET", "/internal/v1/admin/finance/delivery-bills") == "finance:view"
    assert agent_permission("POST", "/internal/v1/admin/finance/delivery-bills/confirm") == "finance:operate"
    assert business_permission("delivery-bill-settlements") == "finance:view"
    # 批量上传单号后的查询只读：只有查看权限也能用。
    assert console_permission("POST", "/finance/delivery-bills/query") == "finance:view"
    assert agent_permission("POST", "/internal/v1/admin/finance/delivery-bills/query") == "finance:view"


def test_routes_dispatch():
    mock = Mock()
    assert finance.handle_get(mock, object(), "/modules/finance/delivery-bills", "", {})
    mock._render_delivery_bills.assert_called_once()
    assert finance.handle_get(mock, object(), "/modules/finance/delivery-bills/scan", "", {})
    mock._render_delivery_scan.assert_called_once()
    assert finance.handle_get(mock, object(), "/finance/delivery-bills", "", {"start": ["2026-11-01"]})
    assert mock._handle_delivery_bills_get.call_args.args[1] == "bill"
    assert finance.handle_get(mock, object(), "/finance/delivery-bills/rules", "", {})
    assert mock._handle_delivery_bills_get.call_args.args[1] == "rules"
    for suffix in ("effective-date", "effective-date/preview"):
        assert finance.handle_post(mock, object(), "/finance/delivery-bills/rules/12/" + suffix, "", {})
        assert mock._handle_delivery_bills_post.call_args.args[1:] == ("rules/" + suffix, "12")
    for action in ("query", "confirm", "revoke", "rules", "rules/trial", "settings", "driver-edits", "driver-manual",
                   "rules/reprice", "rules/reprice/preview"):
        assert finance.handle_post(mock, object(), f"/finance/delivery-bills/{action}", "", {})
        assert mock._handle_delivery_bills_post.call_args.args[1] == action
    assert finance.handle_post(mock, object(), "/finance/delivery-bills/rules/12/retire", "", {})
    assert mock._handle_delivery_bills_post.call_args.args[1:] == ("rules/retire", "12")
    assert finance.handle_post(mock, object(), "/finance/delivery-bills/rules/12/value-added", "", {})
    assert mock._handle_delivery_bills_post.call_args.args[1:] == ("rules/value-added", "12")
    assert not finance.handle_post(mock, object(), "/finance/delivery-bills/other", "", {})
    # 2026-11-26 起增值费取融辉结算明细，人工增值费接口已删除。
    assert not finance.handle_post(mock, object(), "/finance/delivery-bills/fees/save", "", {})


def test_query_is_forwarded_and_reason_kept(app):
    calls = []

    def agent(method, endpoint, **kwargs):
        calls.append((method, endpoint, kwargs))
        return {"ok": True, "data": {"rows": []}}

    app._agent_request = agent
    handler = Handler()
    app._handle_delivery_bills_get(handler, "bill", {"start": ["2026-11-01"], "end": ["2026-11-24"], "x": ["1"]})
    assert handler.status == 200
    assert calls[0][:2] == ("GET", "/internal/v1/admin/finance/delivery-bills?start=2026-11-01&end=2026-11-24")
    assert calls[0][2]["console_principal"] == {"actor_id": "7"}

    bad = Handler()
    app._handle_delivery_bills_get(bad, "bill", {"start": ["2026/11/01"], "end": ["2026-11-24"]})
    assert bad.status == 400

    app._agent_request = lambda *a, **k: {"ok": False, "status": 502,
                                          "error": {"code": "DELIVERY_SETTLEMENT_UNAVAILABLE", "message": "融辉结算明细读取失败：登录已失效"}}
    failed = Handler()
    app._handle_delivery_bills_get(failed, "bill", {"start": ["2026-11-01"], "end": ["2026-11-24"]})
    assert failed.status == 502 and "登录已失效" in failed.result()["message"]

    app._mysql_console_principal = lambda *args: None
    denied = Handler()
    app._handle_delivery_bills_get(denied, "rules", {})
    assert denied.status == 403


def test_writes_forward_only_allowed_fields_with_the_browser_request_id(app):
    calls = []
    app._agent_request = lambda method, endpoint, **kwargs: calls.append((method, endpoint, kwargs)) or {"ok": True, "data": {}}
    app._finance_write_body = lambda handler: ({"snapshot_id": "s", "items": [{"tracking_number": "R1"}],
                                                "ronghui_amount": "999"}, object(), "11111111-2222-4333-8444-555555555555")
    handler = Handler()
    app._handle_delivery_bills_post(handler, "confirm")
    assert handler.status == 200
    method, endpoint, kwargs = calls[-1]
    assert (method, endpoint) == ("POST", "/internal/v1/admin/finance/delivery-bills/confirm")
    assert kwargs["payload"] == {"snapshot_id": "s", "items": [{"tracking_number": "R1"}],
                                 "request_id": "11111111-2222-4333-8444-555555555555"}

    app._finance_write_body = lambda handler: ({"include_types": [], "exclude_types": [],
                                                "value_added_types": ["付上楼费收入"], "no_fee_methods": ["自提"],
                                                "expected_revision": 3, "other": 1}, object(), "sid")
    app._handle_delivery_bills_post(Handler(), "settings")
    assert calls[-1][2]["payload"] == {"include_types": [], "exclude_types": [],
                                       "value_added_types": ["付上楼费收入"], "no_fee_methods": ["自提"],
                                       "expected_revision": 3, "request_id": "sid"}

    app._finance_write_body = lambda handler: ({"start": "2026-11-01", "end": "2026-11-29", "codes": ["R2", "R1"],
                                                "snapshot_id": "x"}, object(), "qid")
    app._handle_delivery_bills_post(Handler(), "query")
    assert calls[-1][1] == "/internal/v1/admin/finance/delivery-bills/query"
    assert calls[-1][2]["payload"] == {"start": "2026-11-01", "end": "2026-11-29", "codes": ["R2", "R1"]}

    app._finance_write_body = lambda handler: ({"codes": ["R1"], "preview_driver_id": 3, "driver_id": 4,
                                                "delivery_fee": "1"}, object(), "qid")
    app._handle_delivery_bills_post(Handler(), "query")
    assert calls[-1][2]["payload"] == {"codes": ["R1"], "preview_driver_id": 3}

    app._finance_write_body = lambda handler: ({"expected_revision": 2}, object(), "rid")
    app._handle_delivery_bills_post(Handler(), "rules/retire", "12")
    assert calls[-1][1] == "/internal/v1/admin/finance/delivery-bills/rules/12/retire"
    assert calls[-1][2]["payload"] == {"expected_revision": 2, "request_id": "rid"}

    # 每版规则勾选算给司机的增值费（2026-12-04）：只转发版本号与勾选。
    chosen = [{"fee_kind": "k1", "fee_name": "上楼费", "ronghui_type": "付上楼费收入"}]
    app._finance_write_body = lambda handler: ({"expected_revision": 2, "value_added": chosen, "amount": "9"}, object(), "vid")
    app._handle_delivery_bills_post(Handler(), "rules/value-added", "12")
    assert calls[-1][1] == "/internal/v1/admin/finance/delivery-bills/rules/12/value-added"
    assert calls[-1][2]["payload"] == {"expected_revision": 2, "value_added": chosen, "request_id": "vid"}

    app._finance_write_body = lambda handler: None
    before = len(calls)
    app._handle_delivery_bills_post(Handler(), "confirm")
    assert len(calls) == before


def test_driver_routes_permissions_and_forwarding(app):
    """2026-12-01 分给司机与司机结算单：作废结算单只允许超级管理员，其余按财务权限；只转发白名单字段。"""
    assert console_permission("POST", "/finance/delivery-bills/assign") == "finance:operate"
    assert console_permission("POST", "/finance/delivery-bills/drivers/3") == "finance:operate"
    assert console_permission("POST", "/finance/delivery-bills/driver-settlements/4/paid") == "finance:operate"
    assert console_permission("POST", "/finance/delivery-bills/driver-settlements/4/void") == SUPER_ADMIN
    assert console_permission("GET", "/finance/delivery-bills/driver-settlements/candidates") == "finance:view"
    mock = Mock()
    for path, action in (("/finance/delivery-bills/drivers", "drivers"), ("/finance/delivery-bills/driver-settlements", "settlements"),
                         ("/finance/delivery-bills/driver-settlements/candidates", "candidates")):
        assert finance.handle_get(mock, object(), path, "", {})
        assert mock._handle_delivery_bills_get.call_args.args[1] == action
    assert finance.handle_get(mock, object(), "/finance/delivery-bills/driver-settlements/9", "", {})
    assert mock._handle_delivery_bills_get.call_args.args[1:] == ("settlement", {}, "9")
    assert console_permission("POST", "/finance/delivery-bills/driver-settlements/4/edit") == SUPER_ADMIN
    assert console_permission("POST", "/finance/delivery-bills/driver-drafts") == "finance:operate"
    assert agent_permission("POST", "/internal/v1/admin/finance/delivery-bills/driver-drafts") == "finance:operate"
    for action in ("assign", "drivers", "driver-settlements", "driver-drafts"):
        assert finance.handle_post(mock, object(), f"/finance/delivery-bills/{action}", "", {})
        assert mock._handle_delivery_bills_post.call_args.args[1] == action
    assert finance.handle_post(mock, object(), "/finance/delivery-bills/drivers/3", "", {})
    assert mock._handle_delivery_bills_post.call_args.args[1:] == ("drivers/update", "3")
    assert finance.handle_post(mock, object(), "/finance/delivery-bills/driver-settlements/4/void", "", {})
    assert mock._handle_delivery_bills_post.call_args.args[1:] == ("driver-settlements/void", "4")

    calls = []
    app._agent_request = lambda method, endpoint, **kwargs: calls.append((method, endpoint, kwargs)) or {"ok": True, "data": {}}
    app._finance_write_body = lambda handler: ({"snapshot_id": "s", "items": [], "driver_id": 3, "payable_total": "1"},
                                               object(), "aid")
    app._handle_delivery_bills_post(Handler(), "assign")
    assert calls[-1][1:] == ("/internal/v1/admin/finance/delivery-bills/assign",
                             {"payload": {"snapshot_id": "s", "items": [], "driver_id": 3, "request_id": "aid"},
                              "timeout": 60, "console_principal": {"actor_id": "7"}})
    app._finance_write_body = lambda handler: ({"expected_revision": 2, "status": "x"}, object(), "vid")
    app._handle_delivery_bills_post(Handler(), "driver-settlements/edit", "4")
    assert calls[-1][1] == "/internal/v1/admin/finance/delivery-bills/driver-settlements/4/edit"
    app._handle_delivery_bills_post(Handler(), "driver-settlements/void", "4")
    assert calls[-1][1] == "/internal/v1/admin/finance/delivery-bills/driver-settlements/4/void"
    assert calls[-1][2]["payload"] == {"expected_revision": 2, "request_id": "vid"}
    app._finance_write_body = lambda handler: ({"name": "王五", "expected_revision": 1}, object(), "did")
    app._handle_delivery_bills_post(Handler(), "drivers/update", "3")
    assert calls[-1][1] == "/internal/v1/admin/finance/delivery-bills/drivers/3"

    app._finance_write_body = lambda handler, **kwargs: ({"driver_id": 3, "draft_id": 7, "action": "delete", "expected_revision": 8,
                                                 "payable_total": "90"}, object(), "d")
    app._handle_delivery_bills_post(Handler(), "driver-drafts")
    assert calls[-1][2]["payload"] == {"driver_id": 3, "draft_id": 7, "action": "delete", "expected_revision": 8,
                                      "request_id": "d"}
    app._handle_delivery_bills_get(Handler(), "candidates", {"driver_id": ["3"], "draft_id": ["7"]})
    assert calls[-1][1].endswith("/candidates?driver_id=3&draft_id=7")
    app._handle_delivery_bills_get(Handler(), "candidates", {"driver_id": ["3"], "start": ["2026-11-01"], "end": [""]})
    assert calls[-1][1] == "/internal/v1/admin/finance/delivery-bills/driver-settlements/candidates?driver_id=3&start=2026-11-01"
    bad = Handler()
    app._handle_delivery_bills_get(bad, "candidates", {"driver_id": ["3&x=1"]})
    assert bad.status == 400
    app._handle_delivery_bills_get(Handler(), "settlement", {}, "9")
    assert calls[-1][1] == "/internal/v1/admin/finance/delivery-bills/driver-settlements/9"


def test_ronghui_types_are_forwarded_for_viewers(app):
    """2026-12-06：派送费规则的结算类型下拉每次从原站读，只读，查看权限即可，原因原样带回。"""
    assert console_permission("GET", "/finance/delivery-bills/ronghui-types") == "finance:view"
    assert agent_permission("GET", "/internal/v1/admin/finance/delivery-bills/ronghui-types") == "finance:view"
    assert business_permission("delivery-bill-balance-types") == "finance:view"
    mock = Mock()
    assert finance.handle_get(mock, object(), "/finance/delivery-bills/ronghui-types", "", {})
    assert mock._handle_delivery_bills_get.call_args.args[1] == "ronghui_types"
    calls = []
    app._agent_request = lambda method, endpoint, **kwargs: calls.append((method, endpoint, kwargs)) or {
        "ok": True, "data": {"options": [{"type": "付其他费用", "recent_amount": "10"}]}}
    handler = Handler()
    app._handle_delivery_bills_get(handler, "ronghui_types", {})
    assert handler.status == 200 and calls[0][:2] == ("GET", "/internal/v1/admin/finance/delivery-bills/ronghui-types")
    assert calls[0][2]["timeout"] == 60
    app._agent_request = lambda *a, **k: {"ok": False, "status": 502,
                                          "error": {"code": "DELIVERY_TYPES_UNAVAILABLE", "message": "融辉结算类型读取失败：登录已失效"}}
    failed = Handler()
    app._handle_delivery_bills_get(failed, "ronghui_types", {})
    assert failed.status == 502 and "登录已失效" in failed.result()["message"]


def test_delivery_grid_forwards_full_batch_once_and_preserves_other_body_limits(app):
    from uuid import uuid4

    request_id = str(uuid4())
    app._require_same_origin_write = lambda handler: True
    app._agent_request = Mock(return_value={"ok": True, "data": {"updated": 5000}})
    changes = {"arrival_date": "2026-12-17", "settlement_weight": "1000000.0000", "delivery_fee": "1000000.0000",
               "value_added_total": "1000000.0000", "extra_fee": "1000000.0000", "extra_fee_reason": "搬" * 200,
               "to_pay_amount": "1000000.0000"}
    rows = [{"tracking_number": f"R{i:063}", "revision": 4294967295, "changes": changes} for i in range(5000)]
    payload = json.dumps({"driver_id": 3, "request_id": request_id, "items": rows}, ensure_ascii=False).encode()
    assert 512 * 1024 < len(payload) < 8 * 1024**2

    def post(action, length):
        handler = Handler()
        handler.headers = {"Content-Type": "application/json", "Content-Length": str(length),
                           "X-Browser-Request-UUID": request_id}
        handler.rfile = io.BytesIO(payload)
        app._handle_delivery_bills_post(handler, action)
        return handler.result()

    assert post("driver-edits", len(payload))["ok"]
    assert app._agent_request.call_count == 1 and app._agent_request.call_args.kwargs["payload"]["items"] == rows
    for action, limit in (("driver-edits", 8192), ("driver-manual", 8192), ("driver-drafts", 1024),
                          ("driver-settlements", 1024), ("extra-fee", 512), ("confirm", 512)):
        failure = post(action, limit * 1024 + 1)
        assert not failure["ok"] and f"{limit}KB" in failure["message"]
    assert app._agent_request.call_count == 1
