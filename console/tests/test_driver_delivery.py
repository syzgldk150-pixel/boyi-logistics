"""Synthetic delivery desk and privilege checks. No access to the station or a printer."""

from urllib.parse import urlsplit

from console.tests.test_manual_saved_print_flow import CONSOLE_DIR, ORIGIN, app as app, browser as browser
from console.navigation import CONSOLE_NAVIGATION, NAVIGATION_GROUPS
from shared.identity_routes import console_permission


def test_delivery_routes():
    assert console_permission("GET", "/dispatch/drivers/data") == "driver.delivery:view"
    assert console_permission("POST", "/dispatch/drivers/assign") == "driver.delivery:operate"
    assert console_permission("GET", "/dispatch") == "dispatch:view"


def test_driver_desk(app, browser):
    document = app.template_env.get_template("driver_delivery.html").render(
        app_title="博益",
        can_edit=True,
        superuser=True,
        console_navigation=CONSOLE_NAVIGATION,
        navigation_groups=NAVIGATION_GROUPS,
    )
    row = dict(
        no="R00000006832",
        date="2026-12-15",
        name="示例司机",
        driverId=1,
        recipient="示例收货人",
        phone="10000006832",
        weight="45.5",
        method="派送",
        pay="0.00",
        cod="120.00",
        dialCount=3,
        total=5,
        arrived=3,
        address="示例工业园二号门",
        goods="示例配件",
        version=2,
        print="queued",
        due="2026-12-15 16:00",
        r13=True,
    )
    calls = []
    incomplete = False

    def serve(route):
        path = urlsplit(route.request.url).path
        if path.startswith("/static/"):
            file = CONSOLE_DIR / path[1:]
            if file.is_file():
                return route.fulfill(path=file)
        if path == "/dispatch/drivers":
            return route.fulfill(content_type="text/html", body=document)
        if path.endswith("/data"):
            if incomplete:
                return route.fulfill(json={"ok": True, "data": {}})
            return route.fulfill(
                json=dict(
                    rows=[row],
                    drivers=[dict(id=1, name="示例司机", bound=True)],
                    arrival="12-15 08:45",
                    r13="12-15 09:00",
                    automatic=False,
                    warning=60,
                )
            )
        if path.endswith("/contact-image/42"):
            from PIL import Image, ImageDraw
            from io import BytesIO
            import base64

            image = Image.new("RGB", (340, 460), "white")
            ImageDraw.Draw(image).text((30, 80), "EXAMPLE CALL   09:11", fill="black")
            buffer = BytesIO()
            image.save(buffer, "JPEG")
            return route.fulfill(
                json={"image": "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode()}
            )
        if path.endswith("/history"):
            return route.fulfill(
                json={
                    "events": [
                        dict(
                            id=42,
                            actor="示例司机",
                            action="contact",
                            detail="电话不通",
                            created_at="09:13",
                            tracking_number=row["no"],
                            hasImage=True,
                        ),
                        dict(
                            actor="示例司机",
                            action="dial",
                            detail="已打开拨号",
                            created_at="09:12",
                            tappedAt="09:11:05",
                        ),
                    ],
                    "dials": [
                        dict(name="示例司机", count=2, opened=1, last="09:11:05"),
                        dict(name="示例乙", count=1, opened=1, last="08:20:10"),
                    ],
                }
            )
        if path.endswith("/proof/mock-photo"):
            return route.fulfill(json={"images": []})
        if path.endswith(("/assign", "/retake")):
            calls.append(route.request.post_data_json)
            return route.fulfill(json={})
        return route.fulfill(status=404)

    with browser.new_context(viewport={"width": 1440, "height": 900}) as context:
        context.route("**/*", serve)
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.set_default_timeout(5000)
        page.goto(ORIGIN + "/dispatch/drivers")
        group = page.locator('[data-nav-group="waybill"]')
        assert group.locator("[data-nav-group-toggle] .nav-label").inner_text() == "运单业务"
        links = group.locator(".nav-link .nav-label").all_text_contents()
        assert links[links.index("回单管理") + 1] == "司机派送"
        assert group.locator('a[href="/dispatch/drivers"]').count() == 1
        mobile = page.locator("[data-mobile-more-route] span").all_text_contents()
        assert mobile[mobile.index("回单管理") + 1] == "司机派送"
        page.get_by_text("未到齐", exact=True).wait_for()
        page.get_by_text("收款核实 1", exact=True).click()
        page.get_by_text("本单拨号 3 次").wait_for()
        page.get_by_text("操作与拨号记录").click()
        page.get_by_text("示例司机 · 点击 2 次").wait_for()
        page.keyboard.press("Escape")
        page.get_by_text("查看详情").click()
        page.get_by_text("本单拨号记录").wait_for()
        page.get_by_text("示例乙 · 点击 1 次").wait_for()
        page.get_by_text("示例收货人", exact=False).wait_for()
        page.get_by_text("代收货款 ¥120.00", exact=False).wait_for()
        page.get_by_text("打开拨号界面不代表已接通", exact=False).wait_for()
        page.get_by_text("查看通话截图").click()
        page.get_by_alt_text("司机提交的通话截图").wait_for()
        page.get_by_text("收起通话截图").click()
        assert not page.get_by_alt_text("司机提交的通话截图").count()
        page.get_by_text("分配或改派").click()
        row.update(proofId="mock-photo", proofState="review", receipt=True, receiptCode="H00000006832")
        page.get_by_text("确认分配").click()
        page.locator("#dd-dialog").wait_for(state="hidden")
        assert calls == [dict(no=row["no"], version=2, driver=0)]
        page.get_by_text("查看照片", exact=True).click()
        page.get_by_text("需要回单 · H00000006832", exact=False).wait_for()
        page.get_by_text("要求重拍", exact=True).click()
        page.locator("#dd-retakeReason").fill("漏拍签名")
        page.get_by_text("确认退回").click()
        page.locator("#dd-dialog").wait_for(state="hidden")
        assert calls[-1] == dict(no=row["no"], version=2, proofId="mock-photo", reason="漏拍签名")
        page.locator('[data-dd="account"]').first.click()
        page.locator("#dd-login").wait_for()
        page.keyboard.press("Escape")
        for width, height in [(390, 844), (320, 650), (667, 375), (720, 450)]:
            page.set_viewport_size(dict(width=width, height=height))
            assert page.evaluate("document.body.scrollWidth<=innerWidth")
        incomplete = True
        page.locator("#dd-filter").evaluate("form => form.requestSubmit()")
        page.get_by_text("派送数据不完整", exact=False).wait_for()
        assert not page.locator("#dd-body tr").count()
        page.locator("#dd-filter input").first.fill("示例")
        incomplete = False
        page.get_by_role("button", name="刷新", exact=True).click()
        page.get_by_text("本单拨号 3 次").wait_for()
        assert not errors
