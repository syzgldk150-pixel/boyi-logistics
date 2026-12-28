"""Synthetic delivery desk and privilege checks. No access to the station or a printer."""

import base64
import os
from io import BytesIO
from pathlib import Path
from urllib.parse import urlsplit

from PIL import Image, ImageDraw

from console.tests.test_manual_saved_print_flow import CONSOLE_DIR, ORIGIN, app as app, browser as browser
from console.navigation import CONSOLE_NAVIGATION, NAVIGATION_GROUPS
from shared.identity_routes import console_permission


def _screenshot(page, name):
    if directory := os.getenv("DRIVER_SHOTS"):
        page.evaluate("document.fonts.ready")
        page.screenshot(path=Path(directory) / f"desk-{name}.png", animations="disabled")


def _publication(**updates):
    return {**dict(state="ready", day="2026-12-25", at="2026-12-25 13:02:21", message="",
                   redColor="#F76964", yellowColor="#FFFF00"), **updates}


def _sheet(rows):
    """Add explicit publication evidence to otherwise unrelated synthetic desk fixtures."""
    for index, row in enumerate(rows, 1):
        row.setdefault("published", not row.get("signed"))
        if not row["published"]:
            continue
        row.setdefault("sheetOrder", index)
        row.setdefault("signClass", "due")
        row.setdefault("sheetColor", "red")
        row.setdefault("dispatchable", not row.get("handover") and row["signClass"] in ("due", "exempt", "future"))
        row.setdefault("claimable", row["dispatchable"] and not row.get("driverId"))
        row.setdefault("sheetCells", [
            row["no"], row.get("due", ""), "", "", "", "", row.get("goods", ""), "纸箱",
            row["total"], row.get("address", ""), row.get("method", "派送"), row["arrived"],
        ])
    return rows


def _sample_image():
    # Only an artificial image is ever attached to these local browser fixtures.
    image = Image.new("RGB", (300, 164), "white")
    draw = ImageDraw.Draw(image)
    draw.rectangle((2, 2, 297, 161), outline="gray")
    draw.text((30, 55), "EXAMPLE CALL   09:11", fill="black")
    draw.text((30, 92), "NO ANSWER      SAMPLE", fill="black")
    buffer = BytesIO()
    image.save(buffer, "JPEG")
    return "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode()


def test_delivery_routes():
    assert console_permission("GET", "/dispatch/drivers/data") == "driver.delivery:view"
    assert console_permission("POST", "/dispatch/drivers/assign") == "driver.delivery:operate"
    assert console_permission("GET", "/dispatch") == "dispatch:view"


def test_driver_desk(app, browser):
    from playwright.sync_api import expect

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
        due="2026-12-14 16:00",
        r13=True,
        sheetOrder=1,
    )
    settled = dict(pay="0.00", cod="0.00", total=1, arrived=1, r13=True)
    calls = []
    automatic = False
    route_settings = dict(station=None, capacity=6)
    incomplete = False

    def serve(route):
        nonlocal automatic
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
                    rows=_sheet([
                        dict(settled, no="示例已签", due="2026-12-13 23:59", signed=True),
                        dict(settled, no="示例当日", due="2026-12-15 00:01", signed=False),
                        dict(settled, no="示例免责", due="2026-12-12 23:59", signed=False, signClass="exempt", sheetColor=""),
                        row,
                    ]),
                    signPublication=_publication(),
                    drivers=[dict(id=1, name="示例司机", bound=True)],
                    arrival="12-15 08:45",
                    r13="12-15 09:00",
                    reports=[dict(id=42, name="示例司机", tracking_number=row["no"], created_at="09:13",
                                  description="电话未接通", problem_type="联系不上收件人", owner_type="客户原因",
                                  state="review", driver_confirmed=False, guid="", attempt=0)],
                    automatic=automatic,
                    routeSettings=route_settings,
                )
            )
        if path.endswith("/contact-image/42"):
            return route.fulfill(json={"image": _sample_image()})
        if path.endswith("/history"):
            return route.fulfill(
                json={
                    "assignments": [dict(at="2026-12-25 09:00:01", driver="示例司机", actor="示例司机", action="claim", revision=2)],
                    "prints": [dict(at="2026-12-25 09:12:00", updatedAt="2026-12-25 09:13:00", driver="示例司机",
                                    revision=2, reprint=True, state="queued", reason=""),
                               dict(at="2026-12-25 09:01:00", updatedAt="2026-12-25 09:03:00", driver="示例司机",
                                    revision=2, reprint=False, state="failed", reason="未连接示例打印机")],
                    "events": [
                        dict(
                            id=42,
                            actor="示例司机",
                            action="contact",
                            detail="电话不通",
                            created_at="09:13",
                            tracking_number=row["no"],
                            hasImage=True,
                            problemType="联系不上收件人",
                            problemState="closed",
                            description="电话未接通",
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
        if path.endswith("/sign-thumb/mock-photo"):
            return route.fulfill(content_type="image/jpeg", body=base64.b64decode(_sample_image().split(",")[1]))
        if path.endswith("/proof/mock-photo"):
            return route.fulfill(json={"images": []})
        if path.endswith("/settings"):
            calls.append(route.request.post_data_json)
            automatic = calls[-1]["automatic"]
            route_settings.update(calls[-1]["routeSettings"])
            return route.fulfill(json={})
        if path.endswith(("/assign", "/retake", "/closeProblem")):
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
        # The backend's business day is authoritative even when the browser clock differs.
        desk_rows = page.locator("#dd-body tbody tr")
        expect(desk_rows).to_have_count(3)
        expect(desk_rows.first).to_contain_text(row["no"])
        expect(desk_rows.first.locator("td[data-label=规划应签收时间]")).to_have_text(row["due"])
        page.get_by_text("今日应签 2", exact=True).click()
        expect(desk_rows).to_have_count(2)
        expect(desk_rows.first).to_contain_text(row["no"])
        page.get_by_text("今日免责 1", exact=True).click()
        expect(desk_rows).to_have_count(1)
        expect(desk_rows).to_contain_text("示例免责")
        expect(page.locator("#dd-tabs")).not_to_contain_text("逾期")
        expect(page.locator("#dd-tabs")).to_contain_text("异常 0")
        _screenshot(page, "exempt")
        page.locator("[data-dd=settings]").first.click()
        expect(page.locator("#dd-warning")).to_have_count(0)
        expect(page.locator("#dd-general")).to_contain_text("除今日免责外均计入今日应签")
        expect(page.locator("#dd-auto")).to_have_value("0")
        expect(page.locator("#dd-confirm")).not_to_be_visible()
        expect(page.locator("#dd-capacity")).to_have_value("6")
        expect(page.locator("#dd-station-lng")).to_have_value("")
        page.locator("#dd-station-lng").fill("111.234567")
        page.locator("[data-dd=saveConfig]").click()
        expect(page.locator("#dd-error")).to_contain_text("一起填写")
        page.locator("#dd-station-lat").fill("27.234567")
        page.locator("#dd-capacity").fill("51")
        page.locator("[data-dd=saveConfig]").click()
        expect(page.locator("#dd-error")).to_contain_text("1 至 50")
        assert not calls
        page.locator("#dd-capacity").fill("3")
        with page.expect_response("**/dispatch/drivers/data"):
            page.locator("[data-dd=saveConfig]").click()
        page.locator("#dd-dialog").wait_for(state="hidden")
        assert calls.pop() == dict(automatic=False, confirm="",
                                   routeSettings=dict(station=dict(lng=111.234567, lat=27.234567), capacity=3))
        page.locator("[data-dd=settings]").first.click()
        expect(page.locator("#dd-capacity")).to_have_value("3")
        expect(page.locator("#dd-station-lng")).to_have_value("111.234567")
        for width, height in [(1440, 900), (390, 844), (320, 650), (667, 375), (720, 450)]:
            page.set_viewport_size(dict(width=width, height=height))
            assert page.locator("#dd-dialog").evaluate("el=>el.scrollWidth<=el.clientWidth")
            page.locator("#dd-dialog").evaluate("el=>el.scrollTop=el.scrollHeight")
            _screenshot(page, f"route-settings-{width}")
        page.set_viewport_size(dict(width=1440, height=900))
        page.locator("#dd-station-lat").fill("")
        page.locator("#dd-station-lng").fill("")
        with page.expect_response("**/dispatch/drivers/data"):
            page.locator("[data-dd=saveConfig]").click()
        page.locator("#dd-dialog").wait_for(state="hidden")
        assert calls.pop()["routeSettings"] == dict(station=None, capacity=3)
        page.locator("[data-dd=settings]").first.click()
        page.locator("#dd-auto").select_option("1")
        expect(page.locator("#dd-auto-info")).to_contain_text("开启后新上传的正常单")
        expect(page.locator("#dd-auto-info")).to_contain_text("异常单由办公室核实")
        expect(page.locator("#dd-confirm")).to_be_visible()
        page.locator("#dd-confirm").fill("确认")
        page.locator("[data-dd=saveConfig]").click()
        expect(page.locator("#dd-confirm-error")).to_contain_text("核对后启用")
        expect(page.locator("#dd-confirm")).to_be_focused()
        expect(page.locator("#dd-confirm")).to_have_attribute("aria-invalid", "true")
        assert not calls
        page.locator("#dd-auto").select_option("0")
        expect(page.locator("#dd-confirm")).not_to_be_visible()
        page.locator("#dd-auto").select_option("1")
        expect(page.locator("#dd-confirm")).to_have_value("")
        expect(page.locator("#dd-confirm-error")).to_be_empty()
        for width, height in [(1440, 900), (390, 844), (320, 650), (667, 375), (720, 450)]:
            page.set_viewport_size(dict(width=width, height=height))
            dialog = page.locator("#dd-dialog")
            dialog.evaluate("el=>el.scrollTop=0")
            assert dialog.evaluate("el=>el.scrollWidth<=el.clientWidth")
            _screenshot(page, f"automatic-{width}")
        page.set_viewport_size(dict(width=1440, height=900))
        page.locator("#dd-confirm").fill("核对后启用")
        with page.expect_response("**/dispatch/drivers/data"):
            page.locator("[data-dd=saveConfig]").click()
        expect(page.locator("#dd-sync")).to_contain_text("正常单自动提交")
        assert calls.pop() == dict(automatic=True, confirm="核对后启用",
                                   routeSettings=dict(station=None, capacity=3))
        page.locator("[data-dd=settings]").first.click()
        expect(page.locator("#dd-auto")).to_have_value("1")
        expect(page.locator("#dd-confirm")).not_to_be_visible()
        page.locator("#dd-auto").select_option("0")
        with page.expect_response("**/dispatch/drivers/data"):
            page.locator("[data-dd=saveConfig]").click()
        expect(page.locator("#dd-sync")).to_contain_text("试跑核对")
        assert calls.pop() == dict(automatic=False, confirm="",
                                   routeSettings=dict(station=None, capacity=3))
        page.get_by_text("司机问题件 1", exact=True).click()
        page.get_by_text("核对详情", exact=True).click()
        page.get_by_alt_text("待核对的通话截图").wait_for()
        expect(page.locator(".dd-report")).to_contain_text("客户原因")
        expect(page.locator("#dd-ownerType,[data-dd=publishProblem],[data-dd=verifyProblem]")).to_have_count(0)
        page.locator("[data-dd=closeProblem]").click()
        assert not calls
        page.get_by_text("确认结束", exact=True).click()
        page.locator("#dd-dialog").wait_for(state="hidden")
        assert calls.pop() == dict(eventId=42, no=row["no"], attempt=0)
        page.get_by_text("待收款 1", exact=True).click()
        expect(desk_rows).to_have_count(1)
        expect(desk_rows.locator(".dd-amount")).to_have_text("代收 ¥120.00")
        page.get_by_text("本单拨号 3 次").wait_for()
        page.get_by_text("操作与拨号记录").click()
        page.get_by_text("示例司机 · 点击 2 次").wait_for()
        expect(page.locator("#dd-content")).to_contain_text("联系不上收件人 · 已结束")
        page.keyboard.press("Escape")
        page.get_by_text("查看详情").click()
        page.get_by_text("本单拨号记录").wait_for()
        for label in ("接单与改派记录", "接单 · 示例司机", "2026-12-25 09:00:01", "打印记录 · 2 次申请",
                      "补打 · 示例司机 · 打印机已接收", "首打 · 示例司机 · 打印失败", "未连接示例打印机"):
            expect(page.locator("#dd-content")).to_contain_text(label)
        _screenshot(page, "claim-print-history")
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
        page.get_by_text("查看详情", exact=True).click()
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


def test_driver_problem_reports(app, browser):
    """A retry may only reference the already confirmed event and its immutable synthetic screenshot."""
    from playwright.sync_api import expect

    report = dict(
        id=72, name="示例司机", tracking_number="R00000003147", created_at="09:13",
        description="客户要求延迟至次日派送。<示例说明>", problem_type="客户要求延迟派送", owner_type="客户原因",
        state="failed", driver_confirmed=1, guid="", attempt=3, reason="融辉已拒绝本次登记，请办公室核对",
    )
    published = []
    can_publish = True
    invalid_photo = False
    write_error = False
    errors = []

    def serve(route):
        path = urlsplit(route.request.url).path
        if path.startswith("/static/"):
            file = CONSOLE_DIR / path[1:]
            if file.is_file():
                return route.fulfill(path=file)
        if path == "/dispatch/drivers":
            document = app.template_env.get_template("driver_delivery.html").render(
                app_title="博益", can_edit=True, superuser=False, can_publish=can_publish,
                console_navigation=CONSOLE_NAVIGATION, navigation_groups=NAVIGATION_GROUPS,
            )
            return route.fulfill(content_type="text/html", body=document)
        if path.endswith("/data"):
            return route.fulfill(json=dict(
                rows=[], drivers=[], automatic=False, arrival="12-15 08:45", r13="12-15 09:00",
                reports=[report],
            ))
        if path.endswith("/contact-image/72"):
            if invalid_photo:
                return route.fulfill(status=404, json={"error": "没有这张通话截图"})
            return route.fulfill(json={"image": _sample_image()})
        if path.endswith(("/publishProblem", "/verifyProblem", "/closeProblem")):
            published.append((path.rsplit("/", 1)[-1], route.request.post_data_json))
            if write_error:
                return route.fulfill(status=409, json={"error": "问题件已变化"})
            return route.fulfill(json={})
        if path.endswith("/history"):
            return route.fulfill(json={"events": [
                dict(actor="办公室", action="problem_result", detail="问题件和截图已核实",
                     tracking_number=report["tracking_number"], created_at="09:16"),
                dict(actor="示例司机", action="contact", detail="改天送", problemType=report["problem_type"],
                     problemState="verified", description=report["description"],
                     tracking_number=report["tracking_number"], created_at="09:13"),
            ]})
        return route.fulfill(status=404)

    with browser.new_context(viewport={"width": 1440, "height": 900}, reduced_motion="reduce") as context:
        context.route("**/*", serve)
        page = context.new_page()
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.set_default_timeout(5000)
        dialog = page.locator("#dd-dialog")
        retry = dialog.locator("[data-dd=publishProblem]")
        verify = dialog.locator("[data-dd=verifyProblem]")
        close = dialog.locator("[data-dd=closeProblem]")

        def show():
            page.goto(ORIGIN + "/dispatch/drivers")
            page.locator("[data-dd=reports]").click()
            page.locator("[data-dd=report]").click()
            if invalid_photo:
                expect(dialog).to_contain_text("读取通话截图失败")
            else:
                expect(dialog.get_by_alt_text("待核对的通话截图")).to_be_visible()
            expect(dialog.locator("input,textarea,select")).to_have_count(0)

        def check_fit(width):
            assert page.evaluate("document.body.scrollWidth<=innerWidth")
            assert dialog.evaluate("box=>box.scrollWidth<=box.clientWidth")
            if width <= 767:
                assert page.locator("#dd-tabs button").evaluate_all(
                    "items=>items.length>0&&items.every(el=>el.offsetWidth>=44&&el.offsetHeight>=44)"
                )
                assert page.locator("dialog[open] button").evaluate_all("""items=>items.every(el=>{
                    const b=el.getBoundingClientRect();
                    return b.width>=44 && b.height>=44 && b.x>=0 && b.right<=innerWidth;
                })""")

        show()
        expect(dialog).to_contain_text("融辉归属　客户原因")
        expect(dialog).to_contain_text("失败原因　融辉已拒绝本次登记")
        expect(dialog).to_contain_text("<示例说明>")
        expect(verify).to_have_count(0)
        expect(close).to_be_visible()
        for width, height in [(1440, 900), (390, 844), (320, 650), (667, 375), (720, 450)]:
            page.set_viewport_size(dict(width=width, height=height))
            retry.scroll_into_view_if_needed()
            check_fit(width)
            _screenshot(page, f"problem-failed-{width}")
            retry.click()
            confirm = page.locator(".bf-confirm")
            expect(confirm).to_contain_text("同一张截图")
            expect(confirm).to_contain_text(report["tracking_number"])
            check_fit(width)
            _screenshot(page, f"problem-confirm-{width}")
            page.keyboard.press("Escape")
            expect(confirm).to_have_count(0)
            expect(retry).to_be_focused()
            assert not published
        retry.click()
        page.get_by_text("确认重试", exact=True).click()
        expect(dialog).not_to_be_visible()
        payload = dict(eventId=72, no=report["tracking_number"], attempt=3)
        assert published == [("publishProblem", payload)]
        assert type(published[0][1]["eventId"]) is int and type(published[0][1]["attempt"]) is int

        page.set_viewport_size(dict(width=390, height=844))
        report.update(state="unknown", reason="截图上传未确认，请办公室核对，未重传")
        show()
        expect(retry).to_have_count(0)
        expect(close).to_have_count(0)
        expect(verify).to_be_visible()
        _screenshot(page, "problem-unknown")
        verify.click()
        expect(dialog).not_to_be_visible()
        assert published.pop() == ("verifyProblem", payload)

        for state in ("ready", "sending", "verify"):
            report.update(state=state, reason="")
            show()
            expect(dialog.locator(".dd-actions button")).to_have_count(0)
        report.update(state="failed", driver_confirmed=False, reason="示例失败")
        show()
        expect(retry).to_have_count(0)
        report.update(driver_confirmed=True, guid="synthetic-existing-record")
        show()
        expect(retry).to_have_count(0)
        expect(dialog).not_to_contain_text(report["guid"])
        report.update(guid="")
        invalid_photo = True
        show()
        expect(retry).to_have_count(0)
        invalid_photo = False
        write_error = True
        show()
        retry.click()
        page.get_by_text("确认重试", exact=True).click()
        expect(dialog.locator("#dd-error")).to_contain_text("问题件已变化")
        expect(retry).to_have_count(0)
        assert published == [("publishProblem", payload)] * 2

        can_publish = False
        for state in ("review", "failed", "unknown"):
            report["state"] = state
            show()
            expect(dialog.locator(".dd-actions button")).to_have_count(0)
        _screenshot(page, "problem-readonly")
        page.keyboard.press("Escape")
        page.locator("[data-dd=log]").first.click()
        expect(dialog).to_contain_text("问题件回查 问题件和截图已核实")
        expect(dialog).to_contain_text("客户要求延迟派送 · 融辉已核实")
        _screenshot(page, "problem-history")
        assert not errors
