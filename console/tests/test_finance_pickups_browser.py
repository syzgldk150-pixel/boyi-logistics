"""接货费用工作台，使用合成账套和司机记录。"""

from pathlib import Path
from urllib.parse import urlsplit
import os

import pytest

from console.tests.test_finance_close_browser import _render
from console.tests.test_finance_vouchers_browser import browser, ORIGIN, CONSOLE_DIR  # noqa: F401


@pytest.mark.parametrize(
    "width,height,scale", [(1440, 900, 1), (390, 844, 1), (320, 710, 1), (667, 375, 1), (720, 450, 2)]
)
def test_driver_pickups_browser(browser, width, height, scale):  # noqa: F811
    html = _render()
    row = dict(
        id=6,
        driver_id=11,
        driver_name="接货司机甲",
        business_date="2026-01-05",
        reference="A01",
        fee_name="接货费",
        status="confirmed",
        revision=2,
        amount="20.01",
        allocations=[],
        settlement_id=None,
        allocated_at=None,
    )
    result = dict(
        drivers=[dict(id=11, name="接货司机甲", driver_type="fixed")],
        rows=[
            row,
            dict(row, id=7, reference="A02", amount="1.99"),
            dict(
                row,
                id=8,
                reference="A03",
                status="settled",
                settlement_id=5,
                settlement_revision=1,
                payable_total="20.01",
            ),
        ],
    )
    posts, errors = [], []

    def serve(route):
        req = route.request
        url = urlsplit(req.url)
        path = url.path
        if path.startswith("/static/"):
            file = CONSOLE_DIR / path[1:]
            return route.fulfill(path=str(file)) if file.is_file() else route.fulfill(status=404)
        if path.startswith("/modules/finance"):
            return route.fulfill(content_type="text/html", body=html)
        if path == "/finance/books":
            return route.fulfill(
                json={
                    "ok": True,
                    "data": [dict(id=1, name="示例账套", company="示例公司", role_code="admin", start_month="2026-01")],
                }
            )
        if path.startswith("/finance/driver-pickups"):
            assert req.headers["x-finance-book"] == "1"
        if req.method == "POST":
            posts.append((path, req.post_data_json))
            if path == "/finance/driver-pickups/pay":
                result["rows"][2]["status"] = "paid"
            return route.fulfill(json={"ok": True, "data": {"id": 1}})
        if path == "/finance/driver-pickups/orders":
            return route.fulfill(
                json={
                    "ok": True,
                    "data": [
                        dict(id=i, own_no="示例" + str(i), customer="模拟客户", revision=3, open_date="2026-01-03")
                        for i in (1, 2)
                    ],
                }
            )
        if path == "/finance/cash/fund-accounts":
            return route.fulfill(
                json={
                    "ok": True,
                    "data": {"accounts": [dict(is_enabled=True, display_name="现金", account_code="1001")]},
                }
            )
        return route.fulfill(json={"ok": True, "data": result if path == "/finance/driver-pickups" else []})

    with browser.new_context(viewport={"width": width, "height": height}, device_scale_factor=scale) as ctx:
        page = ctx.new_page()
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.set_default_timeout(5000)
        page.route("**/*", serve)

        def shot(name):
            folder = os.getenv("BOYI_PICKUP_SHOTS")
            if folder:
                page.screenshot(
                    path=str(Path(folder) / f"{name}-{width}-{scale}.png"), animations="disabled", full_page=True
                )
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth+1")

        def click(label):
            page.get_by_role("button", name=label, exact=True).first.click()

        def closed():
            page.locator("dialog[open]").wait_for(state="hidden")

        page.goto(ORIGIN + "/modules/finance?book_id=1&period=2026-01#pickups")
        page.get_by_text("A01", exact=True).wait_for()
        shot("发货费用")
        click("新增发货费用")
        page.locator("dialog[open] select").select_option("11")
        page.get_by_label("协商总价（元）").fill("28.10")
        page.get_by_label("趟次或业务编号").fill("A04")
        shot("新增费用")
        page.keyboard.press("Escape")
        confirm = page.locator(".bf-confirm[open]")
        assert "未保存" in confirm.inner_text()
        page.keyboard.press("Escape")
        confirm.wait_for(state="hidden")
        assert page.get_by_label("协商总价（元）").input_value() == "28.10"
        assert page.get_by_label("趟次或业务编号").input_value() == "A04"
        page.keyboard.press("Escape")
        confirm.locator("[data-bf-ok]").click()
        confirm.wait_for(state="hidden")
        closed()
        assert not posts
        batch = page.get_by_role("button", name="结算所选", exact=True)
        assert not batch.is_visible()
        page.get_by_label("选择 A01").check()
        assert batch.is_visible()
        page.get_by_label("选择 A01").uncheck()
        assert not batch.is_visible()
        page.get_by_label("选择 A01").check()
        page.get_by_label("选择 A02").check()
        click("结算所选")
        page.get_by_text("应付 22.00 元", exact=False).first.wait_for()
        shot("批量结算")
        click("确认生成结算单")
        closed()
        assert posts[-1][1]["amount"] == "22.00" and len(posts[-1][1]["items"]) == 2
        click("关联开单")
        for i in (1, 2):
            page.get_by_label("自有或下游单号").fill("示例")
            click("查开单")
            page.get_by_role("button", name="选用").nth(i - 1).click()
        page.get_by_label("示例1 · 分摊金额").fill("10.01")
        page.get_by_label("示例2 · 分摊金额").fill("10.01")
        click("确认分摊")
        page.get_by_text("合计须等于协商总价", exact=False).wait_for()
        assert len(posts) == 1
        page.get_by_label("示例2 · 分摊金额").fill("10")
        shot("关联开单")
        click("确认分摊")
        closed()
        assert posts[-1][1]["items"] == [dict(id=1, revision=3, amount="10.01"), dict(id=2, revision=3, amount="10")]
        click("登记付款")
        page.locator("dialog[open] select").select_option("1001")
        page.get_by_label("付款流水号或现金凭单号").fill("测试回单")
        shot("登记付款")
        click("确认已全额付款")
        closed()
        assert posts[-1][1]["id"] == 5 and posts[-1][1]["amount"] == "20.01"
        page.wait_for_function("""() => {
          const current = document.activeElement;
          const rect = current.getBoundingClientRect();
          return current.closest("tr")?.innerText.includes("A03") && current.textContent === "明细" &&
              document.elementFromPoint(rect.x + rect.width / 2, rect.y + rect.height / 2) === current;
        }""")
        if width == 1440:
            result["drivers"].append(dict(id=12, name="接货司机乙", driver_type="fixed"))
            result["rows"][1].update(driver_id=12, driver_name="接货司机乙")
            page.locator("[data-panel=pickups]").get_by_text("刷新", exact=True).click()
            page.get_by_role("cell", name="接货司机乙").wait_for()
            page.get_by_label("选择 A01").check()
            page.get_by_label("选择 A02").check()
            assert batch.is_disabled()
            assert page.get_by_text("请选择同一位司机的费用", exact=False).is_visible()
            page.get_by_label("选择 A02").uncheck()
            assert batch.is_enabled()
            endpoint = "**/finance/driver-pickups?*"
            page.route(
                endpoint, lambda route: route.fulfill(status=403, json={"ok": False, "message": "无权查看当前账套"})
            )
            page.locator("[data-panel=pickups]").get_by_text("刷新", exact=True).click()
            page.get_by_text("无权查看当前账套", exact=False).wait_for()
            assert not page.get_by_text("A01", exact=True).count()
            page.unroute(endpoint)
            page.route(endpoint, lambda route: route.fulfill(json={"ok": True, "data": dict(result, rows=[])}))
            click("重试")
            page.get_by_text("本月当前条件下无发货费用。").wait_for()
            click("新增发货费用")
            page.locator("dialog[open] select").select_option("11")
            page.get_by_label("协商总价（元）").fill("12.34")
            page.get_by_label("业务日期", exact=True).fill("2026-02-07")
            page.get_by_label("趟次或业务编号").fill("新趟次")
            page.get_by_label("费用名称", exact=True).fill("短驳")
            click("保存草稿")
            page.wait_for_url("**/modules/finance?*period=2026-02*")
            closed()
            assert page.input_value("[data-book-month]") == "2026-02"
            assert posts[-1][0].endswith("/create") and posts[-1][1]["fee_name"] == "短驳"
        assert not errors
