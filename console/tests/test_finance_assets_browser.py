"""财务第④期固定资产（2026-12-10）：资产卡片、新增卡片、变动、清理、生成凭证、折旧统计表、明细账、对账与设置里的资产类别，
在 Chromium 中对合成接口数据运行。

全部数据虚构；只验证页面行为，折旧、凭证与对账规则由 tests/test_finance_assets_mysql.py 覆盖。
"""
import json
from urllib.parse import parse_qs, urlparse

from console.tests.test_finance_close_browser import _render
from console.tests.test_finance_vouchers_browser import ACCOUNTS, CONSOLE_DIR, ORIGIN, PARTIES, _account, browser  # noqa: F401

ASSET_ACCOUNTS = [*ACCOUNTS, _account("1601", "固定资产", "asset", "debit"), _account("1602", "累计折旧", "asset", "credit"),
                  _account("5602", "管理费用", "profit_loss", "debit", group=True),
                  _account("560209", "折旧费", "profit_loss", "debit", parent="5602", account_type="expense")]
CATEGORIES = [{"id": 4, "code": "04", "name": "运输工具", "method": "straight_line", "method_text": "年限平均法", "months": 48,
               "residual_rate": "5.00", "expense_account": "560209", "expense_name": "折旧费", "accum_account": "1602",
               "accum_name": "累计折旧", "sort_order": 40, "is_active": True, "revision": 1, "updated_by": "migration_106", "used": True},
              {"id": 5, "code": "05", "name": "电子设备", "method": "straight_line", "method_text": "年限平均法", "months": 36,
               "residual_rate": "5.00", "expense_account": "560209", "expense_name": "折旧费", "accum_account": "1602",
               "accum_name": "累计折旧", "sort_order": 50, "is_active": True, "revision": 1, "updated_by": "migration_106", "used": False}]
ROW = {"id": 9, "code": "000001", "name": "示例货车", "category_id": 4, "category_name": "运输工具", "category_code": "04", "spec": "",
       "quantity": "1", "department": "运输部", "user_name": "", "location": "", "start_date": "2026-10-15", "entry_month": "2026-10",
       "method": "straight_line", "method_text": "年限平均法", "original_value": "48000.00", "months": 48, "residual_rate": "5.00",
       "opening_accumulated": "0.00", "expense_account": "560209", "accum_account": "1602", "purchase_recorded": False, "note": "",
       "status": "in_use", "disposed_month": None, "revision": 3, "is_original": False, "updated_by": "demo",
       "accumulated_start": "950.00", "this_month": "950.00", "generated": False, "pending": "950.00", "accumulated_end": "1900.00",
       "net_value": "46100.00", "year_to_date": "1900.00", "months_used": 2, "residual_value": "2400.00", "status_text": "在用"}
TOTALS = {key: ROW[key] for key in ("original_value", "accumulated_start", "this_month", "accumulated_end", "net_value", "year_to_date")}
DETAIL = {**{key: ROW[key] for key in ROW if key not in TOTALS or key == "original_value"}, "fresh": False, "can_undo": False,
          "latest_change_id": 21, "changes": []}
CHANGE = {"id": 21, "asset_id": 9, "asset_code": "000001", "asset_name": "示例货车", "asset_revision": 3, "period_month": "2026-10",
          "change_type": "add", "change_text": "新增", "before": None, "after": {"original_value": "48000.00"}, "note": "",
          "created_by": "demo", "created_at": "2026-10-15 10:00:00", "amount": "48000.00", "direction": "increase", "voucher": None,
          "can_generate": True, "can_remove": False, "no_voucher_reason": None, "can_undo": False}


def _open(browser):  # noqa: F811
    html = _render()
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    page.set_default_timeout(5000)
    errors, posts, gets = [], [], []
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
            body = json.loads(route.request.post_data or "{}")
            posts.append((path, body))
            if path == "/finance/assets":
                return reply(route, {**DETAIL, "id": 10, "code": "000002"})
            if path.endswith("/voucher"):
                return reply(route, {"id": 80, "voucher_no": "记-2026-12-0005"})
            return reply(route, DETAIL)
        query = {key: values[0] for key, values in parse_qs(parsed.query, keep_blank_values=True).items()}
        gets.append((path, query))
        data = {"/finance/accounts": ASSET_ACCOUNTS, "/finance/parties": PARTIES, "/finance/assets/categories": CATEGORIES,
                "/finance/assets": {"month": "2026-12", "rows": [ROW], "totals": TOTALS},
                "/finance/assets/9": DETAIL,
                "/finance/assets/changes": {"month": "2026-10", "changes": [CHANGE]},
                "/finance/assets/report": {"month": "2026-12", "by": "category", "totals": TOTALS,
                                           "rows": [{"code": "04", "name": "运输工具", "count": 1, **TOTALS}]},
                "/finance/assets/9/ledger": {"asset": DETAIL, "rows": [
                    {"kind": "event", "month": "2026-10", "summary": "新增", "original_debit": "48000.00", "original_credit": "0.00",
                     "original_balance": "48000.00", "accum_debit": "0.00", "accum_credit": "0.00", "accum_balance": "0.00",
                     "net_value": "48000.00"},
                    {"kind": "month", "month": "2026-11", "summary": "本月合计", "original_debit": "0.00", "original_credit": "0.00",
                     "original_balance": "48000.00", "accum_debit": "0.00", "accum_credit": "950.00", "accum_balance": "950.00",
                     "net_value": "47050.00"}]},
                "/finance/assets/reconcile": {"month": "2026-12", "rows": [
                    {"label": "原值", "card": "48000.00", "account": "1601", "ledger": "48000.00", "difference": "0.00", "balanced": True},
                    {"label": "累计折旧", "card": "1900.00", "account": "1602", "ledger": "950.00", "difference": "950.00",
                     "balanced": False}]},
                "/finance/assets/opening-hint": {"months_used": 13, "accumulated": "12350.00"},
                "/finance/settings": {"start_month": "2026-10", "start_month_locked": True, "suspense_account": None,
                                      "transit_account": None, "current_profit_account": None, "retained_earnings_account": None,
                                      "revision": 1},
                "/finance/cash/settings": {"settings": {"date_window_days": 3, "require_counterparty": False}, "revision": 1},
                "/finance/cash/fund-accounts": {"accounts": [], "can_add_bank": True, "platform_accounts": []},
                }.get(path, [])
        return reply(route, data)

    page.route("**/*", serve)
    page.goto(f"{ORIGIN}/modules/finance")
    return context, page, errors, posts, gets


def test_cards_list_new_card_change_and_dispose(browser):  # noqa: F811
    context, page, errors, posts, gets = _open(browser)
    with context:
        page.goto(f"{ORIGIN}/modules/finance/assets#assets")
        page.wait_for_selector("[data-panel=assets]")
        page.wait_for_selector("[data-asset-rows] tr td:has-text('示例货车')")
        row = page.locator("[data-asset-rows] tr").first
        assert "950.00（未生成）" in row.inner_text() and "46,100.00" in row.inner_text()
        assert "46,100.00" in page.inner_text("[data-asset-totals]")

        page.click("[data-asset-new]")
        dialog = page.locator("[data-asset-dialog]")
        dialog.wait_for(state="visible")
        page.select_option("[data-asset-form] [name=category_id]", "5")
        assert page.input_value("[data-asset-form] [name=months]") == "36"
        assert page.input_value("[data-asset-form] [name=expense_account]") == "560209"
        page.fill("[data-asset-form] [name=name]", "示例电脑")
        page.fill("[data-asset-form] [name=start_date]", "2025-10-01")
        page.dispatch_event("[data-asset-form] [name=start_date]", "change")
        assert page.is_visible("[data-asset-opening]") and not page.is_visible("[data-asset-recorded]")  # 原始卡片
        page.fill("[data-asset-form] [name=original_value]", "6000")
        dialog.locator("[data-asset-hint]").click()
        page.wait_for_function("() => document.querySelector('[data-asset-form] [name=opening_accumulated]').value === '12350'")
        assert gets[-1][1]["method"] == "straight_line" and gets[-1][1]["original_value"] == "6000"
        dialog.locator(".finance-dialog-actions button", has_text="保存").click()
        page.wait_for_function("() => document.querySelector('.bf-toasts')?.textContent.includes('000002')")
        path, body = next(item for item in posts if item[0] == "/finance/assets")
        assert body["category_id"] == 5 and body["opening_accumulated"] == "12350" and body["purchase_recorded"] is False

        row = page.locator("[data-asset-rows] tr").first
        row.locator("button", has_text="编辑").click()
        dialog.wait_for(state="visible")
        assert page.is_visible("[data-asset-lock-note]")
        assert page.is_disabled("[data-asset-form] [name=original_value]") and page.is_enabled("[data-asset-form] [name=name]")
        dialog.locator("[data-dialog-close]").click()

        row.locator("button", has_text="变动").click()
        change = page.locator("[data-asset-change-dialog]")
        change.wait_for(state="visible")
        change.locator("[data-asset-change-type=transfer]").click()
        assert page.is_visible("[data-asset-change-part=transfer]") and not page.is_visible("[data-asset-change-part=value]")
        page.fill("[data-asset-change-form] [name=department]", "仓储部")
        change.locator(".finance-dialog-actions button").click()
        page.wait_for_function("() => document.querySelector('.bf-toasts')?.textContent.includes('变动已保存')")
        path, body = posts[-1]
        assert path == "/finance/assets/9/change" and body["type"] == "transfer" and body["department"] == "仓储部"
        assert body["expected_revision"] == 3

        page.locator("[data-asset-rows] tr").first.locator("button", has_text="清理").click()
        page.locator("[data-asset-dispose-dialog]").wait_for(state="visible")
        page.fill("[data-asset-dispose-form] [name=note]", "出售")
        page.locator("[data-asset-dispose-dialog] .finance-dialog-actions button").click()
        page.click(".bf-confirm [data-bf-ok]")
        page.wait_for_function("() => document.querySelector('.bf-toasts')?.textContent.includes('已清理')")
        assert posts[-1][0] == "/finance/assets/9/dispose" and posts[-1][1]["note"] == "出售"
        assert errors == []


def test_changes_report_ledger_reconcile_and_categories(browser):  # noqa: F811
    context, page, errors, posts, gets = _open(browser)
    with context:
        page.goto(f"{ORIGIN}/modules/finance/assets#assets")
        page.wait_for_selector("[data-panel=assets]")
        page.wait_for_selector("[data-asset-rows] tr td:has-text('示例货车')")
        page.click("[data-asset-view=changes]")
        page.wait_for_selector("[data-asset-rows] button:has-text('生成凭证')")
        assert not page.is_visible("[data-asset-new]")
        page.click("[data-asset-rows] button:has-text('生成凭证')")
        voucher = page.locator("[data-asset-voucher-dialog]")
        voucher.wait_for(state="visible")
        assert "借 1601 固定资产 48,000.00" in voucher.inner_text()
        assert "1601 固定资产" not in voucher.locator("[name=counter_account]").inner_text()
        page.select_option("[data-asset-voucher-form] [name=counter_account]", "1002")
        voucher.locator(".finance-dialog-actions button").click()
        page.wait_for_function("() => document.querySelector('.bf-toasts')?.textContent.includes('记-2026-12-0005')")
        assert posts[-1][0] == "/finance/assets/changes/21/voucher" and posts[-1][1]["counter_account"] == "1002"

        page.click("[data-asset-view=report]")
        page.wait_for_selector("[data-asset-rows] td:has-text('运输工具')")
        assert "合计" in page.inner_text("[data-asset-foot]")
        page.click("[data-asset-view=ledger]")
        page.wait_for_selector("[data-asset-rows] td:has-text('本月合计')")
        assert page.input_value("[data-asset-ledger-asset]") == "9"

        page.click("[data-asset-reconcile]")
        dialog = page.locator("[data-asset-reconcile-dialog]")
        dialog.wait_for(state="visible")
        assert "不平衡" in dialog.inner_text() and "950.00" in dialog.inner_text()
        dialog.locator("[data-dialog-close]").click()

        page.goto(f"{ORIGIN}/modules/finance#settings")
        page.wait_for_selector("[data-panel=settings]")
        page.wait_for_selector("[data-asset-category-rows] td:has-text('电子设备')")
        rows = page.locator("[data-asset-category-rows] tr")
        assert rows.nth(0).locator("button", has_text="删除").count() == 0  # 已有卡片用的类别不能删
        rows.nth(1).locator("button", has_text="修改").click()
        page.locator("[data-asset-category-dialog]").wait_for(state="visible")
        page.fill("[data-asset-category-form] [name=months]", "60")
        page.locator("[data-asset-category-dialog] .finance-dialog-actions button").click()
        page.wait_for_function("() => document.querySelector('.bf-toasts')?.textContent.includes('资产类别已保存')")
        path, body = posts[-1]
        assert path == "/finance/assets/categories" and body["months"] == "60" and body["id"] == 5 and body["expected_revision"] == 1
        assert errors == []
