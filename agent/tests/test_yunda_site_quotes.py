"""Exercise the real Yunda quotation page boundaries with synthetic records."""
from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from agent.tms_runtime import reports_yunda as yd, yunda_site_quotes as quotes
from agent.tms_runtime.direct_business import DirectBusinessError
from agent.tms_runtime.report_table import Budget

SITE = {"orgName": "合成网点", "websiteCode": "00000001"}
BUTTON = {"id": "kyfee_site_main_s_searchData", "name": "查询", "url": "/actions/site_main/searchData.do"}
PAGE = ("网点与分部定价 kyfee_site_main_list kyfee_price_BRCH_DEVI_list kyfee_site_main_s_searchData "
        "/actions/site_main/searchData.do audit_status_name o_name minEndDate search_type " + " " * 550).encode()


def response(value=None, *, status=200, location=None):
    return SimpleNamespace(status_code=status, is_redirect=bool(location), headers={"Location": location},
                           content=PAGE if value is None else json.dumps(value).encode(), url=quotes.ENTRY)


def reader():
    obj = yd.Reader.__new__(yd.Reader)
    obj.session = Mock()
    obj.pages = {quotes.LIST.menu: [quotes.ENTRY]}
    obj.identity = Mock(return_value=SITE)
    obj.scope, obj.budget = SITE, Budget(20)
    obj.session.get.return_value = response()
    return obj


def row(i=1):
    return {**dict.fromkeys((k for k, _ in quotes._FIELDS), None), "quote_s_main_id": str(i),
            "returnSearchType": "0", "o_name": SITE["orgName"], "quote_s_main_name": "原站既有报价",
            "audit_by": "不应返回", "created_by": "不应返回", "price": 999}


def run(obj, *, buttons=None, records=None, page=1, **changes):
    access = {"errorCode": 0, "msg": None, "data": [BUTTON] if buttons is None else buttons}
    rows = [row()] if records is None else records
    result = {"msg": "操作成功", "errorCode": 0, "total": len(rows), "total_pages": int(bool(rows)),
              "current_page": 0, "page_count": len(rows), "rows": rows, **changes}
    obj.session.post.side_effect = [response(access), response(result)]
    return obj.read(quotes.LIST, {"page": page})


def test_quote_entry_reopens_only_original_page_when_sso_lands_on_missing_index():
    obj = reader()
    sso = "https://ky-sso.yunda56.com/oauth/authorize"
    cb, landing = (quotes.ORIGIN + value for value in (quotes.CALLBACK, quotes.LANDING))
    obj.session.get.side_effect = [response(status=302, location=url) for url in (cb, sso, cb, landing)] + [
        response(status=404), response()]
    actual = run(obj)
    assert [c.args[0] for c in obj.session.get.call_args_list] == [quotes.ENTRY, cb, sso, cb, landing, quotes.ENTRY]
    assert actual["total"] == 1 and len(actual["columns"]) == 12 and actual["page_size"] == 15
    assert "不应返回" not in str(actual) and "quote_s_main_id" not in str(actual) and "999" not in str(actual)
    first, second = obj.session.post.call_args_list
    assert first.args[0] == quotes.ORIGIN + "/kydjjf/actions/common/user/getResources.do"
    assert first.kwargs["params"]["resource_id"] == "kyfee_price_BRCH_DEVI_list"
    assert second.args[0] == quotes.ORIGIN + "/kydjjf/actions/site_main/searchData.do"
    assert second.kwargs["params"]["actionId"] == BUTTON["id"]
    payload = second.kwargs["data"]
    assert payload["page"] == 1 and payload["rows"] == 15
    assert json.loads(payload["search_condition"]) == dict(quote_s_main_name="", send_site_name="",
        dispatch_site_name="", start_date="", end_date="", search_type="0", citId="", auditStatus="")
    assert all(c.kwargs["allow_redirects"] is False and 0 < c.kwargs["timeout"] <= 20
               for c in obj.session.get.call_args_list + obj.session.post.call_args_list)
    obj.identity.assert_called_once()


def test_only_expected_quoted_menu_and_query_button_are_allowed():
    for bad in (quotes.ENTRY + "&actionId=save", quotes.ENTRY.replace("https:", "http:"),
                quotes.ENTRY.replace("ky-djjf.", "other."), quotes.ENTRY.split("?")[0]):
        obj = reader()
        obj.pages[quotes.LIST.menu] = [bad]
        assert quotes.LIST not in obj.available()
        with pytest.raises(DirectBusinessError):
            run(obj)
        obj.session.get.assert_not_called()
    for bad in ([], [BUTTON, BUTTON], [{**BUTTON, "name": "保存"}], [{**BUTTON, "url": "/save.do"}]):
        obj = reader()
        with pytest.raises(DirectBusinessError):
            run(obj, buttons=bad)
        assert obj.session.post.call_count == 1
    obj = reader()
    obj.session.get.return_value = response(status=404)
    with pytest.raises(DirectBusinessError):
        run(obj)
    assert obj.session.get.call_count == 1
    obj.session.post.assert_not_called()


def test_quote_page_does_not_accept_cross_site_or_unverifiable_pages():
    assert run(reader(), records=[])["status"] == "no_data"
    assert run(reader(), page=2, total=16, current_page=1, total_pages=2)["page"] == 2
    for changes in ({"records": [{**row(), "o_name": "其他网点"}]}, {"records": [row(), row()]},
                    {"records": [{**row(), "returnSearchType": "1"}]}, {"records": [{}]},
                    {"errorCode": False}, {"errorCode": 1}, {"msg": "系统错误"}, {"success": False},
                    {"page_count": 3}, {"total": True}, {"current_page": 1}, {"total_pages": 2},
                    {"total": 2}, {"data": {"error": "失败"}}):
        with pytest.raises(DirectBusinessError):
            run(reader(), **changes)
    obj = reader()
    obj.identity.return_value = {"orgName": "另一个网点"}
    with pytest.raises(DirectBusinessError):
        run(obj)
