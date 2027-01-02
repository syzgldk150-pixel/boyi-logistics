"""Offline Chromium. The real entry template talks only to a deterministic order fixture."""
from __future__ import annotations

import base64
from contextlib import contextmanager
from io import BytesIO
import json
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

from PIL import Image
import pytest

from console.app import LocalDocFlowApp
from console.database import MANUAL_PAYMENT_METHODS
from console.tests import test_manual_waybill as manual

ROOT = Path(__file__).resolve().parents[1]
PAGE = "https://console.test/ocr/boyi/frame"
ORDER = "https://console.test/waybills/order"
INPUT = {"receiver_name": "示例乙", "receiver_phone": "13800000000", "receiver_address": "示例市高新区样本路12号",
         "sender_name": "测试甲", "sender_phone": "13900000000", "sender_address": "测试市样本街8号",
         "goods_name_lines": "配件", "quantity_lines": "2", "package_type_lines": "纸箱",
         "weight_kg": "30", "volume_m3": "0.12"}


def template():
    cls = manual.ManualWaybillTemplateTests
    cls.setUpClass()
    return cls.env.get_template("document.html").render(
        app_title="博益物流", document=None, fields=[], pending_docs=[], counts={}, queue_snapshot={},
        auto_refresh=False, ocr_mode=False, yunda_mode=False, ronghui_mode=False, boyi_frame_mode=True,
        message="", message_kind="info", original_url="", processed_url="", preprocess_info={},
        preprocess_quality={}, raw_ocr={}, available_templates=[], active_template_name="test_template",
        document_template_name="test_template", settings={}, writers=[], document_writer_id="",
        manual_amap_config={}, manual_amap_sdk_should_load=False, manual_preview_waybill_no="BY00001",
        manual_payment_methods=MANUAL_PAYMENT_METHODS,
    )


def image_bytes():
    stream = BytesIO()
    Image.new("RGB", (12, 10), "white").save(stream, "PNG")
    return stream.getvalue()


class Provider:
    def __init__(self):
        self.calls = []
        self.key = str(uuid4())
        self.view = {}
        self.missing_contract = False
        self.recheck_only = False
        self.changed = False
        self.engine = "qwen"
        self.held = None
        self.delay = ""

    def offers(self, service=False):
        providers = []
        for key, name, price in (("ronghui", "融辉", "45.00"), ("yunda", "韵达", "0"), ("best", "百世", "32.10")):
            pending = key == "best" and not service
            site = name + "示例站"
            offer = {"id": uuid4().hex, "platform": key, "delivery": "派送", "product": "快运",
                     "label": "标准快运", "service_name": "厂区送货" if service and key == "best" else "",
                     "site": site, "amount": price, "surcharges": ["按票另收，具体以现场为准"] if key == "yunda" else []}
            notice = {"scope": "ticket" if key != "ronghui" else "site", "site": site,
                      "lines": ["新增加收条件"] if self.changed and key == "yunda" else offer["surcharges"],
                      "choices": [{"label": "厂区送货", "value": "1.2026.DISP"}] if key == "best" else [],
                      "selected": "1.2026.DISP" if service and key == "best" else "",
                      "site_details": ["派送范围  示例区工业园"] if key == "ronghui" else []}
            providers.append({"platform": key, "name": name, "offers": [] if pending else [offer],
                              "notices": {"派送": notice}, "details": ["电话：无数据", "特殊区域：<img src=x onerror=alert(1)>"],
                              "warnings": [], "error": "请选择厂区服务" if pending else ""})
        return providers

    def respond(self, params):
        op = params["action"]
        self.calls.append(params)
        if op == "parse_text":
            assert set(params) == {"action", "text"}
            return {"fields": dict(INPUT), "check_service": False, "missing": []}
        if op in {"settings", "switch"}:
            self.engine = params.get("engine", self.engine)
            return {"admin": True, "engine": self.engine, "engines": [
                {"engine": k, "model": m, "configured": True}
                for k, m in (("qwen", "qwen-vl-ocr"), ("paddle", "PaddleOCR-VL-1.8"))]}
        if op == "compare":
            assert params["approved_sample"] is True and base64.b64decode(params["image"]) == image_bytes()
            return {"group": params["group"], "split": params["split"], "pair": {}}
        if op == "report":
            return {"results": [{"group": "printed", "split": "development", "model": "测试模型", "samples": 1,
                                 "usable": 1, "failed": 0, "swapped": 0, "mean_changes": 0, "median_ms": 5, "p95_ms": 5},
                                {"group": "printed", "split": "development", "model": "未配置的模型",
                                 "samples": 1, "attempted": 0}]}
        if op == "list":
            return {"items": [{"id": self.key, "recipient": "示例乙", "goods": "配件", "number": "",
                               "phase": self.view.get("phase", "draft")}]}
        if op == "start":
            self.view = {"version": 1, "id": self.key, "kind": "order", "phase": "draft", "editable": True,
                         "fields": params["fields"], "message": "", "selected": "", "missing": []}
            return self.view
        assert params["id"] == self.key
        if op == "status":
            return self.view
        assert params["version"] == self.view["version"]
        self.view.update(version=params["version"] + 1, changed=False, message="")
        if op == "save":
            self.view.update(fields=params["fields"], phase="draft", providers=[], selected="")
        elif op == "estimate" and self.recheck_only:
            self.view.update(can_confirm=False, recheck={
                "pieces": 100, "site": "示例网点", "delivery": "派送", "amount": "19.60",
                "chargeable_weight": "32", "surcharges": ["原站派送提示"], "details": ["收派费 ¥0", "子单费 ¥2.50"]})
        elif op == "estimate":
            self.view.update(can_confirm=True, final={"amount": "1.50", "details": ["运费明细来自平台"],
                             "chargeable_weight": "31", "surcharges": ["本票加收由原站提示"]})
        elif op == "save_boyi":
            self.view.update(phase="draft", manual_id=8, manual_number="BY00008", selected="", providers=[])
        elif op in {"quote", "service", "confirm"}:
            if op == "service":
                assert params["choice"] == "1.2026.DISP"
            self.changed = op == "confirm"
            self.view.update(fields=params.get("fields", self.view["fields"]), phase="quoted",
                             providers=self.offers(op == "service"), selected="", changed=self.changed,
                             message="加收提示发生变化，请重新选择。" if self.changed else "")
        elif op == "select":
            platform = next(o["platform"] for p in self.view["providers"] for o in p["offers"] if o["id"] == params["offer"])
            self.view.update(phase="selected", selected=params["offer"], prefill_platform=platform, can_confirm=False, final=None, can_estimate=not self.missing_contract,
                             blocked="承运商正式开单尚未核实。" if self.missing_contract else "")
            if self.recheck_only:
                self.view.update(can_recheck=True, can_estimate=False, blocked="韵达按标准快运、正常货物、现金复核，尚未开放正式提交。")
        elif op == "recognize":
            self.view.update(phase="draft", fields={**INPUT, **self.view["fields"]},
                             recognition={"status": "done", "engine": "qwen",
                                          "suggested": sorted(set(INPUT) - set(self.view["fields"])),
                                          "uncertain": ["destination_site"]}, message="识别建议请核对。")
        else:
            raise AssertionError(op)
        return self.view


@contextmanager
def browser_page(width=1440, height=900, *, camera=None):
    sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright
    html = template()
    provider = Provider()
    errors = []

    def serve(route):
        url = route.request.url
        if camera is not None and camera.serve(route):
            return
        if url == PAGE:
            route.fulfill(body=html, content_type="text/html")
        elif url == ORDER:
            assert route.request.method == "POST"
            assert UUID(route.request.headers["x-browser-request-uuid"]).version == 4
            payload = route.request.post_data_json
            body = {"ok": True, "data": provider.respond(payload)}
            if payload["action"] == provider.delay:
                provider.held = (route, json.dumps(body))
                provider.delay = ""
                return
            route.fulfill(json=body)
        elif url.startswith("https://console.test/static/"):
            path = ROOT / "static" / url.split("/static/", 1)[1].split("?", 1)[0]
            if path.is_file() and path.resolve().is_relative_to((ROOT / "static").resolve()):
                route.fulfill(path=str(path))
            else:
                route.abort()
        else:
            if route.request.method == "POST":
                errors.append("unexpected external write")
            route.abort()

    with sync_playwright() as playwright:
        if not Path(playwright.chromium.executable_path).is_file():
            pytest.skip("Chromium is required for order page tests")
        with playwright.chromium.launch() as browser:
            context = browser.new_context(viewport={"width": width, "height": height})
            context.route("**/*", serve)
            if camera is not None:
                camera.context = context
            page = context.new_page()
            page.set_default_timeout(6000)
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(PAGE)
            page.locator("[data-quote-panel][data-mounted]").wait_for()
            try:
                yield page, provider
                assert not errors, errors
            finally:
                page.close()


def enter(page):
    for key, value in INPUT.items():
        page.locator("#field_" + key).fill(value)


def test_open_date_and_destination_do_not_overlap_across_grid_breakpoints():
    with browser_page() as (page, _provider):
        page.evaluate("document.fonts.ready")
        for width in (320, 390, 639, 640, 667, 720, 999, 1000, 1250, 1251, 1280, 1360, 1440, 1536):
            page.set_viewport_size({"width": width, "height": 800})
            assert page.evaluate("""() => {
                const date = document.querySelector('#field_open_date').closest('.bdp').querySelector('.bdp-trigger');
                const caption = document.querySelector('[for=field_destination_site]');
                const label = caption.getBoundingClientRect(), button = date.getBoundingClientRect();
                const value = date.querySelector('.bdp-value');
                return caption.textContent.includes('到达站') && value.scrollWidth <= value.clientWidth + 1 &&
                    (label.top >= button.bottom || label.left >= button.right + 4) &&
                    document.documentElement.scrollWidth <= innerWidth;
            }"""), width
        page.locator("[for=field_destination_site]").click()
        assert page.locator("#field_destination_site").evaluate("el => el === document.activeElement")


def test_yunda_quantity_preview_does_not_enable_issue_or_overwrite_freight():
    with browser_page() as (page, provider):
        provider.recheck_only = True
        page.locator("#field_freight_fee").fill("98.51")
        page.locator("#field_destination_site").fill("示例县")
        page.locator("#field_delivery_method").select_option("送货")
        page.locator("#field_payment_method").select_option("寄付")
        enter(page)
        page.locator("#field_quantity_lines").fill("100")
        page.locator('[data-carrier="yunda"] button').click()
        page.get_by_role("button", name="按实际件数复核韵达").click()
        page.get_by_text("韵达复核价 ¥19.60", exact=True).wait_for()
        panel = page.locator("[data-order-decision]").inner_text()
        assert "100 件 · 派送 · 示例网点" in panel and "收派费 ¥0" in panel and "计费重量 32 kg" in panel
        assert page.locator(".order-confirm").is_disabled()
        assert page.locator("#field_freight_fee").input_value() == "98.51"
        assert [p["action"] for p in provider.calls] == ["start", "quote", "select", "estimate"]
        page.locator("#field_quantity_lines").fill("101")
        assert "韵达复核价" not in page.locator("[data-order-decision]").inner_text()


def test_actual_page_automatically_requotes_and_never_updates_customer_money():
    with browser_page() as (page, provider):
        page.locator("#field_freight_fee").fill("98.51")
        page.locator("#field_destination_site").fill("示例县")
        page.locator("#field_delivery_method").select_option("送货")
        page.locator("#field_payment_method").select_option("寄付")
        enter(page)
        page.locator('[data-carrier="best"]').wait_for()
        assert [p["action"] for p in provider.calls] == ["start", "quote"]
        assert not any("freight_fee" in str(p) or "transfer_fee" in str(p) for p in provider.calls)
        assert page.locator("[data-order-results] img").count() == 0
        assert page.get_by_text("电话：无数据", exact=True).count() == 3
        assert "特殊区域：<img" in page.locator("[data-order-results]").inner_text()
        page.locator('[data-carrier="best"] button').click()
        page.locator('[data-carrier="best"] .order-price').wait_for()
        assert page.locator('[data-carrier="yunda"] .order-price').text_content() == "¥0"
        page.locator('[data-carrier="yunda"] button').click()
        assert page.locator(".order-confirm").is_disabled()
        page.get_by_role("button", name="按本票资料核价").click()
        page.get_by_text("平台开单价 ¥1.50", exact=True).wait_for()
        assert "计费重量 31 kg" in page.locator("[data-order-decision]").inner_text()
        page.locator(".order-confirm").click()
        page.get_by_text("加收提示发生变化，请重新选择。", exact=True).wait_for()
        assert page.locator(".order-confirm").count() == 0
        assert page.locator("#field_freight_fee").input_value() == "98.51"
        assert page.url == PAGE and [p["action"] for p in provider.calls].count("confirm") == 1
        assert provider.calls[-1]["manual_form"]["field_freight_fee"] == "98.51"
        assert set(provider.calls[-1]["manual_form"]) == LocalDocFlowApp._MANUAL_EDIT_FORM_FIELDS
        assert all("manual_form" not in r for r in provider.calls[:-1])
        provider.missing_contract = True
        page.locator('[data-carrier="ronghui"] button').click()
        page.locator(".order-confirm").wait_for()
        assert page.locator(".order-confirm").is_disabled()
        page.locator("#field_weight_kg").fill("45")
        assert not page.locator(".order-confirm").count()
        page.locator('[data-carrier="yunda"]').wait_for()
        assert provider.calls[-1]["fields"]["weight_kg"] == "45"


def paste(page):
    page.get_by_role("button", name="粘贴客户消息").click()
    page.locator("[data-order-message-input]").fill("示例乙 13800000000 示例市高新区样本路12号\n配件2件 30公斤 0.12方")
    page.locator("[data-order-message-apply]").click()


@pytest.mark.parametrize("width,height", [(390, 844), (1440, 900)])
def test_pasted_message_populates_one_ticket_and_queries_without_choosing(width, height):
    with browser_page(width, height) as (page, provider):
        paste(page)
        page.locator('[data-carrier="best"]').wait_for()
        assert [p["action"] for p in provider.calls] == ["parse_text", "start", "quote"]
        assert not page.locator("[data-order-message-input]").input_value()
        for key, value in INPUT.items():
            assert page.locator("#field_" + key).input_value() == value
        assert page.locator("[data-carrier]").count() == 3
        assert not page.locator(".order-confirm").count()
        assert not page.locator("#field_freight_fee").input_value()
        assert not provider.view["selected"]


def test_partial_customer_contact_is_saved_without_guessing_volume_or_requesting_prices():
    with browser_page(667, 375) as (page, provider):
        respond = provider.respond

        def partial(params):
            data = respond(params)
            if params["action"] == "parse_text":
                data["fields"].pop("volume_m3")
            return data

        provider.respond = partial
        page.get_by_role("button", name="粘贴客户消息").click()
        box = page.locator("[data-order-message-apply]").bounding_box()
        assert box and box["y"] + box["height"] <= 375
        page.locator("[data-order-message-input]").fill("示例乙 13800000000 示例市高新区样本路12号")
        page.locator("[data-order-message-apply]").click()
        page.get_by_text("已暂存本人草稿。", exact=False).wait_for()
        assert [p["action"] for p in provider.calls] == ["parse_text", "start"]
        assert not page.locator("#field_volume_m3").input_value() and "volume_m3" not in provider.view["fields"]


def test_cancelled_response_cannot_reappear_in_next_dialog_or_overwrite_another_recipient():
    with browser_page(390, 844) as (page, provider):
        provider.delay = "parse_text"
        with page.expect_request(lambda r: r.url == ORDER and r.post_data_json["action"] == "parse_text"):
            paste(page)
        page.get_by_role("button", name="取消", exact=True).click()
        page.locator("[data-order-message]").wait_for(state="hidden")
        page.locator("#field_receiver_name").fill("原来的收件人")
        page.get_by_role("button", name="粘贴客户消息").click()
        route, body = provider.held
        route.fulfill(body=body, content_type="application/json")
        page.locator("[data-order-message-input]").fill("一票示例")
        page.locator("[data-order-message-apply]").click()
        page.locator("[data-order-message-error]").wait_for()
        assert "未混入" in page.locator("[data-order-message-error]").inner_text()
        assert page.locator("#field_receiver_name").input_value() == "原来的收件人"
        assert not page.locator("#field_weight_kg").input_value()
        assert [p["action"] for p in provider.calls] == ["parse_text", "parse_text"]


@pytest.mark.parametrize("verified", [True, False])
def test_owner_draft_link_is_read_only_and_checks_its_source(verified):
    with browser_page(390, 844) as (page, provider):
        provider.key = "a5e5d364-b784-5567-aeed-a65bf10d404e"
        provider.view = {"id": provider.key, "kind": "order", "version": 1, "phase": "draft", "editable": True,
                         "fields": INPUT, "from_codex": verified, "message": "", "selected": "", "missing": []}
        page.goto(PAGE + "#draft=" + provider.key)
        page.reload()
        if verified:
            page.get_by_text("已载入 Codex 草稿", exact=False).wait_for()
            assert page.locator("#field_receiver_name").input_value() == INPUT["receiver_name"]
        else:
            page.get_by_text("未核实本人这票草稿", exact=False).wait_for()
            assert not page.locator("#field_receiver_name").input_value()
        assert provider.calls == [{"action": "status", "id": provider.key}]


def test_browser_extension_reference_only_for_an_unchanged_selection():
    with browser_page() as (page, provider):
        provider.missing_contract = True
        enter(page)
        page.locator('[data-carrier="yunda"] button').click()
        reference = page.locator("[data-order-prefill]")
        reference.wait_for()
        assert json.loads(reference.get_attribute("data-order-prefill")) == {
            "id": provider.key, "version": provider.view["version"], "offer": provider.view["selected"], "platform": "yunda"}
        assert page.locator(".order-confirm").is_disabled()
        assert page.locator('a[href="/ocr/order-prefill.zip"]').is_visible()
        assert "prefill" not in [call["action"] for call in provider.calls]
        page.locator("#field_weight_kg").fill("31")
        assert reference.count() == 0
        assert page.locator('a[href="/ocr/order-prefill.zip"]').count() == 0


def test_later_input_disables_old_quote_and_requeries_without_erasing_fields():
    with browser_page() as (page, provider):
        provider.delay = "quote"
        with page.expect_request(lambda r: r.url == ORDER and r.post_data_json["action"] == "quote"):
            enter(page)
        page.get_by_text("正在查询三家系统价…", exact=True).wait_for()
        assert provider.held
        page.locator("#field_volume_m3").fill("0.5")
        route, body = provider.held
        route.fulfill(body=body, content_type="application/json")
        page.locator('[data-carrier="yunda"]').wait_for()
        assert page.locator("#field_volume_m3").input_value() == "0.5"
        assert [r["fields"]["volume_m3"] for r in provider.calls if r["action"] == "quote"] == ["0.12", "0.5"]


def test_mobile_photo_draft_history_and_local_isolated_evaluation():
    with browser_page(390, 844) as (page, provider):
        page.locator("#field_receiver_name").fill("已核对姓名")
        page.locator("[data-order-image]").set_input_files(
            {"name": "one.png", "mimeType": "image/png", "buffer": image_bytes()})
        page.locator('[data-carrier="yunda"]').wait_for()
        assert page.locator("#field_receiver_name").input_value() == "已核对姓名"
        assert page.locator("#field_weight_kg").input_value() == INPUT["weight_kg"]
        page.locator('[data-order-command="jump"]').click()
        assert page.locator("#order-panel-title").bounding_box()["y"] < 60
        for w, h in ((320, 740), (667, 375), (720, 450), (1440, 900)):
            page.set_viewport_size({"width": w, "height": h})
            assert page.evaluate("""() => ['.manual-workbench','.manual-side','.order-panel'].every(
                s => document.querySelector(s).scrollWidth <= document.querySelector(s).clientWidth + 1)""")
        page.set_viewport_size({"width": 390, "height": 844})
        page.locator('[data-order-command="recent"]').click()
        page.locator(".order-history-item").click()
        page.locator('[data-order-command="settings"]').click()
        page.locator("[data-order-benchmark]").wait_for()
        cases = [{"file": "sample.png", "group": "printed", "split": "development",
                  "fields": {"receiver_name": "示例乙"}}]
        page.locator("[data-order-samples]").set_input_files([
            {"name": "sample.png", "mimeType": "image/png", "buffer": image_bytes()},
            {"name": "sample.json", "mimeType": "application/json", "buffer": json.dumps(cases).encode()}])
        assert page.locator("[data-order-run]").is_disabled()
        page.locator("[data-order-consent]").check()
        page.locator("[data-order-run]").click()
        page.locator(".order-report-item").first.wait_for()
        assert "整票免修改 1/1" in page.locator(".order-report-item").first.inner_text()
        assert "未取得实测成绩" in page.locator(".order-report-item").last.inner_text()
        assert "undefined" not in page.locator("[data-order-report]").inner_text()
        page.locator("[data-order-consent]").check()
        page.locator("[data-order-samples]").set_input_files([])
        assert page.locator("[data-order-run]").is_disabled()
        assert not page.locator("[data-order-consent]").is_checked()
        assert not page.locator(".order-report-item").count()
        assert [r["action"] for r in provider.calls][-2:] == ["compare", "report"]
        assert provider.engine == "qwen"
        assert page.locator("#field_receiver_name").input_value() == "已核对姓名"
        assert not page.evaluate("Object.values(localStorage).some(v => v.includes('已核对姓名'))")


def test_switch_dialog_holds_queued_save_and_only_resumes_it_on_cancel():
    with browser_page() as (page, provider):
        name = page.locator("#field_sender_name")
        name.fill("第一票")
        page.locator("[data-order-command=save]").click()
        next_ticket = page.locator("[data-order-command=next]")
        next_ticket.wait_for()
        saved = [r for r in provider.calls if r["action"] == "save"]
        name.fill("继续修改")
        next_ticket.click()
        page.locator("[data-bf-cancel]").wait_for()
        page.wait_for_timeout(1150)
        assert [r for r in provider.calls if r["action"] == "save"] == saved
        with page.expect_response(lambda r: r.url == ORDER and r.request.post_data_json["action"] == "save"):
            page.keyboard.press("Escape")
        assert name.input_value() == "继续修改"
        assert provider.view["fields"]["sender_name"] == "继续修改"
        name.fill("待丢弃")
        next_ticket.click()
        page.locator("[data-bf-ok]").wait_for()
        page.wait_for_timeout(1150)
        page.locator("[data-bf-ok]").click()
        page.locator("#field_sender_name:focus").wait_for()
        page.wait_for_timeout(1000)
        assert not name.input_value()
        assert next_ticket.is_hidden()
        assert provider.view["fields"]["sender_name"] == "继续修改"
        assert len([r for r in provider.calls if r["action"] == "save"]) == len(saved) + 1


@pytest.mark.parametrize("width,height", [(390, 844), (320, 740), (720, 450)])
def test_next_ticket_keeps_operator_print_preference_and_reinitializes_date_and_contact_context(width, height):
    with browser_page(width, height) as (page, provider):
        date = page.locator("#field_open_date")
        assert date.input_value()
        page.locator("[name=auto_print]").uncheck()
        date.evaluate("el => { el.value = '2020-05-12'; }")
        page.locator("[data-quick-parse-input]").fill("合成收件人 13800000000 湖南省邵阳市双清区虚构路1号")
        page.locator("[data-quick-parse-apply]").click()
        note = page.locator("[data-quick-parse-note]")
        assert "合成收件人" in note.inner_text()
        page.locator("[data-order-command=save]").click()
        page.locator("[data-order-command=next]").click()
        page.locator("[data-bf-ok]").press("Enter")
        page.locator("#field_sender_name:focus").wait_for()
        today = page.evaluate("""() => {
            const d = new Date();
            return [d.getFullYear(),d.getMonth()+1,d.getDate()].map(n=>String(n).padStart(2,"0")).join("-");
        }""")
        assert date.input_value() == today
        assert not page.locator("[name=auto_print]").is_checked()
        assert note.is_hidden() and not note.text_content()
        assert not page.locator("#field_receiver_name").input_value()
        assert not page.locator("#field_receiver_phone").input_value()
        assert not page.locator("#field_receiver_address").input_value()
        assert page.locator("#field_sender_name:focus").count() == 1
        # Keyboard navigation must leave the whole field above the sticky action bar.
        seen = set()
        for _ in range(page.locator(".manual-scroll :is(input, textarea, select, button)").count()):
            field = page.locator(".manual-scroll :focus")
            if not field.count():
                break
            key = field.get_attribute("id")
            seen.add(key)
            assert field.evaluate("""field => {
                const r = field.getBoundingClientRect();
                return document.documentElement.scrollHeight <= innerHeight + 1 &&
                    [r.top + 3, r.top + r.height / 2, r.bottom - 3].every(y =>
                        field.contains(document.elementFromPoint(r.left + r.width / 2, y)));
            }"""), key
            page.keyboard.press("Tab")
        assert {"field_receiver_phone", "field_receiver_address", "field_freight_fee"} <= seen
        assert not any(p["action"] in {"select", "confirm"} for p in provider.calls)


def test_keyboard_close_rejects_out_of_order_settings_and_record_responses():
    with browser_page() as (page, provider):
        settings = page.locator('[data-order-command="settings"]')
        provider.delay = "settings"
        with page.expect_request(lambda r: r.url == ORDER and r.post_data_json["action"] == "settings"):
            settings.press("Enter")
        page.get_by_text("正在读取当前引擎…").wait_for()
        page.keyboard.press("Escape")
        page.locator("[data-order-settings]").wait_for(state="hidden")
        assert settings.evaluate("el => document.activeElement === el")
        provider.engine = "paddle"
        settings.press("Enter")
        current = page.locator(".order-engine-row").filter(has_text="当前引擎")
        current.wait_for()
        assert "PaddleOCR" in current.inner_text()
        route, body = provider.held
        route.fulfill(body=body, content_type="application/json")
        page.wait_for_load_state("networkidle")
        assert "PaddleOCR" in current.inner_text()
        page.keyboard.press("Escape")
        page.locator("[data-order-settings]").wait_for(state="hidden")
        provider.view = {"version": 4, "id": provider.key, "kind": "order", "phase": "draft",
                         "editable": True, "fields": INPUT, "message": "", "selected": "", "missing": []}
        recent = page.locator('[data-order-command="recent"]')
        recent.press("Enter")
        provider.delay = "status"
        with page.expect_request(lambda r: r.url == ORDER and r.post_data_json["action"] == "status"):
            page.locator(".order-history-item").press("Enter")
        page.keyboard.press("Escape")
        page.locator("[data-order-history]").wait_for(state="hidden")
        route, body = provider.held
        route.fulfill(body=body, content_type="application/json")
        page.wait_for_function("!document.querySelector('[data-order-command=recent]').disabled")
        assert not page.locator("#field_receiver_name").input_value()
        assert page.locator('[data-order-command="next"]').is_hidden()


@pytest.mark.parametrize("invalid", [{"payment_method": "收件人待定"}, {"volume_m3": "待核对"}])
def test_incompatible_record_cannot_partially_replace_the_current_form(invalid):
    with browser_page() as (page, provider):
        sender = page.locator("#field_sender_name")
        sender.fill("原票发货人")
        page.locator('[data-order-command="save"]').click()
        page.locator('[data-order-command="next"]').wait_for()
        original = page.locator("#manual-waybill-form").evaluate("f => Array.from(new FormData(f))")
        provider.view.update(version=2, fields={**INPUT, "delivery_method": "派送", "payment_method": "寄付", **invalid})
        page.locator('[data-order-command="recent"]').click()
        page.locator(".order-history-item").click()
        page.locator("[data-order-history-body] .order-error").wait_for()
        assert page.locator("#manual-waybill-form").evaluate("f => Array.from(new FormData(f))") == original
        page.keyboard.press("Escape")
        provider.view.update(version=3, fields={**INPUT, "delivery_method": "派送", "payment_method": "寄付"})
        page.locator('[data-order-command="recent"]').click()
        page.locator(".order-history-item").click()
        page.locator("[data-order-history]").wait_for(state="hidden")
        assert sender.input_value() == INPUT["sender_name"]
        assert page.locator("#field_delivery_method").input_value() == "送货"
        assert page.locator("#field_payment_method").input_value() == "寄付"


def test_payment_review_is_shown_before_selection_and_never_sends_money():
    with browser_page() as (page, provider):
        original = provider.respond
        reason = "本票涉及代收，请人工核对。可询价，不能按普通报价出单。"

        def guarded(params):
            view = original(params)
            if params["action"] in {"quote", "select"}:
                view.update(review_reason=reason, can_confirm=False)
                if params["action"] == "select":
                    view.update(blocked=reason)
            return view

        provider.respond = guarded
        page.locator("#field_cod_amount").fill("752.31")
        enter(page)
        page.get_by_text(reason, exact=True).wait_for()
        assert provider.calls[-1]["financial_review"] is True
        page.locator('[data-carrier="yunda"] button').press("Enter")
        page.locator(".order-confirm").wait_for()
        assert page.locator(".order-confirm").is_disabled()
        assert page.get_by_text(reason, exact=True).count() == 1
        assert all("752.31" not in str(item) and item["action"] != "confirm" for item in provider.calls)


def test_order_page_only_uses_trusted_context_and_keeps_unrelated_json_limit():
    app = object.__new__(LocalDocFlowApp)
    app.settings = SimpleNamespace(agent_timeout_seconds=3)
    administrator = {"id": 7, "username": "fixture", "control_plane_role": "admin"}
    outcomes, calls = [], []
    app._control_plane_success = lambda _h, status, data: outcomes.append((status, data))
    app._control_plane_error = lambda _h, status, code, *a, **kw: outcomes.append((status, code))
    app._require_same_origin_write = lambda h: h.allowed

    def invoke(method, route, **kwargs):
        calls.append((method, route, kwargs))
        return {"ok": True, "data": {"engine": "qwen"}}

    def send(payload, *, permit=True, user=administrator, rid=None):
        body = json.dumps(payload).encode()
        handler = SimpleNamespace(current_admin_user=user, allowed=permit, rfile=BytesIO(body),
                                  headers={"X-Browser-Request-UUID": str(uuid4()) if rid is None else rid,
                                           "Content-Type": "application/json", "Content-Length": str(len(body))})
        app._handle_waybill_order(handler)
        return handler

    app._agent_request = invoke
    send({"action": "settings"}, permit=False)
    send({"action": "settings"}, user=None)
    send({"action": "confirm"}, rid="")
    send({"action": "open", "id": str(uuid4())})
    send({"action": "convert", "id": str(uuid4())})
    assert not calls
    assert [x[0] for x in outcomes] == [403, 400, 400, 400]
    text = {"action": "parse_text", "text": "演练甲 13800000000 虚构市样本区演练路8号"}
    send(text)
    _, _, request = calls.pop()
    assert request["payload"]["params"] == text and request["console_principal"]["actor_id"] == "7"
    large = {"action": "recognize", "image": "A" * (300 * 1024)}
    handler = send(large)
    assert outcomes[-1][0] == 200
    method, path, meta = calls.pop()
    assert (method, path) == ("POST", "/internal/v1/mcp/business/waybill-order")
    assert meta["console_principal"]["actor_id"] == "7"
    assert meta["payload"]["params"] == large
    assert meta["payload"]["request_id"] == handler.headers["X-Browser-Request-UUID"]
    handler.rfile.seek(0)
    assert app._read_control_plane_json(handler) is None
    assert outcomes[-1][0] == 413


def test_first_price_can_be_picked_before_another_account_returns_and_remark_does_not_requote():
    with browser_page() as (page, provider):
        provider.delay = "quote"
        with page.expect_request(lambda r: r.url == ORDER and r.post_data_json["action"] == "quote") as request:
            enter(page)
        page.get_by_text("正在查询三家系统价…", exact=True).wait_for()
        rid = request.value.headers["x-browser-request-uuid"]
        route, _ = provider.held
        rows = provider.view["providers"]
        provider.view.update(phase="quoting", providers=[rows[1]], round=rid)
        page.locator('[data-carrier="yunda"] button').click()
        page.locator('[data-carrier="yunda"] .order-picked').wait_for()
        assert not page.locator('[data-carrier="best"]').count()
        page.locator("#field_remark").fill("补充包装说明")
        selected = provider.view["selected"]
        provider.view.update(version=4, phase="selected", providers=rows)
        old = provider.respond

        def save(params):
            if params["action"] == "save":
                provider.calls.append(params)
                provider.view.update(version=5, fields=params["fields"])
                return provider.view
            return old(params)

        provider.respond = save
        with page.expect_response(lambda r: r.url == ORDER and r.request.post_data_json["action"] == "save"):
            route.fulfill(json={"ok": True, "data": provider.view})
        assert provider.view["selected"] == selected and provider.view["fields"]["remark"] == "补充包装说明"
        assert [p["action"] for p in provider.calls].count("quote") == 1
        assert page.locator('[data-carrier="yunda"] .order-picked').is_visible()


def test_draft_manual_save_posts_once_and_failed_preview_only_reopens_preview():
    with browser_page() as (page, provider):
        page.locator("#field_destination_site").fill("示例县")
        page.locator("#field_payment_method").select_option("寄付")
        page.locator("#field_delivery_method").select_option("送货")
        enter(page)
        page.locator('[data-carrier="yunda"]').wait_for()
        page.locator("[data-manual-save]").click()
        page.get_by_text("已保存，打印预览未打开。", exact=False).wait_for()
        page.get_by_role("button", name="重新打开博益单预览").click()
        assert [p["action"] for p in provider.calls] == ["start", "quote", "save_boyi"]
        assert page.locator("#field_waybill_no").input_value() == "BY00008"
        assert page.locator("[data-manual-form]").evaluate("f => f.inert")


def test_platform_confirmation_uses_the_same_full_manual_validation():
    from console.tests.test_manual_waybill_edit import build_app, edit_fields, JsonHandler
    app = build_app()
    sent = []
    app._control_plane_write_context = lambda h: {"_console_principal": {"actor_id": "7"}}
    app._agent_request = lambda *a, **kw: sent.append(kw["payload"]["params"]) or {"ok": True, "data": {}}
    app._control_plane_success = lambda *a, **kw: None
    app._control_plane_error = lambda *a, **kw: None

    def post(**kwargs):
        handler = JsonHandler({"action": "confirm", "id": str(uuid4()), "version": 2, "offer": "choice", **kwargs})
        handler.headers["X-Browser-Request-UUID"] = str(uuid4())
        app._handle_waybill_order(handler)

    post(manual=edit_fields())
    post(manual_form=edit_fields(field_open_date=""))
    post(manual_form=edit_fields(field_freight_fee="未知"))
    assert not sent and not app._validate_active_waybill_entry_extensions.called
    app._validate_active_waybill_entry_extensions.return_value = (False, "暂不可用")
    post(manual_form=edit_fields())
    assert not sent
    app._validate_active_waybill_entry_extensions.return_value = (True, "")
    post(manual_form=edit_fields(field_freight_fee="0", field_transfer_fee=""))
    assert len(sent) == 1
    manual = sent[0]["manual"]
    assert manual["weight_volume"] == "10kg / 0.1m³"
    assert manual["freight_fee"] == "0.00" and manual["transfer_fee"] == ""
    assert "waybill_no" not in manual and "manual_form" not in sent[0]


def test_labels_only_after_confirmed_link_and_never_reissue():
    with browser_page() as (page, provider):
        enter(page)
        page.locator('[data-carrier="yunda"]').wait_for()
        page.evaluate("""() => {
          window.requests = [];
          addEventListener("message", e => {
            if (e.data?.type !== "boyi:original-label") return;
            requests.push(e.data);
            postMessage({type:"boyi:original-label-result",ok:true,requestId:e.data.requestId},location.origin);
          });
        }""")
        lookup = {"ok": True, "can_print": True, "waybill": {
            "id": 8, "source": "manual", "waybill_no": "BY00008", "platform": "yunda", "platform_no": "TEST-001",
            "label_types": ["child", "receipt"], "receipt_required": True}}
        page.route("**/electronic-labels/lookup?number=BY00008", lambda route: route.fulfill(json=lookup))
        provider.view.update(phase="link_pending", version=4, manual_id=8, manual_number="BY00008", editable=False,
                             receipt={"platform": "yunda", "number": "TEST-001", "system_price": "0"})
        page.locator('[data-order-command="refresh"]').click()
        page.get_by_text("只核对本地关联", exact=True).wait_for()
        assert page.get_by_text("打印子单标签", exact=True).count() == 0
        provider.view.update(phase="issued", version=5)
        provider.view["fields"]["receipt_required"] = True
        page.locator('[data-order-command="refresh"]').click()
        page.get_by_text("打印子单标签", exact=True).wait_for()
        assert not page.evaluate("requests")
        for i, kind in enumerate(("子单", "回单"), 1):
            page.get_by_text(f"打印{kind}标签", exact=True).click()
            page.wait_for_function(f"requests.length === {i}")
            page.get_by_text("已打开原站。", exact=False).wait_for()
        assert [(r["kind"], r["platform"], r["number"]) for r in page.evaluate("requests")] == [
            ("child", "yunda", "TEST-001"), ("receipt", "yunda", "TEST-001")]
        lookup["waybill"]["platform_no"] = "CHANGED"
        page.get_by_text("打印子单标签", exact=True).click()
        page.get_by_text("运单绑定或标签状态已变化", exact=False).wait_for()
        assert page.evaluate("requests.length") == 2
        assert not any(r["action"] in ("confirm", "reconcile", "save_boyi") for r in provider.calls)
