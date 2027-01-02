"""Message center (2026-11-19): no category tabs. The list merges every category with messages, newest
first, narrowed only by the 全部/韵达/融辉 switch; “加载更多” reads the next page of each category that has
more; a metric card can still narrow the list and shows a removable chip."""

import json
from urllib.parse import parse_qs, urlparse

import pytest

from console.tests.test_manual_saved_print_flow import ORIGIN, app as app, browser as browser
from console.tests.test_spec_20261113_browser import serve_static

SNAPSHOT = {
    "ok": True, "updated_at": "2026-01-02 10:00:00", "stale": False, "refreshing": False,
    "systems": [
        {"system": "yunda", "label": "韵达", "status": "ok", "categories": [
            {"category_id": "yunda:problems", "title": "问题件 · 未完结", "count": 2, "items_supported": True},
            {"category_id": "yunda:transfers", "title": "调拨件 · 待接单", "count": 0, "items_supported": True},
        ]},
        {"system": "ronghui", "label": "融辉", "status": "ok", "categories": [
            {"category_id": "ronghui:work_response", "title": "收到工单 · 待响应", "count": 1, "items_supported": True},
            {"category_id": "ronghui:problems", "title": "问题件 · 未回复", "count": 0, "items_supported": True},
            {"category_id": "ronghui:notices", "title": "未读公告与消息", "count": 0, "items_supported": False},
        ]},
    ],
}
PAGE_2 = [{"id": "y3", "title": "合成问题丁", "occurred_at": "2026-01-01 08:00:00", "content": "合成问题丁"}]
ITEMS = {
    "yunda:problems": [
        {"id": "y1", "title": "合成问题甲", "occurred_at": "2026-01-02 08:00:00", "content": "合成问题甲"},
        {"id": "y2", "title": "合成问题乙", "occurred_at": "2026-01-02 09:30:00", "content": "合成问题乙"},
    ],
    "ronghui:work_response": [
        {"id": "r1", "title": "合成工单丙", "occurred_at": "2026-01-02 09:00:00",
         "content": "合成长正文" + "虚构网点回复内容，" * 40},
    ],
}


def test_message_center_merges_everything_without_category_tabs(app, browser):
    item_requests, errors = [], []
    body = app.template_env.get_template("portal.html").render(app_title="离线合成测试", message="",
                                                                message_kind="info", settings=app.settings)
    with browser.new_context(viewport={"width": 1440, "height": 900}) as context:
        page = context.new_page()
        page.set_default_timeout(5000)
        page.on("pageerror", lambda error: errors.append(str(error)))

        def serve(route):
            parsed = urlparse(route.request.url)
            if parsed.netloc != "console.test":
                route.abort()
            elif parsed.path == "/":
                route.fulfill(content_type="text/html", body=body)
            elif parsed.path == "/monitoring/summary":
                route.fulfill(content_type="application/json", body=json.dumps(SNAPSHOT))
            elif parsed.path == "/monitoring/items":
                query = parse_qs(parsed.query)
                category, page_no = query["category_id"][0], query["page"][0]
                item_requests.append((category, page_no))
                items = PAGE_2 if page_no == "2" else ITEMS[category]
                more = category == "yunda:problems" and page_no == "1"
                route.fulfill(content_type="application/json", body=json.dumps({
                    "ok": True, "items": items, "total": 3 if category == "yunda:problems" else 1, "has_more": more,
                    "updated_at": "2026-01-02 10:00:00"}))
            elif not serve_static(route, parsed):
                route.fulfill(status=404, body="")

        context.route("**/*", serve)
        context.add_init_script("window.EventSource = undefined;")
        page.goto(f"{ORIGIN}/")
        page.locator("[data-monitoring-items] li.monitor-item").nth(2).wait_for()

        # No category tabs, no “其余 N 类” note: just the total and the platform switch.
        assert page.locator("[data-monitoring-systems] .monitor-category").count() == 0
        assert page.inner_text("[data-monitoring-systems]") == "共 3 条待办"
        assert page.inner_text('[data-monitoring-metric="problems"] [data-monitoring-metric-value]') == "2"
        assert "近 30 天" in page.get_attribute('[data-monitoring-metric="problems"]', "title")
        assert page.locator("[data-monitoring-todo-count]").count() == 0  # No customer-service permission.

        # Rows from both categories, newest first; zero-count categories are never read.
        rows = page.locator("[data-monitoring-items] .monitor-item-title").all_inner_texts()
        assert rows == ["合成问题乙", "合成工单丙", "合成问题甲"]
        assert {category for category, _ in item_requests} == {"ronghui:work_response", "yunda:problems"}

        # A long one-line body collapses to an ellipsis instead of pushing the row past the list edge.
        widths = page.evaluate("""() => {
            const list = document.querySelector('[data-monitoring-items]');
            return [list.clientWidth, Math.max(...[...list.querySelectorAll('li, li *')].map((n) =>
                n.getBoundingClientRect().right - list.getBoundingClientRect().left))];
        }""")
        assert widths[1] <= widths[0] + 1, widths

        import os
        if os.environ.get("MONITOR_SHOT"):
            page.screenshot(path=os.environ["MONITOR_SHOT"], full_page=True)

        # 加载更多 reads page 2 only of the category that has more.
        page.click("[data-monitoring-more]")
        page.wait_for_function("document.querySelectorAll('[data-monitoring-items] li.monitor-item').length === 4")
        assert ("yunda:problems", "2") in item_requests and ("ronghui:work_response", "2") not in item_requests
        assert page.locator("[data-monitoring-more]").is_hidden()

        # A metric card narrows the merged list to all of its categories; the chip brings everything back.
        page.click('[data-monitoring-metric="work"]')
        page.wait_for_function("document.querySelectorAll('[data-monitoring-items] li.monitor-item').length === 1")
        assert "工单" in page.inner_text("[data-monitoring-clear-filter]")
        assert page.get_attribute('[data-monitoring-metric="work"]', "aria-pressed") == "true"
        page.click('[data-monitoring-metric="problems"]')
        page.wait_for_function("document.querySelectorAll('[data-monitoring-items] li.monitor-item').length === 2")
        assert page.locator("[data-monitoring-items] .monitor-item-title").all_inner_texts() == ["合成问题乙", "合成问题甲"]
        assert page.locator("[data-monitoring-more]").is_visible()  # its page 2 is read on demand
        page.click("[data-monitoring-clear-filter]")
        page.wait_for_function("document.querySelectorAll('[data-monitoring-items] li.monitor-item').length === 3")

        # The source switch narrows the merged list to that platform.
        page.locator('[data-monitoring-source-switch] [data-source="ronghui"]').click()
        page.wait_for_function("document.querySelectorAll('[data-monitoring-items] li.monitor-item').length === 1")
        assert page.locator("[data-monitoring-items] .monitor-item-title").all_inner_texts() == ["合成工单丙"]
        assert page.inner_text("[data-monitoring-systems]") == "共 1 条待办"
        assert not errors



def test_loading_shows_placeholders_and_refresh_keeps_unchanged_cards(app, browser):
    """用户 2026-12-02（交互生硬）：首次读取显示占位卡片；刷新时旧卡片保留变浅、顶部细进度条，
    内容没变的卡片沿用原节点（展开的正文不丢），新出现的卡片淡入。"""
    errors, held = [], []
    state = {"hold": True, "extra": False}
    body = app.template_env.get_template("portal.html").render(app_title="离线合成测试", message="",
                                                                message_kind="info", settings=app.settings)
    with browser.new_context(viewport={"width": 1440, "height": 900}) as context:
        page = context.new_page()
        page.set_default_timeout(5000)
        page.on("pageerror", lambda error: errors.append(str(error)))

        def answer(route):
            query = parse_qs(urlparse(route.request.url).query)
            items = list(ITEMS[query["category_id"][0]])
            if state["extra"] and query["category_id"][0] == "yunda:problems":
                items.append({"id": "y9", "title": "合成新问题", "occurred_at": "2026-01-02 09:45:00", "content": "合成新问题"})
            route.fulfill(content_type="application/json", body=json.dumps({
                "ok": True, "items": items, "total": len(items), "has_more": False, "updated_at": "2026-01-02 10:00:00"}))

        def serve(route):
            parsed = urlparse(route.request.url)
            if parsed.netloc != "console.test":
                route.abort()
            elif parsed.path == "/":
                route.fulfill(content_type="text/html", body=body)
            elif parsed.path == "/monitoring/summary":
                route.fulfill(content_type="application/json", body=json.dumps(SNAPSHOT))
            elif parsed.path == "/monitoring/items":
                if state["hold"]:
                    held.append(route)
                else:
                    answer(route)
            elif not serve_static(route, parsed):
                route.fulfill(status=404, body="")

        def release():
            state["hold"] = False
            while held:
                answer(held.pop())

        context.route("**/*", serve)
        context.add_init_script("window.EventSource = undefined;")
        page.goto(f"{ORIGIN}/")
        page.wait_for_selector("[data-monitoring-skeleton]:not([hidden])")
        assert page.locator("[data-monitoring-items] li").count() == 0
        page.wait_for_function("document.querySelector('[data-monitoring-reload]').classList.contains('is-busy')")
        release()
        page.locator("[data-monitoring-items] li.monitor-item").nth(2).wait_for()
        assert page.locator("[data-monitoring-skeleton]").is_hidden()
        page.click("text=展开查看完整正文")
        page.evaluate("document.querySelectorAll('[data-monitoring-items] li').forEach((n) => { n.__kept = true; })")

        state.update(hold=True, extra=True)
        page.click("[data-monitoring-reload]")
        page.wait_for_selector("[data-monitoring-progress]:not([hidden])")
        assert page.locator("[data-monitoring-skeleton]").is_hidden()
        assert page.locator("[data-monitoring-items] li.monitor-item").count() == 3  # old cards stay while reading
        assert page.get_attribute("[data-monitoring-items]", "aria-busy") == "true"
        page.wait_for_timeout(50)
        release()
        page.wait_for_function("document.querySelectorAll('[data-monitoring-items] li.monitor-item').length === 4")
        kept = page.evaluate("[...document.querySelectorAll('[data-monitoring-items] li')].map((n) => [n.querySelector('.monitor-item-title').textContent, !!n.__kept])")
        assert kept == [["合成新问题", False], ["合成问题乙", True], ["合成工单丙", True], ["合成问题甲", True]]
        assert page.evaluate("document.querySelector('[data-monitoring-items] details').open")  # expanded body kept
        assert page.locator("[data-monitoring-progress]").is_hidden()
        assert not errors


REPLY_SNAPSHOT = {
    "ok": True, "updated_at": "2026-01-02 10:00:00", "stale": False, "refreshing": False,
    "systems": [{"system": "yunda", "label": "韵达", "status": "ok", "categories": [
        {"category_id": "yunda:problems", "title": "问题件 · 未完结", "count": 1, "items_supported": True}]}],
}
REPLY_ITEM = {
    "id": "Y-PROB-1", "title": "合成催件", "occurred_at": "2026-01-02 08:00:00", "content": "合成问题正文",
    "status_label": "处理中", "waybill_no": "SYNTHETIC-1",
    "reply": {"platform": "yunda", "account_id": "yunda_default", "external_id": "Y-PROB-1",
              "source_direction": "query", "waybill_no": "SYNTHETIC-1", "status": "处理中",
              "registered_at": "2026-01-02 08:00:00",
              # The original reply page's form (shared/problem_reply_rules.yunda_reply_form).
              "form": {"platform": "yunda", "blocked": "", "reply_max": 600, "default_status": "2", "review_entry": False,
                       "statuses": [{"value": "1", "label": "处理中"}, {"value": "2", "label": "已处理"}]}},
}


def test_problem_items_are_replied_in_place(app, browser):
    """用户 2026-11-27：问题件在消息中心直接回复，不跳转；失败保留内容可重试，成功后标为已回复。"""
    replies, errors = [], []
    body = app.template_env.get_template("portal.html").render(app_title="离线合成测试", message="",
                                                                message_kind="info", settings=app.settings)
    with browser.new_context(viewport={"width": 1440, "height": 900}) as context:
        page = context.new_page()
        page.set_default_timeout(5000)
        page.on("pageerror", lambda error: errors.append(str(error)))

        def serve(route):
            parsed = urlparse(route.request.url)
            if parsed.netloc != "console.test":
                route.abort()
            elif parsed.path == "/":
                route.fulfill(content_type="text/html", body=body)
            elif parsed.path == "/monitoring/summary":
                route.fulfill(content_type="application/json", body=json.dumps(REPLY_SNAPSHOT))
            elif parsed.path == "/monitoring/items":
                route.fulfill(content_type="application/json", body=json.dumps({
                    "ok": True, "items": [REPLY_ITEM], "total": 1, "has_more": False, "updated_at": "2026-01-02 10:00:00"}))
            elif parsed.path == "/customer-service/problems/reply":
                replies.append((route.request.headers.get("x-browser-request-uuid"), json.loads(route.request.post_data)))
                if len(replies) == 1:
                    route.fulfill(status=502, content_type="application/json",
                                  body=json.dumps({"ok": False, "message": "合成：原平台未确认"}))
                else:
                    route.fulfill(content_type="application/json", body=json.dumps({"ok": True}))
            elif not serve_static(route, parsed):
                route.fulfill(status=404, body="")

        context.route("**/*", serve)
        context.add_init_script("window.EventSource = undefined;")
        page.goto(f"{ORIGIN}/")
        page.locator(".monitor-reply-toggle").wait_for()
        page.click(".monitor-reply-toggle")
        # 问题件“回复”在卡片内原位展开（frontend-spec 70b），按钮为“收起 / 发送回复”。
        assert page.locator("[data-inline-detail] .monitor-reply").is_visible()
        assert page.get_attribute(".monitor-reply-toggle", "aria-expanded") == "true"
        assert page.locator(".monitor-reply .reply-form-actions button").all_inner_texts() == ["收起", "发送回复"]
        assert page.locator(".monitor-reply select option").all_inner_texts() == ["处理中", "已处理"]
        assert page.input_value(".monitor-reply select") == "2"
        page.fill(".monitor-reply textarea", "已联系收件人，明天派送")
        page.click(".reply-form-save")
        page.wait_for_function("document.querySelector('.reply-form-message')?.dataset.tone === 'error'")
        assert "原平台未确认" in page.inner_text(".reply-form-message")
        assert page.input_value(".monitor-reply textarea") == "已联系收件人，明天派送"  # kept for a retry

        page.click(".reply-form-save")
        page.locator(".monitor-reply-done").wait_for()
        assert page.inner_text(".monitor-reply-done") == "已回复：已联系收件人，明天派送"
        assert page.locator(".monitor-reply-toggle").count() == 0
        assert page.inner_text(".monitor-item-status") == "已回复"
        # 2026-12-02：回复成功右上角弹提示（几秒后自动消失）。
        assert "已回复 · 运单 SYNTHETIC-1" in page.inner_text(".bf-toast")
        (first_uuid, first), (second_uuid, second) = replies
        # The server answered the first try with a failure, so the retry is a new request.
        assert first_uuid and second_uuid and first_uuid != second_uuid
        assert second == {
            "platform": "yunda", "account_id": "yunda_default",
            "item": {"platform": "yunda", "account_id": "yunda_default", "external_id": "Y-PROB-1",
                     "source_direction": "query", "waybill_no": "SYNTHETIC-1", "status": "处理中",
                     "registered_at": "2026-01-02 08:00:00"},
            "ai_suggestion_id": None,
            "payload": {"reply_text": "已联系收件人，明天派送", "prob_status": "2"},
        }
        assert not errors


def test_problem_reply_shows_ai_suggestion_and_learns(app, browser):
    """用户 2026-12-02：消息中心回复也显示 AI 建议，并和客户服务一样存进案例库。"""
    replies, suggests, errors = [], [], []
    body = app.template_env.get_template("portal.html").render(app_title="离线合成测试", message="",
                                                                message_kind="info", settings=app.settings)
    suggestion = {"suggestion_id": "33333333-4444-4555-8666-777777777777", "reply": "合成：已联系收件人，明天上午派送",
                  "confidence": 0.82, "reason": "合成理由", "scenario": {"name": "联系不上收件人", "tier": "L1", "case_count": 5},
                  "evidence": [{"source": "运单", "text": "合成证据", "cited": True}], "knowledge": [], "cases": []}
    with browser.new_context(viewport={"width": 1440, "height": 900}) as context:
        page = context.new_page()
        page.set_default_timeout(5000)
        page.on("pageerror", lambda error: errors.append(str(error)))

        def serve(route):
            parsed = urlparse(route.request.url)
            if parsed.netloc != "console.test":
                route.abort()
            elif parsed.path == "/":
                route.fulfill(content_type="text/html", body=body)
            elif parsed.path == "/monitoring/summary":
                route.fulfill(content_type="application/json", body=json.dumps(REPLY_SNAPSHOT))
            elif parsed.path == "/monitoring/items":
                route.fulfill(content_type="application/json", body=json.dumps({
                    "ok": True, "items": [REPLY_ITEM], "total": 1, "has_more": False, "updated_at": "2026-01-02 10:00:00"}))
            elif parsed.path == "/customer-service/problems/ai-suggest":
                suggests.append((route.request.headers.get("x-browser-request-uuid"), json.loads(route.request.post_data)))
                route.fulfill(content_type="application/json", body=json.dumps({"ok": True, "data": suggestion}))
            elif parsed.path == "/customer-service/problems/reply":
                replies.append(json.loads(route.request.post_data))
                route.fulfill(content_type="application/json", body=json.dumps(
                    {"ok": True, "ai_case": {"recorded": True, "case_id": 9, "suggestion_use": "adopted"}}))
            elif not serve_static(route, parsed):
                route.fulfill(status=404, body="")

        context.route("**/*", serve)
        context.add_init_script("window.EventSource = undefined;")
        page.goto(f"{ORIGIN}/")
        page.locator(".monitor-reply-toggle").wait_for()
        page.click(".monitor-reply-toggle")
        page.locator(".problem-ai-reply-text").wait_for()
        assert "联系不上收件人" in page.inner_text(".monitor-ai") and "82%" in page.inner_text(".monitor-ai")
        # The drafted reply fills the empty reply box; the person can still change it.
        assert page.input_value(".monitor-reply textarea") == "合成：已联系收件人，明天上午派送"
        # 回复框里已有别的内容时直接替换，原处给“撤销”（用户 2026-12-02：直接做加撤销，不先弹确认框）。
        page.fill(".monitor-reply textarea", "合成：我自己写的回复")
        page.click(".problem-ai-reply .problem-ai-btn")
        assert page.input_value(".monitor-reply textarea") == "合成：已联系收件人，明天上午派送"
        assert page.locator(".bf-confirm").count() == 0
        page.click(".problem-ai-undo-btn")
        assert page.input_value(".monitor-reply textarea") == "合成：我自己写的回复"
        assert "已恢复" in page.inner_text(".problem-ai-undo")
        page.click(".problem-ai-reply .problem-ai-btn")
        page.fill(".monitor-reply textarea", "合成：已联系收件人，明天上午派送。")
        page.click(".problem-ai-undo-btn")  # 替换后又改过：不能撤销，不覆盖改过的内容
        assert page.input_value(".monitor-reply textarea") == "合成：已联系收件人，明天上午派送。"
        assert "不能撤销" in page.inner_text(".problem-ai-undo")
        page.click(".problem-ai-reply .problem-ai-btn")
        assert page.input_value(".monitor-reply textarea") == "合成：已联系收件人，明天上午派送"
        assert suggests[0][0] and suggests[0][1] == {"item": {"platform": "yunda", "account_id": "yunda_default",
                                                              "external_id": "Y-PROB-1", "source_direction": "query",
                                                              "waybill_no": "SYNTHETIC-1",
                                                              "registered_at": "2026-01-02 08:00:00"}}
        assert len(suggests) == 1
        page.fill(".monitor-reply textarea", "手写草稿")
        page.keyboard.press("Escape")
        page.locator(".monitor-ai").wait_for(state="detached")
        page.click(".monitor-reply-toggle")
        page.locator(".problem-ai-reply-text").wait_for()
        assert suggests[1][1] == suggests[0][1]
        assert page.input_value(".monitor-reply textarea") == "手写草稿"
        page.get_by_role("button", name="重新生成", exact=True).click()
        page.locator(".problem-ai-reply-text").wait_for()
        assert suggests[2][0] != suggests[1][0]
        assert suggests[2][1] == {**suggests[0][1], "force_regenerate": True}
        assert page.input_value(".monitor-reply textarea") == "手写草稿"
        page.click(".problem-ai-reply .problem-ai-btn")
        page.click(".reply-form-save")
        page.locator(".monitor-reply-learned").wait_for()
        assert replies[0]["ai_suggestion_id"] == "33333333-4444-4555-8666-777777777777"
        assert replies[0]["payload"]["reply_text"] == "合成：已联系收件人，明天上午派送"
        assert "已存入案例库" in page.inner_text(".monitor-reply-learned")
        assert len(suggests) == 3
        assert not errors


def test_reply_stays_open_through_failed_sync_and_late_rejection(app, browser):
    """A list timeout must not swallow the later result of a single manual reply."""
    html = app.template_env.get_template("portal.html").render(app_title="离线合成测试", settings=app.settings)
    replies, errors = [], []
    state = {"read": "ok"}

    def serve(route):
        parsed = urlparse(route.request.url)
        if parsed.netloc != "console.test":
            route.abort()
        elif parsed.path == "/":
            route.fulfill(content_type="text/html", body=html)
        elif parsed.path == "/monitoring/summary":
            if state["read"] == "timeout":
                route.fulfill(json={"ok": False, "status": 504, "message": "同步超时。", "retryable": True})
            elif state["read"] == "denied":
                route.fulfill(status=403, json={"ok": False})
            elif state["read"] == "partial":
                route.fulfill(json={**REPLY_SNAPSHOT, "systems": [*REPLY_SNAPSHOT["systems"],
                              {"system": "ronghui", "label": "融辉", "status": "error", "message": "读取超时"}]})
            else:
                route.fulfill(json=REPLY_SNAPSHOT)
        elif parsed.path == "/monitoring/items":
            items = [REPLY_ITEM, {"id": "another", "title": "其他待办", "occurred_at": "2026-01-01 08:00:00"}]
            route.fulfill(json={"ok": True, "items": items, "total": len(items), "has_more": False})
        elif parsed.path == "/customer-service/problems/reply":
            replies.append(route)
        elif not serve_static(route, parsed):
            route.fulfill(status=404, body="")

    with browser.new_context(viewport={"width": 390, "height": 844}) as context:
        page = context.new_page()
        page.set_default_timeout(5000)
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        context.route("**/*", serve)
        page.goto(ORIGIN)
        page.click(".monitor-reply-toggle")
        page.fill(".monitor-reply textarea", "合成回复草稿")
        with page.expect_request("**/customer-service/problems/reply"):
            page.click(".reply-form-save")
        page.wait_for_selector(".reply-form-save:disabled")
        state["read"] = "timeout"
        page.click("[data-monitoring-refresh]")
        page.locator("[data-monitoring-agent-status]").wait_for()
        assert "同步超时" in page.inner_text("[data-monitoring-agent-status]")
        assert "其他待办" not in page.inner_text("[data-monitoring-items]")
        assert page.locator(".reply-form-save").is_disabled()
        page.click('[data-monitoring-metric="problems"]')
        assert page.locator(".monitor-reply").is_visible()
        replies[0].fulfill(status=502, json={"ok": False, "message": "业务账号核对失败，本次回复未提交。"})
        page.locator(".reply-form-message[data-tone=error]").wait_for()
        assert "本次回复未提交" in page.inner_text(".reply-form-message")
        assert page.locator(".reply-form-message").bounding_box()["width"] > 200

        state["read"] = "partial"
        page.click("[data-monitoring-refresh]")
        page.locator("[data-monitoring-source-alert]").wait_for()
        assert page.input_value(".monitor-reply textarea") == "合成回复草稿"
        assert "本次回复未提交" in page.inner_text(".reply-form-message")
        state["read"] = "ok"
        page.click("[data-monitoring-refresh]")
        page.locator("[data-monitoring-source-alert]").wait_for(state="hidden")
        assert len(replies) == 1
        assert page.input_value(".monitor-reply textarea") == "合成回复草稿"
        page.keyboard.press("Escape")
        page.get_by_text("其他待办", exact=True).first.wait_for()
        page.click(".monitor-reply-toggle")
        assert page.input_value(".monitor-reply textarea") == "合成回复草稿"
        state["read"] = "denied"
        page.click("[data-monitoring-refresh]")
        page.locator("[data-monitoring-agent-status]").wait_for()
        assert not page.locator("[data-monitoring-items] li").count()
        assert not errors and len(replies) == 1


@pytest.mark.parametrize("failure", ["network", "proxy", "invalid_success", "unknown"])
def test_a_reply_lost_in_the_network_is_retried_with_the_same_request(app, browser, failure):
    replies = []
    body = app.template_env.get_template("portal.html").render(app_title="离线合成测试", message="",
                                                                message_kind="info", settings=app.settings)
    with browser.new_context(viewport={"width": 1440, "height": 900}) as context:
        page = context.new_page()
        page.set_default_timeout(5000)

        def serve(route):
            parsed = urlparse(route.request.url)
            if parsed.netloc != "console.test":
                route.abort()
            elif parsed.path == "/":
                route.fulfill(content_type="text/html", body=body)
            elif parsed.path == "/monitoring/summary":
                route.fulfill(content_type="application/json", body=json.dumps(REPLY_SNAPSHOT))
            elif parsed.path == "/monitoring/items":
                route.fulfill(content_type="application/json", body=json.dumps({
                    "ok": True, "items": [REPLY_ITEM], "total": 1, "has_more": False, "updated_at": "2026-01-02 10:00:00"}))
            elif parsed.path == "/customer-service/problems/reply":
                replies.append(route.request.headers.get("x-browser-request-uuid"))
                if len(replies) == 1:
                    if failure == "network":
                        route.abort("connectionreset")
                    elif failure == "unknown":
                        route.fulfill(status=502, json={"ok": False, "error_code": "WRITE_OUTCOME_UNKNOWN"})
                    else:
                        route.fulfill(status=502 if failure == "proxy" else 200, body="<html>gateway</html>")
                else:
                    route.fulfill(content_type="application/json", body=json.dumps({"ok": True}))
            elif not serve_static(route, parsed):
                route.fulfill(status=404, body="")

        context.route("**/*", serve)
        context.add_init_script("window.EventSource = undefined;")
        page.goto(f"{ORIGIN}/")
        page.locator(".monitor-reply-toggle").wait_for()
        page.click(".monitor-reply-toggle")
        page.fill(".monitor-reply textarea", "合成回复")
        page.click(".reply-form-save")
        page.wait_for_function("document.querySelector('.reply-form-message')?.dataset.tone === 'error'")
        assert "不确定是否已提交" in page.inner_text(".reply-form-message")
        page.click(".reply-form-save")
        page.locator(".monitor-reply-done").wait_for()
        assert replies[0] and replies[0] == replies[1]


PNG_1PX = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082")


def test_problem_images_are_shown_inside_the_card(app, browser):
    """用户 2026-12-01：问题件图片在卡片内查看——展开时按客服页同一详情接口读附件，缩略图点开看大图；失败可重试。"""
    details, previews = [], []
    body = app.template_env.get_template("portal.html").render(app_title="离线合成测试", message="",
                                                                message_kind="info", settings=app.settings)
    with browser.new_context(viewport={"width": 1440, "height": 900}) as context:
        page = context.new_page()
        page.set_default_timeout(5000)

        def serve(route):
            parsed = urlparse(route.request.url)
            if parsed.netloc != "console.test":
                route.abort()
            elif parsed.path == "/":
                route.fulfill(content_type="text/html", body=body)
            elif parsed.path == "/monitoring/summary":
                route.fulfill(content_type="application/json", body=json.dumps(REPLY_SNAPSHOT))
            elif parsed.path == "/monitoring/items":
                route.fulfill(content_type="application/json", body=json.dumps({
                    "ok": True, "items": [REPLY_ITEM], "total": 1, "has_more": False}))
            elif parsed.path == "/customer-service/problems/detail":
                details.append((route.request.headers.get("x-browser-request-uuid"), json.loads(route.request.post_data)))
                if len(details) == 1:
                    route.fulfill(status=502, content_type="application/json", body=json.dumps({"ok": False, "message": "合成：原平台超时"}))
                else:
                    route.fulfill(content_type="application/json", body=json.dumps({"ok": True, "details": [{
                        "prob_main_id": "Y-PROB-1", "file_arr": [
                            {"attachment_path": "/base/upload/synthetic-a.png", "old_name": "现场图一.png"},
                            {"attachment_path": "/base/upload/synthetic-b.jpg", "old_name": "现场图二.jpg"}]}]}))
            elif parsed.path == "/customer-service/problems/attachments/preview":
                previews.append(parse_qs(parsed.query))
                route.fulfill(content_type="image/png", body=PNG_1PX)
            elif not serve_static(route, parsed):
                route.fulfill(status=404, body="")

        context.route("**/*", serve)
        context.add_init_script("window.EventSource = undefined;")
        page.goto(f"{ORIGIN}/")
        page.click(".monitor-reply-toggle")
        files = page.locator("[data-inline-detail] .monitor-problem-files")
        files.locator(".monitor-problem-files-error").wait_for()
        assert "合成：原平台超时" in files.inner_text()
        assert page.locator(".monitor-reply textarea").is_visible()  # 读不到附件不影响回复
        files.locator(".monitor-problem-files-retry").click()
        files.locator(".monitor-problem-thumb").nth(1).wait_for()
        uuid, sent = details[1]
        assert uuid and sent["platform"] == "yunda" and sent["account_id"] == "yunda_default"
        assert sent["item"]["external_id"] == "Y-PROB-1" and sent["item"]["source_direction"] == "query"
        assert "图片 2 张" in files.inner_text()
        page.wait_for_function("[...document.querySelectorAll('.monitor-problem-thumb img')].every((img) => img.complete && img.naturalWidth === 1)")
        assert previews[0]["platform"] == ["yunda"] and previews[0]["account_id"] == ["yunda_default"]
        assert previews[0]["src"] == ["https://kyproblem.yunda56.com/ky_problem/public/index.php/base/upload/synthetic-a.png"]
        # 点缩略图直接弹窗看大图（2026-12-04 用户定）
        files.locator(".monitor-problem-thumb").nth(1).click()
        viewer = page.locator("dialog.monitor-problem-viewer[open]")
        viewer.wait_for()
        assert "现场图二.jpg · 第 2 / 2 张" in viewer.inner_text()
        viewer.get_by_text("下一张").click()
        assert "第 1 / 2 张" in viewer.inner_text()
        page.keyboard.press("ArrowRight")
        assert "第 2 / 2 张" in viewer.inner_text()
        viewer.get_by_text("关闭").click()
        assert viewer.count() == 0
        # Esc 只关图片，卡片仍展开
        files.locator(".monitor-problem-thumb").nth(0).click()
        viewer.wait_for()
        page.keyboard.press("Escape")
        assert viewer.count() == 0 and page.locator(".monitor-reply textarea").is_visible()
        # 点遮罩也关闭
        files.locator(".monitor-problem-thumb").nth(0).click()
        viewer.wait_for()
        page.mouse.click(5, 5)
        assert viewer.count() == 0
        # 收起再展开：附件不重复读取。
        page.keyboard.press("Escape")
        page.click(".monitor-reply-toggle")
        files.locator(".monitor-problem-thumb").nth(1).wait_for()
        assert len(details) == 2


RONGHUI_SELF_PICK_ITEM = {
    "id": "RH-1", "title": "开单为自提件", "occurred_at": "2026-01-02 08:00:00", "content": "合成问题正文",
    "status_label": "未回复", "waybill_no": "R-SYNTH-1",
    "reply": {"platform": "ronghui", "account_id": "price_default", "external_id": "RH-1", "source_direction": "received",
              "waybill_no": "R-SYNTH-1", "status": "", "registered_at": "2026-01-02 08:00:00",
              "form": {"platform": "ronghui", "blocked": "", "reply_max": 500, "return_opinions": [], "self_pick": True,
                       "pick_types": ["安排司机提货", "收件人自行提货", "其他"], "driver_pick_types": ["安排司机提货", "收件人自行提货"],
                       "pickup_days": ["2026-01-02", "2026-01-03"], "pickup_hours": ["09:00-10:00", "10:00-11:00"],
                       "max_drivers": 5, "piece_number": 3}},
}


def test_ronghui_self_pickup_reply_sends_the_original_form_fields(app, browser):
    replies = []
    snapshot = {"ok": True, "updated_at": "2026-01-02 10:00:00", "systems": [{"system": "ronghui", "label": "融辉", "status": "ok",
                "categories": [{"category_id": "ronghui:problems", "title": "问题件 · 未回复", "count": 1, "items_supported": True}]}]}
    body = app.template_env.get_template("portal.html").render(app_title="离线合成测试", message="",
                                                                message_kind="info", settings=app.settings)
    with browser.new_context(viewport={"width": 1440, "height": 900}) as context:
        page = context.new_page()
        page.set_default_timeout(5000)

        def serve(route):
            parsed = urlparse(route.request.url)
            if parsed.netloc != "console.test":
                route.abort()
            elif parsed.path == "/":
                route.fulfill(content_type="text/html", body=body)
            elif parsed.path == "/monitoring/summary":
                route.fulfill(content_type="application/json", body=json.dumps(snapshot))
            elif parsed.path == "/monitoring/items":
                route.fulfill(content_type="application/json", body=json.dumps({
                    "ok": True, "items": [RONGHUI_SELF_PICK_ITEM], "total": 1, "has_more": False}))
            elif parsed.path == "/customer-service/problems/reply":
                replies.append(json.loads(route.request.post_data))
                route.fulfill(content_type="application/json", body=json.dumps({"ok": True}))
            elif not serve_static(route, parsed):
                route.fulfill(status=404, body="")

        context.route("**/*", serve)
        context.add_init_script("window.EventSource = undefined;")
        page.goto(f"{ORIGIN}/")
        page.click(".monitor-reply-toggle")
        assert page.locator(".monitor-reply .reply-form-driver").count() == 0  # drivers only after a pickup type
        page.get_by_label("安排司机提货").check()
        # 原页：选了提货方式就生成第一行，件数默认开单件数，行末“添加司机”，计数右上。
        assert page.input_value("[aria-label='司机1件数']") == "3"
        assert page.inner_text(".reply-form-counter") == "当前已添加 1 名司机（最多5名）"
        page.fill("[aria-label='司机1司机姓名']", "合成司机")
        page.fill("[aria-label='司机1手机号']", "1380000")
        page.locator("[aria-label='司机1身份证号']").focus()  # leaving a box checks it, message under it
        assert page.locator(".reply-form-driver-input").nth(1).inner_text() == "手机号格式不正确"
        page.fill("[aria-label='司机1手机号']", "13800000000")
        page.fill("[aria-label='司机1车牌号']", "湘E12345")
        page.fill("[aria-label='司机1件数']", "2")
        page.select_option("[aria-label='提货日期']", "2026-01-03")
        page.select_option("[aria-label='提货时间段']", "10:00-11:00")
        page.get_by_text("添加司机", exact=True).click()
        assert page.locator(".monitor-reply .reply-form-driver").count() == 2
        page.click(".reply-form-save")  # an empty second row blocks saving, as on the original page
        page.wait_for_function("document.querySelector('.reply-form-message')?.textContent === '司机信息填完整!'")
        assert not replies
        page.get_by_text("删除司机").click()
        assert page.locator(".monitor-reply .reply-form-driver").count() == 1
        assert page.input_value("[aria-label='司机1司机姓名']") == "合成司机"
        page.fill("[aria-label='回复']", "已安排司机提货")
        page.click(".reply-form-save")
        page.locator(".monitor-reply-done").wait_for()
        assert replies[0]["item"]["registered_at"] == "2026-01-02 08:00:00"
        assert replies[0]["payload"] == {
            "reply_text": "已安排司机提货", "pick_type": "安排司机提货", "pickup_day": "2026-01-03", "pickup_hour": "10:00-11:00",
            "drivers": [{"name": "合成司机", "phone": "13800000000", "idCard": "", "plate": "湘E12345", "count": "2"}],
        }


def test_yunda_reply_attachments_upload_at_once_and_go_with_the_reply(app, browser):
    replies, uploads = [], []
    body = app.template_env.get_template("portal.html").render(app_title="离线合成测试", message="",
                                                                message_kind="info", settings=app.settings)
    with browser.new_context(viewport={"width": 1440, "height": 900}) as context:
        page = context.new_page()
        page.set_default_timeout(5000)

        def serve(route):
            parsed = urlparse(route.request.url)
            if parsed.netloc != "console.test":
                route.abort()
            elif parsed.path == "/":
                route.fulfill(content_type="text/html", body=body)
            elif parsed.path == "/monitoring/summary":
                route.fulfill(content_type="application/json", body=json.dumps(REPLY_SNAPSHOT))
            elif parsed.path == "/monitoring/items":
                route.fulfill(content_type="application/json", body=json.dumps({
                    "ok": True, "items": [REPLY_ITEM], "total": 1, "has_more": False}))
            elif parsed.path == "/customer-service/problems/attachments/upload":
                data = route.request.post_data_buffer or b""
                uploads.append((route.request.headers.get("x-browser-request-uuid"), b'name="purpose"' in data and b"problem_reply" in data,
                                b'name="account_id"' in data and b"yunda_default" in data))
                route.fulfill(content_type="application/json", body=json.dumps({"ok": True, "attachment": {
                    "platform": "yunda", "file_name": "a.txt", "old_name": "a.txt", "new_name": "x1.txt", "file_path": "/up/x1.txt"}}))
            elif parsed.path == "/customer-service/problems/reply":
                replies.append(json.loads(route.request.post_data))
                route.fulfill(content_type="application/json", body=json.dumps({"ok": True}))
            elif not serve_static(route, parsed):
                route.fulfill(status=404, body="")

        context.route("**/*", serve)
        context.add_init_script("window.EventSource = undefined;")
        page.goto(f"{ORIGIN}/")
        page.click(".monitor-reply-toggle")
        assert page.inner_text(".attach-zone") == "附件选择（最多3个，最大5M，支持拖拽）"
        page.set_input_files(".attach-zone input", files=[{"name": "a&b.txt", "mimeType": "text/plain", "buffer": b"x"}])
        page.wait_for_function("document.querySelector('.attach-message')?.textContent === '不支持文件名包含符号的文件'")
        assert not uploads
        page.set_input_files(".attach-zone input", files=[{"name": "a.txt", "mimeType": "text/plain", "buffer": b"x"}])
        page.locator(".attach-item").wait_for()
        assert page.inner_text(".attach-name") == "a.txt"
        assert uploads and uploads[0][0] and uploads[0][1] and uploads[0][2]
        page.fill("[aria-label='回复正文']", "已处理，附件为签收照片")
        page.click(".reply-form-save")
        page.locator(".monitor-reply-done").wait_for()
        assert replies[0]["payload"]["attachments"] == [
            {"platform": "yunda", "file_name": "a.txt", "old_name": "a.txt", "new_name": "x1.txt", "file_path": "/up/x1.txt"}]


WORK_SNAPSHOT = {
    "ok": True, "updated_at": "2026-01-02 10:00:00", "stale": False, "refreshing": False,
    "systems": [{"system": "ronghui", "label": "融辉", "status": "ok", "categories": [
        {"category_id": "ronghui:work_response", "title": "收到工单 · 待响应", "count": 1, "items_supported": True}]}],
}


def _open_action(page, operation):
    """主操作直接点；其余动作在卡片“更多”菜单里（frontend-spec 70）。处理区都在卡片内展开。"""
    primary = page.locator(f".monitor-card-primary[data-operation='{operation}']")
    if primary.count():
        primary.first.click()
        return
    page.locator(f".monitor-item:has(.monitor-more-menu .action-button[data-operation='{operation}']) .monitor-card-more").first.click()
    page.locator(f".monitor-more-menu .action-button[data-operation='{operation}']").first.click()


def _open_create(page, label):
    """标题栏“新建”菜单（frontend-spec 70 §5）：表单在消息流顶部展开。"""
    page.locator(".monitor-create-toggle").click()
    page.locator(".monitor-create .monitor-menu-item", has_text=label).click()


def _no_horizontal_overflow(page):
    return page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def _work_item():
    from shared.original_page_actions import work_order_specs

    row = {"WORK_ORDER_CODE": "W-SYN-1", "BILL_CODE": "SYNTHETIC-2", "WORK_TYPE": "咨询单", "WORK_NAME": "合成类别",
           "WORK_CONTENT": "合成工单正文", "WORK_STATE": "待责任方响应", "URGE_COUNT": 0, "APPEAL_STATUS": None}
    return {"id": "W-SYN-1", "title": "合成类别", "occurred_at": "2026-01-02 08:00:00", "content": "合成工单正文",
            "status_label": "待责任方响应", "waybill_no": "SYNTHETIC-2",
            "actions": {"platform": "ronghui", "account_id": "ronghui_daxiang_s",
                        "item": {"external_id": "W-SYN-1", "BILL_CODE": "SYNTHETIC-2", "WORK_TYPE": "咨询单", "WORK_NAME": "合成类别"},
                        "specs": work_order_specs(row, {"loginEmpName": "合成员工", "loginSiteName": "合成网点"})}}


def test_work_order_buttons_open_the_original_dialog_and_save(app, browser):
    """用户 2026-11-27：工单按原页工具栏处理；原页拦下的按钮显示原页提示，对话框字段与原页一致。"""
    posts = []
    body = app.template_env.get_template("portal.html").render(app_title="离线合成测试", message="",
                                                                message_kind="info", settings=app.settings)
    with browser.new_context(viewport={"width": 1440, "height": 900}) as context:
        page = context.new_page()
        page.set_default_timeout(5000)

        def serve(route):
            parsed = urlparse(route.request.url)
            if parsed.netloc != "console.test":
                route.abort()
            elif parsed.path == "/":
                route.fulfill(content_type="text/html", body=body)
            elif parsed.path == "/monitoring/summary":
                route.fulfill(content_type="application/json", body=json.dumps(WORK_SNAPSHOT))
            elif parsed.path == "/monitoring/items":
                route.fulfill(content_type="application/json", body=json.dumps({
                    "ok": True, "items": [_work_item()], "total": 1, "has_more": False}))
            elif parsed.path == "/customer-service/process":
                posts.append((route.request.headers.get("x-browser-request-uuid"), json.loads(route.request.post_data)))
                route.fulfill(content_type="application/json", body=json.dumps({"ok": True, "verified": True}))
            elif not serve_static(route, parsed):
                route.fulfill(status=404, body="")

        context.route("**/*", serve)
        context.add_init_script("window.EventSource = undefined;")
        page.goto(f"{ORIGIN}/")
        page.locator(".action-button[data-operation='respond']").wait_for()
        # 原页会拦下的按钮（完结：状态不支持；申诉：不是待申诉）不显示；轮到我做的“响应”是深色主操作，
        # 其余动作在“更多”里；卡片动作顺序固定为 稍后 → 更多 → 主操作 → 原页（frontend-spec 70）。
        primary = page.locator(".monitor-card-primary")
        assert primary.inner_text() == "响应" and primary.get_attribute("data-operation") == "respond"
        assert "is-primary" in primary.get_attribute("class")
        assert page.locator(".monitor-card-actions > *").all_inner_texts()[:3] == ["稍后", "更多", "响应"]
        page.click(".monitor-card-more")
        assert page.locator(".monitor-more-menu .action-button").all_inner_texts() == ["催工单"]
        assert "is-quiet" in page.get_attribute(".monitor-more-menu .action-button[data-operation='urge']", "class")
        page.keyboard.press("Escape")
        assert page.locator(".monitor-more-menu").is_hidden()
        # 列表不分组、不折叠（用户 2026-11-28）；卡片白底，待我处理只用状态标签和红点。
        assert page.locator(".monitor-group-head").count() == 0
        assert page.locator(".monitor-item.is-attention").count() == 1
        assert page.locator(".monitor-item-unread").count() == 1
        assert page.locator(".monitor-platform-tag").inner_text() == "融辉"
        page.click(".action-button[data-operation='respond']")
        # 卡片原位展开：不出现对话框，处理区在这张卡里；字段与原页对话框相同。
        assert page.locator(".action-dialog").count() == 0 and page.locator("dialog[open]").count() == 0
        dialog = page.locator(".monitor-item [data-inline-detail]")
        assert dialog.is_visible() and primary.get_attribute("aria-expanded") == "true"
        assert primary.get_attribute("aria-controls") == dialog.get_attribute("id")
        assert dialog.locator(".monitor-inline-tab").all_inner_texts() == ["响应", "催工单"]
        assert dialog.locator(".action-label").all_inner_texts() == ["处理人", "处理站点", "工单类型", "工单类别", "工单内容", "*处理内容"]
        assert page.input_value("[aria-label='处理人']") == "合成员工"
        assert _no_horizontal_overflow(page)
        dialog.locator(".action-save").click()
        assert dialog.locator(".action-message").inner_text() == "处理内容不能为空"
        assert not posts
        page.fill("[aria-label='处理内容']", "已联系客户，今天派送")
        # Esc 收起，焦点回到主操作；再展开时草稿还在。
        page.keyboard.press("Escape")
        assert dialog.is_hidden() and primary.get_attribute("aria-expanded") == "false"
        assert page.evaluate("document.activeElement?.classList.contains('monitor-card-primary')")
        primary.click()
        assert page.input_value("[aria-label='处理内容']") == "已联系客户，今天派送"
        page.set_viewport_size({"width": 1280, "height": 900})
        assert _no_horizontal_overflow(page)
        dialog.locator(".action-save").click()
        page.wait_for_function("document.querySelector('.monitor-item-status')?.textContent === '已响应'")
        uuid, sent = posts[0]
        assert uuid
        assert sent == {"platform": "ronghui", "account_id": "ronghui_daxiang_s",
                        "item": {"external_id": "W-SYN-1", "BILL_CODE": "SYNTHETIC-2", "WORK_TYPE": "咨询单", "WORK_NAME": "合成类别"},
                        "kind": "work_order", "operation": "respond",
                        "payload": {"HANDLE_CONTENT": "已联系客户，今天派送", "attachments": []}}


def test_yunda_work_order_and_transfer_buttons(app, browser):
    """韵达工单“回复处理”外呼人身份切换带出姓名电话；调拨件“接单”按原页确认后直接提交。"""
    from shared.original_page_actions import cssp_specs, transfer_specs

    detail = {"complaintId": "C-SYN", "compStatus": 3, "compStatusName": "已首回，待处理", "comper": "合成投诉人", "comperPhone": "13800000000",
              "sender": "合成寄件人", "senderPhone": "13900000000", "receiver": "", "receiverPhone": ""}
    items = [
        {"id": "C-SYN", "title": "合成工单", "occurred_at": "2026-01-02 08:00:00", "content": "合成工单正文", "status_label": "已首回，待处理",
         "actions": {"platform": "yunda", "account_id": "yunda_default", "item": {"external_id": "C-SYN"}, "specs": cssp_specs(detail)}},
        {"id": "R-SYN", "title": "调拨件待接单", "occurred_at": "2026-01-02 07:00:00", "content": "合成调拨件", "status_label": "待接单",
         "actions": {"platform": "yunda", "account_id": "yunda_default", "item": {"external_id": "R-SYN"},
                     "specs": transfer_specs({"Replace_Id": "R-SYN", "Replace_Status_Code": "0"})}},
    ]
    snapshot = {"ok": True, "updated_at": "2026-01-02 10:00:00", "stale": False, "refreshing": False,
                "systems": [{"system": "yunda", "label": "韵达", "status": "ok", "categories": [
                    {"category_id": "yunda:work_orders", "title": "收到的待处理工单", "count": 2, "items_supported": True}]}]}
    posts = []
    body = app.template_env.get_template("portal.html").render(app_title="离线合成测试", message="",
                                                                message_kind="info", settings=app.settings)
    with browser.new_context(viewport={"width": 1440, "height": 900}) as context:
        page = context.new_page()
        page.set_default_timeout(5000)

        def serve(route):
            parsed = urlparse(route.request.url)
            if parsed.netloc != "console.test":
                route.abort()
            elif parsed.path == "/":
                route.fulfill(content_type="text/html", body=body)
            elif parsed.path == "/monitoring/summary":
                route.fulfill(content_type="application/json", body=json.dumps(snapshot))
            elif parsed.path == "/monitoring/items":
                route.fulfill(content_type="application/json", body=json.dumps({"ok": True, "items": items, "total": 2, "has_more": False}))
            elif parsed.path == "/customer-service/process":
                posts.append(json.loads(route.request.post_data))
                route.fulfill(content_type="application/json", body=json.dumps({"ok": True, "verified": True}))
            elif not serve_static(route, parsed):
                route.fulfill(status=404, body="")

        context.route("**/*", serve)
        context.add_init_script("window.EventSource = undefined;")
        page.goto(f"{ORIGIN}/")
        page.locator(".action-button[data-operation='reply_handling']").wait_for()
        assert page.locator(".monitor-card-primary").all_inner_texts() == ["回复处理", "接单"]
        # 已首回的工单原页不能再立即响应：按钮不显示，主按钮是“回复处理”。
        assert page.locator(".action-button[data-operation='prompt_resp']").count() == 0
        assert "is-primary" in page.get_attribute(".action-button[data-operation='reply_handling']", "class")
        page.click(".action-button[data-operation='reply_handling']")
        assert page.input_value("[aria-label='姓名']") == "合成投诉人"
        page.check(".action-radio:has-text('发件人') input")
        assert page.input_value("[aria-label='姓名']") == "合成寄件人" and page.input_value("[aria-label='外呼电话']") == "13900000000"
        page.check(".action-radio:has-text('第三方') input")
        assert page.input_value("[aria-label='姓名']") == ""
        page.fill("[aria-label='姓名']", "合成第三方")
        page.fill("[aria-label='外呼电话']", "13700000000")
        page.fill("[aria-label='沟通记录']", "已沟通")
        page.locator("[data-inline-detail] .action-save").click()
        page.wait_for_function("document.querySelectorAll('.monitor-item-status')[0]?.textContent === '已回复处理'")
        assert posts[0]["payload"] == {"putboundIdentity": "第三方", "customerName": "合成第三方", "callNumber": "13700000000",
                                       "dealContent": "已沟通", "attachments": []}
        # 调拨件“接单”：原页的确认语显示在卡片内的确认区，确认后提交（不弹浏览器确认框）。
        page.once("dialog", lambda dialog: (posts.append({"unexpected": dialog.message}), dialog.dismiss()))
        page.click(".action-button[data-operation='accept']")
        confirm = page.locator(".monitor-item .action-inline-confirm")
        assert confirm.locator(".action-inline-question").inner_text() == "是否确认接单？"
        # 同一时间只展开一条：展开调拨件时工单那张已收起。
        assert page.locator("[data-inline-detail]:not([hidden])").count() == 1
        assert len(posts) == 1  # 确认前不提交
        confirm.locator(".action-save").click()
        page.wait_for_function("document.querySelectorAll('.monitor-item-status')[1]?.textContent === '已接单'")
        assert posts[1]["kind"] == "transfer" and posts[1]["operation"] == "accept" and posts[1]["item"] == {"external_id": "R-SYN"}
        assert not any("unexpected" in post for post in posts)


def test_ronghui_new_appeal_dialog_links_process_and_appeal_types(app, browser):
    """融辉“新增申诉”：处理类型决定申诉类型下拉，选中申诉类型带出提示文字；偷重偷方时显示实际重量。"""
    from shared.original_page_actions import complaint_against_specs

    row = {"EXCEPTION_ID": "E-SYN", "BILL_CODE": "SYNTHETIC-3", "APPEAL_TYPE": "差错处理", "EXCEPTION_VOLUME": "20"}
    item = {"id": "E-SYN", "title": "合成被投诉", "occurred_at": "2026-01-02 08:00:00", "content": "合成投诉", "status_label": "投诉待审核",
            "actions": {"platform": "ronghui", "account_id": "ronghui_daxiang_s", "item": {"external_id": "E-SYN", "BILL_CODE": "SYNTHETIC-3"},
                        "specs": complaint_against_specs(row, {"loginEmpName": "合成员工", "loginSiteName": "合成网点"})}}
    snapshot = {"ok": True, "updated_at": "2026-01-02 10:00:00", "stale": False, "refreshing": False,
                "systems": [{"system": "ronghui", "label": "融辉", "status": "ok", "categories": [
                    {"category_id": "ronghui:complaints_against", "title": "被投诉 · 未完结", "count": 1, "items_supported": True}]}]}
    lookups, posts = [], []
    body = app.template_env.get_template("portal.html").render(app_title="离线合成测试", message="",
                                                                message_kind="info", settings=app.settings)
    with browser.new_context(viewport={"width": 1440, "height": 900}) as context:
        page = context.new_page()
        page.set_default_timeout(5000)

        def serve(route):
            parsed = urlparse(route.request.url)
            if parsed.netloc != "console.test":
                route.abort()
            elif parsed.path == "/":
                route.fulfill(content_type="text/html", body=body)
            elif parsed.path == "/monitoring/summary":
                route.fulfill(content_type="application/json", body=json.dumps(snapshot))
            elif parsed.path == "/monitoring/items":
                route.fulfill(content_type="application/json", body=json.dumps({"ok": True, "items": [item], "total": 1, "has_more": False}))
            elif parsed.path == "/customer-service/lookup":
                sent = json.loads(route.request.post_data)
                lookups.append((sent["operation"], sent["payload"]))
                if sent["operation"] == "process_types":
                    options = [{"value": "差错处理", "label": "差错处理"}, {"value": "仲裁处理", "label": "仲裁处理"}]
                else:
                    options = ([{"value": "偷重偷方", "label": "偷重偷方", "meta": {"TIP": "请上传称重照片"}},
                                {"value": "延误", "label": "延误", "meta": {"TIP": "说明延误原因"}}]
                               if sent["payload"].get("PROCESS_TYPE") == "差错处理" else [{"value": "仲裁类", "label": "仲裁类", "meta": {}}])
                route.fulfill(content_type="application/json", body=json.dumps({"ok": True, "options": options}))
            elif parsed.path == "/customer-service/process":
                posts.append(json.loads(route.request.post_data))
                route.fulfill(content_type="application/json", body=json.dumps({"ok": True, "verified": True}))
            elif not serve_static(route, parsed):
                route.fulfill(status=404, body="")

        context.route("**/*", serve)
        context.add_init_script("window.EventSource = undefined;")
        page.goto(f"{ORIGIN}/")
        _open_action(page, "appeal")
        page.wait_for_function("[...document.querySelectorAll('[aria-label=\"申诉类型\"] option')].length === 3")
        assert page.input_value("[aria-label='处理类型']") == "差错处理"
        assert page.locator("[data-action-row='PRACTICAL_WEIGHT']").is_hidden()
        page.select_option("[aria-label='申诉类型']", "偷重偷方")
        assert page.get_attribute("[aria-label='申诉内容']", "placeholder") == "请上传称重照片"
        assert page.locator("[data-action-row='PRACTICAL_WEIGHT']").is_visible()
        page.select_option("[aria-label='处理类型']", "仲裁处理")
        page.wait_for_function("[...document.querySelectorAll('[aria-label=\"申诉类型\"] option')].map((o) => o.value).includes('仲裁类')")
        assert ("appeal_types", {"PROCESS_TYPE": "仲裁处理"}) in lookups
        page.select_option("[aria-label='申诉类型']", "仲裁类")
        page.fill("[aria-label='联系方式']", "13800000000")
        page.locator("[data-inline-detail] .action-save").click()
        page.wait_for_function("document.querySelector('.monitor-item-status')?.textContent === '已新增申诉'")
        sent = posts[0]["payload"]
        assert sent["PROCESS_TYPE"] == "仲裁处理" and sent["APPEAL_TYPE"] == "仲裁类" and sent["CLAIM_AMOUNT"] == "20"
        assert sent["PHONE"] == "13800000000" and len([key for key in sent if key.startswith("appeal_file")]) == 10


def test_yunda_receive_toolbar_and_appoint(app, browser):
    """韵达工单分类上方的“接单”读本站待接单量后提交本次接单量；工单“转人员”从本机构人员里查找选择。"""
    from shared.original_page_actions import cssp_receive_specs, cssp_specs

    permissions = frozenset({"comp:sysCompDeal:receive", "comp:sysCompDeal:receiveAppointUser"})
    detail = {"complaintId": "C-SYN", "compStatus": 2, "compStatusName": "已响应，待首回"}
    snapshot = {"ok": True, "updated_at": "2026-01-02 10:00:00", "stale": False, "refreshing": False,
                "systems": [{"system": "yunda", "label": "韵达", "status": "ok", "categories": [
                    {"category_id": "yunda:work_orders", "title": "收到的待处理工单", "count": 1, "items_supported": True,
                     "actions": {"platform": "yunda", "account_id": "yunda_default", "label": "韵达工单",
                                 "item": {"external_id": "receive"}, "specs": cssp_receive_specs(permissions)}}]}]}
    items = [{"id": "C-SYN", "title": "合成工单", "occurred_at": "2026-01-02 08:00:00", "content": "合成工单正文", "status_label": "已响应，待首回",
              "actions": {"platform": "yunda", "account_id": "yunda_default", "item": {"external_id": "C-SYN", "waybill_no": "W1"},
                          "specs": cssp_specs(detail, permissions)}}]
    posts, lookups = [], []
    body = app.template_env.get_template("portal.html").render(app_title="离线合成测试", message="",
                                                                message_kind="info", settings=app.settings)
    with browser.new_context(viewport={"width": 1440, "height": 900}) as context:
        page = context.new_page()
        page.set_default_timeout(5000)

        def serve(route):
            parsed = urlparse(route.request.url)
            if parsed.netloc != "console.test":
                route.abort()
            elif parsed.path == "/":
                route.fulfill(content_type="text/html", body=body)
            elif parsed.path == "/monitoring/summary":
                route.fulfill(content_type="application/json", body=json.dumps(snapshot))
            elif parsed.path == "/monitoring/items":
                route.fulfill(content_type="application/json", body=json.dumps({"ok": True, "items": items, "total": 1, "has_more": False}))
            elif parsed.path == "/customer-service/lookup":
                sent = json.loads(route.request.post_data)
                lookups.append((sent["operation"], sent["payload"]))
                data = {"ok": True, "value": "7"} if sent["operation"] == "receive_count" else {
                    "ok": True, "sites": [{"SITE_CODE": "1001", "SITE_NAME": "合成员工(1001)"}]}
                route.fulfill(content_type="application/json", body=json.dumps(data))
            elif parsed.path == "/customer-service/process":
                posts.append(json.loads(route.request.post_data))
                route.fulfill(content_type="application/json", body=json.dumps({"ok": True, "verified": True}))
            elif not serve_static(route, parsed):
                route.fulfill(status=404, body="")

        context.route("**/*", serve)
        context.add_init_script("window.EventSource = undefined;")
        page.goto(f"{ORIGIN}/")
        # 分类工具栏收成标题栏的次级“新建”菜单，不再有常驻新增按钮（frontend-spec 70 §5）。
        toolbar = page.locator(".monitor-create")
        toolbar.locator(".monitor-create-toggle").wait_for()
        assert toolbar.locator(".monitor-create-toggle").inner_text() == "新建"
        assert toolbar.locator(".monitor-menu-item").all_text_contents() == ["韵达接单"]
        # 只有“结单…”等有权限的按钮显示；本账号有转人员权限、没有加急接单权限。
        assert page.locator(".monitor-item .action-button[data-operation='appoint']").count() == 1
        assert page.locator(".action-button[data-operation='urgent_receive']").count() == 0
        _open_create(page, "韵达接单")
        panel = page.locator("[data-monitoring-create-panel]")
        page.wait_for_function("document.querySelector('[aria-label=\"本站待接单量\"]')?.value === '7'")
        assert page.locator(".action-dialog").count() == 0 and panel.is_visible()
        panel.locator(".action-save").click()
        assert panel.locator(".action-message").inner_text() == "本次接单量不能为空"
        page.fill("[aria-label='本次接单量']", "2")
        panel.locator(".action-save").click()
        page.wait_for_function("document.querySelector('[data-monitoring-create-panel]').hidden")
        assert posts[0]["operation"] == "receive" and posts[0]["payload"] == {"receiveNum": "2"}
        _open_action(page, "appoint")
        page.fill("[aria-label='转入人员']", "合成")
        page.click("[data-inline-detail] .action-site-search")
        page.click(".action-site-option")
        page.locator("[data-inline-detail] .action-save").click()
        page.wait_for_function("document.querySelector('[data-inline-detail]').hidden")
        assert posts[1]["operation"] == "appoint" and posts[1]["payload"] == {"user_code": "1001"}
        assert ("people", {"key": "合成"}) in lookups


def _incoming_complaints_snapshot(count=0):
    """消息中心只读被投诉，两个新建操作共用被投诉分类的工具栏。"""
    from shared.original_page_actions import appeal_create_spec, complaint_form_spec

    choices = [("ronghui_default", "操作场账号"), ("price_default", "大祥站账号"),
               ("ronghui_daxiang_s", "大祥S站账号"), ("ronghui_self_pickup_problem", "自提部账号")]
    return {"ok": True, "updated_at": "2026-01-02 10:00:00", "stale": False, "refreshing": False,
            "systems": [{"system": "ronghui", "label": "融辉", "status": "ok", "categories": [
                {"category_id": "ronghui:complaints_against", "title": "被投诉 · 未完结", "count": count, "items_supported": True,
                 "actions": {"platform": "ronghui", "account_id": "ronghui_default", "item": {"external_id": "new"},
                             "specs": [complaint_form_spec(None, {}, choices), appeal_create_spec(choices)]}}]}]}


def test_complaint_card_counts_only_incoming_complaints_and_arbitration(app, browser):
    snapshot = _incoming_complaints_snapshot(count=1)
    snapshot["systems"][0]["categories"].append(
        {"category_id": "ronghui:work_response", "title": "收到工单 · 待响应", "count": 1, "items_supported": True})
    snapshot["systems"].append({"system": "yunda", "label": "韵达", "status": "ok", "categories": [
        {"category_id": "yunda:arbitrations", "title": "仲裁 · 未结束", "count": 1, "items_supported": True}]})
    titles = {"ronghui:complaints_against": "合成被投诉", "yunda:arbitrations": "合成仲裁", "ronghui:work_response": "合成工单"}
    requested = []
    body = app.template_env.get_template("portal.html").render(app_title="离线合成测试", message="",
                                                                message_kind="info", settings=app.settings)
    with browser.new_context(viewport={"width": 1440, "height": 900}) as context:
        page = context.new_page()
        page.set_default_timeout(5000)

        def serve(route):
            parsed = urlparse(route.request.url)
            if parsed.netloc != "console.test":
                route.abort()
            elif parsed.path == "/":
                route.fulfill(content_type="text/html", body=body)
            elif parsed.path == "/monitoring/summary":
                route.fulfill(json=snapshot)
            elif parsed.path == "/monitoring/items":
                category = parse_qs(parsed.query)["category_id"][0]
                requested.append(category)
                item = {"id": category, "title": titles.get(category, "不应展示"), "occurred_at": "2026-01-02 08:00:00",
                        "content": "合成正文"}
                route.fulfill(json={"ok": True, "items": [item], "total": 1, "has_more": False})
            elif not serve_static(route, parsed):
                route.fulfill(status=404, body="")

        context.route("**/*", serve)
        page.goto(f"{ORIGIN}/")
        rows = page.locator("[data-monitoring-items] .monitor-item-title")
        rows.nth(2).wait_for()
        assert set(requested) == set(titles)
        card = page.locator('[data-monitoring-metric="complaints"]')
        assert card.locator("[data-monitoring-metric-value]").inner_text() == "2"
        assert card.locator("[data-monitoring-metric-note]").inner_text() == "被投诉 1 · 仲裁 1"
        card.click()
        # 切换分类会先清空旧列表，等新结果渲染完再检查内容。
        loaded = page.locator('[data-monitoring-items][aria-busy="false"] .monitor-item-title')
        loaded.nth(1).wait_for()
        assert rows.count() == 2
        assert set(rows.all_inner_texts()) == {"合成被投诉", "合成仲裁"}
        page.locator('[data-monitoring-source-switch] [data-source="ronghui"]').click()
        loaded.first.wait_for()
        assert rows.all_inner_texts() == ["合成被投诉"]
        assert not {"ronghui:complaints_filed", "ronghui:appeals"}.intersection(requested)

        # 手机布局把“新建”移到左边，菜单也必须从按钮左边缘向右展开。
        page.set_viewport_size({"width": 320, "height": 740})
        page.locator(".monitor-create-toggle").click()
        menu = page.locator(".monitor-create .monitor-more-menu")
        menu.wait_for()
        assert menu.locator(".monitor-menu-item").all_inner_texts() == ["新增投诉", "新增申诉"]
        bounds = menu.bounding_box()
        assert 0 <= bounds["x"] and bounds["x"] + bounds["width"] <= 320
        assert all(item.bounding_box()["height"] >= 44 for item in menu.locator(".monitor-menu-item").all())
        assert bounds["y"] + bounds["height"] <= page.locator("[data-monitoring-source-switch]").bounding_box()["y"]


def test_ronghui_appeal_create_picks_business_account(app, browser):
    """在被投诉分类上新建申诉，联动查询和提交都用所选账号。"""
    snapshot = _incoming_complaints_snapshot()
    lookups, posts = [], []
    body = app.template_env.get_template("portal.html").render(app_title="离线合成测试", message="",
                                                                message_kind="info", settings=app.settings)
    with browser.new_context(viewport={"width": 1440, "height": 900}) as context:
        page = context.new_page()
        page.set_default_timeout(5000)

        def serve(route):
            parsed = urlparse(route.request.url)
            if parsed.netloc != "console.test":
                route.abort()
            elif parsed.path == "/":
                route.fulfill(content_type="text/html", body=body)
            elif parsed.path == "/monitoring/summary":
                route.fulfill(content_type="application/json", body=json.dumps(snapshot))
            elif parsed.path == "/monitoring/items":
                route.fulfill(content_type="application/json", body=json.dumps({"ok": True, "items": [], "total": 0, "has_more": False}))
            elif parsed.path == "/customer-service/lookup":
                sent = json.loads(route.request.post_data)
                lookups.append((sent["account_id"], sent["operation"]))
                options = [{"value": "差错处理", "label": "差错处理"}] if sent["operation"] == "process_types" else [
                    {"value": "延误", "label": "延误", "meta": {}}]
                route.fulfill(content_type="application/json", body=json.dumps({"ok": True, "options": options}))
            elif parsed.path == "/customer-service/process":
                posts.append(json.loads(route.request.post_data))
                route.fulfill(content_type="application/json", body=json.dumps({"ok": True, "verified": True}))
            elif not serve_static(route, parsed):
                route.fulfill(status=404, body="")

        context.route("**/*", serve)
        context.add_init_script("window.EventSource = undefined;")
        page.goto(f"{ORIGIN}/")
        _open_create(page, "新增申诉")
        page.select_option("[aria-label='业务账号']", "price_default")
        page.wait_for_function("document.querySelector('[aria-label=\"处理类型\"]').options.length === 2")
        assert ("price_default", "process_types") in lookups
        page.fill("[aria-label='运单号']", "SYNTHETIC-9")
        page.select_option("[aria-label='处理类型']", "差错处理")
        page.wait_for_function("document.querySelector('[aria-label=\"申诉类型\"]').options.length === 2")
        page.select_option("[aria-label='申诉类型']", "延误")
        page.fill("[aria-label='联系方式']", "13800000000")
        page.fill("[aria-label='索赔金额']", "10")
        page.locator("[data-monitoring-create-panel] .action-save").click()
        page.wait_for_function("document.querySelector('[data-monitoring-create-panel]').hidden")
        assert posts[0]["account_id"] == "price_default" and posts[0]["operation"] == "create"
        assert posts[0]["payload"]["BILL_CODE"] == "SYNTHETIC-9"


def test_ronghui_complaint_create_dialog_follows_the_original_form(app, browser):
    """融辉投诉方登记“新增”：运单带出日期，三级联动，投诉类型决定被投诉网点、处理部门与附件科目，提交原页字段。"""
    snapshot = _incoming_complaints_snapshot()
    lookups, posts, uploads = [], [], []
    answers = {
        "bill": {"bill": {"SEND_DATE": "2026-01-01 08:00:00", "REGISTER_DATE": "2026-01-01 08:00:00", "SIGN_DATE": "", "PRODUCT_TYPE": "普通"}},
        "process_types": {"options": [{"value": "差错处理", "label": "差错处理"}, {"value": "仲裁处理", "label": "仲裁处理"}]},
        "categories": {"options": [{"value": "延误类", "label": "延误类"}]},
        "types": {"options": [{"value": "延误", "label": "延误", "meta": {"TYPE_CODE": "T1", "SITE_TYPE": "一级网点,二级网点",
                                                                         "BL_ARBITRATION": "1", "IS_COMPLAINT_CONTENT": "1", "DEPT_NAME": "合成部门"}}]},
        "subjects": {"subjects": [{"FILE_CODE": "F1", "FILE_NAME_NEW": "现场照片", "IS_REQUIRED_TEXT": "是", "FILE_DESCRIPTION": ""}]},
        "type_info": {"description": "合成类型描述"},
        "side_sites": {"sites": [{"SITE_CODE": "S9", "SITE_NAME": "合成被投诉网点", "OPERATE_ATTR": "1"}]},
    }
    body = app.template_env.get_template("portal.html").render(app_title="离线合成测试", message="",
                                                                message_kind="info", settings=app.settings)
    with browser.new_context(viewport={"width": 1440, "height": 900}) as context:
        page = context.new_page()
        page.set_default_timeout(5000)

        def serve(route):
            parsed = urlparse(route.request.url)
            if parsed.netloc != "console.test":
                route.abort()
            elif parsed.path == "/":
                route.fulfill(content_type="text/html", body=body)
            elif parsed.path == "/monitoring/summary":
                route.fulfill(content_type="application/json", body=json.dumps(snapshot))
            elif parsed.path == "/monitoring/items":
                route.fulfill(content_type="application/json", body=json.dumps({"ok": True, "items": [], "total": 0, "has_more": False}))
            elif parsed.path == "/customer-service/lookup":
                sent = json.loads(route.request.post_data)
                lookups.append((sent["operation"], sent["payload"]))
                route.fulfill(content_type="application/json", body=json.dumps({"ok": True, **answers[sent["operation"]]}))
            elif parsed.path == "/customer-service/problems/attachments/upload":
                uploads.append(b"complaint_form" in (route.request.post_data_buffer or b""))
                route.fulfill(content_type="application/json", body=json.dumps({"ok": True, "attachment": {
                    "platform": "ronghui", "file_name": "a.jpg", "file_ext": ".jpg", "file_size_kb": 1, "file_path": "/unauth/download/a"}}))
            elif parsed.path == "/customer-service/process":
                posts.append(json.loads(route.request.post_data))
                route.fulfill(content_type="application/json", body=json.dumps({"ok": True, "verified": True}))
            elif not serve_static(route, parsed):
                route.fulfill(status=404, body="")

        context.route("**/*", serve)
        context.add_init_script("window.EventSource = undefined;")
        page.goto(f"{ORIGIN}/")
        _open_create(page, "新增投诉")
        dialog = page.locator(".complaint-dialog")
        assert page.locator("dialog[open]").count() == 0  # 在消息流顶部展开，不弹窗
        dialog.wait_for()
        page.select_option("[aria-label='业务账号']", "ronghui_daxiang_s")
        page.fill("[aria-label='运单编号']", "SYNTHETIC-5")
        page.locator("[aria-label='运单编号']").dispatch_event("change")
        page.wait_for_function("document.querySelector('[data-action-field=\"SEND_DATE\"]').value === '2026-01-01 08:00:00'")
        page.wait_for_function("document.querySelector('[aria-label=\"处理类型\"]').options.length === 3")
        page.select_option("[aria-label='处理类型']", "差错处理")
        page.wait_for_function("document.querySelector('[aria-label=\"投诉类别\"]').options.length === 2")
        page.select_option("[aria-label='投诉类别']", "延误类")
        page.wait_for_function("document.querySelector('[aria-label=\"投诉类型\"]').options.length === 2")
        page.select_option("[aria-label='投诉类型']", "延误")
        page.locator(".complaint-subject").wait_for()
        assert page.input_value("[data-action-field='DEPT_NAME']") == "合成部门"
        assert page.input_value("[data-action-field='EXCEPTION_TYPE_DATA_FROM']") == "合成类型描述"
        assert not dialog.locator("[data-action-row='GOODS_PRICE'] .action-required").is_hidden()   # 仲裁类投诉类型
        page.fill("[aria-label='联系电话']", "13800000000")
        dialog.locator(".action-save").click()
        assert dialog.locator(".action-message").inner_text() == "请把信息填写完整"
        assert not posts
        page.fill("[aria-label='EXCEPTIONSITE_SIDE_CODE']", "合成")
        dialog.locator("[data-action-row='EXCEPTIONSITE_SIDE_CODE'] .action-site-search").click()
        dialog.locator(".action-site-option").click()
        for label, value in (("LOSS_GOODS_NAME", "合成货"), ("COMPLAINANT_NAME", "合成投诉人"), ("GOODS_PRICE", "100")):
            page.fill(f"[data-action-field='{label}']", value)
        page.fill("[aria-label='问题描述']", "合成经过")
        page.set_input_files(".complaint-subject .attach-zone input", files=[{"name": "a.jpg", "mimeType": "image/jpeg", "buffer": b"x"}])
        dialog.locator(".complaint-subject .attach-item").wait_for()
        dialog.locator(".action-save").click()
        page.wait_for_function("document.querySelectorAll('.complaint-dialog').length === 0")
        sent = posts[0]
        assert (sent["kind"], sent["operation"], sent["account_id"]) == ("complaint_filed", "create", "ronghui_daxiang_s")
        assert sent["payload"]["EXCEPTIONSITE_SIDE_CODE"] == "S9" and sent["payload"]["BILL_CODE"] == "SYNTHETIC-5"
        assert sent["payload"]["file__F1"][0]["file_path"] == "/unauth/download/a" and uploads == [True]
        assert ("side_sites", {"key": "合成", "EXCEPTION_TYPE": "延误", "SITE_TYPE": "一级网点,二级网点"}) in lookups


def test_yunda_arbitration_redeclare_dialog(app, browser):
    """韵达仲裁“继续申报”：读出原申报，换类别按配置显示图片分组，非地址解析问题时先确认再提交。"""
    from shared.original_page_actions import arbitration_redeclare_spec

    item = {"id": "D-SYN", "title": "合成仲裁", "occurred_at": "2026-01-02 08:00:00", "content": "合成仲裁", "status_label": "退单,可继续申报",
            "actions": {"platform": "yunda", "account_id": "yunda_default", "item": {"external_id": "D-SYN"},
                        "specs": [arbitration_redeclare_spec({}, "退单,可继续申报")]}}
    snapshot = {"ok": True, "updated_at": "2026-01-02 10:00:00", "stale": False, "refreshing": False,
                "systems": [{"system": "yunda", "label": "韵达", "status": "ok", "categories": [
                    {"category_id": "yunda:arbitrations", "title": "仲裁 · 未结束", "count": 1, "items_supported": True}]}]}
    answers = {
        "detail": {"values": {"waybillCode": "SYNTHETIC-7", "number": "2", "declType": "T1", "declCategory": "C1", "claimAmount": "10",
                              "dutyDept": "合成网点", "dutyDeptCode": "S1", "abnormalNum": "1", "problemDescribe": "原描述", "typeDescribe": ""},
                   "files": {"marina": [{"fileId": "5", "fileName": "面单.png", "isCentreUpload": "N"}]}, "waybill_depts": ["S1"]},
        "types": {"options": [{"value": "T1", "label": "合成类型"}]},
        "categories": {"options": [{"value": "C1", "label": "原类别"}, {"value": "2019042911092400492", "label": "转退件费"}]},
        "modules": {"modules": {"isBillsUpload": "Y", "isProofPicture": "Y", "remark": "转退件说明"}},
    }
    posts = []
    body = app.template_env.get_template("portal.html").render(app_title="离线合成测试", message="",
                                                                message_kind="info", settings=app.settings)
    with browser.new_context(viewport={"width": 1440, "height": 900}) as context:
        page = context.new_page()
        page.set_default_timeout(5000)

        def serve(route):
            parsed = urlparse(route.request.url)
            if parsed.netloc != "console.test":
                route.abort()
            elif parsed.path == "/":
                route.fulfill(content_type="text/html", body=body)
            elif parsed.path == "/monitoring/summary":
                route.fulfill(content_type="application/json", body=json.dumps(snapshot))
            elif parsed.path == "/monitoring/items":
                route.fulfill(content_type="application/json", body=json.dumps({"ok": True, "items": [item], "total": 1, "has_more": False}))
            elif parsed.path == "/customer-service/lookup":
                sent = json.loads(route.request.post_data)
                route.fulfill(content_type="application/json", body=json.dumps({"ok": True, **answers[sent["operation"]]}))
            elif parsed.path == "/customer-service/process":
                sent = json.loads(route.request.post_data)
                posts.append(sent)
                if sent["payload"].get("gis_confirmed") != "1":
                    route.fulfill(status=502, content_type="application/json", body=json.dumps({
                        "ok": False, "error_code": "GIS_CONFIRM_REQUIRED", "message": "非地址解析问题，是否仍然申报？"}))
                else:
                    route.fulfill(content_type="application/json", body=json.dumps({"ok": True, "verified": True}))
            elif not serve_static(route, parsed):
                route.fulfill(status=404, body="")

        context.route("**/*", serve)
        context.add_init_script("window.EventSource = undefined;")
        page.goto(f"{ORIGIN}/")
        page.click(".action-button[data-operation='redeclare']")
        page.wait_for_function("document.querySelector('[aria-label=\"问题描述\"]')?.value === '原描述'")
        assert page.locator("[data-group='marina']").count() == 1 and page.locator("[data-group='proof']").count() == 0
        # 卡片内表单不能带弹窗的固定宽度与阴影（complaint-dialog 类名只作钩子）。
        assert page.evaluate("getComputedStyle(document.querySelector('.action-inline.complaint-dialog')).boxShadow") == "none"
        assert page.evaluate("document.querySelector('.action-inline.complaint-dialog').getBoundingClientRect().width"
                             " === document.querySelector('.monitor-inline-slot').getBoundingClientRect().width")
        page.wait_for_function("document.querySelector('[aria-label=\"仲裁类别\"]').options.length === 2")
        page.select_option("[aria-label='仲裁类别']", "2019042911092400492")
        page.locator("[data-group='proof']").wait_for()
        assert page.input_value("[aria-label='类型描述']") == "转退件说明"
        assert page.locator("[aria-label='是否地址解析问题']").is_visible()
        page.fill("[aria-label='问题描述']", "新描述")
        # 删除已有附件直接标记，原处给“撤销”，提交时才真删（用户 2026-12-02：直接做加撤销）。
        marina = page.locator("[data-group='marina'] .attach-item", has_text="面单.png")
        marina.locator(".attach-remove").click()
        assert page.locator(".bf-confirm").count() == 0
        assert "提交后删除" in marina.inner_text()
        marina.locator(".attach-undo").click()
        assert "提交后删除" not in marina.inner_text()
        assert page.evaluate("document.activeElement.textContent") == "删除"
        marina.locator(".attach-remove").click()
        # 2026-12-02：确认用后台样式的确认框，不再弹浏览器自带的。
        dialogs = []
        page.on("dialog", lambda dialog: (dialogs.append(dialog.message), dialog.accept()))
        page.locator(".complaint-dialog .action-save").click()
        asked = []
        for _ in range(2):
            live = ".bf-confirm[open]:not(.is-leaving)"
            page.wait_for_selector(live)
            asked.append(page.inner_text(f"{live} .bf-confirm__text"))
            page.click(f"{live} [data-bf-ok]")
            page.wait_for_function("!document.querySelector('.bf-confirm[open]:not(.is-leaving)') || document.querySelectorAll('.bf-confirm').length > 1")
        page.wait_for_function("document.querySelectorAll('.complaint-dialog').length === 0")
        assert asked == ["是否保存？", "非地址解析问题，是否仍然申报？"] and dialogs == []
        assert [post["payload"].get("gis_confirmed") for post in posts] == [None, "1"]
        assert posts[1]["payload"]["problemDescribe"] == "新描述" and posts[1]["payload"]["declCategory"] == "2019042911092400492"
        assert posts[1]["payload"]["remove_files"] == "old5"


def test_first_pages_only_belong_to_the_live_aggregate(app, browser):
    summaries, reads, errors = [], [], []
    body = app.template_env.get_template("portal.html").render(
        app_title="离线演练", message="", message_kind="info", settings=app.settings)

    def serve(route):
        parsed = urlparse(route.request.url)
        query = parse_qs(parsed.query)
        if parsed.netloc != "console.test":
            route.abort()
        elif parsed.path == "/":
            route.fulfill(content_type="text/html", body=body)
        elif parsed.path == "/monitoring/summary":
            summaries.append(query)
            snapshot = json.loads(json.dumps(SNAPSHOT))
            stamp = snapshot["updated_at"] = f"round-{len(summaries)}"
            pages = snapshot["first_pages"] = {}
            for system in snapshot["systems"]:
                system["updated_at"] = stamp
                for category in system["categories"]:
                    key = category["category_id"]
                    if key not in ITEMS:
                        continue
                    stale = len(summaries) == 2 and key == "ronghui:work_response"
                    pages[key] = {
                        "ok": True, "status": "ok", "system": system["system"], "category_id": key,
                        "updated_at": "round-1" if stale else stamp, "items": ITEMS[key],
                        "total": len(ITEMS[key]), "page": 1, "page_size": 20, "has_more": False,
                    }
            route.fulfill(json=snapshot)
        elif parsed.path == "/monitoring/items":
            key = query["category_id"][0]
            reads.append(key)
            row = {**ITEMS[key][0], "title": "本轮重新读取的工单"}
            route.fulfill(json={"ok": True, "items": [row], "total": 1, "has_more": False, "updated_at": "round-2"})
        elif not serve_static(route, parsed):
            route.fulfill(status=404, body="")

    with browser.new_context(viewport={"width": 1440, "height": 900}) as context:
        context.route("**/*", serve)
        context.add_init_script("window.EventSource = undefined;")
        page = context.new_page()
        page.set_default_timeout(5000)
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(f"{ORIGIN}/")
        rows = page.locator("[data-monitoring-items] .monitor-item-title")
        rows.nth(2).wait_for()
        assert rows.all_inner_texts() == ["合成问题乙", "合成工单丙", "合成问题甲"]
        assert not reads and len(summaries) == 1
        page.click("[data-monitoring-refresh]")
        page.get_by_text("本轮重新读取的工单", exact=True).wait_for()
        assert rows.all_inner_texts() == ["合成问题乙", "本轮重新读取的工单", "合成问题甲"]
        assert reads == ["ronghui:work_response"] and not errors
        assert summaries == [{"systems": ["yunda,ronghui"], "force": ["1"],
                              "prefer_cached": ["0"], "first_pages": ["1"]}] * 2
