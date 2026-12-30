"""Current driver issues and manual photo work only, using synthetic station data."""

from urllib.parse import urlsplit

from console.navigation import CONSOLE_NAVIGATION, NAVIGATION_GROUPS
from console.tests.test_driver_delivery import _publication, _screenshot, _sheet
from console.tests.test_driver_delivery_list_browser import _sign_jpeg
from console.tests.test_manual_saved_print_flow import CONSOLE_DIR, ORIGIN, app as app, browser as browser


def test_exception_groups_are_scoped_to_driver_and_photo_work(app, browser):
    from playwright.sync_api import expect

    doc = app.template_env.get_template("driver_delivery.html").render(
        app_title="博益", can_edit=True, superuser=True,
        console_navigation=CONSOLE_NAVIGATION, navigation_groups=NAVIGATION_GROUPS,
    )
    base = dict(date="2026-12-23", goods="五金配件", address="示例路 18 号", arrived=4, total=4, dialCount=1,
                name="示例司机", driverId=1, print="queued", r13=True, due="2026-12-23 23:59", pay="0", cod="0")
    items = [
        dict(issue="联系不上", print="failed", printReason="打印服务未配置"),
        dict(proofState="retake", retakeReason="签名未拍全"),
        dict(proofState="review", proofId="review", reason="条码待核、回单号待核"),
        dict(proofState="unknown", proofId="unknown", driverId=2, name="示例司机乙"),
        dict(proofState="pilot", proofId="pilot"),
        dict(print="failed", printReason="门店打印服务未配置"),
        dict(print="unknown", printReason="请核对出纸"),
        dict(print="", arrived=3, pay="10"),
        dict(print="waiting", reason="普通说明"),
        dict(proofState="review", proofId="receipt", proof=True, receiptReviewOnly=True, reason="回单号待核"),
        dict(proofState="signed", proofId="signed", signed=True, issue="已处理"),
        *[dict(proofState=s, proofId=s) for s in ("checked", "ready", "sending", "verify")],
    ]
    rows = [dict(base, **item, no=f"R{i:011d}") for i, item in enumerate(items, 1)]
    broken = False

    def respond(route):
        assert route.request.method == "GET"
        path = urlsplit(route.request.url).path
        if path.startswith("/static/"):
            file = CONSOLE_DIR / path[1:]
            if file.is_file():
                return route.fulfill(path=file)
        if path == "/dispatch/drivers":
            return route.fulfill(content_type="text/html", body=doc)
        if path == "/dispatch/drivers/history":
            return route.fulfill(json=dict(events=[], dials=[]))
        if path.startswith("/dispatch/drivers/receipt-thumb/"):
            return route.fulfill(content_type="image/jpeg", body=_sign_jpeg(receipt=True))
        if path.startswith("/dispatch/drivers/sign-thumb/"):
            return route.fulfill(content_type="image/jpeg", body=_sign_jpeg())
        if path == "/dispatch/drivers/proof/review":
            return route.fulfill(json=dict(images=[]))
        if path == "/dispatch/drivers/data":
            if broken:
                return route.fulfill(status=503, json={"error": "模拟读取中断"})
            return route.fulfill(json=dict(
                rows=_sheet(rows), signPublication=_publication(), drivers=[dict(id=1, name="示例司机"), dict(id=2, name="示例司机乙")],
                arrival="2026-12-23 08:50:00", r13="2026-12-23 14:00:00", automatic=True,
            ))
        return route.fulfill(status=404)

    with browser.new_context(viewport={"width": 1440, "height": 900}) as context:
        context.route("**/*", respond)
        page = context.new_page()
        page.set_default_timeout(5000)
        page.goto(ORIGIN + "/dispatch/drivers")
        tabs = page.locator("#dd-tabs")
        secondary = page.get_by_role("group", name="异常类型")
        numbers = page.locator("#dd-body td.dd-bill span")
        expect(tabs).not_to_contain_text("需重拍")
        expect(tabs).not_to_contain_text("待核照片")
        expect(secondary).not_to_be_visible()
        expect(tabs).not_to_contain_text("打印异常")
        expect(page.locator("#dd-body button.dd-waybill")).to_have_count(len(rows) - 1)
        tabs.get_by_text("异常 5", exact=True).click()
        expect(numbers).to_have_text([r["no"] for r in rows[:5]])
        _screenshot(page, "exceptions-1440")
        secondary.get_by_text("司机上报 1", exact=True).click()
        expect(numbers).to_have_text(rows[0]["no"])
        secondary.get_by_text("需重拍 1", exact=True).click()
        expect(numbers).to_have_text(rows[1]["no"])
        secondary.get_by_text("待核照片 3", exact=True).click()
        expect(numbers).to_have_count(3)
        expect(secondary.locator("[aria-pressed=true]")).to_be_focused()
        page.locator("#dd-filter select").select_option("1")
        expect(tabs.get_by_text("异常 4", exact=True)).to_be_visible()
        expect(numbers).to_have_count(2)
        page.locator("#dd-filter input").fill(rows[2]["no"])
        expect(numbers).to_have_text(rows[2]["no"])
        for w in [390, 320, 667, 720]:
            page.set_viewport_size({"width": w, "height": 844 if w < 600 else 375})
            _screenshot(page, f"exceptions-{w}")
            assert page.evaluate("document.body.scrollWidth<=innerWidth")
            assert secondary.locator("button").evaluate_all("items=>items.every(b=>b.offsetHeight>=44)")
        tabs.get_by_text("全部 1", exact=True).click()
        expect(secondary).not_to_be_visible()
        tabs.get_by_text("异常 1", exact=True).click()
        expect(secondary.get_by_text("全部异常 1", exact=True)).to_have_attribute("aria-pressed", "true")
        # A track alone cannot resolve pending verification of the signature photo.
        rows[2].update(signed=True, proof=True, proofState="unknown", receipt=True, hasReceipt=True, receiptSent=False)
        page.locator("#dd-filter button").click()
        expect(secondary.get_by_text("待核照片 1", exact=True)).to_be_visible()
        expect(tabs.get_by_text("已签收 1", exact=True)).to_be_visible()
        progress = page.locator("#dd-body td.dd-progress")
        expect(progress.locator("span")).to_have_text("已签收")
        expect(progress.locator("small")).to_have_text("签收照待核")
        # Once only the receipt needs checking, leave the exception queue and preserve office access.
        rows[2].update(receiptReviewOnly=True, reason="请核对融辉轨迹、签收照和回单，未重提")
        page.locator("#dd-filter button").click()
        expect(tabs.get_by_text("异常 0", exact=True)).to_be_visible()
        expect(numbers).to_have_count(0)
        tabs.get_by_text("已签收 1", exact=True).click()
        expect(progress.locator("small")).to_have_text("回单待核")
        page.set_viewport_size({"width": 1440, "height": 900})
        expect(page.locator("td.dd-receipt img")).to_have_count(1)
        _screenshot(page, "signed-receipt-pending")
        page.get_by_role("button", name="查看详情", exact=True).click()
        expect(page.get_by_text("回单由办公室单独核实。")).to_be_visible()
        expect(page.get_by_role("button", name="只回查融辉")).to_be_visible()
        expect(page.get_by_role("button", name="要求重拍")).to_have_count(0)
        page.keyboard.press("Escape")
        rows[2].update(proofState="signed", receiptSent=True, receiptReviewOnly=False, reason="")
        page.locator("#dd-filter button").click()
        expect(tabs.get_by_text("异常 0", exact=True)).to_be_visible()
        expect(progress.locator("small")).to_have_count(0)
        broken = True
        page.locator("#dd-filter button").click()
        expect(page.locator("#dd-sync")).to_contain_text("读取失败")
        expect(secondary).not_to_be_visible()
        expect(tabs.locator("button")).to_have_count(0)


def test_arrival_reports_before_sheet_and_after_release(app, browser):
    from playwright.sync_api import expect

    editable = True
    row = dict(no="R00000006832", goods="办公桌配件", address="示例大道 23 号", arrived=3, total=5, driverId=1,
               name="示例司机", scanClaim=True, physicalConfirmed=True, arrivalReview=True, published=False,
               pay="30", cod="0", dialCount=1)
    base = dict(name="示例司机", driverId=1, total=5, reportedAt="2026-12-30 09:08:21", recheckedAt="")
    reports = [
        dict(base, id=21, no=row["no"], code=row["no"] + "0001", arrived=3, active=True),
        dict(base, id=25, no="2000000102", code="20000001020002", arrived=None, active=False),
    ]
    attempts, written = [], []

    def respond(route):
        path = urlsplit(route.request.url).path
        if path.startswith("/static/"):
            file = CONSOLE_DIR / path[1:]
            if file.is_file():
                return route.fulfill(path=file)
        if path == "/dispatch/drivers":
            doc = app.template_env.get_template("driver_delivery.html").render(
                app_title="博益", can_edit=editable, superuser=False,
                console_navigation=CONSOLE_NAVIGATION, navigation_groups=NAVIGATION_GROUPS,
            )
            return route.fulfill(content_type="text/html", body=doc)
        if path == "/dispatch/drivers/data":
            return route.fulfill(json=dict(
                rows=[row], signPublication=_publication(state="syncing", message="正在同步应签明细"),
                drivers=[dict(id=1, name="示例司机")], arrival="尚无成功快照", r13="未同步",
                automatic=True, arrivalReports=reports,
            ))
        if path == "/dispatch/drivers/arrival-recheck":
            assert editable and route.request.method == "POST"
            attempts.append(route.request.post_data_json)
            if len(attempts) == 2:
                return route.fulfill(status=503, json=dict(error="融辉暂不可用"))
            return route.fulfill(json=dict(total=5, arrived=0 if len(attempts) == 1 else 5,
                                           checkedAt="2026-12-30 09:18:03"))
        if path == "/dispatch/drivers/arrival-close":
            assert editable and route.request.method == "POST"
            written.append(route.request.post_data_json)
            reports.pop(0)
            return route.fulfill(json=dict(closed=True))
        return route.fulfill(status=404)

    with browser.new_context(viewport={"width": 1440, "height": 900}) as context:
        context.route("**/*", respond)
        page = context.new_page()
        page.set_default_timeout(5000)
        page.goto(ORIGIN + "/dispatch/drivers")
        tabs = page.locator("#dd-tabs")
        expect(tabs.get_by_text("派送中 1", exact=True)).to_be_visible()
        tabs.get_by_text("异常 2", exact=True).click()
        page.get_by_role("button", name="到货件数异常 2").click()
        expect(page.locator("#dd-body tbody tr")).to_have_count(2)
        _screenshot(page, "arrivals-1440")
        page.locator("#dd-filter input").fill(reports[0]["code"])
        expect(page.locator("#dd-body tbody tr")).to_have_count(1)
        for width in (320, 390):
            page.set_viewport_size(dict(width=width, height=844))
            actions = page.locator("#dd-body td.dd-action button")
            expect(actions).to_have_count(2)
            assert actions.evaluate_all("""buttons=>{
                const [a,b] = buttons.map(el=>el.getBoundingClientRect());
                return a.height>=44 && b.height>=44 && (b.left-a.right>=12 || b.top>=a.bottom)
                    && document.documentElement.scrollWidth<=innerWidth;
            }""")
            _screenshot(page, f"arrivals-list-{width}")
        page.set_viewport_size(dict(width=1440, height=900))
        page.get_by_role("button", name="核实到货").click()
        box = page.get_by_role("dialog")
        expect(box).to_contain_text("示例司机 · 确认点齐 5 件")
        expect(box).to_contain_text("已到 3 / 5 件")
        expect(box).to_contain_text(reports[0]["code"])
        close = box.get_by_role("button", name="确认处理完成")
        refresh = box.get_by_role("button", name="重新查询")
        expect(close).to_be_disabled()
        box.get_by_role("textbox").fill("已在融辉核实并补扫")
        refresh.click()
        expect(box).to_contain_text("已到 0 / 5 件")
        expect(close).to_be_disabled()
        refresh.click()
        expect(box.get_by_role("alert")).to_contain_text("融辉暂不可用")
        expect(close).to_be_disabled()
        refresh.click()
        expect(close).to_be_enabled()
        expect(box).to_contain_text("件数一致")
        for width, height in [(1440, 900), (720, 450), (390, 844), (320, 568), (667, 375)]:
            page.set_viewport_size(dict(width=width, height=height))
            _screenshot(page, f"arrivals-check-{width}")
            assert box.evaluate("el=>el.scrollWidth<=el.clientWidth")
        close.click()
        expect(box).not_to_be_visible()
        expect(tabs.get_by_text("异常 0", exact=True)).to_be_visible()
        assert attempts == [dict(no=row["no"], id=21)] * 3
        assert written == [dict(no=row["no"], id=21, note="已在融辉核实并补扫")]
        page.locator("#dd-filter input").fill("")
        expect(page.locator("#dd-body tbody tr")).to_have_count(1)
        editable = False
        page.reload()
        tabs.get_by_text("异常 1", exact=True).click()
        page.get_by_role("button", name="核实到货").click()
        expect(box).to_contain_text("原派送任务已变更")
        expect(box).to_contain_text("融辉无到货数据")
        expect(refresh).to_have_count(0)
        expect(close).to_have_count(0)
