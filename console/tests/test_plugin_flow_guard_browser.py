"""A hot-edited flow can be reported as active only after reading it back."""
from urllib.parse import urlsplit

import pytest

from console.tests.test_manual_saved_print_flow import CONSOLE_DIR, ORIGIN, app as app, browser as browser


def _snapshot(version, limit):
    step = {"block": "select", "params": {"limit": limit}}
    return {"config_version": version, "is_default": False, "dry_run_available": True,
            "flow": {"steps": [step]}, "steps": [{**step, "title": "筛选", "effect": "read"}]}


@pytest.mark.parametrize("outcome", ["unknown", "unchanged", "different", "verified"])
def test_flow_page_requires_a_valid_read_and_matches_the_saved_revision(app, browser, outcome):
    path = "/automations/fixture/flow"
    html = app.template_env.get_template("automation_plugin_flow.html").render(
        app_title="离线测试", automation_id="fixture",
    )
    state = {"reads": 0, "saves": [], "errors": []}
    original, changed = _snapshot(4, 5), _snapshot(5, 3)

    def serve(route):
        url = urlsplit(route.request.url)
        if url.netloc != "console.test":
            return route.abort()
        if url.path == path:
            return route.fulfill(content_type="text/html", body=html)
        if url.path.startswith("/static/"):
            file = CONSOLE_DIR / url.path.lstrip("/")
            return route.fulfill(path=file) if file.is_file() else route.fulfill(status=404, body="")
        if url.path == path + "/data":
            state["reads"] += 1
            if state["reads"] == 1:
                data = {}
            elif not state["saves"]:
                data = original
            else:
                data = {"unknown": None, "unchanged": original, "different": _snapshot(5, 4),
                        "verified": changed}[outcome]
        elif url.path == path + "/ai-edit":
            data = {**changed, "status": "ok", "change_count": 1, "changes": ["限制三条"], "explanation": "筛选"}
        elif url.path == path + "/dry-run":
            data = {"available": True, "proposed": {"total": 3, "steps": [{"remaining": 2}], "reach_end": 2},
                    "current": {"total": 3, "reach_end": 3}, "steps": changed["steps"]}
        elif url.path == path + "/save":
            state["saves"].append(route.request.post_data_json)
            data = {"version": 5}
        else:
            return route.fulfill(status=404, body="")
        return route.fulfill(json={"ok": True, "data": data})

    with browser.new_context(viewport={"width": 390, "height": 844}) as context:
        page = context.new_page()
        page.set_default_timeout(5000)
        page.on("pageerror", lambda error: state["errors"].append(str(error)))
        page.route("**/*", serve)
        page.goto(ORIGIN + path)
        ask = page.locator("[data-plugin-flow-ask]")
        retry = page.locator("[data-plugin-flow-reload]")
        status = page.locator("[data-plugin-flow-status]")
        retry.wait_for()
        assert ask.is_disabled() and "undefined" not in page.locator("main").inner_text()
        retry.click()
        page.locator("[data-plugin-flow-version]", has_text="版本 4").wait_for()
        page.locator("[data-plugin-flow-instruction]").fill("只取三条")
        ask.click()
        page.locator("[data-plugin-flow-dry]").click()
        page.locator(".plugin-flow__table tbody tr").wait_for()
        assert "2" in page.locator(".plugin-flow__table tbody tr").inner_text()
        page.locator("[data-plugin-flow-save]").click()
        page.locator(".bf-confirm__ok").click()
        if outcome == "verified":
            page.locator("[data-plugin-flow-status]", has_text="已保存并生效").wait_for()
            assert "版本 5" in page.locator("[data-plugin-flow-version]").inner_text()
        else:
            page.locator("[data-plugin-flow-status]", has_text="不要重复提交").wait_for()
            assert "已保存" not in status.inner_text()
            if outcome == "unknown":
                assert ask.is_disabled() and retry.is_visible()
        assert page.locator("[data-plugin-flow-save]").count() == 0
        assert state["saves"] == [{"flow": changed["flow"], "expected_project_configuration_version": 4}]
        assert state["reads"] == 3 and not state["errors"]
