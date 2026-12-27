"""回单审核弹窗“审核通过”下拉（融辉寄方：审核通过 / 审核通过(无需返单)）在真实浏览器里的切换与提交。数据全部虚构。"""
import json
from urllib.parse import urlparse

from console.tests.test_manual_saved_print_flow import CONSOLE_DIR, ORIGIN, app as app, browser as browser

ROW = {"id": 11, "platform": "ronghui", "platform_label": "融辉", "direction": "send", "waybill_no": "R00000000001",
       "receipt_no": "", "receipt_status": "待寄方审核", "audit_status": "待寄方审核", "photo_status": "已上传",
       "photo_count": 0, "signed_confirmed": "", "updated_at": "2026-12-03 10:00", "thumbnail_url": ""}
PAGINATION = {"page": 1, "page_size": 50, "total": 1, "total_pages": 1, "has_prev": False, "has_next": False,
              "start": 1, "end": 1}


def _open(app, browser, record, *, review=True):
    state = {"posts": [], "errors": []}
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    page.set_default_timeout(5000)
    page.on("pageerror", lambda error: state["errors"].append(str(error)))

    def serve(route):
        parsed, request = urlparse(route.request.url), route.request
        if parsed.netloc != "console.test":
            return route.abort()
        if parsed.path == "/receipts" and request.method == "GET":
            body = app.template_env.get_template("receipts.html").render(
                app_title="测试", filters={}, rows=[dict(ROW, **record)], pagination=PAGINATION, prev_url="",
                next_url="", query_requested=True, db_error="", message="", message_kind="info", can_share=False)
            return route.fulfill(content_type="text/html", body=body)
        if parsed.path == "/receipts/11" and request.method == "GET":
            return route.fulfill(content_type="application/json", body=json.dumps(
                {"ok": True, "data": {"record": dict(ROW, **record), "attachments": []}}))
        if parsed.path == "/receipts/11/audit" and request.method == "POST":
            state["posts"].append(request.post_data_json)
            return route.fulfill(content_type="application/json", body=json.dumps(
                {"ok": True, "record": {}, "data": {"record": {"id": 11, "audit_status": "审核通过"}},
                 "message": "融辉审核通过(无需返单)已提交，回单状态已改为已完结。"}))
        path = CONSOLE_DIR / parsed.path.lstrip("/")
        if parsed.path.startswith("/static/") and path.is_file():
            return route.fulfill(path=str(path))
        return route.fulfill(status=404, body="")

    context.route("**/*", serve)
    page.goto(f"{ORIGIN}/receipts?queried=1")
    if review:
        page.locator("[data-receipt-id='11']").first.click()
        page.locator("[data-receipt-review-title]", has_text="R00000000001").wait_for()
    return context, page, state


def test_full_update_time_and_both_row_actions_fit_their_columns(app, browser):
    context, page, state = _open(app, browser, {"updated_at": "2026-12-27 21:20:57"}, review=False)
    with context:
        row = page.locator(".receipt-row").first
        assert row.locator(".receipt-row-actions button").count() == 2
        for width in (320, 390, 768, 1024, 1120, 1280, 1692):
            page.set_viewport_size({"width": width, "height": 800})
            assert row.evaluate("""row => {
                const time = row.querySelector('.receipt-updated-cell');
                const actions = row.querySelector('.receipt-actions-cell');
                const label = document.createRange();
                label.selectNodeContents(time);
                const date = document.createRange();
                date.setStart(time.firstChild, 0);
                date.setEnd(time.firstChild, 10);
                return date.getClientRects().length === 1 &&
                    [...label.getClientRects()].every(rect => rect.right <= time.getBoundingClientRect().right) &&
                    actions.scrollWidth <= actions.clientWidth + 1 && time.scrollHeight <= time.clientHeight + 1 &&
                    document.documentElement.scrollWidth <= innerWidth;
            }"""), width
            row.locator(".receipt-row-actions button").last.click(trial=True)
        assert not state["posts"] and not state["errors"]


def test_switch_to_no_return_and_submit(app, browser):
    context, page, state = _open(app, browser, {})
    try:
        pass_button = page.locator("[data-receipt-audit-pass]")
        toggle = page.locator("[data-receipt-audit-mode-toggle]")
        assert pass_button.inner_text().strip() == "审核通过"
        assert toggle.is_visible()
        toggle.click()
        page.get_by_role("menuitemradio", name="审核通过(无需返单)").click()
        assert pass_button.inner_text().strip() == "审核通过(无需返单)"
        assert page.locator("[data-receipt-audit-mode-menu]").is_hidden()
        pass_button.click()
        page.locator("[data-receipt-review-status]", has_text="审核通过(无需返单)成功").wait_for()
        assert state["posts"] == [{"result": "passed_no_return", "reason": ""}]
        assert toggle.is_disabled()
        assert state["errors"] == []
    finally:
        context.close()


def test_default_is_plain_pass_and_hidden_for_yunda(app, browser):
    context, page, state = _open(app, browser, {"platform": "yunda", "platform_label": "韵达", "audit_status": "待审核"})
    try:
        assert page.locator("[data-receipt-audit-mode-toggle]").is_hidden()
        page.locator("[data-receipt-audit-pass]").click()
        page.locator("[data-receipt-review-status]").wait_for()
        assert state["posts"] == [{"result": "passed", "reason": ""}]
        assert state["errors"] == []
    finally:
        context.close()


def test_mobile_review_preserves_the_record_while_closing_nested_actions(app, browser):
    context, page, state = _open(app, browser, {})
    try:
        review = page.locator("[data-receipt-review-modal]")
        toggle = page.locator("[data-receipt-audit-mode-toggle]")
        reject = page.locator("[data-receipt-audit-fail]")
        for width, height in [(390, 844), (320, 720), (667, 375), (720, 450), (1440, 900)]:
            page.set_viewport_size({"width": width, "height": height})
            toggle.click()
            page.keyboard.press("Escape")
            assert review.is_visible() and page.locator("[data-receipt-audit-mode-menu]").is_hidden()
            toggle.click()
            page.get_by_role("menuitemradio", name="审核通过(无需返单)").click()
            assert review.evaluate("""dialog => {
              const header = dialog.querySelector('.receipt-modal-head');
              return header.scrollWidth <= header.clientWidth && dialog.scrollWidth <= dialog.clientWidth &&
                Array.from(header.querySelectorAll('button')).filter(b => b.offsetWidth).every(b => {
                  const rect = b.getBoundingClientRect();
                  return rect.left >= 0 && rect.right <= innerWidth && (innerWidth > 767 || rect.height >= 44);
                });
            }""")
            reject.click()
            page.locator("[data-receipt-reason-option]").last.check()
            assert review.locator(".receipt-modal-head").evaluate("el => el.inert")
            confirm = page.locator("[data-receipt-fail-reason-submit]")
            assert confirm.evaluate("""el => {
              const r = el.getBoundingClientRect();
              return r.top >= 0 && r.bottom <= innerHeight && r.right <= innerWidth;
            }""")
            page.keyboard.press("Escape")
            assert page.locator("[data-receipt-fail-reason-panel]").is_hidden()
            assert review.is_visible() and reject.evaluate("el => document.activeElement === el")
            assert not review.locator(".receipt-modal-head").evaluate("el => el.inert")
            toggle.click()
            page.get_by_role("menuitemradio", name="审核通过", exact=True).click()
        page.keyboard.press("Escape")
        review.wait_for(state="hidden")
        assert not state["errors"] and not state["posts"]
    finally:
        context.close()
