"""融辉/韵达对账单 (frontend-spec ㉓a/㉓b/㉓c) rendered in Chromium against synthetic Agent replies.

Checks the reshaping rules of rules 16: constant columns move to the account bar, 一级/二级 share one cell,
a single record becomes KPIs + fields, totals come from the rows or the platform footer, and the 31-day
platform limit is enforced in the date controls before any query.
"""
import csv
import json
import os
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

from console.tests import test_handbook_console as handbook_console

CONSOLE_DIR = Path(__file__).resolve().parents[1]
ORIGIN = "https://console.test"
SHOTS = os.environ.get("HANDBOOK_SCREENSHOT_DIR")

RH_SUMMARY = {
    "platform": "ronghui", "action": "summary", "fetched_at": "2026-11-19 10:00:00", "site_code": "10001", "site_name": "示例网点",
    "columns": [{"field": "CENTER_NAME", "title": "财务中心"}, {"field": "SITE_NAME", "title": "网点名称"},
                {"field": "BALANCE_TYPE", "title": "结算类型"}, {"field": "BALANCE_CUR_MONEY", "title": "结算金额"}],
    "rows": [{"CENTER_NAME": "示例中心", "SITE_NAME": "示例网点", "CENTER_NAME_CODE": "C1", "SITE_NAME_CODE": "10001", "BALANCE_TYPE": "收甲费", "BALANCE_CUR_MONEY": "-1080"},
             {"CENTER_NAME": "示例中心", "SITE_NAME": "示例网点", "CENTER_NAME_CODE": "C1", "SITE_NAME_CODE": "10001", "BALANCE_TYPE": "收乙费", "BALANCE_CUR_MONEY": "3909.22"},
             {"CENTER_NAME": "示例中心", "SITE_NAME": "示例网点", "CENTER_NAME_CODE": "C1", "SITE_NAME_CODE": "10001", "BALANCE_TYPE": "收甲费", "BALANCE_CUR_MONEY": "-0.5"}],
    "groups": [{"center_code": "C1", "site_code": "10001", "balance_type": "收甲费", "count": 12, "latest_date": "2026-11-19", "latest_note": ""},
               {"center_code": "C1", "site_code": "10001", "balance_type": "收乙费", "count": 8, "latest_date": "2026-11-18", "latest_note": ""}],
    "total": 3, "page": 1, "page_size": 3, "footer": {},
}
RH_BALANCE = {
    "platform": "ronghui", "action": "balance", "fetched_at": "2026-11-19 10:00:00", "site_code": "10001", "site_name": "示例网点",
    "columns": [{"field": "ACCOUNT", "title": "账户编号"}, {"field": "CUR_MONEY", "title": "目前结算余额"},
                {"field": "REAL_MONEY", "title": "真实结算余额"}, {"field": "WARN_MONEY", "title": "警戒结算金额"},
                {"field": "DEPOSIT", "title": "保证金/押金/加盟费"}, {"field": "FLAG", "title": "启用标识"}],
    "rows": [{"ACCOUNT": "A001", "CUR_MONEY": "14578.24", "REAL_MONEY": "14578.24", "WARN_MONEY": "1000", "DEPOSIT": "30000", "FLAG": "启用"}],
    "total": 1, "page": 1, "page_size": 1, "footer": {},
}
YD_DETAIL = {
    "platform": "yunda", "action": "detail", "fetched_at": "2026-11-19 10:00:00", "user_id": "900001",
    "columns": [{"field": "trade_time", "title": "交易时间"}, {"field": "begin", "title": "期初余额"}, {"field": "income", "title": "金额/收入"},
                {"field": "expense", "title": "金额/支出"}, {"field": "end", "title": "期末余额"}, {"field": "lv1", "title": "一级费用项目"},
                {"field": "lv2", "title": "二级费用项目"}, {"field": "dept", "title": "收费部门"}, {"field": "bank", "title": "开户行"},
                {"field": "holder", "title": "开户户名"}, {"field": "account", "title": "账户"}],
    "rows": [{"trade_time": "2026-11-19 11:00:22", "begin": "100", "income": "40", "expense": "", "end": "140", "lv1": "运费", "lv2": "", "dept": "示例部门", "bank": "示例银行", "holder": "示例户名", "account": "10000001"},
             {"trade_time": "2026-11-19 11:05:00", "begin": "140", "income": "", "expense": "12.5", "end": "127.5", "lv1": "服务费", "lv2": "派费", "dept": "示例部门二", "bank": "示例银行", "holder": "示例户名", "account": "10000002"}],
    "total": 2891, "page": 1, "page_size": 200, "footer": ["收入：", "34543.30", "支出：", "27505.27", "收支差：", "7038.03"],
}


@pytest.fixture(scope="module")
def browser():
    playwright_api = pytest.importorskip("playwright.sync_api")
    with playwright_api.sync_playwright() as runtime:
        if not Path(runtime.chromium.executable_path).is_file():
            pytest.skip("Chromium is required for bill page regressions")
        with runtime.chromium.launch() as instance:
            yield instance


def _render(platform):
    from console import app_support
    app, _ = handbook_console._ConsoleCase()._app(lambda *a: None)
    token = app_support._CURRENT_ADMIN_USER.set({"id": 1, "role": "super_admin", "is_legacy_basic_auth": False})
    try:
        app._render_platform_bills(handbook_console._handler({}), platform)
    finally:
        app_support._CURRENT_ADMIN_USER.reset(token)
    return app.sent_html


def _open(browser, platform, replies, held=None):
    html = _render(platform)
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    page.set_default_timeout(5000)
    errors, queries = [], []
    page.on("pageerror", lambda error: errors.append(str(error)))

    def serve(route):
        parsed = urlparse(route.request.url)
        if parsed.netloc != "console.test":
            return route.abort()
        if parsed.path == f"/modules/finance/{platform}-bills":
            return route.fulfill(content_type="text/html", body=html)
        if parsed.path.startswith("/static/"):
            file = CONSOLE_DIR / parsed.path.lstrip("/")
            return route.fulfill(path=str(file)) if file.is_file() else route.fulfill(status=404, body="")
        if parsed.path == f"/finance/platform-bills/{platform}":
            query = {key: values[0] for key, values in parse_qs(parsed.query).items()}
            queries.append(query)
            if held is not None and len(queries) == 1:
                held.append((route, query))  # 首次查询先挂起，模拟平台慢返回
                return None
            data = replies.get(query["action"])
            if data is None:
                return route.fulfill(status=502, content_type="application/json", body=json.dumps({"ok": False, "message": "示例平台失败原因"}, ensure_ascii=False))
            data = {"account_id": query["account_id"], **data, "page": int(query.get("page", 1))}
            return route.fulfill(content_type="application/json", body=json.dumps({"ok": True, "data": data}, ensure_ascii=False))
        return route.fulfill(status=404, body="")

    page.route("**/*", serve)
    page.goto(f"{ORIGIN}/modules/finance/{platform}-bills")
    return context, page, errors, queries


def _shot(page, name):
    if SHOTS:
        page.screenshot(path=str(Path(SHOTS) / f"{name}.png"), full_page=True)


def test_ronghui_summary_groups_types_and_drills_down(browser):
    detail = {**RH_SUMMARY, "action": "summary_detail", "columns": [{"field": "BILL_CODE", "title": "运单编号"}], "rows": [{"BILL_CODE": "R1"}], "total": 1, "groups": None}
    context, page, errors, queries = _open(browser, "ronghui", {"summary": RH_SUMMARY, "balance": RH_BALANCE, "summary_detail": detail})
    with context:
        page.wait_for_selector(".pb-table--summary")
        body = page.inner_text(".pb-result")
        assert "财务中心" not in page.inner_text(".pb-table") and "示例中心" in page.inner_text("[data-bill-context]")  # constant columns
        assert "-1,080.50" in body and "3,909.22" in body and "2,828.72" in body  # per-type sums and net
        assert "20 笔" in page.inner_text("[data-bill-strip]") and "+3,909.22" in page.inner_text("[data-bill-strip]")
        assert "2026-11-19" in body and "查看明细 ›" in body and "100.0%" in body
        shares = page.locator(".pb-table--summary tbody .pb-share small").all_text_contents()
        assert shares == ["21.7%", "78.3%"]
        with page.expect_download() as download:
            page.click("[data-bill-export]")
        with download.value.path().open(encoding="utf-8-sig", newline="") as exported:
            assert [row["占比"] for row in csv.DictReader(exported)] == shares
        footer = page.inner_text("[data-bill-pager]")
        assert "个结算类型" in footer and "已全部显示" in footer  # few types: no paging (㉓a)
        # 财务数字与表头右对齐，文字左对齐。保留列边界，末列不画。
        amount = page.locator(".pb-table--summary tbody tr:first-child td.num").first
        assert amount.evaluate("el => getComputedStyle(el).textAlign") == "right"
        assert page.locator(".pb-table--summary th.num").first.evaluate("el => getComputedStyle(el).textAlign") == "right"
        assert amount.evaluate("el => getComputedStyle(el).borderRightWidth") == "1px"
        assert page.locator(".pb-table--summary tbody tr:first-child td").last.evaluate("el => getComputedStyle(el).borderRightWidth") == "0px"
        _shot(page, "23a-ronghui-summary")
        page.click(".pb-table--summary tbody tr:first-child")
        page.wait_for_selector(".pb-trail:not([hidden])")
        assert queries[-1]["action"] == "summary_detail" and queries[-1]["balance_type"] == "收甲费"
        page.click("[data-bill-trail] button")
        page.wait_for_selector(".pb-table--summary")
        assert page.locator("tr[data-group='0'] button").evaluate("el => el === document.activeElement")
        page.click("[data-bill-view='balance']")
        page.wait_for_selector(".pb-kpis")
        assert page.locator(".pb-kpi").count() == 4 and page.locator(".pb-kpi[data-tone='warn']").count() == 1
        assert "14,578.24" in page.inner_text(".pb-kpis") and "启用标识" in page.inner_text(".pb-fields")
        assert page.locator("[data-bill-pager]").is_hidden()  # no fake paging for one record
        _shot(page, "23b-ronghui-balance")
        assert errors == []


def test_zero_settlements_have_amounts_but_no_share(browser):
    rows = [{**row, "BALANCE_CUR_MONEY": "0"} for row in RH_SUMMARY["rows"]]
    context, page, errors, _ = _open(browser, "ronghui", {"summary": {**RH_SUMMARY, "rows": rows}})
    with context:
        page.wait_for_selector(".pb-table--summary")
        assert page.locator(".pb-table--summary tr[data-group] td:nth-child(4)").all_text_contents() == ["—", "—"]
        with page.expect_download() as download:
            page.click("[data-bill-export]")
        with download.value.path().open(encoding="utf-8-sig", newline="") as exported:
            exported_rows = list(csv.DictReader(exported))
            assert [row["占比"] for row in exported_rows] == ["", ""]
            assert [row["结算金额"] for row in exported_rows] == ["0.00", "0.00"]
        assert errors == []


@pytest.mark.parametrize(("patch", "kind", "reason"), [
    ({"rows": [], "total": 0, "groups": []}, "empty", "没有结算记录"),
    ({"rows": []}, "error", "总条数不一致"),
    ({"account_id": "another-account"}, "error", "查询范围异常"),
    ({"rows": [{"BALANCE_TYPE": "示例费用"}], "total": 1}, "error", "结算金额缺失"),
    ({"rows": [{"BALANCE_CUR_MONEY": "2.38"}], "total": 1}, "error", "结算类型缺失"),
    ({"columns": [{"field": "A", "title": "金额甲"}, {"field": "B", "title": "金额乙"}]}, "error", "无法确定结算金额列"),
])
def test_incomplete_settlement_table_never_offers_zero_totals_or_an_export(browser, patch, kind, reason):
    context, page, errors, _ = _open(browser, "ronghui", {"summary": {**RH_SUMMARY, **patch}})
    with context:
        page.wait_for_selector(f".pb-empty[data-kind='{kind}']")
        assert reason in page.inner_text(".pb-empty")
        assert page.locator("[data-bill-strip]").is_hidden()
        assert page.locator("[data-bill-export]").is_disabled()
        assert errors == []


@pytest.mark.parametrize("width", [1440, 390, 320])
def test_multi_site_group_requires_explicit_drill_target_and_unknown_counts_stay_blank(browser, width):
    summary = {**RH_SUMMARY, "rows": [
        *RH_SUMMARY["rows"][:2],
        {**RH_SUMMARY["rows"][2], "CENTER_NAME_CODE": "C2", "SITE_NAME_CODE": "10002"},
    ], "groups": [*RH_SUMMARY["groups"], RH_SUMMARY["groups"][0]]}
    detail = {**RH_SUMMARY, "action": "summary_detail", "columns": [{"field": "BILL_CODE", "title": "运单编号"}],
              "rows": [{"BILL_CODE": "R2"}], "total": 1, "groups": None}
    context, page, errors, queries = _open(browser, "ronghui", {"summary": summary, "summary_detail": detail})
    with context:
        page.set_viewport_size({"width": width, "height": 810})
        page.wait_for_selector(".pb-table--summary")
        row = page.locator("tr[data-group='0']")
        assert row.locator("td:nth-child(2)").inner_text() == "—"
        assert row.locator("td:nth-child(3)").inner_text() == "-1,080.50"
        assert row.locator("td:nth-child(5)").inner_text() == "—"
        assert "—" in page.inner_text("[data-bill-strip]")
        trigger = row.get_by_role("button", name="选择网点")
        trigger.click()
        assert page.locator(".pb-summary-targets button").count() == 2
        assert trigger.get_attribute("aria-expanded") == "true"
        page.keyboard.press("Escape")
        assert trigger.get_attribute("aria-expanded") == "false"
        assert trigger.evaluate("el => el === document.activeElement")
        page.keyboard.press("Enter")
        assert page.locator(".pb-summary-targets button").count() == 2
        trigger.click()
        assert page.locator(".pb-summary-targets").count() == 0
        trigger.click()
        assert len(queries) == 1
        assert page.locator(".pb-summary-targets button").first.evaluate("e => document.activeElement === e")
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        assert page.locator(".pb-summary-targets button").evaluate_all(
            "nodes => nodes.every(b => b.getBoundingClientRect().left >= 0 && b.getBoundingClientRect().right <= innerWidth)")
        if SHOTS:
            page.screenshot(path=str(Path(SHOTS) / f"ronghui-sites-{width}.png"), animations="disabled")
        page.keyboard.press("Tab")
        assert page.get_by_role("button", name="中心 C2 · 网点 10002").evaluate("e => document.activeElement === e")
        page.keyboard.press("Enter")
        page.wait_for_selector(".pb-trail:not([hidden])")
        assert len(queries) == 2 and queries[-1]["center_code"] == "C2"
        assert queries[-1]["site_code"] == "10002" and queries[-1]["balance_type"] == "收甲费"
        assert "网点 10002" in page.inner_text(".pb-trail")
        if width < 768:
            for selector in ("[data-bill-query]", "[data-bill-export]", ".pb-trail .pb-link"):
                rect = page.locator(selector).bounding_box()
                assert min(rect["width"], rect["height"]) >= 44
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert errors == []


def test_date_limit_is_enforced_before_querying(browser):
    context, page, errors, queries = _open(browser, "ronghui", {"summary": RH_SUMMARY})
    with context:
        page.wait_for_selector(".pb-table--summary")
        count = len(queries)
        page.fill("[data-bill-start]", "2026-09-01")
        page.fill("[data-bill-end]", "2026-11-19")
        page.dispatch_event("[data-bill-end]", "change")
        assert "最多查询 31 天" in page.inner_text("[data-bill-date-error]")
        assert page.locator("[data-bill-query]").is_disabled() and len(queries) == count
        page.click("[data-bill-dates] .bdp-trigger")
        page.click(".bdp-popover:not([hidden]) [data-bdp-preset='last7']")
        assert page.locator("[data-bill-date-error]").is_hidden() and page.locator("[data-bill-query]").is_enabled()
        assert errors == []


def test_yunda_detail_moves_constants_and_pairs_fee_items(browser):
    context, page, errors, queries = _open(browser, "yunda", {"summary": None, "detail": YD_DETAIL})
    with context:
        page.wait_for_selector(".pb-empty[data-kind='error']")
        assert "示例平台失败原因" in page.inner_text(".pb-result") and page.locator("[data-bill-retry]").is_visible()
        page.click("[data-bill-view='detail']")
        page.wait_for_selector(".pb-table:not([aria-busy])")
        headers = page.locator(".pb-table thead th").all_inner_texts()
        assert headers == ["交易时间", "期初余额", "金额/收入", "金额/支出", "期末余额", "费用项目", "收费部门", "账户"]
        # account numbers are digits but not money: as written, aligned like text
        account = page.locator(".pb-table tbody tr:first-child td").last
        assert account.inner_text() == "10000001" and "num" not in (account.get_attribute("class") or "")
        assert "num" not in (page.locator(".pb-table thead th").last.get_attribute("class") or "")
        assert "示例银行" in page.inner_text("[data-bill-context]") and "示例户名" in page.inner_text("[data-bill-context]")
        assert "服务费\n派费" in page.inner_text(".pb-table tbody tr:nth-child(2)")
        strip = page.inner_text("[data-bill-strip]")
        assert "34,543.30" in strip and "收支差 = 收入 − 支出" in strip and "2,891 条" in strip
        assert page.locator(".pb-table tfoot").count() == 0  # balance snapshots are not summed
        footer = page.inner_text("[data-bill-pager]")
        assert "已加载 2 / 共 2,891 条" in footer and "向下滚动加载更多" in footer  # rules 7.7: no page numbers
        assert page.locator("[data-bill-page]").count() == 0
        _shot(page, "23c-yunda-detail")
        # scrolling to the bottom appends the next batch instead of replacing the rows
        page.locator(".pb-table-wrap").dispatch_event("scroll")
        page.wait_for_function("document.querySelectorAll('.pb-table tbody tr').length === 4")
        assert queries[-1]["page"] == "2" and queries[-1]["page_size"] == "200"
        assert "已加载 4 / 共 2,891 条" in page.inner_text("[data-bill-pager]")
        assert errors == []


def test_changing_site_while_loading_drops_the_stale_reply(browser):
    # 2026-11-21：首次查询未返回时切换网点，旧响应回来后读 current.action 报 null 错误。
    held = []
    context, page, errors, queries = _open(browser, "ronghui", {"summary": RH_SUMMARY}, held=held)
    with context:
        page.wait_for_function("document.querySelector('.pb-skel') !== null")
        assert len(held) == 1
        page.dispatch_event("[data-bill-account]", "change")
        page.wait_for_selector(".pb-table--summary")
        assert len(queries) == 2
        stale, _ = held[0]
        stale.fulfill(content_type="application/json", body=json.dumps({"ok": True, "data": {**RH_SUMMARY, "groups": [], "rows": []}}, ensure_ascii=False))
        page.wait_for_timeout(300)
        assert page.locator(".pb-table--summary").count() == 1 and "3,909.22" in page.inner_text(".pb-result")
        assert page.locator("[data-bill-query]").is_enabled()
        assert errors == []


@pytest.mark.parametrize("platform,width", [("ronghui", 1440), ("yunda", 320)])
def test_charges_require_eligible_book_unique_fields_and_current_result(browser, platform, width):
    books = [{"id": 4, "name": "仅读", "role_code": "reader", "can_assign": 1},
             {"id": 5, "name": "已归档", "role_code": "admin", "archived": True},
             {"id": 6, "name": "甲公司", "role_code": "admin"},
             {"id": 7, "name": "乙公司", "role_code": "accountant", "can_assign": 1}]
    detail = {**YD_DETAIL, "platform": platform, "total": 5, "footer": [],
              "columns": [{"field": key, "title": title} for key, title in
                          [("code", "运单号"), ("id", "流水号"), ("fee", "费用名称"), ("value", "发生金额"),
                           ("date", "发生时间"), ("other", "发生金额")]],
              "rows": [{"code": "W001", "id": "T01", "fee": "运费", "value": "-9.12", "date": "2026-12-14"},
                       {"code": "W002", "id": "T02", "fee": "运费", "value": "1.01", "date": "2026-12-15"}]}
    context, page, errors, _ = _open(browser, platform, {"summary": None, "detail": detail})
    with context:
        page.set_viewport_size({"width": width, "height": 780})
        posts = []

        def commit(route):
            posts.append((route.request.headers["x-finance-book"], route.request.post_data_json))
            return route.fulfill(json={"ok": True, "data": {"rows": [{"id": 1}, {"id": 2}], "duplicates": 1}})

        page.route("**/finance/books", lambda route: route.fulfill(json={"ok": True, "data": books}))
        page.route("**/finance/business/charges", commit)
        page.wait_for_selector(".pb-empty[data-kind=error]")
        page.click("[data-bill-view=detail]")
        page.click("[data-bill-save]")
        page.wait_for_selector("[data-bill-map=book] option[value='7']", state="attached")
        assert page.locator("[data-bill-map=book] option").all_text_contents() == ["请选择归集账套", "甲公司", "乙公司"]
        assert not page.input_value("[data-bill-map=book]") and not page.input_value("[data-bill-map=amount]")
        assert page.is_disabled("[data-bill-commit]") and "2 / 5" in page.inner_text(".pb-collect")
        page.select_option("[data-bill-map=book]", "7")
        page.select_option("[data-bill-map=amount]", "code")
        assert page.is_disabled("[data-bill-commit]") and "同一列" in page.inner_text(".pb-collect")
        page.select_option("[data-bill-map=amount]", "value")
        assert "乙公司" in page.inner_text(".pb-collect [role=status]") and "-8.11" in page.inner_text(".pb-collect [role=status]")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert page.locator(".pb-collect").evaluate("el => el.scrollWidth <= el.clientWidth")
        assert not posts
        page.click("[data-bill-commit]")
        page.wait_for_selector(".pb-collect a")
        assert "重复 1 条" in page.inner_text(".pb-collect")
        assert "book_id=7" in page.get_attribute(".pb-collect a", "href")
        assert len(posts) == 1 and posts[0][0] == "7"
        assert [row["amount"] for row in posts[0][1]["rows"]] == ["-9.12", "1.01"]
        assert posts[0][1]["rows"][0]["provider"] == platform
        page.keyboard.press("Escape")
        page.locator("[data-bill-start]").evaluate("el => {el.value = '2020-01-01';el.dispatchEvent(new Event('change'));}")
        assert page.is_hidden("[data-bill-save]") and page.is_disabled("[data-bill-export]")
        assert page.is_hidden(".pb-table") and not errors


def yunda_split_detail(code, day, amounts):
    """Synthetic trade template with the same split money headings as YD_DETAIL."""
    columns = [("code", "运单号"), ("id", "流水号"), ("fee", "费用名称"), ("date", "交易时间"),
               ("income", "金额/收入"), ("expense", "金额/支出")]
    return {**YD_DETAIL, "columns": [{"field": k, "title": v} for k, v in columns],
            "total": len(amounts), "footer": [],
            "rows": [{"code": code, "id": f"TRADE-{i}", "fee": "测试运费", "date": day,
                      "income": income, "expense": expense} for i, (income, expense) in enumerate(amounts)]}


@pytest.mark.parametrize("income,expense,issue", [
    ("", "", "缺失"), ("1", "2", "同时有收入和支出"), (None, "-105", "带负号"), ("0.00001", "", "金额无效"),
])
def test_yunda_split_does_not_guess_ambiguous_amounts(browser, income, expense, issue):
    detail = yunda_split_detail("EXAMPLE", "2026-01-31", [(income, expense), ("0", "1")])
    context, page, errors, _ = _open(browser, "yunda", {"summary": None, "detail": detail})
    with context:
        page.route("**/finance/books", lambda route: route.fulfill(json={
            "ok": True, "data": [{"id": 1, "name": "测试账套", "role_code": "admin"}],
        }))
        page.wait_for_selector(".pb-empty[data-kind=error]")
        page.click("[data-bill-view=detail]")
        page.click("[data-bill-save]")
        page.locator(".pb-collect [role=status]").filter(has_text=issue).wait_for()
        assert page.is_disabled("[data-bill-commit]") and not errors


def test_xinxiang_yunda_return_uses_original_book_and_accepts_late_fee_dates(browser):
    detail = yunda_split_detail("EXAMPLE", "2026-02-01", [("", "105.1472"), ("1.1472", "0"), ("0", "0")])
    context, page, errors, queries = _open(browser, "yunda", {"summary": None, "detail": detail})
    with context:
        books = [{"id": 4, "name": "只读账套", "role_code": "reader"},
                 {"id": 6, "name": "甲公司", "role_code": "admin"},
                 {"id": 7, "name": "乙公司", "role_code": "accountant", "can_assign": 1}]
        page.route("**/finance/books", lambda r: r.fulfill(json={"ok": True, "data": books}))
        posts = []

        def collect(route):
            posts.append((route.request.headers["x-finance-book"], route.request.post_data_json["rows"]))
            route.fulfill(json={"ok": True, "data": {"rows": [{"id": i} for i in range(1, 4)], "duplicates": 0}})

        page.route("**/finance/business/charges", collect)
        page.wait_for_selector(".pb-empty[data-kind=error]")
        page.set_viewport_size({"width": 320, "height": 720})
        url = page.url + "?xinxiang_id=25&start=2026-01-31&end=2026-01-31&account_id=yunda_default&book_id="
        page.goto(url + "4")
        page.click("[data-bill-save]")
        page.locator(".pb-collect [role=status]").filter(has_text="没有原新湘").wait_for()
        assert page.is_disabled("[data-bill-commit]") and not posts
        page.goto(url + "7")
        page.wait_for_selector("[data-bill-save]")
        assert queries[-1]["start"] == queries[-1]["end"] == "2026-01-31" and queries[-1]["action"] == "detail"
        for field in ("end", "start"):
            page.locator(f"[data-bill-{field}]").evaluate(
                "el => {el.value = '2026-02-01'; el.dispatchEvent(new Event('change'));}")
        page.click("[data-bill-query]")
        page.click("[data-bill-save]")
        status = page.locator(".pb-collect [role=status]")
        status.filter(has_text="-104.00").wait_for()
        assert page.input_value("[data-bill-map=book]") == "7"
        assert page.locator("[data-bill-map=amount] option:checked").inner_text() == "收入 − 支出"
        assert page.locator(".pb-collect").evaluate("e => e.scrollWidth <= e.clientWidth")
        page.select_option("[data-bill-map=book]", "6")
        assert page.is_disabled("[data-bill-commit]") and "原新湘结账单的账套" in status.inner_text()
        page.select_option("[data-bill-map=book]", "7")
        page.click("[data-bill-commit]")
        link = page.get_by_role("link", name="返回新湘结账单")
        link.wait_for()
        assert link.bounding_box()["height"] >= 44
        assert link.evaluate("e => e === document.activeElement")
        destination = urlparse(link.get_attribute("href"))
        assert destination.path == "/modules/finance" and destination.fragment == "imports"
        assert parse_qs(destination.query) == {"book_id": ["7"], "period": ["2026-01"], "xinxiang_id": ["25"]}
        assert len(posts) == 1 and posts[0][0] == "7"
        assert [r["amount"] for r in posts[0][1]] == ["-105.1472", "1.1472", "0.00"]
        assert queries[-1]["start"] == queries[-1]["end"] == "2026-02-01" and not errors


def test_best_prepayment_live_views_do_not_write_or_mix_with_import(browser):
    table = {
        "platform": "best", "action": "summary", "transaction_count": 5, "fetched_at": "2026-12-30 18:00:00",
        "columns": [{"field": k, "title": n} for k, n in (
            ("priceType", "费用类型"), ("income", "收入"), ("expend", "支出"), ("net", "收支差"))],
        "total": 2, "rows": [
            {"priceType": "甲", "income": "0.30", "expend": "0.20", "net": "0.10"},
            {"priceType": "乙", "income": "1.40", "expend": "0.10", "net": "1.30"},
        ], "footer": {},
    }
    balance = {**table, "action": "balance", "columns": [{"field": "money", "title": "可用余额"}],
               "total": 1, "centers": [{"center": "中心甲", "count": 0}, {"center": "中心乙", "count": 1}],
               "rows": [{"money": "12.96"}]}
    context, page, errors, queries = _open(browser, "best", {
        "summary": table, "detail": {**table, "action": "detail"}, "balance": balance,
    })
    with context:
        page.wait_for_selector(".pb-table:not([aria-busy])")
        assert "1.70" in page.inner_text("[data-bill-strip]") and "1.40" in page.inner_text("[data-bill-strip]")
        assert queries[0]["account_id"] == "best_default" and "filters" not in queries[0]
        assert page.locator("[data-bill-save]").is_hidden()
        page.click("[data-bill-view=balance]")
        page.wait_for_function("document.querySelector('[data-bill-context]').innerText.includes('中心甲')")
        assert "无数据" in page.inner_text("[data-bill-context]") and "12.96" in page.inner_text(".pb-result")
        assert "start" not in queries[-1]
        page.click("[data-bill-view=detail]")
        page.wait_for_selector(".pb-table:not([aria-busy])")
        assert page.locator("[data-bill-save]").is_hidden()
        assert queries[-1]["action"] == "detail"
        assert page.locator("[data-bill-export]").is_enabled()
        assert not errors
