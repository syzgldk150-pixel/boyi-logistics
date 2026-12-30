"""融辉问题件只在主动发布时上传图片。渲染首页和工作台，全部请求只在离线浏览器内处理。"""

from io import BytesIO
from urllib.parse import urlparse
from uuid import UUID

import pytest
from PIL import Image

from console.tests.test_manual_saved_print_flow import ORIGIN, app as app, browser as browser
from console.tests.test_spec_20261113_browser import serve_static

ACCOUNT = "synthetic-rh"
PROBLEM = {
    "platform": "ronghui", "account_id": ACCOUNT, "external_id": "SYNTH-PROBLEM-1",
    "source_direction": "received", "waybill_no": "SYNTH-WAYBILL-1", "status": "未回复",
    "registered_at": "2026-01-02 08:00:00",
}
FORM = {"platform": "ronghui", "reply_max": 500, "problem_cause": "请核实包装情况"}
UPLOAD = "/customer-service/problems/attachments/upload"
PUBLISH = "/customer-service/problems/publish"
SUBMIT = "[data-cs-publish-form] button[type=submit]"
PICKER = ".publish-images input[type=file]"
MESSAGE = "[data-cs-publish-message]"
FIELDS = {
    "bill_code": "SYNTHETIC-123", "problem_type": "合成问题", "owner_problem_type": "合成责任",
    "notice_site_code": "SYNTH-SITE", "notice_site": "合成网点", "problem_cause": "请核对包装情况，详见图片。",
}


def picture(name, color="steelblue"):
    data = BytesIO()
    Image.new("RGB", (4, 4), color).save(data, format="PNG")
    return {"name": name, "mimeType": "image/png", "buffer": data.getvalue()}


@pytest.fixture
def page(browser):
    with browser.new_context(viewport={"width": 1440, "height": 900}, reduced_motion="reduce") as context:
        page = context.new_page()
        page.set_default_timeout(5000)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        yield page
        assert not errors


def _open_page(page, app, *, portal=False):
    """Leave each upload pending until the test supplies the platform's answer."""
    uploads, publishes = [], []
    accounts = [
        {"account_id": ACCOUNT, "system": "ronghui", "name": "合成网点", "system_label": "融辉"},
        {"account_id": "second-rh", "system": "ronghui", "name": "合成网点乙", "system_label": "融辉"},
        {"account_id": "synthetic-yd", "system": "yunda", "name": "合成网点丙", "system_label": "韵达"},
    ]
    item = {"id": PROBLEM["external_id"], "title": "合成问题件", "content": FORM["problem_cause"],
            "occurred_at": PROBLEM["registered_at"], "reply": {**PROBLEM, "form": FORM}}
    row = {**PROBLEM, "problem_text": item["content"], "reply_form": FORM}
    template = "portal.html" if portal else "customer_service.html"
    path = "/" if portal else "/modules/customer-service"
    body = app.template_env.get_template(template).render(
        app_title="离线合成测试", message="", message_kind="info", accounts=accounts,
        settings={"ronghui_account_ids": [ACCOUNT], "yunda_account_ids": [], "poll_interval_sec": 60},
    )
    responses = {
        "/monitoring/summary": {"systems": [{"system": "ronghui", "label": "融辉", "status": "ok", "categories": [
            {"category_id": "ronghui:problems", "title": "问题件 · 未回复", "count": 1, "items_supported": True}]}]},
        "/monitoring/items": {"items": [item], "total": 1, "has_more": False},
        "/customer-service/problems/live-query": {"rows": [row]},
        "/customer-service/problems/detail": {"details": []},
        "/customer-service/problem-settings": {"accounts": accounts},
        "/customer-service/problems/ai-suggest": {"data": {"scenario": {"name": "合成场景", "tier": "L0"}}},
        "/customer-service/problems/ai-status": {"data": {"problems": []}},
        "/customer-service/ai-templates": {"data": {"templates": []}},
    }

    def serve(route):
        parsed = urlparse(route.request.url)
        if parsed.netloc != "console.test":
            route.abort()
        elif parsed.path == path:
            route.fulfill(content_type="text/html", body=body)
        elif parsed.path in responses:
            route.fulfill(json={"ok": True, **responses[parsed.path]})
        elif parsed.path == UPLOAD:
            uploads.append(route)
            page.evaluate("n => { window.receivedUploads = n; }", len(uploads))
        elif parsed.path == PUBLISH:
            publishes.append(route.request.post_data_json)
            route.fulfill(json={"ok": True})
        elif not serve_static(route, parsed):
            route.fulfill(status=404, body="")

    page.route("**/*", serve)
    page.add_init_script("window.EventSource = undefined;")
    page.goto(ORIGIN + path)
    return uploads, publishes


def open_publish(page, app):
    requests = _open_page(page, app)
    page.click("[data-cs-publish-open]")
    for field, value in FIELDS.items():
        page.fill(f"[data-cs-publish-form] [name={field}]", value)
    return requests


def open_reply(page, app, *, portal=True):
    _open_page(page, app, portal=portal)
    if portal:
        page.click(".monitor-reply-toggle")
    else:
        page.click("[data-cs-query]")
        page.click("[data-cs-open-row]")
    page.locator(".reply-form-text").wait_for()


def confirm_images(page, expected):
    page.click(SUBMIT)
    page.click("[data-bf-ok]")
    page.wait_for_function("n => window.receivedUploads === n", arg=expected)


def finish_upload(route, filename):
    body = route.request.post_data_buffer
    assert UUID(route.request.headers["x-browser-request-uuid"]).version == 4
    assert b'name="purpose"\r\n\r\nproblem_publish' in body
    assert b'name="platform"\r\n\r\nronghui' in body
    assert f'name="account_id"\r\n\r\n{ACCOUNT}'.encode() in body
    assert b'name="item"' in body and f'"waybill_no":"{FIELDS["bill_code"]}"'.encode() in body
    assert f'filename="{filename}"'.encode() in body
    descriptor = {"platform": "ronghui", "file_name": filename, "file_ext": "png", "receipt": "synthetic",
                  "file_size_kb": 1, "file_path": f"/unauth/download/synthetic/{filename}"}
    route.fulfill(json={"ok": True, "attachment": descriptor})
    return descriptor


@pytest.mark.parametrize("portal", [True, False])
def test_received_ronghui_problem_has_no_upload(app, page, portal):
    open_reply(page, app, portal=portal)
    reply = page.locator(".reply-form-ronghui")
    assert reply.locator(".reply-form-save").is_visible()
    assert reply.locator("input[type=file]").count() == 0
    if not portal:
        assert not page.locator("[data-cs-reply-submit]").is_visible()
    assert not page.get_by_role("button", name="上传图片").count()
    page.route("**/customer-service/problems/reply", lambda route: route.fulfill(json={"ok": True}))
    page.fill(".reply-form-text", "合成文字回复")
    with page.expect_request(ORIGIN + "/customer-service/problems/reply") as reply_request:
        page.click(".reply-form-save")
    assert reply_request.value.post_data_json["payload"] == {"reply_text": "合成文字回复"}
    page.locator(".monitor-reply-done" if portal else ".customer-service-problem-reply-body").wait_for()


def test_publish_previews_removes_and_sends_only_confirmed_images(app, page):
    uploads, publishes = open_publish(page, app)
    with page.expect_file_chooser() as selected:
        page.get_by_role("button", name="上传图片").click()
    selected.value.set_files([picture("omit.png"), picture("front.png", "salmon"), picture("back.png", "orange")])
    page.wait_for_function("document.querySelectorAll('.publish-image-item img').length === 3 && "
                           "Array.from(document.querySelectorAll('.publish-image-item img')).every(img => img.naturalWidth)")
    page.locator(".publish-image-item .attach-remove").first.click()
    page.click(SUBMIT)
    message = page.inner_text(".bf-confirm")
    assert "融辉" in message and FIELDS["bill_code"] in message and "2 张" in message
    page.click("[data-bf-cancel]")
    assert not uploads and not publishes
    assert page.locator(".publish-image-item .attach-name").all_inner_texts() == ["front.png", "back.png"]

    confirm_images(page, 1)
    assert page.is_disabled(SUBMIT) and not publishes
    page.dispatch_event("[data-cs-publish-form]", "submit")
    assert len(uploads) == 1 and not page.locator(".bf-confirm").count()
    first = finish_upload(uploads[0], "front.png")
    page.wait_for_function("window.receivedUploads === 2")
    second = finish_upload(uploads[1], "back.png")
    page.locator("[data-cs-publish-modal]").wait_for(state="hidden")
    assert len(uploads) == 2
    assert publishes == [{"platform": "ronghui", "account_id": ACCOUNT,
                          "payload": {**FIELDS, "attachments": [first, second]}}]


def test_retry_only_failed_upload_before_publishing(app, page):
    uploads, publishes = open_publish(page, app)
    for action, selector in [("drop", ".publish-images"), ("paste", "[name=problem_cause]")]:
        page.locator(selector).evaluate("""(el, [action, bytes]) => {
            const data = new DataTransfer();
            data.items.add(new File([Uint8Array.from(bytes)], action + '.png', {type: 'image/png'}));
            el.dispatchEvent(action === 'drop' ? new DragEvent('drop', {dataTransfer: data}) :
                new ClipboardEvent('paste', {clipboardData: data}));
        }""", [action, list(picture(action, "salmon" if action == "paste" else "steelblue")["buffer"])])
    page.locator(".publish-image-item").nth(1).wait_for()
    confirm_images(page, 1)
    finish_upload(uploads[0], "drop.png")
    page.wait_for_function("window.receivedUploads === 2")
    uploads[1].fulfill(status=403, json={"ok": False, "message": "合成上传权限不足"})
    page.locator(MESSAGE).filter(has_text="权限不足").wait_for()
    assert not publishes and page.locator(".publish-image-item").count() == 2
    assert page.input_value("[name=problem_cause]") == FIELDS["problem_cause"]
    confirm_images(page, 3)
    uploads[2].abort("internetdisconnected")
    page.locator(MESSAGE).filter(has_text="上传结果不明").wait_for()
    assert not publishes and "清空草稿" in page.inner_text(SUBMIT)
    page.click(SUBMIT)
    page.click("[data-bf-cancel]")
    assert len(uploads) == 3 and not publishes
    assert len({upload.request.headers["x-browser-request-uuid"] for upload in uploads}) == 3


def test_publish_images_never_follow_different_account_bill_or_platform(app, page):
    uploads, publishes = open_publish(page, app)
    picker = page.locator(PICKER)
    items = page.locator(".publish-image-item")
    for change in (
        lambda: page.select_option("[data-cs-publish-account]", "second-rh"),
        lambda: page.fill("[name=bill_code]", "SYNTHETIC-456"),
        lambda: page.select_option("[data-cs-publish-platform]", "yunda"),
    ):
        picker.set_input_files(picture("front.png"))
        items.wait_for()
        change()
        assert not items.count()
    assert page.locator(".publish-image-pick").is_visible()
    assert "最多 6 张" in page.locator(".publish-images .attach-note").inner_text()
    page.select_option("[data-cs-publish-platform]", "ronghui")
    picker.set_input_files(picture("back.png"))
    page.get_by_role("button", name="取消", exact=True).click()
    page.click("[data-cs-publish-open]")
    assert not items.count() and not uploads and not publishes


def test_publish_rejects_invalid_images_and_incomplete_problem_before_upload(app, page):
    uploads, publishes = open_publish(page, app)
    picker = page.locator(PICKER)
    picker.set_input_files({"name": "bad.txt", "mimeType": "text/plain", "buffer": b"bad"})
    assert "PNG" in page.inner_text(MESSAGE)
    page.locator(".publish-images").evaluate("""el => {
        const data = new DataTransfer();
        data.items.add(new File([new ArrayBuffer(30 * 1024 * 1024 + 1)], 'too-large.png', {type: 'image/png'}));
        el.dispatchEvent(new DragEvent('drop', {dataTransfer: data}));
    }""")
    assert "30" in page.inner_text(MESSAGE)
    picker.set_input_files([picture(f"{index}.png") for index in range(5)])
    assert "4" in page.inner_text(MESSAGE)
    assert not page.locator(".publish-image-item").count()
    picker.set_input_files(picture("no-text.png"))
    page.fill("[name=problem_cause]", "")
    page.click(SUBMIT)
    assert not page.locator(".bf-confirm").count() and not uploads and not publishes


@pytest.mark.parametrize("with_image", [True, False])
def test_unknown_publish_preserves_draft_until_checked_and_never_resubmits(app, page, with_image):
    uploads, _ = open_publish(page, app)
    submitted = []

    def publish(route):
        submitted.append((route.request.headers["x-browser-request-uuid"], route.request.post_data_json["payload"]))
        if with_image:
            route.fulfill(status=502, json={"ok": False, "error_code": "WRITE_OUTCOME_UNKNOWN", "message": "图片回查超时"})
        else:
            route.abort("internetdisconnected")

    page.route("**" + PUBLISH, publish)
    if with_image:
        page.set_input_files(PICKER, picture("front.png"))
        confirm_images(page, 1)
        image = finish_upload(uploads[0], "front.png")
    else:
        page.click(SUBMIT)
    message = page.locator(MESSAGE).filter(has_text="核对")
    message.wait_for()
    assert UUID(submitted[0][0]).version == 4
    if with_image:
        assert "图片回查超时" in message.inner_text()
        assert submitted[0][1]["attachments"] == [image]
    page.keyboard.press("Escape")
    page.click("[data-cs-publish-open]")
    message.wait_for()
    assert page.is_disabled("[name=bill_code]") and "清空草稿" in page.inner_text(SUBMIT)
    assert page.locator(".publish-image-item").count() == int(with_image)
    page.click(SUBMIT)
    page.click("[data-bf-cancel]")
    assert page.is_disabled("[name=bill_code]")
    page.click(SUBMIT)
    page.click("[data-bf-ok]")
    page.wait_for_function("!document.querySelector('[name=bill_code]').disabled")
    assert not page.input_value("[name=bill_code]") and not page.locator(".publish-image-item").count()
    assert len(submitted) == 1 and len(uploads) == int(with_image)


def test_yunda_problem_preview_requires_confirmation_then_uses_bound_receipt(app, page):
    uploads, publishes = open_publish(page, app)
    page.select_option("[data-cs-publish-platform]", "yunda")
    for key, val in {"bill_code": "123456789", "problem_type": "501", "notice_site_code": "12，45",
                     "problem_cause": "核实外箱"}.items():
        page.fill(f"[data-cs-publish-form] [name={key}]", val)
    page.locator(PICKER).set_input_files(picture("evidence.png"))
    page.wait_for_function("document.querySelector('.publish-image-item img')?.naturalWidth > 0")
    page.click(SUBMIT)
    question = page.inner_text(".bf-confirm")
    assert "韵达" in question and "123456789" in question and "1 张" in question
    page.click("[data-bf-cancel]")
    assert not uploads and not publishes
    confirm_images(page, 1)
    body = uploads[0].request.post_data_buffer
    assert b'synthetic-yd' in body and b'"waybill_no":"123456789"' in body
    assert not publishes
    descriptor = {"platform": "yunda", "file_name": "evidence.png", "file_path": "/synthetic/abc.png",
                  "new_name": "abc.png", "old_name": "evidence.png", "receipt": "synthetic"}
    uploads[0].fulfill(json={"ok": True, "attachment": descriptor})
    page.locator("[data-cs-publish-modal]").wait_for(state="hidden")
    assert len(uploads) == 1
    assert publishes == [{"account_id": "synthetic-yd", "platform": "yunda",
                          "payload": {"ship_no": "123456789", "classes_type": "501", "prob_text": "核实外箱",
                                      "site_id": ["12", "45"], "attachments": [descriptor]}}]
