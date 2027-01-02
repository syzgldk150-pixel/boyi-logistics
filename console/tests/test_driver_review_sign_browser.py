"""The office can inspect a driver original before confirming exactly one delivery."""
from base64 import b64encode
from urllib.parse import urlsplit

from console.navigation import CONSOLE_NAVIGATION, NAVIGATION_GROUPS
from console.tests.test_driver_delivery import _publication, _screenshot, _sheet
from console.tests.test_driver_delivery_list_browser import _sign_jpeg
from console.tests.test_manual_saved_print_flow import CONSOLE_DIR, ORIGIN, app as app, browser as browser


def test_driver_review_sign_and_photo_close(app, browser):
    from playwright.sync_api import expect

    no = "R00000000003"
    row = dict(no=no, date="2026-12-22", goods="示例配件", recipient="示例收件人", address="示例物流园",
               name="示例司机", driverId=1, arrived=2, total=2, dialCount=0, due="2026-12-25 23:59",
               pay="0", cod="0", print="queued", version=4, receipt=False, method="派送",
               proofId="a"*32, proofState="review", proof=True, canReviewSign=True, reason="条码待核")
    calls = []
    can_edit = True
    fail = True
    missing = False
    photo = _sign_jpeg()

    def respond(route):
        req = route.request
        path = urlsplit(req.url).path
        if path.startswith("/static/") and (file := CONSOLE_DIR / path[1:]).is_file():
            return route.fulfill(path=file)
        if path == "/dispatch/drivers":
            doc = app.template_env.get_template("driver_delivery.html").render(
                app_title="博益", can_edit=can_edit, superuser=False,
                console_navigation=CONSOLE_NAVIGATION, navigation_groups=NAVIGATION_GROUPS,
            )
            return route.fulfill(content_type="text/html", body=doc)
        if path == "/dispatch/drivers/data":
            return route.fulfill(json=dict(
                rows=_sheet([row]), signPublication=_publication(), drivers=[dict(id=1, name=row["name"])],
                automatic=True, arrival="2026-12-23 08:50:00", r13="2026-12-24 07:00:00",
            ))
        if path.startswith(("/dispatch/drivers/sign-thumb/", "/dispatch/drivers/sign-photo/")):
            return route.fulfill(content_type="image/jpeg", body=photo)
        if path == "/dispatch/drivers/proof/" + row["proofId"]:
            return route.fulfill(json=dict(images=[] if missing else ["data:image/jpeg;base64," + b64encode(photo).decode()],
                                           photoVersion="b"*64))
        if path == "/dispatch/drivers/history":
            events = [dict(actor="示例司机", action="proof", tracking_number=no, detail="review", id=i) for i in range(15)]
            return route.fulfill(json=dict(dials=[], events=events))
        if req.method == "POST":
            calls.append((path, req.post_data_json))
            if fail:
                return route.abort("failed")
            row.update(canReviewSign=False, proofState="ready", reason="")
            return route.fulfill(json={"state": "ready", "no": no})
        return route.fulfill(status=404)

    with browser.new_context(viewport={"width": 1440, "height": 900}, reduced_motion="reduce") as context:
        context.route("**/*", respond)
        page = context.new_page()
        page.set_default_timeout(5000)
        page.goto(ORIGIN + "/dispatch/drivers")
        dialog = page.locator("#dd-dialog")
        close = dialog.get_by_role("button", name="关闭", exact=True)
        thumb = page.locator('#dd-body [data-dd="sign"]')
        detail = page.locator('#dd-body [data-dd="detail"]').first
        approve = dialog.get_by_role("button", name="复核并提交融辉")
        confirm = page.locator(".bf-confirm")
        page.locator("#dd-tabs").get_by_text("异常 1", exact=True).click()
        for width, height in ((1440, 900), (390, 844), (320, 650), (667, 375), (720, 450)):
            page.set_viewport_size({"width": width, "height": height})
            thumb.click()
            expect(dialog.locator(".dd-photo-view img")).to_be_visible()
            expect(close).to_be_in_viewport(ratio=1)
            assert dialog.evaluate("d=>d.scrollWidth<=d.clientWidth")
            _screenshot(page, f"review-preview-{width}")
            dialog.get_by_text("复核签收", exact=True).click()
            expect(approve).to_be_visible()
            expect(dialog.locator(".dd-original")).to_be_visible()
            body = page.locator("#dd-content")
            assert body.evaluate("el=>el.scrollWidth<=el.clientWidth")
            body.focus()
            expect(body).to_be_focused()
            page.keyboard.press("End")
            page.wait_for_function("document.getElementById('dd-content').scrollTop > 0")
            expect(close).to_be_in_viewport(ratio=1)
            assert close.evaluate("b=>b.offsetHeight>=44 && b.offsetWidth>=44")
            approve.scroll_into_view_if_needed()
            _screenshot(page, f"review-action-{width}")
            approve.click()
            expect(confirm).to_contain_text(no)
            expect(confirm).to_contain_text("2 件")
            _screenshot(page, f"review-confirm-{width}")
            confirm.get_by_text("取消", exact=True).click()
            expect(approve).to_be_focused()
            close.click()
            expect(dialog).not_to_be_visible()
            expect(thumb).to_be_focused()
            assert not calls

        missing = True
        detail.click()
        approve.click()
        expect(page.locator("#dd-error")).to_contain_text("原图未加载完整")
        assert not calls
        page.keyboard.press("Escape")
        missing = False
        detail.click()
        approve.click()
        confirm.get_by_text("确认提交融辉", exact=True).click()
        expect(dialog).to_contain_text("勿重复提交")
        expect(approve).to_have_count(0)
        expected = ("/dispatch/drivers/review-sign", dict(no=no, version=4, proofId="a"*32, photoVersion="b"*64,
                                                          total=2, receipt=False, confirmed=True))
        assert calls == [expected]
        _screenshot(page, "review-offline")
        close.click()
        can_edit = False
        page.reload()
        detail.click()
        expect(dialog.locator(".dd-original")).to_be_visible()
        expect(approve).to_have_count(0)
        close.click()
        can_edit = True
        fail = False
        page.reload()
        detail.click()
        approve.click()
        confirm.get_by_text("确认提交融辉", exact=True).click()
        expect(dialog).not_to_be_visible()
        expect(page.get_by_text("复核已受理", exact=False)).to_be_visible()
        expect(page.locator("#dd-tabs")).to_contain_text("异常 0")
        assert calls == [expected, expected]
        detail.click()
        expect(dialog.locator(".dd-original")).to_be_visible()
        expect(approve).to_have_count(0)
        close.click()
