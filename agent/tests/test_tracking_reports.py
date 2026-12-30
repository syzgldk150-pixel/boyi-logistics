"""Per-account transport history is projected from the canonical original route, without contacts."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from agent.tms_runtime import reports_yunda as yd, tracking_reports as report
from agent.tms_runtime.direct_business import DirectBusinessError
from agent.tms_runtime.report_table import Budget
from agent.tms_runtime.scripts import best_waybill_tracking as best
from agent.tms_runtime.scripts import ronghui_tms_tracking as rh
from agent.tms_runtime.scripts import yunda_waybill_tracking as yt

TIME = "2026-12-01 13:40:31"
BILL = "R12345678901"
RH_QUERY = {"waybill_no": BILL, "page": 1}


@pytest.mark.parametrize("spec", (*report.RONGHUI, report.YUNDA, report.BEST), ids=lambda t: t.menu)
def test_number_is_compulsory_and_no_date_filter(spec):
    with pytest.raises(ValueError):
        spec.prepare({"page": 1})
    with pytest.raises(ValueError):
        spec.prepare({"page": 1, "date_from": "2026-12-01"})


def test_inms_matches_its_exact_subsystem_even_when_the_same_label_points_elsewhere():
    reader = object.__new__(yd.Reader)
    spec = report.YUNDA
    real = "https://" + spec.host + spec.path
    other = "https://ky-yfkweb.yunda56.com/ydkyyfk/ui/view/base/kysetl_waybill_detail.html"
    for pages in ([real, other], [other, real]):
        reader.pages = {spec.menu: pages}
        assert reader._entries(spec) == [real] and reader.available() == [spec]
    for pages in ([real, real], [other], [real.replace("https", "http")], [real + "#foreign"]):
        reader.pages = {spec.menu: pages}
        assert spec not in reader.available()


def _ronghui(payload, html=None):
    reader = SimpleNamespace(session=Mock(), budget=Budget(6))
    page = {"url": "https://example.invalid/widget/home"}
    response = reader.session.post.return_value
    response.status_code = 200
    response.json.return_value = payload
    result = report.ronghui(reader, page, html or "BILL_CODE " + rh.SCAN_MAIN_ROWS_URL, RH_QUERY)
    call = reader.session.post.call_args
    assert call.args == (rh.SCAN_MAIN_ROWS_URL,) and call.kwargs["data"] == {"BILL_CODE": BILL}
    assert not call.kwargs["allow_redirects"] and 0 < call.kwargs["timeout"] <= 6
    return result


def test_ronghui_only_counts_exact_rows_after_validating_the_full_response():
    main = {"BILL_CODE": BILL, "SCAN_SITE": "示例站", "SCAN_DATE": TIME, "SCAN_TYPE": "发件",
            "SCAN_MAN": "excluded", "REMARK": "free-text"}
    child = {**main, "BILL_CODE": BILL + "0001", "SCAN_TYPE": "签收"}
    data = _ronghui({"rows": [child, main], "total": 2})
    assert data["total"] == 1 and data["rows"] == [{"time": TIME, "station": "示例站", "status": "发件"}]
    assert _ronghui({"rows": [], "total": 0})["status"] == "no_data"
    for fault in ({"rows": [child]}, {"rows": [main], "total": 2}, {"rows": [main], "success": False},
                  {"rows": [main, {}]}, {"rows": [{**main, "SCAN_DATE": "not a time"}]}):
        with pytest.raises((ValueError, DirectBusinessError)):
            _ronghui(fault)
    with pytest.raises(DirectBusinessError):
        _ronghui({"rows": []}, html="login")


def test_verified_yunda_site_mentions_are_not_mislabelled_as_the_scan_location(monkeypatch):
    number = "99999999999"
    row = {"description": "经过【示例一站】、【示例二站】、【收件人】、【未注册站】",
           "Scan_Time": TIME, "scan_type": "到件"}
    doc = {"data": {number: {"logistics": {"Logistics_Id": number}, "smi": [row]}},
           "site": {"示例一站": {"site_name": "示例一站", "site_code": 1},
                    "示例二站": {"site_name": "示例二站", "site_code": 2},
                    "未注册站": {"site_name": "未注册站"}}}
    fetch = Mock(return_value=doc)
    monkeypatch.setattr(yt, "_request_payload", fetch)
    reader = SimpleNamespace(session=object(), budget=Budget(9))
    query = {"page": 1, "waybill_no": number}
    result = report.yunda(reader, query)
    assert result["rows"][0]["involved_sites"] == "示例一站、示例二站"
    assert result["rows"][0]["station"] is None and "收件人" not in str(result)
    assert fetch.call_args.args[2:] == (number, {"decrypt_masked": False})
    doc["data"][number]["logistics"]["Logistics_Id"] = "99999999991"
    with pytest.raises(DirectBusinessError):
        report.yunda(reader, query)
    fetch.return_value = {"rows": [], "total": 0}
    assert report.yunda(reader, query)["status"] == "no_data"
    fetch.return_value = {"rows": [], "total": 0, "error": "failure"}
    with pytest.raises(DirectBusinessError):
        report.yunda(reader, query)


def test_best_uses_only_a_verified_site_name_and_exact_number():
    number = "82900000001"
    scan = {"scanDate": TIME, "scanTypeName": "到件", "code": number, "scanCode": number,
            "scanSiteName": "示例站A", "scanSiteCode": "T001", "scanSiteId": 15, "scanPerson": "excluded"}
    page = {"voList": [{"transOrderVo": {"code": number}, "code": number, "scanList": [scan]}]}
    reader = SimpleNamespace(request=Mock(return_value=page))
    query = {"page": 1, "waybill_no": number}
    result = report.best(reader, query)
    assert result["rows"] == [{"time": TIME, "status": "到件", "station": "示例站A"}]
    assert reader.request.call_args.args[:2] == ("POST", "/ltlv5-war/web/transOrder/searchTransOrderTrace")
    assert reader.request.call_args.kwargs == {"json": {"codeList": [number]}}
    scan["scanSiteId"] = 0
    assert report.best(reader, query)["rows"][0]["station"] is None
    scan["code"] = "82900000002"
    with pytest.raises(best.BestTrackingError):
        report.best(reader, query)


def test_pagination_keeps_record_order_with_closed_fields():
    row = {"scan_time": TIME, "scan_type": "签收", "scan_station": "示例站", "other": "excluded"}
    rows = [row] * 100 + [{**row, "scan_type": "到件"}]
    assert report._scans({"page": 1}, rows)["has_more"] is True
    last = report._scans({"page": 2}, rows)
    assert last["rows"] == [{"time": TIME, "station": "示例站", "status": "到件"}]
    with pytest.raises(DirectBusinessError):
        report._scans({"page": 3}, rows)
