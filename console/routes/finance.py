"""Finance general-ledger routes (P1 ledger, P2 parties, open items and allocations; 第③期出纳 under /finance/cash).

Permissions are projected by ``shared.identity_routes``; handlers live in
``console/services/finance_ledger.py`` and rules in ``shared/finance``.
"""

from __future__ import annotations

import re
from typing import Any

from console.services.page_tools import Get, Post

_GET = {
    "/finance/settings": "settings",
    "/finance/accounts": "accounts",
    "/finance/vouchers": "vouchers",
    "/finance/vouchers/gaps": "voucher_gaps",
    "/finance/voucher-templates": "voucher_templates",
    "/finance/opening-balances": "opening_balances",
    # 财务第②期（2026-12-05）：期末结转（模板、测算）与结账检查设置。
    "/finance/transfers": "transfers",
    "/finance/transfer-templates": "transfer_templates",
    "/finance/close-rules": "close_rules",
    "/finance/reports/trial-balance": "trial_balance",
    "/finance/reports/ledger": "ledger",
    "/finance/reports/journal": "journal",
    "/finance/parties": "parties",
    "/finance/parties/sender-candidates": "sender_candidates",
    "/finance/open-items": "open_items",
    "/finance/allocations": "allocations",
    "/finance/reports/aging": "aging",
    "/finance/reports/statement": "statement",
    "/finance/waybills": "waybill_postings",
    "/finance/doc-rules": "doc_rules",
    "/finance/sources": "sources",
    "/finance/anomalies": "anomalies",
    "/finance/reports/profit-loss": "profit_loss",
    "/finance/reports/balance-sheet": "balance_sheet",
    "/finance/reports/cash-flow": "cash_flow",
    "/finance/reports/waybill-margin": "waybill_margin",
    # 财务第③期出纳（2026-12-05）：资金账户、收支类型、核对设置、日记账、银行对账、资金报表。
    "/finance/cash/fund-accounts": "fund_accounts",
    "/finance/cash/categories": "cash_categories",
    "/finance/cash/settings": "cash_settings",
    "/finance/cash/journal": "cash_journal",
    "/finance/cash/statements": "cash_statements",
    "/finance/daily-checks": "daily_checks",
    "/finance/cash/cod": "cod_report",
    "/finance/cash/reconcile": "cash_reconcile",
    "/finance/cash/balance-table": "cash_balance_table",
    "/finance/cash/reports/summary": "cash_summary",
    "/finance/cash/reports/flows": "cash_flows",
    "/finance/cash/reports/analysis": "cash_analysis",
    # 财务第④期固定资产（2026-12-10）：卡片、类别、变动、折旧统计表、对账、期初累计折旧参考。
    "/finance/assets": "assets",
    "/finance/assets/categories": "asset_categories",
    "/finance/assets/changes": "asset_changes",
    "/finance/assets/report": "asset_report",
    "/finance/assets/reconcile": "asset_reconcile",
    "/finance/assets/opening-hint": "asset_opening_hint",
    # 财务第⑤期工资（2026-12-10）：基础资料、员工、工资表、工资统计。
    "/finance/payroll/setup": "payroll_setup",
    "/finance/payroll/employees": "payroll_employees",
    "/finance/payroll/sheet": "payroll_sheet",
    "/finance/payroll/summary": "payroll_summary",
    # 财务第⑥期辅助核算（2026-12-10）：项目档案与辅助账簿。
    "/finance/projects": "projects",
    "/finance/query-presets": "query_presets",
    "/finance/aux/balance": "aux_balance",
    "/finance/aux/ledger": "aux_ledger",
    "/finance/aux/multi-column": "multi_column",
}
# ASCII route keys for the Boyi payment methods (寄付 / 到付 / 月结).
DOC_RULE_KEYS = {"prepaid": "寄付", "collect": "到付", "monthly": "月结"}
_VOUCHER = re.compile(r"/finance/vouchers/(\d{1,18})")
_VOUCHER_ACTION = re.compile(r"/finance/vouchers/(\d{1,18})/(delete|submit|cancel|flag|upload|rebind)")
_VOUCHER_DOCUMENT = re.compile(r"/finance/vouchers/(\d{1,18})/(documents|document)")
# 财务第①期（2026-12-05）：凭证批量审核、整理断号、凭证模板、期初余额。
_VOUCHER_RENUMBER = re.compile(r"/finance/vouchers/renumber/(\d{4}-\d{2})")
_TEMPLATE_DELETE = re.compile(r"/finance/voucher-templates/(\d{1,18})/delete")
_TRANSFER_TEMPLATE_DELETE = re.compile(r"/finance/transfer-templates/(\d{1,18})/delete")
_ACCOUNT = re.compile(r"/finance/accounts/(\d{4,12})")
_ACCOUNT_DELETE = re.compile(r"/finance/accounts/(\d{4,12})/delete")
_PARTY = re.compile(r"/finance/parties/(\d{1,18})")
_ALLOCATION_REVERSE = re.compile(r"/finance/allocations/(\d{1,18})/reverse")
_WAYBILL_CONFIRM = re.compile(r"/finance/waybills/(\d{1,18})/confirm")
_DOC_RULE = re.compile(r"/finance/doc-rules/(prepaid|collect|monthly)")
_SOURCE = re.compile(r"/finance/sources/(\d{1,18})")
_SOURCE_SUB = re.compile(r"/finance/sources/(\d{1,18})/(files|batches)")
_BATCH_LINES = re.compile(r"/finance/source-batches/(\d{1,18})/lines")
_FILE_DISCARD = re.compile(r"/finance/source-files/(\d{1,18})/discard")
_ANOMALY_ACK = re.compile(r"/finance/anomalies/(\d{1,18})/acknowledge")
_PERIOD = re.compile(r"/finance/periods/(\d{4}-\d{2})")
_EXPORT = re.compile(r"/finance/exports/([a-z-]{3,32})\.xlsx")
_CASH_JOURNAL = re.compile(r"/finance/cash/journal/(\d{1,18})")
_CASH_JOURNAL_DELETE = re.compile(r"/finance/cash/journal/(\d{1,18})/delete")
_FUND_ACCOUNT = re.compile(r"/finance/cash/fund-accounts/(\d{1,18})")
_CASH_ACCOUNT_ACTION = re.compile(
    r"/finance/cash/accounts/(\d{4,12})/(statements/delete|statements/generate|reconcile/auto|reconcile/manual|reconcile/cancel)")
_CASH_STATEMENT_FILE = re.compile(r"/finance/cash/accounts/(\d{4,12})/statements/file/(preview|import)")
_CASH_STATEMENT_PLATFORM = re.compile(r"/finance/cash/accounts/(\d{4,12})/statements/platform/(preview|import)")
_CASH_ACTIONS = {"statements/delete": "cash_statement_delete", "statements/generate": "cash_statement_generate",
                 "reconcile/auto": "cash_reconcile_auto", "reconcile/manual": "cash_reconcile_manual",
                 "reconcile/cancel": "cash_reconcile_cancel"}
_ASSET = re.compile(r"/finance/assets/(\d{1,18})")
_ASSET_LEDGER = re.compile(r"/finance/assets/(\d{1,18})/ledger")
_ASSET_ACTION = re.compile(r"/finance/assets/(\d{1,18})/(delete|change|dispose|undo)")
_ASSET_CATEGORY_DELETE = re.compile(r"/finance/assets/categories/(\d{1,18})/delete")
_PROJECT_DELETE = re.compile(r"/finance/projects/(\d{1,18})/delete")
_PAYROLL_DELETE = re.compile(r"/finance/payroll/(departments|items)/(\d{1,18})/delete")
_PAYROLL_EMPLOYEE = re.compile(r"/finance/payroll/employees/(\d{1,18})(/delete)?")
_PAYROLL_SHEET_ACTION = re.compile(r"/finance/payroll/sheets/(\d{4}-\d{2})/(save|delete|pay|payment-delete)")
_ASSET_CHANGE_VOUCHER = re.compile(r"/finance/assets/changes/(\d{1,18})/(voucher|voucher-delete)")
_PERIOD_ACTION = re.compile(r"/finance/periods/(\d{4}-\d{2})/(close|reopen)")
_BILL_PAGES = {"/modules/finance/ronghui-bills": "ronghui", "/modules/finance/yunda-bills": "yunda"}
_BILL_QUERY = re.compile(r"/finance/platform-bills/(ronghui|yunda|best)")
_DELIVERY_GET = {"/finance/delivery-bills": "bill", "/finance/delivery-bills/rules": "rules",
                 "/finance/delivery-bills/settings": "settings", "/finance/delivery-bills/drivers": "drivers",
                 "/finance/delivery-bills/driver-settlements": "settlements",
                 "/finance/delivery-bills/driver-settlements/candidates": "candidates",
                 "/finance/delivery-bills/ronghui-types": "ronghui_types"}
_DELIVERY_POST = re.compile(r"/finance/delivery-bills/(query|confirm|revoke|assign|extra-fee|refresh|income-sync|drivers|driver-claims|driver-drafts|driver-edits|driver-manual|driver-settlements|rules|rules/trial|rules/reprice|rules/reprice/preview|settings)")
_DELIVERY_RETIRE = re.compile(r"/finance/delivery-bills/rules/(\d{1,18})/retire")
_DELIVERY_RULE_UPDATE = re.compile(r"/finance/delivery-bills/rules/(\d{1,18})/(value-added|effective-date|effective-date/preview)")
# 司机与司机结算单（2026-12-01）：改司机、结算单标记付款/作废、读一张结算单。
_DELIVERY_DRIVER = re.compile(r"/finance/delivery-bills/drivers/(\d{1,18})")
_DELIVERY_SETTLEMENT = re.compile(r"/finance/delivery-bills/driver-settlements/(\d{1,18})")
_DELIVERY_SETTLEMENT_ACTION = re.compile(r"/finance/delivery-bills/driver-settlements/(\d{1,18})/(paid|void|edit)")


def handle_get(app, handler, path, _raw_path, query):
    return _route(app,handler,path,_raw_path,query,False)


def handle_post(app, handler, path, _raw_path, _query):
    return _route(app,handler,path,_raw_path,_query,True)


def _route(app,handler,path,raw,query,write):
    from console.services import finance_pickups, finance_workbench
    from shared.finance import FinanceError, FinanceValidationError
    if not path.startswith(("/finance/","/modules/finance")):
        return False
    try:
        if hasattr(handler,"finance_book_id"):
            del handler.finance_book_id
        if "book_id" in query:
            values=query["book_id"]
            if len(values)!=1 or handler.headers.get("X-Finance-Book",values[0])!=values[0]:
                raise FinanceValidationError("账套标识不一致。")
            handler.finance_book_id=values[0]
        if finance_pickups.matches(path, write=write):
            if write:
                return Post.finance_pickups(app, handler, path, query)
            return Get.finance_pickups(app, handler, path, query)
        if finance_workbench.matches(path, write=write):
            if write:
                return Post.finance_workbench(app, handler, path, query)
            return Get.finance_workbench(app, handler, path, query)
        return (_post if write else _get)(app,handler,path,raw,query)
    except FinanceError as exc:
        app._finance_error(handler,exc.http_status,exc.code,exc.message)
        return True


def _get(app: Any, handler: Any, path: str, _raw_path: str, query: dict[str, list[str]]) -> bool:
    if path == "/modules/finance/best-bills" and query.get("view") == ["live"]:
        Get.render_platform_bills(app, handler, "best")
        return True
    if path in {"/modules/finance", "/modules/finance/books", "/modules/finance/orders", "/modules/finance/cashier", "/modules/finance/funds", "/modules/finance/payroll", "/modules/finance/assets", "/modules/finance/best-bills"}:
        Get.render_finance(app, handler, query)
        return True
    if path == "/modules/finance/xinxiang":
        Get.render_xinxiang(app, handler)
        return True
    if path in {"/finance/xinxiang/query", "/finance/xinxiang/progress", "/finance/xinxiang/export"}:
        Get.xinxiang(app, handler, path.rsplit("/", 1)[1], query)
        return True
    if path in _BILL_PAGES:
        Get.render_platform_bills(app, handler, _BILL_PAGES[path])
        return True
    if path == "/modules/finance/delivery-bills":
        Get.render_delivery_bills(app, handler)
        return True
    if path == "/modules/finance/delivery-bills/scan":
        Get.render_delivery_scan(app, handler)
        return True
    if path in _DELIVERY_GET:
        Get.delivery_bills_get(app, handler, _DELIVERY_GET[path], query)
        return True
    match = _DELIVERY_SETTLEMENT.fullmatch(path)
    if match:
        Get.delivery_bills_get(app, handler, "settlement", query, match.group(1))
        return True
    match = _BILL_QUERY.fullmatch(path)
    if match:
        Get.platform_bills(app, handler, match.group(1), query)
        return True
    action = _GET.get(path)
    if action:
        Get.finance_ledger_get(app, handler, action, query)
        return True
    match = _VOUCHER_DOCUMENT.fullmatch(path)
    if match:
        Get.finance_ledger_get(app, handler, f"voucher_{match.group(2)}", query, match.group(1))
        return True
    match = _VOUCHER.fullmatch(path)
    if match:
        Get.finance_ledger_get(app, handler, "voucher", query, match.group(1))
        return True
    match = _SOURCE_SUB.fullmatch(path)
    if match:
        Get.finance_ledger_get(app, handler, f"source_{match.group(2)}", query, match.group(1))
        return True
    match = _BATCH_LINES.fullmatch(path)
    if match:
        Get.finance_ledger_get(app, handler, "batch_lines", query, match.group(1))
        return True
    match = _CASH_JOURNAL.fullmatch(path)
    if match:
        Get.finance_ledger_get(app, handler, "cash_journal_entry", query, match.group(1))
        return True
    match = _PERIOD.fullmatch(path)
    if match:
        Get.finance_ledger_get(app, handler, "period_status", query, match.group(1))
        return True
    for pattern, action in ((_ASSET, "asset"), (_ASSET_LEDGER, "asset_ledger")):
        match = pattern.fullmatch(path)
        if match:
            Get.finance_ledger_get(app, handler, action, query, match.group(1))
            return True
    match = _EXPORT.fullmatch(path)
    if match:
        Get.finance_export(app, handler, match.group(1), query)
        return True
    return False


def _post(app: Any, handler: Any, path: str, _raw_path: str, _query: dict[str, list[str]]) -> bool:
    match = re.fullmatch(r"/finance/cash-flow/allocations/([1-9][0-9]{0,17})/review", path)
    if match:
        Post.finance_ledger_post(app, handler, "flow_review", match.group(1))
        return True
    simple = {"/finance/query-presets": "save_preset",
              "/finance/daily-checks": "daily_write",
              "/finance/cash-flow/allocations": "flow_submit", "/finance/settings": "settings", "/finance/accounts": "account_create", "/finance/vouchers": "voucher_create",
              "/finance/parties": "party_create", "/finance/allocations": "allocation_create",
              "/finance/allocations/auto-waybill": "allocation_auto", "/finance/allocations/daily": "allocation_daily",
              "/finance/waybills/confirm-batch": "waybill_confirm_batch", "/finance/sources": "source_create",
              "/finance/vouchers/review": "voucher_review",
              "/finance/voucher-templates": "template_save", "/finance/opening-balances": "opening_save",
              "/finance/transfer-templates": "transfer_template_save", "/finance/transfers/generate": "transfer_generate",
              "/finance/close-rules": "close_rules_save", "/finance/cash/fund-accounts": "fund_account_create",
              "/finance/cash/categories": "cash_category_save", "/finance/cash/settings": "cash_settings_save",
              "/finance/cash/journal": "cash_journal_create", "/finance/assets": "asset_create",
              "/finance/assets/import/confirm": "asset_import",
              "/finance/assets/categories": "asset_category_save", "/finance/payroll/settings": "payroll_settings_save",
              "/finance/payroll/departments": "department_save", "/finance/payroll/items": "payroll_item_save",
              "/finance/payroll/social": "social_items_save", "/finance/payroll/employees": "employee_create",
              "/finance/payroll/sheets": "payroll_create", "/finance/projects": "project_save"}
    if path in simple:
        Post.finance_ledger_post(app, handler, simple[path])
        return True
    if path == "/finance/assets/import":
        Post.finance_opening_import(app, handler, assets=True)
        return True
    if path == "/finance/opening-balances/import":
        Post.finance_opening_import(app, handler)
        return True
    match = _VOUCHER_RENUMBER.fullmatch(path)
    if match:
        Post.finance_ledger_post(app, handler, "voucher_renumber", match.group(1))
        return True
    match = _TEMPLATE_DELETE.fullmatch(path)
    if match:
        Post.finance_ledger_post(app, handler, "template_delete", match.group(1))
        return True
    match = _TRANSFER_TEMPLATE_DELETE.fullmatch(path)
    if match:
        Post.finance_ledger_post(app, handler, "transfer_template_delete", match.group(1))
        return True
    match = _DELIVERY_POST.fullmatch(path)
    if match:
        Post.delivery_bills_post(app, handler, match.group(1))
        return True
    match = _DELIVERY_RETIRE.fullmatch(path)
    if match:
        Post.delivery_bills_post(app, handler, "rules/retire", match.group(1))
        return True
    match = _DELIVERY_RULE_UPDATE.fullmatch(path)
    if match:
        Post.delivery_bills_post(app, handler, f"rules/{match.group(2)}", match.group(1))
        return True
    match = _DELIVERY_DRIVER.fullmatch(path)
    if match:
        Post.delivery_bills_post(app, handler, "drivers/update", match.group(1))
        return True
    match = _DELIVERY_SETTLEMENT_ACTION.fullmatch(path)
    if match:
        Post.delivery_bills_post(app, handler, f"driver-settlements/{match.group(2)}", match.group(1))
        return True
    match = _CASH_STATEMENT_FILE.fullmatch(path)
    if match:
        Post.finance_statement_file(app, handler, match.group(1), match.group(2))
        return True
    match = _CASH_STATEMENT_PLATFORM.fullmatch(path)
    if match:
        Post.finance_platform_statement(app, handler, match.group(1), match.group(2))
        return True
    match = _CASH_ACCOUNT_ACTION.fullmatch(path)
    if match:
        Post.finance_ledger_post(app, handler, _CASH_ACTIONS[match.group(2)], match.group(1))
        return True
    match = _CASH_JOURNAL_DELETE.fullmatch(path)
    if match:
        Post.finance_ledger_post(app, handler, "cash_journal_delete", match.group(1))
        return True
    match = _PERIOD_ACTION.fullmatch(path)
    if match:
        Post.finance_ledger_post(app, handler, f"period_{match.group(2)}", match.group(1))
        return True
    match = _PROJECT_DELETE.fullmatch(path)
    if match:
        Post.finance_ledger_post(app, handler, "project_delete", match.group(1))
        return True
    match = _PAYROLL_DELETE.fullmatch(path)
    if match:
        Post.finance_ledger_post(app, handler, {"departments": "department_delete", "items": "payroll_item_delete"}[match.group(1)],
                                        match.group(2))
        return True
    match = _PAYROLL_EMPLOYEE.fullmatch(path)
    if match:
        Post.finance_ledger_post(app, handler, "employee_delete" if match.group(2) else "employee_update", match.group(1))
        return True
    match = _PAYROLL_SHEET_ACTION.fullmatch(path)
    if match:
        Post.finance_ledger_post(app, handler, "payroll_" + match.group(2).replace("-", "_"), match.group(1))
        return True
    match = _ASSET_CATEGORY_DELETE.fullmatch(path)
    if match:
        Post.finance_ledger_post(app, handler, "asset_category_delete", match.group(1))
        return True
    match = _ASSET_CHANGE_VOUCHER.fullmatch(path)
    if match:
        Post.finance_ledger_post(app, handler, "asset_" + match.group(2).replace("-", "_"), match.group(1))
        return True
    match = _ASSET_ACTION.fullmatch(path)
    if match:
        Post.finance_ledger_post(app, handler, f"asset_{match.group(2)}", match.group(1))
        return True
    match = _ASSET.fullmatch(path)
    if match:
        Post.finance_ledger_post(app, handler, "asset_update", match.group(1))
        return True
    match = _SOURCE_SUB.fullmatch(path)
    if match and match.group(2) == "files":
        Post.finance_source_upload(app, handler, match.group(1))
        return True
    match = _DOC_RULE.fullmatch(path)
    if match:
        Post.finance_ledger_post(app, handler, "doc_rule_update", DOC_RULE_KEYS[match.group(1)])
        return True
    for pattern, action in ((_VOUCHER_ACTION, None), (_VOUCHER, "voucher_update"),
                            (_ACCOUNT_DELETE, "account_delete"), (_ACCOUNT, "account_update"),
                            (_PARTY, "party_update"), (_ALLOCATION_REVERSE, "allocation_reverse"),
                            (_WAYBILL_CONFIRM, "waybill_confirm"), (_SOURCE, "source_update"),
                            (_FILE_DISCARD, "source_file_discard"), (_ANOMALY_ACK, "anomaly_acknowledge"),
                            (_CASH_JOURNAL, "cash_journal_update"), (_FUND_ACCOUNT, "fund_account_update")):
        match = pattern.fullmatch(path)
        if match:
            Post.finance_ledger_post(app, handler, action or f"voucher_{match.group(2)}", match.group(1))
            return True
    return False
