"""财务第①期（2026-12-05）：凭证列表、仿纸凭证录入（键盘）、A4 两张打印与期初余额页，在 Chromium 中对合成接口数据运行。

全部数据虚构；只验证页面行为，规则与校验由 shared/finance 的 MySQL 测试覆盖。
"""
import json
import os
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

from console.tests import test_handbook_console as handbook_console

CONSOLE_DIR = Path(__file__).resolve().parents[1]
ORIGIN = "https://console.test"
SHOTS = os.environ.get("HANDBOOK_SCREENSHOT_DIR")


def _account(code, name, root, normal, *, parent=None, group=False, party=False, account_type="other"):
    return {"code": code, "name": name, "parent_code": parent, "is_group": group, "is_active": True, "frozen": False,
            "requires_party": party, "requires_waybill": False, "root_type": root, "normal_balance": normal,
            "account_type": account_type}


ACCOUNTS = [
    _account("1001", "库存现金", "asset", "debit", account_type="cash"),
    _account("1002", "银行存款", "asset", "debit", account_type="bank"),
    _account("1122", "应收账款", "asset", "debit", group=True),
    _account("112201", "示例客户应收", "asset", "debit", parent="1122", party=True, account_type="receivable"),
    _account("2202", "应付账款", "liability", "credit", party=True, account_type="payable"),
    _account("4001", "实收资本", "equity", "credit", account_type="equity"),
    _account("6001", "主营业务收入", "profit_loss", "credit", account_type="income"),
    _account("6602", "管理费用", "profit_loss", "debit", account_type="expense"),
]
PARTIES = [{"id": 5, "name": "示例客户甲", "party_type": "customer", "is_active": True}]


def _line(no, summary, code, debit="0", credit="0", **extra):
    name = next(item["name"] for item in ACCOUNTS if item["code"] == code)
    return {"line_no": no, "summary": summary, "account_code": code, "account_name": name, "party_id": None, "party_name": None,
            "waybill_no": None, "site_code": None, "business_line": None, "debit": debit, "credit": credit, **extra}


def _voucher(vid, no, *, reviewed=False, created_by_id="2", lines=None, status="submitted"):
    lines = lines or [_line(1, "示例收款", "1002", debit="1200.0000"), _line(2, "示例收款", "6001", credit="1200.0000")]
    return {"id": vid, "voucher_no": no, "voucher_type": "manual", "status": status, "posting_date": "2026-12-03",
            "summary": lines[0]["summary"], "attachment_count": 2, "revision": 1, "created_by": "示例制单人",
            "created_by_id": created_by_id, "reviewed_by": "示例主管" if reviewed else None,
            "reviewed_at": "2026-12-04 10:00:00" if reviewed else None, "editable": not reviewed,
            "total_debit": "1200.0000", "total_credit": "1200.0000", "lines": lines,
            "cancelled_by": None, "cancelled_at": None, "cancel_reason": None, "deleted_by": None, "deleted_at": None}


VOUCHERS = [_voucher(11, "记-2026-12-0001"), _voucher(12, "记-2026-12-0002", reviewed=True),
            _voucher(13, "记-2026-12-0003", created_by_id="1")]
OPENING = {"start_month": "2026-07", "has_ytd": True, "editable": True,
           "rows": [{"account_code": "1002", "party_id": None, "party_name": None, "balance": "5000.0000", "ytd_debit": "0.0000", "ytd_credit": "0.0000"},
                    {"account_code": "4001", "party_id": None, "party_name": None, "balance": "5000.0000", "ytd_debit": "0.0000", "ytd_credit": "0.0000"}],
           "trial": {}, "voucher": {"id": 30, "voucher_no": "记-2026-07-0001", "reviewed": False, "reviewed_by": None}}


@pytest.fixture(scope="module")
def browser():
    playwright_api = pytest.importorskip("playwright.sync_api")
    with playwright_api.sync_playwright() as runtime:
        if not Path(runtime.chromium.executable_path).is_file():
            pytest.skip("Chromium is required for finance voucher regressions")
        with runtime.chromium.launch() as instance:
            yield instance


def _render():
    from console import app_support
    app, _ = handbook_console._ConsoleCase()._app(lambda *a: None)
    token = app_support._CURRENT_ADMIN_USER.set({"id": 1, "role": "admin", "username": "demo", "is_legacy_basic_auth": False,
                                                 "access_permissions": ["finance:view", "finance:operate"]})
    try:
        app._render_finance(handbook_console._handler({}), {})
    finally:
        app_support._CURRENT_ADMIN_USER.reset(token)
    return app.sent_html


def _open(browser, *, width=1440):
    html = _render()
    context = browser.new_context(viewport={"width": width, "height": 900}, accept_downloads=True)
    page = context.new_page()
    page.set_default_timeout(5000)
    errors, posts, gets = [], [], []
    page.on("pageerror", lambda error: errors.append(str(error)))

    def reply(route, data, status=200):
        body = {"ok": True, "data": data} if status == 200 else {"ok": False, "message": data}
        return route.fulfill(status=status, content_type="application/json", body=json.dumps(body, ensure_ascii=False))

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
            body = json.loads(route.request.post_data or "{}") if path != "/finance/opening-balances/import" else {}
            posts.append((path, body))
            if path == "/finance/vouchers":
                return reply(route, {**_voucher(40, "记-2026-12-0004", created_by_id="1"), "lines": [
                    {**line, "line_no": index + 1, "account_name": ""} for index, line in enumerate(body["lines"])]})
            if path == "/finance/vouchers/review":
                return reply(route, {"action": body["action"], "done": [{"id": 11, "voucher_no": "记-2026-12-0001"}],
                                     "skipped": [{"id": 13, "voucher_no": "记-2026-12-0003", "reason": "制单人不能审核自己的凭证"}]})
            if path == "/finance/opening-balances":
                return reply(route, {"id": 1, "count": len(body["rows"]), "voucher_id": 30,
                                     "trial": {"opening_balanced": True, "ytd_balanced": True, "balanced": True}})
            return reply(route, {})
        query = {key: values[0] for key, values in parse_qs(parsed.query).items()}
        gets.append((path, query))
        if path == "/finance/accounts":
            return reply(route, ACCOUNTS)
        if path == "/finance/parties":
            return reply(route, PARTIES)
        if path == "/finance/vouchers":
            return reply(route, VOUCHERS)
        if path.startswith("/finance/vouchers/") and path.rsplit("/", 1)[-1].isdigit():
            vid = int(path.rsplit("/", 1)[-1])
            return reply(route, next((item for item in VOUCHERS if item["id"] == vid), _voucher(vid, "记-2026-12-0004", created_by_id="1")))
        if path == "/finance/reports/trial-balance":
            return reply(route, {"rows": [{"code": "1002", "closing_debit": "8000.0000", "closing_credit": "0.0000"}]})
        if path == "/finance/opening-balances":
            return reply(route, OPENING)
        if path == "/finance/voucher-templates":
            return reply(route, [])
        return reply(route, [])

    page.route("**/*", serve)
    page.goto(f"{ORIGIN}/modules/finance")
    return context, page, errors, posts, gets


def _shot(page, name):
    if SHOTS:
        page.screenshot(path=str(Path(SHOTS) / f"{name}.png"), full_page=True)


def _accept_confirm(page):
    page.locator(".bf-confirm [data-bf-ok]").click()


def test_voucher_list_blocks_review_and_print(browser):
    context, page, errors, posts, gets = _open(browser)
    with context:
        page.locator("[data-book-groups]").get_by_text("做账", exact=True).click()
        page.click("#finance-tab-vouchers")
        page.wait_for_selector(".finance-vblock")
        assert page.locator(".finance-vblock").count() == 3
        assert gets[-1][0] == "/finance/vouchers" and gets[-1][1]["lines"] == "1"
        first = page.locator(".finance-vblock").first
        assert "未审核" in first.inner_text() and "1,200.00" in first.inner_text() and "附单据 2 张" in first.inner_text()
        second = page.locator(".finance-vblock").nth(1)
        assert "已审核" in second.inner_text() and "取消审核" in second.inner_text() and "删除" not in second.inner_text()
        own = page.locator(".finance-vblock").nth(2)
        assert "审核" not in own.locator(".finance-vblock-actions").inner_text()  # 不能审核自己的凭证（非超级管理员）
        assert "未审核 2" in page.inner_text("[data-voucher-counts]")
        _shot(page, "finance-vouchers-list")
        page.check("[data-voucher-select-all]")
        assert "已选 3 张" in page.inner_text("[data-voucher-selected]")
        page.click("[data-voucher-batch='review']")
        page.wait_for_selector(".bf-toast")
        assert posts[-1] == ("/finance/vouchers/review", {"ids": [11, 12, 13], "action": "review", "request_id": posts[-1][1]["request_id"]})
        assert "制单人不能审核自己的凭证" in page.inner_text(".bf-toasts")
        with page.expect_download() as info:
            page.click("[data-voucher-batch='print']")
        assert info.value.suggested_filename == "记账凭证-3张.pdf"
        assert page.get_attribute("[data-finance-ledger]", "data-last-print-pages") == "2"  # 3 张 → A4 两张一页
        assert errors == []


def test_voucher_dialog_keyboard_entry_and_save(browser):
    context, page, errors, posts, _ = _open(browser)
    with context:
        page.locator("[data-book-groups]").get_by_text("做账", exact=True).click()
        page.click("#finance-tab-vouchers")
        page.wait_for_selector(".finance-vblock")
        page.click("[data-voucher-new]")
        dialog = page.locator("[data-voucher-dialog]")
        dialog.wait_for(state="visible")
        assert dialog.locator(".finance-vline").count() == 4
        assert "新凭证" in dialog.locator("[data-voucher-state]").inner_text()
        page.keyboard.type("支付示例办公费")
        page.keyboard.press("Enter")
        page.keyboard.type("glfy")  # 拼音首字母找“管理费用”
        assert "6602" in dialog.locator(".finance-combo-list:not([hidden])").inner_text()
        page.keyboard.press("Enter")
        account = dialog.locator("[name=account]").first
        assert account.get_attribute("data-code") == "6602" and account.input_value() == "6602 管理费用"
        assert page.evaluate("document.activeElement.name") == "debit"  # 回车选中科目即跳到借方
        page.keyboard.type("350.5")
        page.keyboard.press("Enter")  # 借方已填，跳到下一行摘要并带出上一行摘要
        assert page.evaluate("document.activeElement.name") == "summary"
        assert page.evaluate("document.activeElement.value") == "支付示例办公费"
        page.keyboard.press("Enter")
        page.keyboard.type("1001")
        page.keyboard.press("Enter")  # 选中科目 → 借方
        page.keyboard.press("Enter")  # 借方空着 → 贷方
        page.keyboard.press("=")  # 本格补成借贷差额
        row = dialog.locator(".finance-vline").nth(1)
        assert row.locator("[name=credit]").input_value() == "350.50" and row.locator("[name=debit]").input_value() == ""
        assert "借贷平衡" in dialog.locator("[data-voucher-balance]").inner_text()
        assert "叁佰伍拾元伍角" in dialog.locator("[data-voucher-capital]").inner_text()
        digits = dialog.locator("[data-total-debit] span")
        assert digits.count() == 11 and "".join(digits.all_inner_texts()) == "35050"
        row.locator("[name=credit]").focus()
        page.keyboard.press(" ")  # 借贷互换
        assert row.locator("[name=debit]").input_value() == "350.50" and row.locator("[name=credit]").input_value() == ""
        page.keyboard.press(" ")
        third = dialog.locator(".finance-vline").nth(2).locator("[name=summary]")
        third.fill("..")
        third.dispatch_event("input")
        assert third.input_value() == "支付示例办公费"
        third.fill("")
        _shot(page, "finance-voucher-dialog")
        page.keyboard.press("Control+s")
        page.wait_for_function("document.querySelector('[data-voucher-no]').textContent === '0004'")
        path, body = posts[-1]
        assert path == "/finance/vouchers" and body["post"] is True and body["voucher_type"] == "manual"
        assert [(line["account_code"], line["debit"], line["credit"]) for line in body["lines"]] == [("6602", "350.50", ""), ("1001", "", "350.50")]
        assert errors == []


def test_voucher_dialog_blocks_unbalanced_save_but_allows_draft(browser):
    context, page, errors, posts, _ = _open(browser)
    with context:
        page.locator("[data-book-groups]").get_by_text("做账", exact=True).click()
        page.click("#finance-tab-vouchers")
        page.wait_for_selector(".finance-vblock")
        page.click("[data-voucher-new]")
        dialog = page.locator("[data-voucher-dialog]")
        dialog.locator("[name=account]").first.fill("1002")
        dialog.locator("[name=account]").first.press("Enter")
        dialog.locator("[name=debit]").first.fill("10")
        dialog.locator("[name=debit]").first.blur()
        dialog.locator("[name=account]").nth(1).fill("6001")
        dialog.locator("[name=account]").nth(1).press("Enter")
        dialog.locator("[name=credit]").nth(1).fill("8")
        dialog.locator("[name=credit]").nth(1).blur()
        count = len(posts)
        dialog.get_by_role("button", name="保存", exact=True).click()
        assert "借贷不平" in dialog.locator("[data-voucher-message]").inner_text() and len(posts) == count
        dialog.get_by_role("button", name="存草稿").click()
        page.wait_for_function("document.querySelector('[data-voucher-message]').textContent.includes('草稿')")
        assert posts[-1][1]["post"] is False
        assert errors == []


def test_reviewed_voucher_is_read_only(browser):
    context, page, errors, _, _ = _open(browser)
    with context:
        page.locator("[data-book-groups]").get_by_text("做账", exact=True).click()
        page.click("#finance-tab-vouchers")
        page.wait_for_selector(".finance-vblock")
        page.locator(".finance-vblock").nth(1).locator(".finance-vblock-no").click()
        dialog = page.locator("[data-voucher-dialog]")
        dialog.wait_for(state="visible")
        assert dialog.locator("[name=summary]").first.is_disabled()
        actions = dialog.locator("[data-voucher-actions]").inner_text()
        assert "取消审核" in actions and "打印" in actions and "保存" not in actions
        assert "审核人：示例主管" in dialog.locator("[data-voucher-people]").inner_text()
        dialog.locator("[data-voucher-prev]").click()
        page.wait_for_function("document.querySelector('[data-voucher-no]').textContent === '0001'")
        assert not dialog.locator("[name=summary]").first.is_disabled()
        assert errors == []


def test_opening_balances_grid_rolls_up_and_saves(browser):
    context, page, errors, posts, _ = _open(browser)
    with context:
        page.click("[data-book-settings]")
        page.click("#finance-tab-opening")
        page.wait_for_selector("[data-opening-rows] tr")
        assert page.inner_text("[data-opening-month]") == "2026-07"
        heads = page.locator("[data-opening-head] th").all_inner_texts()
        assert heads[-3:] == ["本年累计借方", "本年累计贷方", "年初余额"]
        assert "平衡" in page.inner_text("[data-opening-trial]")
        cash = page.locator("tr[data-code='1001'] [data-field='balance'] input")
        cash.fill("300")
        cash.dispatch_event("change")
        assert "差 300.00" in page.inner_text("[data-opening-trial]")
        page.click("tr[data-code='112201'] .finance-opening-party")
        party = page.locator("[data-opening-party-dialog]")
        party.locator("select").select_option("5")
        party.locator("input[data-field='balance']").fill("200")
        party.locator("[data-opening-party-done]").click()
        assert page.inner_text("tr[data-code='1122'] [data-field='balance']") == "200.00"  # 上级科目汇总
        page.click("[data-root='equity']")
        capital = page.locator("tr[data-code='4001'] [data-field='balance'] input")
        capital.fill("5500")
        capital.dispatch_event("change")
        assert "差" not in page.inner_text("[data-opening-trial]")
        _shot(page, "finance-opening")
        page.click("[data-opening-save]")
        page.wait_for_selector(".bf-toast")
        path, body = posts[-1]
        assert path == "/finance/opening-balances"
        rows = {(row["account_code"], row["party_id"]): row["balance"] for row in body["rows"]}
        assert rows == {("1002", None): "5000.0000", ("4001", None): "5500.0000", ("1001", None): "300.0000", ("112201", 5): "200.0000"}
        assert errors == []
