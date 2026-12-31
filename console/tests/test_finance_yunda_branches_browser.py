"""The live finance page in Chromium. Synthetic signed responses only."""

import json
from urllib.parse import parse_qs, urlparse

import pytest

from console.tests.test_finance_platform_bills_browser import (  # noqa: F401
    ORIGIN, _open, _shot, browser,
)
from shared.finance.yunda_statement import branch_workbook, statement
from shared.finance.yunda_reconcile import reconcile
from tests.test_yunda_branches import PERIOD, cash, detail, documents, example, primary

BASE = "/finance/yunda-branches"


def _page(browser, role="admin", snapshot=None):
    context, page, errors, queries = _open(browser, "yunda", {"summary": None})
    page.wait_for_selector("[data-bill-retry]")
    state = {"reviews": [], "pulls": [], "books": [], "fail":False, "empty":False}
    doc = statement(snapshot or example())

    def serve(route):
        req = route.request
        path = urlparse(req.url).path
        args = parse_qs(urlparse(req.url).query)
        if path == "/finance/books":
            return route.fulfill(json={"ok":True,"data":[{"id":123,"role_code":role,"name":"分部测试账套"}]})
        state["books"].append(req.headers.get("x-finance-book"))
        if state["fail"]:
            return route.fulfill(status=502,json={"ok":False,"message":"原站读取失败，未生成账单。"})
        if path == BASE:
            if state["empty"]:
                return route.fulfill(json={"ok":True, "data":None})
            return route.fulfill(json={"ok":True,"data":dict(doc,month=args["month"][0],created_at="2026-03-11 16:30:00")})
        if path.endswith("/export"):
            filename,content=branch_workbook(doc,args["branch"][0])
            return route.fulfill(body=content,content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        if path.endswith("/progress"):
            return route.fulfill(json={"ok":True,"data":{"status":"ready"}})
        body = json.loads(req.post_data)
        assert body["request_id"] == req.headers["x-browser-request-uuid"]
        state["reviews" if path.endswith("/review") else "pulls"].append(body)
        return route.fulfill(json={"ok":True,"data":{"job":"example"}})
    page.route("**/finance/books",serve)
    page.route("**/finance/yunda-branches**",serve)
    page.get_by_role("tab",name="分部对账").click()
    page.wait_for_selector("table[aria-label=分部汇总]")
    return context,page,errors,state


@pytest.mark.parametrize("width,height",[(1440,900),(390,844),(320,680),(667,375),(720,450)])
def test_branch_reconciliation_table_drilldown_export_and_failure(browser,width,height):  # noqa: F811
    context,page,errors,state=_page(browser)
    with context:
        page.set_viewport_size({"width":width,"height":height})
        panel=page.locator("[data-yd-panel]")
        assert "分部应补 4.00" in panel.inner_text()
        assert "分部应补 5.00" in panel.inner_text()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert not page.locator("[data-bill-export]").is_visible()
        _shot(page,"branch-overview-"+str(width))
        picker = page.locator("[data-yd-filters] .bdp-trigger")
        picker.press("Enter")
        cells = page.locator("[data-yd-filters] .bdp-month")
        assert cells.count() == 12
        assert cells.nth(0).bounding_box()["y"] == cells.nth(3).bounding_box()["y"]
        page.keyboard.press("Escape")
        assert picker.evaluate("el => document.activeElement === el")
        panel.get_by_role("button",name="测试ONE").click()
        assert panel.get_by_role("table",name="派费明细").is_visible()
        assert "TEST_A" in panel.inner_text() and "TEST_B" not in panel.inner_text()
        panel.locator('input[type=search]').fill("TEST_B")
        assert "未找到匹配的记录" in panel.inner_text()
        panel.get_by_role("button",name="测评考核",exact=True).click()
        assert "登记已补收" in panel.inner_text()
        _shot(page,"branch-detail-"+str(width))
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        with page.expect_download() as download:
            panel.get_by_role("button",name="导出本分部 Excel").click()
        assert download.value.suggested_filename.endswith(".xlsx")
        panel.get_by_role("button",name="返回汇总").click()
        panel.get_by_role("button",name="待核与认领 1").click()
        panel.get_by_role("button",name="认领测评").click()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        _shot(page,"branch-review-"+str(width))
        panel.get_by_role("button",name="取消").click()
        state["fail"]=True
        page.locator("[data-yd-load]").click()
        page.get_by_text("原站读取失败，未生成账单。").wait_for()
        if width == 390:
            _shot(page, "branch-error-390")
        assert "分部应补" not in panel.inner_text()
        assert not panel.locator("table").count()
        page.get_by_role("tab",name="分部预付款").click()
        assert not panel.is_visible()
        assert page.locator("[data-bill-export]").is_visible()
        assert state["books"] and set(state["books"])=={"123"} and not errors


def test_confirm_claim_sends_audited_review_not_user_supplied_facts(browser):  # noqa: F811
    context,page,errors,state=_page(browser)
    with context:
        page.locator("[data-yd-pull]").click()
        page.wait_for_selector("table[aria-label=分部汇总]")
        assert len(state["pulls"])==1
        page.get_by_role("button",name="待核与认领 1").click()
        page.get_by_role("button",name="认领测评").click()
        f=page.locator(".yd-review")
        f.locator("select").select_option("ONE")
        f.locator("input").fill("测试原始凭证")
        f.get_by_role("button",name="认领测评").click()
        page.get_by_role("button",name="确认登记").wait_for()
        _shot(page, "branch-confirm-1440")
        page.get_by_role("button",name="确认登记").click()
        page.wait_for_selector("table[aria-label=分部汇总]")
        assert not errors
        record,=state["reviews"]
        assert record["kind"]=="claim" and record["branch"]=="ONE"
        assert set(record)=={"key","revision","branch","request_id","reason","month","kind"}


def test_read_only_book_has_no_mutation_actions(browser):  # noqa: F811
    context,page,errors,state=_page(browser,"reader")
    with context:
        assert not page.locator("[data-yd-pull]").is_visible()
        page.get_by_role("button",name="待核与认领 1").click()
        assert not page.locator(".yd-review").count() and not page.get_by_role("button",name="认领测评").count()
        assert not errors
def test_secondary_income_and_late_entry_show_separate_proof(browser):  # noqa: F811
    sources = documents()
    sources["primary_waybill"].append(primary("H4", "返货服务费f", "-6.50"))
    sources["primary_cash"].append(cash("H4", "返货服务费f", "6.50"))
    sources["secondary_cash"].extend([cash("B2", "返货服务费f", "6.50", "ONE"),
                                      cash("B3", "其他罚款", "-3", "ONE")])
    sources["secondary_waybill"] = [detail(), dict(detail(amount="6.50"), project_parent_name="返货服务费f"),
                                     dict(detail(), shou_ru="", zhi_chu="3", project_parent_name="其他罚款")]
    context, page, errors, state = _page(browser, snapshot=reconcile(PERIOD, sources))
    with context:
        panel = page.locator("[data-yd-panel]")
        panel.get_by_role("button", name="测试ONE").click()
        panel.get_by_role("button", name="返货服务费", exact=True).click()
        grid = panel.get_by_role("table", name="返货服务费")
        assert "6.50" in grid.inner_text() and "H4" in grid.inner_text() and "B2" in grid.inner_text()
        _shot(page, "branch-return-1440")
        panel.get_by_role("button", name="返回汇总").click()
        panel.get_by_role("button", name="待核与认领 1").click()
        assert "待确认" in panel.inner_text()
        panel.get_by_role("button", name="确认跨期处理").click()
        form = panel.locator(".yd-review")
        assert form.locator("select").is_disabled() and form.locator("select").input_value() == "ONE"
        assert not form.locator("input[inputmode=decimal]").input_value()
        _shot(page, "branch-late-1440")
        form.get_by_role("button", name="取消").click()
        state["empty"] = True
        page.locator("[data-yd-load]").click()
        page.get_by_text("本账套该月尚未保存账单。", exact=False).wait_for()
        _shot(page, "branch-empty-1440")
        assert not panel.locator("table").count() and not state["reviews"] and not errors
