"""财务第⑥期辅助核算（2026-12-11）：辅助余额表（点对象进明细账）、多辅助余额表、多栏账、导出；凭证分录的项目与必填辅助项；
科目弹窗的必填网点/业务线/项目；设置里的项目档案。在 Chromium 中对合成接口数据运行。

全部数据虚构；只验证页面行为，余额、明细与必填规则由 tests/test_finance_aux_mysql.py 覆盖。
"""
import json
from urllib.parse import parse_qs, quote, urlparse
from unittest.mock import Mock

from shared.finance.exports import build_export
from shared.finance.xlsx import read_xlsx_rows

from console.tests.test_finance_close_browser import _render
from console.tests.test_finance_vouchers_browser import ACCOUNTS, CONSOLE_DIR, ORIGIN, PARTIES, _account, _shot, browser  # noqa: F401

AUX_ACCOUNTS = [*ACCOUNTS, {**_account("5602", "管理费用", "profit_loss", "debit", group=True), "requires_site": True},
                _account("560202", "房租", "profit_loss", "debit", parent="5602", account_type="expense"),
                _account("560203", "车辆", "profit_loss", "debit", parent="5602", account_type="expense")]
PROJECTS = [{"id": 3, "code": "000001", "name": "示例项目甲", "note": "", "is_active": True, "revision": 1, "used": True},
            {"id": 4, "code": "000002", "name": "示例项目乙", "note": "", "is_active": False, "revision": 2, "used": False}]
SIDES = dict.fromkeys(("opening_debit", "opening_credit", "period_debit", "period_credit", "ytd_debit", "ytd_credit",
                       "closing_debit", "closing_credit"), "0.0000")


def _row(key, label, code, name, debit):
    return {**SIDES, "key1": key, "label1": label, "account_code": code, "account_name": name, "period_debit": debit,
            "ytd_debit": debit, "closing_debit": debit}


BALANCE = {"categories": ["site"], "category_names": ["网点"], "start_month": "2026-12", "end_month": "2026-12", "account": None,
           "account_name": None, "include_closing": False,
           "rows": [_row("示例网点A", "示例网点A", "560202", "房租", "100.0000"), _row("示例网点A", "示例网点A", "560203", "车辆", "40.0000"),
                    _row(None, "未指定", "560202", "房租", "7.0000")],
           "subtotals": [{**SIDES, "key1": "示例网点A", "label1": "示例网点A", "period_debit": "140.0000", "closing_debit": "140.0000"},
                         {**SIDES, "key1": None, "label1": "未指定", "period_debit": "7.0000", "closing_debit": "7.0000"}],
           "totals": {**SIDES, "period_debit": "147.0000", "closing_debit": "147.0000"}}
MULTI = {**BALANCE, "categories": ["site", "business_line"], "category_names": ["网点", "业务线"],
         "rows": [{**_row("示例网点A", "示例网点A", "560202", "房租", "100.0000"), "key2": "快运", "label2": "快运"}],
         "subtotals": [], "totals": {**SIDES, "period_debit": "100.0000"}}
LEDGER = {"category": "site", "category_name": "网点", "key": "示例网点A", "label": "示例网点A", "start_month": "2026-12",
          "end_month": "2026-12", "account": "560202", "account_name": "房租", "include_closing": False,
          "opening": {"direction": "平", "balance": "0.0000"},
          "rows": [{"kind": "opening", "posting_date": "2026-12-01", "summary": "期初余额", "direction": "平", "balance": "0.0000"},
                   {"kind": "entry", "posting_date": "2026-12-05", "voucher_id": 11, "voucher_no": "记-2026-12-0001", "summary": "示例房租",
                    "debit": "100.0000", "credit": "0.0000", "direction": "借", "balance": "100.0000", "account_code": "560202",
                    "account_name": "房租"},
                   {"kind": "month_total", "posting_date": "2026-12-31", "summary": "本月合计", "debit": "100.0000", "credit": "0.0000",
                    "direction": "借", "balance": "100.0000"},
                   {"kind": "year_total", "posting_date": "2026-12-31", "summary": "本年累计", "debit": "100.0000", "credit": "0.0000",
                    "direction": "借", "balance": "100.0000"}]}
COLUMNS = {"account": {"code": "5602", "name": "管理费用", "normal_balance": "debit"}, "start_month": "2026-12", "end_month": "2026-12",
           "columns_mode": "children", "include_closing": False,
           "columns": [{"code": "560202", "name": "房租", "normal_balance": "debit"}, {"code": "560203", "name": "车辆", "normal_balance": "debit"}],
           "opening": {"direction": "平", "balance": "0.0000"},
           "rows": [LEDGER["rows"][0], {**LEDGER["rows"][1], "columns": {"560202": "100.0000"}},
                    {**LEDGER["rows"][2], "columns": {"560202": "100.0000"}}, {**LEDGER["rows"][3], "columns": {"560202": "100.0000"}}]}


def _ledger(query):
    if query.get("account") == "560202":
        return LEDGER
    vehicle = {**LEDGER["rows"][1], "account_code": "560203", "account_name": "车辆", "summary": "示例车辆",
               "debit": "40.0000", "balance": "140.0000", "voucher_id": 12, "voucher_no": "记-2026-12-0002"}
    return {**LEDGER, "rows": [*LEDGER["rows"][:2], vehicle,
                               *[{**r, "debit": "140.0000", "balance": "140.0000"} for r in LEDGER["rows"][2:]]]}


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
        query = {key: values[0] for key, values in parse_qs(parsed.query, keep_blank_values=True).items()}
        gets.append((path, query))
        if path.startswith("/finance/exports/"):
            ledger = Mock()
            ledger.aux_ledger.return_value = _ledger(query)
            ledger.aux_balance.return_value = MULTI if query.get("second") else BALANCE
            ledger.multi_column_ledger.return_value = COLUMNS
            name, content = build_export(ledger, path.split("/")[-1].removesuffix(".xlsx"), query)
            return route.fulfill(status=200, body=content, headers={"Content-Type": "application/octet-stream",
                                 "Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}"})
        if route.request.method == "POST":
            posts.append((path, json.loads(route.request.post_data or "{}")))
            return reply(route, {"id": 99, "revision": 1})
        data = {"/finance/accounts": AUX_ACCOUNTS, "/finance/parties": PARTIES, "/finance/projects": PROJECTS,
                "/finance/aux/balance": MULTI if query.get("second") else BALANCE, "/finance/aux/ledger": _ledger(query),
                "/finance/aux/multi-column": COLUMNS, "/finance/vouchers": [],
                "/finance/settings": {"start_month": "2026-10", "start_month_locked": True, "suspense_account": None,
                                      "transit_account": None, "current_profit_account": None, "retained_earnings_account": None,
                                      "revision": 1},
                "/finance/cash/settings": {"settings": {"date_window_days": 3, "require_counterparty": False}, "revision": 1},
                "/finance/cash/fund-accounts": {"accounts": [], "can_add_bank": True, "platform_accounts": []},
                "/finance/payroll/setup": {"settings": {"names": {}, "revision": 1}, "departments": [], "items": [], "social_items": []},
                }.get(path, [])
        return reply(route, data)

    page.route("**/*", serve)
    page.goto(f"{ORIGIN}/modules/finance")
    return context, page, errors, posts, gets


def test_balance_drills_into_ledger_and_exports(browser):  # noqa: F811
    context, page, errors, _posts, gets = _open(browser)
    with context:
        page.locator("[data-book-groups]").get_by_text("查账", exact=True).click()
        page.click("#finance-tab-aux")
        page.wait_for_selector("[data-aux-rows] tr")
        page.select_option("[data-aux-category]", "site")
        page.click("[data-aux-refresh]")
        page.wait_for_selector("[data-aux-rows] .finance-link:has-text('示例网点A')")
        text = page.inner_text("[data-aux-rows]")
        assert "560203 车辆" in text and "未指定" in text and "小计" in text
        assert "147.00" in page.inner_text("[data-aux-foot]")
        _shot(page, "finance-aux-balance")
        assert not page.is_visible("[data-aux-key]") and page.is_visible("[data-aux-category]")
        page.locator("[data-aux-rows] .finance-link", has_text="示例网点A").click()
        page.wait_for_selector("[data-aux-rows] td:has-text('示例房租')")
        assert page.get_attribute("[data-aux-view=ledger]", "aria-pressed") == "true"
        assert page.input_value("[data-aux-key]") == "示例网点A"
        path, query = next(item for item in reversed(gets) if item[0] == "/finance/aux/ledger")
        assert query["key"] == "示例网点A" and "account" not in query and query["category"] == "site"
        assert "140.00" in page.inner_text("[data-aux-rows]")
        assert "本年累计" in page.inner_text("[data-aux-rows]")
        _shot(page, "finance-aux-ledger")
        with page.expect_download() as downloading:
            page.click("[data-aux-export]")
        download = downloading.value
        assert download.suggested_filename.startswith("测试公司-辅助明细账-网点-示例网点A")
        assert read_xlsx_rows(download.path().read_bytes())[-1][-1] == "140.0000"
        page.wait_for_function("performance.getEntriesByType('resource').some(e => e.name.includes('/finance/exports/aux-ledger.xlsx'))")
        export = next(item for item in reversed(gets) if item[0] == "/finance/exports/aux-ledger.xlsx")
        assert export[1]["key"] == "示例网点A" and "account" not in export[1]
        page.click("[data-aux-view=balance]")
        page.select_option("[data-aux-account]", "5602")
        page.check("[data-aux-closing]")
        page.locator("[data-aux-rows] button", has_text="示例网点A").click()
        page.wait_for_selector("[data-aux-rows] td:has-text('示例车辆')")
        assert gets[-1][1]["account"] == "5602" and gets[-1][1]["include_closing"] == "1"
        page.click("[data-aux-view=balance]")
        page.locator("[data-aux-rows] button", has_text="560202").first.click()
        page.wait_for_selector("[data-aux-rows] td:has-text('示例房租')")
        assert gets[-1][1]["account"] == "560202" and "示例车辆" not in page.inner_text("[data-aux-rows]")
        page.click("[data-aux-view=balance]")
        page.locator("[data-aux-rows] tr", has_text="未指定").locator("button").click()
        page.wait_for_selector("[data-aux-rows] td:has-text('示例房租')")
        assert gets[-1][1]["unassigned"] == "1" and gets[-1][1]["account"] == "560202"
        assert errors == []


def test_multi_and_multi_column_views(browser):  # noqa: F811
    context, page, errors, _posts, gets = _open(browser)
    with context:
        page.locator("[data-book-groups]").get_by_text("查账", exact=True).click()
        page.click("#finance-tab-aux")
        page.wait_for_selector("[data-aux-rows] tr")
        page.click("[data-aux-view=multi]")
        page.wait_for_selector("[data-aux-head] th:has-text('业务线')")
        assert "快运" in page.inner_text("[data-aux-rows]")
        assert any(path == "/finance/aux/balance" and query.get("second") == "business_line" for path, query in gets)
        page.select_option("[data-aux-category]", "site")
        page.click("[data-aux-rows] button:has-text('快运')")
        page.wait_for_selector("[data-aux-rows] td:has-text('示例房租')")
        assert page.is_visible("[data-aux-clear-pair]")
        with page.expect_download():
            page.click("[data-aux-export]")
        for path in ("/finance/aux/ledger","/finance/exports/aux-ledger.xlsx"):
            params = next(q for url, q in reversed(gets) if url == path)
            assert params["account"] == "560202" and params["key"] == "示例网点A"
            assert params["second"] == "business_line" and params["second_key"] == "快运"
        page.click("[data-aux-view=columns]")
        assert "请选一个有下级科目的科目" in page.inner_text("[data-aux-rows]")
        options = page.eval_on_selector_all("[data-aux-account] option", "nodes => nodes.map(n => n.value)")
        assert "5602" in options and "560202" not in options  # 多栏账只列上级科目
        page.select_option("[data-aux-account]", "5602")
        page.check("[data-aux-closing]")
        page.click("[data-aux-refresh]")
        page.wait_for_selector("[data-aux-head] th:has-text('560203 车辆')")
        path, query = next(item for item in reversed(gets) if item[0] == "/finance/aux/multi-column")
        assert query["account"] == "5602" and query["columns"] == "children" and query["include_closing"] == "1"
        assert "100.00" in page.inner_text("[data-aux-rows]")
        _shot(page, "finance-aux-columns")
        assert errors == []


def test_voucher_requires_site_from_parent_and_offers_projects(browser):  # noqa: F811
    context, page, errors, posts, _gets = _open(browser)
    with context:
        page.set_viewport_size({"width": 320, "height": 844})
        page.locator("[data-book-groups]").get_by_text("做账", exact=True).click()
        page.click("#finance-tab-vouchers")
        page.click("[data-voucher-new]")
        dialog = page.locator("[data-voucher-dialog]")
        dialog.wait_for(state="visible")
        assert dialog.locator("h2").evaluate("e => e.clientHeight < 2 * parseFloat(getComputedStyle(e).fontSize)")
        assert dialog.evaluate("e => e.scrollWidth <= e.clientWidth")
        page.set_viewport_size({"width": 1440, "height": 900})
        page.keyboard.type("示例房租")
        page.keyboard.press("Enter")
        page.keyboard.type("560202")
        page.keyboard.press("Enter")
        # 科目要求的辅助项显示出来，回车依次经过往来单位、运单号、网点……
        assert page.evaluate("document.activeElement.name") == "party_id"
        dialog.locator(".finance-vline").first.locator("[name=debit]").fill("100")
        dialog.locator(".finance-vline").nth(1).locator("[name=summary]").focus()
        page.keyboard.press("Enter")
        page.keyboard.type("1001")
        page.keyboard.press("Enter")
        page.keyboard.press("Enter")
        page.keyboard.press("=")
        first = dialog.locator(".finance-vline").first
        site = first.locator("[name=site_code]")
        assert site.is_visible() and site.get_attribute("placeholder") == "网点（必填）"  # 5602 要求网点，下级 560202 跟着
        project = first.locator("[name=project_id]")
        assert project.locator("option").all_inner_texts() == ["项目", "000001 示例项目甲"]  # 停用的项目不列出
        page.keyboard.press("Control+s")
        page.wait_for_function("document.querySelector('[data-voucher-message]').textContent.includes('缺少网点')")
        assert "第 1 行" in page.inner_text("[data-voucher-message]") and not posts
        _shot(page, "finance-aux-voucher-required")
        site.fill("示例网点A")
        project.select_option("3")
        page.keyboard.press("Control+s")
        for _ in range(50):
            if posts:
                break
            page.wait_for_timeout(100)
        path, body = posts[-1]
        assert path == "/finance/vouchers"
        assert (body["lines"][0]["site_code"], body["lines"][0]["project_id"]) == ("示例网点A", 3)
        assert errors == []


def test_book_settings_toggle_restores_previous_panel_and_unsaved_selection(browser):  # noqa: F811
    context, page, errors, posts, _gets = _open(browser)
    with context:
        page.locator("[data-book-groups]").get_by_text("查账", exact=True).click()
        page.click("#finance-tab-aux")
        toggle = page.locator("[data-book-settings]")
        assert toggle.get_attribute("aria-expanded") == "false"
        toggle.click()
        assert toggle.inner_text() == "收起账套设置"
        assert toggle.get_attribute("aria-expanded") == "true"
        form = page.locator("[data-settings-form]")
        selection = form.locator("[name=current_profit_account]")
        selection.select_option("4001")
        for width in (1692, 1280, 720, 390, 320):
            page.set_viewport_size({"width": width, "height": 825})
            assert form.evaluate("""form => {
                const box = form.getBoundingClientRect();
                return [...form.querySelectorAll('select, .bdp-trigger')].every(el => {
                    const r = el.getBoundingClientRect();
                    return r.left >= box.left && r.right <= box.right && r.width <= 320;
                });
            }"""), width
        page.set_viewport_size({"width": 1280, "height": 825})
        toggle.click()
        assert not form.is_visible() and page.locator("[data-panel=aux]").is_visible()
        assert toggle.get_attribute("aria-expanded") == "false" and toggle.inner_text() == "账套设置"
        toggle.click()
        assert selection.input_value() == "4001"
        page.click("#finance-tab-accounts")
        toggle.click()
        assert page.locator("[data-panel=aux]").is_visible()
        assert not errors and not posts


def test_account_dialog_aux_flags_and_project_settings(browser):  # noqa: F811
    context, page, errors, posts, _gets = _open(browser)
    with context:
        page.click("[data-book-settings]")
        page.click("#finance-tab-accounts")
        page.wait_for_selector("[data-account-rows] tr td:has-text('需网点')")
        page.locator("[data-account-rows] tr", has_text="560203").get_by_role("button", name="编辑").click()
        dialog = page.locator("[data-account-dialog]")
        dialog.wait_for(state="visible")
        assert "上级科目已要求必填网点" in dialog.locator("[data-account-inherited]").inner_text()
        dialog.locator("[name=requires_project]").check()
        dialog.get_by_role("button", name="保存").click()
        page.wait_for_function("!document.querySelector('[data-account-dialog]').open")
        path, body = posts[-1]
        assert path == "/finance/accounts/560203" and body["requires_project"] is True and "requires_site" not in body

        page.click("#finance-tab-settings")
        page.wait_for_selector("[data-project-rows] td:has-text('示例项目乙')")
        assert "已停用" in page.inner_text("[data-project-rows]")
        page.click("[data-project-new]")
        project_dialog = page.locator("[data-project-dialog]")
        project_dialog.wait_for(state="visible")
        project_dialog.locator("[name=name]").fill("示例项目丙")
        _shot(page, "finance-aux-project-dialog")
        project_dialog.get_by_role("button", name="保存").click()
        page.wait_for_function("!document.querySelector('[data-project-dialog]').open")
        path, body = posts[-1]
        assert path == "/finance/projects" and body["name"] == "示例项目丙" and body["code"] == "" and "id" not in body
        # 记过账的项目没有“删除”。
        page.locator("[data-project-rows] tr", has_text="示例项目甲").get_by_role("button", name="编辑").click()
        assert project_dialog.get_by_role("button", name="删除").count() == 0
        assert errors == []


def test_write_invalidates_cached_object_list_and_visible_ledger(browser):  # noqa: F811
    context, page, errors, _posts, gets = _open(browser)
    with context:
        page.locator("[data-book-groups]").get_by_text("查账", exact=True).click()
        page.click("#finance-tab-aux")
        page.select_option("[data-aux-category]", "site")
        page.locator("[data-aux-rows] button", has_text="示例网点A").click()
        page.wait_for_selector("[data-aux-rows] td:has-text('示例车辆')")
        before = sum(path == "/finance/aux/balance" for path, _ in gets)
        page.locator("[data-book-groups]").get_by_text("做账", exact=True).click()
        page.click("#finance-tab-vouchers")
        page.route("**/finance/aux/ledger?*", lambda r: r.fulfill(json={"ok": True, "data": {
            **LEDGER, "rows": [{**LEDGER["rows"][1], "summary": "刚记入的费用", "debit": "500.0000"}]}}))
        page.evaluate("""async () => {
            const api = document.querySelector('[data-finance-ledger]').financeApi;
            await api.send('/finance/vouchers', {post:true});
        }""")
        page.locator("[data-book-groups]").get_by_text("查账", exact=True).click()
        page.click("#finance-tab-aux")
        page.wait_for_selector("[data-aux-rows] td:has-text('刚记入的费用')")
        assert "500.00" in page.inner_text("[data-aux-rows]")
        assert sum(path == "/finance/aux/balance" for path, _ in gets) == before + 1
        assert page.input_value("[data-aux-key]") == "示例网点A"
        assert not errors


def test_slow_balance_cannot_replace_new_view_and_failures_retry(browser):  # noqa: F811
    context, page, errors, _posts, _gets = _open(browser)
    with context:
        page.locator("[data-book-groups]").get_by_text("查账", exact=True).click()
        page.click("#finance-tab-aux")
        page.wait_for_selector("[data-aux-foot] td")
        pending = []
        page.route("**/finance/aux/balance?*", lambda route: pending.append(route), times=1)
        with page.expect_request("**/finance/aux/balance?*"):
            page.click("[data-aux-refresh]")
        page.click("[data-aux-view=multi]")
        page.wait_for_selector("[data-aux-rows] td:has-text('快运')")
        assert pending
        with page.expect_event("requestfinished", predicate=lambda req: req.url == pending[0].request.url):
            pending[0].fulfill(json={"ok": True, "data": BALANCE})
        page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
        assert "快运" in page.inner_text("[data-aux-rows]")
        page.route("**/finance/aux/balance?*", lambda r: r.fulfill(status=403, json={"ok": False, "message": "没有权限"}), times=1)
        page.click("[data-aux-refresh]")
        page.wait_for_selector("[data-aux-rows] td:has-text('没有权限')")
        assert not page.inner_text("[data-aux-foot]") and page.is_disabled("[data-aux-export]")
        page.locator("[data-book-groups]").get_by_text("做账", exact=True).click()
        page.click("#finance-tab-vouchers")
        page.locator("[data-book-groups]").get_by_text("查账", exact=True).click()
        page.click("#finance-tab-aux")
        page.wait_for_selector("[data-aux-rows] td:has-text('快运')")
        assert not errors
