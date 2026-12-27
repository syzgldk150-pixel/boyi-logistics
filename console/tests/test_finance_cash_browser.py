"""财务第③期出纳（2026-12-05）：日记账、银行对账（导入、核对、生成日记账、余额调节表）、资金报表与设置在 Chromium 中对合成接口数据运行。

全部数据虚构；只验证页面行为，记账、核对与报表规则由 tests/test_finance_cashier_mysql.py 覆盖。
"""
import json
from urllib.parse import parse_qs, unquote, urlparse

from console.tests.test_finance_close_browser import _render
from console.tests.test_finance_vouchers_browser import ACCOUNTS, CONSOLE_DIR, ORIGIN, PARTIES, browser  # noqa: F401

FUNDS = {"can_add_bank": True, "platform_accounts": [{"account_id": "price_default", "label": "示例网点甲"}], "accounts": [
    {"id": 1, "account_code": "1001", "kind": "cash", "kind_text": "现金", "display_name": "库存现金", "bank_name": "", "account_no": "",
     "account_name": "库存现金", "import_source_id": 11, "statement_opening_date": None, "statement_opening_balance": None,
     "import_mapping": None, "platform_account_id": None, "sort_order": 10, "is_enabled": True, "revision": 1, "updated_by": "demo",
     "connector_sources": []},
    {"id": 2, "account_code": "100201", "kind": "bank", "kind_text": "银行", "display_name": "示例银行基本户", "bank_name": "示例银行",
     "account_no": "6200000000", "account_name": "示例银行基本户", "import_source_id": 12, "statement_opening_date": "2026-12-01",
     "statement_opening_balance": "-50.5000", "import_mapping": None, "platform_account_id": None, "sort_order": 20,
     "is_enabled": True, "revision": 3, "updated_by": "demo", "connector_sources": []},
]}
CATEGORIES = [
    {"id": 1, "name": "收运费", "direction": "in", "counter_account": "6001", "counter_name": "主营业务收入", "requires_party": False,
     "is_transfer": False, "keywords": "运费", "sort_order": 10, "is_active": True, "revision": 1, "updated_by": "migration_105"},
    {"id": 2, "name": "内部转入", "direction": "in", "counter_account": None, "counter_name": None, "requires_party": False,
     "is_transfer": True, "keywords": "", "sort_order": 90, "is_active": True, "revision": 1, "updated_by": "migration_105"},
    {"id": 3, "name": "报销", "direction": "out", "counter_account": "6602", "counter_name": "管理费用", "requires_party": False,
     "is_transfer": False, "keywords": "报销", "sort_order": 20, "is_active": True, "revision": 1, "updated_by": "migration_105"},
    {"id": 4, "name": "收月结款", "direction": "in", "counter_account": "112201", "counter_name": "示例客户应收", "requires_party": True,
     "is_transfer": False, "keywords": "月结", "sort_order": 30, "is_active": True, "revision": 1, "updated_by": "migration_105"},
]
JOURNAL = {"account": {"account_code": "100201", "display_name": "示例银行基本户"}, "date_from": "2026-12-01", "date_to": "2026-12-05",
           "opening_balance": "100.0000", "income": "300.0000", "expense": "20.0000", "closing_balance": "380.0000", "truncated": False,
           "rows": [{"entry_id": 7, "voucher_id": 70, "voucher_no": "记-2026-12-0001", "posting_date": "2026-12-02", "summary": "收示例运费",
                     "category_id": 1, "category_name": "收运费", "counterparty_name": "示例公司", "party_id": None, "party_name": None,
                     "income": "300.0000", "expense": None, "balance": "400.0000", "source": "journal", "reviewed": False,
                     "reconciled": False, "counter_account": {"code": "6001", "name": "主营业务收入"}, "created_by": "demo",
                     "revision": 2, "editable": True},
                    {"entry_id": 8, "voucher_id": 71, "voucher_no": "记-2026-12-0002", "posting_date": "2026-12-03", "summary": "手工报销",
                     "category_id": None, "category_name": None, "counterparty_name": None, "party_id": None, "party_name": None,
                     "income": None, "expense": "20.0000", "balance": "380.0000", "source": "voucher", "reviewed": True,
                     "reconciled": True, "counter_account": None, "created_by": "demo", "revision": 1, "editable": False}]}


def _line(lid, day, amount, summary, reconciled=False, suggested=None):
    out = amount.startswith("-")
    return {"id": lid, "business_date": day, "summary": summary, "counterparty": "示例公司", "reference": f"R{lid}",
            "income": None if out else amount, "expense": amount.lstrip("-") if out else None, "amount": amount, "balance_after": None,
            "origin": "import", "source_name": "示例银行基本户 对账单导入", "reconciliation_id": 9 if reconciled else None,
            "reconciled": reconciled, "suggested_category_id": suggested}


RECONCILE = {"account_code": "100201", "date_from": "2026-12-01", "date_to": "2026-12-05",
             "statements": [_line(31, "2026-12-02", "300.0000", "运费"), _line(32, "2026-12-04", "88.0000", "示例运费回款", suggested=1),
                            _line(33, "2026-12-03", "-20.0000", "报销", reconciled=True)],
             "entries": [{"id": 7, "voucher_id": 70, "voucher_no": "记-2026-12-0001", "posting_date": "2026-12-02", "summary": "收示例运费",
                          "counterparty_name": "示例公司", "category_name": "收运费", "income": "300.0000", "expense": None,
                          "amount": "300.0000", "source": "journal", "reconciliation_id": None, "reconciled": False}],
             "settings": {"date_window_days": 3, "require_counterparty": False}, "counts": {"statements_open": 2, "entries_open": 1}}
PREVIEW = {"account_code": "100201", "rows": [["交易日期", "摘要", "贷方发生额", "借方发生额"], ["2026-12-04", "示例运费回款", "88.00", ""]],
           "row_count": 2, "mapping": {"header_row": 1, "date": 0, "summary": 1, "income": 2, "expense": 3}, "mapping_saved": False,
           "fields": {"date": "日期", "summary": "摘要", "counterparty": "对方户名", "income": "收入（贷方）", "expense": "支出（借方）",
                      "amount": "金额（收正支负）", "balance": "余额", "reference": "流水号"},
           "sample": {"lines": [{"row": 2, "business_date": "2026-12-04", "amount": "88.00", "summary": "示例运费回款", "counterparty": "",
                                 "reference": "", "balance_after": None}], "errors": [], "line_count": 1}}
BALANCE = {"account_code": "100201", "display_name": "示例银行基本户", "as_of": "2026-12-05", "statement_opening_date": "2026-12-01",
           "bank_basis": "opening", "bank_balance": "337.5000", "book_balance": "380.0000",
           "book_in_bank_not": {"total": "0.0000", "rows": []}, "book_out_bank_not": {"total": "0.0000", "rows": []},
           "bank_in_book_not": {"total": "88.0000", "rows": [_line(32, "2026-12-04", "88.0000", "示例运费回款")]},
           "bank_out_book_not": {"total": "0.0000", "rows": []}, "adjusted_bank": "337.5000", "adjusted_book": "468.0000",
           "balanced": False, "difference": "-130.5000"}
SUMMARY_ROW = {"opening": "100.0000", "income": "300.0000", "expense": "20.0000", "closing": "380.0000", "in_count": 1, "out_count": 1}
SUMMARY = {"date_from": "2026-12-01", "date_to": "2026-12-05", "total": SUMMARY_ROW, "groups": [
    {"kind": "bank", "kind_text": "银行", **SUMMARY_ROW, "rows": [{"account_code": "100201", "display_name": "示例银行基本户", "kind": "bank", **SUMMARY_ROW}]}]}
ANALYSIS = {"date_from": "2026-12-01", "date_to": "2026-12-05", "granularity": "day", "note": "收支波动和构成不含资金账户之间的内部转账。",
            "accounts": [{"account_code": "100201", "display_name": "示例银行基本户", "kind": "bank", "closing": "380.0000"}],
            "series": [{"bucket": "2026-12-02", "income": "300.0000", "expense": "0.0000"},
                       {"bucket": "2026-12-03", "income": "0.0000", "expense": "20.0000"}],
            "composition": {"in": [{"name": "收运费", "amount": "300.0000"}], "out": [{"name": "其他（凭证录入）", "amount": "20.0000"}]}}
SETTINGS = {"start_month": "2026-10", "start_month_locked": True, "suspense_account": None, "transit_account": None,
            "current_profit_account": None, "retained_earnings_account": None, "revision": 1}


def _open(browser):  # noqa: F811
    html = _render()
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    # Keep the default month-to-date filters aligned with the Dec 1–5 statement fixtures.
    page.clock.set_fixed_time("2026-12-05T06:00:00Z")
    page.set_default_timeout(5000)
    errors, posts, gets, raw = [], [], [], []
    page.on("pageerror", lambda error: errors.append(str(error)))

    def reply(route, data):
        return route.fulfill(content_type="application/json", body=json.dumps({"ok": True, "data": data}, ensure_ascii=False))

    def serve(route):
        parsed = urlparse(route.request.url)
        path = parsed.path
        if parsed.netloc != "console.test":
            return route.abort()
        if path == "/finance/books":
            return route.fulfill(json={"ok": True, "data": [{"id": 1, "name": "测试账套", "company": "测试公司",
                                                            "start_month": "2026-01", "role_code":"admin"}]})
        if path == "/finance/cash-registrations" and route.request.method == "GET":
            return route.fulfill(json={"ok": True, "data": []})
        if path in ("/modules/finance", "/modules/finance/funds", "/modules/finance/cashier", "/modules/finance/assets", "/modules/finance/payroll"):
            return route.fulfill(content_type="text/html", body=html)
        if path.startswith("/static/"):
            file = CONSOLE_DIR / path.lstrip("/")
            return route.fulfill(path=str(file)) if file.is_file() else route.fulfill(status=404, body="")
        if route.request.method == "POST":
            if "/statements/file/" in path:
                headers = route.request.headers
                raw.append((path, route.request.post_data_buffer, unquote(headers.get("x-file-name", "")),
                            json.loads(unquote(headers["x-import-mapping"])) if headers.get("x-import-mapping") else None))
                return reply(route, PREVIEW if path.endswith("/preview") else {"imported": 1, "skipped": 0, "batch_id": 5})
            body = json.loads(route.request.post_data or "{}")
            posts.append((path, body))
            if path.endswith("/statements/generate"):
                return reply(route, {"created": [{"line_id": 32, "voucher_id": 80, "voucher_no": "记-2026-12-0003"}]})
            if path.endswith("/reconcile/manual"):
                return reply(route, {"reconciliation_id": 9, "matched": 1})
            return reply(route, {})
        query = {key: values[0] for key, values in parse_qs(parsed.query, keep_blank_values=True).items()}
        gets.append((path, query))
        data = {"/finance/accounts": ACCOUNTS, "/finance/parties": PARTIES, "/finance/cash/fund-accounts": FUNDS,
                "/finance/cash/categories": CATEGORIES, "/finance/cash/journal": JOURNAL, "/finance/cash/reconcile": RECONCILE,
                "/finance/cash/balance-table": BALANCE, "/finance/cash/reports/summary": SUMMARY,
                "/finance/cash/reports/analysis": ANALYSIS, "/finance/settings": SETTINGS,
                "/finance/cash/settings": {"settings": {"date_window_days": 3, "require_counterparty": False}, "revision": 4,
                                           "updated_by": "demo"},
                "/finance/cash/statements": {"account_code": "100201", "rows": RECONCILE["statements"],
                                             "statement_opening_date": "2026-12-01", "statement_opening_balance": "-50.5000"},
                "/finance/cash/journal/70": {"voucher_id": 70, "voucher_no": "记-2026-12-0001", "revision": 2, "account_code": "100201",
                                             "posting_date": "2026-12-02", "summary": "收示例运费", "direction": "in", "amount": "300.5000",
                                             "category_id": 1, "counterparty_name": "示例公司", "transfer_account": None,
                                             "party_id": None, "reviewed": False, "status": "submitted"}}.get(path, [])
        if path == "/finance/cash/reconcile":
            data = dict(data, account_code=query["account"], date_from=query["start"], date_to=query["end"])
        return reply(route, data)

    page.route("**/*", serve)
    page.goto(f"{ORIGIN}/modules/finance")
    return context, page, errors, posts, gets, raw


def test_cashier_and_funds_keep_one_independent_date_range_per_open_tab(browser):  # noqa: F811
    context, page, errors, posts, gets, _ = _open(browser)
    with context:
        page.locator("[data-book-settings]").wait_for()

        def visit(path, panel):
            page.evaluate("""async path => ConsoleUI.navigateContent(new URL(
                "/modules/finance/" + path, location.origin))""", path)
            active = page.locator(f"main:not([hidden]) [data-panel={panel}]")
            active.wait_for()
            toolbar = active.locator(".finance-toolbar").first
            trigger = toolbar.locator(".bdp-trigger")
            trigger.first.wait_for()
            assert trigger.count() == 1
            assert toolbar.locator(f".bdp--range [data-{panel}-end]").count() == 1
            return active, trigger

        for path, panel, preset, expected, endpoint in (
            ("cashier", "cash", "昨天", "2026-12-04", "/finance/cash/journal"),
            ("funds", "bank", "今天", "2026-12-05", "/finance/cash/reconcile"),
        ):
            active, trigger = visit(path, panel)
            trigger.click()
            active.get_by_role("button", name=preset, exact=True).click()
            assert active.locator(f"[data-{panel}-start]").input_value() == expected
            assert active.locator(f"[data-{panel}-end]").input_value() == expected
            with page.expect_response(lambda response: urlparse(response.url).path == endpoint and
                                      f"start={expected}" in response.url):
                active.locator(f"[data-{panel}-refresh]").click()
            query = next(q for route, q in reversed(gets) if route == endpoint)
            assert (query["start"], query["end"]) == (expected, expected)

        active, trigger = visit("cashier", "cash")
        assert active.locator("[data-cash-end]").input_value() == "2026-12-04"
        trigger.click()
        page.keyboard.press("Escape")
        assert active.locator(".bdp-preset:visible").count() == 0
        active, _ = visit("funds", "bank")
        assert active.locator("[data-bank-end]").input_value() == "2026-12-05"
        assert not errors and not posts


def test_journal_lists_running_balance_and_records_a_transfer(browser):  # noqa: F811
    context, page, errors, posts, gets, _ = _open(browser)
    with context:
        page.goto(f"{ORIGIN}/modules/finance/cashier#cash")
        page.wait_for_selector("[data-panel=cash]")
        page.wait_for_selector("[data-cash-rows] tr:nth-child(2)")
        assert page.input_value("[data-cash-account]") == "1001"
        page.select_option("[data-cash-account]", "100201")
        page.wait_for_function("() => document.querySelector('[data-cash-totals]').textContent.includes('380.00')")
        assert gets[-1] == ("/finance/cash/journal", {"account": "100201", "start": gets[-1][1]["start"], "end": gets[-1][1]["end"]})
        first, second = page.locator("[data-cash-rows] tr").all()
        assert "主营业务收入" in first.inner_text() and "400.00" in first.inner_text()
        assert second.locator("button", has_text="修改").count() == 0 and "已核对" in second.inner_text()
        first.locator("button", has_text="修改").click()
        dialog = page.locator("[data-cash-entry-dialog]")
        dialog.wait_for(state="visible")
        assert page.input_value("[data-cash-entry-form] [name=amount]") == "300.5"  # 不按两位小数四舍五入
        dialog.locator("[data-dialog-close]").click()
        page.click("[data-cash-new]")
        page.select_option("[data-cash-entry-form] [name=category_id]", "2")
        assert page.is_visible("[data-cash-transfer]")
        assert page.locator("[data-cash-entry-form] [name=transfer_account] option").all_inner_texts() == ["请选择", "库存现金（1001）"]
        page.select_option("[data-cash-entry-form] [name=transfer_account]", "1001")
        page.fill("[data-cash-entry-form] [name=amount]", "50")
        page.fill("[data-cash-entry-form] [name=summary]", "现金存入银行")
        dialog.locator(".finance-dialog-actions button", has_text="保存").click()
        page.wait_for_function("() => document.querySelector('.bf-toasts')?.textContent.includes('已登记')")
        path, body = posts[-1]
        assert path == "/finance/cash-registrations"
        body = body["entry"]
        assert {key: body[key] for key in ("account_code", "direction", "amount", "category_id", "transfer_account", "summary")} == {
            "account_code": "100201", "direction": "in", "amount": "50", "category_id": 2, "transfer_account": "1001",
            "summary": "现金存入银行"}
        assert errors == []


def test_bank_reconcile_manual_generate_import_and_balance_table(browser):  # noqa: F811
    context, page, errors, posts, gets, raw = _open(browser)
    with context:
        page.goto(f"{ORIGIN}/modules/finance/funds#bank")
        page.wait_for_selector("[data-panel=bank]")
        page.select_option("[data-bank-account]", "100201")
        page.wait_for_function("() => document.querySelector('[data-bank-counts]').textContent.includes('对账单 2 笔')")
        assert page.locator("[data-bank-statement-rows] tr").count() == 2  # 只看未核对
        statements = page.locator("[data-bank-statement-rows] tr")
        statements.nth(0).locator("input[type=checkbox]").check()
        assert page.is_disabled("[data-bank-manual]")
        page.locator("[data-bank-entry-rows] tr").nth(0).locator("input[type=checkbox]").check()
        assert page.is_enabled("[data-bank-manual]") and page.is_disabled("[data-bank-generate]")
        assert "差额 0.00" in page.inner_text("[data-bank-selected]")
        extra = statements.nth(1).locator("input[type=checkbox]")
        extra.check()
        assert "差额 88.00" in page.inner_text("[data-bank-selected]")
        assert page.is_disabled("[data-bank-manual]") and not posts
        page.check("[data-bank-conflicts]")
        assert page.is_hidden("[data-bank-selection]")
        page.uncheck("[data-bank-conflicts]")
        assert not page.locator("[data-bank-statement-rows] input:checked").count()
        statements.nth(0).locator("input[type=checkbox]").check()
        page.locator("[data-bank-entry-rows] tr").nth(0).locator("input[type=checkbox]").check()
        page.click("[data-bank-manual]")
        page.click(".bf-confirm [data-bf-ok]")
        page.wait_for_function("() => document.querySelector('.bf-toasts')?.textContent.includes('已核对')")
        assert posts[-1] == ("/finance/cash/accounts/100201/reconcile/manual", {"line_ids": [31], "entry_ids": [7], "request_id": posts[-1][1]["request_id"]})
        page.locator("[data-bank-statement-rows] tr").nth(1).locator("input[type=checkbox]").check()
        page.click("[data-bank-generate]")
        generate = page.locator("[data-generate-dialog]")
        generate.wait_for(state="visible")
        assert generate.locator("select").first.input_value() == "1"  # 按关键字建议的收支类型
        generate.locator(".finance-dialog-actions button").click()
        page.wait_for_function("() => document.querySelector('.bf-toasts')?.textContent.includes('已生成 1 笔待复核流水')")
        assert posts[-1][0] == "/finance/cash/accounts/100201/statements/generate"
        assert posts[-1][1]["items"] == [{"line_id": 32, "category_id": 1}]

        page.click("[data-bank-view=statements]")
        page.wait_for_function("() => document.querySelector('[data-bank-opening]').textContent.includes('-50.50')")
        page.click("[data-bank-import]")
        importer = page.locator("[data-import-dialog]")
        importer.wait_for(state="visible")
        page.set_input_files("[data-import-form] [name=file]", files=[{"name": "示例对账单.csv", "mimeType": "text/csv",
                                                                     "buffer": "交易日期,摘要\n".encode("utf-8")}])
        importer.locator("[data-import-read]").click()
        importer.locator("[data-import-sample] tr").first.wait_for()
        assert importer.locator("select[data-field=income]").input_value() == "2"
        assert "共识别 1 行" in importer.inner_text()
        importer.locator("select[data-field=income]").select_option("1")
        assert importer.locator("[data-import-preview]").is_hidden()
        assert importer.locator("[data-import-actions] button").count() == 0
        importer.locator("[data-import-read]").click()
        importer.locator(".finance-dialog-actions button", has_text="导入").click()
        page.click(".bf-confirm [data-bf-ok]")
        page.wait_for_function("() => document.querySelector('.bf-toasts')?.textContent.includes('导入 1 行')")
        assert [item[0] for item in raw] == ["/finance/cash/accounts/100201/statements/file/preview",
                                             "/finance/cash/accounts/100201/statements/file/preview",
                                             "/finance/cash/accounts/100201/statements/file/import"]
        assert raw[-1][2] == "示例对账单.csv" and raw[-1][3] == {"header_row": 1, "date": 0, "summary": 1, "income": 2, "expense": 3}

        page.click("[data-bank-view=balance]")
        page.wait_for_selector(".finance-balance-side")
        assert page.inner_text("[data-bank-balance-badge]") == "相差 -130.50"
        assert "银行已收、企业未收" in page.inner_text("[data-bank-balance]") and "示例运费回款" in page.inner_text("[data-bank-balance]")
        assert errors == []


def test_cash_reports_and_settings(browser):  # noqa: F811
    context, page, errors, posts, gets, _ = _open(browser)
    with context:
        page.goto(f"{ORIGIN}/modules/finance/funds#cashreports")
        page.wait_for_selector("[data-panel=cashreports]")
        page.wait_for_selector("[data-cashreport-rows] tr.finance-row--subtotal")
        assert "银行小计" in page.inner_text("[data-cashreport-rows]") and "380.00" in page.inner_text("[data-cashreport-foot]")
        page.click("[data-cashreport-view=analysis]")
        page.wait_for_selector("[data-cashreport-analysis] svg rect")
        assert page.is_hidden("[data-cashreport-table-wrap]")
        assert "其他（凭证录入）" in page.inner_text("[data-cashreport-analysis]")

        page.goto(f"{ORIGIN}/modules/finance#settings")
        page.wait_for_selector("[data-panel=settings]")
        page.wait_for_selector("[data-fund-rows] tr:nth-child(2)")
        assert "2026-12-01 -50.50" in page.inner_text("[data-fund-rows]")
        page.locator("[data-fund-rows] tr").nth(1).locator("button", has_text="编辑").click()
        fund = page.locator("[data-fund-dialog]")
        fund.wait_for(state="visible")
        assert page.input_value("[data-fund-form] [name=statement_opening_balance]") == "50.5"
        assert page.is_checked("[data-fund-form] [name=statement_opening_negative]")
        fund.locator(".finance-dialog-actions button", has_text="保存").click()
        page.wait_for_function("() => document.querySelector('.bf-toasts')?.textContent.includes('资金账户已保存')")
        path, body = posts[-1]
        assert path == "/finance/cash/fund-accounts/2" and body["expected_revision"] == 3
        assert body["statement_opening_balance"] == "50.5" and body["statement_opening_negative"] is True
        assert body["platform_account_id"] is None
        page.locator("[data-cash-settings-form] [name=date_window_days]").fill("5")
        page.locator("[data-cash-settings-form] button[type=submit]").click()
        page.wait_for_function("() => document.querySelector('.bf-toasts')?.textContent.includes('核对设置已保存')")
        assert posts[-1][1]["settings"] == {"date_window_days": 5, "require_counterparty": False} and posts[-1][1]["expected_revision"] == 4
        assert errors == []


def test_mirrored_transfer_keeps_origin_and_existing_reference(browser):  # noqa: F811
    context, page, errors, posts, _, _ = _open(browser)
    with context:
        transfer = {
            "id": 81, "revision": 4, "category_id": 2, "status": "pending", "direction": "in",
            "account_code": "100201", "transfer_account": "1001", "posting_date": "2026-02-01",
            "amount": "11.2500", "summary": "银行转入", "counterparty_name": "示例户名", "waybill_no": "TEST-T18",
        }

        def registrations(route):
            if route.request.method == "GET":
                return route.fulfill(json={"ok": True, "data": [transfer]})
            return route.fallback()

        page.route("**/finance/cash-registrations*", registrations)
        page.goto(f"{ORIGIN}/modules/finance/cashier?book_id=1&period=2026-02#cash")
        row = page.locator(".finance-register-list tbody tr").filter(has_text="银行转入")
        row.wait_for()
        assert page.input_value("[data-cash-account]") == "1001"
        assert row.locator("td").nth(2).inner_text() == "—"
        assert row.locator("td").nth(3).inner_text() == "11.25"
        row.get_by_text("修改").click()
        form = page.locator("[data-cash-entry-form]")
        form.wait_for(state="visible")
        assert form.locator("[name=waybill_no]").input_value() == "TEST-T18"
        form.locator("[name=summary]").fill("已补附件的转账")
        form.get_by_text("保存修改").click()
        page.locator("[data-cash-entry-dialog]").wait_for(state="hidden")
        path, data = posts[-1]
        assert path == "/finance/cash-registrations"
        assert data["id"] == 81 and data["revision"] == 4
        for key in ("direction", "account_code", "transfer_account", "waybill_no", "counterparty_name"):
            assert data["entry"][key] == transfer[key]
        assert not errors


def test_conflict_candidates_outside_date_filter_and_account_change(browser):  # noqa: F811
    context, page, errors, posts, _, _ = _open(browser)
    with context:
        def reconcile(route):
            q = parse_qs(urlparse(route.request.url).query)
            candidates = [dict(RECONCILE["entries"][0], posting_date="2026-11-30", id=11)]
            conflict = {"candidates": candidates, "reason": "多笔流水争用同一分录"}
            statement = dict(RECONCILE["statements"][0], conflict=conflict)
            return route.fulfill(json={"ok": True, "data": dict(
                RECONCILE, account_code="1001", date_from=q["start"][0], date_to=q["end"][0],
                statements=[statement], entries=[], counts={"statements_open": 1, "entries_open": 0})})

        page.route("**/finance/cash/reconcile?*", reconcile)
        page.set_viewport_size({"width": 1024, "height": 768})
        page.goto(f"{ORIGIN}/modules/finance/funds?book_id=1&period=2026-12#bank")
        page.locator("[data-bank-statement-rows] input").wait_for()
        page.check("[data-bank-conflicts]")
        page.check("[data-bank-statement-rows] input")
        page.check("[data-bank-entry-rows] input")
        assert page.is_enabled("[data-bank-manual]") and "差额 0.00" in page.inner_text("[data-bank-selected]")
        assert "2026-11-30" in page.inner_text("[data-bank-entry-rows]")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert page.locator(".finance-bank-sides .table-wrap").evaluate_all(
            "nodes => nodes.every(n => n.scrollWidth <= n.clientWidth + 1)")
        page.select_option("[data-bank-account]", "100201")
        page.locator("[data-bank-entry-rows]").get_by_text("账户、期间或对账记录不一致", exact=False).wait_for()
        assert page.is_hidden("[data-bank-selection]") and page.is_disabled("[data-bank-auto]")
        assert not errors and not posts
