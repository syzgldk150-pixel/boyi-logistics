"""Exercise the real account menu without submitting account operations."""

from urllib.parse import urlparse

import pytest

from console.tests.test_manual_saved_print_flow import ORIGIN, app as app, browser as browser
from console.tests.test_spec_20261113_browser import serve_static


@pytest.mark.parametrize("width,height,scale", [
    (320, 568, 1), (390, 844, 1), (667, 375, 1), (720, 450, 2), (1024, 768, 1), (1280, 800, 1), (1440, 900, 1), (1692, 825, 1),
])
@pytest.mark.parametrize("count", [1, 8])
def test_last_account_menu_reachable_before_scrolling(app, browser, width, height, scale, count):
    rows = [
        dict(account_id=f"test{i}", name=f"合成账号{i}", system="yunda", system_label="韵达",
             is_active=True, session_capable=True, login_kind="sms", has_manual_credentials=True,
             credentials={"username": "example-account-with-a-long-name" if i == 1 else "00000000001"},
             credentials_label="已保存账号密码", auto_login_enabled=True, status_label="已登录",
             status={"status": "authenticated", "last_validation_at": "2026-12-27 21:20:57"})
        for i in range(count)
    ]
    html = app.template_env.get_template("automation_accounts.html").render(
        app_title="离线测试", settings=app.settings, account_rows=rows, account_total_count=count,
        account_filter="", account_system_order=["yunda"], account_tab_systems=["yunda"],
        account_system_labels={"yunda": "韵达"},
    )
    unexpected = []

    def serve(route):
        url = urlparse(route.request.url)
        if url.netloc != "console.test" or route.request.method != "GET":
            unexpected.append((route.request.method, url.path))
            return route.abort()
        if url.path == "/automation-accounts":
            return route.fulfill(content_type="text/html; charset=utf-8", body=html)
        if not serve_static(route, url):
            route.fulfill(status=404)

    mobile = width < 720
    with browser.new_context(viewport={"width": width, "height": height}, device_scale_factor=scale,
                             is_mobile=mobile, has_touch=mobile, reduced_motion="reduce") as context:
        page = context.new_page()
        page.set_default_timeout(5000)
        page.route("**/*", serve)
        page.on("pageerror", lambda error: unexpected.append(str(error)))
        page.goto(ORIGIN + "/automation-accounts")
        assert page.locator("[data-account-row]").last.evaluate("""row => {
          const time = row.querySelector('[data-account-last-validation]'), cell = row.lastElementChild;
          const action = row.querySelector('[data-account-primary-action]');
          const text = document.createRange();
          text.selectNodeContents(time);
          const date = document.createRange();
          date.setStart(time.firstChild, 0);
          date.setEnd(time.firstChild, 10);
          return date.getClientRects().length === 1 && action.textContent.trim() === '重新登录' &&
            text.getBoundingClientRect().right <= time.getBoundingClientRect().right &&
            action.getBoundingClientRect().left >= cell.getBoundingClientRect().left &&
            row.querySelector('.automation-account-row-actions').getBoundingClientRect().right <= cell.getBoundingClientRect().right &&
            document.documentElement.scrollWidth <= innerWidth;
        }""")
        menu = page.locator(".automation-account-menu").last
        trigger = menu.locator("summary")
        if mobile:
            edit = page.locator(".automation-account-edit > summary").last
            box = edit.bounding_box()
            assert min(box["width"], box["height"]) >= 44
        trigger.click()
        buttons = menu.locator("button")
        assert buttons.count() == 4
        # Check before Playwright can scroll an obscured button into view.
        page.wait_for_function("""() => {
          const panel = document.querySelector('.automation-account-menu[open] .automation-account-menu-panel');
          if (!panel) return false;
          const bounds = panel.getBoundingClientRect();
          return bounds.left >= 0 && bounds.right <= innerWidth && bounds.top >= 0 && bounds.bottom <= innerHeight
            && [...panel.querySelectorAll('button')].every(button => {
              const r = button.getBoundingClientRect();
              return button.contains(document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2));
            });
        }""")
        for button in buttons.all():
            page.keyboard.press("Tab")
            assert button.evaluate("el => document.activeElement === el")
            button.click(trial=True)
        page.keyboard.press("Escape")
        assert not menu.evaluate("el => el.open")
        assert trigger.evaluate("el => document.activeElement === el")
        editor = page.locator(".automation-account-edit").last
        editor.locator("summary").click()
        editor.locator("[data-account-name-input]").click(trial=True)
        editor.locator("button[type=submit]").last.click(trial=True)
        page.keyboard.press("Escape")
        assert not editor.evaluate("el => el.open")
        assert editor.locator("summary").evaluate("el => document.activeElement === el")
        assert not unexpected
