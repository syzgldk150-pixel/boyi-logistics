"""财务第②期（2026-12-05）：期末结转（勾选→测算金额→生成凭证）与结账（马上检查→分组→结账）在 Chromium 中对合成接口数据运行。

全部数据虚构；只验证页面行为，金额与检查规则由 tests/test_finance_transfers_mysql.py 覆盖。
"""
import json
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

from console.tests import test_handbook_console as handbook_console
from console.tests.test_finance_vouchers_browser import ACCOUNTS, CONSOLE_DIR, ORIGIN, PARTIES, browser  # noqa: F401

PROPOSAL = {"part": "all", "summary": "期末结转损益 2026-12", "lines": [
    {"account_code": "6001", "summary": "期末结转损益 2026-12", "site_code": "示例甲", "business_line": "快运", "party_id": None, "project_id": 3,
     "debit": "1200.1234", "credit": ""},
    {"account_code": "4001", "summary": "期末结转损益 2026-12", "site_code": None, "business_line": None, "party_id": None,
     "debit": "", "credit": "1200.1234"}]}


def _template(tid, code, name, kind, kind_text, **extra):
    return {"id": tid, "code": code, "name": name, "kind": kind, "kind_text": kind_text, "is_builtin": kind not in ("mapping", "formula"),
            "sort_order": tid, "is_active": True, "summary": "", "content": extra.pop("content", {}), "revision": 1,
            "updated_by": "migration_104", "updated_at": "2026-12-05 10:00:00", "vouchers": [], "basis": f"basis-{tid}",
            "applicable": True, "measured": False, "should_total": None, "already_total": None, "pending_total": None,
            "proposals": [], "error": None, **extra}


def _templates(measured_ids=()):
    vat = _template(1, "S01", "计提增值税", "vat", "计提增值税",
                    content={"rate": "1", "income_accounts": ["6001"], "payable_account": "2202"})
    profit = _template(4, "S09", "结转损益", "profit_loss", "结转损益", content={"separate": False})
    custom = _template(9, "Z01", "房租分摊到网点", "mapping", "对应结转")
    if 4 in measured_ids:
        profit.update(measured=True, should_total="1200.0000", already_total="0.0000", pending_total="1200.0000", proposals=[PROPOSAL])
    if 1 in measured_ids:
        vat.update(measured=True, should_total="0.0000", already_total="0.0000", pending_total="0.0000")
    return [vat, profit, custom]


def _item(key, group, label, ok, detail="", blocking=False):
    return {"key": key, "group": group, "label": label, "ok": ok, "blocking": blocking, "detail": detail}


ITEMS = [_item("asset_1001", "assets", "库存现金", True, "无赤字"),
         _item("profit_loss_transferred", "transfer", "损益科目已结转（余额为 0）", False, "未结转：6001 主营业务收入", True),
         _item("transfer_1", "transfer", "计提增值税", True, "本月不用生成"),
         _item("entertainment", "expense", "业务招待费", False, "本年 100.00，可扣 5.00，需纳税调增 95.00"),
         _item("voided_vouchers", "other", "作废凭证", False, "作废 1 张：记-2026-12-0002"),
         _item("trial_balanced", "other", "资产负债表平衡（试算平衡）", True)]
LABELS = (("assets", "资产类科目余额"), ("transfer", "期末结转"), ("aging", "往来挂账超过一年"), ("expense", "费用控制及纳税调整"),
          ("other", "其他异常"))


def _period(items):
    groups = []
    for key, label in LABELS:
        mine = [item for item in items if item["group"] == key]
        groups.append({"key": key, "label": label, "total": len(mine), "risks": sum(not i["ok"] for i in mine),
                       "blocking": sum(not i["ok"] and i["blocking"] for i in mine), "items": mine})
    return {"month": "2026-12", "status": "open", "version": 1, "checks": items, "groups": groups,
            "can_close": all(i["ok"] for i in items if i["blocking"]), "closes": [], "snapshot_matches": None}


def _render():
    from console import app_support
    app, _ = handbook_console._ConsoleCase()._app(lambda *a: None)
    token = app_support._CURRENT_ADMIN_USER.set({"id": 1, "role": "super_admin", "username": "demo", "is_legacy_basic_auth": False,
                                                 "access_permissions": ["finance:view", "finance:operate"]})
    try:
        app._render_finance(handbook_console._handler({}), {})
    finally:
        app_support._CURRENT_ADMIN_USER.reset(token)
    return app.sent_html


def _open(browser, state):  # noqa: F811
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
            if path == "/finance/transfers/generate":
                state["generated"] = True
                return reply(route, {"id": 50, "voucher_no": "记-2026-12-0009", "voucher_type": "closing", "status": "submitted",
                                     "posting_date": "2026-12-31", "summary": body["voucher"]["summary"], "attachment_count": 0,
                                     "revision": 1, "created_by": "demo", "created_by_id": "1", "reviewed_by": None,
                                     "reviewed_at": None, "editable": False, "deletable": True, "total_debit": "1200.0000",
                                     "total_credit": "1200.0000", "error_flagged_at": None,
                                     "lines": [{**line, "line_no": i + 1, "account_name": ""} for i, line in enumerate(body["voucher"]["lines"])]})
            if path == "/finance/periods/2026-12/close":
                return reply(route, {"net_profit": "1200.0000"})
            return reply(route, {})
        query = {key: values[0] for key, values in parse_qs(parsed.query, keep_blank_values=True).items()}
        gets.append((path, query))
        if path == "/finance/accounts":
            return reply(route, ACCOUNTS)
        if path == "/finance/projects":
            return reply(route, [{"id": 3, "name": "已停用项目", "code": "000003", "is_active": False}])
        if path == "/finance/parties":
            return reply(route, PARTIES)
        if path == "/finance/transfers":
            ids = {int(i) for i in query.get("ids", "").split(",") if i}
            templates = _templates(ids)
            if state.get("generated"):
                templates[1].update(measured=4 in ids, proposals=[], pending_total="0.0000",
                                    vouchers=[{"id": 50, "voucher_no": "记-2026-12-0009", "reviewed": False, "amount": "1200.0000"}])
            return reply(route, {"month": "2026-12", "posting_date": "2026-12-31", "period_status": "open", "templates": templates})
        if path == "/finance/periods/2026-12":
            return reply(route, _period(state["items"]))
        return reply(route, [])

    page.route("**/*", serve)
    page.goto(f"{ORIGIN}/modules/finance")
    page.evaluate("() => { document.querySelector('[data-transfer-month]').value = '2026-12';"
                  " document.querySelector('[data-period-month]').value = '2026-12'; }")
    return context, page, errors, posts, gets


def test_transfer_measure_ticked_cards_then_generate_editable_voucher(browser):  # noqa: F811
    context, page, errors, posts, gets = _open(browser, {"items": ITEMS})
    with context:
        page.locator("[data-book-groups]").get_by_text("期末处理", exact=True).click()
        page.click("#finance-tab-transfers")
        page.wait_for_selector(".finance-transfer-card")
        assert gets[-1][1]["ids"] == ""  # 打开页签只列模板，不测算
        assert page.locator(".finance-transfer-card").count() == 2  # 系统模板页签
        page.click("[data-transfer-measure]")
        assert "请勾选要测算的模版" in page.inner_text(".bf-toasts")
        page.check("[data-transfer-all]")
        page.click("[data-transfer-measure]")
        page.wait_for_selector("[data-template-id='4'] .finance-transfer-amounts")
        assert gets[-1][1]["ids"] == "1,4"
        profit = page.locator("[data-template-id='4']")
        assert "待生成凭证" in profit.inner_text() and "1,200.00" in profit.inner_text()
        assert page.locator("[data-template-id='1'] .primary-btn").is_disabled()  # 没有要转的金额
        profit.locator(".primary-btn").click()
        dialog = page.locator("[data-voucher-dialog]")
        dialog.wait_for(state="visible")
        assert page.locator("[data-voucher-dialog] input[name=posting_date]").is_disabled()
        dialog.locator(".finance-dialog-actions button", has_text="保存").click()
        page.wait_for_function("() => document.querySelector('[data-voucher-dialog]').textContent.includes('结转凭证已保存')")
        path, body = posts[-1]
        assert path == "/finance/transfers/generate" and body["template_id"] == 4 and body["basis"] == "basis-4"
        assert body["month"] == "2026-12" and body["voucher"]["posting_date"] == "2026-12-31"
        assert [(line["account_code"], line["debit"], line["credit"]) for line in body["voucher"]["lines"]] == [
            ("6001", "1200.1234", ""), ("4001", "", "1200.1234")]
        line = body["voucher"]["lines"][0]
        assert (line["site_code"], line["business_line"], line["project_id"]) == ("示例甲", "快运", 3)
        page.locator("[data-voucher-dialog] [data-dialog-close]").first.click()
        page.wait_for_selector("[data-template-id='4'] .finance-transfer-vouchers")
        assert "记-2026-12-0009（未审核）" in page.inner_text("[data-template-id='4']")
        page.click("[data-transfer-group='custom']")
        assert page.locator(".finance-transfer-card").count() == 1 and "Z01" in page.inner_text(".finance-transfer-card")
        assert page.is_visible("[data-transfer-new]")
        assert errors == []


def test_close_page_checks_in_groups_then_closes(browser):  # noqa: F811
    state = {"items": ITEMS}
    context, page, errors, posts, gets = _open(browser, state)
    with context:
        page.locator("[data-book-groups]").get_by_text("期末处理", exact=True).click()
        page.click("#finance-tab-periods")
        page.wait_for_function("() => document.querySelector('[data-period-groups]').textContent.includes('马上检查')")
        assert page.is_hidden("[data-period-decide]")
        page.click("[data-period-refresh]")
        page.wait_for_selector(".finance-close-group")
        assert page.locator(".finance-close-group").count() == 5
        transfer = page.locator("[data-group='transfer']")
        assert "共有 2 项类目，其中 1 项有风险（1 项必须先处理）" in transfer.inner_text()
        assert "共有 2 项类目，其中 1 项有风险" in page.inner_text("[data-group='other']")
        assert page.is_visible("[data-period-decide]") and page.locator("[data-period-close]").is_disabled()
        transfer.locator("button", has_text="去期末结转").click()
        assert page.get_attribute("#finance-tab-transfers", "aria-selected") == "true"
        state["items"] = [dict(item, ok=True) if item["blocking"] else item for item in ITEMS]
        page.locator("[data-book-groups]").get_by_text("期末处理", exact=True).click()
        page.click("#finance-tab-periods")
        page.click("[data-period-refresh]")
        page.wait_for_function("() => !document.querySelector('[data-period-close]').disabled")
        page.click("[data-period-close]")
        page.locator(".bf-confirm [data-bf-ok]").click()
        page.wait_for_function("() => document.querySelector('.bf-toasts')?.textContent.includes('已结账')")
        assert posts[-1][0] == "/finance/periods/2026-12/close"
        assert errors == []
