"""Workbook shapes, HTTP gate, and browser regressions for the company workspaces."""

from io import BytesIO
import os
from pathlib import Path
from urllib.parse import urlsplit

from openpyxl import Workbook, load_workbook
import pytest

from console.services.finance_workbook import parse_book
from console.services.finance_workbench import report
from console.tests.test_finance_close_browser import _render
from console.tests.test_finance_vouchers_browser import CONSOLE_DIR, ORIGIN, browser, VOUCHERS  # noqa: F401


def test_workbook_headers_and_signed_costs():
    wb = Workbook()
    ws = wb.active
    ws.merge_cells("A1:D1")
    ws["A1"] = "手写托运单 2026.12.13"
    ws.append(["运单号", "总金额", "现付", "月结", "中转公司", "单号", "中转费", "日期", "日期", "新增补充"])
    ws.append([123, 150, 50, 100, "示例专线", "083", 80, "2026-12-14", "2026-12-15", "保留"])
    ws["A3"].number_format = "000000"
    wb.create_sheet().append(["手写单号", "运费合计", "开单日期"])
    wb.worksheets[1].append(["000124", "100", "2026-12-13"])
    stream = BytesIO()
    wb.save(stream)
    result = parse_book(stream.getvalue(), mode="paper", provider="", account="", fallback="", mapping={}, templates={})
    assert not result["issues"]
    assert len(result["rows"]) == 2 and result["revenue"] == "250"
    first = result["rows"][0]
    assert (first["own_no"], first["open_date"], first["downstream"], first["cost"]) == (
        "000123",
        "2026-12-13",
        "083",
        "80",
    )
    assert first["raw"]["10.新增补充"] == "保留"
    wb = Workbook()
    wb.active.append(["运单号", "流水号", "发生金额", "费用项目", "交易日期"])
    wb.active.append(["001", "009", -12.51, "新增费用", "2026-12-14"])
    stream = BytesIO()
    wb.save(stream)
    result = parse_book(
        stream.getvalue(), mode="fees", provider="best", account="station", fallback="", mapping={}, templates={}
    )
    assert not result["issues"]
    assert result["rows"][0]["waybill"] == "001" and result["amount"] == "-12.51"
    _, data = report([dict(first, customer="", issue="", margin="70")], "daily")
    sheet = load_workbook(BytesIO(data)).active
    assert sheet["B2"].value == "000123" and sheet["G2"].value == 150 and sheet["I2"].value == 70


@pytest.mark.parametrize(
    "width,height,scale", [(1440, 900, 1), (390, 844, 1), (320, 710, 1), (667, 375, 1), (720, 450, 2)]
)
def test_book_navigation_and_cost_review(browser, width, height, scale):  # noqa: F811
    html = _render()
    ctx = browser.new_context(viewport={"width": width, "height": height}, device_scale_factor=scale)
    errors = []
    requests = []
    books = [
        dict(id=i, name="测试公司" + str(i), company="测试公司" + str(i), role_code="admin", start_month="2026-01")
        for i in (1, 2)
    ]

    def serve(route):
        req = route.request
        path = urlsplit(req.url).path
        if path.startswith("/static/"):
            file = CONSOLE_DIR / path[1:]
            return route.fulfill(path=str(file)) if file.is_file() else route.fulfill(status=404)
        if path.startswith("/modules/finance"):
            return route.fulfill(content_type="text/html", body=html)
        if path == "/finance/books":
            return route.fulfill(json={"ok": True, "data": books})
        if path.startswith("/finance/"):
            requests.append((path, req.headers.get("x-finance-book"), req.method))
        orders = [
            dict(
                id=22,
                origin="paper",
                own_no="000123",
                downstream="X1",
                customer="客户",
                open_date="2026-12-13",
                revenue="150.0000",
                cost=None,
                margin=None,
                channel="best",
                charges=[dict(id=7, business_date="2026-12-13", label="运输费", amount="-19.0040", line_key="012")],
                links=["paper::000123"],
                revision=1,
                current_digest="test",
                posted={},
                raw={},
            )
        ]
        if path == "/finance/business/confirm":
            assert req.post_data_json["selected"] == [7]
        return route.fulfill(
            json={"ok": True, "data": {"/finance/vouchers": VOUCHERS, "/finance/business/orders": orders}.get(path, [])}
        )

    with ctx:
        page = ctx.new_page()
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.set_default_timeout(6000)
        page.route("**/*", serve)

        def shot(name):
            folder = os.getenv("BOYI_BOOK_SHOTS")
            if folder:
                page.screenshot(
                    animations="disabled",
                    path=str(Path(folder) / f"{name}-{width}x{height}-{scale}.png"),
                    full_page=True,
                )
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth+1")

        page.goto(ORIGIN + "/modules/finance/books")
        page.get_by_text("新增账套", exact=True).click()
        page.get_by_label("公司名称", exact=True).fill("公司A")
        shot("新增账套")
        page.keyboard.press("Escape")
        page.goto(ORIGIN + "/modules/finance?book_id=1")
        page.wait_for_selector(".finance-vblock")
        assert not page.is_visible("#finance-tab-cash")
        shot("财务账簿")
        page.select_option("[data-book-select]", "2")
        page.wait_for_url("**book_id=2")
        page.wait_for_selector(".finance-vblock")
        assert ("/finance/vouchers", "2", "GET") in requests
        page.goto(ORIGIN + "/modules/finance/orders")
        totals = page.locator(".finance-order-totals")
        totals.wait_for()
        assert totals.locator("dt").all_text_contents() == ["开单数量", "已确认收入", "已确认总成本", "完整毛利"]
        amounts = totals.locator("dt + dd").all_text_contents()
        assert amounts[:2] == ["1 票", "150.00"]
        assert amounts[-1] == "待计算" and "成本待确认 1 票" in totals.inner_text()
        if width >= 1100:
            assert page.locator(".finance-order-grid tbody tr:first-child td:last-child").evaluate(
                "el => getComputedStyle(el).position === 'sticky' && el.getBoundingClientRect().right <= innerWidth"
            )
        selected = page.locator(".finance-order-grid input[type=checkbox]").first
        selected.check()
        assert page.locator(".finance-order-grid tr.is-picked").count() == 1
        selected.uncheck()
        assert not page.locator(".finance-order-grid tr.is-picked").count()
        shot("开单确认")
        page.get_by_text("复核收支", exact=True).click()
        page.get_by_label("运输费", exact=True).check()
        shot("费用复核")
        page.get_by_text("确认所填项目", exact=True).click()
        page.locator("dialog[open]").wait_for(state="hidden")
        page.wait_for_function("""() => document.activeElement?.textContent === '复核收支'""")
        assert requests.count(("/finance/business/confirm", "2", "POST")) == 1
        assert not errors
