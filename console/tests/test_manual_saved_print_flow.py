"""Offline saved-waybill navigation tests; all browser requests are intercepted."""

import json
from base64 import b64decode
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import parse_qs, urlencode, urlparse

import pytest
from jinja2 import Environment, FileSystemLoader, select_autoescape
from PIL import Image, ImageOps

from console.app import LocalDocFlowApp
from console.app_support import ActionResult, ui_label
from console.database import MANUAL_PAYMENT_METHODS


CONSOLE_DIR = Path(__file__).resolve().parents[1]
ORIGIN = "https://console.test"
FRAME_PATH = "/ocr/boyi/frame"
SAVED_ROW = {
    "id": 41,
    "source": "manual",
    "waybill_no": "BY00041",
    "open_date": "2026-01-02",
    "destination_site": "测试市",
    "receiver_name": "合成收件人",
    "receiver_phone": "00000000000",
    "receiver_address": "测试省测试市合成路1号",
    "sender_name": "合成发件人",
    "sender_phone": "00000000001",
    "sender_address": "测试省测试市合成路2号",
    "goods_name_lines": "合成货物",
    "package_type_lines": "纸箱",
    "quantity_lines": "2",
    "weight_volume": "10kg / 0.1m³",
    "delivery_method": "送货",
    "freight_fee": "12.30",
    "payment_method": "寄付",
    "receipt_required": 1,
    "remark": "仅离线测试",
    "internal_test_marker": "must-not-enter-print-payload",
}


@pytest.fixture
def app():
    instance = object.__new__(LocalDocFlowApp)
    instance.repository = Mock()
    instance.repository.count_by_status.return_value = {}
    instance.repository.list_documents_by_status.return_value = []
    instance.repository.list_writers.return_value = []
    instance.repository.peek_next_manual_waybill_no.return_value = "BY00042"
    instance.repository.get_waybill.return_value = dict(SAVED_ROW)
    instance.settings = SimpleNamespace(app_title="离线测试", amap_api_key="", amap_security_code="")
    instance.template_store = Mock()
    instance.template_store.get_active_template_name.return_value = "test"
    instance.template_store.list_templates.return_value = []
    instance._get_template_spec_for_document = Mock(return_value={"fields": []})
    instance._load_waybill_entry_extensions = Mock(return_value=instance._empty_waybill_entry_extensions())
    instance._validate_active_waybill_entry_extensions = Mock(return_value=(True, ""))
    instance.task_queue = Mock()
    instance.task_queue.snapshot.return_value = {}
    instance.template_env = Environment(
        loader=FileSystemLoader(CONSOLE_DIR / "templates"),
        autoescape=select_autoescape(["html", "xml"]),
    )
    instance.template_env.globals.update(
        ui_label=ui_label,
        manual_payment_methods=MANUAL_PAYMENT_METHODS,
        current_admin_user=lambda: None,
        console_navigation=(),
    )
    instance._send_html = Mock()
    instance._redirect = Mock()
    instance._redirect_with_message = Mock()
    instance.service = SimpleNamespace(apply_manual_waybill=Mock(return_value=ActionResult(
        ok=True, message="合成运单已保存", waybill_id=41, waybill_no="BY00041",
    )))
    return instance


def render_frame(app, query=None):
    app._render_document(object(), None, {**(query or {}), "boyi_frame": ["1"]})
    return app._send_html.call_args.args[1]


@pytest.mark.parametrize("return_to", (FRAME_PATH, FRAME_PATH + "?tab=fixture", "/ocr", ""))
def test_save_and_print_redirects_to_entry_frame(app, return_to):
    values = {"auto_print": "1", "return_to": return_to}
    app._parse_urlencoded_form = Mock(return_value=values)
    handler = object()

    app._handle_manual_waybill(handler)

    app.service.apply_manual_waybill.assert_called_once_with(values)
    # The locked frame reports the save itself; no separate page notice.
    app._redirect_with_message.assert_not_called()
    target = urlparse(app._redirect.call_args.args[1])
    assert target.path == FRAME_PATH
    assert parse_qs(target.query)["saved_waybill_id"] == ["41"]
    assert "message" not in parse_qs(target.query)
    if "tab=" in return_to:
        assert parse_qs(target.query)["tab"] == ["fixture"]


@pytest.mark.parametrize("ok, auto_print", ((True, ""), (False, "1")))
def test_nonprinting_or_failed_save_does_not_schedule_preview(app, ok, auto_print):
    app._parse_urlencoded_form = Mock(return_value={"auto_print": auto_print, "return_to": FRAME_PATH})
    app.service.apply_manual_waybill.return_value = ActionResult(
        ok=ok, message="合成保存结果", waybill_id=41 if ok else None,
    )
    app._handle_manual_waybill(object())
    args = app._redirect_with_message.call_args.args
    assert args[1] == FRAME_PATH
    assert args[3] == ("success" if ok else "warning")


def test_saved_waybill_is_read_with_manual_source_and_safe_payload(app):
    html = render_frame(app, {"saved_waybill_id": ["41"]})
    app.repository.get_waybill.assert_called_once_with(41, source="manual")
    assert "BY00041" in html
    assert "must-not-enter-print-payload" not in html
    assert 'value="BY00042"' in html


PRINT_MOCK = """(() => {
  if (location.origin !== 'https://console.test') return;
  const state = window.top;
  state.__printEvents ||= [];
  state.__printPayloads ||= [];
  state.__printerIndexes ||= [];
  state.__copies ||= [];
  const lodop = {
    GET_PRINTER_COUNT: () => 1,
    GET_PRINTER_NAME: () => 'Synthetic Label Printer',
    PRINT_INIT() {}, SET_PREVIEW_WINDOW() {},
    SET_PRINT_COPIES(value) { state.__copies.push(value); },
    SET_PRINTER_INDEX(value) { state.__printerIndexes.push(value); },
    PREVIEW() { state.__printEvents.push('preview'); },
    PRINT() { state.__printEvents.push('print'); }
  };
  window.BoyiCLodop = {
    getInstance: async () => {
      if (state.__failPrint) throw new Error('C-Lodop service not found');
      return lodop;
    },
    getLoadErrors: () => []
  };
  window.WaybillLabelLodop = {
    applyTemplate: async (_lodop, data) => state.__printPayloads.push(structuredClone(data))
  };
  window.WaybillLabelHtml = {renderPreview: async () => {}, buildHtml: async () => ''};
})();
"""


@pytest.fixture(scope="module")
def browser():
    playwright_api = pytest.importorskip("playwright.sync_api")
    with playwright_api.sync_playwright() as runtime:
        if not Path(runtime.chromium.executable_path).is_file():
            pytest.skip("Chromium is required for saved-print browser regressions")
        with runtime.chromium.launch() as instance:
            yield instance


@pytest.fixture
def browser_page(app, browser):
    with browser.new_context(viewport={"width": 1600, "height": 1100}) as context:
        context.add_init_script(PRINT_MOCK)
        page = context.new_page()
        page.set_default_timeout(5000)
        requests = []
        updates = []
        page_errors = []
        page.on("pageerror", lambda error: page_errors.append(str(error)))

        def serve(route):
            request = route.request
            parsed = urlparse(request.url)
            requests.append((request.method, parsed.path))
            if parsed.netloc != "console.test":
                route.abort()
            elif parsed.path == "/fixture":
                source = parse_qs(parsed.query).get("src", [FRAME_PATH])[0]
                route.fulfill(content_type="text/html", body=(
                    '<main data-test-shell><iframe name="entry" width="1500" height="1000" '
                    f'src="{source}"></iframe></main>'
                ))
            elif parsed.path == FRAME_PATH:
                route.fulfill(content_type="text/html", body=render_frame(app, parse_qs(parsed.query)))
            elif parsed.path == "/waybills/manual":
                app._parse_urlencoded_form = Mock(return_value={
                    key: values[0] for key, values in parse_qs(request.post_data or "").items()
                })
                app._redirect.reset_mock()
                app._redirect_with_message.reset_mock()
                app._handle_manual_waybill(object())
                redirect = app._redirect.call_args or app._redirect_with_message.call_args
                target = redirect.args[1]
                # Playwright does not re-route an intercepted redirect chain.
                # Exercise the server-selected target without any real network.
                route.fulfill(content_type="text/html", body=(
                    f"<script>location.replace({json.dumps(target)})</script>"
                ))
            elif parsed.path == "/waybills/41/edit-data":
                json_reply(route, lambda: app._handle_manual_waybill_edit_data(object(), 41, parse_qs(parsed.query)))
            elif parsed.path == "/waybills/41/print-data":
                json_reply(route, lambda: app._handle_waybill_print_data(object(), 41, parse_qs(parsed.query)))
            elif parsed.path == "/waybills/41/manual-update":
                body = json.loads(request.post_data or "{}")
                updates.append({"headers": request.headers, "body": body})
                changed = {**SAVED_ROW, **{
                    name.removeprefix("field_"): value for name, value in body["fields"].items()
                    if name not in {"field_weight_kg", "field_volume_m3"}
                }}
                app.repository.get_waybill.return_value = changed
                route.fulfill(content_type="application/json", body=json.dumps({
                    "ok": True, "outcome": "UPDATED", "changes": [], "message": "运单已修改",
                }))
            elif parsed.path in {
                "/static/js/clodop_loader.js", "/static/js/waybill_label_lodop.js",
                "/static/js/waybill_label_html.js",
            }:
                route.fulfill(content_type="text/javascript", body="")
            elif parsed.path.startswith("/static/"):
                asset = CONSOLE_DIR / parsed.path.lstrip("/")
                if asset.is_file():
                    route.fulfill(path=str(asset))
                else:
                    route.abort()
            else:
                route.abort()

        def json_reply(route, call):
            app._send_json = Mock()
            call()
            status, payload = app._send_json.call_args.args[1:3]
            route.fulfill(status=int(status), content_type="application/json", body=json.dumps(payload))

        context.route("**/*", serve)
        yield SimpleNamespace(page=page, requests=requests, errors=page_errors, updates=updates)


def open_frame(page, source=FRAME_PATH):
    page.goto(ORIGIN + "/fixture?" + urlencode({"src": source}))
    frame = page.frame(name="entry")
    assert frame is not None
    return frame


def save_synthetic_waybill(frame):
    form_values = {
        "open_date": "2026-01-02", "destination_site": "测试市",
        "receiver_name": "合成收件人", "receiver_phone": "00000000000",
        "receiver_address": "测试省测试市合成路1号", "goods_name_lines": "合成货物",
        "package_type_lines": "纸箱", "quantity_lines": "2", "freight_fee": "12.30",
    }
    for name, value in form_values.items():
        frame.locator(f"#field_{name}").fill(value)
    frame.locator("#field_delivery_method").select_option("送货")
    frame.locator("#field_payment_method").select_option("寄付")
    frame.locator('[name="auto_print"]').check()
    frame.locator('[data-manual-form] button[type="submit"]').click()


@pytest.mark.parametrize("receipt", [False, True])
@pytest.mark.parametrize(("dpi", "dots"), [(203, (600, 800)), (300, (886, 1181))])
def test_boyi_preview_uses_full_75x100_label_at_native_printer_resolution(browser_page, dpi, receipt, dots):
    page = browser_page.page
    # Exercise the real template, fonts and PNG composition, mocking only C-Lodop.
    page.route("**/static/js/waybill_label_*.js?*", lambda route: route.fulfill(
        path=CONSOLE_DIR / urlparse(route.request.url).path.lstrip("/")
    ))
    frame = open_frame(page)
    result = frame.evaluate("""async ({dpi, receipt}) => {
        const lodop = await BoyiCLodop.getInstance();
        const calls = {sizes: [], modes: {}, images: []};
        lodop.PRINT_INIT = name => { calls.task = name; };
        lodop.SET_PRINT_PAGESIZE = (...args) => calls.sizes.push(args);
        lodop.SET_PRINT_MODE = (name, value) => { calls.modes[name] = value; };
        lodop.ADD_PRINT_IMAGE = (top, left, width, height, html) => {
            calls.images.push([top, left, width, height]);
            const img = new DOMParser().parseFromString(html, "text/html").images[0];
            calls.src = img.src;
        };
        const data = {waybill_no: "BY00041", receipt_required: receipt,
            receiver_address: "测试省示例市测试区合成街道一号示例物流园区二号仓库三楼最东侧收货处",
            remark: "合成面单"};
        const settings = {printer_name: 'Synthetic Label Printer', print_dpi: dpi,
            print_offset_x: 4, print_offset_y: -2, print_template_scale: 94, print_orientation: 2};
        await BoyiWaybillPrint.preview(data, settings);
        const label = WaybillLabelHtml;
        const preview = new DOMParser().parseFromString(await label.buildHtml(data, settings), "text/html");
        const paper = preview.querySelector(".ys-waybill-label");
        calls.paper = [paper.style.width, paper.style.height];
        calls.sameImage = preview.images[0].src === calls.src;
        const items = label.buildDynamicItems(label.normalizeData(data));
        const address = items.find(i => i.field === "recipientAddress");
        calls.address = [address.lines.length, address.px, address.pitch];
        calls.baselines = items.map(item => [item.field, item.baseline]);
        return calls;
    }""", {"dpi": dpi, "receipt": receipt})
    assert result["task"] == ""
    assert result["sizes"] == [[0, "75mm", "100mm", "CreateCustomPage"]]
    assert result["modes"]["POS_BASEON_PAPER"] is True
    assert result["images"] == [["0mm", "0mm", "75mm", "100mm"]]
    assert result["paper"] == ["75mm", "100mm"]
    assert result["sameImage"] and result["address"] == [3, 50, 58]
    assert dict(result["baselines"]) == {"waybillNo": 348, "recipientAddress": 568, "remark": 1529}
    # Check the actual ink on the label, including the top and bottom feed margins.
    with Image.open(BytesIO(b64decode(result["src"].split(",", 1)[1]))) as image:
        assert image.size == dots
        left, top, right, bottom = ImageOps.invert(image.convert("L")).getbbox()
        pitch = 8 if dpi == 203 else 300 / 25.4
        margins = [left, top, image.width - right, image.height - bottom]
        assert [value / pitch for value in margins] == pytest.approx([2.5, 2, 2.5, 2], abs=1 / pitch)
    assert page.evaluate("window.__printerIndexes") == [0]
    assert page.evaluate("window.__printEvents") == ["preview"]


def test_save_opens_native_preview_once_and_refresh_keeps_new_draft(app, browser_page):
    page = browser_page.page
    frame = open_frame(page)
    page.evaluate("""localStorage.setItem('shipnow.manual.printerSettings', JSON.stringify({
        printer_name: 'Synthetic Label Printer', print_copies: '2'
    }))""")
    save_synthetic_waybill(frame)
    page.wait_for_function("window.__printEvents.length === 1")

    assert page.evaluate("window.__printEvents") == ["preview"]
    assert frame.url == ORIGIN + FRAME_PATH
    assert len(page.frames) == 2
    assert frame.locator("[data-boyi-frame-root]").count() == 1
    assert frame.locator("[data-entry-tabs-root]").count() == 0
    # The saved waybill stays on screen, locked, with 修改 / 新增 instead of 保存.
    frame.wait_for_selector("[data-manual-form].is-locked")
    assert frame.locator("#field_waybill_no").input_value() == "BY00041"
    assert frame.locator("#field_receiver_name").input_value() == SAVED_ROW["receiver_name"]
    assert frame.locator("#field_receiver_name").is_disabled()
    assert frame.locator("#field_receipt_required").is_checked()
    assert frame.locator("[data-manual-edit]").is_visible()
    assert frame.locator("[data-manual-new]").is_visible()
    assert not frame.locator("[data-manual-save]").is_visible()
    assert "合成运单已保存" not in frame.locator("body").inner_text()
    payload = page.evaluate("window.__printPayloads[0]")
    assert payload["waybill_no"] == "BY00041"
    assert payload["sender_address"] == SAVED_ROW["sender_address"]
    assert payload["receipt_required"] is True
    assert page.evaluate("window.__printerIndexes") == [0]
    assert page.evaluate("window.__copies") == [2]
    assert page.evaluate("JSON.parse(localStorage.getItem('shipnow.manual.printerSettings')).printer_name") == "Synthetic Label Printer"
    assert "internal_test_marker" not in payload
    assert all(not path.endswith("/print") for _method, path in browser_page.requests)

    frame.goto(frame.url)
    assert frame.locator("[data-saved-manual-preview]").count() == 0
    assert frame.locator("#field_waybill_no").input_value() == "BY00042"
    assert frame.locator("#field_receiver_name").input_value() == ""
    assert not frame.locator("[data-manual-form]").evaluate("form => form.classList.contains('is-locked')")
    assert page.evaluate("window.__printEvents") == ["preview"]
    app.service.apply_manual_waybill.assert_called_once()
    assert browser_page.requests.count(("POST", "/waybills/manual")) == 1
    assert not browser_page.errors


def test_failed_preview_can_retry_saved_snapshot_without_saving_again(app, browser_page):
    page = browser_page.page
    frame = open_frame(page)
    page.evaluate("window.__failPrint = true")
    save_synthetic_waybill(frame)
    feedback = frame.locator("[data-manual-feedback]")
    frame.wait_for_function("document.querySelector('[data-manual-feedback]')?.textContent.includes('勿重复保存')")
    assert "已保存" in feedback.inner_text()
    assert page.evaluate("window.__printEvents") == []
    frame.wait_for_selector("[data-manual-form].is-locked")
    page.evaluate("window.__failPrint = false")
    frame.locator("[data-saved-manual-preview]").click()
    page.wait_for_function("window.__printEvents.length === 1")
    assert page.evaluate("window.__printEvents") == ["preview"]
    assert page.evaluate("window.__printPayloads[0].receiver_name") == SAVED_ROW["receiver_name"]
    assert frame.locator("#field_receiver_name").input_value() == SAVED_ROW["receiver_name"]
    app.service.apply_manual_waybill.assert_called_once()
    assert browser_page.requests.count(("POST", "/waybills/manual")) == 1
    assert not browser_page.errors


@pytest.mark.parametrize("failure", ("missing", "exception", "invalid-id"))
def test_failed_saved_read_stops_print_and_retains_entry(app, browser_page, failure):
    if failure == "exception":
        app.repository.get_waybill.side_effect = RuntimeError("private-database-diagnostic")
    else:
        app.repository.get_waybill.return_value = None
    saved_id = "invalid" if failure == "invalid-id" else "41"
    page = browser_page.page
    frame = open_frame(page, FRAME_PATH + "?saved_waybill_id=" + saved_id)
    assert "已停止打印" in frame.locator('[role="alert"]').inner_text()
    assert "private-database-diagnostic" not in frame.content()
    assert frame.locator("[data-saved-manual-preview]").count() == 0
    assert frame.locator("[data-boyi-frame-root]").count() == 1
    assert page.evaluate("window.__printEvents") == []
    app.service.apply_manual_waybill.assert_not_called()
    if failure == "invalid-id":
        app.repository.get_waybill.assert_not_called()
    else:
        app.repository.get_waybill.assert_called_once_with(41, source="manual")
    assert not browser_page.errors


def save_and_wait_locked(page, frame):
    save_synthetic_waybill(frame)
    page.wait_for_function("window.__printEvents.length === 1")
    frame.wait_for_selector("[data-manual-form].is-locked")


def test_edit_after_save_updates_same_waybill_and_reprints(app, browser_page):
    page = browser_page.page
    frame = open_frame(page)
    save_and_wait_locked(page, frame)

    frame.locator("[data-manual-edit]").click()
    assert not frame.locator("#field_receiver_name").is_disabled()
    assert frame.locator("[data-manual-save-label]").inner_text() == "保存修改"
    frame.locator("#field_receiver_name").fill("修改后收件人")
    frame.locator("[data-manual-save]").click()
    page.wait_for_function("window.__printEvents.length === 2")
    frame.wait_for_selector("[data-manual-form].is-locked")

    assert len(browser_page.updates) == 1
    update = browser_page.updates[0]
    body = update["body"]
    assert set(body) == {"request_id", "fingerprint", "fields"}
    assert update["headers"]["x-browser-request-uuid"] == body["request_id"]
    assert set(body["fields"]) == app._MANUAL_EDIT_FORM_FIELDS
    assert body["fields"]["field_receiver_name"] == "修改后收件人"
    assert body["fields"]["field_receipt_required"] == "1"
    assert body["fields"]["field_weight_kg"] == "10"
    assert page.evaluate("window.__printPayloads[1].receiver_name") == "修改后收件人"
    assert page.evaluate("window.__printPayloads[1].waybill_no") == "BY00041"
    assert frame.locator("#field_receiver_name").input_value() == "修改后收件人"
    assert frame.locator("#field_receiver_name").is_disabled()
    assert "已修改" in frame.locator("[data-manual-feedback]").inner_text()
    app.service.apply_manual_waybill.assert_called_once()
    assert browser_page.requests.count(("POST", "/waybills/manual")) == 1
    assert not browser_page.errors


def test_cancel_edit_restores_saved_values_and_new_opens_fresh_draft(app, browser_page):
    page = browser_page.page
    frame = open_frame(page)
    save_and_wait_locked(page, frame)

    frame.locator("[data-manual-edit]").click()
    frame.locator("#field_receiver_name").fill("未保存的改动")
    frame.locator("[data-manual-cancel-edit]").click()
    assert frame.locator("#field_receiver_name").input_value() == SAVED_ROW["receiver_name"]
    assert frame.locator("#field_receiver_name").is_disabled()
    assert not browser_page.updates

    frame.locator("[data-manual-new]").click()
    frame.wait_for_function("document.getElementById('field_waybill_no')?.value === 'BY00042'")
    assert frame.locator("#field_receiver_name").input_value() == ""
    assert not frame.locator("#field_receiver_name").is_disabled()
    assert frame.locator("[data-manual-save]").is_visible()
    assert not frame.locator("[data-manual-new]").is_visible()
    assert page.evaluate("window.__printEvents") == ["preview"]
    assert browser_page.requests.count(("POST", "/waybills/manual")) == 1
    assert not browser_page.errors
