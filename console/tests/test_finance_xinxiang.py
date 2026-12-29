"""Read-only finance preview, query isolation and Excel/PDF downloads with synthetic replies."""
from datetime import timedelta
from io import BytesIO
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from openpyxl import load_workbook

from console.app import LocalDocFlowApp
from console.routes import finance
from console.services import finance_xinxiang as xx
from console.tests.test_finance_platform_bills import Handler
from shared import xinxiang_reconciliation as rules
from shared.identity_routes import console_permission

DAY = "2026-01-31"
END = "2026-02-01"
PICKERS = ("样例甲", "样例乙")
HEADERS = {"X-Requested-With": "XinxiangReconciliation"}


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setattr(rules, "PICKERS", PICKERS)
    monkeypatch.setattr(xx, "PICKERS", PICKERS)
    app = LocalDocFlowApp.__new__(LocalDocFlowApp)
    app.settings = SimpleNamespace(app_title="测试", agent_timeout_seconds=2)
    app._receipt_attachment_context = lambda: {"_console_principal": {"actor_id": "10"}}
    app._agent_request = Mock(side_effect=lambda *args, **kw: _reply(kw["payload"]["params"]["target_date"]))
    return app


def _reply(day, *, account="demo", count=1):
    rows = [{"运单编号": f"{day}-{i:04d}", "取件员": PICKERS[0 if day == DAY else 1], "发件日期": day,
             "录单运费": "12.30", "结算重量": "10.50", "件数": "2", "到付款": "60.00",
             "寄件手机": "0000000", "收货电话": "0000001"} for i in range(count)]
    return {"ok": True, "data": {"date": day, "rows": rows, "errors": [], "account_id": account}}


def _get(app, action, *, headers=HEADERS, **params):
    handler = Handler()
    handler.headers = headers
    handler.send_header = Mock()
    path = f"/finance/xinxiang/{action}"
    assert console_permission("GET", path) == "finance:view"
    assert finance.handle_get(app, handler, path, path, {key: [value] for key, value in params.items()})
    return handler


def _ready(app, start=DAY, end=END):
    response = _get(app, "query", start=start, end=end)
    assert response.status == 200
    data = response.result()["data"]
    time_limit = monotonic() + 4
    while data["status"] == "running":
        assert monotonic() < time_limit
        sleep(0.005)
        data = _get(app, "progress", id=data["id"]).result()["data"]
    return data


def test_render_page_and_range_export_are_read_only_and_consistent(app):
    app.template_env = Mock()
    app.template_env.get_template.return_value.render.return_value = "<html></html>"
    handler = Handler()
    assert finance.handle_get(app, handler, "/modules/finance/xinxiang", "", {})
    app.template_env.get_template.assert_called_once_with("finance_xinxiang.html")
    assert app.template_env.get_template.return_value.render.call_args.kwargs["columns"] == rules.COLUMNS
    data = _ready(app)
    assert "account_id" not in data
    assert data["completed_days"] == data["total_days"] == 2
    assert data["status"] == "ready"
    assert data["summary"]["total"] == "30.03"
    assert [c.kwargs["payload"]["params"] for c in app._agent_request.call_args_list] == [
        {"target_date": DAY}, {"target_date": END}]
    for call in app._agent_request.call_args_list:
        assert call.args == ("POST", "/internal/v1/mcp/business/xinxiang-reconciliation")
        assert call.kwargs["console_principal"] == {"actor_id": "10"}
    app._agent_request.reset_mock()
    download = _get(app, "export", id=data["id"])
    assert download.status == 200
    app._agent_request.assert_not_called()
    headers = dict(c.args for c in download.send_header.call_args_list)
    assert headers["Content-Type"] == xx._XLSX and headers["Cache-Control"] == "no-store"
    book = load_workbook(BytesIO(download.wfile.getvalue()), read_only=True)
    try:
        assert book.sheetnames == ["新湘对账"]
        sheet = book.active
        assert sheet["M3"].value == 30.03 and sheet["I7"].value == 4
        assert sheet["O5"].value == PICKERS[0] and sheet["O6"].value == PICKERS[1]
    finally:
        book.close()


def test_both_downloads_reuse_verified_preview_without_requery(app):
    data = _ready(app)
    app._agent_request.reset_mock()
    for fmt, expected, signature in (("xlsx", xx._XLSX, b"PK"), ("pdf", "application/pdf", b"%PDF-")):
        download = _get(app, "export", id=data["id"], format=fmt)
        assert download.status == 200
        headers = dict(c.args for c in download.send_header.call_args_list)
        assert headers["Content-Type"] == expected and headers["Cache-Control"] == "no-store"
        assert headers["Content-Disposition"].endswith(f"_{DAY}_{END}.{fmt}")
        assert download.wfile.getvalue().startswith(signature)
    assert _get(app, "export", id=data["id"], format="csv").status == 400
    app._agent_request.assert_not_called()


def test_unprintable_glyph_keeps_excel_available(app):
    reply = _reply(DAY)
    reply["data"]["rows"][0]["货物名称"] = "配件📦"
    app._agent_request.side_effect = [reply]
    key = _ready(app, end=DAY)["id"]
    pdf = _get(app, "export", id=key, format="pdf")
    assert pdf.status == 422 and "Excel" in pdf.result()["message"]
    assert _get(app, "export", id=key, format="xlsx").status == 200


@pytest.mark.parametrize("start,end", [(END, DAY), ("2026-02-30", END), ("", ""), ("20260131", END)])
def test_invalid_period_rejected_before_call(app, start, end):
    assert _get(app, "query", start=start, end=end).status == 400
    app._agent_request.assert_not_called()


def test_complete_long_period_no_selected_row_limit(app):
    app._agent_request.side_effect = lambda *args, **kw: _reply(kw["payload"]["params"]["target_date"], count=16)
    end = (rules.parse_day(DAY) + timedelta(days=31)).isoformat()
    data = _ready(app, end=end)
    assert data["completed_days"] == data["total_days"] == 32
    assert data["summary"]["orders"] == len(data["rows"]) == 512
    assert app._agent_request.call_count == 32


@pytest.mark.parametrize("second", [
    {"ok": False, "error_code": "BLOCKED_LOGIN", "error": "raw upstream body"},
    {"ok": True, "data": {}}, _reply(DAY), _reply(END, account="changed"),
    {"ok": True, "data": {**_reply(END)["data"], "errors": ["寄件填仓：分页不完整。"]}},
])
def test_partial_or_changed_source_does_not_generate_a_total_or_download(app, second):
    app._agent_request.side_effect = [_reply(DAY), second]
    data = _ready(app)
    assert data["status"] == "incomplete" and data["summary"] is None
    assert data["rows"][0]["发件日期"] == DAY and END in data["errors"][0]
    assert "raw upstream body" not in str(data)
    for fmt in ("pdf", "xlsx"):
        assert _get(app, "export", id=data["id"], format=fmt).status == 409


def test_empty_is_not_a_failed_query_or_a_zero_bill(app):
    app._agent_request.side_effect = [_reply(DAY, count=0)]
    data = _ready(app, end=DAY)
    assert data["status"] == "empty" and not data["errors"] and data["summary"] is None
    for fmt in ("pdf", "xlsx"):
        assert _get(app, "export", id=data["id"], format=fmt).status == 409


def test_preview_is_short_lived_and_cannot_be_fetched_by_a_different_admin(app):
    key = _ready(app)["id"]
    assert _get(app, "export", id=key, headers={}, format="pdf").status == 403
    for context, status in [(None, 403), ({"_console_principal": {"actor_id": "11"}}, 404)]:
        app._receipt_attachment_context = lambda: context
        assert _get(app, "progress", id=key).status == status
        for fmt in ("pdf", "xlsx"):
            assert _get(app, "export", id=key, format=fmt).status == status
    app._receipt_attachment_context = lambda: {"_console_principal": {"actor_id": "10"}}
    app._xinxiang_previews.previews["10"].touched -= xx._PREVIEW_TTL + 1
    assert _get(app, "export", id=key).status == 404


def test_superseded_lookup_cannot_overwrite_a_newer_preview(app):
    started, resume, finished = Event(), Event(), Event()

    def wait_first(*args, **kwargs):
        day = kwargs["payload"]["params"]["target_date"]
        if day == DAY:
            started.set()
            resume.wait(timeout=4)
            finished.set()
        return _reply(day)

    app._agent_request.side_effect = wait_first
    original = _get(app, "query", start=DAY, end=END).result()["data"]
    try:
        assert started.wait(timeout=3)
        assert _get(app, "query", start=DAY, end=END).result()["data"]["id"] == original["id"]
        assert _get(app, "export", id=original["id"]).status == 409
        newer = _ready(app, start=END)
    finally:
        resume.set()
    assert finished.wait(timeout=3)
    assert _get(app, "progress", id=original["id"]).status == 404
    assert _get(app, "progress", id=newer["id"]).result()["data"] == newer
    assert app._agent_request.call_count == 2


def test_stage_uses_only_owner_bound_completed_server_preview(app):
    from uuid import uuid4
    from console.tests.test_finance_ledger_routes import JsonHandler

    repo = Mock(book_id=1)
    app._finance_ledger_repository = Mock()
    app._finance_ledger_repository.for_book.return_value = repo
    repo.stage_xinxiang.return_value = {"id": 123, "end": END, "duplicate": False}
    bill = _ready(app)
    path = "/finance/imports/xinxiang"
    assert console_permission("GET", path) == "finance:view"
    assert console_permission("POST", path) == "finance:operate"
    assert console_permission("POST", path + "/excel") == "finance:operate"

    def post(owner, *, extra=None, origin="http://console.test"):
        h = JsonHandler({"request_id": str(uuid4()), "origin": "system", "preview_id": bill["id"], **(extra or {})},
                        user={"id": owner, "username": "操作员"}, origin=origin)
        assert finance.handle_post(app, h, path, path, {})
        return h

    assert post(11).status == 400
    assert post(10, extra={"amount": "99"}).status == 400
    assert post(10, extra={"account_id": "another"}).status == 400
    assert post(10, origin="http://elsewhere.test").status == 403
    repo.stage_xinxiang.assert_not_called()
    app._agent_request.reset_mock()
    assert post(10).result()["data"]["id"] == 123
    args = repo.stage_xinxiang.call_args
    assert args.args[0]["account_id"] == "demo" and args.args[0]["rows"] == bill["rows"]
    assert args.kwargs["actor"].actor_id == "10"
    assert app._finance_ledger_repository.for_book.call_args.args[-1] == "assign"
    app._agent_request.assert_not_called()
    app._xinxiang_previews.previews["10"].touched -= xx._PREVIEW_TTL + 1
    assert post(10).status == 400
    assert repo.stage_xinxiang.call_count == 1


def test_excel_preview_is_bound_to_book_and_operator_and_never_replaces_live_statement(app):
    from shared.finance.errors import FinanceValidationError

    bill = _ready(app)
    previews = app._xinxiang_previews
    workbook = previews.workbook("10", 9, bill, "test-account")
    assert previews.for_import("10", 9, workbook["id"], "excel")["account_id"] == "test-account"
    for owner, book, origin in (("10", 10, "excel"), ("11", 9, "excel"), ("10", 9, "system")):
        with pytest.raises(FinanceValidationError):
            previews.for_import(owner, book, workbook["id"], origin)
    assert previews.for_import("10", 9, bill["id"], "system")["account_id"] == "demo"


def test_refresh_requires_assign_and_rejects_client_charges_and_scope(app):
    from uuid import uuid4
    from console.tests.test_finance_ledger_routes import JsonHandler

    repo = Mock(book_id=2)
    app._finance_ledger_repository = Mock()
    app._finance_ledger_repository.for_book.return_value = repo
    repo.refresh_xinxiang.return_value = {"id": 123, "sync": {"job": "already-running"}}
    path = "/finance/imports/xinxiang/refresh"
    assert console_permission("POST", path) == "finance:operate"

    def post(**body):
        handler = JsonHandler({"request_id": str(uuid4()), "id": 123, **body}, user={"id": 10, "username": "示例"})
        assert finance.handle_post(app, handler, path, path, {})
        return handler

    for unsafe in ({"rows": []}, {"account": "wrong"}, {"waybills": ["X"]}, {"amount": "5"}):
        assert post(**unsafe).status == 400
    repo.refresh_xinxiang.assert_not_called()
    assert post().result()["data"] == {"id": 123}
    assert app._finance_ledger_repository.for_book.call_args.args[-1] == "assign"
    app._agent_request.assert_not_called()


def test_auto_sync_batches_only_bound_statement_and_rejects_second_batch_failure(app):
    context = app._receipt_attachment_context()
    codes = [f"00{i:03}" for i in range(51)]

    def success(*args, **kwargs):
        assert args == ("POST", "/internal/v1/mcp/business/platform-prepay-bills")
        params = kwargs["payload"]["params"]
        assert kwargs["console_principal"] == context["_console_principal"]
        assert set(params) == {"platform", "action", "account_id", "waybills"}
        assert params["account_id"] == "yunda_default" and params["action"] == "waybill_detail"
        scoped = params["waybills"]
        return {"ok": True, "data": {**params, "rows": [{"shipment_id": n} for n in scoped],
                                     "total": len(scoped), "fetched_at": DAY + " 18:07:30"}}

    app._agent_request.side_effect = success
    actual, at = xx._read_charges(app, context, "yunda_default", codes)
    assert [r["shipment_id"] for r in actual] == codes and at == DAY + " 18:07:30"
    assert [len(c.kwargs["payload"]["params"]["waybills"]) for c in app._agent_request.call_args_list] == [50, 1]
    with pytest.raises(xx.FinanceValidationError):
        xx._read_charges(app, context, "some-other-account", codes)
    assert app._agent_request.call_count == 2

    def broken(*args, **kwargs):
        if len(kwargs["payload"]["params"]["waybills"]) == 1:
            return {"ok": False, "error_code": "AUTH_REQUIRED", "error": "untrusted message"}
        return success(*args, **kwargs)

    app._agent_request.side_effect = broken
    repo = Mock()
    repo.xinxiang_pull_scope.return_value = "yunda_default", codes
    xx._match_charges(app, repo, context, 5, "job", "fixture-user")
    repo.finish_xinxiang.assert_called_once()
    result = repo.finish_xinxiang.call_args.kwargs
    assert "rows" not in result and "登录" in result["error"] and "untrusted" not in result["error"]


@pytest.mark.parametrize("wrong", [{"platform": "ronghui"}, {"action": "detail"}, {"account_id": "wrong"},
                                   {"waybills": ["009"]}, {"rows": [{"shipment_id": "01"}]}, {"total": 2},
                                   {"total": True}, {"fetched_at": None}])
def test_auto_sync_requires_exact_response_scope(app, wrong):
    app._agent_request.side_effect = None
    app._agent_request.return_value = {"ok": True, "data": {
        "platform": "yunda", "action": "waybill_detail", "account_id": "yunda_default",
        "waybills": ["001"], "rows": [{"shipment_id": "001"}], "fetched_at": DAY + " 18:00:00", "total": 1, **wrong}}
    with pytest.raises(xx.FinanceValidationError):
        xx._read_charges(app, app._receipt_attachment_context(), "yunda_default", ["001"])
