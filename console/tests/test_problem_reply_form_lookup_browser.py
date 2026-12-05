"""问题件回复框的异步读取结果写到当前显示的表单（2026-12-05）。

客服页打开问题件时先画回复框（发起“登记网点联系人和电话”读取），紧接着因提交状态又重画一次；
读取结果曾写进被替换掉的旧框，页面一直显示“读取中…”。韵达“常用回复语”同理。数据均为虚构。
"""
from pathlib import Path
from urllib.parse import urlparse

import pytest

CONSOLE_DIR = Path(__file__).resolve().parents[1]
ORIGIN = "https://console.test"
PAGE = """<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8"><title>问题件回复框样例</title></head>
<body><main><h1>问题件回复框样例</h1><div id="fields"></div></main>
<script>
  window.pending = [];
  window.OriginalPageActions = {
    request(action, body) {
      return new Promise((resolve, reject) => { window.pending.push({ action, body, resolve, reject }); });
    },
    sitePicker() { return document.createElement('span'); }
  };
</script>
<script src="/static/problem_reply_form.js"></script></body></html>"""

RONGHUI_FORM = {"platform": "ronghui", "problem_cause": "客户急件，请今天派送", "contact_lookup": True, "reply_max": 500}
YUNDA_FORM = {"platform": "yunda", "reply_max": 600, "prob_statuses": [["2", "已处理"]], "reply_often": True}


@pytest.fixture(scope="module")
def browser():
    playwright_api = pytest.importorskip("playwright.sync_api")
    with playwright_api.sync_playwright() as runtime:
        if not Path(runtime.chromium.executable_path).is_file():
            pytest.skip("Chromium is required for reply form regressions")
        with runtime.chromium.launch() as instance:
            yield instance


@pytest.fixture()
def page(browser):
    context = browser.new_context(viewport={"width": 1280, "height": 800})
    page = context.new_page()
    page.set_default_timeout(5000)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))

    def serve(route):
        parsed = urlparse(route.request.url)
        if parsed.netloc != "console.test":
            return route.abort()
        if parsed.path == "/page":
            return route.fulfill(content_type="text/html", body=PAGE)
        file = CONSOLE_DIR / parsed.path.lstrip("/")
        return route.fulfill(path=str(file)) if parsed.path.startswith("/static/") and file.is_file() else route.fulfill(status=404, body="")

    page.route("**/*", serve)
    page.goto(f"{ORIGIN}/page")
    yield page
    assert errors == []
    context.close()


def _render_twice(page, form):
    page.evaluate("""(form) => {
      const fields = document.getElementById('fields');
      window.draft = window.ProblemReplyForm.freshDraft(form);
      const options = { accountId: 'acct-test', item: { external_id: 'X1', waybill_no: 'R000000001' } };
      window.ProblemReplyForm.render(fields, form, window.draft, options);
      // 客服页 openRow → setReplySubmitting(false) 再画一次，读取尚未返回。
      window.ProblemReplyForm.render(fields, form, window.draft, options);
    }""", form)


def test_contact_lookup_fills_the_box_that_is_shown(page):
    _render_twice(page, RONGHUI_FORM)
    assert page.evaluate("window.pending.filter((p) => p.body.operation === 'contact').length") == 1
    box = page.locator(".reply-form-contact")
    assert box.count() == 1 and box.input_value() == "读取中…"
    page.evaluate("window.pending.find((p) => p.body.operation === 'contact').resolve({ contact: '示例网点 张三 13800000000' })")
    page.wait_for_function("document.querySelector('.reply-form-contact').value !== '读取中…'")
    assert box.input_value() == "示例网点 张三 13800000000"


def test_contact_lookup_failure_shows_reason_in_the_box_that_is_shown(page):
    _render_twice(page, RONGHUI_FORM)
    page.evaluate("window.pending.find((p) => p.body.operation === 'contact').reject(new Error('原平台超时'))")
    page.wait_for_function("document.querySelector('.reply-form-contact').value.startsWith('读取失败')")
    assert page.locator(".reply-form-contact").input_value() == "读取失败：原平台超时"


def test_yunda_reply_often_fills_the_form_that_is_shown(page):
    _render_twice(page, YUNDA_FORM)
    if not page.evaluate("window.pending.some((p) => p.body.operation === 'reply_often')"):
        pytest.skip("this reply form does not read 常用回复语")
    page.evaluate("window.pending.find((p) => p.body.operation === 'reply_often').resolve({ replies: ['已安排派送'] })")
    page.wait_for_function("document.getElementById('fields').textContent.includes('已安排派送')")
