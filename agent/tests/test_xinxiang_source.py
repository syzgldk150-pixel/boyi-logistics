"""新湘对账的韵达只读链路。仅替换 HTTP 会话，执行实际分页、详情匹配和字段映射。"""

import json

import pytest
import requests

from agent import xinxiang_reconciliation as source
from agent.tms_runtime.errors import TMSAuthStateError
from agent.tms_runtime.scripts import yunda_send_waybills as yunda
from shared.xinxiang_reconciliation import COLUMNS, PICKERS, build_statement

DAY = "2026-01-08"
SPECIAL_EDITOR = yunda.SPECIAL_LINE_LIST_URL.rsplit("/", 1)[0] + "/renderer.html"


def _row(code, picker=PICKERS[0]):
    row = {
        "Logistics_Id": code, "Mail_Date": f"{DAY} 12:34:56", "Created_Dot_Code": "TEST-DOT",
        "Item_Name": "测试配件", "Packing_Type": "纸箱", "Shipping_Methods": "180",
        "Item_Total_Number": 2, "Settlement_Total_Number": "10.5", "Gross_Weight": "90",
        "Payment_Type": "103", "Total_Cost_Money": "*", "Total_Money": "999.00",
        "Freight": "888.00", "Sender_Mobile": "***", "Buyer_Mobile": "***",
    }
    if picker is not None:
        row["Package_By_Code"] = picker
    return row


def _editor(code, picker, cost="5.00"):
    return {"Logistics_Id": code, "Package_By_Code": "0001", "Package_By_Name": picker, "price": {"Total": cost}}


def _response(payload, status=200):
    result = requests.Response()
    result.status_code = status
    result.headers["content-type"] = "application/json"
    result._content = json.dumps(payload).encode("utf-8")
    return result


class YundaSession:
    def __init__(self):
        self.grids = {yunda.SEND_LIST_URL: [], yunda.SPECIAL_LINE_LIST_URL: []}
        self.editors = {}
        self.pages = {}
        self.requests = []
        self.failures = {}
        self.contact = {
            "Sender_Name": "测试寄方", "Sender_Mobile": "000001",
            "Buyer_Name": "测试收方", "Buyer_Phone": "000002",
        }

    def post(self, url, *, data, headers, timeout, allow_redirects):
        self.requests.append((url, data))
        assert not allow_redirects and 0 < timeout <= 30
        if url in self.failures:
            problem = self.failures[url]
            if isinstance(problem, Exception):
                raise problem
            return problem
        if url in self.grids:
            assert data["start_date"] == data["end_date"] == DAY
            assert data["start_time"] == "00:00:00" and data["end_time"] == "23:59:59"
            assert data["rows"] == 100
            if url == yunda.SPECIAL_LINE_LIST_URL:
                assert data["SendType"] == "1"
            grid = self.grids[url]
            offset = (data["page"] - 1) * data["rows"]
            page = {"rows": grid[offset:offset + data["rows"]], "total": len(grid)}
            return _response(self.pages.get((url, data["page"]), page))
        if url in {yunda.SEND_RENDERER_URL, SPECIAL_EDITOR}:
            special = url == SPECIAL_EDITOR
            assert headers["Referer"] == (yunda.SPECIAL_LINE_INDEX_URL if special else yunda.SEND_INDEX_URL)
            assert data["createDotCode"] == "TEST-DOT"
            return _response(self.editors[data["LogisticsId"]])
        if url == yunda.MAIL_LIST_URL:
            ids = data["Ids[]"]
            codes = ids if isinstance(ids, list) else [ids]
            assert data["history"] == "extra" and len(codes) <= 5
            # No scan status or signature data is needed to settle a shipment.
            return _response({"data": {
                code: {"logistics": {"Logistics_Id": code, "COD": "11.50", "Collection_Money": "250"}}
                for code in reversed(codes)
            }})
        if url == yunda.ORIGINAL_DATA_URL:
            assert data["Logistics_Id"] in self.editors
            return _response({"data": self.contact})
        pytest.fail("Unexpected request outside the Yunda read-only query")

    def forms(self, url):
        return [data for endpoint, data in self.requests if endpoint == url]


def _read(session):
    return source.query_xinxiang_day(DAY, session=session)


def test_ordinary_and_special_have_distinct_picker_and_recorded_cost_sources():
    session = YundaSession()
    session.grids[yunda.SEND_LIST_URL] = [_row("NORMAL"), _row("EXCLUDED", "其他人员")]
    session.grids[yunda.SPECIAL_LINE_LIST_URL] = [_row("FILL", None), _row("FILL-OTHER", None)]
    session.editors = {
        "NORMAL": _editor("NORMAL", PICKERS[0], "18.25"),
        "FILL": _editor("FILL", PICKERS[1], 0),
        "FILL-OTHER": _editor("FILL-OTHER", "其他人员"),
    }
    result = _read(session)
    assert result["date"] == DAY and result["errors"] == []
    normal, special = result["rows"]
    assert tuple(normal) == tuple(special) == COLUMNS
    assert tuple(normal.values()) == (
        "NORMAL", "测试寄方", "000001", "测试收方", "000002", "测试配件", "纸箱", "派送",
        "2", "10.5", "18.25", "到付", "11.50", DAY, PICKERS[0],
    )
    assert (special["取件员"], special["运单编号"], special["录单运费"]) == (PICKERS[1], "FILL", "0")
    assert [form["LogisticsId"] for form in session.forms(yunda.SEND_RENDERER_URL)] == ["NORMAL"]
    assert [form["LogisticsId"] for form in session.forms(SPECIAL_EDITOR)] == ["FILL", "FILL-OTHER"]
    assert [form["Logistics_Id"] for form in session.forms(yunda.ORIGINAL_DATA_URL)] == ["NORMAL", "FILL"]
    assert build_statement(result["rows"], start=DAY, end=DAY)["summary"]["total"] == "23.68"


def test_complete_pagination_filters_before_contact_reads_and_accepts_zero_fill_rows():
    session = YundaSession()
    skipped = [_row(f"SKIP-{i}", "其他人员") for i in range(100)]
    session.editors = {f"TARGET-{i}": _editor(f"TARGET-{i}", PICKERS[0]) for i in range(6)}
    session.grids[yunda.SEND_LIST_URL] = skipped + [_row(code) for code in session.editors]
    result = _read(session)
    assert not result["errors"]
    assert [r["运单编号"] for r in result["rows"]] == list(session.editors)
    assert [form["page"] for form in session.forms(yunda.SEND_LIST_URL)] == [1, 2]
    assert len(session.forms(yunda.SPECIAL_LINE_LIST_URL)) == 1
    assert [form["Ids[]"] for form in session.forms(yunda.MAIL_LIST_URL)] == [
        list(session.editors)[:5], "TARGET-5",
    ]


@pytest.mark.parametrize("bad_page", [
    {"rows": [], "total": 101},
    {"rows": [_row("ROW-0")], "total": 101},
    {"rows": [_row("ROW-100")], "total": 102},
    {"rows": [_row("ROW-100")]},
])
def test_incomplete_repeated_or_changed_page_never_becomes_a_partial_bill(bad_page):
    session = YundaSession()
    session.grids[yunda.SEND_LIST_URL] = [_row(f"ROW-{i}") for i in range(101)]
    session.pages[yunda.SEND_LIST_URL, 2] = bad_page
    session.grids[yunda.SPECIAL_LINE_LIST_URL] = [_row("FILL", None)]
    session.editors["FILL"] = _editor("FILL", PICKERS[1])
    result = _read(session)
    assert [r["运单编号"] for r in result["rows"]] == ["FILL"]
    assert result["errors"] and "寄件运单" in result["errors"][0]
    statement = build_statement(result["rows"], start=DAY, end=DAY, errors=result["errors"])
    assert statement["status"] == "incomplete" and statement["summary"] is None


@pytest.mark.parametrize("special", [False, True])
@pytest.mark.parametrize("issue", ["unknown_picker", "masked", "bad_id", "missing_cost", "nonfinite", "mismatch"])
def test_details_must_identify_the_picker_waybill_and_own_cost(special, issue):
    session = YundaSession()
    row = _row("TEST", None if special else PICKERS[0])
    editor = _editor("TEST", PICKERS[0])
    row["Total_Cost_Money"] = "5"
    if issue == "unknown_picker":
        editor.pop("Package_By_Name")
    elif issue == "masked":
        editor["Package_By_Name"] = "**"
    elif issue == "bad_id":
        editor["Logistics_Id"] = "ANOTHER"
    elif issue == "missing_cost":
        editor.pop("price")
    elif issue == "nonfinite":
        editor["price"]["Total"] = "NaN"
    elif issue == "mismatch":
        row["Total_Cost_Money"] = "7.00"
    session.grids[yunda.SPECIAL_LINE_LIST_URL if special else yunda.SEND_LIST_URL] = [row]
    session.editors["TEST"] = editor
    result = _read(session)
    assert not result["rows"] and result["errors"]
    assert ("寄件填仓" if special else "寄件运单") in result["errors"][0]
    assert not session.forms(yunda.ORIGINAL_DATA_URL)


@pytest.mark.parametrize("listed", [None, "10001", "   ", PICKERS[1]])
def test_ordinary_picker_must_be_a_name_and_match_the_editor(listed):
    session = YundaSession()
    session.grids[yunda.SEND_LIST_URL] = [_row("NORMAL", listed)]
    session.editors["NORMAL"] = _editor("NORMAL", PICKERS[0])
    result = _read(session)
    assert not result["rows"] and "取件员" in result["errors"][0]


@pytest.mark.parametrize("endpoint", [yunda.SEND_LIST_URL, SPECIAL_EDITOR, yunda.ORIGINAL_DATA_URL])
def test_auth_failure_is_never_an_empty_bill(endpoint):
    session = YundaSession()
    session.grids[yunda.SPECIAL_LINE_LIST_URL] = [_row("FILL", None)]
    session.editors["FILL"] = _editor("FILL", PICKERS[1])
    session.failures[endpoint] = _response({}, status=401)
    with pytest.raises(TMSAuthStateError):
        _read(session)


def test_errors_do_not_echo_platform_payload_and_a_timeout_stops_the_day():
    session = YundaSession()
    assert _read(session) == {"date": DAY, "rows": [], "errors": []}
    session.failures[yunda.SEND_LIST_URL] = requests.Timeout("synthetic detail not to display")
    session.requests.clear()
    result = _read(session)
    assert not result["rows"] and "超时" in result["errors"][0]
    assert "synthetic" not in str(result["errors"])
    assert not session.forms(yunda.SPECIAL_LINE_LIST_URL)


def test_missing_contact_or_wrong_date_cannot_enter_the_statement():
    session = YundaSession()
    session.grids[yunda.SEND_LIST_URL] = [_row("OUTSIDE") | {"Mail_Date": "2026-01-09"}, _row("MISSING")]
    session.editors["MISSING"] = _editor("MISSING", PICKERS[0])
    session.contact = {}
    result = _read(session)
    assert not result["rows"] and len(result["errors"]) == 2
    assert [form["LogisticsId"] for form in session.forms(yunda.SEND_RENDERER_URL)] == ["MISSING"]


def test_wrong_tracking_identity_is_not_used_even_after_an_individual_recheck():
    session = YundaSession()
    session.grids[yunda.SEND_LIST_URL] = [_row("EXPECTED")]
    session.editors["EXPECTED"] = _editor("EXPECTED", PICKERS[0])
    session.failures[yunda.MAIL_LIST_URL] = _response({
        "data": {"EXPECTED": {"logistics": {"Logistics_Id": "OTHER", "COD": "1234"}}},
    })
    result = _read(session)
    assert not result["rows"] and result["errors"]
    assert not session.forms(yunda.ORIGINAL_DATA_URL)


def test_daily_time_budget_expires_before_any_more_requests(monkeypatch):
    session = YundaSession()
    clock = iter((0, 10_000))
    monkeypatch.setattr(source, "monotonic", lambda: next(clock))
    result = _read(session)
    assert not session.requests and not result["rows"]
    assert "超时" in result["errors"][0]


@pytest.mark.parametrize("endpoint", [yunda.SEND_LIST_URL, yunda.SPECIAL_LINE_LIST_URL])
@pytest.mark.parametrize("flag", ["success", "ok"])
def test_rejected_grid_is_not_an_empty_source(endpoint, flag):
    session = YundaSession()
    session.failures[endpoint] = _response({flag: False, "rows": [], "total": 0})
    result = _read(session)
    assert not result["rows"] and result["errors"]


@pytest.mark.parametrize("payload", [
    {"success": False, "data": {"Sender_Name": "示例"}},
    {"message": "无权读取"},
    {"Logistics_Id": "ANOTHER", "Sender_Name": "示例"},
])
def test_rejected_or_unrelated_original_data_is_not_used(payload):
    session = YundaSession()
    session.grids[yunda.SEND_LIST_URL] = [_row("TEST")]
    session.editors["TEST"] = _editor("TEST", PICKERS[0])
    session.failures[yunda.ORIGINAL_DATA_URL] = _response(payload)
    result = _read(session)
    assert not result["rows"] and result["errors"]


def test_cross_source_number_with_different_ownership_is_blocked():
    session = YundaSession()
    session.grids[yunda.SEND_LIST_URL] = [_row("TEST", "其他人员")]
    session.grids[yunda.SPECIAL_LINE_LIST_URL] = [_row("TEST", None)]
    session.editors["TEST"] = _editor("TEST", PICKERS[1])
    result = _read(session)
    assert not result["rows"] and "取件员" in result["errors"][0]


@pytest.mark.parametrize("key,value", [("Item_Total_Number", "1,2"), ("Item_Total_Number", "5"),
                                        ("Settlement_Total_Number", "9.99"), ("COD", "1,2")])
def test_invalid_or_conflicting_quantities_are_not_billed(key, value):
    session = YundaSession()
    session.grids[yunda.SEND_LIST_URL] = [_row("TEST")]
    session.editors["TEST"] = _editor("TEST", PICKERS[0])
    session.failures[yunda.MAIL_LIST_URL] = _response({
        "data": {"TEST": {"logistics": {"Logistics_Id": "TEST", key: value}}},
    })
    result = _read(session)
    assert not result["rows"] and result["errors"]


def test_financial_capture_classifies_both_grids_before_merge(monkeypatch):
    from datetime import date
    from types import SimpleNamespace
    from agent.shipping_register import _collect
    from plugin_core_adapters.waybill_query import build_reviewed_provider_source
    from shared.waybill_source_coverage import WaybillSourceScope

    session = YundaSession()
    session.grids[yunda.SEND_LIST_URL] = [
        _row("REG", "测试取件员"), _row("XX"), _row("BOTH"), _row("EMPTY", "*"), _row("MIX", "测试取件员"),
        _row("CHANGED"),
    ]
    session.grids[yunda.SPECIAL_LINE_LIST_URL] = [_row(k, None) for k in ("SPECIAL", "BOTH", "MIX", "FILL")]
    session.editors = {k: _editor(k, PICKERS[0]) for k in ("XX", "BOTH", "SPECIAL", "MIX")}
    session.editors.update(FILL=_editor("FILL", "测试取件员"), CHANGED=_editor("CHANGED", PICKERS[1]))
    monkeypatch.setattr("agent.tms_runtime.session_broker.get_session_broker",
                        lambda _: SimpleNamespace(build_requests_session=lambda **kw: session))
    enriched = []

    def enrich(session, records, params, **kwargs):
        enriched.append([r["Logistics_Id"] for r in records])
        return [{"waybill_no": r["Logistics_Id"], "open_date": DAY} for r in records]

    monkeypatch.setattr(yunda, "enrich_records", enrich)
    monkeypatch.setattr("tools.yunda_send_waybills_sync_tool._console_waybill_records", lambda rows, **kw: rows)
    scope = WaybillSourceScope("yunda", "grid", "test", "fixture")

    def binding(finance):
        return build_reviewed_provider_source(scope=scope, verify_scope=lambda: scope,
                                              descriptor=dict(account_id="fixture", system="yunda", session_profile="test"),
                                              fresh=True, finance_shipping=finance)

    result = _collect(lambda _: binding(True), "yunda", date.fromisoformat(DAY), "fixture")
    assert result["count"] == 8 and enriched == [["REG", "FILL"]]
    assert {r["waybill_no"]: r["finance_route"] for r in result["rows"]} == {
        "REG": "ordinary", "FILL": "ordinary", "MIX": "pending", "EMPTY": "pending", "CHANGED": "pending",
        "XX": "xinxiang", "SPECIAL": "xinxiang", "BOTH": "xinxiang",
    }
    calls = len(session.requests)
    # Other consumers still receive the full merged source without any new editor reads.
    rows, count = binding(False).fetch_day(date.fromisoformat(DAY))
    assert count == 8 and len(enriched[-1]) == 8 and all("finance_route" not in r for r in rows)
    assert len(session.requests) == calls + 2
