"""财务“派件账单”页面在 Chromium 里对合成的 Agent 回复（数据虚构）：汇总、勾选确认、增值费与其他收入、
自提不算派送费、隐藏融辉金额、设置、派送费规则。"""
import json
import os
from decimal import Decimal
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

from console.tests import test_handbook_console as handbook_console
from shared.finance.delivery_bills import (
    build_bill,
    delivery_fee,
    describe_rule,
    parse_rule_form,
    segment_examples,
    settlement_entries,
)
from shared.finance.errors import FinanceValidationError

CONSOLE_DIR = Path(__file__).resolve().parents[1]
ORIGIN = "https://console.test"
SHOTS = os.environ.get("HANDBOOK_SCREENSHOT_DIR")
SETTINGS = {"include_types": [], "exclude_types": [], "value_added_types": ["付上楼费收入", "付卸货费"],
            "no_fee_methods": ["自提"]}


def _bill(items=None, codes=None, drivers=None, *, preview_driver_id=None, driver_rules=(), current_method="自提"):
    content = parse_rule_form({"effective_from": "2026-11-01", "rounding": "exact", "segments": [
        {"from": "0", "first_weight": "30", "first_price": "10", "extra_price": "0.5"}]})["content"]
    rows = [
        {"BILL_CODE": "R001", "BALANCE_TYPE": "付派送费", "BALANCE_CUR_MONEY": "40.5", "BALANCE_DATE": "2026-11-05",
         "SETTLEMENT_WEIGHT": "45.5", "PIECE_NUMBER": "2", "BL_DEL": "否"},
        {"BILL_CODE": "R001", "BALANCE_TYPE": "派到付款", "BALANCE_CUR_MONEY": "-300", "BALANCE_DATE": "2026-11-05",
         "SETTLEMENT_WEIGHT": "45.5", "PIECE_NUMBER": "2", "BL_DEL": "否"},
        {"BILL_CODE": "R001", "BALANCE_TYPE": "付上楼费收入", "BALANCE_CUR_MONEY": "12", "BALANCE_DATE": "2026-11-06",
         "SETTLEMENT_WEIGHT": "45.5", "PIECE_NUMBER": "2", "BL_DEL": "否", "REMARK": "【自动扣款】上楼费"},
        {"BILL_CODE": "R001", "BALANCE_TYPE": "付代收货款手续费", "BALANCE_CUR_MONEY": "2", "BALANCE_DATE": "2026-11-06",
         "SETTLEMENT_WEIGHT": "45.5", "PIECE_NUMBER": "2", "BL_DEL": "否"},
        {"BILL_CODE": "R002", "BALANCE_TYPE": "付派送费", "BALANCE_CUR_MONEY": "1234.5", "BALANCE_DATE": "2026-11-05",
         "SETTLEMENT_WEIGHT": "20", "PIECE_NUMBER": "1", "BL_DEL": "否"},
        {"BILL_CODE": "R009", "BALANCE_TYPE": "付派送费", "BALANCE_CUR_MONEY": "25", "BALANCE_DATE": "2026-11-06",
         "SETTLEMENT_WEIGHT": "20", "PIECE_NUMBER": "1", "BL_DEL": "否"},
    ]
    arrivals = [{"tracking_number": "R001", "arrival_date": "2026-11-04", "goods_name": "家具", "delivery_method": "派送"},
                {"tracking_number": "R002", "arrival_date": "2026-11-04", "goods_name": "百货", "delivery_method": "自提"},
                {"tracking_number": "R003", "arrival_date": "2026-11-05", "goods_name": "床垫", "delivery_method": "派送"}]
    if codes and "SYN009" in codes:
        rows.extend([{**rows[-1], "BILL_CODE": "SYN009"},
                     {**rows[2], "BILL_CODE": "SYN009", "BALANCE_DATE": "2026-12-09"}])
    bill = build_bill(arrivals=arrivals,
                      delivery_methods={"SYN009": {"delivery_method": "派送"}, "R002": {"delivery_method": current_method}},
                      settlements=settlement_entries(rows), known_arrivals=["R001", "R002", "R003"],
                      missing_dates=["2026-11-20"], settings=SETTINGS,
                      rules=[{"id": 5, "effective_from": "2026-11-01", "status": "active", "content": content},
                             *driver_rules],
                      items=items or {}, codes=codes, drivers=drivers, preview_driver_id=preview_driver_id)
    return {**bill, "preview_driver_id": preview_driver_id, "snapshot_id": "snap-1", "station": "邵阳大祥S站", "start": "2026-11-01", "end": "2026-11-24",
            "settlement_read": True, "by_codes": bool(codes), "fetched_at": "2026-11-24 12:00:00",
            "settings": dict(SETTINGS)}


# 规则与试算的回复用真实的 shared 规则函数生成（数字虚构），页面上的“算出来”与 Agent 同一算法。
RULE_SEGMENTS = [{"from": "0", "first_weight": "1", "first_price": "5", "extra_price": "1"},
                 {"from": "50", "first_weight": "50", "first_price": "30", "extra_price": "0.5"}]


def _saved_rule():
    parsed = parse_rule_form({"effective_from": "2026-11-01", "segments": RULE_SEGMENTS, "rounding": "exact"})
    rule = {"id": 5, "effective_from": "2026-11-01", "status": "active", "segments": RULE_SEGMENTS, "rounding": "exact",
            "content": parsed["content"], "confirmed_count": 0, "created_by": "超管",
            "created_at": "2026-11-24 10:00:00", "revision": 1, "note": None}
    rule["description"], rule["examples"] = describe_rule(rule), segment_examples(rule)
    del rule["content"]
    return rule


# 司机与司机结算单（2026-12-01）的只读回复（数据虚构）。
DRIVER = {"id": 3, "name": "张师傅", "status": "active", "revision": 1, "unsettled_confirmed": 1,
          "unsettled_payable": "29.7500", "unconfirmed": 1, "own_rule_count": 0}
CANDIDATES = {"driver": {"id": 3, "name": "张师傅", "status": "active"},
              "confirmed": [{"tracking_number": "R001", "arrival_date": "2026-11-04", "pieces": 2, "settlement_weight": "45.5000",
                             "delivery_fee": "17.7500", "value_added_total": "12.0000", "payable_total": "29.7500",
                             "to_pay_amount": "300.0000", "extra_fee": "0.0000",
                             "confirmed_by": "会计", "confirmed_at": "2026-11-25 10:00:00", "assigned_by": "会计",
                             "assigned_at": "2026-11-25 09:00:00", "revision": 3}],
              "pending": [{"tracking_number": "R002", "arrival_date": "2026-11-04", "assigned_by": "会计",
                           "assigned_at": "2026-11-25 09:00:00"}],
              "totals": {"count": 1, "delivery": "17.7500", "value_added": "12.0000", "payable": "29.7500",
                         "to_pay": "300.0000"}}
SETTLEMENT = {"id": 11, "driver_id": 3, "driver_name": "张师傅", "status": "settled", "item_count": 1,
              "delivery_total": "17.7500", "value_added_total": "12.0000", "payable_total": "29.7500",
              "arrival_from": "2026-11-04", "arrival_to": "2026-11-04", "note": None, "created_by": "会计",
              "created_at": "2026-12-01 10:00:00", "paid_by": None, "paid_at": None, "voided_by": None, "voided_at": None,
              "revision": 1}
DRIVER_GETS = {
    "/finance/delivery-bills/drivers": lambda _parsed: {"drivers": [DRIVER]},
    "/finance/delivery-bills/driver-settlements/candidates": lambda _parsed: CANDIDATES,
    "/finance/delivery-bills/driver-settlements": lambda _parsed: {"settlements": [SETTLEMENT]},
    "/finance/delivery-bills/driver-settlements/11": lambda _parsed: {**SETTLEMENT, "lines": [
        {key: CANDIDATES["confirmed"][0][key] for key in ("tracking_number", "arrival_date", "pieces", "settlement_weight",
                                                          "delivery_fee", "value_added_total", "payable_total",
                                                          "confirmed_by", "confirmed_at")}]},
}


# 派送费规则勾选算给司机的增值费（2026-12-04）：业务手册已生效的费用（虚构）与见过的融辉结算类型。
VA_INFO = {"handbook_fees": [{"fee_kind": "k-up", "fee_name": "上楼费"}, {"fee_kind": "k-unload", "fee_name": "卸货费"},
                             {"fee_kind": "k-wait", "fee_name": "等候费"}],
           "ronghui_types": ["付上楼费收入", "付卸货费", "付代收货款手续费"],
           "settings_value_added_types": ["付上楼费收入", "付卸货费"], "handbook_fees_error": ""}


# 2026-12-06：规则弹窗的结算类型下拉从原站读（虚构数据）：近三个月结过钱的在前、带合计。
RONGHUI_TYPES = {"options": [{"type": "付上楼费收入", "recent_amount": "1917.02"}, {"type": "付其他费用", "recent_amount": "10"},
                             {"type": "付木架服务费", "recent_amount": None}],
                 "recent_start": "2026-09-05", "recent_end": "2026-12-06", "fetched_at": "2026-12-06 10:00:00"}


def _trial(body):
    parsed = parse_rule_form({"effective_from": "2026-11-26", **body["rule"]})
    result = {"examples": segment_examples(parsed)}
    if body.get("settlement_weight"):
        amount, steps = delivery_fee(parsed, Decimal(body["settlement_weight"]))
        result.update(amount=format(amount, "f"), steps=steps)
    return result


@pytest.fixture(scope="module")
def browser():
    playwright_api = pytest.importorskip("playwright.sync_api")
    with playwright_api.sync_playwright() as runtime:
        if not Path(runtime.chromium.executable_path).is_file():
            pytest.skip("Chromium is required for bill page regressions")
        with runtime.chromium.launch() as instance:
            yield instance


def _render(role="super_admin"):
    from console import app_support
    app, _ = handbook_console._ConsoleCase()._app(lambda *a: None)
    token = app_support._CURRENT_ADMIN_USER.set({"id": 1, "role": role, "is_legacy_basic_auth": False,
                                                 "access_permissions": ["finance:view", "finance:operate"]})
    try:
        app._render_delivery_bills(handbook_console._handler({}))
    finally:
        app_support._CURRENT_ADMIN_USER.reset(token)
    return app.sent_html


def _open(browser, posts):
    html = _render()
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    # The synthetic bill covers Nov 1–24. Its date filter must match even when tests run in another month.
    page.clock.set_fixed_time("2026-11-24T06:00:00Z")
    page.set_default_timeout(5000)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("dialog", lambda dialog: dialog.accept())
    # 2026-12-02 起页面用后台样式确认框（BoyiFeedback.confirm）代替浏览器 confirm()，测试里同样自动点“确定”。
    page.add_init_script("""new MutationObserver(() => {
      const ok = document.querySelector('.bf-confirm[open]:not(.is-leaving):not([data-auto]) [data-bf-ok]');
      if (ok && !ok.closest('dialog').querySelector('input')) { ok.closest('dialog').dataset.auto = '1'; ok.click(); }
    }).observe(document, { childList: true, subtree: true, attributes: true, attributeFilter: ['open'] });""")

    def serve(route):
        parsed = urlparse(route.request.url)
        if parsed.netloc != "console.test":
            return route.abort()
        if parsed.path == "/modules/finance/delivery-bills":
            return route.fulfill(content_type="text/html", body=html)
        if parsed.path.startswith("/static/"):
            file = CONSOLE_DIR / parsed.path.lstrip("/")
            return route.fulfill(path=str(file)) if file.is_file() else route.fulfill(status=404, body="")
        if parsed.path == "/finance/delivery-bills":
            return route.fulfill(content_type="application/json", body=json.dumps({"ok": True, "data": _bill()}, ensure_ascii=False))
        if parsed.path == "/finance/delivery-bills/rules":
            rules = [_saved_rule()]
            if route.request.method == "GET":
                return route.fulfill(content_type="application/json", body=json.dumps({"ok": True, "data": {"rules": rules, **VA_INFO}}, ensure_ascii=False))
        if parsed.path == "/finance/delivery-bills/ronghui-types" and route.request.method == "GET":
            return route.fulfill(content_type="application/json", body=json.dumps({"ok": True, "data": RONGHUI_TYPES}, ensure_ascii=False))
        if route.request.method == "GET" and parsed.path in DRIVER_GETS:
            data = DRIVER_GETS[parsed.path](parsed)
            return route.fulfill(content_type="application/json", body=json.dumps({"ok": True, "data": data}, ensure_ascii=False))
        if parsed.path == "/finance/delivery-bills/settings" and route.request.method == "GET":
            data = {**SETTINGS, "revision": 4}
            return route.fulfill(content_type="application/json", body=json.dumps({"ok": True, "data": data}, ensure_ascii=False))
        if parsed.path.startswith("/finance/delivery-bills/"):
            action = parsed.path.removeprefix("/finance/delivery-bills/")
            body = json.loads(route.request.post_data or "{}")
            posts.append((action, body, route.request.headers.get("x-browser-request-uuid")))
            if action == "rules/trial":
                try:
                    data = _trial(body)
                except FinanceValidationError as exc:
                    return route.fulfill(status=400, content_type="application/json",
                                         body=json.dumps({"ok": False, "message": str(exc)}, ensure_ascii=False))
                return route.fulfill(content_type="application/json",
                                     body=json.dumps({"ok": True, "data": data}, ensure_ascii=False))
            reply = {"settings": {"revision": 5}, "query": _bill(codes=body.get("codes")),
                     "confirm": {"results": [{"tracking_number": "R001", "ok": True}, {"tracking_number": "R002", "ok": True}],
                                 "succeeded": 2, "failed": 0, "bill": _bill()},
                     "rules": {"rule_id": 6, **{"rules": [_saved_rule()]}},
                     "rules/5/effective-date/preview": {"previous": "2026-11-01", "effective_from": body.get("effective_from"),
                                                        "affected": 4, "confirmed": 3, "preview_hash": "abc"},
                     "rules/5/effective-date": {"id": 5, "revision": 2},
                     "driver-edits": {"updated": 1, "changes": [{"tracking_number": "R001", "payable_total": "33.5000"}]},
                     "rules/reprice/preview": {
                         "driver_id": body.get("driver_id"), "driver_name": "张师傅", "preview_hash": "v1",
                         "total": 3, "updated": 1, "unchanged": 1, "before": "60", "after": "63", "delta": "3",
                         "fee_before": "50", "fee_after": "53", "settlements": [{"id": 8, "before": "25", "after": "28"}],
                         "changes": [{"tracking_number": "R001", "driver_name": "张师傅", "group": "结算单 #8",
                                      "arrival_date": "2026-11-04", "rule": "默认 2026-11-01", "before": "15", "after": "18"}],
                         "excluded": [{"tracking_number": "R003", "reason": "保留手填派费"}]},
                     "rules/reprice": {"updated": 1, "preview_hash": "v1"},
                     "rules/5/value-added": {"id": 5, "revision": 2, "rules": [_saved_rule()], **VA_INFO},
                     "drivers": {"id": 3, "name": body.get("name"), "status": "active", "revision": 1, "drivers": [DRIVER]},
                     "assign": {"results": [{"tracking_number": "R001", "ok": True}, {"tracking_number": "R002", "ok": True}],
                                "succeeded": 2, "failed": 0, "driver_id": 3,
                                "bill": _bill(items={"R001": {"status": "open", "revision": 1, "driver_id": 3},
                                                     "R002": {"status": "open", "revision": 1, "driver_id": 3}},
                                              drivers={3: "张师傅"})},
                     "refresh": {"results": [
                         {"tracking_number": "R001", "outcome": "refreshed",
                          "before": {"delivery_fee": "17.7500", "value_added_total": "12.0000", "payable_total": "29.7500"},
                          "after": {"delivery_fee": "17.7500", "value_added_total": "24.0000", "payable_total": "41.7500"}}],
                         "refreshed": 1, "unchanged": 0, "skipped": 0, "failed": 0, "bill": _bill()},
                     "driver-settlements": {"id": 11, "driver_id": 3, "driver_name": "张师傅", "item_count": 1,
                                            "payable_total": "29.7500"},
                     "extra-fee": {"tracking_number": body.get("tracking_number"), "revision": 1,
                                   "bill": _bill(items={"R001": {"status": "open", "revision": 1, "extra_fee": body.get("amount"),
                                                                 "extra_fee_reason": body.get("reason")}})}}.get(action)
            if reply is None:
                return route.fulfill(status=404, body="")
            return route.fulfill(content_type="application/json", body=json.dumps({"ok": True, "data": reply}, ensure_ascii=False))
        return route.fulfill(status=404, body="")

    page.route("**/*", serve)
    page.goto(f"{ORIGIN}/modules/finance/delivery-bills")
    return context, page, errors


def test_mismatched_query_cannot_be_exported_or_confirmed(browser):
    posts = []
    context, page, errors = _open(browser, posts)
    with context:
        page.click("[data-db-query]")
        page.wait_for_selector(".db-table")
        page.check("[data-db-pick=R001]")
        page.route("**/finance/delivery-bills?*", lambda route: route.fulfill(
            json={"ok": True, "data": {**_bill(), "start": "2026-10-31"}}))
        page.click("[data-db-query]")
        page.locator("[data-db-body]").get_by_text("返回的账单与查询范围不一致，请重新查询。", exact=True).wait_for()
        assert not page.locator("[data-db-row]").count()
        assert page.is_disabled("[data-db-export]")
        assert not page.is_visible("[data-db-confirm-picked]")
        assert not posts and not errors


def test_assign_requires_a_current_driver_selection(browser):
    posts = []
    context, page, errors = _open(browser, posts)
    with context:
        page.click("[data-db-query]")
        page.check("[data-db-pick=R001]")
        url = "**/finance/delivery-bills/drivers"
        page.route(url, lambda route: route.fulfill(json={"ok": True, "data": {"drivers": [
            DRIVER, {**DRIVER, "id": 4, "name": "另一位司机"}]}}))
        page.click("[data-db-assign-picked]")
        page.wait_for_selector("[data-db-assign][open]")
        assert page.input_value("[data-db-assign-driver]") == ""
        assert page.is_disabled("[data-db-assign-submit]")
        page.select_option("[data-db-assign-driver]", "4")
        assert page.is_enabled("[data-db-assign-submit]")
        page.keyboard.press("Escape")
        page.route(url, lambda route: route.fulfill(status=503, json={"ok": False, "message": "司机名单读取失败"}))
        page.click("[data-db-assign-picked]")
        page.wait_for_selector("[data-db-assign-picked]:enabled")
        assert not page.is_visible("[data-db-assign][open]")
        assert not posts and not errors


def test_bill_summary_rows_and_notices(browser):
    posts = []
    context, page, errors = _open(browser, posts)
    with context:
        page.click("[data-db-query]")
        page.wait_for_selector(".db-table")
        strip = page.inner_text("[data-db-strip]")
        assert "按运单号查询，不限结算日期" in page.inner_text("[data-db-context]")
        assert "2 单" in strip and "到货表 3 单" in strip and "1,289.00" in strip and "29.75" in strip
        assert "其他收入" in strip and "1,259.25" in strip
        table = page.inner_text(".db-table")
        assert "R001" in table and "R002" in table and "R003" not in table and "17.75" in table and "1,234.50" in table
        assert "其他收入" in page.inner_text(".db-table thead")
        # 2026-12-02：到付列与顶部到付合计（派到付款的相反数）。
        assert "到付" in page.inner_text(".db-table thead") and "1 单到付" in strip and "300.00" in strip
        assert "300.00" in page.inner_text("[data-db-row=R001] .db-c-topay")
        assert "300.00" not in page.inner_text("[data-db-row=R002]")
        r001 = page.inner_text("[data-db-row=R001]")
        assert "12.00" in r001 and "付上楼费收入" in r001 and "付代收货款手续费" in r001
        assert "自提不算" in page.inner_text("[data-db-row=R002]")
        notices = page.inner_text("[data-db-notices]")
        assert "2026-11-20" in notices and "1 单融辉未结算" in notices and "1 单派送费" in notices
        page.click("[data-db-show=missing]")
        assert "R009" in page.inner_text("[data-db-list-body]")
        page.click("[data-db-list] [data-db-close]")
        page.click("[data-db-filter=confirmed]")
        assert "没有符合条件的单" in page.inner_text("[data-db-body]")
        if SHOTS:
            page.screenshot(path=str(Path(SHOTS) / "delivery_bills.png"), full_page=True)
        assert errors == []


def test_pick_and_confirm_sends_snapshot_and_fingerprints(browser):
    posts = []
    context, page, errors = _open(browser, posts)
    with context:
        page.click("[data-db-query]")
        page.wait_for_selector(".db-table")
        page.check("[data-db-pick-all]")
        assert page.inner_text("[data-db-picked]") == "已选 2 单"
        assert "29.75" in page.inner_text("[data-db-picked-total]")
        page.click("[data-db-confirm-picked]")
        page.wait_for_function("document.querySelector('[data-db-status]').textContent.includes('已确认 2 单')")
        action, body, request_id = posts[-1]
        assert action == "confirm" and body["snapshot_id"] == "snap-1" and body["request_id"] == request_id
        assert {item["tracking_number"] for item in body["items"]} == {"R001", "R002"}
        assert all(len(item["fingerprint"]) == 64 for item in body["items"]) and set(body["items"][0]) == {"tracking_number", "fingerprint"}
        assert errors == []


def test_detail_shows_settled_value_added_and_no_manual_editing(browser):
    posts = []
    context, page, errors = _open(browser, posts)
    with context:
        page.click("[data-db-query]")
        page.wait_for_selector(".db-table")
        page.click("[data-db-row=R001] td:nth-child(3)")
        page.wait_for_selector("[data-db-detail][open]")
        detail = page.inner_text("[data-db-detail-body]")
        assert "增值费 12.00" in detail and "其他收入 2.00" in detail and "增值费（给司机）" in detail
        assert "融辉备注：【自动扣款】上楼费" in detail  # 2026-12-06：结算类型下面写融辉备注
        assert page.locator("[data-db-edit-fees]").count() == 0 and page.locator("[data-db-fees]").count() == 0
        page.click("[data-db-detail] [data-db-close]")
        page.click("[data-db-row=R002] td:nth-child(3)")
        assert "不算派送费" in page.inner_text("[data-db-detail-body]")
        assert page.is_enabled("[data-db-confirm-one]")
        assert errors == []


def test_extra_fee_is_entered_in_detail_and_counts_in_payable(browser):
    """2026-12-03：其他增值费在单的详情里录入（金额＋原因），列表多一列，应付含它。"""
    posts = []
    context, page, errors = _open(browser, posts)
    with context:
        page.click("[data-db-query]")
        page.wait_for_selector(".db-table")
        assert "其他增值费" in page.inner_text(".db-table thead") and "其他增值费" in page.inner_text("[data-db-strip]")
        page.click("[data-db-row=R001] td:nth-child(3)")
        form = "[data-db-detail] [data-db-extra-form]"
        page.fill(f"{form} [name=amount]", "8.5")
        page.click(f"{form} button[type=submit]")
        assert "请写明原因" in page.inner_text("body") and not any(action == "extra-fee" for action, *_ in posts)
        page.fill(f"{form} [name=reason]", "搬上 6 楼")
        page.click(f"{form} button[type=submit]")
        page.wait_for_function("document.querySelector('[data-db-detail-body]').textContent.includes('其他增值费 8.50')")
        action, body, request_id = posts[-1]
        assert action == "extra-fee" and body["request_id"] == request_id and body["snapshot_id"] == "snap-1"
        assert (body["tracking_number"], body["amount"], body["reason"]) == ("R001", "8.5", "搬上 6 楼")
        assert len(body["fingerprint"]) == 64
        detail = page.inner_text("[data-db-detail-body]")
        assert "应付合计 38.25" in detail and "原因" not in detail.split("其他增值费 8.50")[0]
        page.click("[data-db-detail] [data-db-close]")
        row = page.inner_text("[data-db-row=R001]")
        assert "8.50" in row and "搬上 6 楼" in row and "38.25" in row
        assert errors == []


def test_hide_ronghui_amounts_toggle_persists(browser):
    posts = []
    context, page, errors = _open(browser, posts)
    with context:
        page.click("[data-db-query]")
        page.wait_for_selector(".db-table")
        page.click(".db-table [data-db-hide-ronghui]")
        strip = page.inner_text("[data-db-strip]")
        assert "1,289.00" not in strip and "1,259.25" not in strip and "****" in strip
        assert "1,234.50" not in page.inner_text(".db-table") and "29.75" in strip
        page.reload()
        page.click("[data-db-query]")
        page.wait_for_selector(".db-table")
        assert "1,234.50" not in page.inner_text(".db-table")
        page.click("[data-db-strip] [data-db-hide-ronghui]")
        assert "1,234.50" in page.inner_text(".db-table") and "1,289.00" in page.inner_text("[data-db-strip]")
        assert errors == []


def test_settings_send_value_added_types_and_no_fee_methods(browser):
    posts = []
    context, page, errors = _open(browser, posts)
    with context:
        page.click("[data-db-more]")
        page.click("[data-db-open-settings]")
        page.wait_for_function("document.querySelector('[name=value_added_types]').value.includes('付卸货费')")
        page.fill("[name=no_fee_methods]", "自提\n预约自提")
        page.click("[data-db-settings-form] button[type=submit]")
        page.wait_for_function("!document.querySelector('[data-db-settings]').open")
        action, body, request_id = posts[-1]
        assert "lookahead_days" not in body and not page.locator("[name=lookahead_days]").count()
        assert action == "settings" and body["no_fee_methods"] == ["自提", "预约自提"]
        assert body["value_added_types"] == ["付上楼费收入", "付卸货费"] and body["expected_revision"] == 4
        assert body["request_id"] == request_id
        assert errors == []


def test_rule_segments_editor_and_trial(browser):
    posts = []
    context, page, errors = _open(browser, posts)
    with context:
        page.click("[data-db-more]")
        page.click("[data-db-open-rules]")
        # 在用的一版按段列成表，每段旁边是算出来的钱（起点、到下一段前 1 公斤）。
        card = page.locator("[data-db-rule-card]").first
        card.wait_for()
        assert "现在用的" in card.inner_text()
        assert "0–50 kg" in card.inner_text() and "50 kg 以上" in card.inner_text()
        assert "0 kg 5.00 → 49 kg 53.00" in card.inner_text() and "50 kg 30.00 元起" in card.inner_text()
        # 编辑表按在用的一版填好：每段只填“到”，起点自动接上一段，最后一段“以上”。
        first, second = "[data-db-segment]:nth-child(1)", "[data-db-segment]:nth-child(2)"
        assert page.input_value(f"{first} [data-field=to]") == "50"
        assert page.locator(f"{second} [data-field=to]").count() == 0 and "50 kg 以上" in page.inner_text(second)
        page.wait_for_function("document.querySelector('[data-db-segment] [data-db-seg-example]').textContent.includes('53.00')")
        # 加一段：原来的最后一段要填“到”，新的一段从它开始。
        page.click("[data-db-segment-add]")
        third = "[data-db-segment]:nth-child(3)"
        page.fill(f"{second} [data-field=to]", "200")
        assert "200 kg 以上" in page.inner_text(third)
        assert page.get_attribute(f"{third} [data-field=first_weight]", "placeholder") == "200"
        page.fill(f"{third} [data-field=first_price]", "100")
        page.fill(f"{third} [data-field=extra_price]", "0.3")  # “起步价含”空着＝从 200 kg 算
        page.wait_for_function("document.querySelectorAll('[data-db-seg-example]')[2].textContent.includes('200 kg 100.00 元起')")
        assert "50 kg 30.00 → 199 kg 104.50" in page.inner_text(second)
        _action, body, _ = posts[-1]
        assert body["rule"]["segments"][2] == {"from": "200", "first_weight": "200", "first_price": "100", "extra_price": "0.3"}
        # “到”不比起点大时，表下直接说哪一段错了。
        page.fill(f"{second} [data-field=to]", "40")
        page.wait_for_selector("text=第 2 段的“到”必须大于这一段的起点 50 公斤")
        page.fill(f"{second} [data-field=to]", "200")
        page.wait_for_function("!document.querySelector('[data-db-seg-check]').textContent")
        # 删掉中间一段：后面一段接到上一段的终点。
        page.click(f"{second} [data-db-segment-remove]")
        assert page.locator("[data-db-segment]").count() == 2 and "50 kg 以上" in page.inner_text(second)
        page.select_option("[data-db-rule-form] [name=rounding]", "ceil_kg")
        page.fill("[data-db-rule-form] [name=trial_weight]", "120.2")
        page.click("[data-db-rule-trial]")
        page.wait_for_selector("text=派送费 121.30 元")  # 第 2 段从 50 起、起步价含空着＝50：100 + 71 × 0.3
        action, body, _ = posts[-1]
        assert action == "rules/trial" and body["rule"]["rounding"] == "ceil_kg" and body["settlement_weight"] == "120.2"
        assert body["rule"]["segments"] == [{"from": "0", "first_weight": "1", "first_price": "5", "extra_price": "1"},
                                            {"from": "50", "first_weight": "50", "first_price": "100", "extra_price": "0.3"}]
        assert "怎么算的" in page.inner_text("[data-db-rule-trial-result]")
        page.wait_for_function("document.querySelectorAll('[data-db-seg-example]')[1].textContent.includes('50 kg 100.00 元起')")
        if SHOTS:
            page.locator("[data-db-rules]").screenshot(path=str(Path(SHOTS) / "delivery_rule_segments.png"))
        assert errors == []


def _xlsx(tmp_path, rows):
    openpyxl = pytest.importorskip("openpyxl")
    book = openpyxl.Workbook()
    sheet = book.active
    for row in rows:
        sheet.append(row)
    path = tmp_path / "单号.xlsx"
    book.save(path)
    return path


def test_uploaded_codes_query_only_those_in_upload_order(browser, tmp_path):
    posts = []
    context, page, errors = _open(browser, posts)
    with context:
        page.click("[data-db-open-codes]")
        # 表头“运单号”在第二列：只取这一列，按表格顺序；表头和空格不算单号。
        page.set_input_files("[data-db-codes-file]", str(_xlsx(tmp_path, [["序号", "运单号"], [1, "R002"], [2, "r001"],
                                                                        [3, "R404404"], [4, "R002"]])))
        page.wait_for_function("document.querySelector('[data-db-codes-input]').value.includes('R404404')")
        assert page.input_value("[data-db-codes-input]").split("\n") == ["R002", "r001", "R404404", "R002"]
        assert "识别到 3 个单号" in page.inner_text("[data-db-codes-count]")
        page.fill("[data-db-codes-input]", "R002\nR001, R404404 R002\n单号")
        assert "识别到 3 个单号" in page.inner_text("[data-db-codes-count]")
        page.click("[data-db-codes-apply]")
        page.wait_for_selector(".db-table")
        action, body, _request_id = posts[-1]
        assert action == "query" and body["codes"] == ["R002", "R001", "R404404"]
        assert "start" not in body and page.is_disabled("[data-db-start]")  # 按单号查询不看日期
        order = page.eval_on_selector_all("[data-db-row]", "rows => rows.map((row) => row.dataset.dbRow)")
        assert order == ["R002", "R001"]  # 按上传顺序
        assert "按上传的 3 个单号查询" in page.inner_text("[data-db-codes-chip]")
        assert "1 个不在这次账单里" in page.inner_text("[data-db-notices]")
        page.click("[data-db-show=absent]")
        assert "R404404" in page.inner_text("[data-db-list-body]")
        page.click("[data-db-list] [data-db-close]")
        page.click("[data-db-codes-clear]")
        # 清空后会自动按日期重新查询，查询完成前保持范围锁定。
        page.wait_for_selector("[data-db-start]:enabled")
        assert not page.is_visible("[data-db-codes-chip]")
        assert page.locator("[data-db-row]").first.get_attribute("data-db-row") == "R001"
        assert errors == []


@pytest.mark.parametrize("width", [320, 390])
def test_mobile_bill_shows_first_order_and_drops_hidden_selections(browser, width):
    context, page, errors = _open(browser, [])
    with context:
        page.set_viewport_size({"width": width, "height": 844})
        page.click("[data-db-query]")
        first = page.locator("[data-db-row=R001]")
        first.wait_for()
        assert first.bounding_box()["y"] < 844
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.check("[data-db-pick=R001]")
        assert "29.75" in page.inner_text("[data-db-picked-total]")
        page.click("[data-db-filter=confirmed]")
        assert page.is_hidden("[data-db-bulk]")
        page.click("[data-db-filter=all]")
        assert not page.is_checked("[data-db-pick=R001]")
        page.locator("[data-db-start]").evaluate("el => { el.value = '2025-01-01'; }")
        page.locator("[data-db-start]").dispatch_event("change")
        assert page.is_hidden("[data-db-row]") and page.is_disabled("[data-db-export]")
        assert not errors


def test_assign_picked_rows_to_a_new_driver_and_settle(browser):
    """2026-12-01：勾选 → 分给新司机 → 表格显示司机 → 司机结算里生成结算单、看明细。"""
    posts = []
    context, page, errors = _open(browser, posts)
    with context:
        page.click("[data-db-query]")
        page.wait_for_selector(".db-table")
        assert "未分配" in page.inner_text("[data-db-row=R001]")
        page.check("[data-db-pick-all]")
        page.click("[data-db-assign-picked]")
        page.wait_for_selector("[data-db-assign][open]")
        assert "已选的 2 单" in page.inner_text("[data-db-assign-title]")
        page.select_option("[data-db-assign-driver]", "new")
        page.fill("[data-db-assign-form] [name=name]", "张师傅")
        page.click("[data-db-assign-submit]")
        page.wait_for_function("!document.querySelector('[data-db-assign]').open")
        (created, created_body, _), (assigned, assign_body, request_id) = posts[-2:]
        assert created == "drivers" and created_body["name"] == "张师傅"
        assert assigned == "assign" and assign_body["driver_id"] == 3 and assign_body["snapshot_id"] == "snap-1"
        assert {item["tracking_number"] for item in assign_body["items"]} == {"R001", "R002"}
        assert assign_body["request_id"] == request_id
        assert "张师傅" in page.inner_text("[data-db-row=R001]")
        page.select_option("[data-db-driver-filter]", "none")
        assert "没有符合条件的单" in page.inner_text("[data-db-body]")
        page.select_option("[data-db-driver-filter]", "3")
        assert page.locator("[data-db-row]").count() == 2

        page.click("[data-db-open-drivers]")
        page.click("[data-db-driver='3']")
        page.wait_for_selector("[data-db-settle]")
        main = page.inner_text("[data-db-driver-main]")
        assert "可结算：已确认、还没结算（1 单，合计 29.75 元，到付 300.00 元）" in main and "还有 1 单分给了这位司机但没确认" in main
        assert "已选 1 单，应付 29.75 元，到付 300.00 元（只列出，不进应付）" in main
        assert "到付" in page.inner_text("[data-db-drivers] thead") and "300.00" in main and "#11" in main
        page.uncheck("[data-db-choose='R001']")
        assert page.is_disabled("[data-db-settle]")
        page.check("[data-db-choose='R001']")
        page.fill("[data-db-settle-note]", "11 月")
        if SHOTS:
            page.locator("[data-db-drivers]").screenshot(path=str(Path(SHOTS) / "delivery_driver_panel.png"))
        page.click("[data-db-settle]")
        page.wait_for_selector("[data-db-list][open]")
        action, body, _ = [post for post in posts if post[0] == "driver-settlements"][-1]
        assert body["driver_id"] == 3 and body["items"] == [{"tracking_number": "R001", "revision": 3}] and body["note"] == "11 月"
        assert "结算单 #11" in page.inner_text("[data-db-list-title]") and "29.75" in page.inner_text("[data-db-list-body]")
        if SHOTS:
            page.locator("[data-db-drivers]").screenshot(path=str(Path(SHOTS) / "delivery_driver_settlement.png"))
        assert errors == []


def test_driver_panel_refreshes_amounts_of_saved_rows(browser):
    """2026-12-03：先保存（已确认）后补申请的增值费，在司机结算里点“刷新金额”按最新重算，并列出变化。"""
    posts = []
    context, page, errors = _open(browser, posts)
    with context:
        page.click("[data-db-open-drivers]")
        page.click("[data-db-driver='3']")
        page.wait_for_selector("[data-db-refresh-amounts]")
        page.click("[data-db-refresh-amounts]")
        page.wait_for_selector(".db-refresh-result")
        action, body, request_id = [post for post in posts if post[0] == "refresh"][-1]
        assert body == {"codes": ["R001"], "request_id": request_id}
        result = page.inner_text(".db-refresh-result")
        assert "更新 1 单" in result and "12.00 → 24.00" in result and "29.75 → 41.75" in result
        if SHOTS:
            page.locator("[data-db-drivers]").screenshot(path=str(Path(SHOTS) / "delivery_driver_refresh.png"))
        assert errors == []


def test_rule_value_added_picks_handbook_fees_with_matched_ronghui_types(browser):
    """2026-12-04 用户：在派送费规则里勾选业务手册的增值费用规则，决定哪些算给司机。"""
    posts = []
    context, page, errors = _open(browser, posts)
    with context:
        page.click("[data-db-more]")
        page.click("[data-db-open-rules]")
        card = page.locator("[data-db-rule-card]").first
        card.wait_for()
        # 旧规则没勾过：卡片写明沿用设置；新增表按设置预先勾上对得上的两项，类型按名字自动填好。
        assert "沿用设置里的增值费结算类型（付上楼费收入、付卸货费）" in card.inner_text()
        editor = page.locator("[data-db-va-editor]")
        rows = editor.locator("[data-va-row]")
        rows.nth(2).wait_for()
        assert [rows.nth(i).locator("[data-va-check]").is_checked() for i in range(3)] == [True, True, False]
        assert rows.nth(0).locator("[data-va-type]").input_value() == "付上楼费收入"
        assert rows.nth(2).locator("[data-va-type]").is_disabled() and rows.nth(2).locator("[data-va-type]").input_value() == ""
        # 勾上等候费却没填类型：保存时就地提示，不提交。
        rows.nth(2).locator("[data-va-check]").check()
        assert page.evaluate("document.activeElement.matches('[data-va-type]')")
        page.fill("[data-db-rule-form] [name=effective_from]", "2026-12-05")
        page.click("[data-db-rule-save]")
        page.wait_for_selector("text=“等候费”还没填对应的融辉结算类型。")
        assert not [post for post in posts if post[0] == "rules"]
        rows.nth(2).locator("[data-va-check]").uncheck()
        rows.nth(1).locator("[data-va-check]").uncheck()
        page.click("[data-db-rule-save]")
        page.wait_for_selector("text=派送费规则已保存")
        action, body, _ = [post for post in posts if post[0] == "rules"][-1]
        assert body["value_added"] == [{"fee_kind": "k-up", "fee_name": "上楼费", "ronghui_type": "付上楼费收入"}]
        # 在用的一版就地修改勾选：只给超级管理员，带版本号提交。
        card = page.locator("[data-db-rule-card]").first
        card.locator("[data-db-va-open]").click()
        edit = card.locator("[data-db-va-edit]")
        assert edit.is_visible() and edit.locator("[data-va-row]").count() == 3
        edit.locator("[data-va-row]").nth(1).locator("[data-va-type]").wait_for(state="attached")
        edit.locator("[data-va-row]").nth(0).locator("[data-va-check]").uncheck()
        if SHOTS:
            page.locator("[data-db-rules]").screenshot(path=str(Path(SHOTS) / "delivery_rule_value_added.png"))
        edit.locator("[data-db-va-save]").click()
        page.wait_for_selector("text=算给司机的增值费已保存")
        action, body, uuid = [post for post in posts if post[0] == "rules/5/value-added"][-1]
        assert uuid
        assert body["expected_revision"] == 1 and body["value_added"] == [
            {"fee_kind": "k-unload", "fee_name": "卸货费", "ronghui_type": "付卸货费"}]
        assert errors == []


def test_rule_value_added_lets_several_fees_share_one_ronghui_type(browser):
    """2026-12-06 用户：开箱清点和码放实际都是“付清点费收入”，允许几项费用对同一个类型（钱只算一次）。"""
    posts = []
    context, page, errors = _open(browser, posts)
    with context:
        rule = {**_saved_rule(), "value_added": [
            {"fee_kind": "k-open", "fee_name": "开箱清点", "ronghui_type": "付清点费收入"},
            {"fee_kind": "k-stack", "fee_name": "码放", "ronghui_type": "付清点费收入"},
            {"fee_kind": "k-up", "fee_name": "上楼费", "ronghui_type": "付上楼费收入"}]}
        info = {**VA_INFO, "handbook_fees": VA_INFO["handbook_fees"] + [
            {"fee_kind": "k-open", "fee_name": "开箱清点"}, {"fee_kind": "k-stack", "fee_name": "码放"}]}
        page.route("**/finance/delivery-bills/rules", lambda route: route.fulfill(
            content_type="application/json", body=json.dumps({"ok": True, "data": {"rules": [rule], **info}}, ensure_ascii=False))
            if route.request.method == "GET" else route.fallback())
        page.click("[data-db-more]")
        page.click("[data-db-open-rules]")
        card = page.locator("[data-db-rule-card]").first
        card.wait_for()
        assert "开箱清点/码放（付清点费收入）、上楼费（付上楼费收入）" in card.inner_text()
        # 新增一版：两项都填同一个类型，照常提交，不拦。
        editor = page.locator("[data-db-va-editor]")
        for name in ("开箱清点", "码放"):
            row = editor.locator(f"[data-va-row][data-fee-name='{name}']")
            row.locator("[data-va-check]").check()
            row.locator("[data-va-type]").fill("付清点费收入")
        page.fill("[data-db-rule-form] [name=effective_from]", "2026-11-14")
        page.click("[data-db-rule-save]")
        page.wait_for_selector("text=派送费规则已保存")
        _, body, _ = [post for post in posts if post[0] == "rules"][-1]
        shared = [item for item in body["value_added"] if item["ronghui_type"] == "付清点费收入"]
        assert [item["fee_name"] for item in shared] == ["开箱清点", "码放"]
        assert errors == []


def test_rule_type_options_come_from_ronghui_with_recent_amounts(browser):
    """2026-12-06 用户：下拉要和融辉原站一致；近三个月没结过钱的类型要看得出来。"""
    posts = []
    context, page, errors = _open(browser, posts)
    with context:
        page.click("[data-db-more]")
        page.click("[data-db-open-rules]")
        status = page.locator("[data-db-va-types-status]")
        page.wait_for_function("document.querySelector('[data-db-va-types-status]').textContent.includes('原站的列表')")
        assert "（3 个），近三个月结过钱的 2 个排在前面" in status.inner_text()
        options = page.eval_on_selector_all("#db-va-types option", "nodes => nodes.map((n) => [n.value, n.label])")
        assert options == [["付上楼费收入", "近三个月合计 1,917.02 元"], ["付其他费用", "近三个月合计 10.00 元"],
                           ["付木架服务费", "近三个月没有结算记录"]]
        page.click("[data-db-rules] [data-db-close]")
        # 读不到：写明原因，提示可以直接输入。
        page.route("**/finance/delivery-bills/ronghui-types", lambda route: route.fulfill(
            status=502, content_type="application/json", body=json.dumps(
                {"ok": False, "error_code": "DELIVERY_TYPES_UNAVAILABLE", "message": "融辉结算类型读取失败：账号登录已失效"},
                ensure_ascii=False)))
        assert page.locator("[data-db-open-rules]").evaluate("el => document.activeElement === el")
        page.click("[data-db-open-rules]")
        page.wait_for_function("document.querySelector('[data-db-va-types-status]').dataset.tone === 'warn'")
        assert "账号登录已失效。可以直接输入类型名" in status.inner_text()
        assert errors == []


def _draft_shots(page, name, *, focus=None):
    if not os.getenv("DRAFT_SHOTS"):
        return
    for width, height in ((1440, 900), (720, 450), (667, 375), (390, 844), (320, 740)):
        page.set_viewport_size({"width": width, "height": height})
        if focus is not None:
            focus.scroll_into_view_if_needed()
        elif page.locator("[data-draft-search-input]").is_visible():
            page.locator("[data-draft-search-input]").scroll_into_view_if_needed()
        page.screenshot(path=str(Path(os.environ["DRAFT_SHOTS"]) / f"{name}-{width}.png"))
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert page.locator(".db-drivers").evaluate("el => el.scrollWidth <= el.clientWidth")


def test_draft_search_preserves_selection_and_settles_entire_draft(browser):
    posts = []
    context, page, errors = _open(browser, posts)
    draft = {"id": 8, "name": "十二月", "revision": 2, "item_count": 2}
    first = CANDIDATES["confirmed"][0]
    rows = [first, {**first, "tracking_number": "AB003", "revision": 4}]

    def serve(route):
        grouped = "draft_id=8" in route.request.url
        data = {**CANDIDATES, "drafts": [draft], "confirmed": rows if grouped else [],
                "totals": {"payable": "59.50", "to_pay": "600.00"} if grouped else {"payable": "0", "to_pay": "0"}}
        route.fulfill(json={"ok": True, "data": data})

    with context:
        page.route("**/driver-settlements/candidates?*", serve)
        page.click("[data-db-open-drivers]")
        page.click("[data-db-driver='3']")
        page.select_option("[data-db-draft]", "8")
        button = page.locator("[data-draft-search-open]")
        search = page.locator("[data-draft-search-input]")
        visible = page.locator("[data-db-line]:visible")
        button.wait_for()
        assert search.is_hidden() and button.locator("svg.feather-search").is_visible()
        button.press("Enter")
        assert search.evaluate("el => document.activeElement === el")
        page.click(".db-driver-head h3")
        assert search.is_hidden() and button.is_visible()

        # 空框收起会改变窄屏布局，点复选框一次就要生效。
        page.set_viewport_size({"width": 1024, "height": 900})
        button.click()
        page.uncheck("[data-db-choose=R001]")
        assert search.is_hidden()
        page.set_viewport_size({"width": 1440, "height": 900})
        selected = page.inner_text(".db-settle-bar")
        button.click()
        search.fill(" ab003 ")
        page.click(".db-driver-head h3")
        assert search.is_visible() and "AB003" in visible.inner_text()
        assert page.inner_text(".db-settle-bar") == selected and page.is_disabled("[data-db-settle]")
        _draft_shots(page, "draft-search")
        search.fill("9999")
        assert visible.count() == 0 and page.locator("[data-draft-search-status]").inner_text().strip()
        search.press("Escape")
        assert visible.count() == 2 and not page.is_checked("[data-db-choose=R001]")
        search.press("Escape")
        assert search.is_hidden() and button.evaluate("el => el === document.activeElement")
        button.click()
        search.fill("01")
        assert "R001" in visible.inner_text()
        # 回车不能跳到搜索已隐藏的下一行，取消编辑后仍保留筛选。
        visible.locator("[data-db-cell=delivery_fee]").dblclick()
        visible.locator("[data-db-cell=delivery_fee] input").press("Enter")
        assert page.locator("[data-db-line][hidden] input.db-search").count() == 0
        page.click("[data-db-grid-cancel]")
        assert visible.count() == 1
        page.select_option("[data-db-draft]", "")
        page.wait_for_selector("[data-db-cand-apply]")
        page.select_option("[data-db-draft]", "8")
        button.wait_for()
        assert search.is_hidden() and visible.count() == 2
        button.click()
        search.fill("003")
        assert visible.count() == 1 and "59.50" in page.inner_text(".db-settle-bar")
        assert not posts
        page.click("[data-db-settle]")
        page.wait_for_selector("[data-db-list][open]")
        action, body, _ = posts[-1]
        assert action == "driver-settlements" and body["draft_id"] == 8 and body["draft_revision"] == 2
        assert body["items"] == [{"tracking_number": "R001", "revision": 3}, {"tracking_number": "AB003", "revision": 4}]
        assert not errors


def _download_draft_pdf(page):
    # 保留真实 PDF 渲染与下载，另核对传入版式的数据（PDF 页是位图）。
    page.evaluate("""() => {
      const download = window.BoyiTablePdf.download;
      window.BoyiTablePdf.download = (spec, name) => { window.draftSpec = spec; return download(spec, name); };
    }""")
    with page.expect_download(timeout=15000) as event:
        page.click("[data-db-draft-export=pdf]")
    assert event.value.suggested_filename.endswith(".pdf")
    assert event.value.path().read_bytes().startswith(b"%PDF-")
    spec = page.evaluate("window.draftSpec")
    assert "草稿" in spec["title"] and "融辉实结" not in str(spec)
    return spec


def test_export_unpriced_draft_includes_all_rows_without_settling(browser):
    """待填草稿可直接导出。勾选、搜索、金额为零都不会漏单，正式结算仍然禁用。"""
    from openpyxl import load_workbook

    from console.services.delivery_draft_export import delivery_draft_xlsx

    posts, queries = [], []
    context, page, errors = _open(browser, posts)
    draft = {"id": 8, "name": "待核对", "revision": 2, "item_count": 111}
    details = [{"type": "付派送费", "amount": "8640.00", "counted": True, "count": 1, "date": "2026-11-06"},
               {"type": "付回单服务费", "amount": "2.30", "counted": True, "count": 1, "date": "2026-11-06"}]
    manual = [{**CANDIDATES["confirmed"][0], "tracking_number": f"SYN{i:04}", "entry_source": "manual",
               "date_source": "arrival", "delivery_fee": None, "value_added_total": None, "payable_total": None,
               "extra_fee_reason": None, "manual_pending": True, "ronghui_amount": "8642.3000",
               "ronghui_types": details, "ronghui_delivery_fee": "8640.00"}
              for i in range(111)]
    totals = dict(count=0, delivery="0", value_added="0", extra="0", payable="0", to_pay="0")
    data = {**CANDIDATES, "drafts": [draft], "manual_pending": manual, "confirmed": [], "pending": [], "totals": totals}
    workbook = delivery_draft_xlsx(data, draft)

    def serve(route):
        params = parse_qs(urlparse(route.request.url).query)
        queries.append((route.request.method, params))
        if params.get("export") == ["xlsx"]:
            return route.fulfill(content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                                 body=workbook)
        result = data if "draft_id" in params else {**data, "manual_pending": []}
        return route.fulfill(json={"ok": True, "data": result})

    with context:
        page.route("**/driver-settlements/candidates?*", serve)
        driver = {**DRIVER, "unsettled_confirmed": 0, "unsettled_payable": "0", "unconfirmed": len(manual)}
        page.route("**/finance/delivery-bills/drivers", lambda r: r.fulfill(json={"ok": True, "data": {"drivers": [driver]}}))
        page.click("[data-db-open-drivers]")
        page.click("[data-db-driver='3']")
        page.wait_for_selector("[data-db-draft]")
        assert not page.locator("[data-db-draft-export]").count()
        page.select_option("[data-db-draft]", "8")
        page.wait_for_selector("[data-db-draft-action=remove]")
        tools = page.locator(".db-grid-tools:has([data-db-draft-action=remove])")
        actions = tools.locator("[data-db-draft-action=remove], [data-db-manual-batch], [data-db-manual], [data-db-draft-export]")
        assert actions.count() == 5
        assert len(set(actions.evaluate_all("buttons => buttons.map(b => b.offsetTop)"))) == 1
        _draft_shots(page, "draft-export", focus=tools)
        page.set_viewport_size({"width": 1440, "height": 900})
        page.check("[data-db-choose=SYN0000]")
        page.click("[data-draft-search-open]")
        page.fill("[data-draft-search-input]", "SYN0110")
        assert page.locator("[data-db-line]:visible").count() == 1
        assert page.is_disabled("[data-db-settle]")
        assert "已选 1 单（待填 1 单，可结算 0 单）" in page.inner_text(".db-settle-bar")
        page.locator("[data-db-line]:visible [data-db-cell=delivery_fee]").dblclick()
        assert page.locator("[data-db-draft-export]:disabled").count() == 2
        page.click("[data-db-grid-cancel]")
        with page.expect_download() as event:
            page.click("[data-db-draft-export=xlsx]")
        assert "Excel 含融辉明细，发给司机请用 PDF" in page.inner_text("body")
        assert event.value.suggested_filename.endswith("_含融辉明细.xlsx")
        assert event.value.path().read_bytes() == workbook
        with event.value.path().open("rb") as stream:
            book = load_workbook(stream)
        assert book["司机结算草稿"]["O2"].value == 8640
        assert book["融辉费用明细"]["C3"].value == "付回单服务费"
        scope = {"driver_id": ["3"], "draft_id": ["8"]}
        assert queries[-1] == ("GET", {**scope, "export": ["xlsx"], "item_count": ["111"], "draft_revision": ["2"]})
        spec = _download_draft_pdf(page)
        assert queries[-1] == ("GET", scope)
        assert [row[1]["text"] for row in spec["rows"]] == [line["tracking_number"] for line in manual]
        assert spec["rows"][0][2]["sub"] == "首次到货日"
        assert all(row[5:7] == ["待填", "待填"] and row[8] == "待填" for row in spec["rows"])
        assert spec["totals"][8:] == ["0.00", "0.00"] and "8642" not in str(spec).replace(",", "")
        assert "付回单服务费" not in str(spec) and "8640" not in str(spec).replace(",", "")
        assert page.is_checked("[data-db-choose=SYN0000]") and page.is_disabled("[data-db-settle]")
        assert not posts and not errors


def test_ungrouped_export_preserves_zero_and_reports_changed_rows(browser):
    posts, queries = [], []
    context, page, errors = _open(browser, posts)
    confirmed = {**CANDIDATES["confirmed"][0], "delivery_fee": "0", "payable_total": "12", "entry_source": "manual",
                 "date_source": "manual", "extra_fee_reason": None}
    manual = {**confirmed, "tracking_number": "SYN999", "manual_pending": True, "delivery_fee": "35",
              "value_added_total": None, "payable_total": None}
    data = {**CANDIDATES, "manual_pending": [manual], "confirmed": [confirmed],
            "totals": {**CANDIDATES["totals"], "delivery": "0", "extra": "0", "payable": "12"}}

    def serve(route):
        params = parse_qs(urlparse(route.request.url).query)
        queries.append((route.request.method, params))
        if "export" in params:
            return route.fulfill(status=409, json={"ok": False, "message": "运单已变化，请重新核对。"})
        return route.fulfill(json={"ok": True, "data": data})

    with context:
        page.route("**/driver-settlements/candidates?*", serve)
        page.click("[data-db-open-drivers]")
        page.click("[data-db-driver='3']")
        page.locator("[data-db-cand-start]").evaluate("el => el.value = '2026-11-01'")
        page.locator("[data-db-cand-end]").evaluate("el => el.value = '2026-11-30'")
        page.click("[data-db-cand-apply]")
        page.click("[data-db-draft-export=xlsx]")
        page.get_by_text("运单已变化，请重新核对。").first.wait_for()
        scope = {"driver_id": ["3"], "start": ["2026-11-01"], "end": ["2026-11-30"]}
        assert queries[-1] == ("GET", {**scope, "export": ["xlsx"], "item_count": ["2"]})
        assert page.is_enabled("[data-db-draft-export=xlsx]")
        spec = _download_draft_pdf(page)
        assert queries[-1] == ("GET", scope)
        assert [row[1]["text"] for row in spec["rows"]] == ["SYN999", "R001"]
        assert spec["rows"][0][5:7] == ["35.00", "待填"] and spec["rows"][1][5] == "0.00"
        assert spec["totals"][5:] == ["0.00", "12.00", "0.00", "12.00", "300.00"]
        assert not posts and not errors


def test_existing_confirmations_can_be_grouped_and_released(browser):
    posts = []
    context, page, errors = _open(browser, posts)
    actions = []
    drafts = []

    def serve(route):
        if route.request.method == "GET":
            grouped = "draft_id=8" in route.request.url
            data = {**CANDIDATES, "drafts": drafts, "confirmed": CANDIDATES["confirmed"] if grouped or not drafts else []}
        else:
            body = route.request.post_data_json
            actions.append(body)
            if body["action"] == "create":
                data = {"id": 8, "revision": 1, "name": body["name"], "item_count": len(body["items"])}
                drafts.append(data)
            else:
                drafts.clear()
                data = {"id": 8, "released": 1}
        route.fulfill(json={"ok": True, "data": data})

    with context:
        page.route("**/driver-drafts", serve)
        page.route("**/driver-settlements/candidates?*", serve)
        page.click("[data-db-open-drivers]")
        page.click("[data-db-driver='3']")
        page.click("[data-db-draft-action=save]")
        page.fill("dialog[open] [data-bf-input]", "十一月 <核对>")
        page.click("dialog[open] [data-bf-ok]")
        page.wait_for_selector("[data-db-draft-action=delete]")
        page.wait_for_selector("dialog[open] [data-bf-input]", state="detached")
        assert actions[0]["items"] == [{"tracking_number": "R001", "revision": 3}]
        assert page.input_value("[data-db-draft]") == "8"
        assert page.locator("[data-db-choose]").count() == 1
        _draft_shots(page, "draft")
        page.click("[data-db-draft-action=delete]")
        page.wait_for_selector("[data-db-draft-action=save]")
        assert actions[-1]["action"] == "delete" and actions[-1]["expected_revision"] == 1
        assert page.locator("[data-db-choose='R001']").is_checked()
        assert not errors


def test_edit_unpaid_returns_to_named_draft(browser):
    context, page, errors = _open(browser, [])
    calls = []

    def serve(route):
        if route.request.method == "GET":
            data = {**CANDIDATES, "drafts": [{"id": 9, "name": "修改 #11", "revision": 1, "item_count": 1}] if calls else []}
        else:
            calls.append(route.request.post_data_json)
            data = {"id": 11, "released": 1, "draft_id": 9}
        route.fulfill(json={"ok": True, "data": data})

    with context:
        page.route("**/driver-settlements/11/edit", serve)
        page.route("**/driver-drafts", serve)
        page.route("**/driver-settlements/candidates?*", serve)
        page.route("**/driver-settlements?*", lambda route: route.fulfill(json={"ok": True, "data": {
            "settlements": [{**SETTLEMENT, "status": "void" if calls else "settled"},
                            {**SETTLEMENT, "id": 12, "status": "paid"}]}}))
        page.click("[data-db-open-drivers]")
        page.click("[data-db-driver='3']")
        page.wait_for_selector("[data-db-settlement-edit='11']")
        assert not page.locator("[data-db-settlement-edit='12']").count()
        page.click("[data-db-settlement-edit='11']")
        page.wait_for_selector("[data-db-draft-action=extra]")
        assert page.input_value("[data-db-draft]") == "9"
        assert len(calls) == 1 and calls[0]["expected_revision"] == 1
        assert not page.locator("[data-db-settlement-edit]").count()
        page.click("[data-db-draft-action=extra]")
        for value in ("5.25", "搬运"):
            prompt = page.locator("dialog[open]:not(.is-leaving)").filter(has=page.locator("[data-bf-input]"))
            prompt.locator("[data-bf-input]").fill(value)
            prompt.locator("[data-bf-ok]").click()
        page.wait_for_function("document.querySelectorAll('dialog[open] [data-bf-input]').length === 0")
        assert calls[-1]["action"] == "extra" and calls[-1]["amount"] == "5.25"
        assert calls[-1]["reason"] == "搬运" and calls[-1]["items"] == [{"tracking_number": "R001", "revision": 3}]
        assert not errors


def test_rule_date_and_editable_driver_cells(browser):
    posts = []
    context, page, errors = _open(browser, posts)
    with context:
        page.click("[data-db-more]")
        page.click("[data-db-open-rules]")
        page.click("[data-db-date-open]")
        page.locator("[data-db-date-edit] input[type=date]").evaluate(
            """input => {input.value = '2026-10-01'; input.dispatchEvent(new Event('change', {bubbles:true}));}""")
        page.click("[data-db-date-save]")
        page.wait_for_selector("[data-db-date-open]:visible")
        # 保存后自动试算可能先于断言完成，按动作核对两次日期请求。
        dates = [p for p in posts if p[0].startswith("rules/5/effective-date")]
        assert [p[0] for p in dates] == ["rules/5/effective-date/preview", "rules/5/effective-date"]
        assert dates[1][1]["preview_hash"] == "abc" and dates[1][1]["expected_revision"] == 1
        page.click("[data-db-rules] [data-db-close]")
        page.click("[data-db-open-drivers]")
        page.click("[data-db-driver='3']")
        cells = page.locator("[data-db-cell]")
        cells.first.wait_for()
        assert cells.count() == 6
        page.dblclick('[data-db-cell="delivery_fee"]')
        fee = page.locator('[data-db-cell="delivery_fee"] input')
        fee.fill("18.25")
        fee.press("Tab")
        page.fill('[data-db-cell="value_added_total"] input', "12.75")
        page.dblclick('[data-db-cell="to_pay_amount"]')
        page.fill('[data-db-cell="to_pay_amount"] input', "25")
        assert page.inner_text("[data-db-line-total]") == "31.00"
        assert "25.00" in page.inner_text(".db-settle-bar") and page.is_disabled("[data-db-settle]")
        page.dblclick('[data-db-cell="extra_fee"]')
        page.locator('[data-db-cell="extra_fee"] input').first.fill("2.50")
        assert page.is_disabled("[data-db-grid-save]")
        page.fill("[data-db-reason]", "搬运")
        assert page.inner_text("[data-db-line-total]") == "33.50"
        page.click("[data-db-grid-save]")
        page.wait_for_selector("[data-db-grid-tools]", state="hidden")
        edits = [p[1] for p in posts if p[0] == "driver-edits"]
        assert len(edits) == 1 and edits[0]["items"] == [{
            "tracking_number": "R001", "revision": 3,
            "changes": {"delivery_fee": "18.25", "value_added_total": "12.75", "extra_fee": "2.50",
                        "extra_fee_reason": "搬运", "to_pay_amount": "25"}}]
        page.dblclick('[data-db-cell="settlement_weight"]')
        page.fill('[data-db-cell="settlement_weight"] input', "50")
        page.click("[data-db-grid-cancel]")
        assert "45.5" in page.inner_text('[data-db-cell="settlement_weight"]')
        assert not errors


def test_reprice_preview_cancel_replace_and_confirm(browser):
    posts = []
    context, page, errors = _open(browser, posts)
    with context:
        page.click("[data-db-more]")
        page.click("[data-db-open-rules]")
        page.wait_for_selector("[data-db-rule-card]")
        page.fill("[data-db-rule-form] [name=effective_from]", "2026-11-01")
        page.fill("[data-db-segment]:first-child [data-field=first_price]", "8")
        page.click("[data-db-rule-save]")
        page.wait_for_selector("text=派送费规则已保存")
        saved = next(body for path, body, _ in posts if path == "rules")
        assert (saved["replace_id"], saved["expected_revision"]) == (5, 1)
        assert not any(path.startswith("rules/reprice") for path, *_ in posts)
        page.click("[data-db-rules] [data-db-reprice]")
        page.wait_for_selector("[data-db-reprice-apply]")
        assert next(body for path, body, _ in posts if path == "rules/reprice/preview")["driver_id"] is None
        page.keyboard.press("Escape")
        page.wait_for_selector("[data-db-reprice-dialog]", state="detached")
        assert not any(path == "rules/reprice" for path, *_ in posts)
        page.click("[data-db-rules] [data-db-close]")
        page.click("[data-db-open-drivers]")
        page.click("[data-db-driver='3']")
        page.click("[data-db-drivers] [data-db-reprice]")
        dialog = page.locator("[data-db-reprice-dialog]")
        dialog.locator("[data-db-reprice-apply]").wait_for()
        assert "60.00 → 63.00" in dialog.inner_text() and "结算单 #8" in dialog.inner_text()
        dialog.locator("summary").click()
        assert "保留手填派费" in dialog.inner_text()
        for width, height in [(1440, 900), (390, 844), (320, 640), (667, 375), (720, 450)]:
            page.set_viewport_size({"width": width, "height": height})
            table = dialog.locator(".db-table-wrap")
            table.scroll_into_view_if_needed()
            assert table.evaluate("el => el.clientHeight >= 60 && el.clientWidth > 0")
            assert dialog.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            if SHOTS:
                page.screenshot(path=str(Path(SHOTS) / f"reprice-{width}.png"))
        dialog.locator("[data-db-reprice-apply]").click()
        page.wait_for_selector("[data-db-reprice-dialog]", state="detached")
        writes = [body for path, body, _ in posts if path == "rules/reprice"]
        assert len(writes) == 1 and writes[0]["driver_id"] == 3 and writes[0]["confirmed"] is True
        assert writes[0]["preview_hash"] == "v1" and not errors

def test_uploaded_history_shows_source_and_exports_it(browser):
    context, page, errors = _open(browser, [])
    with context:
        page.click("[data-db-open-codes]")
        page.fill("[data-db-codes-input]", "SYN009 R001")
        page.click("[data-db-codes-apply]")
        page.wait_for_selector("[data-db-row=SYN009]")
        assert "按融辉结算日计费" in page.inner_text("[data-db-row=SYN009]")
        assert "到货表 1 单" in page.inner_text("[data-db-strip]")
        assert "1 单按融辉结算日计费" in page.inner_text("[data-db-notices]")
        page.set_viewport_size({"width": 320, "height": 640})
        assert page.locator("[data-db-row=SYN009] .db-c-code").evaluate("el => el.scrollHeight <= el.clientHeight + 1")
        page.set_viewport_size({"width": 1440, "height": 900})
        page.click("[data-db-row=SYN009] .db-code")
        assert "2026-11-06 · 按融辉结算日计费" in page.inner_text("[data-db-detail-body]")
        page.click("[data-db-detail] [data-db-close]")
        with page.expect_download() as event:
            page.click("[data-db-export]")
        csv = event.value.path().read_text(encoding="utf-8-sig")
        assert '"计费日期","日期来源"' in csv and '"2026-11-06","融辉结算日"' in csv
        assert '"2026-11-04","首次到货日"' in csv
        assert not errors


def test_manual_batch_and_grid_save_keep_original_cells_and_position(browser):
    posts = []
    context, page, errors = _open(browser, posts)
    with context:
        manual = {"tracking_number": "M1234", "date_source": "settlement", "arrival_date": "2026-08-26",
                  "entry_source": "manual", "delivery_fee": None, "value_added_total": None,
                  "extra_fee": "0.0000", "ronghui_amount": "50.7000", "to_pay_amount": "0", "payable_total": None,
                  "manual_pending": True, "revision": 1, "settlement_weight": "5.0000"}

        def serve(route):
            action = urlparse(route.request.url).path.split("/")[-1]
            body = route.request.post_data_json if route.request.method == "POST" else {}
            if action == "query" and body.get("manual_pricing"):
                data = {"manual_rows": [manual], "snapshot_id": "manual-1", "preview_driver_id": body["preview_driver_id"]}
            elif action == "driver-manual":
                data = {"driver_id": 3, "items": [manual]}
            elif action == "candidates":
                data = {**CANDIDATES, "manual_pending": [manual]}
            elif action == "driver-edits":
                data = {"updated": 2, "changes": [{"tracking_number": "M1234", "payable_total": "17.00"},
                                                    {"tracking_number": "R001", "payable_total": "32.00"}]}
            else:
                return route.fallback()
            posts.append((action, body))
            return route.fulfill(json={"ok": True, "data": data})

        page.route("**/finance/delivery-bills/**", serve)
        page.click("[data-db-open-codes]:visible")
        page.select_option("[data-db-pricing]", "manual")
        page.select_option("[data-db-manual-driver]", "3")
        page.fill("[data-db-codes-input]", "M1234")
        page.click("[data-db-codes-apply]")
        page.wait_for_selector('[data-db-line="0"]')
        first = page.locator('[data-db-line="0"] [data-db-cell="delivery_fee"]')
        assert first.inner_text() == "待填"
        page.wait_for_function("!document.querySelector('[data-db-drivers]').getAnimations().length")
        position = first.bounding_box()
        page.evaluate("window.originalGrid = document.querySelector('[data-db-line]').closest('table')")
        date = page.locator('[data-db-line="0"] [data-db-cell="arrival_date"]')
        date.dblclick()
        assert date.locator(".bdp-trigger").is_visible()
        assert first.bounding_box() == position
        date.locator(".bdp-trigger").press("Escape")
        assert date.locator(".bdp").count() == 0
        first.dblclick()
        assert first.bounding_box() == position
        first.locator("input").fill("17")
        first.locator("input").press("Tab")
        page.fill('[data-db-line="0"] [data-db-cell="value_added_total"] input', "0")
        page.dblclick('[data-db-line="1"] [data-db-cell="delivery_fee"]')
        page.fill('[data-db-line="1"] [data-db-cell="delivery_fee"] input', "20")
        assert first.bounding_box() == position
        assert not any(p[0] == "driver-edits" for p in posts)
        page.click("[data-db-grid-save]")
        page.wait_for_selector("[data-db-grid-tools]", state="hidden")
        assert page.evaluate("window.originalGrid === document.querySelector('[data-db-line]').closest('table')")
        assert len(next(body for action, body in posts if action == "driver-edits")["items"]) == 2
        assert "49.00" in page.inner_text(".db-settle-bar") and "2" in page.inner_text(".db-settle-bar")
        assert not errors
