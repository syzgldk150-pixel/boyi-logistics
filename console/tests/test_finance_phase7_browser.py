"""Synthetic data only. Exercise operations across the finance panel boundaries."""

from console.tests.test_finance_assets_browser import _open as assets
from console.tests.test_finance_vouchers_browser import VOUCHERS, _open, browser  # noqa: F401


def answer(route, data):
    route.fulfill(json={"ok": True, "data": data})


def test_source_filter_and_import_confirmation(browser):  # noqa: F811
    ctx, page, errors, posts, gets = assets(browser)
    with ctx:
        page.route(
            "**/finance/vouchers?*",
            lambda route: answer(route, [{**VOUCHERS[0], "ref_type": "fixed_asset", "ref_id": "change:21"}]),
        )
        page.click("#finance-tab-vouchers")
        page.click("summary:has-text('组合筛选')")
        page.fill("[data-v-filter=amount_min]", "100")
        page.select_option("[data-v-filter=source]", "fixed_asset")
        with page.expect_request("**/finance/vouchers?*") as query:
            page.click("[data-voucher-refresh]")
        assert "amount_min=100" in query.value.url and "source=fixed_asset" in query.value.url
        page.locator(".finance-vblock .finance-actions summary").first.click()
        page.click("button:has-text('查看资产变动')")
        page.wait_for_selector("[data-change-id='21']")
        assert page.get_attribute("#finance-tab-assets", "aria-selected") == "true"
        page.click("[data-asset-view=cards]")
        page.wait_for_selector("[data-asset-rows] td:has-text('示例货车')")
        page.click(".finance-asset-tools summary")
        with page.expect_download() as download:
            page.click("[data-asset-print]")
        assert download.value.path().read_bytes().startswith(b"%PDF")
        page.route(
            "**/finance/assets/import",
            lambda route: answer(
                route,
                {
                    "count": 1,
                    "original": "100",
                    "accumulated": "20",
                    "errors": [],
                    "digest": "preview",
                    "rows": [{"entry_month": "2026-12"}],
                    "cards": [
                        {
                            "code": "X1",
                            "name": "试导样例",
                            "entry_month": "2026-12",
                            "months": 30,
                            "method": "straight_line",
                            "original_value": "100",
                            "opening_accumulated": "20",
                        }
                    ],
                },
            ),
        )
        page.set_input_files(
            "[data-asset-import]", {"name": "demo.xlsx", "mimeType": "application/octet-stream", "buffer": b"fixture"}
        )
        page.wait_for_selector("[data-asset-preview] td:has-text('试导样例')")
        assert not posts
        page.click("[data-asset-cancel]")
        assert not page.is_visible("[data-asset-preview]") and not posts and not errors
        page.click("[data-source-return]")
        page.wait_for_selector(".finance-vblock-no:focus")
        assert page.input_value("[data-v-filter=amount_min]") == "100"
        assert page.input_value("[data-v-filter=source]") == "fixed_asset"
        assert page.get_attribute("#finance-tab-vouchers", "aria-selected") == "true"
        assert not posts and not errors


def test_margin_and_missing_cost_detail(browser):  # noqa: F811
    ctx, page, errors, posts, _ = _open(browser)
    with ctx:
        row = {"waybill_no": "A-01", "revenue": "100", "cost": "22", "margin": "78"}

        def serve(route):
            if "detail=1" in route.request.url:
                return answer(
                    route,
                    {
                        "entries": [
                            {
                                "posting_date": "2026-12-01",
                                "voucher_no": "记-1",
                                "voucher_id": 1,
                                "account_code": "540101",
                                "debit": "8",
                                "credit": "0",
                                "summary": "未归集成本",
                            }
                        ],
                        "more": False,
                    },
                )
            return answer(
                route,
                {
                    "rows": [row],
                    "rates": {"A-01": "78"},
                    "unassigned": {"revenue": "0", "cost": "8", "margin": "-8"},
                    "totals": row,
                    "coverage": {"revenue": "100", "cost": "30", "margin": "70"},
                    "unassigned_count": 1,
                    "total_count": 1,
                    "page_size": 100,
                },
            )

        page.route("**/finance/reports/waybill-margin?*", serve)
        page.get_by_role("button", name="财务报表", exact=True).click()
        page.select_option("[data-statement-kind]", "waybill-margin")
        page.wait_for_selector("[data-report-rows] button:has-text('A-01')")
        assert "70.00" in page.inner_text("[data-report-foot]") and "78.00%" in page.inner_text("[data-report-rows]")
        page.click("[data-report-foot] button:has-text('未归集')")
        page.wait_for_selector("[data-report-rows] td:has-text('未归集成本')")
        page.click("button:has-text('返回毛利表')")
        page.wait_for_selector("[data-report-rows] button:has-text('A-01')")
        assert not errors and not posts


def test_cash_preview_and_daily_history(browser):  # noqa: F811
    ctx, page, errors, posts, _ = _open(browser)
    with ctx:
        page.route(
            "**/finance/reports/cash-flow?*",
            lambda route: answer(
                route,
                {
                    "month": "2026-12",
                    "rows": [],
                    "net_change": "20",
                    "complete": False,
                    "pending_count": 1,
                    "pending_amount": "20",
                    "balanced": True,
                    "entries": [
                        {
                            "entry_id": 1,
                            "voucher_id": 11,
                            "voucher_no": "记-1",
                            "account": "库存现金",
                            "date": "2026-12-01",
                            "direction": "inflow",
                            "amount": "20",
                            "status": "pending",
                            "parts": [],
                            "basis": [],
                            "version": 0,
                            "fingerprint": "demo",
                        }
                    ],
                },
            ),
        )
        page.get_by_role("button", name="财务报表", exact=True).click()
        page.select_option("[data-statement-kind]", "cash-flow")
        page.wait_for_selector("[data-flow-note]:has-text('待确认')")
        assert page.is_disabled("[data-excel=statements]")
        page.select_option("[data-flow-view]", "pending")
        page.click("button:has-text('拆分金额')")
        assert page.locator("[aria-label=分配金额]").count() == 2
        assert not page.is_visible("button:has-text('直接确认')")
        page.route(
            "**/finance/daily-checks?*",
            lambda route: answer(
                route,
                {
                    "day": "2026-12-01",
                    "start_month": "2026-10",
                    "notify": False,
                    "runs": [
                        {
                            "id": 9,
                            "created": "09:00",
                            "actor": "系统",
                            "delivery": "none",
                            "items": [{"label": "银行", "state": "尚未导入", "detail": "需核对"}],
                        }
                    ],
                    "notes": [],
                },
            ),
        )
        page.goto("https://console.test/modules/finance/funds#daily")
        page.wait_for_selector("[data-daily-rows] td:has-text('尚未导入')")
        assert not page.is_visible("[data-daily-alert]") and not errors and not posts


def test_daily_status_visible_at_320_and_actions_follow_the_result(browser):  # noqa: F811
    from urllib.parse import parse_qs, urlparse

    ctx, page, errors, posts, _ = _open(browser, width=320)
    with ctx:
        status = 403

        def serve(route):
            day = parse_qs(urlparse(route.request.url).query)["date"][0]
            if status in (403, 502):
                return route.fulfill(status=status, json={"ok": False})
            run = {
                "id": status,
                "created": "09:00",
                "actor": "系统",
                "delivery": "none",
                "items": [{"label": "银行", "state": "尚未导入", "detail": "请核对" * 30}],
            }
            return answer(
                route,
                {
                    "day": day,
                    "start_month": "2020-01",
                    "notify": False,
                    "runs": [run] if status in (200, 201) else [],
                    "notes": [],
                },
            )

        page.route("**/finance/daily-checks?*", serve)
        page.goto("https://console.test/modules/finance/funds#daily")
        table = page.locator("#finance-panel-daily .table-wrap")
        for status, message in [(403, "没有查看权限"), (502, "读取失败"), (204, "暂无核对记录"), (200, "尚未导入")]:
            if status != 403:
                page.focus("[data-daily-refresh]")
                page.keyboard.press("Enter")
            page.wait_for_selector(f"[data-daily-rows] td:has-text('{message}')")
            assert table.evaluate("e => e.scrollWidth <= e.clientWidth")
            assert page.is_disabled("[data-daily-check]") == (status in (403, 502))
            assert page.is_disabled("[data-daily-add]") == (status != 200)
        for selector in ("#finance-tab-daily", "[data-daily-refresh]", "[data-daily-check]", "[data-daily-note]"):
            assert page.locator(selector).bounding_box()["height"] >= 44
        page.fill("[data-daily-note]", "仅适用于本次核对")
        status = 201
        page.click("[data-daily-refresh]")
        page.locator(".bf-confirm [data-bf-ok]").click()
        page.wait_for_function("document.querySelector('[data-daily-run]').value === '201'")
        assert not page.input_value("[data-daily-note]")
        page.locator(".bf-confirm").wait_for(state="detached")
        page.fill("[data-daily-note]", "不可转给另一业务日")
        status = 502
        original = page.input_value("[data-daily-date]")
        page.fill("[data-daily-date]", "2024-02-01")
        page.locator(".bf-confirm").get_by_text("取消", exact=True).click()
        page.locator(".bf-confirm").wait_for(state="detached")
        assert page.input_value("[data-daily-date]") == original
        assert page.input_value("[data-daily-note]") == "不可转给另一业务日"
        page.fill("[data-daily-date]", "2024-02-01")
        page.locator(".bf-confirm [data-bf-ok]").click()
        page.wait_for_selector("[data-daily-rows] td:has-text('读取失败')")
        assert not page.input_value("[data-daily-note]") and not page.inner_text("[data-daily-run]")
        assert page.is_disabled("[data-daily-add]") and not posts and not errors


def test_trial_to_ledger_keeps_period_focus_and_clears_failed_totals(browser):  # noqa: F811
    from urllib.parse import parse_qs, urlparse

    ctx, page, errors, posts, _ = _open(browser)
    with ctx:
        totals = dict(opening_debit="0", opening_credit="0", closing_debit="120", closing_credit="0",
                      period_debit="120", period_credit="0")
        trial = {"rows": [dict(totals, code="1002", name="银行存款", level=0)], "totals": totals, "balanced": True}
        page.route("**/finance/reports/trial-balance?*", lambda route: answer(route, trial))
        data = {"start_date": "2024-02-01", "end_date": "2024-02-29", "rows": [],
                "opening": {"balance": "0", "direction": "平"}, "closing": {"balance": "120", "direction": "借"},
                "totals": {"debit": "120", "credit": "0"}}
        page.route("**/finance/reports/ledger?*", lambda route: answer(route, data))
        page.goto("https://console.test/modules/finance?book_id=1&period=2024-02#trial")
        with page.expect_request("**/finance/reports/ledger?*") as req:
            page.locator("[data-trial-rows]").get_by_text("1002 银行存款").click()
        assert parse_qs(urlparse(req.value.url).query) == {
            "account": ["1002"], "start": ["2024-02-01"], "end": ["2024-02-29"]}
        page.locator("[data-ledger-rows]").get_by_text("本期合计 / 期末余额").wait_for()
        page.click("[data-ledger-back]")
        page.wait_for_selector("[data-trial-rows] button:focus")
        assert "120.00" in page.inner_text("[data-trial-totals]")
        page.route("**/finance/reports/trial-balance?*", lambda route: route.fulfill(status=502, json={"ok": False}))
        page.click("[data-trial-refresh]")
        page.locator("[data-trial-rows]").get_by_text("读取失败", exact=False).wait_for()
        assert page.is_hidden("[data-trial-balanced]") and not page.inner_text("[data-trial-totals]")
        assert not errors and not posts
