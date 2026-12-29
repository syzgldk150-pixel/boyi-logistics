"""新湘对账浏览器回归。页面、表格和浏览器请求使用虚构的运单与联系人。"""
from datetime import date
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

import pytest
from jinja2 import Environment, FileSystemLoader, select_autoescape

from console.navigation import CONSOLE_NAVIGATION, NAVIGATION_GROUPS
from console.tests.test_finance_platform_bills_browser import CONSOLE_DIR, ORIGIN, browser as browser  # noqa: F401
from shared import xinxiang_reconciliation as rules


PICKERS = ("示例甲", "示例乙")
DAY = "2026-01-31"
URL = "/modules/finance/xinxiang"


def _render(*, can_manage=False):
    template = Environment(
        loader=FileSystemLoader(CONSOLE_DIR / "templates"),
        autoescape=select_autoescape(["html"]),
    ).get_template("finance_xinxiang.html")
    return template.render(
        app_title="测试", today=DAY, pickers=PICKERS, columns=rules.COLUMNS, rates=rules.RATES, can_manage=can_manage,
        console_navigation=CONSOLE_NAVIGATION, navigation_groups=NAVIGATION_GROUPS,
    )


def _result(count=2, errors=(), start=DAY, end=DAY):
    rows = [
        {"运单编号": f"TEST-{n:04d}", "寄件人": "示例寄件人", "寄件手机": "00000000000",
         "收货人": "示例收货人", "收货电话": "00000000001", "货物名称": "<样品>", "包装类型": "纸箱",
         "派送方式": "送货", "件数": "2", "结算重量": "10.5", "录单运费": "0", "支付类型": "月结",
         "到付款": "0", "发件日期": start if n % 2 == 0 else end, "取件员": PICKERS[n % 2]}
        for n in range(count)
    ]
    with patch.object(rules, "PICKERS", PICKERS):
        result = rules.build_statement(rows, start=start, end=end, errors=errors)
    days = (date.fromisoformat(end) - date.fromisoformat(start)).days + 1
    return dict(result, id="test-bill", completed_days=days, total_days=days)


def _open(browser, replies, *, width=1440, height=900, can_manage=False):
    html = _render(can_manage=can_manage)
    context = browser.new_context(viewport={"width": width, "height": height},
                                  is_mobile=width < 768, has_touch=width < 768)
    page = context.new_page()
    page.set_default_timeout(5000)
    calls, errors = [], []
    page.on("pageerror", lambda error: errors.append(str(error)))

    def serve(route):
        parsed = urlparse(route.request.url)
        if parsed.netloc != "console.test":
            return route.abort()
        if parsed.path == URL:
            return route.fulfill(content_type="text/html", body=html)
        if parsed.path.startswith("/static/"):
            asset = CONSOLE_DIR / parsed.path.lstrip("/")
            return route.fulfill(path=str(asset)) if asset.is_file() else route.fulfill(status=404, body="")
        if not parsed.path.startswith("/finance/xinxiang/"):
            return route.fulfill(status=404, body="")
        assert route.request.headers["x-requested-with"] == "XinxiangReconciliation"
        calls.append((parsed.path.rsplit("/", 1)[1], parse_qs(parsed.query)))
        result = replies.pop(0)
        if isinstance(result, bytes):
            mime = "application/pdf" if result.startswith(b"%PDF-") else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
            return route.fulfill(body=result, content_type=mime)
        if isinstance(result, int):
            return route.fulfill(status=result, json={"ok": False, "message": "示例平台中断"})
        return route.fulfill(json={"ok": True, "data": result})

    page.route("**/*", serve)
    page.goto(ORIGIN + URL)
    return context, page, calls, errors


def _downloads_disabled(page):
    return all(page.locator(selector).is_disabled() for selector in ("[data-xx-export]", "[data-xx-pdf]"))


def test_full_interval_progress_and_download_use_same_snapshot(browser):
    end = "2026-03-02"
    data = _result(501, end=end)
    running = dict(data, status="running", completed_days=1, summary=None, rows=[])
    context, page, calls, errors = _open(browser, [running, data, b"fixture", b"%PDF-demo"])
    with context:
        assert page.locator("#nav-group-finance a[href='/modules/finance/xinxiang']").inner_text() == "新湘对账"
        assert _downloads_disabled(page)
        assert page.locator("[data-xx-import]").count() == 0
        page.fill("#xx-end", end)
        page.click("[data-xx-query]")
        page.get_by_text("已核对 1 / 31 天", exact=False).wait_for()
        assert _downloads_disabled(page)
        page.locator("[data-xx-summary]").wait_for()
        assert page.locator("[data-field=orders]").inner_text() == "501"
        assert page.locator("[data-field=cost]").inner_text() == "0.00"
        assert page.locator("[data-field=pieces]").inner_text() == "1,002"
        assert page.locator("thead th").all_inner_texts() == list(rules.COLUMNS)
        assert "<样品>" in page.locator("tbody tr").first.inner_text()
        assert page.locator("tbody tr").count() == 100
        page.locator(".pb-table-wrap").evaluate("el => el.scrollTop = el.scrollHeight")
        page.locator("tbody tr").nth(100).wait_for(state="attached")
        with page.expect_download() as captured:
            page.click("[data-xx-export]")
        assert captured.value.suggested_filename == f"新湘对账_{DAY}_{end}.xlsx"
        with page.expect_download() as document:
            # 同步检查派发点击后、异步返回前，查询与两种导出均被锁定。
            assert page.locator("[data-xx-pdf]").evaluate("""button => {
                button.click();
                return [...document.querySelectorAll('[data-xx-query], .xx-exports button')].every(b => b.disabled);
            }""")
        assert document.value.suggested_filename == f"新湘对账_{DAY}_{end}.pdf"
        assert document.value.path().read_bytes() == b"%PDF-demo"
        assert calls == [("query", {"start": [DAY], "end": [end]}),
                         ("progress", {"id": ["test-bill"]}), ("export", {"id": ["test-bill"]}),
                         ("export", {"id": ["test-bill"], "format": ["pdf"]})]
        page.fill("#xx-end", DAY)
        assert page.locator("tbody tr").count() == 0 and _downloads_disabled(page)
        assert errors == []


def test_errors_partial_empty_denied_and_recovery(browser):
    running = dict(_result(), status="running", completed_days=0, rows=[], summary=None)
    context, page, calls, errors = _open(browser, [
        _result(), running, 502, _result(errors=["示例日期的填仓运单缺失"]), _result(0), 403, _result(),
    ])
    with context:
        page.click("[data-xx-query]")
        page.locator("[data-xx-summary]").wait_for()
        assert page.locator("[data-field=total]").inner_text() == "5.43"
        page.click("[data-xx-query]")
        page.get_by_text("已核对 0 / 1 天。 下方为上次查询结果", exact=False).wait_for()
        assert page.get_by_text("上次结账金额（元）").is_visible()
        assert _downloads_disabled(page)
        assert page.locator("tbody tr").count() == 2
        page.get_by_text("示例平台中断").wait_for()
        assert page.locator("[data-xx-summary]").is_hidden()
        assert page.locator("tbody tr").count() == 0
        page.get_by_role("button", name="重试").click()
        page.get_by_text("填仓运单缺失", exact=False).wait_for()
        assert page.locator("tbody tr").count() == 2
        assert page.locator("[data-xx-summary]").is_hidden() and _downloads_disabled(page)
        page.click("[data-xx-query]")
        page.get_by_text("无数据", exact=True).wait_for()
        assert _downloads_disabled(page)
        page.click("[data-xx-query]")
        page.get_by_text("需要财务查看权限", exact=False).wait_for()
        page.click("[data-xx-query]")
        page.locator("[data-xx-summary]").wait_for()
        assert page.locator("[data-xx-export]").is_enabled()
        assert errors == []


def test_date_change_cancels_polling_and_mobile_layout_fits(browser):
    running = dict(_result(), status="running", completed_days=0, rows=[], summary=None)
    context, page, calls, errors = _open(browser, [running, _result()], width=320, height=640)
    with context:
        page.click("[data-xx-query]")
        page.get_by_text("已核对 0 / 1 天", exact=False).wait_for()
        page.fill("#xx-start", "2026-02-01")
        page.get_by_text("结束日期不能早于开始日期。", exact=True).wait_for()
        assert page.locator("[data-xx-query]").is_disabled()
        page.fill("#xx-start", DAY)
        page.click("[data-xx-query]")
        page.locator("[data-xx-summary]").wait_for()
        page.wait_for_timeout(1550)
        assert len(calls) == 2
        assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
        assert page.locator(".pb-table-wrap").get_attribute("tabindex") == "0"
        for button in page.locator(".xx-exports button").all():
            box = button.bounding_box()
            assert box["height"] >= 44 and box["x"] + box["width"] <= 320
        assert errors == []


@pytest.mark.parametrize("button", ["[data-xx-export]", "[data-xx-pdf]"])
@pytest.mark.parametrize("code", [403, 404, 409])
def test_invalid_result_and_expired_or_denied_export_never_leave_downloadable_rows(browser, code, button):
    data = _result()
    context, page, calls, errors = _open(browser, [dict(data, rows=[{}, {}]), data, code])
    with context:
        page.click("[data-xx-query]")
        page.get_by_text("账单格式异常", exact=False).wait_for()
        assert _downloads_disabled(page)
        page.get_by_role("button", name="重试").click()
        page.locator("[data-xx-summary]").wait_for()
        page.click(button)
        page.get_by_text("无法查看本次账单").wait_for()
        assert page.locator("[data-xx-summary]").is_hidden() and page.locator("tbody tr").count() == 0
        assert _downloads_disabled(page) and errors == []


def test_date_change_discards_pending_pdf_and_resets_export_buttons(browser):
    end = "2026-02-01"
    context, page, calls, errors = _open(browser, [_result(), _result(end=end)])
    with context:
        held, files = [], []
        page.route("**/finance/xinxiang/export?*", lambda route: held.append(route))
        page.on("download", lambda file: files.append(file))
        page.click("[data-xx-query]")
        page.locator("[data-xx-summary]").wait_for()
        with page.expect_request("**/finance/xinxiang/export?*"):
            page.click("[data-xx-pdf]")
        assert _downloads_disabled(page) and page.locator("[data-xx-query]").is_disabled()
        page.fill("#xx-end", end)
        assert _downloads_disabled(page) and page.locator("[data-xx-query]").is_enabled()
        held[0].fulfill(body=b"%PDF-stale", content_type="application/pdf")
        page.click("[data-xx-query]")
        page.locator("[data-xx-summary]").wait_for()
        assert page.get_by_role("button", name="导出 PDF").is_enabled()
        assert page.get_by_role("button", name="导出 Excel").is_enabled()
        assert not files and not errors


@pytest.mark.parametrize("width,height", [(1440, 900), (390, 844), (320, 720), (667, 375), (720, 450)])
def test_transfer_complete_preview_only_to_authorised_book(browser, width, height):
    context, page, _, errors = _open(browser, [_result()], width=width, height=height, can_manage=True)
    with context:
        choices = [
            dict(id=1, role_code="admin", company="甲", name="甲公司"),
            dict(id=2, role_code="accountant", can_assign=True, company="乙", name="乙公司"),
            dict(id=3, role_code="reader", company="只读", name="只读"),
            dict(id=4, role_code="accountant", can_assign=False, company="丙", name="丙公司"),
            dict(id=5, role_code="admin", archived=True, company="归档", name="归档"),
        ]
        page.route("**/finance/books", lambda route: route.fulfill(json={"ok": True, "data": choices}))
        page.route("**/finance/imports/xinxiang", lambda route: route.fulfill(
            status=409, json={"ok": False, "message": "预览已过期，请重新查询。"},
        ))
        page.click("[data-xx-query]")
        page.wait_for_selector("#xx-book option[value='2']", state="attached")
        button = page.locator("[data-xx-import]")
        assert button.is_disabled()
        assert page.locator("#xx-book option").all_text_contents() == ["请选择账套", "甲 · 甲公司", "乙 · 乙公司"]
        page.select_option("#xx-book", "2")
        assert button.is_enabled()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
        with page.expect_request("**/finance/imports/xinxiang") as posted:
            button.click()
        request = posted.value
        assert request.headers["x-finance-book"] == "2"
        data = request.post_data_json
        assert data.pop("request_id") == request.headers["x-browser-request-uuid"]
        assert data == {"preview_id": "test-bill", "origin": "system"}
        page.get_by_text("预览已过期", exact=False).wait_for()
        assert page.url.endswith(URL) and not errors
        page.fill("#xx-end", "2026-02-01")
        assert page.locator("[data-xx-transfer]").is_hidden()
