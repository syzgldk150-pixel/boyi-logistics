"""财务第⑤期工资（2026-12-10）：工资表录入与保存、新建（复制上期）、发放、员工、工资统计与设置里的工资科目、部门、工资项目、
社保公积金，在 Chromium 中对合成接口数据运行。

全部数据虚构；只验证页面行为，工资、个税、计提与发放规则由 tests/test_finance_payroll_mysql.py 覆盖。
"""
import json
from urllib.parse import parse_qs, urlparse

from console.tests.test_finance_close_browser import _render
from console.tests.test_finance_vouchers_browser import ACCOUNTS, CONSOLE_DIR, ORIGIN, PARTIES, _account, browser  # noqa: F401

PAYROLL_ACCOUNTS = [*ACCOUNTS, _account("5602", "管理费用", "profit_loss", "debit", group=True),
                    _account("560201", "工资", "profit_loss", "debit", parent="5602", account_type="expense"),
                    _account("2211", "应付职工薪酬", "liability", "credit", group=True),
                    _account("221101", "工资", "liability", "credit", parent="2211", account_type="payable"),
                    _account("221102", "社会保险费", "liability", "credit", parent="2211", account_type="payable"),
                    _account("221103", "住房公积金", "liability", "credit", parent="2211", account_type="payable"),
                    _account("224102", "代扣个人社保公积金", "liability", "credit", account_type="payable"),
                    _account("222106", "应交个人所得税", "liability", "credit", account_type="payable")]
ITEMS = [{"id": 1, "name": "基本工资", "kind": "add", "account_code": None, "account_name": None, "sort_order": 10, "is_active": True,
          "revision": 1, "kind_text": "税前加项", "used": True},
         {"id": 4, "name": "扣款", "kind": "deduct", "account_code": None, "account_name": None, "sort_order": 40, "is_active": True,
          "revision": 1, "kind_text": "税前减项", "used": False}]
SOCIAL = [{"code": "pension", "name": "养老保险", "is_fund": False, "has_personal": True, "base": "5000.00", "company_rate": "16",
           "personal_rate": "8", "is_active": True, "revision": 2},
          {"code": "injury", "name": "工伤保险", "is_fund": False, "has_personal": False, "base": None, "company_rate": None,
           "personal_rate": None, "is_active": True, "revision": 1}]
SETUP = {"settings": {"wage_payable": "221101", "social_payable": "221102", "fund_payable": "221103", "withheld_account": "224102",
                      "tax_account": "222106", "names": {}, "revision": 1},
         "departments": [{"id": 1, "code": "01", "name": "办公室", "wage_account": "560201", "wage_name": "工资", "social_account": "560201",
                          "social_name": "工资", "site_code": None, "sort_order": 10, "is_active": True, "revision": 1, "used": 2}],
         "items": ITEMS, "social_items": SOCIAL}
EMPLOYEES = [{"id": 7, "code": "000001", "name": "示例员工甲", "department_id": 1, "department_name": "办公室", "join_month": "2026-01",
              "leave_month": None, "social_enabled": True, "social_base": None, "fund_base": None, "special_deduction": "1000.00",
              "opening": None, "note": "", "revision": 2, "updated_by": "demo", "used": True},
             {"id": 8, "code": "000002", "name": "示例员工乙", "department_id": 1, "department_name": "办公室", "join_month": "2026-12",
              "leave_month": None, "social_enabled": False, "social_base": None, "fund_base": None, "special_deduction": "0.00",
              "opening": None, "note": "", "revision": 1, "updated_by": "demo", "used": False}]
LINE = {"employee_id": 7, "code": "000001", "name": "示例员工甲", "department_id": 1, "department_name": "办公室", "items": {"1": "9000.00"},
        "personal": {"pension": "400.00"}, "company": {"pension": "800.00"}, "gross": "9000.00", "personal_total": "400.00",
        "company_social": "800.00", "company_fund": "0.00", "special_deduction": "1000.00", "tax_reference": "78.00", "tax_final": "78.00",
        "after_tax": "0.00", "net": "8522.00", "tax_overridden": False,
        "tax_detail": {"months": 1, "income": "9000.00", "deduction": "5000.00", "social": "400.00", "special": "1000.00",
                       "taxable": "2600.00", "rate": "3", "quick": "0.00", "payable": "78.00", "withheld": "0.00", "current": "78.00"}}
TOTALS = {"gross": "9000.00", "personal_total": "400.00", "company_social": "800.00", "company_fund": "0.00", "special_deduction": "1000.00",
          "tax_reference": "78.00", "tax_final": "78.00", "after_tax": "0.00", "net": "8522.00", "item:1": "9000.00"}
BASE = {"latest_month": "2026-12", "items": [{"id": i["id"], "name": i["name"], "kind": i["kind"], "is_active": True} for i in ITEMS],
        "social_items": [{"code": s["code"], "name": s["name"], "is_fund": s["is_fund"], "has_personal": s["has_personal"]} for s in SOCIAL]}
OPEN_SHEET = {**BASE, "month": "2026-12", "exists": True, "id": 3, "revision": 4, "updated_by": "demo", "accrued": False, "accrual_vouchers": [],
              "paid": False, "payment": None, "latest": True, "editable": True, "lines": [LINE], "totals": TOTALS, "addable": [8]}
ACCRUED_SHEET = {**OPEN_SHEET, "month": "2026-11", "accrued": True, "editable": False,
                 "accrual_vouchers": [{"id": 55, "voucher_no": "记-2026-11-0009", "reviewed": False}]}
EMPTY_SHEET = {**BASE, "month": "2027-01", "exists": False, "can_create": True, "candidates": [7, 8]}


def _open(browser):  # noqa: F811
    html = _render()
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    page.set_default_timeout(5000)
    errors, posts = [], []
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
            posts.append((path, json.loads(route.request.post_data or "{}")))
            return reply(route, {"id": 99, "voucher_no": "记-2026-12-0010"})
        query = {key: values[0] for key, values in parse_qs(parsed.query, keep_blank_values=True).items()}
        sheets = {"2026-12": OPEN_SHEET, "2026-11": ACCRUED_SHEET}
        data = {"/finance/accounts": PAYROLL_ACCOUNTS, "/finance/parties": PARTIES, "/finance/payroll/setup": SETUP,
                "/finance/payroll/employees": EMPLOYEES, "/finance/payroll/sheet": sheets.get(query.get("month"), EMPTY_SHEET),
                "/finance/payroll/summary": {"year": 2026, "rows": [{"month": "2026-12", "department": "办公室", "people": 1, "gross": "9000.00",
                                                                      "personal": "400.00", "company": "800.00", "tax": "78.00",
                                                                      "after_tax": "0.00", "net": "8522.00"}],
                                             "total": {"gross": "9000.00", "personal": "400.00", "company": "800.00", "tax": "78.00",
                                                       "after_tax": "0.00", "net": "8522.00"}},
                "/finance/settings": {"start_month": "2026-10", "start_month_locked": True, "suspense_account": None,
                                      "transit_account": None, "current_profit_account": None, "retained_earnings_account": None,
                                      "revision": 1},
                "/finance/cash/settings": {"settings": {"date_window_days": 3, "require_counterparty": False}, "revision": 1},
                "/finance/cash/fund-accounts": {"accounts": [{"account_code": "1001", "display_name": "现金", "is_enabled": True}],
                                                "can_add_bank": True, "platform_accounts": []},
                }.get(path, [])
        return reply(route, data)

    page.route("**/*", serve)
    page.goto(f"{ORIGIN}/modules/finance")
    return context, page, errors, posts


def _sheet(page, month):
    page.fill("[data-payroll-month]", month)
    page.dispatch_event("[data-payroll-month]", "change")


def test_sheet_edit_save_add_and_detail(browser):  # noqa: F811
    context, page, errors, posts = _open(browser)
    with context:
        page.goto(f"{ORIGIN}/modules/finance/payroll#payroll")
        page.wait_for_selector("[data-panel=payroll]")
        _sheet(page, "2026-12")
        page.wait_for_selector("[data-payroll-rows] tr td:has-text('示例员工甲')")
        assert "8,522.00" in page.inner_text("[data-payroll-totals]")
        assert page.is_visible("[data-payroll-save]") and not page.is_visible("[data-payroll-pay]")
        row = page.locator("[data-payroll-rows] tr").first
        assert row.locator("input[data-item-id='1']").input_value() == "9000"
        row.locator("input[data-item-id='1']").fill("9500")
        row.locator("input[data-tax]").fill("80")
        page.click("[data-payroll-save]")
        page.wait_for_function("() => document.querySelector('.bf-toasts')?.textContent.includes('工资表已保存')")
        path, body = posts[-1]
        assert path == "/finance/payroll/sheets/2026-12/save" and body["expected_revision"] == 4
        assert body["lines"] == [{"employee_id": 7, "items": {"1": "9500"}, "special_deduction": "1000", "tax_final": "80"}]

        page.select_option("[data-payroll-add-select]", "8")
        page.click("[data-payroll-add-button]")
        page.wait_for_function("() => document.querySelector('.bf-toasts')?.textContent.includes('已加入工资表')")
        assert [line["employee_id"] for line in posts[-1][1]["lines"]] == [7, 8]

        page.locator("[data-payroll-rows] tr").first.locator("button", has_text="查看").click()
        detail = page.locator("[data-payroll-detail-dialog]")
        detail.wait_for(state="visible")
        assert "养老保险" in detail.inner_text() and "2,600.00" in detail.inner_text()
        detail.locator("[data-dialog-close]").click()
        assert errors == []


def test_accrued_sheet_pays_and_empty_month_creates(browser):  # noqa: F811
    context, page, errors, posts = _open(browser)
    with context:
        page.goto(f"{ORIGIN}/modules/finance/payroll#payroll")
        page.wait_for_selector("[data-panel=payroll]")
        _sheet(page, "2026-11")
        page.wait_for_selector("[data-payroll-note] button:has-text('记-2026-11-0009')")
        assert not page.is_visible("[data-payroll-save]") and page.is_visible("[data-payroll-pay]")
        assert page.locator("[data-payroll-rows] input").count() == 0
        page.click("[data-payroll-pay]")
        pay = page.locator("[data-payroll-pay-dialog]")
        pay.wait_for(state="visible")
        page.select_option("[data-payroll-pay-form] [name=fund_account]", "1001")
        page.fill("[data-payroll-pay-form] [name=posting_date]", "2026-12-10")
        pay.locator(".finance-dialog-actions button").click()
        page.wait_for_function("() => document.querySelector('.bf-toasts')?.textContent.includes('发放凭证已生成')")
        path, body = posts[-1]
        assert path == "/finance/payroll/sheets/2026-11/pay" and body["fund_account"] == "1001" and body["posting_date"] == "2026-12-10"

        _sheet(page, "2027-01")
        page.wait_for_selector("[data-payroll-create-button]:visible")
        page.click("[data-payroll-create-button]")
        page.wait_for_function("() => document.querySelector('.bf-toasts')?.textContent.includes('工资表已新建')")
        assert posts[-1] == ("/finance/payroll/sheets", posts[-1][1]) and posts[-1][1]["month"] == "2027-01" and posts[-1][1]["copy_previous"]
        assert errors == []


def test_employees_summary_and_settings(browser):  # noqa: F811
    context, page, errors, posts = _open(browser)
    with context:
        page.goto(f"{ORIGIN}/modules/finance/payroll#payroll")
        page.wait_for_selector("[data-panel=payroll]")
        page.click("[data-payroll-view=employees]")
        page.wait_for_selector("[data-payroll-rows] td:has-text('示例员工乙')")
        assert page.is_visible("[data-employee-new]") and not page.is_visible("[data-payroll-month]")
        rows = page.locator("[data-payroll-rows] tr")
        assert rows.nth(0).locator("button", has_text="删除").count() == 0  # 进过工资表的员工不能删
        page.click("[data-employee-new]")
        dialog = page.locator("[data-employee-dialog]")
        dialog.wait_for(state="visible")
        page.fill("[data-employee-form] [name=name]", "示例员工丙")
        page.fill("[data-employee-form] [name=opening_year]", "2026")
        page.fill("[data-employee-form] [name=opening_months]", "9")
        page.fill("[data-employee-form] [name=opening_income]", "90000")
        dialog.locator(".finance-dialog-actions button").click()
        page.wait_for_function("() => document.querySelector('.bf-toasts')?.textContent.includes('员工已保存')")
        path, body = posts[-1]
        assert path == "/finance/payroll/employees" and body["department_id"] == 1 and body["opening"]["months"] == 9

        page.click("[data-payroll-view=summary]")
        page.wait_for_selector("[data-payroll-rows] td:has-text('办公室')")
        assert "8,522.00" in page.inner_text("[data-payroll-totals]")

        page.goto(f"{ORIGIN}/modules/finance#settings")
        page.wait_for_selector("[data-panel=settings]")
        page.wait_for_selector("[data-social-rows] tr[data-social-code=pension]")
        assert page.input_value("[data-payroll-settings-form] [name=tax_account]") == "222106"
        assert page.is_disabled("[data-social-rows] tr[data-social-code=injury] [name=personal_rate]")
        page.fill("[data-social-rows] tr[data-social-code=injury] [name=company_rate]", "0.4")
        page.click("[data-social-save]")
        page.wait_for_function("() => document.querySelector('.bf-toasts')?.textContent.includes('社保公积金已保存')")
        path, body = posts[-1]
        assert path == "/finance/payroll/social"
        injury = next(item for item in body["items"] if item["code"] == "injury")
        assert injury["company_rate"] == "0.4" and injury["personal_rate"] is None and injury["expected_revision"] == 1

        page.click("[data-payroll-item-new]")
        item = page.locator("[data-payroll-item-dialog]")
        item.wait_for(state="visible")
        assert not page.is_visible("[data-payroll-item-account]")
        page.select_option("[data-payroll-item-form] [name=kind]", "after_tax")
        assert page.is_visible("[data-payroll-item-account]")
        page.fill("[data-payroll-item-form] [name=name]", "代扣餐费")
        page.select_option("[data-payroll-item-form] [name=account_code]", "224102")
        item.locator(".finance-dialog-actions button").click()
        page.wait_for_function("() => document.querySelector('.bf-toasts')?.textContent.includes('工资项目已保存')")
        assert posts[-1][1]["kind"] == "after_tax" and posts[-1][1]["account_code"] == "224102"
        assert errors == []


def test_payroll_edit_cancel_month_switch_and_zero_override(browser):  # noqa: F811
    context, page, errors, posts = _open(browser)
    with context:
        page.set_viewport_size({"width": 390, "height": 844})
        page.route("**/finance/payroll/sheet?month=2026-12", lambda route: route.fulfill(
            json={"ok": True, "data": {**OPEN_SHEET, "lines": [{**LINE, "tax_overridden": True, "tax_final": "0.00"}]}}))
        page.goto(f"{ORIGIN}/modules/finance/payroll?book_id=1&period=2026-12#payroll")
        entry = page.locator("[data-payroll-rows] input[data-item-id='1']")
        entry.wait_for()
        assert page.input_value("[data-payroll-rows] [data-tax]") == "0"
        entry.fill("9600")
        entry.press("Enter")
        assert page.evaluate("document.activeElement.matches('.finance-payroll-input[data-item-id], [data-special]')")
        assert "已改 1 项" in page.inner_text("[data-payroll-diff]")
        page.locator("[data-payroll-month]").evaluate("el=>{el.value='2026-11';el.dispatchEvent(new Event('change'));}")
        page.click(".bf-confirm [data-bf-cancel]")
        page.wait_for_function("document.querySelector('[data-payroll-month]').value==='2026-12'")
        assert entry.input_value() == "9600" and not posts
        page.locator("[data-payroll-rows]").get_by_text("移出", exact=True).click()
        page.click("[data-payroll-undo]")
        assert entry.input_value() == "9600"
        page.click("[data-payroll-save]")
        page.wait_for_function("document.querySelector('.bf-toasts')?.textContent.includes('工资表已保存')")
        assert posts[-1][1]["lines"][0]["tax_final"] == "0"
        assert not errors
