"""Workstation and phone checks for payment registration and the gross margin drill-down."""

import os
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from console.tests.test_finance_close_browser import _render
from console.tests.test_finance_vouchers_browser import browser, ORIGIN, CONSOLE_DIR  # noqa: F401


@pytest.mark.parametrize("w,h,scale", [(1440, 900, 1), (390, 844, 1), (320, 710, 1), (667, 375, 1), (720, 450, 2)])
def test_payment_profit(browser, w, h, scale):  # noqa: F811
    html = _render()
    posts = []
    errors = []
    sync_failed = False

    def serve(route):
        req = route.request
        path = urlsplit(req.url).path
        if path.startswith("/static/"):
            file = CONSOLE_DIR / path[1:]
            return route.fulfill(path=str(file)) if file.is_file() else route.fulfill(status=404)
        if path.startswith("/modules/finance"):
            return route.fulfill(content_type="text/html", body=html)
        data = []
        if path == "/finance/books":
            data = [dict(id=1, name="模拟账套", company="模拟公司", role_code="admin", start_month="2026-01")]
        elif path == "/finance/driver-payments":
            assert req.headers["x-finance-book"] == "1"
            if req.method == "POST":
                posts.append(req.post_data_json)
                data = {"status": "paid", "id": 4}
            else:
                data = dict(
                    rows=[]
                    if posts
                    else [
                        dict(
                            id=4,
                            driver_name="测试师傅",
                            status="settled",
                            revision=1,
                            business_date="2026-01-01",
                            amount="62.5000",
                        )
                    ],
                    funds=[dict(account_code="1001", display_name="库存现金")],
                )
        elif path == "/finance/delivery-profit":
            data = dict(
                rows=[
                    dict(
                        tracking_number="R9001",
                        driver_name="测试师傅",
                        payment_date="2026-01-02",
                        cost="62.50",
                        income="82.50",
                        profit="20.00",
                        delivery_fee="60.00",
                        value_added_total="2.50",
                        extra_fee="0",
                        settlement_id=4,
                        arrival_date="2026-01-01",
                        adjustments=[],
                        details=[
                            dict(
                                balance_type="付派送费",
                                balance_date="2026-01-01T18:25:16",
                                balance_order="TEST001",
                                amount="82.50",
                                included=True,
                            )
                        ],
                    )
                ],
                totals=dict(ready=1, count=1, income="82.50", cost="62.50", profit="20"),
            )
        elif path == "/finance/delivery-bills/income-sync":
            posts.append(req.post_data_json)
            data = dict(checked=1, issues=[])
            if sync_failed:
                return route.fulfill(status=503, json={"ok": False, "message": "暂时无法连接融辉"})
        elif path == "/finance/imports/driver":
            data = [
                dict(
                    id=5,
                    revision=1,
                    own_no="派件4",
                    open_date="2026-01-01",
                    amount="62.5000",
                    account_code="1001",
                    customer="测试师傅",
                )
            ]
        elif path == "/finance/accounts":
            data = [dict(code="540101", name="运输成本", is_active=True, is_group=False)]
        elif path == "/finance/parties":
            data = []
        elif path == "/finance/projects":
            data = []
        elif path == "/finance/imports/preview":
            posts.append(req.post_data_json)
            data = [dict(voucher=dict(summary="派件4", lines=[]), day="2026-01-01", items=[], digest="abc")]
        return route.fulfill(json={"ok": True, "data": data})

    with browser.new_context(viewport=dict(width=w, height=h), device_scale_factor=scale) as ctx:
        page = ctx.new_page()
        page.route("**/*", serve)
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.set_default_timeout(5000)

        def shot(label):
            folder = os.getenv("BOYI_DRIVER_SHOTS")
            if folder:
                page.screenshot(animations="disabled", path=str(Path(folder) / f"{label}-{w}.png"))

        page.goto(ORIGIN + "/modules/finance?book_id=1&driver_payment=delivery&source_id=4#imports")
        panel = page.locator("[data-panel=imports]")
        panel.locator("tbody").get_by_text("登记付款", exact=True).click()
        modal = page.locator("dialog[open]")
        modal.get_by_label("资金账户").select_option("1001")
        modal.get_by_label("流水号或现金凭单编号").fill("TEST-D01")
        shot("付款")
        modal.get_by_text("确认登记", exact=True).click()
        panel.get_by_text("无待付款单据", exact=False).wait_for()
        assert posts[-1]["amount"] == "62.5000" and posts[-1]["account_code"] == "1001"
        panel.get_by_text("派件毛利", exact=True).first.click()
        panel.get_by_text("毛利 20.00 元", exact=False).wait_for()
        shot("毛利")
        panel.get_by_text("明细", exact=True).click()
        modal.get_by_text("TEST001").wait_for()
        shot("明细")
        modal.get_by_text("关闭", exact=True).click()
        panel.get_by_text("同步", exact=True).click()
        panel.get_by_text("R9001", exact=True).wait_for()
        assert posts[-1]["codes"] == ["R9001"]
        sync_failed = True
        panel.get_by_text("同步", exact=True).click()
        panel.get_by_text("暂时无法连接融辉", exact=False).wait_for()
        assert not panel.get_by_text("毛利 20.00 元", exact=False).count()
        panel.get_by_text("重新读取已保存记录", exact=True).click()
        panel.get_by_text("R9001", exact=True).wait_for()
        panel.get_by_label("待制证来源").select_option("delivery")
        panel.locator("tbody input[type=checkbox]").check()
        panel.get_by_label("借方科目").select_option("540101")
        panel.get_by_text("预览凭证", exact=True).click()
        panel.get_by_text("确认本张记账", exact=True).wait_for()
        panel.locator(".finance-import-preview strong:focus").wait_for()
        position = panel.locator(".finance-import-preview strong").bounding_box()
        assert position and 0 <= position["y"] < h - position["height"]
        page.keyboard.press("Tab")
        if panel.locator(".finance-import-preview .table-wrap:focus").count():
            page.keyboard.press("Tab")
        assert panel.get_by_text("确认本张记账", exact=True).evaluate("el => el === document.activeElement")
        assert posts[-1]["items"][0]["credit"] == "1001"
        assert not errors
