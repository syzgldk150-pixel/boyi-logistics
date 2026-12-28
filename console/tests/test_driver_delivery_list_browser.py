"""List viewports and filtering with artificial waybills and intercepted reads only."""

from io import BytesIO
from urllib.parse import urlsplit

from PIL import Image, ImageDraw

from console.navigation import CONSOLE_NAVIGATION, NAVIGATION_GROUPS
from console.tests.test_driver_delivery import _publication, _screenshot, _sheet
from console.tests.test_manual_saved_print_flow import CONSOLE_DIR, ORIGIN, app as app, browser as browser


def _sign_jpeg(*, receipt=False):
    sheet = Image.new("RGB", (410, 580), "#e1edf5" if receipt else "white")
    draw = ImageDraw.Draw(sheet)
    draw.rectangle((15, 20, 395, 560), outline="black", width=3)
    draw.text((36, 46), "RECEIPT   SAMPLE" if receipt else "DELIVERY   SAMPLE", fill="black")
    for x in range(40, 364, 6):
        draw.line((x, 78, x, 140), fill="black", width=1 + (x % 5))
    for y in range(164, 430, 52):
        draw.line((15, y, 395, y), fill="gray", width=2)
    draw.line([(64, 508), (90, 454), (106, 515), (173, 482), (249, 510), (339, 460)], fill="black", width=6)
    buf = BytesIO()
    sheet.save(buf, "JPEG")
    return buf.getvalue()


def test_driver_list_keeps_identifiers_and_actions_intact(app, browser):
    from playwright.sync_api import expect

    document = app.template_env.get_template("driver_delivery.html").render(
        app_title="博益", can_edit=True, superuser=True,
        console_navigation=CONSOLE_NAVIGATION, navigation_groups=NAVIGATION_GROUPS,
    )
    base = dict(
        no="R00000000001", date="2026-12-21", goods="冷风机", address="示例区物流园中转仓东侧二号库（从东门进入，左转到第三排卸货区）",
        arrived=100, total=100, dialCount=2, r13=True, due="2026-12-22 23:59", pay="0", cod="0",
    )
    driver = dict(driverId=1, name="示例司机", print="queued", due="2026-12-23 23:59")
    proof_id = "a" * 32
    photo = _sign_jpeg()
    receipt = _sign_jpeg(receipt=True)
    reads = []
    rows = [
        dict(base, pay="120", print="failed", printReason="门店打印服务未配置"),
        dict(base, **driver, no="RC00000000020001", goods="五金配件", arrived=99, dialCount=12, pay="18.5", cod="990.00",
             address="示例区城南街道白云路 8 号"),
        dict(base, **driver, no="2000000003", goods="灯具", address="示例路 30 号", cod="35", signed=True, published=True, proof=True, proofId=proof_id, hasReceipt=True),
        dict(base, no="R00000000004", goods="家具", pay=None, cod=None, moneyStatus="pending", address="高新产业园 3 栋", dialCount=0, due="2026-12-24 23:59",
             issue="已与收货人联系，客户要求延迟派送，约定下一工作日送达。"),
        dict(base, no="RC00000000020001234567", goods="电器", address="示例镇东街 6 号", dialCount=0, due="2026-12-24 23:59",
             print="failed", printReason="示例队列的打印请求中断，请联系办公室确认纸张是否已打印。"),
    ]

    def respond(route):
        path = urlsplit(route.request.url).path
        assert route.request.method == "GET"
        if path.startswith("/static/"):
            file = CONSOLE_DIR / path[1:]
            if file.is_file():
                return route.fulfill(path=file)
        if path == "/dispatch/drivers":
            return route.fulfill(content_type="text/html", body=document)
        if path == "/dispatch/drivers/data":
            return route.fulfill(json=dict(
                rows=_sheet(rows), signPublication=_publication(), drivers=[dict(id=1, name=driver["name"], bound=True)], automatic=True,
                arrival="2026-12-22 14:20:49", r13="2026-12-23 14:15:18",
            ))
        if path.startswith(("/dispatch/drivers/sign-thumb/", "/dispatch/drivers/sign-photo/")):
            reads.append(path)
            return route.fulfill(content_type="image/jpeg", body=photo)
        if path.startswith(("/dispatch/drivers/receipt-thumb/", "/dispatch/drivers/receipt-photo/")):
            reads.append(path)
            return route.fulfill(content_type="image/jpeg", body=receipt)
        if path == "/dispatch/drivers/history":
            return route.fulfill(json=dict(events=[], dials=[]))
        return route.fulfill(status=404)

    with browser.new_context(viewport={"width": 1440, "height": 900}) as context:
        context.route("**/*", respond)
        page = context.new_page()
        page.set_default_timeout(4500)
        page.goto(ORIGIN + "/dispatch/drivers")
        table = page.locator("#dd-body")
        expect(table.locator("tbody tr")).to_have_count(len(rows))
        tabs = page.locator("#dd-tabs")
        expect(tabs).not_to_contain_text("收款核实")
        expect(tabs.get_by_text("待收款 2", exact=True)).to_be_visible()
        expect(table.locator("th")).to_have_text([
            "运单编号", "规划应签收时间", "问题件类型", "登记时间", "内容", "登记网点", "货物品名", "包装类型",
            "货物件数", "收件人地址", "送货方式", "到货件数", "签收联", "回单",
        ])
        expect(table.locator(".dd-amount")).to_have_count(0)
        for text in ("打印服务", "打印机", "待打印", "打印失败"):
            expect(table).not_to_contain_text(text)
        expect(table.locator(".dd-sign .dd-no-photo")).to_have_count(4)
        expect(table.locator(".dd-receipt .dd-no-photo")).to_have_count(4)
        assert table.locator("th.dd-sign + th.dd-receipt").text_content() == "回单"
        button = table.get_by_role("button", name="放大查看 2000000003 的签收联")
        expect(button.locator("img")).to_have_attribute("loading", "lazy")
        second = table.get_by_role("button", name="放大查看 2000000003 的回单")
        expect(second.locator("img")).to_have_attribute("loading", "lazy")
        page.wait_for_function("Array.from(document.querySelectorAll('.dd-thumbnail img')).every(img=>img.naturalWidth>0)")
        assert sorted(reads) == [f"/dispatch/drivers/{kind}-thumb/{proof_id}" for kind in ("receipt", "sign")]
        page.evaluate("document.fonts.ready")
        for width, height in [(1440, 900), (1280, 810), (1706, 820), (1226, 810), (1225, 810), (1100, 800), (1024, 768), (960, 740), (768, 740),
                              (390, 844), (320, 650), (667, 375), (720, 450)]:
            page.set_viewport_size(dict(width=width, height=height))
            _screenshot(page, f"list-{width}")
            if width in (320, 667, 720):
                table.locator("tbody tr").first.evaluate("el=>el.scrollIntoView({block:'center',behavior:'instant'})")
                _screenshot(page, f"list-rows-{width}")
                page.evaluate("document.scrollingElement.scrollTo({top:0,behavior:'instant'})")
            assert page.evaluate("document.body.scrollWidth<=innerWidth"), width
            assert table.locator("tbody tr").first.locator("td").count() == 14
            assert table.locator(".dd-waybill").evaluate_all(
                "items=>items.every(el=>el.scrollWidth<=el.clientWidth+1 && el.getBoundingClientRect().left>=0)"
            ), width
            if table.evaluate("el=>el.scrollWidth>el.clientWidth"):
                table.evaluate("el=>el.scrollLeft=el.scrollWidth")
                assert table.locator("td:first-child").first.evaluate("el=>el.getBoundingClientRect().left>=0")
                assert table.locator("td:last-child").first.evaluate("el=>el.getBoundingClientRect().right<=innerWidth")
                table.evaluate("el=>el.scrollLeft=0")
            if width >= 1024:
                expect(table.locator("thead")).to_be_visible()
                assert page.locator(".console-tab-bar").evaluate("""tabs=>{
                    const actions=document.querySelector(".top-header-actions--page").getBoundingClientRect();
                    const r=tabs.getBoundingClientRect();
                    return r.right<=actions.left+1||r.bottom<=actions.top+1;
                }"""), width
                assert table.locator("th.dd-sign").evaluate(
                    """th=>[...th.closest('table').querySelectorAll('td.dd-sign')]
                        .every(td=>Math.abs(td.getBoundingClientRect().left-th.getBoundingClientRect().left)<2)"""
                ), width
            if width < 768:
                assert page.locator("#dd-filter input,#dd-filter select,#dd-filter button,#dd-body button").evaluate_all(
                    "items=>items.every(x=>x.offsetHeight>=44 && x.offsetWidth>=44)"
                )
        page.set_viewport_size(dict(width=1440, height=900))
        tabs.get_by_text("待收款 2", exact=True).click()
        expect(table.locator("td.dd-bill span")).to_have_text([r["no"] for r in rows[:2]])
        expect(table.locator("tbody tr").first.locator(".dd-amount")).to_have_text("到付 ¥120.00")
        expect(table.locator("tbody tr").nth(1).locator(".dd-amount")).to_have_text(["到付 ¥18.50", "代收 ¥990.00"])
        _screenshot(page, "collection")
        page.locator("#dd-filter select").select_option("1")
        expect(tabs.get_by_text("待收款 1", exact=True)).to_be_visible()
        expect(table.locator("td.dd-bill span")).to_have_text(rows[1]["no"])
        page.locator("#dd-filter select").select_option("")
        # Only one money field is confirmed. A failed lookup and malformed fields never count.
        rows[0].update(pay=None, cod=None, moneyStatus="failed", issue="待核运费")
        rows[1].update(pay="0.00", cod="0")
        rows[3].update(pay=None, cod="5.20", moneyStatus="incomplete")
        rows[4].update(pay="unknown", cod="-2", moneyStatus="incomplete", issue="金额不明")
        page.locator("#dd-filter button").click()
        expect(table.locator("td.dd-bill span")).to_have_text([rows[3]["no"]])
        expect(table.locator(".dd-amount")).to_have_text("代收 ¥5.20")
        expect(table.locator(".dd-money-note")).to_have_text("到付未获取")
        tabs.get_by_text("异常 3", exact=True).click()
        expect(table.locator("tbody tr").first).to_contain_text("金额查询失败")
        expect(table.locator("tbody tr").last).to_contain_text("金额未获取")
        tabs.get_by_text("全部 5", exact=True).click()
        expect(table.locator("tbody tr").first).not_to_contain_text("金额查询失败")
        expect(table.locator("tbody tr").last).not_to_contain_text("金额未获取")
        # Filtering replaces the lazy thumbnails. Their requests can arrive
        # after an original image, so verify the dialog and only count originals.
        sign_path = f"/dispatch/drivers/sign-photo/{proof_id}"
        receipt_path = f"/dispatch/drivers/receipt-photo/{proof_id}"
        assert not any("-photo/" in path for path in reads)
        button.focus()
        with page.expect_response(ORIGIN + sign_path) as sign_read:
            page.keyboard.press("Enter")
        assert sign_read.value.ok
        preview = page.locator(".dd-photo-view img")
        expect(preview).to_be_visible()
        expect(preview).to_have_attribute("src", sign_path)
        expect(preview).to_have_attribute("alt", "运单 2000000003 的签收联")
        assert [path for path in reads if "-photo/" in path] == [sign_path]
        expect(page.locator("#dd-dialog img")).to_have_count(1)
        for width, height in [(1440, 900), (390, 844), (320, 650), (667, 375), (720, 450)]:
            page.set_viewport_size(dict(width=width, height=height))
            assert page.locator("#dd-dialog").evaluate("el=>el.scrollWidth<=el.clientWidth")
            assert preview.evaluate("img=>img.getBoundingClientRect().bottom<=img.closest('dialog').getBoundingClientRect().bottom")
            _screenshot(page, f"sign-photo-{width}")
        page.keyboard.press("Escape")
        expect(button).to_be_focused()
        page.set_viewport_size(dict(width=1440, height=900))
        with page.expect_response(ORIGIN + receipt_path) as receipt_read:
            second.click()
        assert receipt_read.value.ok
        expect(preview).to_be_visible()
        expect(preview).to_have_attribute("src", receipt_path)
        expect(preview).to_have_attribute("alt", "运单 2000000003 的回单")
        expect(page.locator("#dd-dialog img")).to_have_count(1)
        assert [path for path in reads if "-photo/" in path] == [sign_path, receipt_path]
        _screenshot(page, "receipt-photo-1440")
        page.keyboard.press("Escape")
        expect(second).to_be_focused()
        table.locator("button.dd-waybill").first.click()
        expect(page.locator("#dd-content")).to_contain_text("门店打印服务未配置")
        expect(page.locator("#dd-content")).to_contain_text(base["address"])
        page.keyboard.press("Escape")
        page.locator("#dd-filter select").select_option("1")
        expect(table.locator("tbody tr")).to_have_count(2)
        page.get_by_text("派送中 1", exact=True).click()
        expect(table.locator("td.dd-bill span")).to_have_text(rows[1]["no"])
        expect(page.locator("#dd-tabs [aria-pressed=true]")).to_be_focused()
        page.locator("#dd-filter input").fill("不存在的品名")
        expect(table).to_contain_text("没有运单")
        page.locator("#dd-filter input").fill("五金")
        expect(table.locator("td.dd-bill span")).to_have_text(rows[1]["no"])
        photo = b"not an image"
        page.locator("#dd-filter input").fill("")
        page.get_by_text("已签收 1", exact=True).click()
        failed = table.get_by_role("button", name="预览失败，点击查看 2000000003 的签收联原图")
        expect(failed).to_have_text("预览失败")
        expect(second.locator("img")).to_be_visible()
        failed.click()
        expect(page.locator(".dd-photo-view")).to_contain_text("签收联读取失败")
        expect(page.locator("#dd-dialog img")).to_have_count(0)
        _screenshot(page, "sign-load-failed")
        page.keyboard.press("Escape")
        # Receipt requirements cannot substitute for a real uploaded image.
        rows[2].update(receipt=True, hasReceipt=False)
        reads.clear()
        page.get_by_role("button", name="刷新", exact=True).click()
        expect(table.locator(".dd-receipt .dd-no-photo")).to_have_count(1)
        expect(second).to_have_count(0)
        assert not any("/receipt-" in path for path in reads)


def test_published_sheet_membership_colors_and_outside_review(app, browser):
    """No dates or text on the desk can override a verified classification."""
    from playwright.sync_api import expect

    doc = app.template_env.get_template("driver_delivery.html").render(
        app_title="博益", can_edit=True, superuser=True,
        console_navigation=CONSOLE_NAVIGATION, navigation_groups=NAVIGATION_GROUPS,
    )
    day = _publication()
    base = dict(date="2026-12-19", goods="示例货物", address="示例工业园北区四号仓库",
                arrived=3, total=3, dialCount=0, pay="0", cod="0", method="派送", due="2026-12-20 23:59:59")
    rows = _sheet([
        dict(base, no=f"R{i:011d}", sheetOrder=i, signClass="pickup" if i > 15 else "exempt" if i < 3 else "due",
             sheetColor="yellow" if i == 2 else "red" if 3 <= i <= 15 else "")
        for i in range(1, 19)
    ])
    for i, row in enumerate(rows):
        if i >= 15:
            row["method"] = row["sheetCells"][10] = "自提"
        if i == 1:
            row["sheetCells"][11] = 0
        if i <= 2:
            row["sheetCells"][2:6] = ["客户要求延迟派送", "2026-12-25 12:30:00", "联系示例收货人 <请勿执行>", "示例登记站"]
    rows.extend([
        dict(base, no="R00000000019", published=False, outsideReview=True, reviewReason="融辉异常签收",
             abnormalSign=dict(at="2026-12-02 09:41:00", reason="破损", site="示例站")),
        dict(base, no="R00000000020", published=False, outsideReview=True, reviewReason="未列入本次飞书应签明细"),
    ])

    def respond(route):
        path = urlsplit(route.request.url).path
        assert route.request.method == "GET"
        if path.startswith("/static/") and (file := CONSOLE_DIR / path[1:]).is_file():
            return route.fulfill(path=file)
        if path == "/dispatch/drivers":
            return route.fulfill(content_type="text/html", body=doc)
        if path == "/dispatch/drivers/data":
            return route.fulfill(json=dict(rows=list(reversed(rows)), drivers=[], automatic=True,
                                           arrival="2026-12-25 10:00", r13=day["at"], signPublication=day))
        if path == "/dispatch/drivers/history":
            return route.fulfill(json=dict(events=[], dials=[], assignments=[], prints=[]))
        return route.fulfill(status=404)

    with browser.new_context(viewport={"width": 1440, "height": 900}) as context:
        context.route("**/*", respond)
        page = context.new_page()
        page.set_default_timeout(5000)
        page.goto(ORIGIN + "/dispatch/drivers")
        tabs = page.locator("#dd-tabs")
        sheet = page.locator(".dd-sheet")
        buttons = sheet.locator(".dd-waybill")
        for tab in ("全部 18", "待接单 15", "今日应签 13", "今日免责 2", "表外待核 2", "已签收 0"):
            expect(tabs.get_by_text(tab, exact=True)).to_be_visible()
        expect(tabs).not_to_contain_text("逾期")
        expect(buttons).to_have_text([r["no"] for r in rows[:18]])
        expect(sheet.locator("tbody tr").first.locator("td").nth(4)).to_have_text("联系示例收货人 <请勿执行>")
        expect(sheet.locator("tbody tr").nth(1).locator("td").nth(11)).to_have_text("0")
        for index, color in ((1, "rgb(255, 255, 0)"), (2, "rgb(247, 105, 100)")):
            expect(sheet.locator("tbody tr").nth(index).locator("td").first).to_have_css("background-color", color)
        _screenshot(page, "published-18")
        buttons.last.click()
        box = page.locator("#dd-dialog")
        expect(box.locator("strong").first).to_have_text("自提")
        expect(box).to_contain_text("仅供查看")
        expect(box.locator("[data-dd]:not([data-dd=close])")).to_have_count(0)
        _screenshot(page, "pickup-readonly")
        page.keyboard.press("Escape")
        tabs.get_by_text("待接单 15", exact=True).click()
        expect(buttons).to_have_text([r["no"] for r in rows[:15]])
        tabs.get_by_text("今日应签 13", exact=True).click()
        expect(buttons).to_have_text([r["no"] for r in rows[2:15]])
        tabs.get_by_text("今日免责 2", exact=True).click()
        expect(buttons).to_have_text([r["no"] for r in rows[:2]])
        tabs.get_by_text("表外待核 2", exact=True).click()
        expect(page.locator(".dd-operations")).to_contain_text("异常签收")
        for index in (18, 19):
            page.locator(f'[data-dd=detail][data-no="{rows[index]["no"]}"]').click()
            expect(box).to_contain_text(rows[index]["reviewReason"])
            if index == 18:
                expect(box).to_contain_text("2026-12-02 09:41:00 · 示例站 · 破损")
                _screenshot(page, "outside-abnormal")
            expect(box.locator("[data-dd=transfer]")).to_have_count(0)
            page.keyboard.press("Escape")
        tabs.get_by_text("全部 18", exact=True).click()
        rows.extend(_sheet([dict(base, no="R00000000021", sheetOrder=19, signClass="", sheetColor="",
                                 due="2026-12-26 23:59:59")]))
        page.locator("#dd-filter button").click()
        expect(tabs).to_contain_text("全部 19")
        expect(tabs).to_contain_text("待接单 15")
        expect(tabs).to_contain_text("今日应签 13")
        expect(buttons.last).to_have_accessible_name("R00000000021，未到应签日，查看详情")
        expect(sheet.locator("tbody tr").last).to_have_attribute("data-color", "")
        buttons.last.click()
        expect(box).to_contain_text("未到应签日")
        expect(box.locator("[data-dd=transfer]")).to_have_count(0)
        page.keyboard.press("Escape")
        rows.extend(_sheet([dict(base, no="R00000000022", sheetOrder=20, signClass="future", sheetColor="",
                                 due="2026-12-26 23:59:59")]))
        page.locator("#dd-filter button").click()
        expect(tabs).to_contain_text("全部 20")
        expect(tabs).to_contain_text("待接单 16")
        expect(tabs).to_contain_text("今日应签 13")
        expect(tabs).to_contain_text("今日免责 2")
        expect(buttons.last).to_have_accessible_name("R00000000022，未到应签日，查看详情")
        buttons.last.click()
        expect(box).to_contain_text("未到应签日")
        expect(box.locator("[data-dd=transfer]")).to_be_visible()
        _screenshot(page, "future")
        page.keyboard.press("Escape")
        for state in ("syncing", "unavailable"):
            day.update(state=state, message="应签同步中" if state == "syncing" else "今日应签尚未同步")
            page.locator("#dd-filter button").click()
            expect(page.locator("#dd-body")).to_contain_text(day["message"])
            expect(tabs).to_contain_text("今日应签 待核")
            expect(buttons).to_have_count(0)
            _screenshot(page, f"publication-{state}")
        day.update(_publication())
        rows.clear()
        page.locator("#dd-filter button").click()
        expect(tabs).to_contain_text("全部 0")
        expect(page.locator("#dd-body")).to_contain_text("没有运单")
        _screenshot(page, "publication-empty")
