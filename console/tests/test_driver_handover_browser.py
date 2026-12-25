"""Cross-day delivery review, entirely local browser requests with fictional waybills."""

from base64 import b64encode
from urllib.parse import urlsplit

from console.navigation import CONSOLE_NAVIGATION, NAVIGATION_GROUPS
from console.tests.test_driver_delivery import _publication, _screenshot, _sheet
from console.tests.test_driver_delivery_list_browser import _sign_jpeg
from console.tests.test_manual_saved_print_flow import CONSOLE_DIR, ORIGIN, app as app, browser as browser


def test_cross_day_review_is_separate_and_guarded(app, browser):
    from playwright.sync_api import expect

    base = dict(
        date="2026-12-20", claimedDay="2026-12-23", goods="示例配件", recipient="陈先生", address="示例园区二号库",
        name="示例司机", driverId=1, arrived=3, total=3, dialCount=1, due="2026-12-23 23:59",
        pay="0", cod="0", print="queued", version=4, handover="unknown", handoverReason="手机离线，送达情况不明",
        canReturn=True, receipt=False, method="派送",
    )
    offline = dict(base, no="R00000000001", issue="客户要求延迟派送")
    delivered = dict(base, no="R00000000002", handover="delivered", handoverReason="已补传签收照，请办公室核实",
                     proofId="signed-sample", proofState="review", proof=True, canReturn=False)
    blocked = dict(base, no="R00000000003", canReturn=False, handoverReason="待核对 <运单>", retakeReason="请核实签名")
    ordinary = dict(base, no="R00000000004", handover="", proof=True, signed=True,
                    proofId="receipt-sample", receiptReviewOnly=True, proofState="review")
    rows = [offline, delivered, blocked, ordinary]
    calls = []
    can_edit = True
    stale = False
    bad_history = False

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
                rows=_sheet(rows), signPublication=_publication(), drivers=[dict(id=1, name=base["name"])], automatic=True,
                arrival="2026-12-23 08:50:00", r13="2026-12-24 07:00:00",
            ))
        if path.startswith("/dispatch/drivers/sign-thumb/"):
            return route.fulfill(content_type="image/jpeg", body=_sign_jpeg())
        if path == "/dispatch/drivers/proof/signed-sample":
            return route.fulfill(json=dict(images=["data:image/jpeg;base64," + b64encode(_sign_jpeg()).decode()]))
        if path == "/dispatch/drivers/history":
            if bad_history:
                return route.fulfill(status=503, json={"error": "记录读取失败"})
            return route.fulfill(json=dict(dials=[], events=[
                dict(actor="示例司机", action="contact", tracking_number=offline["no"], id=1,
                     problemType="客户要求延迟派送", problemState="verified", description="客户约次日送达"),
                dict(actor="系统", action="handover", tracking_number=offline["no"], detail="移交办公室", id=2),
            ]))
        if req.method == "POST":
            calls.append((path, req.post_data_json))
            if stale:
                return route.fulfill(status=409, json={"error": "运单状态已变化"})
            if req.post_data_json.get("decision") == "return":
                offline.update(handover="", driverId=None, name="", issue="", canReturn=False, dispatchable=True, claimable=True)
            if req.post_data_json.get("decision") == "delivered":
                blocked.update(handover="delivered", handoverReason="办公室已确认送达")
            return route.fulfill(json={"ok": True})
        return route.fulfill(status=404)

    with browser.new_context(viewport={"width": 1440, "height": 900}, reduced_motion="reduce") as context:
        context.route("**/*", respond)
        page = context.new_page()
        page.set_default_timeout(4500)
        page.goto(ORIGIN + "/dispatch/drivers")
        tabs = page.locator("#dd-tabs")
        expect(tabs.get_by_text("派送中 0", exact=True)).to_be_visible()
        expect(tabs.get_by_text("待接单 0", exact=True)).to_be_visible()
        tabs.get_by_text("异常 3", exact=True).click()
        filters = page.locator("#dd-exceptions")
        for kind in ("司机上报", "需重拍", "待核照片"):
            expect(filters.get_by_text(kind + " 0", exact=True)).to_be_visible()
        filters.get_by_text("跨天待核 3", exact=True).click()
        numbers = page.locator("#dd-body td.dd-bill span")
        expect(numbers).to_have_text([r["no"] for r in rows[:3]])
        expect(page.locator("#dd-body .dd-progress small")).to_have_text(["送达待确认", "已送未签", "送达待确认"])
        details = page.locator("#dd-body [data-dd=detail]")
        box = page.locator("#dd-dialog")
        panel = page.locator(".dd-handover")
        confirm = page.locator(".bf-confirm")
        for width, height in ((1440, 900), (390, 844), (320, 650), (667, 375), (720, 450)):
            page.set_viewport_size({"width": width, "height": height})
            _screenshot(page, f"handover-list-{width}")
            details.first.click()
            expect(panel).to_contain_text("缺签收照")
            expect(box).to_contain_text("2026-12-23 接单")
            expect(box).to_contain_text("手机离线")
            expect(box).to_contain_text("客户约次日送达")
            expect(box.locator("[data-dd=transfer], [data-dd=resolve], [data-dd=askRetake]")).to_have_count(0)
            assert box.evaluate("b=>b.scrollWidth<=b.clientWidth")
            if width < 768:
                assert panel.locator("button").evaluate_all("xs=>xs.every(b=>b.offsetHeight>=44 && b.offsetWidth>=44)")
            _screenshot(page, f"handover-dialog-{width}")
            panel.get_by_text("未送达，退回待接单").click()
            expect(confirm).to_contain_text(offline["no"])
            _screenshot(page, f"handover-return-{width}")
            confirm.get_by_text("取消", exact=True).click()
            page.keyboard.press("Escape")
            expect(details.first).to_be_focused()
            assert not calls
        page.set_viewport_size({"width": 1440, "height": 900})
        details.first.click()
        panel.get_by_text("只回查融辉").click()
        expect(box).not_to_be_visible()
        assert calls.pop() == ("/dispatch/drivers/handover", dict(no=offline["no"], version=4, proofId=None,
                                                                handover="unknown", decision="verify"))
        details.nth(1).click()
        expect(panel).to_contain_text("已上传签收照")
        expect(box.get_by_alt_text("签收单")).to_be_visible()
        expect(panel.locator("button")).to_have_count(1)
        _screenshot(page, "handover-photo")
        panel.get_by_text("只回查融辉").click()
        expect(box).not_to_be_visible()
        assert calls.pop() == ("/dispatch/drivers/verify", dict(no=delivered["no"], version=4, proofId="signed-sample"))
        details.nth(2).click()
        expect(panel).to_contain_text("待核对 <运单>")
        expect(panel.locator("[data-no=return]")).to_have_count(0)
        panel.get_by_text("确认已送达").click()
        expect(confirm).to_contain_text("不会提交融辉签收")
        _screenshot(page, "handover-confirm-delivered")
        confirm.get_by_text("确认已送达", exact=True).click()
        expect(box).not_to_be_visible()
        assert calls.pop() == ("/dispatch/drivers/handover", dict(no=blocked["no"], version=4, proofId=None,
                                                                handover="unknown", decision="delivered"))
        expect(page.locator("#dd-body .dd-progress small").last).to_have_text("已送未签")
        details.nth(2).click()
        expect(panel).to_contain_text("缺签收照")
        expect(panel.locator("button")).to_have_text(["只回查融辉"])
        _screenshot(page, "handover-without-proof")
        page.keyboard.press("Escape")
        stale = True
        page.set_viewport_size({"width": 390, "height": 680})
        details.first.click()
        panel.get_by_text("未送达，退回待接单").click()
        confirm.get_by_text("退回待接单", exact=True).click()
        expect(panel.get_by_role("alert")).to_contain_text("运单状态已变化")
        expect(panel.get_by_role("alert")).to_be_focused()
        expect(panel.get_by_role("alert")).to_be_in_viewport()
        expect(panel.locator("button")).to_have_count(0)
        _screenshot(page, "handover-stale")
        assert len(calls) == 1
        calls.clear()
        page.keyboard.press("Escape")
        stale = False
        details.first.click()
        panel.get_by_text("未送达，退回待接单").click()
        confirm.get_by_text("退回待接单", exact=True).click()
        expect(box).not_to_be_visible()
        expect(tabs.get_by_text("待接单 1", exact=True)).to_be_visible()
        expect(filters.get_by_text("跨天待核 2", exact=True)).to_have_attribute("aria-pressed", "true")
        assert calls.pop() == ("/dispatch/drivers/handover", dict(no=offline["no"], version=4, proofId=None,
                                                                handover="unknown", decision="return"))
        bad_history = True
        details.first.click()
        expect(page.locator("#dd-error")).to_contain_text("记录读取失败")
        expect(box.locator("[data-dd=handover]")).to_have_count(0)
        expect(box.locator("[role=status]")).to_have_count(0)
        page.keyboard.press("Escape")
        bad_history = False
        can_edit = False
        page.reload()
        tabs.get_by_text("异常 2", exact=True).click()
        details.first.click()
        expect(panel).to_contain_text("跨天待核")
        expect(panel.locator("button")).to_have_count(0)
        _screenshot(page, "handover-read-only")
        assert not calls
