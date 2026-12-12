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
        page.click("button:has-text('查看资产变动')")
        page.wait_for_selector("[data-change-id='21']")
        assert page.get_attribute("#finance-tab-assets", "aria-selected") == "true"
        page.click("[data-asset-view=cards]")
        page.wait_for_selector("[data-asset-rows] td:has-text('示例货车')")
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
        page.click("#finance-tab-statements")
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
        page.click("#finance-tab-statements")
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
        page.click("#finance-tab-daily")
        page.wait_for_selector("[data-daily-rows] td:has-text('尚未导入')")
        assert not page.is_visible("[data-daily-alert]") and not errors and not posts
