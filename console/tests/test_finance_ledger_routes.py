"""Finance ledger Console boundary: routes, permissions and the write-request gate."""
import io
import json
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from console.app import LocalDocFlowApp
from console.routes import finance
from shared.finance import FinanceActor, FinanceError
from shared.identity_permissions import SUPER_ADMIN
from shared.identity_routes import console_permission


class JsonHandler:
    def __init__(self, payload=None, *, user=None, origin="http://console.test", header_id=None, content_type="application/json"):
        payload = {} if payload is None else payload
        body = json.dumps(payload).encode()
        self.current_admin_user = user if user is not None else {"id": 7, "username": "fixture", "display_name": "测试会计"}
        self.headers = {"X-Finance-Book": "1", "Host": "console.test", "Origin": origin, "Content-Type": content_type,
                        "Content-Length": str(len(body)),
                        "X-Browser-Request-UUID": payload.get("request_id", "") if header_id is None else header_id}
        self.rfile = io.BytesIO(body)
        self.wfile = io.BytesIO()
        self.status = None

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
    app.settings = SimpleNamespace(agent_timeout_seconds=2)
    app._finance_ledger_repository = Mock()
    app._finance_ledger_repository.for_book.return_value = app._finance_ledger_repository
    return app


@pytest.mark.parametrize(("method", "path", "permission"), [
    ("GET", "/finance/query-presets", "finance:view"),
    ("POST", "/finance/query-presets", "finance:operate"),
    ("GET", "/finance/daily-checks", "finance:view"),
    ("POST", "/finance/daily-checks", "finance:operate"),
    ("POST", "/finance/cash-flow/allocations", "finance:operate"),
    ("POST", "/finance/cash-flow/allocations/24/review", SUPER_ADMIN),
    ("POST", "/finance/assets/import", "finance:operate"),
    ("POST", "/finance/assets/import/confirm", "finance:operate"),
    ("GET", "/finance/vouchers", "finance:view"),
    ("GET", "/finance/reports/trial-balance", "finance:view"),
    ("GET", "/finance/settings", "finance:view"),
    ("POST", "/finance/vouchers", "finance:operate"),
    ("POST", "/finance/vouchers/12", "finance:operate"),
    ("POST", "/finance/vouchers/12/submit", "finance:operate"),
    ("POST", "/finance/vouchers/12/delete", "finance:operate"),
    ("POST", "/finance/vouchers/12/cancel", SUPER_ADMIN),
    ("POST", "/finance/transfer-templates", SUPER_ADMIN),
    ("POST", "/finance/transfer-templates/3/delete", SUPER_ADMIN),
    ("POST", "/finance/close-rules", SUPER_ADMIN),
    ("POST", "/finance/transfers/generate", "finance:operate"),
    ("POST", "/finance/vouchers/12/flag", "finance:operate"),
    ("GET", "/finance/transfers", "finance:view"),
    ("POST", "/finance/settings", SUPER_ADMIN),
    ("POST", "/finance/accounts", SUPER_ADMIN),
    ("POST", "/finance/accounts/100201", SUPER_ADMIN),
    ("POST", "/finance/accounts/100201/delete", SUPER_ADMIN),
    ("GET", "/finance/open-items", "finance:view"),
    ("POST", "/finance/parties", "finance:operate"),
    ("POST", "/finance/allocations", "finance:operate"),
    ("POST", "/finance/allocations/9/reverse", "finance:operate"),
    ("GET", "/finance/waybills", "finance:view"),
    ("POST", "/finance/waybills/15/confirm", "finance:operate"),
    ("POST", "/finance/waybills/confirm-batch", "finance:operate"),
    ("POST", "/finance/doc-rules/prepaid", SUPER_ADMIN),
    ("POST", "/finance/sources", SUPER_ADMIN),
    ("POST", "/finance/sources/4", SUPER_ADMIN),
    ("POST", "/finance/sources/4/files", "finance:operate"),
    ("GET", "/finance/sources/4/batches", "finance:view"),
    ("GET", "/finance/periods/2026-10", "finance:view"),
    ("POST", "/finance/periods/2026-10/close", SUPER_ADMIN),
    ("POST", "/finance/periods/2026-10/reopen", SUPER_ADMIN),
    ("GET", "/finance/reports/balance-sheet", "finance:view"),
    ("GET", "/finance/exports/trial-balance.xlsx", "finance:view"),
    ("GET", "/finance/vouchers/gaps", "finance:view"),
    ("POST", "/finance/vouchers/review", "finance:operate"),
    ("POST", "/finance/vouchers/renumber/2026-12", "finance:operate"),
    ("GET", "/finance/voucher-templates", "finance:view"),
    ("POST", "/finance/voucher-templates", "finance:operate"),
    ("POST", "/finance/voucher-templates/3/delete", "finance:operate"),
    ("GET", "/finance/opening-balances", "finance:view"),
    ("POST", "/finance/opening-balances", "finance:operate"),
    ("POST", "/finance/opening-balances/import", "finance:operate"),
    # 财务第③期出纳：资金账户、收支类型、核对设置只给超级管理员；日记账、对账、报表按财务权限。
    ("GET", "/finance/cash/fund-accounts", "finance:view"),
    ("POST", "/finance/cash/fund-accounts", SUPER_ADMIN),
    ("POST", "/finance/cash/fund-accounts/3", SUPER_ADMIN),
    ("POST", "/finance/cash/categories", SUPER_ADMIN),
    ("POST", "/finance/cash/settings", SUPER_ADMIN),
    ("POST", "/finance/cash/journal", "finance:operate"),
    ("POST", "/finance/cash/journal/9/delete", "finance:operate"),
    ("POST", "/finance/cash/accounts/100201/statements/file/import", "finance:operate"),
    ("POST", "/finance/cash/accounts/100201/reconcile/auto", "finance:operate"),
    ("GET", "/finance/cash/reports/summary", "finance:view"),
    # 财务第④期固定资产：资产类别只给超级管理员；卡片、变动、凭证按财务权限。
    ("GET", "/finance/assets", "finance:view"),
    ("GET", "/finance/assets/3/ledger", "finance:view"),
    ("POST", "/finance/assets", "finance:operate"),
    ("POST", "/finance/assets/3/dispose", "finance:operate"),
    ("POST", "/finance/assets/changes/5/voucher", "finance:operate"),
    ("GET", "/finance/assets/categories", "finance:view"),
    ("POST", "/finance/assets/categories", SUPER_ADMIN),
    ("POST", "/finance/assets/categories/2/delete", SUPER_ADMIN),
    ("GET", "/finance/payroll/sheet", "finance:view"),
    ("POST", "/finance/payroll/sheets", "finance:operate"),
    ("POST", "/finance/payroll/sheets/2026-10/pay", "finance:operate"),
    ("POST", "/finance/payroll/employees/4", "finance:operate"),
    ("POST", "/finance/payroll/settings", SUPER_ADMIN),
    ("POST", "/finance/payroll/departments", SUPER_ADMIN),
    ("POST", "/finance/payroll/items/2/delete", SUPER_ADMIN),
    ("POST", "/finance/payroll/social", SUPER_ADMIN),
    ("GET", "/finance/projects", "finance:view"),
    ("GET", "/finance/aux/balance", "finance:view"),
    ("POST", "/finance/projects", "finance:operate"),
    ("POST", "/finance/projects/3/delete", "finance:operate"),
    ("POST", "/finance/accounts/6601", SUPER_ADMIN),
])
def test_route_permissions(method, path, permission):
    assert console_permission(method, path) == permission


@pytest.mark.parametrize(("method", "path", "call"), [
    ("GET", "/finance/settings", ("_handle_finance_ledger_get", "settings")),
    ("GET", "/finance/reports/ledger", ("_handle_finance_ledger_get", "ledger")),
    ("GET", "/finance/vouchers/42", ("_handle_finance_ledger_get", "voucher", "42")),
    ("POST", "/finance/vouchers", ("_handle_finance_ledger_post", "voucher_create")),
    ("POST", "/finance/vouchers/42", ("_handle_finance_ledger_post", "voucher_update", "42")),
    ("POST", "/finance/vouchers/42/submit", ("_handle_finance_ledger_post", "voucher_submit", "42")),
    ("POST", "/finance/vouchers/42/cancel", ("_handle_finance_ledger_post", "voucher_cancel", "42")),
    ("POST", "/finance/vouchers/42/flag", ("_handle_finance_ledger_post", "voucher_flag", "42")),
    ("GET", "/finance/transfers", ("_handle_finance_ledger_get", "transfers")),
    ("GET", "/finance/transfer-templates", ("_handle_finance_ledger_get", "transfer_templates")),
    ("GET", "/finance/close-rules", ("_handle_finance_ledger_get", "close_rules")),
    ("POST", "/finance/transfer-templates", ("_handle_finance_ledger_post", "transfer_template_save")),
    ("POST", "/finance/transfer-templates/7/delete", ("_handle_finance_ledger_post", "transfer_template_delete", "7")),
    ("POST", "/finance/transfers/generate", ("_handle_finance_ledger_post", "transfer_generate")),
    ("POST", "/finance/close-rules", ("_handle_finance_ledger_post", "close_rules_save")),
    ("POST", "/finance/accounts/1002", ("_handle_finance_ledger_post", "account_update", "1002")),
    ("POST", "/finance/accounts/100201/delete", ("_handle_finance_ledger_post", "account_delete", "100201")),
    ("GET", "/finance/parties", ("_handle_finance_ledger_get", "parties")),
    ("GET", "/finance/parties/sender-candidates", ("_handle_finance_ledger_get", "sender_candidates")),
    ("GET", "/finance/open-items", ("_handle_finance_ledger_get", "open_items")),
    ("GET", "/finance/allocations", ("_handle_finance_ledger_get", "allocations")),
    ("GET", "/finance/reports/aging", ("_handle_finance_ledger_get", "aging")),
    ("GET", "/finance/reports/statement", ("_handle_finance_ledger_get", "statement")),
    ("POST", "/finance/parties", ("_handle_finance_ledger_post", "party_create")),
    ("POST", "/finance/parties/3", ("_handle_finance_ledger_post", "party_update", "3")),
    ("POST", "/finance/allocations", ("_handle_finance_ledger_post", "allocation_create")),
    ("POST", "/finance/allocations/auto-waybill", ("_handle_finance_ledger_post", "allocation_auto")),
    ("POST", "/finance/allocations/9/reverse", ("_handle_finance_ledger_post", "allocation_reverse", "9")),
    ("POST", "/finance/allocations/daily", ("_handle_finance_ledger_post", "allocation_daily")),
    ("GET", "/finance/waybills", ("_handle_finance_ledger_get", "waybill_postings")),
    ("GET", "/finance/doc-rules", ("_handle_finance_ledger_get", "doc_rules")),
    ("POST", "/finance/waybills/15/confirm", ("_handle_finance_ledger_post", "waybill_confirm", "15")),
    ("POST", "/finance/waybills/confirm-batch", ("_handle_finance_ledger_post", "waybill_confirm_batch")),
    ("POST", "/finance/doc-rules/collect", ("_handle_finance_ledger_post", "doc_rule_update", "到付")),
    ("GET", "/finance/sources", ("_handle_finance_ledger_get", "sources")),
    ("GET", "/finance/sources/4/batches", ("_handle_finance_ledger_get", "source_batches", "4")),
    ("GET", "/finance/sources/4/files", ("_handle_finance_ledger_get", "source_files", "4")),
    ("GET", "/finance/source-batches/8/lines", ("_handle_finance_ledger_get", "batch_lines", "8")),
    ("GET", "/finance/anomalies", ("_handle_finance_ledger_get", "anomalies")),
    ("POST", "/finance/sources", ("_handle_finance_ledger_post", "source_create")),
    ("POST", "/finance/sources/4", ("_handle_finance_ledger_post", "source_update", "4")),
    ("POST", "/finance/source-files/5/discard", ("_handle_finance_ledger_post", "source_file_discard", "5")),
    ("POST", "/finance/anomalies/7/acknowledge", ("_handle_finance_ledger_post", "anomaly_acknowledge", "7")),
    ("POST", "/finance/sources/4/files", ("_handle_finance_source_upload", "4")),
    ("GET", "/finance/periods/2026-10", ("_handle_finance_ledger_get", "period_status", "2026-10")),
    ("POST", "/finance/periods/2026-10/close", ("_handle_finance_ledger_post", "period_close", "2026-10")),
    ("POST", "/finance/periods/2026-10/reopen", ("_handle_finance_ledger_post", "period_reopen", "2026-10")),
    ("GET", "/finance/reports/profit-loss", ("_handle_finance_ledger_get", "profit_loss")),
    ("GET", "/finance/reports/balance-sheet", ("_handle_finance_ledger_get", "balance_sheet")),
    ("GET", "/finance/reports/cash-flow", ("_handle_finance_ledger_get", "cash_flow")),
    ("GET", "/finance/reports/waybill-margin", ("_handle_finance_ledger_get", "waybill_margin")),
    ("GET", "/finance/vouchers/gaps", ("_handle_finance_ledger_get", "voucher_gaps")),
    ("GET", "/finance/voucher-templates", ("_handle_finance_ledger_get", "voucher_templates")),
    ("GET", "/finance/opening-balances", ("_handle_finance_ledger_get", "opening_balances")),
    ("POST", "/finance/vouchers/review", ("_handle_finance_ledger_post", "voucher_review")),
    ("POST", "/finance/vouchers/renumber/2026-12", ("_handle_finance_ledger_post", "voucher_renumber", "2026-12")),
    ("POST", "/finance/voucher-templates", ("_handle_finance_ledger_post", "template_save")),
    ("POST", "/finance/voucher-templates/3/delete", ("_handle_finance_ledger_post", "template_delete", "3")),
    ("POST", "/finance/opening-balances", ("_handle_finance_ledger_post", "opening_save")),
    ("GET", "/finance/cash/fund-accounts", ("_handle_finance_ledger_get", "fund_accounts")),
    ("GET", "/finance/cash/journal", ("_handle_finance_ledger_get", "cash_journal")),
    ("GET", "/finance/cash/journal/9", ("_handle_finance_ledger_get", "cash_journal_entry", "9")),
    ("GET", "/finance/cash/reconcile", ("_handle_finance_ledger_get", "cash_reconcile")),
    ("GET", "/finance/cash/balance-table", ("_handle_finance_ledger_get", "cash_balance_table")),
    ("GET", "/finance/cash/reports/analysis", ("_handle_finance_ledger_get", "cash_analysis")),
    ("POST", "/finance/cash/fund-accounts", ("_handle_finance_ledger_post", "fund_account_create")),
    ("POST", "/finance/cash/fund-accounts/3", ("_handle_finance_ledger_post", "fund_account_update", "3")),
    ("POST", "/finance/cash/categories", ("_handle_finance_ledger_post", "cash_category_save")),
    ("POST", "/finance/cash/journal", ("_handle_finance_ledger_post", "cash_journal_create")),
    ("POST", "/finance/cash/journal/9", ("_handle_finance_ledger_post", "cash_journal_update", "9")),
    ("POST", "/finance/cash/journal/9/delete", ("_handle_finance_ledger_post", "cash_journal_delete", "9")),
    ("POST", "/finance/cash/accounts/100201/reconcile/manual", ("_handle_finance_ledger_post", "cash_reconcile_manual", "100201")),
    ("POST", "/finance/cash/accounts/100201/statements/generate", ("_handle_finance_ledger_post", "cash_statement_generate", "100201")),
    ("POST", "/finance/cash/accounts/100201/statements/file/preview", ("_handle_finance_statement_file", "100201", "preview")),
    ("POST", "/finance/cash/accounts/101203/statements/platform/import", ("_handle_finance_platform_statement", "101203", "import")),
    ("GET", "/finance/assets", ("_handle_finance_ledger_get", "assets")),
    ("GET", "/finance/assets/categories", ("_handle_finance_ledger_get", "asset_categories")),
    ("GET", "/finance/assets/changes", ("_handle_finance_ledger_get", "asset_changes")),
    ("GET", "/finance/assets/report", ("_handle_finance_ledger_get", "asset_report")),
    ("GET", "/finance/assets/reconcile", ("_handle_finance_ledger_get", "asset_reconcile")),
    ("GET", "/finance/assets/opening-hint", ("_handle_finance_ledger_get", "asset_opening_hint")),
    ("GET", "/finance/assets/3", ("_handle_finance_ledger_get", "asset", "3")),
    ("GET", "/finance/assets/3/ledger", ("_handle_finance_ledger_get", "asset_ledger", "3")),
    ("POST", "/finance/assets", ("_handle_finance_ledger_post", "asset_create")),
    ("POST", "/finance/assets/3", ("_handle_finance_ledger_post", "asset_update", "3")),
    ("POST", "/finance/assets/3/delete", ("_handle_finance_ledger_post", "asset_delete", "3")),
    ("POST", "/finance/assets/3/change", ("_handle_finance_ledger_post", "asset_change", "3")),
    ("POST", "/finance/assets/3/dispose", ("_handle_finance_ledger_post", "asset_dispose", "3")),
    ("POST", "/finance/assets/3/undo", ("_handle_finance_ledger_post", "asset_undo", "3")),
    ("POST", "/finance/assets/categories", ("_handle_finance_ledger_post", "asset_category_save")),
    ("POST", "/finance/assets/categories/2/delete", ("_handle_finance_ledger_post", "asset_category_delete", "2")),
    ("POST", "/finance/assets/changes/5/voucher", ("_handle_finance_ledger_post", "asset_voucher", "5")),
    ("POST", "/finance/assets/changes/5/voucher-delete", ("_handle_finance_ledger_post", "asset_voucher_delete", "5")),
    ("GET", "/finance/payroll/setup", ("_handle_finance_ledger_get", "payroll_setup")),
    ("GET", "/finance/payroll/employees", ("_handle_finance_ledger_get", "payroll_employees")),
    ("GET", "/finance/payroll/sheet", ("_handle_finance_ledger_get", "payroll_sheet")),
    ("GET", "/finance/payroll/summary", ("_handle_finance_ledger_get", "payroll_summary")),
    ("POST", "/finance/payroll/settings", ("_handle_finance_ledger_post", "payroll_settings_save")),
    ("POST", "/finance/payroll/departments", ("_handle_finance_ledger_post", "department_save")),
    ("POST", "/finance/payroll/departments/2/delete", ("_handle_finance_ledger_post", "department_delete", "2")),
    ("POST", "/finance/payroll/items", ("_handle_finance_ledger_post", "payroll_item_save")),
    ("POST", "/finance/payroll/items/2/delete", ("_handle_finance_ledger_post", "payroll_item_delete", "2")),
    ("POST", "/finance/payroll/social", ("_handle_finance_ledger_post", "social_items_save")),
    ("POST", "/finance/payroll/employees", ("_handle_finance_ledger_post", "employee_create")),
    ("POST", "/finance/payroll/employees/4", ("_handle_finance_ledger_post", "employee_update", "4")),
    ("POST", "/finance/payroll/employees/4/delete", ("_handle_finance_ledger_post", "employee_delete", "4")),
    ("POST", "/finance/payroll/sheets", ("_handle_finance_ledger_post", "payroll_create")),
    ("POST", "/finance/payroll/sheets/2026-10/save", ("_handle_finance_ledger_post", "payroll_save", "2026-10")),
    ("POST", "/finance/payroll/sheets/2026-10/delete", ("_handle_finance_ledger_post", "payroll_delete", "2026-10")),
    ("POST", "/finance/payroll/sheets/2026-10/pay", ("_handle_finance_ledger_post", "payroll_pay", "2026-10")),
    ("POST", "/finance/payroll/sheets/2026-10/payment-delete", ("_handle_finance_ledger_post", "payroll_payment_delete", "2026-10")),
    ("GET", "/finance/projects", ("_handle_finance_ledger_get", "projects")),
    ("GET", "/finance/aux/balance", ("_handle_finance_ledger_get", "aux_balance")),
    ("GET", "/finance/aux/ledger", ("_handle_finance_ledger_get", "aux_ledger")),
    ("GET", "/finance/aux/multi-column", ("_handle_finance_ledger_get", "multi_column")),
    ("POST", "/finance/projects", ("_handle_finance_ledger_post", "project_save")),
    ("POST", "/finance/projects/3/delete", ("_handle_finance_ledger_post", "project_delete", "3")),
])
def test_routes_dispatch(method, path, call):
    stub = Mock()
    handled = (finance.handle_get if method == "GET" else finance.handle_post)(stub, "handler", path, path, {})
    assert handled
    name, *args = call
    method_mock = getattr(stub, name)
    assert method_mock.call_count == 1
    positional = method_mock.call_args.args
    assert positional[0] == "handler" and positional[1] == args[0]
    if len(args) > 1:
        assert positional[-1] == args[1]


def test_unknown_finance_paths_are_not_routed():
    stub = Mock()
    assert not finance.handle_get(stub, "h", "/finance/summary", "", {})
    assert not finance.handle_post(stub, "h", "/finance/vouchers/abc/submit", "", {})
    assert not finance.handle_post(stub, "h", "/finance/doc-rules/cash", "", {})


def test_write_passes_session_actor_and_matching_request_id(app):
    request_id = str(uuid4())
    app._finance_ledger_repository.submit_voucher.return_value = {"id": 5, "status": "submitted"}
    handler = JsonHandler({"request_id": request_id, "expected_revision": 2})
    app._handle_finance_ledger_post(handler, "voucher_submit", "5")
    assert handler.status == 200 and handler.result() == {"ok": True, "data": {"id": 5, "status": "submitted"}}
    args, kwargs = app._finance_ledger_repository.submit_voucher.call_args
    assert args == (5, {"expected_revision": 2})
    assert kwargs == {"request_id": request_id, "actor": FinanceActor("7", "测试会计")}


@pytest.mark.parametrize("handler_kwargs", [
    {"header_id": str(uuid4())},
    {"origin": "http://evil.test"},
    {"user": {"id": 0, "is_legacy_basic_auth": True}},
    {"content_type": "text/plain"},
])
def test_write_gate_refuses_before_ledger(app, handler_kwargs):
    handler = JsonHandler({"request_id": str(uuid4())}, **handler_kwargs)
    app._handle_finance_ledger_post(handler, "voucher_create")
    assert handler.status in {400, 403}
    app._finance_ledger_repository.create_draft.assert_not_called()


def test_ledger_refusal_keeps_code_and_status(app):
    app._finance_ledger_repository.submit_voucher.side_effect = FinanceError("PERIOD_CLOSED", "2026-10 已封账，不能再记账。")
    handler = JsonHandler({"request_id": str(uuid4()), "expected_revision": 1})
    app._handle_finance_ledger_post(handler, "voucher_submit", "5")
    assert handler.status == 409
    assert handler.result() == {"ok": False, "error_code": "PERIOD_CLOSED", "message": "2026-10 已封账，不能再记账。"}


def test_get_reports_pass_query(app):
    app._finance_ledger_repository.trial_balance.return_value = {"rows": []}
    handler = JsonHandler()
    app._handle_finance_ledger_get(handler, "trial_balance", {"month": ["2026-10"], "include_zero": ["1"]})
    app._finance_ledger_repository.trial_balance.assert_called_once_with("2026-10", include_zero=True)
    assert handler.result()["ok"]


def test_party_id_query_is_validated_before_ledger(app):
    handler = JsonHandler()
    app._handle_finance_ledger_get(handler, "open_items", {"party_id": ["abc"]})
    assert handler.status == 400 and handler.result()["error_code"] == "FINANCE_INVALID_REQUEST"
    app._finance_ledger_repository.open_items.assert_not_called()
    handler = JsonHandler()
    app._finance_ledger_repository.open_items.return_value = {"items": []}
    app._handle_finance_ledger_get(handler, "open_items", {"party_id": ["3"], "account": ["112201"]})
    app._finance_ledger_repository.open_items.assert_called_once_with(party_id=3, account_code="112201", as_of=None)


def test_bill_upload_passes_raw_bytes_and_session_actor(app):
    request_id = str(uuid4())
    body = "交易时间,金额\n2026-10-07,9.90\n".encode("utf-8")
    handler = JsonHandler()
    handler.rfile = io.BytesIO(body)
    handler.headers = {"Host": "console.test", "Origin": "http://console.test", "Content-Type": "text/csv",
                       "Content-Length": str(len(body)), "X-Browser-Request-UUID": request_id, "X-File-Name": "%E8%B4%A6%E5%8D%95.csv"}
    app._finance_ledger_repository.upload_source_file.return_value = {"id": 1}
    app._handle_finance_source_upload(handler, "4")
    assert handler.status == 200
    args, kwargs = app._finance_ledger_repository.upload_source_file.call_args
    assert args == (4,) and kwargs["data"] == body and kwargs["file_name"] == "账单.csv"
    assert kwargs["request_id"] == request_id and kwargs["actor"] == FinanceActor("7", "测试会计")
    refused = JsonHandler()
    refused.headers = {**handler.headers, "Origin": "http://evil.test"}
    app._handle_finance_source_upload(refused, "4")
    assert refused.status == 403


def test_export_route_and_download_headers(app):
    stub = Mock()
    assert finance.handle_get(stub, "h", "/finance/exports/profit-loss.xlsx", "", {"month": ["2026-10"]})
    stub._handle_finance_export.assert_called_once_with("h", "profit-loss", {"month": ["2026-10"]})
    assert not finance.handle_get(stub, "h", "/finance/exports/Bad Kind.xlsx", "", {})
    sent = {}
    app._send_bytes = lambda handler, status, payload, content_type, **kwargs: sent.update(status=status, payload=payload, type=content_type, **kwargs)
    app._finance_ledger_repository.trial_balance.return_value = {
        "month": "2026-10", "rows": [], "totals": {k: "0.0000" for k in ("opening_debit", "opening_credit", "period_debit",
                                                                          "period_credit", "closing_debit", "closing_credit")},
        "balanced": True}
    app._handle_finance_export(JsonHandler(), "trial-balance", {"month": ["2026-10"]})
    assert sent["status"] == 200 and sent["payload"][:2] == b"PK"
    assert "spreadsheetml" in sent["type"] and "filename*=UTF-8''" in sent["extra_headers"]["Content-Disposition"]
    del app._send_bytes  # _send_json writes through the real _send_bytes
    handler = JsonHandler()
    app._handle_finance_export(handler, "nonsense", {})
    assert handler.status == 400


def test_personal_filters_use_session_owner(app):
    handler = JsonHandler()
    app._finance_ledger_repository.query_presets.return_value = []
    app._handle_finance_ledger_get(handler, "query_presets", {"owner": ["99"]})
    app._finance_ledger_repository.query_presets.assert_called_once_with("7")
    assert handler.status == 200


def test_asset_preview_only_reads_and_checks_origin(app):
    body = b"fake-workbook"
    app._finance_ledger_repository.preview_assets.return_value = {"errors": [{"line": 2}]}
    for host, status in (("http://console.test", 200), ("http://invalid.test", 403)):
        handler = JsonHandler(origin=host, content_type="application/octet-stream")
        handler.rfile = io.BytesIO(body)
        handler.headers["Content-Length"] = str(len(body))
        assert finance.handle_post(app, handler, "/finance/assets/import", "", {})
        assert handler.status == status
    app._finance_ledger_repository.preview_assets.assert_called_once_with(body)
    app._finance_ledger_repository.import_assets.assert_not_called()


def test_opening_import_route_reads_raw_workbook(app):
    stub = Mock()
    assert finance.handle_post(stub, "h", "/finance/opening-balances/import", "", {})
    stub._handle_finance_opening_import.assert_called_once_with("h")
    body = b"PK-not-really-a-workbook"
    handler = JsonHandler()
    handler.rfile = io.BytesIO(body)
    handler.headers = {"Host": "console.test", "Origin": "http://console.test", "Content-Type": "application/octet-stream",
                       "Content-Length": str(len(body)), "X-Browser-Request-UUID": str(uuid4())}
    app._finance_ledger_repository.parse_opening_balances_xlsx.return_value = {"rows": [], "errors": ["示例错误"]}
    app._handle_finance_opening_import(handler)
    assert handler.status == 200 and handler.result()["data"]["errors"] == ["示例错误"]
    app._finance_ledger_repository.parse_opening_balances_xlsx.assert_called_once_with(body)
    refused = JsonHandler()
    refused.headers = {**handler.headers, "Origin": "http://evil.test"}
    app._handle_finance_opening_import(refused)
    assert refused.status == 403


def test_review_actor_carries_super_admin_flag(app):
    request_id = str(uuid4())
    app._finance_ledger_repository.review_vouchers.return_value = {"action": "review", "done": [], "skipped": []}
    handler = JsonHandler({"request_id": request_id, "ids": [1], "action": "review"})
    app._handle_finance_ledger_post(handler, "voucher_review")
    assert handler.status == 200
    args, kwargs = app._finance_ledger_repository.review_vouchers.call_args
    assert args == ({"ids": [1], "action": "review"},) and kwargs["actor"].is_super_admin is False


@pytest.mark.parametrize(("names", "status"), [
    ({"price_default": "新备注", "other": "新备注"}, 200),
    ({"price_default": "备注不全"}, 400),
    ({"price_default": "新备注", "other": " "}, 400),
    ({"price_default": "新备注", "extra": "未授权账号"}, 400),
    (None, 400),
])
def test_shipping_account_notes_must_match_authorised_ids(app, names, status):
    app._finance_ledger_repository.check_shipping.return_value = None
    app._mysql_console_principal = Mock(return_value={"id": 7})
    app._agent_request = Mock(return_value={"ok": True, "data": {
        "source": "ronghui", "accounts": ["price_default", "other"], "account_names": names,
    }})
    handler = JsonHandler({"request_id": str(uuid4()), "source": "ronghui"},
                          user={"id": 7, "role": "super_admin"})
    assert finance.handle_post(app, handler, "/finance/business/pull", "", {})
    assert handler.status == status
    if status == 200:
        assert handler.result() == {"ok": True, "data": {"accounts": [
            {"id": "price_default", "label": "新备注"}, {"id": "other", "label": "新备注"},
        ]}}
    else:
        assert "账号备注不完整" in handler.result()["message"]
    app._agent_request.assert_called_once()
    app._finance_ledger_repository.collect_shipping.assert_not_called()
