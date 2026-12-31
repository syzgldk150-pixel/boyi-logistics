"""Real browser with synthetic pictures, loopback or intercepted Console documents only."""
from concurrent.futures import ThreadPoolExecutor
from queue import Queue
from urllib.parse import urlsplit

import pytest

from console import app_support
from console.tests import test_handbook_console as fixtures
from console.tests.test_harness import _Handler, _session_result
from console.tests.test_platform_reports import ADMIN, browser as browser
from console.tests.test_problem_publish_images_browser import picture
from console.tests.test_spec_20261113_browser import serve_static
from scripts import boyi_problem_review as window
from shared import problem_registration as problem

MSG = "上传融辉大祥站的单号R12345678901的问题件，问题件内容是外箱破损，见照片"
DRAFT = {"platform": "ronghui", "account_id": "price_default", "waybill_no": "R12345678901",
         "content": "<img onerror=alert(1)>核实外包装"}


def render():
    app, _ = fixtures._ConsoleCase()._app(lambda *_: None)
    context = app_support._CURRENT_ADMIN_USER.set(ADMIN)
    try:
        app._render_harness(_Handler({}, user=ADMIN), {})
    finally:
        app_support._CURRENT_ADMIN_USER.reset(context)
    return app.sent_html


@pytest.fixture
def console(browser):
    body = render()
    with browser.new_context(viewport={"width": 1280, "height": 880}) as ctx:
        page = ctx.new_page()
        page.set_default_timeout(4500)
        issued, errors = [], []
        page.on("pageerror", lambda exc: errors.append(str(exc)))

        def serve(route):
            parsed = urlsplit(route.request.url)
            if parsed.netloc != "console.test":
                return route.abort()
            if parsed.path == "/harness":
                return route.fulfill(content_type="text/html", body=body)
            if route.request.method == "POST":
                issued.append(parsed.path)
            if parsed.path == "/harness/sessions":
                return route.fulfill(json=_session_result())
            if not serve_static(route, parsed):
                route.fulfill(status=404, body="")

        page.route("**/*", serve)
        page.goto("https://console.test/harness")
        page.wait_for_selector(".problem-check", state="attached")
        yield page, issued
        assert not errors


@pytest.mark.parametrize("width,height", [(320, 640), (320, 568), (667, 375), (720, 406)])
def test_short_screen_welcome_and_photo_prompt_do_not_overlap(console, width, height):
    page, issued = console
    page.set_viewport_size({"width": width, "height": height})
    page.evaluate("document.fonts.ready")
    page.wait_for_selector(".harness-tool-prompt")
    assert page.locator(".harness-tool-prompt").evaluate_all(
        "nodes => nodes.every(el => el.offsetHeight >= 44 && el.offsetWidth >= 44)")
    page.eval_on_selector("[data-harness-feedback]", """el => {
        el.textContent = "智能服务未返回有效会话。";
        el.classList.add("is-error");
        el.hidden = false;
    }""")
    assert page.evaluate("""() => {
        const box = s => document.querySelector(s).getBoundingClientRect();
        return box(".harness-welcome > p").bottom <= box(".harness-composer-wrap").top
            && box(".harness-feedback").bottom <= box(".harness-form").top
            && document.documentElement.scrollWidth <= innerWidth;
    }""")
    page.locator("[data-harness-message]").click()
    page.fill("[data-harness-message]", MSG)
    page.locator("[data-review-open]").click()
    assert page.locator(".problem-check").is_visible()
    assert not page.locator("[data-prv=files]").is_visible()
    page.keyboard.press("Escape")
    assert page.evaluate("document.activeElement.matches('[data-review-open]')")
    assert set(issued) <= {"/harness/sessions"}


def test_chat_pictures_are_bound_to_explicit_account_only(console):
    page, issued = console
    page.set_input_files("[data-review-file]", picture("现场.png"))
    page.fill("[data-harness-message]", MSG)
    page.eval_on_selector("[data-harness-form]", "el => el.requestSubmit()")
    page.wait_for_selector(".pc-pictures li")
    assert page.input_value("[name=account]") == "price_default"
    assert page.input_value("[name=waybill]") == "R12345678901"
    assert page.input_value(".problem-check [name=content]") == "外箱破损，见照片"
    page.click("[data-prv=check]")
    assert "未上传或登记" in page.inner_text(".pc-summary")
    assert page.locator("[data-prv=files]").get_attribute("aria-label") == "选择问题件现场图片"
    page.set_input_files("[data-prv=files]", picture("another.png"))
    page.locator(".pc-summary").filter(has_text="重复").wait_for()
    assert page.locator(".pc-pictures li").count() == 1
    page.fill("[name=waybill]", "R12345678902")
    assert page.locator(".pc-pictures li").count() == 0
    page.set_input_files("[data-prv=files]", picture("现场2.png"))
    page.wait_for_selector(".pc-pictures li")
    page.select_option("[name=account]", "ronghui_daxiang_s")
    assert page.locator(".pc-pictures li").count() == 0
    page.keyboard.press("Escape")
    assert not page.locator(".problem-check").is_visible()
    assert not page.input_value(".problem-check [name=content]")
    assert set(issued) <= {"/harness/sessions"}


@pytest.mark.parametrize("text,account", [
    ("登记融辉大祥S站R12345678901问题件，内容为外箱", "ronghui_daxiang_s"),
    ("登记韵达123456789问题件，内容为外箱", "yunda_default"),
    ("登记百世82000000001问题件，内容为外箱", "best_default"),
    ("登记融辉R12345678901问题件，内容为外箱", ""),
    ("登记韵达二级网点123456789问题件，内容为外箱", ""),
    ("登记韵达某分部123456789问题件，内容为外箱", ""),
    ("登记融辉大祥站与自提部R12345678901问题件，内容为外箱", ""),
    ("登记融辉大祥站和韵达R12345678901问题件，内容为外箱", ""),
])
def test_parse_no_default_site_and_no_model_request(console, text, account):
    page, issued = console
    page.fill("[data-harness-message]", text)
    page.eval_on_selector("[data-harness-form]", "el => el.requestSubmit()")
    page.wait_for_selector(".problem-check")
    assert page.input_value("[name=account]") == account
    assert set(issued) <= {"/harness/sessions"}


@pytest.mark.parametrize("account", problem.account_options(), ids=lambda row: row["account_id"])
def test_review_offers_a_separate_read_question_only_for_the_current_ticket(console, account):
    page, issued = console
    number = {"ronghui": "R12345678901", "yunda": "123456789", "best": "82000000001"}[account["platform"]]
    page.click("[data-review-open]")
    page.select_option("[name=account]", account["account_id"])
    page.fill("[name=waybill]", number)
    page.fill("[name=content]", "只在本机核对的说明")
    page.set_input_files("[data-prv=files]", picture("合成测试.png"))
    page.wait_for_selector(".pc-pictures img")
    lookup = page.locator("[data-prv=lookup]")
    assert not lookup.count()
    page.click("[data-prv=check]")
    label = account["label"].replace(" · ", "")
    assert lookup.inner_text() == f"查近7天{label}单号{number}有没有登记过问题件"
    page.click(".pc-pictures button")
    assert not lookup.count()
    page.click("[data-prv=check]")
    assert lookup.is_visible()
    page.fill("[name=content]", "更正说明")
    assert not lookup.count()
    page.click("[data-prv=check]")
    page.fill("[name=waybill]", number[:-1])
    assert not lookup.count()
    page.fill("[name=waybill]", number)
    page.click("[data-prv=check]")
    page.select_option("[name=account]", "")
    assert not lookup.count()
    page.keyboard.press("Escape")
    assert not lookup.count() and set(issued) <= {"/harness/sessions"}


@pytest.mark.parametrize("width", [390, 1200])
def test_local_page_in_a_real_browser_does_not_send_user_data(browser, width, monkeypatch):
    monkeypatch.setattr(problem, "TTL_SECONDS", 3)
    requests, errors, launches = [], [], Queue()
    with browser.new_context(viewport={"width": width, "height": 840}) as ctx, ThreadPoolExecutor(1) as pool:
        page = ctx.new_page()
        page.set_default_timeout(5500)
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.on("request", lambda req: requests.append(req.method) if req.url.startswith("http") else None)
        future = pool.submit(window.open_window, DRAFT, launch=launches.put, lifetime=5)
        page.goto(launches.get(timeout=2))
        future.result(timeout=3)
        assert page.input_value("[name=content]") == DRAFT["content"]
        assert not page.locator(".problem-check img").count()
        page.set_input_files("[data-prv=files]", picture("front.png"))
        page.wait_for_selector(".pc-pictures img")
        page.click("[data-prv=check]")
        assert "原图" in page.inner_text(".pc-summary")
        assert page.inner_text("[data-prv=lookup]") == "查近7天融辉邵阳大祥站单号R12345678901有没有登记过问题件"
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        if width == 390:
            page.click("[data-prv=close]")
        page.get_by_text("资料已清空", exact=False).wait_for()
        assert not page.locator("input").count()
        assert requests == ["GET"] and not errors


@pytest.mark.parametrize("change,photo_first", [
    (MSG.replace("大祥站", "大祥S站"), False),
    (MSG.replace("78901", "78909"), True),
    (MSG.replace("大祥站", "大祥站与自提部"), True),
    (MSG.replace("R12345678901", "R12345678901、R12345678902"), False),
])
def test_composer_drops_images_on_target_change_before_review(console, change, photo_first):
    page, issued = console
    prompt = page.locator("[data-harness-message]")
    if photo_first:
        page.set_input_files("[data-review-file]", picture("原图.png"))
    prompt.fill(MSG)
    if not photo_first:
        page.set_input_files("[data-review-file]", picture("原图.png"))
    assert "1 张" in page.inner_text("[data-review-staged]")
    prompt.fill(change)
    assert "已清除" in page.inner_text("[data-review-staged]")
    prompt.press("Enter")
    page.wait_for_selector(".problem-check")
    assert page.locator(".pc-pictures li").count() == 0
    assert "重新选择" in page.inner_text(".pc-summary")
    assert set(issued) <= {"/harness/sessions"}


def test_composer_checks_target_even_when_text_replaced_without_input_event(console):
    page, issued = console
    prompt = page.locator("[data-harness-message]")
    prompt.fill(MSG)
    page.set_input_files("[data-review-file]", picture("原图.png"))
    prompt.evaluate("(el, next) => { el.value = next; }", MSG.replace("78901", "78909"))
    page.click("[data-review-open]")
    assert "重新选择" in page.inner_text(".pc-summary")
    assert page.locator(".pc-pictures li").count() == 0
    assert set(issued) <= {"/harness/sessions"}


@pytest.mark.parametrize("number", ["AB123456789", "ABC-123456789", "123456 789", "123456789尾单987654321"])
def test_incomplete_or_ambiguous_numbers_never_pick_a_ticket(console, number):
    page, issued = console
    page.set_input_files("[data-review-file]", picture("原图.png"))
    page.fill("[data-harness-message]", f"登记韵达{number}问题件，内容为外箱")
    page.click("[data-review-open]")
    assert not page.input_value("[name=waybill]")
    assert not page.locator(".pc-pictures li").count()
    assert set(issued) <= {"/harness/sessions"}


def test_editing_only_issue_text_keeps_photos_and_uses_last_version(console):
    page, issued = console
    prompt = page.locator("[data-harness-message]")
    page.set_input_files("[data-review-file]", picture("原图.png"))
    prompt.fill("上传韵达单号")
    prompt.press_sequentially("123456789012")
    prompt.fill("上传韵达单号123456789012问题件，问题件内容是轻微破损")
    prompt.fill("上传1张图片，登记韵达单号123456789012问题件，问题件内容是外箱受损")
    prompt.press("Enter")
    page.wait_for_selector(".pc-pictures li")
    assert page.input_value("[name=waybill]") == "123456789012"
    assert page.input_value(".problem-check [name=content]") == "外箱受损"
    assert set(issued) <= {"/harness/sessions"}
