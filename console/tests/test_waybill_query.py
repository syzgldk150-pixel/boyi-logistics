import io
import unittest
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from jinja2 import Environment, FileSystemLoader, select_autoescape

from app import LocalDocFlowApp
from database import DocumentRepository, WAYBILL_SOURCE_LABELS, WAYBILL_STATUS_LABELS, WAYBILL_STATUS_TONES


class _RenderHandler:
    def __init__(self, *, admin=False, list_read=False):
        self.wfile = io.BytesIO()
        self.headers = {"X-Requested-With": "WaybillAjaxSearch"} if list_read else {}
        if admin:
            self.current_admin_user = {"id": 1, "username": "fixture-admin"}
        self.status = None
        self.sent_headers = []

    def send_response(self, status):
        self.status = status

    def send_header(self, name, value):
        self.sent_headers.append((name, value))

    def end_headers(self):
        pass


def test_platform_page_load_waits_for_live_query_instead_of_stored_rows():
    repository = _WaybillRepo()
    app = _build_waybill_app(repository)
    handler = _RenderHandler(admin=True)
    app._agent_request = lambda *_args, **_kwargs: unittest.TestCase().fail("GET must not call Agent")
    app._render_waybills(handler, {"source": ["yunda"], "date_from": ["2026-09-08"], "date_to": ["2026-09-08"]})
    html = handler.wfile.getvalue().decode("utf-8")
    assert repository.calls == []
    assert "data-waybill-ajax-panel data-waybill-live-pending" in html and "正在查询原平台最新数据" in html


def test_list_read_after_live_query_reads_exactly_that_range():
    repository = _WaybillRepo()
    app = _build_waybill_app(repository)
    handler = _RenderHandler(admin=True, list_read=True)
    app._agent_request = lambda *_args, **_kwargs: unittest.TestCase().fail("list read must not call Agent")
    app._render_waybills(handler, {"source": ["yunda"], "date_from": ["2026-09-08"], "date_to": ["2026-09-08"]})
    assert len(repository.calls) == 1
    assert "data-waybill-ajax-panel data-waybill-live-pending" not in handler.wfile.getvalue().decode("utf-8")
    assert app._waybill_source_refresh_plan(handler, repository.calls[0]["filters"]) == (
        {"source": "yunda", "date_from": "2026-09-08", "date_to": "2026-09-08"}, [])


def test_basic_auth_cannot_query_platforms_and_sees_no_stored_platform_rows():
    repository = _WaybillRepo()
    app = _build_waybill_app(repository)
    handler = _RenderHandler(list_read=True)
    handler.current_admin_user = {"id": 1, "username": "fixture", "is_legacy_basic_auth": True}
    app._agent_request = lambda *_args, **_kwargs: unittest.TestCase().fail("GET must not call Agent")
    app._render_waybills(handler, {"source": ["yunda"], "date_from": ["2026-09-08"]})
    assert "查询原平台需要已登录的管理员会话" in handler.wfile.getvalue().decode("utf-8")
    assert repository.calls == []


class _PostHandler(_RenderHandler):
    def __init__(self, values):
        super().__init__()
        from urllib.parse import urlencode

        body = urlencode(values).encode("utf-8")
        self.headers = {"Content-Length": str(len(body))}
        self.rfile = io.BytesIO(body)


class _WaybillRepo:
    def __init__(self, result=None):
        self.calls = []
        self.result = result or {
            "rows": [],
            "summary": {
                "total": 0,
                "manual_count": 0,
                "ocr_count": 0,
                "fee_total": "0.00",
                "opening_cost_total": "0.00",
                "insurance_total": "0.00",
                "cod_total": "0.00",
                "pickup_payment_total": "0.00",
                "invalid_money_count": 0,
                "latest_created_at": "",
                "latest_open_date": "",
            },
            "pagination": {
                "page": 1,
                "page_size": 50,
                "total": 0,
                "total_pages": 1,
                "offset": 0,
                "has_prev": False,
                "has_next": False,
            },
        }

    def search_waybills(self, filters, *, page, page_size, include_amounts=True):
        assert not include_amounts
        self.calls.append({"filters": dict(filters), "page": page, "page_size": page_size})
        return self.result

    def update_waybill_status(self, waybill_id, status, *, source=None):
        call = {"waybill_id": waybill_id, "status": status}
        if source is not None:
            call["source"] = source
        self.calls.append(call)
        return True


def _waybill_template_defaults():
    return {
        "current_url": "/waybills?q=00000001",
        "status_options": [
            {"value": "all", "label": "全部状态", "tone": "muted"},
            *[
                {"value": value, "label": label, "tone": WAYBILL_STATUS_TONES[value]}
                for value, label in WAYBILL_STATUS_LABELS.items()
            ],
        ],
        "source_options": [
            {"value": "all", "label": "全部来源"},
            *[
                {"value": value, "label": label}
                for value, label in WAYBILL_SOURCE_LABELS.items()
            ],
        ],
        "payment_options": ["", "现付", "寄付", "到付", "提付", "月结"],
        "delivery_options": ["", "送货", "自提", "派送"],
        "sort_options": [
            {"value": "open_date_desc", "label": "按开单日期倒序"},
            {"value": "open_date_asc", "label": "按开单日期正序"},
        ],
    }


def _build_waybill_app(repository):
    app = LocalDocFlowApp.__new__(LocalDocFlowApp)
    app.settings = SimpleNamespace(
        app_title="Test Console",
        agent_base_url="http://agent.test",
        agent_timeout_seconds=30,
    )
    app.repository = repository
    template_dir = Path(__file__).resolve().parents[1] / "templates"
    app.template_env = Environment(
        loader=FileSystemLoader(template_dir),
        autoescape=select_autoescape(["html", "xml"]),
    )
    return app


class WaybillQueryTemplateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        template_dir = Path(__file__).resolve().parents[1] / "templates"
        cls.env = Environment(
            loader=FileSystemLoader(template_dir),
            autoescape=select_autoescape(["html", "xml"]),
        )
        cls.template = cls.env.get_template("waybills.html")

    @staticmethod
    def _sample_row(**overrides):
        row = {
            "id": 1,
            "waybill_no": "00000001",
            "open_date": "2026/05/12",
            "created_at": "2026-05-12 10:00:00",
            "updated_at": "2026-05-12 10:00:00",
            "destination_site": "杭州余杭",
            "receiver_name": "王小明",
            "receiver_phone": "13812345678",
            "receiver_address": "浙江省杭州市余杭区",
            "sender_name": "李建国",
            "sender_phone": "13987654321",
            "sender_address": "湖南省邵阳市测试路8号",
            "goods_name_lines": "电子产品",
            "package_type_lines": "纸箱",
            "quantity_lines": "1件",
            "weight_volume": "2.50kg",
            "freight_fee": "20.00",
            "pickup_fee": "",
            "delivery_fee": "5.00",
            "transfer_fee": "",
            "payment_method": "到付",
            "delivery_method": "送货",
            "insurance_amount": "",
            "cod_amount": "4.00",
            "remark": "",
            "source": "manual",
            "source_label": "手工",
            "status": "in_transit",
            "status_label": "运输中",
            "status_tone": "info",
            "opening_cost": "20.00",
            "pickup_payment_amount": "4.00",
            "print_data_url": "/waybills/1/print-data?source=manual",
            "tracking_url": "/tracking?tracking_number=00000001",
        }
        row.update(overrides)
        return row

    def _render_page(self, row):
        return self.template.render(
            app_title="Test Console",
            filters={
                "q": "00000001",
                "date_from": "2026/05/12",
                "date_to": "2026/05/13",
                "status": "in_transit",
                "source": "all",
                "payment_method": "",
                "delivery_method": "",
                "sort": "open_date_desc",
            },
            rows=[row],
            summary={
                "total": 1,
                "manual_count": 1,
                "ocr_count": 0,
                "fee_total": "25.00",
                "opening_cost_total": "20.00",
                "insurance_total": "0.00",
                "cod_total": "4.00",
                "pickup_payment_total": "4.00",
                "invalid_money_count": 0,
                "latest_created_at": "2026-05-12 10:00:00",
                "latest_open_date": "2026/05/12",
            },
            pagination={
                "page": 1,
                "page_size": 50,
                "total": 1,
                "total_pages": 1,
                "offset": 0,
                "has_prev": False,
                "has_next": False,
            },
            prev_url="",
            next_url="",
            db_error="",
            message="",
            message_kind="info",
            **_waybill_template_defaults(),
        )

    def test_calendar_selected_days_use_the_styled_class_names(self):
        source = (Path(__file__).resolve().parents[1] / "templates" / "waybills.html").read_text(encoding="utf-8")
        # The script and stylesheet must agree, otherwise picked days show no selection.
        self.assertIn(".waybill-calendar-day.is-start, .waybill-calendar-day.is-end", source)
        self.assertIn('button.classList.toggle("is-start", isStart)', source)
        self.assertIn('button.classList.toggle("is-end", isEnd)', source)
        self.assertNotIn("is-range-start", source)

    def test_template_renders_search_summary_and_table(self):
        html = self._render_page(self._sample_row())

        self.assertIn("湖南省邵阳市测试路8号", html)
        self.assertIn("共 1 条", html)
        self.assertIn("00000001", html)
        self.assertIn("data-date-range-picker", html)
        self.assertIn('type="hidden" name="date_from"', html)
        self.assertIn("data-calendar-grid", html)
        self.assertIn('data-date-quick-range="today"', html)
        self.assertIn('data-date-quick-range="yesterday"', html)
        self.assertIn('data-date-quick-range="month"', html)
        self.assertIn("昨天", html)
        self.assertIn('data-date-quick-range="last7"', html)
        self.assertIn('data-date-quick-range="last-month"', html)
        self.assertIn("这个月", html)
        self.assertNotIn("3天</button>", html)
        self.assertIn("BoyiDateRange?.bindMonthWheel(popover", html)
        self.assertIn("commitRange(range[0], range[1]);", html)
        self.assertNotIn("waybill-summary-strip", html)
        self.assertIn("waybill-detail-dialog", html)
        self.assertIn("data-waybill-detail-template", html)
        self.assertIn("waybill-status-pill", html)
        self.assertNotIn('type="date" name="date_from"', html)
        self.assertIn("运单号 / 电话 / 收货人 / 发货人", html)
        self.assertIn("开单日期", html)
        # 博益开单详情只展示录单原有费用字段，不出现派生的开单成本/提付金额。
        self.assertNotIn("开单成本", html)
        self.assertNotIn("提付金额", html)
        self.assertIn("保价金额", html)
        self.assertIn("代收金额", html)
        self.assertIn("<dt>结算方式</dt><dd>到付</dd>", html)
        self.assertIn("¥4.00", html)
        self.assertIn("运输中", html)
        self.assertIn("更多筛选", html)
        self.assertIn("列设置", html)
        self.assertIn("作废运单", html)
        self.assertIn('data-print-data-url="/waybills/1/print-data?source=manual"', html)
        self.assertIn("/tracking?tracking_number=00000001", html)
        self.assertNotIn("waybill-filter-tools", html)
        self.assertNotIn("15天", html)
        self.assertNotIn("1个月", html)
        self.assertNotIn("运单号 / 客户 / 网点 / 地址", html)
        self.assertIn("修改运单", html)
        self.assertNotIn("付款状态", html)
        self.assertNotIn("内部备注", html)
        self.assertNotIn("费用合计", html)
        self.assertNotIn("导出当前页", html)

    def test_platform_detail_shows_single_recorded_cost_and_separate_payment_fields(self):
        html = self._render_page(self._sample_row(
            source="ronghui", source_label="融辉寄件", opening_cost="20.00", pickup_payment_amount="4.00",
            recorded_cost="20.00", to_pay_amount="4.00", cod_amount="25.00",
            print_data_url="/waybills/1/print-data?source=ronghui",
        ))

        self.assertEqual(1, html.count("<dt>录单成本</dt>"))
        self.assertRegex(html, r"<dt>到付款</dt><dd[^>]*>\s*¥4.00\s*</dd>")
        self.assertRegex(html, r"<dt>代收货款</dt><dd[^>]*>\s*¥25.00\s*</dd>")
        for label in ("开单成本", "中转费", "运费", "提付金额"):
            self.assertNotIn(f"<dt>{label}</dt>", html)

    def test_detail_opens_as_centered_modal_not_right_drawer(self):
        template_text = (Path(__file__).resolve().parents[1] / "templates" / "waybills.html").read_text(encoding="utf-8")

        self.assertIn("data-waybill-detail-dialog", template_text)
        self.assertIn('role="dialog"', template_text)
        self.assertNotIn("<aside class=\"waybill-detail-panel\"", template_text)
        self.assertNotIn("data-waybill-detail-panel", template_text)

    def test_selected_state_uses_page_accent_not_hardcoded_blue(self):
        template_text = (Path(__file__).resolve().parents[1] / "templates" / "waybills.html").read_text(encoding="utf-8")

        self.assertNotIn("#3b82f6", template_text)
        self.assertNotIn("#2563eb", template_text)
        self.assertNotIn("#dbeafe", template_text)

    def test_status_pill_prefers_scan_status_abbreviation(self):
        html = self.template.render(
            app_title="Test Console",
            filters={
                "q": "00000001",
                "date_from": "",
                "date_to": "",
                "status": "all",
                "source": "all",
                "payment_method": "",
                "delivery_method": "",
                "sort": "open_date_desc",
            },
            rows=[
                {
                    "id": 1,
                    "waybill_no": "00000001",
                    "open_date": "2026/05/12",
                    "created_at": "2026-05-12 10:00:00",
                    "receiver_name": "王小明",
                    "receiver_phone": "13812345678",
                    "receiver_address": "浙江省杭州市余杭区",
                    "sender_name": "李建国",
                    "sender_phone": "13987654321",
                    "goods_name_lines": "电子产品",
                    "package_type_lines": "纸箱",
                    "quantity_lines": "1件",
                    "weight_volume": "2.50kg",
                    "delivery_fee": "5.00",
                    "payment_method": "寄付",
                    "remark": "",
                    "source_label": "融辉寄件",
                    "status": "in_transit",
                    "status_label": "运输中",
                    "status_tone": "info",
                    "scan_status": "发件扫描",
                    "scan_status_short": "发件",
                    "opening_cost": "20.00",
                    "pickup_payment_amount": "0.00",
                    "print_data_url": "/waybills/1/print-data?source=manual",
                    "tracking_url": "/tracking?tracking_number=00000001",
                }
            ],
            summary={
                "total": 1,
                "manual_count": 0,
                "ocr_count": 0,
                "fee_total": "20.00",
                "opening_cost_total": "20.00",
                "insurance_total": "0.00",
                "cod_total": "0.00",
                "pickup_payment_total": "0.00",
                "invalid_money_count": 0,
                "latest_created_at": "2026-05-12 10:00:00",
                "latest_open_date": "2026/05/12",
            },
            pagination={
                "page": 1,
                "page_size": 50,
                "total": 1,
                "total_pages": 1,
                "offset": 0,
                "has_prev": False,
                "has_next": False,
            },
            prev_url="",
            next_url="",
            db_error="",
            message="",
            message_kind="info",
            **_waybill_template_defaults(),
        )

        self.assertIn(">发件</span>", html)
        self.assertIn('title="发件扫描"', html)
        self.assertNotIn(">运输中</span>", html)


class WaybillQueryAjaxTemplateTests(unittest.TestCase):
    def test_template_wires_ajax_search_panel(self):
        template_dir = Path(__file__).resolve().parents[1] / "templates"
        template = Environment(
            loader=FileSystemLoader(template_dir),
            autoescape=select_autoescape(["html", "xml"]),
        ).get_template("waybills.html")
        html = template.render(
            app_title="Test Console",
            filters={
                "q": "",
                "date_from": "",
                "date_to": "",
                "status": "all",
                "source": "all",
                "payment_method": "",
                "delivery_method": "",
                "sort": "open_date_desc",
            },
            rows=[],
            summary={
                "total": 0,
                "manual_count": 0,
                "ocr_count": 0,
                "fee_total": "0.00",
                "opening_cost_total": "0.00",
                "insurance_total": "0.00",
                "cod_total": "0.00",
                "pickup_payment_total": "0.00",
                "invalid_money_count": 0,
                "latest_created_at": "",
                "latest_open_date": "",
            },
            pagination={
                "page": 1,
                "page_size": 50,
                "total": 0,
                "total_pages": 1,
                "offset": 0,
                "has_prev": False,
                "has_next": False,
            },
            prev_url="",
            next_url="",
            db_error="",
            message="",
            message_kind="info",
            **_waybill_template_defaults(),
        )

        self.assertIn("data-waybill-ajax-panel", html)
        self.assertIn("data-waybill-filter-form", html)
        self.assertIn("WaybillAjaxSearch", html)
        self.assertIn("fetch(url.href", html)


class WaybillQueryRenderTests(unittest.TestCase):
    def test_empty_filter_page_does_not_query_all_waybills(self):
        repository = _WaybillRepo()
        app = _build_waybill_app(repository)
        handler = _RenderHandler()

        app._render_waybills(handler, {})

        self.assertEqual([], repository.calls)
        self.assertEqual(200, handler.status)
        html = handler.wfile.getvalue().decode("utf-8")
        self.assertNotIn("waybill-summary-strip", html)

    def test_empty_filter_page_defaults_date_inputs_to_today_without_querying(self):
        repository = _WaybillRepo()
        app = _build_waybill_app(repository)
        handler = _RenderHandler()

        with patch("console.services.waybills_receipts.datetime") as mocked_datetime:
            mocked_datetime.now.return_value = datetime(2026, 6, 22, 9, 30, 0)
            app._render_waybills(handler, {})

        self.assertEqual([], repository.calls)
        html = handler.wfile.getvalue().decode("utf-8")
        self.assertIn('name="date_from" value="2026-06-22"', html)
        self.assertIn('name="date_to" value="2026-06-22"', html)

    def test_date_range_list_read_queries_that_range_without_agent(self):
        repository = _WaybillRepo()
        app = _build_waybill_app(repository)
        handler = _RenderHandler(admin=True, list_read=True)
        app._agent_request = lambda *args, **kwargs: self.fail("waybill GET must not call Agent")

        app._render_waybills(
            handler,
            {"date_from": ["2026-05-12"], "date_to": ["2026-05-13"], "source": ["all"], "page_size": ["50"]},
        )

        self.assertEqual(1, len(repository.calls))
        self.assertEqual("2026/05/12", repository.calls[0]["filters"]["date_from"])
        self.assertEqual("2026/05/13", repository.calls[0]["filters"]["date_to"])

    def test_keyword_without_date_searches_every_date_without_platform_query(self):
        for list_read in (True, False):
            with self.subTest(list_read=list_read):
                self._assert_keyword_searches_every_date(list_read)

    def _assert_keyword_searches_every_date(self, list_read):
        repository = _WaybillRepo()
        app = _build_waybill_app(repository)
        handler = _RenderHandler(admin=True, list_read=list_read)
        app._agent_request = lambda *args, **kwargs: self.fail("keyword search must not call Agent")

        with patch.object(type(app), "_waybill_default_date", staticmethod(lambda: "2026/06/22")):
            app._render_waybills(
                handler,
                {
                    "q": ["2003441361"],
                    "page_size": ["50"],
                    "source": ["yunda"],
                    "payment_method": ["到付"],
                    "delivery_method": ["送货"],
                },
            )

        self.assertEqual(1, len(repository.calls))
        self.assertNotIn("data-waybill-ajax-panel data-waybill-live-pending", handler.wfile.getvalue().decode("utf-8"))
        self.assertEqual(
            {
                "q": "2003441361",
                "date_from": "",
                "date_to": "",
                "status": "all",
                "source": "yunda",
                "payment_method": "到付",
                "delivery_method": "送货",
                "sort": "open_date_desc",
            },
            repository.calls[0]["filters"],
        )
        self.assertEqual(1, repository.calls[0]["page"])
        self.assertEqual(50, repository.calls[0]["page_size"])

    def test_keyword_with_date_range_is_filtered_within_that_range(self):
        # 2026-11-23: the page's date applies to a keyword like every other filter.
        repository = _WaybillRepo()
        app = _build_waybill_app(repository)
        query = {"q": ["2003441361"], "date_from": ["2026-06-20"], "date_to": ["2026-06-22"],
                 "page_size": ["50"], "source": ["yunda"]}

        page_load = _RenderHandler(admin=True, list_read=False)
        app._render_waybills(page_load, dict(query))
        self.assertEqual([], repository.calls)
        self.assertIn("data-waybill-live-pending", page_load.wfile.getvalue().decode("utf-8"))

        app._render_waybills(_RenderHandler(admin=True, list_read=True), dict(query))
        self.assertEqual(1, len(repository.calls))
        filters = repository.calls[0]["filters"]
        self.assertEqual(("2003441361", "2026/06/20", "2026/06/22"),
                         (filters["q"], filters["date_from"], filters["date_to"]))

    def test_sort_param_does_not_query_by_itself(self):
        repository = _WaybillRepo()
        app = _build_waybill_app(repository)
        handler = _RenderHandler()

        app._render_waybills(
            handler,
            {
                "sort": ["open_date_asc"],
            },
        )

        self.assertEqual([], repository.calls)
        self.assertEqual(200, handler.status)

    def test_status_filter_queries_waybills(self):
        repository = _WaybillRepo()
        app = _build_waybill_app(repository)

        app._render_waybills(_RenderHandler(admin=True, list_read=True), {"status": ["signed"]})

        self.assertEqual(1, len(repository.calls))
        self.assertEqual("signed", repository.calls[0]["filters"]["status"])

    def test_source_filter_does_not_refresh_selected_provider_from_get(self):
        repository = _WaybillRepo()
        app = _build_waybill_app(repository)
        handler = _RenderHandler()
        agent_calls = []

        def fake_agent_request(method, endpoint, *, payload=None, timeout=None):
            agent_calls.append(endpoint)
            self.fail("GET must remain read-only")

        app._agent_request = fake_agent_request

        app._render_waybills(
            handler,
            {
                "date_from": ["2026-05-12"],
                "date_to": ["2026-05-12"],
                "source": ["yunda"],
            },
        )

        self.assertEqual([], agent_calls)

    def test_manual_source_does_not_call_external_refresh(self):
        repository = _WaybillRepo()
        app = _build_waybill_app(repository)
        handler = _RenderHandler()
        app._agent_request = lambda *args, **kwargs: self.fail("manual source should not refresh external providers")

        app._render_waybills(
            handler,
            {
                "date_from": ["2026-05-12"],
                "date_to": ["2026-05-12"],
                "source": ["manual"],
            },
        )

        self.assertEqual(1, len(repository.calls))

    def test_long_date_range_is_refused_without_showing_stored_rows(self):
        repository = _WaybillRepo()
        app = _build_waybill_app(repository)
        handler = _RenderHandler(admin=True, list_read=True)
        app._agent_request = lambda *args, **kwargs: self.fail("long date range must not reach providers")

        app._render_waybills(handler, {"date_from": ["2026-05-01"], "date_to": ["2026-06-15"]})

        self.assertEqual([], repository.calls)
        self.assertIn("最多按 31 天", handler.wfile.getvalue().decode("utf-8"))

    def test_page_render_never_calls_agent(self):
        repository = _WaybillRepo()
        app = _build_waybill_app(repository)
        app._agent_request = lambda *args, **kwargs: self.fail("GET must not call Agent")
        for handler in (_RenderHandler(admin=True), _RenderHandler(admin=True, list_read=True)):
            app._render_waybills(handler, {"date_from": ["2026-05-12"], "date_to": ["2026-05-12"], "source": ["ronghui"]})
        self.assertEqual(1, len(repository.calls))

    def test_keyword_where_only_searches_allowed_identity_fields(self):
        repository = DocumentRepository.__new__(DocumentRepository)
        repository.placeholder = "%s"

        where_sql, params = repository._build_waybill_search_where({"q": "王小明"})

        self.assertIn("waybill_no LIKE", where_sql)
        self.assertIn("receiver_name LIKE", where_sql)
        self.assertIn("receiver_phone LIKE", where_sql)
        self.assertIn("sender_name LIKE", where_sql)
        self.assertIn("sender_phone LIKE", where_sql)
        self.assertNotIn("destination_site LIKE", where_sql)
        self.assertNotIn("receiver_address LIKE", where_sql)
        self.assertNotIn("goods_name_lines LIKE", where_sql)
        self.assertEqual(["%王小明%"] * 5, params)

    def test_where_filters_status_source_payment_and_delivery(self):
        repository = DocumentRepository.__new__(DocumentRepository)
        repository.placeholder = "%s"

        where_sql, params = repository._build_waybill_search_where(
            {
                "status": "signed",
                "source": "ronghui",
                "payment_method": "到付",
                "delivery_method": "送货",
            }
        )

        self.assertIn("status = %s", where_sql)
        self.assertIn("source = %s", where_sql)
        self.assertIn("payment_method = %s", where_sql)
        self.assertIn("delivery_method = %s", where_sql)
        self.assertEqual(["signed", "ronghui", "到付", "送货"], params)

    def test_where_normalizes_waybill_date_bounds_to_iso(self):
        repository = DocumentRepository.__new__(DocumentRepository)
        repository.placeholder = "%s"

        where_sql, params = repository._build_waybill_search_where(
            {"date_from": "2026/06/22", "date_to": "2026/06/22"}
        )

        self.assertIn("open_date >= %s", where_sql)
        self.assertIn("open_date <= %s", where_sql)
        self.assertEqual(["2026-06-22", "2026-06-22"], params)

    def test_order_clause_is_allowlisted(self):
        repository = DocumentRepository.__new__(DocumentRepository)

        self.assertEqual("open_date ASC, created_at ASC, source ASC, id ASC", repository._waybill_order_clause({"sort": "open_date_asc"}))
        self.assertEqual("open_date DESC, created_at DESC, source DESC, id DESC", repository._waybill_order_clause({"sort": "DROP TABLE"}))

    def test_boyi_cancellation_uses_dedicated_storage(self):
        repository = _WaybillRepo()
        app = _build_waybill_app(repository)
        app._handle_waybill_status_update(_PostHandler({"status": "cancelled", "source": "manual"}), 12)
        self.assertEqual([{"waybill_id": 12, "status": "cancelled", "source": "manual"}], repository.calls)

    def test_waybill_status_update_redirects_to_current_query(self):
        repository = _WaybillRepo()
        app = _build_waybill_app(repository)
        handler = _PostHandler(
            {
                "status": "cancelled",
                "source": "manual",
                "return_to": "/waybills?q=R001&status=in_transit",
            }
        )

        app._handle_waybill_status_update(handler, 12)

        self.assertEqual(303, handler.status)
        self.assertIn(
            ("Location", "/waybills?q=R001&status=in_transit&message=%E8%BF%90%E5%8D%95%E5%B7%B2%E4%BD%9C%E5%BA%9F%E3%80%82&kind=success"),
            handler.sent_headers,
        )
        self.assertIn({"waybill_id": 12, "status": "cancelled", "source": "manual"}, repository.calls)

    def test_platform_waybills_cannot_be_cancelled(self):
        for source in ("ronghui", "yunda"):
            repository = _WaybillRepo()
            app = _build_waybill_app(repository)
            handler = _PostHandler({"status": "cancelled", "source": source})
            app._handle_waybill_status_update(handler, 12)
            self.assertEqual(303, handler.status)
            self.assertEqual([], repository.calls)
            location = dict(handler.sent_headers)["Location"]
            self.assertIn("kind=warning", location)


class WaybillQuerySummaryTests(unittest.TestCase):
    def test_summary_uses_source_specific_cost_and_pickup_payment_totals(self):
        repository = DocumentRepository.__new__(DocumentRepository)

        summary = repository._build_waybill_search_summary(
            [
                {
                    "source": "ronghui",
                    "created_at": "2026-05-12 10:00:00",
                    "open_date": "2026/05/12",
                    "freight_fee": "20",
                    "recorded_cost": "20",
                    "to_pay_amount": "8",
                    "transfer_fee": "500",
                    "payment_method": "到付",
                    "cod_amount": "8",
                },
                {
                    "source": "yunda",
                    "created_at": "2026-05-13 10:00:00",
                    "open_date": "2026/05/13",
                    "freight_fee": "115",
                    "recorded_cost": "81.85",
                    "to_pay_amount": "115",
                    "transfer_fee": "81.85",
                    "payment_method": "到付",
                    "cod_amount": "",
                },
                {
                    "source": "manual",
                    "created_at": "2026-05-14 10:00:00",
                    "open_date": "2026/05/14",
                    "freight_fee": "2.335",
                    "transfer_fee": "",
                    "payment_method": "寄付",
                    "cod_amount": "invalid",
                },
                {
                    "source": "ocr",
                    "created_at": "2026-05-15 10:00:00",
                    "open_date": "2026/05/15",
                    "freight_fee": "bad",
                    "transfer_fee": "",
                    "payment_method": "",
                    "cod_amount": "",
                },
            ],
            total=4,
        )

        self.assertEqual(4, summary["total"])
        self.assertEqual(1, summary["manual_count"])
        self.assertEqual(1, summary["ocr_count"])
        self.assertEqual("", summary["opening_cost_total"])
        self.assertEqual("", summary["fee_total"])
        self.assertEqual("123.00", summary["pickup_payment_total"])
        self.assertEqual("123.00", summary["cod_total"])
        self.assertEqual("0.00", summary["insurance_total"])
        self.assertEqual(1, summary["invalid_money_count"])

    def test_row_to_waybill_adds_display_amounts(self):
        repository = DocumentRepository.__new__(DocumentRepository)

        row = repository._row_to_waybill(
            {
                "id": 9,
                "source": "yunda",
                "waybill_no": "978284775",
                "created_at": "2026-05-15 10:00:00",
                "updated_at": "2026-05-15 10:00:00",
                "freight_fee": "115.00",
                "transfer_fee": "81.85",
                "recorded_cost": "82.35",
                "to_pay_amount": "15.00",
                "payment_method": "到付",
                "cod_amount": "",
                "status": "signed",
            }
        )

        self.assertEqual("韵达寄件", row["source_label"])
        self.assertEqual("已签收", row["status_label"])
        self.assertEqual("82.35", row["opening_cost"])
        self.assertEqual("15.00", row["pickup_payment_amount"])

    def test_missing_platform_cost_does_not_fall_back_to_old_fee(self):
        repository = DocumentRepository.__new__(DocumentRepository)
        for value in (None, "", "bad", "NaN", "Infinity"):
            row = repository._row_to_waybill({
                "source": "yunda", "freight_fee": "100", "transfer_fee": "200",
                "recorded_cost": value, "payment_method": "到付", "cod_amount": "300",
            })
            self.assertEqual("", row["opening_cost"])
            self.assertEqual("", row["pickup_payment_amount"])

    def test_verified_zero_cost_is_preserved(self):
        repository = DocumentRepository.__new__(DocumentRepository)
        row = repository._row_to_waybill({"source": "ronghui", "recorded_cost": 0})
        self.assertEqual("0.00", row["opening_cost"])

    def test_row_to_waybill_adds_scan_status_abbreviation(self):
        repository = DocumentRepository.__new__(DocumentRepository)

        row = repository._row_to_waybill(
            {
                "id": 10,
                "source": "ronghui",
                "waybill_no": "R0001",
                "created_at": "2026-05-15 10:00:00",
                "updated_at": "2026-05-15 10:00:00",
                "freight_fee": "20.00",
                "transfer_fee": "",
                "payment_method": "寄付",
                "cod_amount": "",
                "status": "in_transit",
                "scan_status": "发件扫描",
            }
        )

        self.assertEqual("发件", row["scan_status_short"])
        self.assertEqual("发件扫描", row["scan_status"])


if __name__ == "__main__":
    unittest.main()
