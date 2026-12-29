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


@pytest.mark.parametrize(
    "provider,heading", [("best", "平台单号"), ("ronghui", "运单号"), ("yunda", "平台运单号")]
)
def test_platform_sheet_preserves_identifiers_and_leaves_financials_unconfirmed(provider, heading):
    wb = Workbook()
    ws = wb.active
    ws.append([heading, "开单日期", "平台账号", "运费合计", "中转费", "扣款金额", "现付", "月结"])
    ws.append([42, "2026-12-10", "008", "=300+1", 80, -12, 0, 301])
    ws["A2"].number_format = "000000"
    stream = BytesIO()
    wb.save(stream)
    result = parse_book(
        stream.getvalue(), mode="platform", provider=provider, account="", fallback="", mapping={}, templates={}
    )
    assert not result["issues"]
    [row] = result["rows"]
    assert (row["origin"], row["channel"], row["provider_account"], row["own_no"]) == (
        provider, provider, "008", "000042"
    )
    assert row["raw"]["4.运费合计"] == "=300+1"
    assert {"revenue", "cost", "amount", "现付", "月结"}.isdisjoint(row)
    assert result["revenue"] is result["cost"] is result["amount"] is None


def test_platform_sheet_requires_an_account_and_unambiguous_number():
    wb = Workbook()
    ws = wb.active
    ws.append(["自有运单号", "平台单号", "开单日期", "业务账号"])
    ws.append(["", "001", "2026-12-10", ""])
    ws.append(["P002", "002", "2026-12-10", "008"])
    stream = BytesIO()
    wb.save(stream)
    result = parse_book(
        stream.getvalue(), mode="platform", provider="best", account="", fallback="", mapping={}, templates={}
    )
    assert not result["rows"]
    assert len(result["issues"]) == 2
    assert "业务账号" in result["issues"][0] and "人工匹配" in result["issues"][1]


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
    include_confirmed = False
    shipping = {
        "yunda": [{"id": "yunda_default", "label": "测试分拨部"}],
        "ronghui": [{"id": key, "label": "同名网点"} for key in ("price_default", "ronghui_daxiang_s")],
        "best": [{"id": "best_default", "label": "测试营业部"}],
    }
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
        if path == "/finance/business/pull":
            accounts = shipping[req.post_data_json["source"]]
            return route.fulfill(json={"ok": True, "data": {"accounts": accounts}})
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
                pickup_cost="3.0000",
                total_cost=None,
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
        if include_confirmed:
            orders.append(dict(orders[0], id=23, own_no="000124", cost="127.0000", total_cost="130.0000",
                               margin="20.0000", links=["paper::000124"], charges=[]))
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
        page.locator(".bf-confirm [data-bf-ok]").click()
        page.locator("dialog[open]").wait_for(state="hidden")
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
        open_pull = page.get_by_role("button", name="拉取寄件", exact=True)
        open_pull.click()
        dialog = page.get_by_role("dialog", name="按范围拉取寄件")
        for platform, source in (("韵达", "yunda"), ("融辉", "ronghui"), ("百世", "best")):
            dialog.get_by_role("checkbox", name=platform, exact=True).check()
            for item in shipping[source]:
                title = item["label"] + " · " + item["id"]
                dialog.get_by_role("checkbox", name=platform + " " + title, exact=True).wait_for()
                assert dialog.get_by_text(title, exact=True).is_visible()
        assert dialog.locator(".fo-sources").evaluate("node => node.scrollWidth <= node.clientWidth + 1")
        shot("拉取寄件账号")
        page.keyboard.press("Escape")
        dialog.wait_for(state="hidden")
        page.wait_for_function("document.activeElement?.textContent === '拉取寄件'")
        new_note = "新备注<东区>" + "X" * 73
        shipping["best"][0]["label"] = new_note
        open_pull.click()
        dialog.get_by_role("checkbox", name="百世", exact=True).check()
        dialog.get_by_text(new_note + " · best_default", exact=True).wait_for()
        assert dialog.locator(".fo-accounts input").evaluate("box => box.offsetWidth >= box.offsetHeight")
        assert dialog.locator(".fo-sources").evaluate("node => node.scrollWidth <= node.clientWidth + 1")
        assert not dialog.get_by_text("测试营业部 · best_default", exact=True).count()
        dialog.get_by_role("button", name="关闭", exact=True).click()
        dialog.wait_for(state="hidden")
        page.get_by_text("复核收支", exact=True).click()
        page.get_by_label("运输费", exact=True).check()
        shot("费用复核")
        page.get_by_text("确认所填项目", exact=True).click()
        page.locator("dialog[open]").wait_for(state="hidden")
        page.wait_for_function("""() => document.activeElement?.textContent === '复核收支'""")
        assert requests.count(("/finance/business/confirm", "2", "POST")) == 1
        include_confirmed = True
        page.reload()
        totals.wait_for()
        assert totals.locator("dt + dd").all_text_contents() == ["2 票", "300.00", "130.00", "待计算"]
        assert "运输 127.00 · 发货 3.00" in totals.inner_text()
        assert "成本待确认 1 票 · 发货费 3.00 未计入" in totals.inner_text()
        assert "已核毛利 20.00" in totals.inner_text()
        assert not errors


def test_book_choice_member_scope_and_workbook_recheck(browser):  # noqa: F811
    html = _render()
    books = [dict(id=i, name=f"公司{i}", company=f"公司{i}", role_code="admin", start_month="2026-01", revision=2)
             for i in (1, 2)]
    posted, errors = [], []

    def serve(route):
        req = route.request
        path = urlsplit(req.url).path
        if path.startswith("/static/"):
            asset = CONSOLE_DIR / path[1:]
            return route.fulfill(path=str(asset)) if asset.is_file() else route.fulfill(status=404)
        if path.startswith("/modules/finance"):
            return route.fulfill(content_type="text/html", body=html)
        if path == "/finance/books":
            data = books
        elif path == "/finance/vouchers":
            data = VOUCHERS
        elif path == "/finance/business/preview":
            data = dict(sheets=[dict(signature="fixture", columns={}, title="百世", headers=[])],
                        fields={}, rows=[dict(sheet="百世", row=2, amount="-3.80", business_date="2026-12-12",
                                             waybill="TEST1")], amount="-3.80", issues=[], file_hash="x")
        elif req.method == "POST":
            posted.append((path, req.headers.get("x-finance-book"), req.post_data_json))
            data = dict(rows=[dict(id=1)], duplicates=0)
        else:
            data = []
        return route.fulfill(json=dict(ok=True, data=data))

    with browser.new_context(viewport={"width": 320, "height": 740}) as ctx:
        page = ctx.new_page()
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.set_default_timeout(6000)
        page.route("**/*", serve)
        page.goto(ORIGIN + "/modules/finance")
        page.get_by_text("请在上方选择本次工作的公司账套。").wait_for()
        assert page.input_value("[data-book-select]") == ""
        page.select_option("[data-book-select]", "2")
        page.wait_for_selector(".finance-vblock")
        page.goto(ORIGIN + "/modules/finance/books")
        page.get_by_text("人员授权", exact=True).first.click()
        page.get_by_label("后台人员编号").fill("10")
        page.get_by_label("岗位", exact=True).select_option("reader")
        assert page.get_by_label("工资查阅").is_visible() and page.get_by_label("业务分配权限").is_hidden()
        page.get_by_text("保存权限", exact=True).click()
        page.locator("dialog[open]").wait_for(state="hidden")
        assert posted[0][:2] == ("/finance/books/1/members", None)
        assert posted[0][2]["role"] == "reader"
        page.goto(ORIGIN + "/modules/finance/best-bills?book_id=2&period=2026-12")
        page.get_by_label("Excel 文件").set_input_files({"name": "样例.xlsx", "mimeType": "application/octet-stream",
                                                      "buffer": b"synthetic"})
        page.get_by_text("检查表格", exact=True).click()
        save = page.get_by_text("确认导入", exact=True)
        save.wait_for()
        page.get_by_label("业务账号", exact=True).fill("demo")
        assert save.count() == 0
        page.select_option("[data-book-select]", "1")
        page.wait_for_selector(".bf-confirm[open]")
        page.keyboard.press("Escape")
        page.locator(".bf-confirm[open]").wait_for(state="hidden")
        assert page.input_value("[data-book-select]") == "2"
        assert page.locator(".finance-intake input[type=file]").evaluate("el=>el.files.length") == 1
        page.get_by_text("检查表格", exact=True).click()
        save.click()
        assert "-3.80" in page.inner_text(".bf-confirm[open]") and "公司2" in page.inner_text(".bf-confirm[open]")
        page.locator(".bf-confirm [data-bf-ok]").click()
        page.get_by_text("核对 2026-12 开单", exact=True).wait_for()
        assert len(posted) == 2 and posted[-1][:2] == ("/finance/business/charges", "2")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth+1")
        assert not errors
