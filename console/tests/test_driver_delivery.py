"""Synthetic delivery desk and privilege checks. No access to the station or a printer."""

from urllib.parse import urlsplit

from console.tests.test_manual_saved_print_flow import CONSOLE_DIR, ORIGIN, app as app, browser as browser
from shared.identity_routes import console_permission


def test_delivery_routes():
    assert console_permission("GET", "/dispatch/drivers/data") == "driver.delivery:view"
    assert console_permission("POST", "/dispatch/drivers/assign") == "driver.delivery:operate"
    assert console_permission("GET", "/dispatch") == "dispatch:view"


def test_driver_desk(app, browser):
    document = app.template_env.get_template("driver_delivery.html").render(
        app_title="博益", can_edit=True, superuser=True
    )
    row = dict(
        no="R00000006832",
        date="2026-12-15",
        name="示例司机",
        driverId=1,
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

    def serve(route):
        path = urlsplit(route.request.url).path
        if path.startswith("/static/"):
            file = CONSOLE_DIR / path[1:]
            if file.is_file():
                return route.fulfill(path=file)
        if path == "/dispatch/drivers":
            return route.fulfill(content_type="text/html", body=document)
        if path.endswith("/data"):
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
        if path.endswith("/history"):
            return route.fulfill(
                json={"events": [dict(actor="示例司机", action="claim", detail="", created_at="09:12")]}
            )
        if path.endswith("/assign"):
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
        page.get_by_text("未到齐", exact=True).wait_for()
        page.get_by_text("查看详情").click()
        page.get_by_text("分配或改派").click()
        page.get_by_text("确认分配").click()
        page.locator("#dd-dialog").wait_for(state="hidden")
        assert calls == [dict(no=row["no"], version=2, driver=0)]
        page.locator('[data-dd="account"]').first.click()
        page.locator("#dd-login").wait_for()
        page.keyboard.press("Escape")
        for width, height in [(390, 844), (320, 650), (667, 375), (720, 450)]:
            page.set_viewport_size(dict(width=width, height=height))
            assert page.evaluate("document.body.scrollWidth<=innerWidth")
        assert not errors
