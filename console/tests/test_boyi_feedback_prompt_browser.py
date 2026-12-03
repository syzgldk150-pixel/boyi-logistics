"""后台样式的输入确认框 BoyiFeedback.prompt（2026-12-03 代替浏览器自带 prompt()）。

必填时空着点确定不关闭、在输入框下面提示；Esc / 取消得到 null；点遮罩不关（免得填了一半的字丢掉）；
单行回车即确定，多行用 Ctrl+回车，回车本身换行。数据均为虚构。
"""
from pathlib import Path
from urllib.parse import urlparse

import pytest

CONSOLE_DIR = Path(__file__).resolve().parents[1]
ORIGIN = "https://console.test"
PAGE = """<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8"><title>输入确认框样例</title>
<link rel="stylesheet" href="/static/style.css"><link rel="stylesheet" href="/static/boyi_feedback.css"></head>
<body><main><h1>输入确认框样例</h1><button type="button" id="opener">打开</button></main>
<script src="/static/boyi_feedback.js"></script></body></html>"""


@pytest.fixture(scope="module")
def browser():
    playwright_api = pytest.importorskip("playwright.sync_api")
    with playwright_api.sync_playwright() as runtime:
        if not Path(runtime.chromium.executable_path).is_file():
            pytest.skip("Chromium is required for feedback dialog regressions")
        with runtime.chromium.launch() as instance:
            yield instance


@pytest.fixture()
def page(browser):
    context = browser.new_context(viewport={"width": 1280, "height": 800})
    page = context.new_page()
    page.set_default_timeout(5000)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    native = []
    page.on("dialog", lambda dialog: (native.append(dialog.type), dialog.dismiss()))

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
    assert errors == [] and native == []
    context.close()


def _open(page, options):
    page.focus("#opener")
    page.evaluate("(options) => { window.answer = undefined; window.BoyiFeedback.prompt('冲销这张凭证？', options).then((v) => { window.answer = v; }); }", options)
    dialog = page.locator(".bf-confirm[open]")
    dialog.wait_for()
    return dialog


def _answer(page):
    page.wait_for_function("window.answer !== undefined")
    return page.evaluate("window.answer")


def test_required_reason_shows_inline_error_until_filled(page):
    dialog = _open(page, {"label": "冲销原因", "required": True, "ok": "冲销", "tone": "danger"})
    field = dialog.locator("[data-bf-input]")
    assert page.evaluate("document.activeElement.matches('[data-bf-input]')")
    assert field.get_attribute("aria-label") == "冲销原因"
    dialog.locator("[data-bf-ok]").click()
    assert dialog.is_visible() and field.get_attribute("aria-invalid") == "true"
    assert dialog.locator(".bf-confirm__error").inner_text() == "请填写后再确定。"
    field.fill("  合成原因：重复录入  ")
    assert field.get_attribute("aria-invalid") is None and not dialog.locator(".bf-confirm__error").is_visible()
    field.press("Enter")
    assert _answer(page) == "合成原因：重复录入"
    page.wait_for_function("!document.querySelector('.bf-confirm')")
    assert page.evaluate("document.activeElement.id") == "opener"


def test_cancel_escape_and_mask_click(page):
    dialog = _open(page, {"value": "张师傅", "label": "司机的新名字"})
    assert dialog.locator("[data-bf-input]").input_value() == "张师傅"
    # 点遮罩（对话框外面）不关闭，填了一半的字还在。
    page.mouse.click(5, 5)
    assert dialog.is_visible()
    page.keyboard.press("Escape")
    assert _answer(page) is None
    page.wait_for_function("!document.querySelector('.bf-confirm')")
    dialog = _open(page, {})
    dialog.locator("[data-bf-cancel]").click()
    assert _answer(page) is None


def test_multiline_enter_adds_a_line_and_ctrl_enter_confirms(page):
    dialog = _open(page, {"multiline": True, "label": "哪里不对"})
    field = dialog.locator("textarea[data-bf-input]")
    field.type("第一行")
    field.press("Enter")
    field.type("第二行")
    assert dialog.is_visible()
    field.press("Control+Enter")
    assert _answer(page) == "第一行\n第二行"


def test_optional_reason_can_be_left_empty(page):
    dialog = _open(page, {"placeholder": "可留空", "ok": "拒绝"})
    assert dialog.locator("[data-bf-ok]").inner_text() == "拒绝"
    dialog.locator("[data-bf-ok]").click()
    assert _answer(page) == ""
