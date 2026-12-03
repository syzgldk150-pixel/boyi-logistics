"""Query-detail printing stays on the page and only opens native preview."""

import json
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest

from console.database import MANUAL_WAYBILL_EDIT_FIELDS

from console.tests.test_manual_saved_print_flow import (
    CONSOLE_DIR,
    ORIGIN,
    PRINT_MOCK,
    SAVED_ROW,
    app as app,
    browser as browser,
)


def render_query(app, state=None):
    rows = [
        {
            **SAVED_ROW,
            "source": source,
            "waybill_no": "BY00041" if source == "manual" else "SYNTHETIC00041",
            "source_label": "博益开单" if source == "manual" else "韵达寄件",
            "created_at": "2026-01-02 10:00:00",
            "updated_at": "2026-01-02 11:00:00",
            **(state.saved_fields if state and source == "manual" else {}),
            "status": "pending",
            "status_label": "待发货",
            "status_tone": "muted",
            "opening_cost": "12.30",
            "pickup_payment_amount": "0.00",
            "print_data_url": f"/waybills/41/print-data?source={source}",
            "tracking_url": (state.saved_fields.get("tracking_url") if state and source == "manual" else None)
            or "/tracking?tracking_number=SYNTHETIC00041",
        }
        for source in ("manual", "yunda")
    ]
    return app.template_env.get_template("waybills.html").render(
        app_title="离线合成测试",
        filters={
            "q": "synthetic", "date_from": "2026-01-02", "date_to": "2026-01-02", "status": "all",
            "source": "all", "payment_method": "", "delivery_method": "",
            "sort": "open_date_desc",
        },
        rows=rows,
        summary={"total": 2, "invalid_money_count": 0, "opening_cost_total": "24.60"},
        pagination={
            "page": 1, "page_size": 50, "total": 2, "total_pages": 2,
            "offset": 0, "has_prev": False, "has_next": False,
        },
        source_options=[{"value": "all", "label": "全部来源"}, {"value": "manual", "label": "博益开单"}],
        status_options=[{"value": "all", "label": "全部状态"}], payment_options=["", "寄付", "到付"],
        delivery_options=["", "送货", "自提"], sort_options=[{"value": "open_date_desc", "label": "按开单日期倒序"}, {"value": "open_date_asc", "label": "按开单日期正序"}],
        current_url="/waybills?q=synthetic", prev_url="", next_url="/waybills?q=synthetic&page=2", db_error="", message="",
        sync_status={"messages": [], "warnings": []},
        source_refresh={"source": "all", "date_from": "2026-01-02", "date_to": "2026-01-02"},
    )


@pytest.fixture
def query_page(app, browser):
    state = SimpleNamespace(
        status=200, payload=None, data_requests=[], errors=[], saved_fields={},
        list_requests=[], edit_requests=[], history_requests=[], source_requests=[], link_requests=[],
        save_status=200, save_message="", source_complete=True,
        defer_refresh=False, source_pending=[],
    )
    with browser.new_context(viewport={"width": 1600, "height": 1100}) as context:
        context.add_init_script(PRINT_MOCK)
        page = context.new_page()
        page.set_default_timeout(5000)
        page.on("pageerror", lambda error: state.errors.append(str(error)))

        def serve(route):
            parsed = urlparse(route.request.url)
            if parsed.netloc != "console.test":
                route.abort()
            elif parsed.path == "/waybills":
                state.list_requests.append(route.request.url)
                route.fulfill(content_type="text/html", body=render_query(app, state))
            elif parsed.path == "/waybills/41/edit-data":
                state.edit_requests.append((route.request.method, parsed.path, parse_qs(parsed.query)))
                values = {f"field_{key}": str(SAVED_ROW.get(key, "")) for key in MANUAL_WAYBILL_EDIT_FIELDS if key != "weight_volume"}
                values.update({f"field_{key}": value for key, value in state.saved_fields.items()})
                values.update(field_weight_kg="10", field_volume_m3="0.1")
                route.fulfill(content_type="application/json", body=json.dumps({
                    "ok": True, "waybill_no": "BY00041", "values": values,
                    "fingerprint": "a" * 64, "editable": True, "reason": "",
                    "payment_methods": ["寄付", "到付", "月结"], "delivery_methods": ["送货", "自提"],
                }))
            elif parsed.path == "/waybills/41/manual-update":
                payload = route.request.post_data_json
                state.edit_requests.append((route.request.method, parsed.path, payload, route.request.headers.get("x-browser-request-uuid")))
                if state.save_status == 200:
                    state.saved_fields = {key.removeprefix("field_"): value for key, value in payload["fields"].items()}
                route.fulfill(status=state.save_status, content_type="application/json", body=json.dumps({
                    "ok": state.save_status == 200, "outcome": "SAVED", "message": state.save_message,
                }))
            elif parsed.path == "/waybills/41/platform-link":
                payload = route.request.post_data_json
                state.link_requests.append((payload, route.request.headers.get("x-browser-request-uuid")))
                state.saved_fields.update(
                    linked_platform=payload["platform"], linked_waybill_no=payload["waybill_no"],
                    linked_text=f"韵达 {payload['waybill_no']}",
                    tracking_url=f"/tracking?tracking_number={payload['waybill_no']}&provider={payload['platform']}",
                )
                route.fulfill(content_type="application/json", body=json.dumps({
                    "ok": True, "outcome": "SAVED", "changes": [], "message": "已绑定合成平台运单。",
                }))
            elif parsed.path == "/waybills/41/edit-history":
                state.history_requests.append(parse_qs(parsed.query))
                route.fulfill(content_type="application/json", body=json.dumps({"ok": True, "edits": [{
                    "actor": "合成操作人", "created_at": "2026-01-02 12:00", "changes": [{
                        "field": "remark", "label": "备注", "before": "原备注", "after": "<img src=x onerror=alert(1)>合成新备注",
                    }],
                }]}))
            elif parsed.path == "/waybills/source-refresh":
                state.source_requests.append(route.request.post_data_json)
                result = json.dumps({"ok": True, "data": {
                    "refreshed": True, "complete": state.source_complete, "messages": [],
                    "warnings": [] if state.source_complete else ["原平台数据未完整更新，当前为服务器快照。"],
                    "refreshed_at": "12:30", "date_from": "2026-01-02", "date_to": "2026-01-02", "reused": len(state.source_requests) > 1,
                }})
                if state.defer_refresh:
                    state.source_pending.append((route, result))
                else:
                    route.fulfill(content_type="application/json", body=result)
            elif parsed.path == "/waybills/41/print-data":
                state.data_requests.append((route.request.method, parsed.path, parse_qs(parsed.query)))
                source = parse_qs(parsed.query).get("source", [""])[0]
                payload = state.payload if state.payload is not None else {
                    "ok": True,
                    "waybill": {
                        **SAVED_ROW,
                        **(state.saved_fields if source == "manual" else {}),
                        "source": source,
                        "waybill_no": "BY00041" if source == "manual" else "SYNTHETIC00041",
                        "receipt_required": True,
                    },
                }
                route.fulfill(status=state.status, content_type="application/json", body=json.dumps(payload))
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

        context.route("**/*", serve)
        page.goto(ORIGIN + "/waybills?q=synthetic")
        page.evaluate("""localStorage.setItem('shipnow.manual.printerSettings', JSON.stringify({
            printer_name: 'Synthetic Label Printer', print_copies: '2'
        }))""")
        state.page = page
        yield state


def open_detail(page, source="manual"):
    page.locator(f'[data-waybill-select="{source}:41"]').first.click()
    detail = page.locator("[data-waybill-detail-dialog]")
    detail.wait_for(state="visible")
    return detail


@pytest.mark.parametrize("source", ("manual", "yunda"))
def test_query_print_fetches_exact_source_and_opens_preview_without_navigation(query_page, source):
    page = query_page.page
    original_url = page.url
    detail = open_detail(page, source)
    detail.locator("[data-waybill-print]").click()
    page.wait_for_function("window.__printEvents.length === 1")

    assert query_page.data_requests == [("GET", "/waybills/41/print-data", {"source": [source]})]
    assert page.evaluate("window.__printEvents") == ["preview"]
    assert page.evaluate("window.__printerIndexes") == [0]
    assert page.evaluate("window.__copies") == [2]
    assert page.evaluate("JSON.parse(localStorage.getItem('shipnow.manual.printerSettings')).printer_name") == "Synthetic Label Printer"
    assert page.evaluate("window.__printPayloads[0].waybill_no") == (
        "BY00041" if source == "manual" else "SYNTHETIC00041"
    )
    assert page.url == original_url
    assert len(page.context.pages) == 1
    assert detail.is_visible()
    assert not query_page.errors


@pytest.mark.parametrize("failure", ("data-error", "missing-data", "clodop"))
def test_query_preview_failure_stays_in_details_and_can_retry(query_page, failure):
    page = query_page.page
    original_url = page.url
    if failure == "data-error":
        query_page.status = 503
        query_page.payload = {"ok": False, "error": "合成打印数据读取失败"}
    elif failure == "missing-data":
        query_page.payload = {"ok": True}
    else:
        page.evaluate("window.__failPrint = true")
    detail = open_detail(page)
    button = detail.locator("[data-waybill-print]")
    button.click()
    page.wait_for_function("""() => {
        const button = document.querySelector('[data-waybill-detail-dialog] [data-waybill-print]');
        const status = document.querySelector('[data-waybill-detail-dialog] [data-waybill-print-status]');
        return button && !button.disabled && status && status.textContent.trim();
    }""")
    assert page.evaluate("window.__printEvents") == []
    assert detail.is_visible()
    assert page.url == original_url

    query_page.status = 200
    query_page.payload = None
    page.evaluate("window.__failPrint = false")
    button.click()
    page.wait_for_function("window.__printEvents.length === 1")
    assert page.evaluate("window.__printEvents") == ["preview"]
    assert len(query_page.data_requests) == 2
    assert page.url == original_url
    assert len(page.context.pages) == 1
    assert not query_page.errors


def test_edit_save_rereads_list_reopens_details_and_prints_current_data(query_page):
    page = query_page.page
    detail = open_detail(page)
    assert query_page.history_requests == []
    detail.locator("[data-waybill-edit]").click()
    form = detail.locator("[data-waybill-edit-form]")
    form.wait_for(state="visible")
    assert form.locator('[name="field_weight_kg"]').input_value() == "10"
    assert form.locator('[name="field_volume_m3"]').input_value() == "0.1"
    assert not form.locator('[name="field_waybill_no"]').count()
    form.locator('[name="field_receiver_name"]').fill("修改后的合成收件人")
    form.get_by_role("button", name="保存修改", exact=True).click()
    page.wait_for_function("document.querySelector('[data-waybill-detail-dialog] [data-waybill-detail-message]')?.textContent.includes('已修改')")
    detail = page.locator("[data-waybill-detail-dialog]")
    assert detail.is_visible()
    assert "修改后的合成收件人" in detail.inner_text()
    assert len(query_page.list_requests) == 2
    saved = query_page.edit_requests[-1]
    assert saved[2]["request_id"] == saved[3]
    assert saved[2]["fingerprint"] == "a" * 64
    assert saved[2]["fields"]["field_receipt_required"] == "1"
    assert all(key.startswith("field_") for key in saved[2]["fields"])
    assert query_page.source_requests == []
    detail.locator("[data-waybill-print]").click()
    page.wait_for_function("window.__printEvents.length === 1")
    assert query_page.data_requests[-1][2] == {"source": ["manual"]}
    assert page.evaluate("window.__printPayloads[0].receiver_name") == "修改后的合成收件人"
    assert not query_page.errors


def test_edit_failure_keeps_values_and_retries_the_same_request(query_page):
    page = query_page.page
    detail = open_detail(page)
    detail.locator("[data-waybill-edit]").click()
    form = detail.locator("[data-waybill-edit-form]")
    form.locator('[name="field_remark"]').fill("保留的合成备注")
    query_page.save_status = 503
    query_page.save_message = "合成临时保存失败，请重试。"
    form.get_by_role("button", name="保存修改", exact=True).click()
    page.wait_for_function("document.querySelector('[data-waybill-detail-dialog] [data-waybill-detail-message]')?.textContent.includes('合成临时保存失败')")
    first = query_page.edit_requests[-1][2]
    assert form.locator('[name="field_remark"]').input_value() == "保留的合成备注"
    query_page.save_status = 200
    form.get_by_role("button", name="保存修改", exact=True).click()
    page.wait_for_function("document.querySelector('[data-waybill-detail-dialog] [data-waybill-detail-message]')?.textContent.includes('已修改')")
    assert query_page.edit_requests[-1][2] == first
    assert not query_page.errors


def test_edit_freight_is_optional_like_entry_and_select_text_fits(query_page):
    page = query_page.page
    detail = open_detail(page)
    detail.locator("[data-waybill-edit]").click()
    form = detail.locator("[data-waybill-edit-form]")
    form.wait_for(state="visible")
    freight = form.locator('[name="field_freight_fee"]')
    assert freight.evaluate("node => node.required") is False
    assert form.locator('label[for="edit_field_freight_fee"]').inner_text() == "运费"
    assert form.locator('[name="field_payment_method"]').evaluate("node => node.required")
    for name in ("field_delivery_method", "field_payment_method"):
        room = form.locator(f'[name="{name}"]').evaluate(
            "node => { const s = getComputedStyle(node);"
            " return node.clientHeight - parseFloat(s.paddingTop) - parseFloat(s.paddingBottom)"
            " - parseFloat(s.fontSize) * 1.2; }"
        )
        assert room >= 0, name
    freight.fill("")
    form.get_by_role("button", name="保存修改", exact=True).click()
    page.wait_for_function("document.querySelector('[data-waybill-detail-dialog] [data-waybill-detail-message]')?.textContent.includes('已修改')")
    assert query_page.edit_requests[-1][2]["fields"]["field_freight_fee"] == ""
    assert not query_page.errors


def test_history_loads_once_on_demand_and_escapes_saved_changes(query_page):
    page = query_page.page
    detail = open_detail(page)
    assert query_page.history_requests == []
    detail.locator("[data-waybill-history] summary").click()
    page.wait_for_function("document.querySelector('[data-waybill-history-body]')?.textContent.includes('合成新备注')")
    assert query_page.history_requests == [{"source": ["manual"]}]
    assert detail.locator("[data-waybill-history-body] img").count() == 0
    detail.locator("[data-waybill-history] summary").click()
    detail.locator("[data-waybill-history] summary").click()
    assert len(query_page.history_requests) == 1
    detail.locator("[data-waybill-detail-close]").click()
    platform = open_detail(page, "yunda")
    assert platform.locator("[data-waybill-edit]").count() == 0
    assert platform.locator("[data-waybill-history]").count() == 0
    assert "付款状态" not in platform.inner_text()
    assert "内部备注" not in platform.inner_text()
    assert "费用合计" not in platform.inner_text()
    assert not query_page.errors


def test_query_asks_platforms_first_and_list_navigation_does_not(query_page):
    page = query_page.page
    page.locator('[data-waybill-filter-form] [name="q"]').fill("")  # platforms are queried only without a keyword
    assert query_page.source_requests == []
    page.locator("[data-waybill-query]").click()
    page.wait_for_function("document.querySelector('[data-waybill-refresh-status]')?.textContent.includes('已按原平台查询')")
    assert query_page.source_requests == [{"source": "all", "date_from": "2026-01-02", "date_to": "2026-01-02"}]
    assert len(query_page.list_requests) == 2
    page.locator("[data-waybill-sort]").select_option("open_date_asc")
    page.wait_for_function("location.search.includes('sort=open_date_asc')")
    page.locator("[data-waybill-page-size]").select_option("20")
    page.wait_for_function("location.search.includes('page_size=20')")
    page.get_by_role("link", name="下一页", exact=True).click()
    page.wait_for_function("location.search.includes('page=2')")
    assert len(query_page.source_requests) == 1
    page.locator('[data-waybill-filter-form] [name="q"]').fill("")
    page.locator("[data-waybill-query]").click()
    page.wait_for_function("document.querySelector('[data-waybill-refresh-status]')?.textContent.includes('已按原平台查询')")
    assert len(query_page.source_requests) == 2
    assert not query_page.errors


def test_incomplete_platform_answer_shows_reason_and_no_stored_rows(query_page):
    query_page.source_complete = False
    page = query_page.page
    page.locator('[data-waybill-filter-form] [name="q"]').fill("")  # platforms are queried only without a keyword
    page.locator("[data-waybill-query]").click()
    page.wait_for_function("document.querySelector('[data-waybill-refresh-status]')?.classList.contains('notice--warning')")
    assert "原平台数据未完整更新" in page.locator("[data-waybill-refresh-status]").inner_text()
    assert "本次没有拿到原平台数据" in page.locator(".waybill-table-shell").inner_text()
    assert page.locator("[data-waybill-row]").count() == 0
    assert len(query_page.list_requests) == 1
    assert not query_page.errors


def test_rows_are_hidden_until_the_platforms_answer(query_page):
    query_page.defer_refresh = True
    page = query_page.page
    page.locator('[data-waybill-filter-form] [name="q"]').fill("")  # platforms are queried only without a keyword
    page.locator("[data-waybill-query]").click()
    page.wait_for_function("document.querySelector('.waybill-table-shell')?.textContent.includes('正在查询原平台最新数据')")
    assert page.locator("[data-waybill-row]").count() == 0
    route, result = query_page.source_pending.pop()
    route.fulfill(content_type="application/json", body=result)
    page.wait_for_function("document.querySelector('[data-waybill-refresh-status]')?.textContent.includes('已按原平台查询')")
    assert page.locator("[data-waybill-row]").count() > 0
    assert len(query_page.list_requests) == 2
    assert not query_page.errors


def test_keyword_query_searches_every_date_without_platforms(query_page):
    page = query_page.page
    # 11-23 起选了日期时关键词只在所选日期里查；先清空日期，才是“按关键词搜全部日期”。
    page.click("[data-date-trigger]")
    page.click("[data-date-clear]")
    page.click("[data-date-done]")
    page.locator('[data-waybill-filter-form] [name="q"]').fill("synthetic")
    page.locator("[data-waybill-query]").click()
    page.wait_for_function("document.querySelector('[data-waybill-refresh-status]')?.textContent.includes('全部日期')")
    # 关键词不带日期：先读全部日期的已存记录，再只把未签收的融辉/韵达单按各自开单日期向所选来源核对（c44ec49d）。
    assert query_page.source_requests == [{"source": "all", "date_from": "2026-01-02", "date_to": "2026-01-02"}]
    assert "date_from" not in page.evaluate("location.search")
    assert "q=synthetic" in page.evaluate("location.search")
    assert page.locator("[data-waybill-row]").count() > 0
    assert not query_page.errors


@pytest.mark.parametrize("width,height", [(1600, 1100), (1024, 900), (375, 812), (320, 740), (667, 375)])
def test_query_and_edit_are_usable_without_page_overflow(query_page, width, height):
    page = query_page.page
    page.set_viewport_size({"width": width, "height": height})
    page.evaluate("document.fonts.ready")
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    output = CONSOLE_DIR.parent / ".task_tmp" / "codex-waybill-ui-20261013"
    output.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(output / f"query-{width}.png"), full_page=True)
    detail = open_detail(page)
    assert detail.evaluate("node => node.scrollWidth <= node.clientWidth")
    page.screenshot(path=str(output / f"detail-{width}.png"))
    detail.locator("[data-waybill-edit]").click()
    form = detail.locator("[data-waybill-edit-form]")
    form.wait_for(state="visible")
    assert form.evaluate("node => node.scrollWidth <= node.clientWidth")
    assert detail.evaluate("node => node.scrollWidth <= node.clientWidth")
    assert form.get_by_role("button", name="保存修改", exact=True).is_visible()
    page.screenshot(path=str(output / f"edit-{width}.png"))
    assert not query_page.errors


def test_link_platform_waybill_from_details_updates_tracking(query_page):
    page = query_page.page
    detail = open_detail(page)
    assert "未绑定" in detail.locator("[data-waybill-link]").inner_text()
    detail.locator("[data-waybill-link-toggle]").click()
    form = detail.locator("[data-waybill-link-form]")
    form.locator('[name="platform"]').select_option("yunda")
    form.locator('[name="waybill_no"]').fill("4321098765")
    form.locator('button[type="submit"]').click()
    page.wait_for_function("document.querySelector('[data-waybill-detail-dialog] [data-waybill-detail-message]')?.textContent.includes('已绑定合成平台运单')")

    (payload, header), = query_page.link_requests
    assert payload == {"request_id": header, "platform": "yunda", "waybill_no": "4321098765",
                       "expected_platform": "", "expected_waybill_no": ""}
    detail = page.locator("[data-waybill-detail-dialog]")
    assert "韵达 4321098765" in detail.locator("[data-waybill-link]").inner_text()
    assert detail.locator("a", has_text="轨迹跟踪").get_attribute("href") == "/tracking?tracking_number=4321098765&provider=yunda"
    assert not query_page.errors


def test_save_after_auto_query_rereads_the_queried_range_not_an_undated_list(query_page, app):
    """A tab opened without dates runs today's live query; saving must reload that same list."""
    page = query_page.page
    lists = []

    def serve_list(route):
        ajax = route.request.headers.get("x-requested-with") == "WaybillAjaxSearch"
        lists.append((ajax, urlparse(route.request.url).query))
        html = render_query(app, query_page)
        if not ajax:
            html = html.replace("data-waybill-ajax-panel", "data-waybill-ajax-panel data-waybill-live-pending", 1)
        elif "date_from" not in route.request.url and "q=" not in route.request.url:
            html = html.replace('data-waybill-select="', 'data-undated-row="')
        route.fulfill(content_type="text/html", body=html)

    page.context.route(lambda url: urlparse(url).path == "/waybills", serve_list)
    page.goto(ORIGIN + "/waybills")
    page.wait_for_function("location.search.includes('date_from=2026-01-02')")
    assert query_page.source_requests[-1] == {"source": "all", "date_from": "", "date_to": ""}
    detail = open_detail(page)
    detail.locator("[data-waybill-edit]").click()
    form = detail.locator("[data-waybill-edit-form]")
    form.wait_for(state="visible")
    form.locator('[name="field_receiver_name"]').fill("修改后的合成收件人")
    form.get_by_role("button", name="保存修改", exact=True).click()
    page.wait_for_function("document.querySelector('[data-waybill-detail-dialog] [data-waybill-detail-message]')?.textContent.includes('已修改')")
    assert lists[-1] == (True, "date_from=2026-01-02&date_to=2026-01-02")
    assert page.locator('[data-waybill-select="yunda:41"]').count() >= 1
    assert page.locator('[data-undated-row]').count() == 0
    assert len(query_page.source_requests) == 1
    assert not query_page.errors


def test_tracking_link_in_details_leaves_no_modal_blocking_the_new_tab(query_page, app):
    """The detail dialog is modal; switching tabs must close it or the whole page stays inert."""
    page = query_page.page
    page.context.route(lambda url: urlparse(url).path == "/tracking",
                       lambda route: route.fulfill(content_type="text/html", body=render_query(app, query_page)))
    detail = open_detail(page)
    detail.locator("a", has_text="轨迹跟踪").click()
    page.wait_for_function("location.pathname === '/tracking'")
    page.wait_for_function("document.querySelectorAll('dialog:modal').length === 0")
    assert not page.evaluate("document.body.classList.contains('has-modal')")
    assert not query_page.errors


def test_void_and_unlink_ask_in_console_dialog(query_page):
    """2026-12-03：作废运单、解除平台绑定改用后台样式确认框（不再用浏览器 confirm）；取消不提交，确定才提交。"""
    page = query_page.page
    native = []
    page.on("dialog", lambda dialog: (native.append(dialog.message), dialog.dismiss()))
    detail = open_detail(page)
    detail.locator("[data-waybill-link-toggle]").click()
    form = detail.locator("[data-waybill-link-form]")
    form.locator('[name="platform"]').select_option("yunda")
    form.locator('[name="waybill_no"]').fill("4321098765")
    form.locator('button[type="submit"]').click()
    page.wait_for_function("document.querySelector('[data-waybill-detail-dialog] [data-waybill-link-clear]')")

    page.locator("[data-waybill-detail-dialog] [data-waybill-link-toggle]").click()
    clear = page.locator("[data-waybill-detail-dialog] [data-waybill-link-clear]")
    clear.click()
    ask = page.locator(".bf-confirm[open]")
    assert "解除平台运单绑定" in ask.inner_text()
    ask.locator("[data-bf-cancel]").click()
    page.wait_for_function("!document.querySelector('.bf-confirm')")
    page.wait_for_timeout(200)
    assert len(query_page.link_requests) == 1
    clear.click()
    page.locator(".bf-confirm[open] [data-bf-ok]").click()
    for _ in range(50):
        if len(query_page.link_requests) == 2:
            break
        page.wait_for_timeout(100)
    assert len(query_page.link_requests) == 2

    posts = []
    page.route("**/waybills/41/status", lambda route: (posts.append(route.request.post_data),
                                                      route.fulfill(content_type="text/html", body="<p>ok</p>")))
    void = page.locator("[data-waybill-detail-dialog] [data-waybill-cancel-form] button[type='submit']")
    void.click()
    ask = page.locator(".bf-confirm[open]")
    assert "确认作废这张运单" in ask.inner_text()
    ask.locator("[data-bf-cancel]").click()
    page.wait_for_timeout(200)
    assert posts == []
    void.click()
    page.locator(".bf-confirm[open] [data-bf-ok]").click()
    page.wait_for_function("document.body.innerText.trim() === 'ok'")
    assert len(posts) == 1 and "status=cancelled" in posts[0]
    assert native == [] and not query_page.errors
