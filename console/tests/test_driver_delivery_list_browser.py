"""List viewports and filtering with artificial waybills and intercepted reads only."""

from io import BytesIO
from urllib.parse import urlsplit

from PIL import Image, ImageDraw

from console.navigation import CONSOLE_NAVIGATION, NAVIGATION_GROUPS
from console.tests.test_driver_delivery import _screenshot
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
    driver = dict(driverId=1, name="示例司机", print="queued", overdue=False, due="2026-12-23 23:59")
    proof_id = "a" * 32
    photo = _sign_jpeg()
    receipt = _sign_jpeg(receipt=True)
    reads = []
    rows = [
        dict(base, overdue=True, pay="120", print="failed", printReason="门店打印服务未配置"),
        dict(base, **driver, no="RC00000000020001", goods="五金配件", arrived=99, dialCount=12, pay="18.5", cod="990.00",
             address="示例区城南街道白云路 8 号"),
        dict(base, **driver, no="2000000003", goods="灯具", address="示例路 30 号", cod="35", signed=True, proof=True, proofId=proof_id, hasReceipt=True),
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
                rows=rows, drivers=[dict(id=1, name=driver["name"], bound=True)], automatic=True,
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
        expect(table.locator(".dd-money-note")).to_have_text("金额待查询")
        expect(table.locator("tbody tr").first.locator(".dd-amount")).to_have_text("到付 ¥120.00")
        expect(table.locator("tbody tr").nth(1).locator(".dd-amount")).to_have_text(["到付 ¥18.50", "代收 ¥990.00"])
        expect(table.locator("tbody tr").last.locator(".dd-amount")).to_have_count(0)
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
            assert table.evaluate("el=>el.scrollWidth<=el.clientWidth"), width
            assert table.locator("td.dd-cargo").first.evaluate("el=>el.clientWidth>=100"), width
            broken = table.locator(
                "td.dd-bill span,td.dd-bill small,td.dd-pieces span,td.dd-driver small,td.dd-due span,td.dd-action button,td .dd-amount"
            ).evaluate_all("""items=>items.filter(el=>{
                const range=document.createRange();
                range.selectNodeContents(el);
                const rects=[...range.getClientRects()];
                return !rects.length||rects.at(-1).top-rects[0].top>5||
                       el.scrollWidth>el.clientWidth+1||rects.some(r=>r.right>innerWidth);
            }).map(el=>el.textContent)""")
            assert not broken, (width, broken)
            if width >= 768:
                expect(table.locator("thead")).to_be_visible()
                if width == 1226:
                    assert table.locator("tbody tr").last.evaluate("el=>el.getBoundingClientRect().bottom<=innerHeight")
                    _screenshot(page, "desktop-compact")
                assert table.locator("tbody tr").evaluate_all(
                    "(items,limit)=>items.every(row=>row.getBoundingClientRect().height<=limit)", 90 if width >= 1024 else 150,
                ), width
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
        _screenshot(page, "collection")
        page.locator("#dd-filter select").select_option("1")
        expect(tabs.get_by_text("待收款 1", exact=True)).to_be_visible()
        expect(table.locator("td.dd-bill span")).to_have_text(rows[1]["no"])
        page.locator("#dd-filter select").select_option("")
        # Only one money field is confirmed. A failed lookup and malformed fields never count.
        rows[0].update(pay=None, cod=None, moneyStatus="failed")
        rows[1].update(pay="0.00", cod="0")
        rows[3].update(pay=None, cod="5.20", moneyStatus="incomplete")
        rows[4].update(pay="unknown", cod="-2", moneyStatus="incomplete")
        page.locator("#dd-filter button").click()
        expect(table.locator("td.dd-bill span")).to_have_text([rows[3]["no"]])
        expect(table.locator(".dd-amount")).to_have_text("代收 ¥5.20")
        expect(table.locator(".dd-money-note")).to_have_text("到付未获取")
        tabs.get_by_text("全部 5", exact=True).click()
        expect(table.locator("tbody tr").first).to_contain_text("金额查询失败")
        expect(table.locator("tbody tr").last).to_contain_text("金额未获取")
        button.focus()
        page.keyboard.press("Enter")
        preview = page.locator(".dd-photo-view img")
        expect(preview).to_be_visible()
        assert reads[-1] == f"/dispatch/drivers/sign-photo/{proof_id}"
        expect(page.locator("#dd-dialog img")).to_have_count(1)
        for width, height in [(1440, 900), (390, 844), (320, 650), (667, 375), (720, 450)]:
            page.set_viewport_size(dict(width=width, height=height))
            assert page.locator("#dd-dialog").evaluate("el=>el.scrollWidth<=el.clientWidth")
            assert preview.evaluate("img=>img.getBoundingClientRect().bottom<=img.closest('dialog').getBoundingClientRect().bottom")
            _screenshot(page, f"sign-photo-{width}")
        page.keyboard.press("Escape")
        expect(button).to_be_focused()
        page.set_viewport_size(dict(width=1440, height=900))
        second.click()
        expect(preview).to_be_visible()
        expect(preview).to_have_attribute("alt", "运单 2000000003 的回单")
        expect(page.locator("#dd-dialog img")).to_have_count(1)
        assert reads[-1] == f"/dispatch/drivers/receipt-photo/{proof_id}"
        _screenshot(page, "receipt-photo-1440")
        page.keyboard.press("Escape")
        expect(second).to_be_focused()
        table.locator("td.dd-action button").first.click()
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
