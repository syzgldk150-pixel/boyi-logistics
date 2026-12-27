"""手机扫码分单结算（2026-12-02）在 Chromium 手机尺寸下对合成的 Agent 回复（数据虚构）：
扫到有提示、列表实时显示单号与派费、不能处理的单只列出来、分给司机 → 确认 → 生成结算单。
摄像头用画布视频代替：画布上画 ZXing 编出的真 Code 128 条形码，页面按真实像素解码。"""
import json
import os
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

from console.tests import test_handbook_console as handbook_console
from shared.finance.delivery_bills import parse_rule_form
from console.tests.test_finance_delivery_bills_browser import CANDIDATES, CONSOLE_DIR, DRIVER, ORIGIN, _bill

# 摄像头替身：getUserMedia 返回画布视频流，画布上是 window.__barcode 的 Code 128 条形码（没有就是白底）。
FAKE_CAMERA = """
(() => {
  // Code 128-B：起始符 104、数据（字符码−32）、校验（加权和 mod 103）、终止符 106 后加 2 个模块的终止条。
  const widths = (text) => {
    const P = ZXing.Code128Reader.CODE_PATTERNS;
    const values = [104, ...[...text].map((ch) => ch.charCodeAt(0) - 32)];
    const check = values.reduce((sum, value, index) => sum + value * Math.max(index, 1), 0) % 103;
    return [...values, check, 106].flatMap((value) => [...P[value]]).concat([2]);
  };
  const canvas = document.createElement('canvas');
  canvas.width = 960; canvas.height = 540;
  const draw = () => {
    const ctx = canvas.getContext('2d');
    ctx.fillStyle = '#fff'; ctx.fillRect(0, 0, canvas.width, canvas.height);
    const text = window.__barcode;
    if (text && window.ZXing) {
      let x = 120; let bar = true;
      ctx.fillStyle = '#000';
      for (const modules of widths(text)) { if (bar) ctx.fillRect(x, 190, modules * 3, 160); x += modules * 3; bar = !bar; }
    }
    requestAnimationFrame(draw);
  };
  if (navigator.mediaDevices) navigator.mediaDevices.getUserMedia = async () => { draw(); return canvas.captureStream(15); };
})();
"""


@pytest.fixture(scope="module")
def browser():
    playwright_api = pytest.importorskip("playwright.sync_api")
    with playwright_api.sync_playwright() as runtime:
        from pathlib import Path
        if not Path(runtime.chromium.executable_path).is_file():
            pytest.skip("Chromium is required for scan page regressions")
        with runtime.chromium.launch() as instance:
            yield instance


def _render(permissions=("finance:view", "finance:operate")):
    from console import app_support
    app, _ = handbook_console._ConsoleCase()._app(lambda *a: None)
    token = app_support._CURRENT_ADMIN_USER.set({"id": 1, "role": "admin", "is_legacy_basic_auth": False,
                                                 "access_permissions": list(permissions)})
    try:
        app._render_delivery_scan(handbook_console._handler({}))
    finally:
        app_support._CURRENT_ADMIN_USER.reset(token)
    return app.sent_html


def _open(browser, posts, html=None, *, driver_rules=()):
    html = html or _render()
    context = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
    context.add_init_script(FAKE_CAMERA)
    page = context.new_page()
    page.set_default_timeout(8000)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("dialog", lambda dialog: dialog.accept())
    # 2026-12-02 起页面用后台样式确认框（BoyiFeedback.confirm）代替浏览器 confirm()，测试里同样自动点“确定”。
    page.add_init_script("""new MutationObserver(() => {
      const ok = document.querySelector('.bf-confirm[open]:not(.is-leaving):not([data-auto]) [data-bf-ok]');
      if (ok && !ok.closest('dialog').querySelector('input')) { ok.closest('dialog').dataset.auto = '1'; ok.click(); }
    }).observe(document, { childList: true, subtree: true, attributes: true, attributeFilter: ['open'] });""")
    assigned = {"R001": {"status": "open", "revision": 1, "driver_id": 3}}

    def reply(data):
        return json.dumps({"ok": True, "data": data}, ensure_ascii=False)

    def serve(route):
        parsed = urlparse(route.request.url)
        if parsed.netloc != "console.test":
            return route.abort()
        if parsed.path == "/modules/finance/delivery-bills/scan":
            return route.fulfill(content_type="text/html", body=html)
        if parsed.path.startswith("/static/"):
            file = CONSOLE_DIR / parsed.path.lstrip("/")
            return route.fulfill(path=str(file)) if file.is_file() else route.fulfill(status=404, body="")
        if parsed.path == "/finance/delivery-bills/drivers" and route.request.method == "GET":
            return route.fulfill(content_type="application/json", body=reply({"drivers": [DRIVER, {**DRIVER, "id": 4, "name": "李师傅"}]}))
        if parsed.path == "/finance/delivery-bills/driver-settlements/candidates":
            return route.fulfill(content_type="application/json", body=reply(CANDIDATES))
        action = parsed.path.removeprefix("/finance/delivery-bills/")
        body = json.loads(route.request.post_data or "{}")
        posts.append((action, body))
        drivers = {3: "张师傅", 4: "李师傅"}
        if action == "query":
            # R002 已分给李师傅；R003 到货表有、融辉没结算（不在账单里）。
            data = _bill(codes=body["codes"], items={"R002": {"status": "open", "revision": 1, "driver_id": 4}},
                         drivers=drivers, preview_driver_id=body.get("preview_driver_id"), driver_rules=driver_rules)
        elif action == "driver-manual":
            data = {"tracking_number": body["tracking_number"], "payable_total": "15.50"}
        elif action == "assign":
            data = {"results": [{"tracking_number": item["tracking_number"], "ok": True} for item in body["items"]],
                    "succeeded": len(body["items"]), "failed": 0, "driver_id": 3,
                    "bill": _bill(codes=["R001"], items=assigned, drivers=drivers, driver_rules=driver_rules)}
        elif action == "confirm":
            bill = _bill(codes=["R001"], items=assigned, drivers=drivers, driver_rules=driver_rules)
            bill["rows"] = [{**row, "status": "confirmed", "revision": 3} if row["tracking_number"] == "R001" else row
                            for row in bill["rows"]]
            data = {"results": [{"tracking_number": "R001", "ok": True}], "succeeded": 1, "failed": 0, "bill": bill}
        elif action == "extra-fee":
            data = {"tracking_number": "R001", "revision": 1, "bill": _bill(codes=["R001"], items={"R001": {
                "status": "open", "revision": 1, "extra_fee": body["amount"], "extra_fee_reason": body["reason"]}},
                drivers=drivers)}
        elif action == "refresh":
            bill = _bill(codes=["R001"], items=assigned, drivers=drivers)
            bill["rows"] = [{**row, "status": "confirmed", "value_added_total": "24.0000", "payable_total": "41.7500"}
                            if row["tracking_number"] == "R001" else row for row in bill["rows"]]
            data = {"results": [{"tracking_number": "R001", "outcome": "refreshed",
                                 "before": {"delivery_fee": "17.7500", "value_added_total": "12.0000", "payable_total": "29.7500"},
                                 "after": {"delivery_fee": "17.7500", "value_added_total": "24.0000", "payable_total": "41.7500"}}],
                    "refreshed": 1, "unchanged": 0, "skipped": 0, "failed": 0, "bill": bill}
        elif action == "driver-settlements":
            data = {"id": 12, "driver_id": 3, "driver_name": "张师傅", "item_count": 1, "payable_total": "29.7500"}
        else:
            return route.fulfill(status=404, body="")
        return route.fulfill(content_type="application/json", body=reply(data))

    page.route("**/*", serve)
    page.goto(f"{ORIGIN}/modules/finance/delivery-bills/scan")
    page.wait_for_selector("[data-ds-driver] option[value='3']", state="attached")
    return context, page, errors


def _item(page, code):
    return page.locator(f"[data-ds-item='{code}']")


def test_camera_denied_retry_and_background_release(browser):
    context, page, errors = _open(browser, [])
    with context:
        page.evaluate("""() => {
          window.fakeStream = navigator.mediaDevices.getUserMedia;
          navigator.mediaDevices.getUserMedia = async () => { throw new DOMException("denied", "NotAllowedError"); };
        }""")
        page.click("[data-ds-start]")
        assert "没有摄像头权限" in page.inner_text("[data-ds-cam-error]")
        page.evaluate("() => { navigator.mediaDevices.getUserMedia = window.fakeStream; }")
        page.click("[data-ds-start]")
        page.wait_for_selector(".ds.is-scanning")
        page.evaluate("""() => {
          window.track = document.querySelector('[data-ds-video]').srcObject.getTracks()[0];
          Object.defineProperty(document, 'hidden', {value:true, configurable:true});
          document.dispatchEvent(new Event('visibilitychange'));
          delete document.hidden;
          document.dispatchEvent(new Event('visibilitychange'));
        }""")
        assert page.evaluate("window.track.readyState") == "ended"
        page.click("[data-ds-start]")
        page.wait_for_selector(".ds.is-scanning")
        page.evaluate("() => { window.track = document.querySelector('[data-ds-video]').srcObject.getTracks()[0]; }")
        page.click("[data-ds-stop]")
        assert page.evaluate("window.track.readyState") == "ended"
        assert not errors


def test_camera_scan_beeps_and_lists_code_with_driver_fee(browser):
    posts = []
    context, page, errors = _open(browser, posts)
    with context:
        page.click("[data-ds-start]")
        page.wait_for_selector(".ds.is-scanning")
        code = "R00025967303"  # 与用户主单同样格式的条形码（数字虚构）
        page.evaluate(f"window.__barcode = '{code}'")
        page.wait_for_selector(f"[data-ds-item='{code}']")
        assert f"扫到 {code}" in page.inner_text("[data-ds-toast]")
        assert page.get_attribute("[data-ds-flash]", "data-tone") == "ok"
        page.wait_for_function(f"!document.querySelector(\"[data-ds-item='{code}']\").dataset.wait")
        assert "不在账单里" in _item(page, code).inner_text()
        assert "需人工确认" in page.inner_text("[data-ds-toast]")
        assert page.get_attribute("[data-ds-toast]", "data-tone") == "warn"
        # 画面下方显示最新一单的单号和不能结算的原因
        assert code in page.inner_text("[data-ds-last]") and page.get_attribute("[data-ds-last]", "data-ok") == "false"
        assert posts[0] == ("query", {"codes": [code], "request_id": posts[0][1]["request_id"]})
        # 镜头一直停在同一张单上不会重复添加
        page.wait_for_timeout(600)
        assert page.locator("[data-ds-item]").count() == 1
        # 换一张单（派件账单里有的 R001 用手动输入，摄像头只认 6 位以上的码）：列表实时显示派费
        page.fill("[data-ds-manual] input", "R001")
        page.click("[data-ds-manual] button")
        page.wait_for_function("!document.querySelector(\"[data-ds-item='R001']\").dataset.wait")
        text = _item(page, "R001").inner_text()
        assert "29.75" in text
        # 每单分开显示到付、派送费、增值费（2026-12-03）；派到付款 −300 显示为到付 300
        for part in ("到付", "300.00", "派送费", "17.75", "增值费", "12.00"):
            assert part in text, part
        latest = page.inner_text("[data-ds-last]")
        assert "到付 300.00 · 派送费 17.75 · 增值费 12.00" in latest
        for summary in (text, latest):
            assert "融辉派送费 40.50 元" in summary and "54.50" not in summary
        details = _item(page, "R001").locator("details")
        assert not details.get_by_text("付代收货款手续费").is_visible()
        details.locator("summary").press("Enter")
        assert details.get_by_text("付代收货款手续费").is_visible()
        assert "付上楼费收入" in details.inner_text() and "54.50" not in details.inner_text()
        assert page.inner_text("[data-ds-sum]") == "29.75"
        page.click("[data-ds-stop]")
        assert errors == []


def test_unusable_codes_are_listed_and_only_usable_ones_settle(browser):
    posts = []
    context, page, errors = _open(browser, posts)
    with context:
        for code in ("R001", "R003", "R002"):
            page.fill("[data-ds-manual] input", code)
            page.click("[data-ds-manual] button")
        page.fill("[data-ds-manual] input", "r001")
        page.click("[data-ds-manual] button")
        assert "R001 已经扫过了" in page.inner_text("[data-ds-toast]")
        page.wait_for_function("!document.querySelector('[data-ds-item][data-wait]')")
        assert "不在账单里" in _item(page, "R003").inner_text()
        assert "已分给 李师傅" in _item(page, "R002").inner_text()
        assert page.is_disabled("[data-ds-go]") and "先选择司机" in page.inner_text("[data-ds-go-note]")
        page.select_option("[data-ds-driver]", "3")
        page.wait_for_selector("[data-ds-save]:enabled")
        assert not page.is_visible("[data-ds-new-name]") and not page.is_visible("[data-ds-result]")
        assert page.inner_text("[data-ds-count]") == "1" and page.inner_text("[data-ds-sum]") == "29.75"
        page.click("[data-ds-go]")
        page.wait_for_selector("[data-ds-result][data-tone='ok']")
        actions = [action for action, _body in posts]
        assert actions[-4:] == ["query", "assign", "confirm", "driver-settlements"]
        final = dict((action, body) for action, body in posts[-4:])
        assert final["query"]["codes"] == ["R001"]
        assert final["assign"]["driver_id"] == 3 and [i["tracking_number"] for i in final["assign"]["items"]] == ["R001"]
        assert final["driver-settlements"]["items"] == [{"tracking_number": "R001", "revision": 3}]
        assert "结算单 #12" in page.inner_text("[data-ds-result]") and "29.75" in page.inner_text("[data-ds-result]")
        assert "已结算" in _item(page, "R001").inner_text()
        assert errors == []


def test_save_assigns_and_confirms_without_settlement(browser):
    """用户 2026-12-02：手机上先保存（分给司机并确认），之后在电脑上的司机结算里结算。"""
    posts = []
    context, page, errors = _open(browser, posts)
    with context:
        page.fill("[data-ds-manual] input", "R001")
        page.click("[data-ds-manual] button")
        page.wait_for_function("!document.querySelector('[data-ds-item][data-wait]')")
        assert page.is_disabled("[data-ds-save]")
        page.select_option("[data-ds-driver]", "3")
        page.click("[data-ds-save]")
        page.wait_for_selector("[data-ds-result][data-tone='ok']")
        assert [action for action, _body in posts][-3:] == ["query", "assign", "confirm"]
        assert "driver-settlements" not in [action for action, _body in posts]
        result = page.inner_text("[data-ds-result]")
        assert "已保存 1 单" in result and "29.75" in result and "司机结算" in result
        assert "已确认" in _item(page, "R001").inner_text()
        # 保存后还能接着在手机上直接结算
        assert not page.is_disabled("[data-ds-go]")
        assert errors == []


def _driver_rule(price="22"):
    form = {"effective_from": "2026-06-08", "rounding": "exact", "segments": [
        {"from": "0", "first_weight": "60", "first_price": price, "extra_price": "0.2"}]}
    return {**form, "content": parse_rule_form(form)["content"], "status": "active", "id": 9, "driver_id": 3}


def test_driver_preview_before_save_and_after_switch(browser):
    posts = []
    context, page, errors = _open(browser, posts, driver_rules=[_driver_rule()])
    with context:
        page.select_option("[data-ds-driver]", "3")
        page.fill("[data-ds-manual] input", "R001")
        page.press("[data-ds-manual] input", "Enter")
        page.wait_for_selector("[data-ds-save]:enabled")
        assert posts[0][1]["preview_driver_id"] == 3
        text = _item(page, "R001").inner_text()
        assert "待分配" in text and "到货 2026-11-04 · 司机规则 2026-06-08 起" in text
        assert "派送费 22.00" in page.inner_text("[data-ds-last]")
        assert page.inner_text("[data-ds-sum]") == "34.00"
        for driver, total in [("4", "29.75"), ("", "29.75"), ("3", "34.00")]:
            page.select_option("[data-ds-driver]", driver)
            page.wait_for_function("!document.querySelector('[data-ds-item][data-wait]')")
            assert page.inner_text("[data-ds-sum]") == total
        assert [(action, body.get("preview_driver_id")) for action, body in posts] == [
            ("query", 3), ("query", 4), ("query", None), ("query", 3)]
        page.click("[data-ds-save]")
        page.wait_for_selector("[data-ds-result][data-tone='ok']")
        assert posts[-3][1]["preview_driver_id"] == posts[-2][1]["driver_id"] == 3
        assert [action for action, _ in posts[-3:]] == ["query", "assign", "confirm"]
        assert "34.00" in page.inner_text("[data-ds-result]")
        assert not errors


def test_camera_uses_selected_driver_and_blocks_price_change_during_assignment(browser):
    posts = []
    context, page, errors = _open(browser, posts, driver_rules=[_driver_rule()])
    with context:
        page.select_option("[data-ds-driver]", "3")
        page.click("[data-ds-start]")
        page.wait_for_selector(".ds.is-scanning")
        code = "EXAMPLE001"

        def query(route):
            body = route.request.post_data_json
            data = _bill(codes=["R001"], preview_driver_id=body.get("preview_driver_id"), driver_rules=[_driver_rule()])
            data["rows"][0]["tracking_number"] = code
            route.fulfill(json={"ok": True, "data": data})

        def assign(route):
            data = _bill(codes=["R001"], items={"R001": {"driver_id": 3}}, driver_rules=[_driver_rule("23")])
            data["rows"][0]["tracking_number"] = code
            route.fulfill(json={"ok": True, "data": {"bill": data, "results": [{"ok": True}]}})

        page.route("**/query", query)
        page.route("**/assign", assign)
        page.evaluate("code => { window.__barcode = code; }", code)
        page.wait_for_selector("[data-ds-save]:enabled")
        assert "派送费 22.00" in page.inner_text("[data-ds-last]")
        page.click("[data-ds-save]")
        page.wait_for_selector("[data-ds-result][data-tone='warn']")
        assert "已暂停" in page.inner_text("[data-ds-result]")
        assert page.inner_text("[data-ds-sum]") == "35.00"
        assert not any(action == "confirm" for action, _ in posts)
        assert not errors


def test_driver_switch_drops_late_lookup_and_retry_uses_new_driver(browser):
    posts, held = [], []
    context, page, errors = _open(browser, posts, driver_rules=[_driver_rule()])
    with context:
        page.route("**/query", lambda route: held.append(route), times=1)
        page.select_option("[data-ds-driver]", "4")
        page.fill("[data-ds-manual] input", "R001")
        with page.expect_request("**/query"):
            page.press("[data-ds-manual] input", "Enter")
        page.select_option("[data-ds-driver]", "3")
        assert held[0].request.post_data_json["preview_driver_id"] == 4
        assert page.is_disabled("[data-ds-save]")
        page.route("**/query", lambda r: r.fulfill(json={"ok": True, "data": _bill(codes=["R001"])}), times=1)
        held[0].fulfill(json={"ok": True, "data": _bill(codes=["R001"], preview_driver_id=4)})
        page.wait_for_selector("[data-ds-retry]")
        assert "未取得所选司机" in _item(page, "R001").inner_text() and page.is_disabled("[data-ds-save]")
        page.click("[data-ds-retry]")
        page.wait_for_selector("[data-ds-save]:enabled")
        assert posts[-1][1]["preview_driver_id"] == 3
        assert page.inner_text("[data-ds-sum]") == "34.00"
        assert not errors


def test_changed_scan_quote_pauses_before_assign_and_displays_new_amount(browser):
    rules, posts = [_driver_rule()], []
    context, page, errors = _open(browser, posts, driver_rules=rules)
    with context:
        page.select_option("[data-ds-driver]", "3")
        page.fill("[data-ds-manual] input", "R001")
        page.press("[data-ds-manual] input", "Enter")
        page.wait_for_selector("[data-ds-save]:enabled")
        assert page.inner_text("[data-ds-sum]") == "34.00"
        rules[0] = _driver_rule("26")
        page.click("[data-ds-save]")
        page.wait_for_selector("[data-ds-result][data-tone='warn']")
        assert "已暂停" in page.inner_text("[data-ds-result]")
        assert page.inner_text("[data-ds-sum]") == "38.00"
        assert [action for action, _ in posts] == ["query", "query"]
        page.click("[data-ds-save]")
        page.wait_for_selector("[data-ds-result][data-tone='ok']")
        assert "38.00" in page.inner_text("[data-ds-result]")
        assert not errors


def test_clear_happens_at_once_and_can_be_undone(browser):
    """用户 2026-12-02：能撤销的小操作直接做加撤销——清空不再先弹确认框，提示里点“撤销”恢复。"""
    posts = []
    context, page, errors = _open(browser, posts)
    with context:
        page.fill("[data-ds-manual] input", "R001 R002")
        page.click("[data-ds-manual] button")
        page.wait_for_function("!document.querySelector('[data-ds-item][data-wait]')")
        page.click("[data-ds-clear]")
        assert page.locator(".bf-confirm").count() == 0
        assert page.locator("[data-ds-item]").count() == 0
        toast = page.locator(".bf-toast", has_text="已清空 2 单")
        toast.locator(".bf-toast__action", has_text="撤销").click()
        _item(page, "R001").wait_for()
        assert page.locator("[data-ds-item]").count() == 2
        assert _item(page, "R002").count() == 1
        page.wait_for_function("!document.querySelector('.bf-toast')")
        # 清空后又扫了新单：撤销提示收起，不把旧单混回来。
        page.click("[data-ds-clear]")
        page.locator(".bf-toast__action").wait_for()
        page.fill("[data-ds-manual] input", "R003")
        page.click("[data-ds-manual] button")
        _item(page, "R003").wait_for()
        page.wait_for_function("!document.querySelector('.bf-toast__action')")
        assert page.locator("[data-ds-item]").count() == 1
        assert errors == []


def test_view_only_account_cannot_settle(browser):
    posts = []
    context, page, errors = _open(browser, posts, html=_render(("finance:view",)))
    with context:
        page.fill("[data-ds-manual] input", "R001")
        page.click("[data-ds-manual] button")
        page.wait_for_function("!document.querySelector('[data-ds-item][data-wait]')")
        page.select_option("[data-ds-driver]", "3")
        assert page.is_disabled("[data-ds-go]") and "只能查看" in page.inner_text("[data-ds-go-note]")
        assert page.locator("[data-ds-driver] option[value='new']").count() == 0
        assert errors == []


def test_extra_fee_can_be_entered_on_phone_before_confirming(browser):
    """2026-12-03：手机上每单可录其他增值费（金额＋原因），保存后派费含它。"""
    posts = []
    context, page, errors = _open(browser, posts)
    with context:
        page.fill("[data-ds-manual] input", "R001")
        page.click("[data-ds-manual] button")
        page.wait_for_function("!document.querySelector(\"[data-ds-item='R001']\").dataset.wait")
        assert "其他增值费0.00" in _item(page, "R001").inner_text().replace("\n", "")
        page.click("[data-ds-item='R001'] [data-ds-extra]")
        page.fill("[data-ds-extra-form='R001'] [name=amount]", "8.5")
        page.click("[data-ds-extra-form='R001'] button[type=submit]")
        assert "请写明原因" in page.inner_text("[data-ds-toast]")
        page.fill("[data-ds-extra-form='R001'] [name=reason]", "搬上 6 楼")
        page.click("[data-ds-extra-form='R001'] button[type=submit]")
        page.wait_for_selector("[data-ds-extra-form='R001']", state="detached")
        action, body = posts[-1]
        assert action == "extra-fee" and (body["tracking_number"], body["amount"], body["reason"]) == ("R001", "8.5", "搬上 6 楼")
        assert body["snapshot_id"] and len(body["fingerprint"]) == 64
        text = _item(page, "R001").inner_text()
        assert "8.50" in text and "搬上 6 楼" in text and "38.25" in text
        assert errors == []


def test_refresh_amounts_after_save_updates_the_row(browser):
    """用户 2026-12-03：先保存了，后来补申请了增值费，点“刷新金额”要把费用补上（按最新重算）。"""
    posts = []
    context, page, errors = _open(browser, posts)
    with context:
        page.fill("[data-ds-manual] input", "R001")
        page.click("[data-ds-manual] button")
        page.wait_for_function("!document.querySelector('[data-ds-item][data-wait]')")
        assert page.is_hidden("[data-ds-refresh]")  # 还没确认：显示的就是最新金额
        page.select_option("[data-ds-driver]", "3")
        page.click("[data-ds-save]")
        page.wait_for_selector("[data-ds-result][data-tone='ok']")
        page.click("[data-ds-refresh]")
        page.wait_for_function("document.querySelector('[data-ds-result]').innerText.includes('更新 1 单')")
        assert posts[-1] == ("refresh", {"codes": ["R001"], "request_id": posts[-1][1]["request_id"]})
        result = page.inner_text("[data-ds-result]")
        assert "29.75" in result and "41.75" in result
        assert page.locator("[data-ds-result]").evaluate("""node => {
          const box = node.getBoundingClientRect();
          return box.top >= 0 && box.bottom <= document.querySelector(".mobile-bottom-nav").getBoundingClientRect().top;
        }""")
        assert page.is_hidden("[data-ds-toast]")
        assert "24.00" in _item(page, "R001").inner_text() and "41.75" in page.inner_text("[data-ds-sum]")
        shots = os.environ.get("DELIVERY_SHOTS")
        if shots:
            page.screenshot(path=f"{shots}/delivery_scan_refresh.png", full_page=True)
        page.route("**/finance/delivery-bills/refresh", lambda route: route.fulfill(
            status=503, json={"ok": False, "message": "未取得最新账单"}
        ))
        page.click("[data-ds-refresh]")
        warning = page.locator("[data-ds-result][data-tone='warn']")
        warning.wait_for()
        assert "未取得最新账单" in warning.inner_text() and "更新 1 单" not in warning.inner_text()
        assert "41.75" in page.inner_text("[data-ds-sum]")
        assert errors == []


def test_monthly_drafts_save_resume_and_settle(browser):
    """打开已保存的草稿只读确认行，切换月份保留原单，提交版本号和单号。"""
    posts = []
    context, page, errors = _open(browser, posts)
    drafts = {}
    calls = []

    def api(route):
        parsed = urlparse(route.request.url)
        if parsed.path.endswith("/candidates"):
            draft_id = int(parse_qs(parsed.query).get("draft_id", [0])[0])
            data = {**CANDIDATES, "drafts": list(drafts.values()),
                    "confirmed": CANDIDATES["confirmed"] if draft_id and drafts[draft_id]["item_count"] else []}
        else:
            body = route.request.post_data_json
            calls.append(body)
            if body["action"] == "create":
                key = len(drafts) + 1
                drafts[key] = {"name": body["name"], "revision": 1, "id": key, "item_count": 0}
            else:
                key = body["draft_id"]
                assert drafts[key]["revision"] == body["expected_revision"]
                drafts[key]["revision"] += 1
                if body["action"] == "add":
                    drafts[key]["item_count"] = len(body["items"])
                elif body["action"] == "rename":
                    drafts[key]["name"] = body["name"]
            data = drafts[key]
        route.fulfill(json={"ok": True, "data": data})

    def name_draft(action, name):
        page.click(f"[data-ds-draft-action={action}]")
        page.fill("dialog[open] [data-bf-input]", name)
        page.click("dialog[open] [data-bf-ok]")
        page.wait_for_selector("dialog[open] [data-bf-input]", state="detached")
        page.wait_for_function("name => document.querySelector('[data-ds-draft-hint]').textContent.includes(name)", arg=name)

    with context:
        page.route("**/driver-drafts", api)
        page.route("**/driver-settlements/candidates?*", api)
        page.select_option("[data-ds-driver]", "3")
        name_draft("create", "十二月待补")
        page.fill("[data-ds-manual] input", "R001")
        page.press("[data-ds-manual] input", "Enter")
        page.wait_for_selector("[data-ds-save]:enabled")
        assert page.is_disabled("[data-ds-go]")
        page.click("[data-ds-save]")
        page.wait_for_selector("text=已存入草稿")
        assert calls[-1]["items"][0]["tracking_number"] == "R001"
        assert not any(action == "driver-settlements" for action, _ in posts)
        name_draft("create", "十一月")
        assert page.locator("[data-ds-item]").count() == 0
        name_draft("rename", "十一月补单")
        rename = page.locator("[data-ds-draft-action=rename]")
        rename.focus()
        page.keyboard.press("Enter")
        page.wait_for_selector("dialog[open] [data-bf-input]")
        page.keyboard.press("Escape")
        page.wait_for_selector("dialog[open] [data-bf-input]", state="detached")
        assert rename.evaluate("el => el === document.activeElement")
        page.select_option("[data-ds-draft]", "1")
        page.wait_for_selector("[data-ds-go]:enabled")
        assert "29.75" in _item(page, "R001").inner_text()
        assert page.is_disabled("[data-ds-clear]")
        for width, height in ((390, 844), (320, 740), (720, 450), (667, 375)):
            page.set_viewport_size({"width": width, "height": height})
            for part, offset in (("top", 0), ("middle", 0.5), ("bottom", 1)):
                page.evaluate("""ratio => {
                  const shell = document.querySelector('.app-shell');
                  shell.scrollTop = (shell.scrollHeight - shell.clientHeight) * ratio;
                }""", offset)
                assert page.evaluate("""() => {
                  const rect = (s) => document.querySelector(s).getBoundingClientRect();
                  const shell = document.querySelector('.app-shell');
                  return shell.scrollWidth <= shell.clientWidth && rect('.app-shell').bottom <= rect('.mobile-bottom-nav').top + 1
                    && rect('.ds-driver').bottom < rect('.ds-actions').top
                    && rect('.ds-actions').bottom <= rect('.ds-list').top
                    && Math.abs(rect('.ds-actions').left - rect('.ds-driver').left) < 1
                    && Math.abs(rect('.ds-actions').right - rect('.ds-driver').right) < 1;
                }""")
                if os.getenv("DRAFT_SHOTS"):
                    page.screenshot(path=str(Path(os.environ["DRAFT_SHOTS"]) / f"scan-{width}-{part}.png"))
            assert page.locator("[data-ds-item]").bounding_box()["y"] < height - 68
        page.click("[data-ds-go]")
        page.wait_for_selector("text=已生成结算单 #12")
        assert posts[-1][1]["draft_id"] == 1 and posts[-1][1]["draft_revision"] == 2
        assert posts[-1][1]["items"] == [{"tracking_number": "R001", "revision": 3}]
        assert not errors


def test_draft_search_filters_without_changing_settlement(browser):
    """手机上搜索只筛选当前草稿的列表，不改变整份草稿的金额或发起写操作。"""
    posts = []
    context, page, errors = _open(browser, posts)
    drafts = [{"id": 1, "name": "第一趟", "revision": 1, "item_count": 2},
              {"id": 2, "name": "第二趟", "revision": 1, "item_count": 1}]

    def candidates(route):
        draft_id = parse_qs(urlparse(route.request.url).query).get("draft_id", [""])[0]
        codes = {"": [], "1": ["R001", "R245"], "2": ["R389"]}[draft_id]
        rows = [{**CANDIDATES["confirmed"][0], "tracking_number": code} for code in codes]
        route.fulfill(json={"ok": True, "data": {"drafts": drafts, "confirmed": rows}})

    with context:
        page.route("**/driver-settlements/candidates?*", candidates)
        page.select_option("[data-ds-driver]", "3")
        page.select_option("[data-ds-draft]", "1")
        _item(page, "R001").wait_for()
        button = page.locator("[data-draft-search-open]")
        search = page.locator("[data-draft-search-input]")
        assert button.is_visible() and search.is_hidden()
        button.tap()
        assert search.evaluate("el => el === document.activeElement")
        page.tap("[data-ds-count]")
        assert search.is_hidden() and button.is_visible()
        page.set_viewport_size({"width": 320, "height": 740})
        button.tap()
        # 在窄屏上收起空框也要让此次点击落在原按钮上，拦住刷新以便只测试命中目标。
        page.locator("[data-ds-refresh]").evaluate("""el => el.addEventListener("click", event => {
          event.stopImmediatePropagation();
          el.dataset.clicked = "yes";
        }, {capture: true, once: true})""")
        page.tap("[data-ds-refresh]")
        assert search.is_hidden() and page.get_attribute("[data-ds-refresh]", "data-clicked") == "yes"
        page.set_viewport_size({"width": 390, "height": 844})
        button.tap()
        search.fill("r001")
        assert _item(page, "R001").is_visible() and _item(page, "R245").is_hidden()
        search.fill("45")
        page.tap("[data-ds-count]")
        assert search.is_visible() and search.input_value() == "45"
        if os.getenv("DRAFT_SHOTS"):
            for width, height in ((390, 844), (320, 740), (720, 450), (667, 375)):
                page.set_viewport_size({"width": width, "height": height})
                search.evaluate("el => el.scrollIntoView({block: 'center'})")
                page.screenshot(path=str(Path(os.environ["DRAFT_SHOTS"]) / f"scan-search-{width}.png"))
                assert page.locator(".app-shell").evaluate("el => el.scrollWidth <= el.clientWidth")
            page.set_viewport_size({"width": 390, "height": 844})
        assert _item(page, "R001").is_hidden() and _item(page, "R245").is_visible()
        assert page.inner_text("[data-ds-count]") == "2" and page.inner_text("[data-ds-sum]") == "59.50"
        page.click("[data-ds-draft-action=reload]")
        page.wait_for_selector("[data-ds-draft]:enabled")
        assert search.input_value() == "45" and _item(page, "R001").is_hidden()
        page.fill("[data-ds-manual] input", "R001")
        page.press("[data-ds-manual] input", "Enter")
        assert _item(page, "R001").is_visible() and search.is_hidden()
        button.tap()
        search.fill("001")
        page.select_option("[data-ds-draft]", "2")
        _item(page, "R389").wait_for()
        assert search.is_hidden()
        button.tap()
        assert search.input_value() == ""
        assert not posts and not errors


def test_draft_read_failure_preserves_local_scans_and_can_retry(browser):
    context, page, errors = _open(browser, [])
    with context:
        page.route("**/driver-settlements/candidates?*", lambda r: r.fulfill(
            status=503, json={"ok": False, "message": "草稿服务暂不可用"}), times=1)
        page.fill("[data-ds-manual] input", "R001")
        page.click("[data-ds-manual] button")
        page.select_option("[data-ds-driver]", "3")
        page.wait_for_selector("[data-ds-draft-hint]:has-text('暂不可用')")
        page.click("[data-ds-draft-action=reload]")
        page.wait_for_selector("[data-ds-draft-hint]:has-text('按月')")
        assert "29.75" in _item(page, "R001").inner_text()
        assert not errors


def test_manual_scan_requires_explicit_confirmation(browser):
    posts = []
    context, page, errors = _open(browser, posts)
    with context:
        page.select_option("[data-ds-driver]", "3")
        page.fill("[data-ds-manual] input", "R003")
        page.click("[data-ds-manual] button")
        page.wait_for_selector("[data-ds-manual-add]")
        assert "人工确认" in _item(page, "R003").inner_text()
        assert page.is_disabled("[data-ds-save]")
        page.click("[data-ds-manual-add]")
        page.click("[data-manual-close]")
        assert not any(action == "driver-manual" for action, _ in posts)
        page.click("[data-ds-manual-add]")
        dialog = page.locator(".delivery-manual")
        assert dialog.locator("[name=tracking_number]").input_value() == "R003"
        assert dialog.locator("[name=arrival_date]").input_value()
        for field, value in (("settlement_weight", "35"), ("delivery_fee", "15.5"), ("value_added_total", "0"),
                             ("extra_fee", "0"), ("to_pay_amount", "50")):
            dialog.locator(f"[name={field}]").fill(value)
        dialog.locator("[type=submit]").click()
        page.wait_for_selector("[data-ds-result][data-tone=ok]")
        written = [body for action, body in posts if action == "driver-manual"]
        assert len(written) == 1 and written[0]["confirmed"] is True and written[0]["driver_id"] == 3
        assert "15.50" in page.inner_text("[data-ds-result]") and not errors


def test_historical_scan_prices_and_reprices_without_manual_input(browser):
    posts = []
    context, page, errors = _open(browser, posts, driver_rules=[_driver_rule()])
    with context:
        page.select_option("[data-ds-driver]", "3")
        page.click("[data-ds-start]")
        page.wait_for_selector(".ds.is-scanning")
        page.evaluate("window.__barcode = 'SYN009'")
        page.wait_for_selector("[data-ds-save]:enabled")
        text = _item(page, "SYN009").inner_text()
        assert "按融辉结算日计费 2026-11-06" in text and "司机规则" in text
        assert "手动存入" not in text and "按融辉结算日计费 2026-11-06" in page.inner_text("[data-ds-last]")
        assert page.locator("[data-ds-last]").evaluate(
            "el => el.getBoundingClientRect().top >= document.querySelector('.ds-aim').getBoundingClientRect().bottom")
        assert "派送费 22.00 · 增值费 12.00" in page.inner_text("[data-ds-last]")
        assert page.inner_text("[data-ds-sum]") == "34.00"
        page.click("[data-ds-stop]")
        page.select_option("[data-ds-driver]", "4")
        page.wait_for_function("document.querySelector('[data-ds-sum]').textContent === '22.00'")
        page.fill("[data-ds-manual] input", "R001 SYN009")
        page.press("[data-ds-manual] input", "Enter")
        page.wait_for_function("document.querySelector('[data-ds-count]').textContent === '2'")
        assert page.inner_text("[data-ds-sum]") == "51.75"
        assert page.locator("[data-ds-item]").count() == 2
        assert not errors


def test_scan_pickup_changed_to_delivery_uses_driver_price(browser):
    context, page, errors = _open(browser, [])
    with context:
        def changed(route):
            body = route.request.post_data_json
            bill = _bill(codes=["R002"], preview_driver_id=body["preview_driver_id"],
                         driver_rules=[_driver_rule()], current_method="派送")
            bill["rows"][0]["tracking_number"] = "SYN002"
            route.fulfill(json={"ok": True, "data": bill})

        page.route("**/finance/delivery-bills/query", changed)
        page.select_option("[data-ds-driver]", "3")
        page.click("[data-ds-start]")
        page.wait_for_selector(".ds.is-scanning")
        page.evaluate("window.__barcode = 'SYN002'")
        page.wait_for_selector("[data-ds-save]:enabled")
        assert "派送费 22.00" in page.inner_text("[data-ds-last]")
        assert "自提不算" not in _item(page, "SYN002").inner_text()
        assert page.inner_text("[data-ds-sum]") == "22.00" and not errors


def test_unpriced_history_shows_station_fee_and_excludes_payable(browser):
    context, page, errors = _open(browser, [])
    with context:
        def missing_rule(route):
            bill = _bill(codes=["SYN009"])
            bill["rows"][0].update(delivery_fee=None, payable_total=None, can_confirm=False,
                                   problems=["计费日期没有适用的派送费规则。"])
            route.fulfill(json={"ok": True, "data": bill})

        page.route("**/finance/delivery-bills/query", missing_rule)
        page.fill("[data-ds-manual] input", "SYN009")
        page.press("[data-ds-manual] input", "Enter")
        page.wait_for_selector("[data-ds-manual-add]")
        text = _item(page, "SYN009").inner_text()
        assert "融辉派送费 25.00 元" in text and "待计算" in text and "12.00" in text
        page.set_viewport_size({"width": 320, "height": 640})
        assert _item(page, "SYN009").locator(".ds-reason").bounding_box()["width"] >= 150
        assert page.inner_text("[data-ds-count]") == "0" and page.is_disabled("[data-ds-save]")
        assert not errors


def test_manual_scan_and_auto_share_total_and_settlement(browser):
    posts = []
    context, page, errors = _open(browser, posts)
    with context:
        code = "R00021818181"
        manual = {"tracking_number": code, "date_source": "settlement", "arrival_date": "2026-08-26",
                  "entry_source": "manual", "status": "pending", "delivery_fee": None, "value_added_total": None,
                  "extra_fee": "0.0000", "ronghui_amount": "50.7000", "ronghui_delivery_fee": "22.7000",
                  "ronghui_types": [
                      {"type": "付派送费", "amount": "22.7000", "count": 2, "date": "2026-08-27", "counted": True},
                      {"type": "付仓储费收入", "amount": "26.0000", "count": 1, "date": "2026-09-05", "counted": True},
                      {"type": "付回单服务费", "amount": "3.0000", "count": 1, "date": "2026-08-26", "counted": True},
                      {"type": "付派送费折让", "amount": "-1.0000", "count": 1, "date": "2026-08-28", "counted": True},
                      {"type": "收签收罚款", "amount": "-11.0000", "count": 1, "date": "2026-08-25", "counted": False},
                  ], "to_pay_amount": None, "payable_total": None}

        def serve(route):
            action = urlparse(route.request.url).path.split("/")[-1]
            body = route.request.post_data_json if route.request.method == "POST" else {}
            if action == "query" and body.get("manual_pricing"):
                data = {"manual_rows": [manual], "snapshot_id": "manual-1", "preview_driver_id": body["preview_driver_id"]}
            elif action == "driver-manual":
                data = {"driver_id": 3, "items": [{"tracking_number": code, "revision": 1, "manual_pending": False,
                                                    "payable_total": "18.2500"}]}
            elif action == "candidates" and any(p[0] == "driver-manual" for p in posts):
                data = {**CANDIDATES, "confirmed": [*CANDIDATES["confirmed"], {**manual, "revision": 1,
                    "delivery_fee": "18.2500", "value_added_total": "0.0000", "payable_total": "18.2500"}]}
            elif action == "driver-settlements":
                data = {"id": 23, "item_count": 2, "payable_total": "48.0000"}
            else:
                return route.fallback()
            posts.append((action, body))
            return route.fulfill(json={"ok": True, "data": data})

        page.route("**/finance/delivery-bills/**", serve)
        page.select_option("[data-ds-driver]", "3")
        page.select_option("[data-ds-pricing]", "manual")
        page.click("[data-ds-start]")
        page.evaluate(f"window.__barcode = '{code}'")
        page.wait_for_selector("[data-ds-fill]")
        card = _item(page, code)
        for summary in (card.inner_text(), page.inner_text("[data-ds-last]")):
            assert "融辉派送费 22.70 元" in summary and "50.70" not in summary
        details = card.locator("details")
        assert not details.get_by_text("付仓储费收入").is_visible()
        details.locator("summary").click()
        assert details.get_by_text("付仓储费收入").is_visible()
        breakdown = details.inner_text()
        for part in ("26.00", "付回单服务费", "3.00", "付派送费折让", "-1.00", "收签收罚款", "-11.00"):
            assert part in breakdown
        assert "50.70" not in breakdown and page.inner_text("[data-ds-sum]") == "0.00"
        details.locator("summary").click()
        assert not details.get_by_text("付仓储费收入").is_visible()
        assert "待填" in page.inner_text("[data-ds-last]") and page.inner_text("[data-ds-count]") == "0"
        assert page.is_enabled("[data-ds-save]") and page.is_disabled("[data-ds-go]")
        page.click("[data-ds-fill]")
        dialog = page.inner_text(".delivery-manual")
        assert "融辉派送费 22.70 元" in dialog and "50.70" not in dialog
        page.fill('.delivery-manual input[name="delivery_fee"]', "18.25")
        page.fill('.delivery-manual input[name="value_added_total"]', "0")
        page.click('.delivery-manual button[type="submit"]')
        page.wait_for_function("document.querySelector('[data-ds-sum]').textContent === '18.25'")
        assert page.inner_text("[data-ds-sum]") == "18.25"
        page.select_option("[data-ds-pricing]", "auto")
        page.fill("[data-ds-manual] input", "R001")
        page.press("[data-ds-manual] input", "Enter")
        page.wait_for_function("document.querySelector('[data-ds-count]').textContent === '2'")
        assert page.inner_text("[data-ds-sum]") == "48.00"
        page.click("[data-ds-go]")
        page.wait_for_selector("[data-ds-result][data-tone='ok']")
        assert "48.00" in page.inner_text("[data-ds-result]")
        assert next(body for action, body in posts if action == "driver-manual")["items"] == [
            {"tracking_number": code, "changes": {"delivery_fee": "18.25", "value_added_total": "0"}}]
        assert next(body for action, body in posts if action == "driver-settlements")["items"] == [
            {"tracking_number": "R001", "revision": 3}, {"tracking_number": code, "revision": 1}]
        assert not errors


def test_manual_save_rechecks_station_fee_even_when_income_total_is_unchanged(browser):
    posts = []
    context, page, errors = _open(browser, posts)
    with context:
        def query(route):
            posts.append(("query", route.request.post_data_json))
            fee, storage = ("20", "12") if len(posts) == 1 else ("24", "8")
            row = {"tracking_number": "MAN777", "entry_source": "manual", "arrival_date": "2026-09-01",
                   "date_source": "arrival", "delivery_fee": None, "value_added_total": None, "extra_fee": "0",
                   "ronghui_amount": "32", "ronghui_delivery_fee": fee, "ronghui_types": [
                       {"type": "付派送费", "amount": fee, "date": "2026-09-01", "count": 1, "counted": True},
                       {"type": "付仓储费收入", "amount": storage, "date": "2026-09-01", "count": 1, "counted": True},
                   ]}
            data = {"manual_rows": [row], "snapshot_id": f"manual-{len(posts)}", "preview_driver_id": 3}
            route.fulfill(json={"ok": True, "data": data})

        page.route("**/finance/delivery-bills/query", query)
        page.select_option("[data-ds-driver]", "3")
        page.select_option("[data-ds-pricing]", "manual")
        page.fill("[data-ds-manual] input", "MAN777")
        page.press("[data-ds-manual] input", "Enter")
        page.wait_for_selector("[data-ds-save]:enabled")
        assert "融辉派送费 20.00 元" in _item(page, "MAN777").inner_text()
        page.click("[data-ds-save]")
        page.wait_for_selector("[data-ds-result][data-tone='error']")
        assert "重新核对" in page.inner_text("[data-ds-result]")
        assert [action for action, _ in posts] == ["query", "query"]
        assert "融辉派送费 24.00 元" in _item(page, "MAN777").inner_text()
        assert not errors


def test_manual_pending_draft_can_resume_and_confirm_zero(browser):
    posts = []
    context, page, errors = _open(browser, posts)
    with context:
        draft = {"id": 41, "name": "十二月外调", "revision": 1, "item_count": 0}
        row = {"tracking_number": "MAN123", "date_source": "arrival", "arrival_date": "2026-12-09",
               "entry_source": "manual", "delivery_fee": None, "value_added_total": None,
               "extra_fee": "0.0000", "ronghui_amount": "9.0000", "ronghui_delivery_fee": "0.0000",
               "ronghui_types": [
                   {"type": "付派送费", "amount": "0.0000", "date": "2026-12-09", "count": 1, "counted": True},
                   {"type": "付卸货费", "amount": "9.0000", "date": "2026-12-10", "count": 1, "counted": True},
               ], "payable_total": None, "manual_pending": True, "revision": 1}

        def serve(route):
            parsed = urlparse(route.request.url)
            action = parsed.path.split("/")[-1]
            body = route.request.post_data_json if route.request.method == "POST" else {}
            if action == "query":
                data = {"manual_rows": [row], "snapshot_id": "manual", "preview_driver_id": 3}
            elif action == "driver-manual":
                draft.update(revision=2, item_count=1)
                data = {"driver_id": 3, "items": [row]}
            elif action == "candidates":
                lines = [row] if draft["item_count"] and "draft_id" in parsed.query else []
                data = {**CANDIDATES, "drafts": [draft], "manual_pending": lines if row["manual_pending"] else [],
                        "confirmed": [] if row["manual_pending"] else lines}
            elif action == "driver-edits":
                draft.update(revision=3)
                row.update(manual_pending=False, delivery_fee="0", value_added_total="8", payable_total="8", revision=2)
                data = {"updated": 1, "changes": [row]}
            else:
                return route.fallback()
            posts.append((action, body))
            return route.fulfill(json={"ok": True, "data": data})

        page.route("**/finance/delivery-bills/**", serve)
        page.select_option("[data-ds-driver]", "3")
        page.select_option("[data-ds-draft]", "41")
        page.select_option("[data-ds-pricing]", "manual")
        page.fill("[data-ds-manual] input", "MAN123")
        page.press("[data-ds-manual] input", "Enter")
        page.click("[data-ds-save]:enabled")
        page.wait_for_selector("text=已保存 · 待填")
        assert page.is_disabled("[data-ds-go]") and page.inner_text("[data-ds-count]") == "0"
        saved = next(body for action, body in posts if action == "driver-manual")
        assert saved["draft_id"] == 41 and saved["draft_revision"] == 1 and saved["items"][0]["changes"] == {}
        page.select_option("[data-ds-draft]", "")
        page.wait_for_selector("[data-ds-fill]", state="detached")
        page.select_option("[data-ds-draft]", "41")
        page.wait_for_selector("[data-ds-fill]")
        card = _item(page, "MAN123")
        assert "融辉派送费 0.00 元" in card.inner_text() and "融辉暂无派送结算" not in card.inner_text()
        card.locator("details summary").click()
        assert "付卸货费" in card.inner_text() and "9.00" in card.inner_text()
        page.click("[data-ds-fill]")
        assert "融辉派送费 0.00 元" in page.inner_text(".delivery-manual")
        page.fill('.delivery-manual input[name="delivery_fee"]', "0")
        page.fill('.delivery-manual input[name="value_added_total"]', "8")
        page.click('.delivery-manual button[type="submit"]')
        page.wait_for_selector("[data-ds-go]:enabled")
        edits = next(body for action, body in posts if action == "driver-edits")
        assert edits["draft_id"] == 41 and edits["draft_revision"] == 2
        assert edits["items"][0]["changes"] == {"delivery_fee": "0", "value_added_total": "8"}
        assert "融辉派送费 0.00 元" in card.inner_text()
        assert page.inner_text("[data-ds-sum]") == "8.00" and not errors


def test_manual_retry_without_platform_data_and_partial_mixed_save(browser):
    """换司机断网保留手填值。混扫先存手工单、自动查询失败后只重试后者。"""
    posts = []
    context, page, errors = _open(browser, posts)
    with context:
        code = "MAN8899"
        manual = {"tracking_number": code, "entry_source": "manual", "arrival_date": None, "date_source": None,
                  "ronghui_amount": None, "ronghui_delivery_fee": None, "ronghui_types": [],
                  "delivery_fee": None, "value_added_total": None, "extra_fee": "0",
                  "payable_total": None, "problems": ["融辉暂无付派送费。", "计费日期待填。"]}
        attempts, stored = [], []

        def serve(route):
            action = urlparse(route.request.url).path.split("/")[-1]
            body = route.request.post_data_json if route.request.method == "POST" else {}
            if action == "query" and body.get("manual_pricing"):
                attempts.append(body["preview_driver_id"])
                if len(attempts) == 2:
                    return route.abort("internetdisconnected")
                data = {"manual_rows": [manual], "snapshot_id": "m1", "preview_driver_id": attempts[-1]}
            elif action == "driver-manual":
                stored.append(body)
                data = {"driver_id": 3, "items": [{"tracking_number": code, "revision": 1, "manual_pending": False,
                                                    "payable_total": "19.0000"}]}
            elif action == "query" and stored and len(attempts) == 4:
                attempts.append("automatic query interrupted")
                return route.abort("internetdisconnected")
            else:
                return route.fallback()
            return route.fulfill(json={"ok": True, "data": data})

        page.route("**/finance/delivery-bills/**", serve)
        page.select_option("[data-ds-driver]", "4")
        page.select_option("[data-ds-pricing]", "manual")
        page.fill("[data-ds-manual] input", code)
        page.press("[data-ds-manual] input", "Enter")
        page.wait_for_selector("[data-ds-fill]")
        assert "融辉暂无派送结算" in _item(page, code).inner_text()
        assert "融辉派送费 0.00" not in _item(page, code).inner_text()
        assert _item(page, code).locator("details").count() == 0
        assert page.is_disabled("[data-ds-go]") and page.inner_text("[data-ds-count]") == "0"
        page.click("[data-ds-fill]")
        for field, value in (("arrival_date", "2026-08-26"), ("delivery_fee", "18.5"), ("value_added_total", "0.5")):
            page.fill(f'.delivery-manual input[name="{field}"]', value)
        page.click('.delivery-manual button[type="submit"]')
        page.wait_for_function("document.querySelector('[data-ds-sum]').textContent === '19.00'")
        page.select_option("[data-ds-driver]", "3")
        page.wait_for_selector("[data-ds-retry]")
        assert "网络中断" in _item(page, code).inner_text() and page.is_disabled("[data-ds-save]")
        page.select_option("[data-ds-pricing]", "auto")
        page.fill("[data-ds-manual] input", "R001")
        page.press("[data-ds-manual] input", "Enter")
        page.wait_for_function("document.querySelector('[data-ds-sum]').textContent === '29.75'")
        assert "1 单查询失败" in page.inner_text("[data-ds-total-note]")
        page.click("[data-ds-retry]")
        page.wait_for_function("document.querySelector('[data-ds-sum]').textContent === '48.75'")
        assert attempts == [4, 3, 3]
        page.click("[data-ds-save]:enabled")
        page.wait_for_selector("[data-ds-result][data-tone='error']")
        assert "人工填费已保存 1 单" in page.inner_text("[data-ds-result]")
        assert stored[0]["items"][0]["changes"] == {
            "delivery_fee": "18.5", "value_added_total": "0.5", "arrival_date": "2026-08-26"}
        page.click("[data-ds-save]:enabled")
        page.wait_for_selector("[data-ds-result][data-tone='ok']")
        assert len(stored) == 1 and [action for action, _ in posts[-3:]] == ["query", "assign", "confirm"]
        assert not errors
