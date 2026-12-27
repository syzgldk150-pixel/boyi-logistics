"""在真实派件账单模板上验证费用弹窗和请求边界。仅使用合成数据。"""

import os
from pathlib import Path

from console.tests.test_finance_delivery_bills_browser import _open, browser as browser
from shared.identity_routes import agent_permission, console_permission


def test_claims_permissions():
    url = "/finance/delivery-bills/driver-claims"
    assert agent_permission("POST", "/internal/v1/admin" + url) == console_permission("POST", url) == "finance:operate"


def test_driver_claims_dialog(browser):
    context, page, errors = _open(browser, [])
    photo = page.evaluate("""() => {
        const c=document.createElement('canvas'); c.width=512; c.height=340;
        const ctx=c.getContext('2d'); ctx.fillStyle='white';ctx.fillRect(0,0,512,340);
        ctx.fillStyle='black';ctx.font='30px sans-serif';ctx.fillText('测试附件 R002',140,160);
        return c.toDataURL('image/jpeg').split(',')[1];
    }""")
    saved = []
    fail = []
    claims = [
        dict(
            id=1,
            driver_id=7,
            kind="platform",
            fee_name="卸货费",
            amount="38.0000",
            reason="仓库卸货",
            status="declared",
            platform_progress="少结",
            driver_progress="待补差",
            declaration_date="2026-10-18",
            declared_amount="35.0000",
            balance_type="付卸货费",
            tracking_number="R001",
            revision=3,
            match=dict(
                actual="27.0000",
                short="8.0000",
                delta="12.0000",
                baseline="15.0000",
                prior="0",
                basis="sample",
                entries=[dict(balance_date="2026-11-18", balance_order="A1", amount="27.0000")],
            ),
        ),
        dict(
            id=2,
            driver_id=7,
            kind="other",
            fee_name="装卸协作",
            amount="15.0000",
            reason="<b>送到三层</b>",
            status="pending",
            tracking_number="R002",
            revision=1,
            has_photo=True,
        ),
    ]

    def serve(route):
        body = route.request.post_data_json
        assert body["request_id"] == route.request.headers["x-browser-request-uuid"]
        if fail:
            fail.pop()
            return route.fulfill(status=403, json={"message": "本账号没有财务操作权限"})
        if body["action"] == "list":
            data = dict(
                claims=claims,
                drivers=[dict(id=7, name="示例司机")],
                types=["付卸货费"],
                adjustments=[
                    dict(
                        id=11,
                        source_settlement_id=10,
                        driver_id=7,
                        tracking_number="R001",
                        fee_name="卸货费",
                        amount="12.0000",
                        status="settled",
                        business_date="2026-12-12",
                        revision=2,
                    )
                ],
                responses=[dict(id=5, driver_id=7, month_start="2026-11-01", status="disputed", reason="请核对卸货费")],
            )
        elif body["action"] == "photo":
            assert body["id"] == 2
            data = dict(photo=photo)
        elif body["action"] == "month":
            data = dict(
                month="2026-11",
                summary=dict(opening="0.0000", accrued="38.0000", paid="15.0000", closing="23.0000"),
                items=[],
            )
        else:
            saved.append(body)
            data = dict(id=body["id"])
        return route.fulfill(json=dict(ok=True, data=data))

    def shot(label):
        if folder := os.getenv("DRIVER_SHOTS"):
            page.screenshot(path=Path(folder) / f"{label}.png", animations="disabled")

    with context:
        page.route("**/finance/delivery-bills/driver-claims", serve)
        page.click("[data-db-more]")
        entry = page.locator("[data-db-open-claims]")
        entry.click()
        dlg = page.locator(".dc-dialog")
        dlg.get_by_text("少结 8.00 元").wait_for()
        dlg.get_by_text("待补差", exact=True).wait_for()
        assert not dlg.locator("b").count()
        for width, height in ((1440, 900), (390, 844), (320, 730), (667, 375), (720, 450)):
            page.set_viewport_size(dict(width=width, height=height))
            page.evaluate("document.fonts.ready")
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth"), page.evaluate("""[innerWidth,document.documentElement.scrollWidth,
                [...document.querySelectorAll('body *')].filter(el=>el.getBoundingClientRect().right>innerWidth&&el.offsetHeight>0)
                .slice(0,3).map(el=>el.tagName+el.textContent.slice(0,18)+el.getBoundingClientRect().right)]""")
            assert dlg.evaluate("el=>el.scrollWidth<=el.clientWidth")
            shot(f"claims-{width}")
        page.set_viewport_size(dict(width=1440, height=900))
        dlg.locator("[data-claim-op=photo]").click()
        page.wait_for_function("document.querySelector('.dc-photo img')?.naturalWidth===512")
        shot("claims-photo")
        page.keyboard.press("Escape")
        page.wait_for_selector(".dc-photo", state="detached")
        dlg.locator("[data-claim-op=approve]").click()
        dlg.locator("[name=note]").fill("核准协作费用")
        dlg.locator("[name=amount]").fill("12.50")
        dlg.locator("[name=checked]").check()
        shot("claims-review")
        dlg.locator("[data-claim-editor] [type=submit]").click()
        dlg.get_by_text("已处理，请核对最新记录。").wait_for()
        assert saved[-1]["checked"] and saved[-1]["amount"] == "12.50"
        dlg.locator("[data-claim-tab=adjustments]").click()
        assert dlg.get_by_text("登记付款").get_attribute("href").endswith("adjustment&source_id=11#imports")
        dlg.locator("[data-claim-tab=responses]").click()
        dlg.get_by_text("请核对卸货费").wait_for()
        dlg.locator("[name=driver_id]").select_option("7")
        dlg.locator("[data-claim-op=month]").click()
        dlg.get_by_text("期末 23.00", exact=False).wait_for()
        fail.append(1)
        dlg.locator("[data-claim-query] [type=submit]").click()
        dlg.get_by_text("本账号没有财务操作权限").wait_for()
        assert "期末" not in dlg.inner_text()
        dlg.locator("[data-claim-query] [type=submit]").click()
        dlg.get_by_text("请核对卸货费").wait_for()
        page.keyboard.press("Escape")
        page.wait_for_selector(".dc-dialog", state="detached")
        assert entry.evaluate("el=>el===document.activeElement")
        entry.click()
        dlg.get_by_text("少结 8.00 元").wait_for()
        assert not errors
