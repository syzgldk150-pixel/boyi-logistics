"""Original account-bound queries. No message detail, settlement or sign-in write is simulated."""
from dataclasses import replace
import json
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import urlsplit

import pytest

from agent.tms_runtime import yunda_service_reports as service
from agent.tms_runtime.direct_business import DirectBusinessError
from agent.tms_runtime.report_table import Budget

COD = tuple(s for s in service.REPORTS if isinstance(s, service.CashOnDelivery))
ORIGIN = "https://" + service.COD
DAY = "2026-12-30"
QUERY = {"date_from": DAY, "date_to": DAY, "page": 1}


def _response(body=None, *, location=None):
    return SimpleNamespace(
        status_code=302 if location else 200, is_redirect=bool(location), headers={"Location": location},
        content=json.dumps(body).encode(),
    )


def _auth_session(change=None):
    hops = [
        "/kycodBackend/login",
        "https://ky-sso.yunda56.com/oauth/authorize?response_type=code&state=b"
        "&redirect_uri=http://ky-cod.yunda56.com/kycodBackend/login",
        ORIGIN + "/kycodBackend/login?code=fixture&state=b",
        "/kycodBackend/author",
        "/home",
    ]
    if change:
        hops[change[0]] = change[1]
    session = Mock()
    session.get.side_effect = [_response(location=loc) for loc in hops] + [_response({"success": True, "code": 200})] * 2
    return session


def _page(spec):
    return SimpleNamespace(url=f"https://{spec.host}{spec.path}?menuHidden=true")


def _block(spec):
    date_key = "arriveTime" if spec.date_field == "scan" else spec.date_field
    row = {
        "logisticsId": "99999999901", date_key: DAY + " 00:00:00", "collectionMoney": "0.00",
        "accountName": "excluded", "bankCard": "excluded", "mobile": "excluded", "tradeId": "excluded",
    }
    block = {"total": 1, "records": [row]}
    if spec.name != "到件提醒":
        block.update(current=1, pages=1, size=spec.size)
    return {"type": "success", "tradeStatus": None, "data": block}


@pytest.mark.parametrize("spec", COD, ids=lambda spec: spec.path)
def test_cod_only_uses_the_official_list_and_real_date_filter(spec):
    session = _auth_session()
    session.post.return_value = _response(_block(spec))
    result = service.read(session, Budget(15), _page(spec), spec, QUERY)
    assert len(COD) == 5
    assert [urlsplit(c.args[0]).scheme for c in session.get.call_args_list] == ["https"] * 7
    assert all(not call.kwargs["allow_redirects"] for call in session.get.call_args_list)
    session.post.assert_called_once()
    call = session.post.call_args
    assert call.args == (ORIGIN + spec.route,) and spec.route.endswith("/list")
    assert not call.kwargs["allow_redirects"] and 0 < call.kwargs["timeout"] <= 15
    body = call.kwargs["json"]
    assert body["getAll"] is False
    assert [body["startTime"], body["endTime"]] == [DAY + " 00:00:00", DAY + " 23:59:59"]
    assert body["dateRange"] == ([DAY, DAY] if spec.name == "应付实付" else [body["startTime"], body["endTime"]])
    if spec.name == "签收管理":
        assert body["current"] == 1 and body["size"] == 15 and call.kwargs["params"] == {}
    else:
        assert call.kwargs["params"] == {"current": 1, "size": 20} and "current" not in body
    assert "excluded" not in str(result)
    assert result["rows"][0]["logisticsId"] == "99999999901"
    if spec.name != "延迟扣款":
        assert result["rows"][0]["collectionMoney"] == "0.00"
    else:
        assert "collectionMoney" not in result["rows"][0]


@pytest.mark.parametrize(("hop", "destination"), [
    (0, "https://outside.invalid/kycodBackend/login"),
    (0, "http://ky-cod.yunda56.com/kycodBackend/login"),
    (0, "/kycodBackend/login?x=1"),
    (1, "https://ky-sso.yunda56.com/oauth/authorize?state=b&response_type=code&redirect_uri=https://outside.invalid"),
    (2, ORIGIN + "/kycodBackend/login?code=fixture&state=changed"),
    (2, ORIGIN + "/kycodBackend/login?code=a&code=b&state=b"),
    (2, "http://ky-cod.yunda56.com/kycodBackend/login?code=a&state=b"),
    (3, "/kycodBackend/login"),
    (4, "/home?redirect=1"),
])
def test_cod_never_follows_an_unexpected_hop(hop, destination):
    session = _auth_session((hop, destination))
    with pytest.raises(DirectBusinessError):
        service.read(session, Budget(15), _page(COD[0]), COD[0], QUERY)
    assert session.get.call_count == hop + 1
    session.post.assert_not_called()


@pytest.mark.parametrize("spec", COD, ids=lambda spec: spec.path)
def test_reject_unverified_dates_numbers_amounts_and_page_counts(spec):
    key = "arriveTime" if spec.date_field == "scan" else spec.date_field
    invalid = [{key: "2026-12-29 23:59:59"}, {key: None}, {"logisticsId": None}, {"logisticsId": "not-a-bill"}]
    if spec.name != "延迟扣款":
        invalid.extend({"collectionMoney": val} for val in (None, "", "12元", False, "1e6"))
    for change in invalid:
        doc = _block(spec)
        doc["data"]["records"][0].update(change)
        with pytest.raises(DirectBusinessError):
            service._cod_data(spec, QUERY, doc)
    for change in ({"total": 0}, {"total": True}, {"current": 2}, {"records": []},
                   {"pages": 0}, {"size": spec.size + 1}):
        doc = _block(spec)
        doc["data"].update(change)
        with pytest.raises(DirectBusinessError):
            service._cod_data(spec, QUERY, doc)
    for change in ({"type": "failed"}, {"tradeStatus": "failed"}, {"data": None}):
        with pytest.raises(DirectBusinessError):
            service._cod_data(spec, QUERY, {**_block(spec), **change})
    doc = _block(spec)
    doc["data"].update(records=[], total=0)
    if "pages" in doc["data"]:
        doc["data"]["pages"] = 0
    assert service._cod_data(spec, QUERY, doc)["status"] == "no_data"
    with pytest.raises(DirectBusinessError):
        service._cod_data(spec, {**QUERY, "page": 2}, doc)


def _category():
    return {"id": 1, "name": "消息", "sumValue": 0, "typeCode": "A", "hidden": "excluded",
            "chidList": [{"typeCode": "A", "sumValue": 0}]}


def test_only_read_the_message_categories_never_their_targets():
    session = Mock()
    session.post.return_value = _response({"rows": [_category()], "errorCode": 0})
    page = _page(service.TODO)
    page.content = (b"sourceFlag getOperationInstruction /actions/message/getTypes.do?actionId=" + b"x" * 37 + b"'")
    data = service.read(session, Budget(5), page, service.TODO, {"page": 1})
    assert data["rows"] == [{"name": "消息", "sumValue": 0}]
    session.get.assert_not_called()
    session.post.assert_called_once()
    call = session.post.call_args
    assert call.args[0].endswith("/actions/message/getTypes.do") and call.kwargs["data"] == {"sourceFlag": "down"}
    page.content *= 2
    with pytest.raises(DirectBusinessError):
        service.read(session, Budget(5), page, service.TODO, {"page": 1})
    session.post.assert_called_once()


@pytest.mark.parametrize("alter", [
    {"sumValue": True}, {"sumValue": 2}, {"typeCode": "B"}, {"chidList": []}, {"name": "https://outside.invalid"},
])
def test_message_names_and_counts_must_match(alter):
    for entries in ([{**_category(), **alter}], [_category(), _category()], []):
        with pytest.raises(DirectBusinessError):
            service._categories({"rows": entries, "errorCode": 0})


def test_no_custom_routes_or_non_list_operations():
    session = Mock()
    for change in ({"host": "outside.invalid"}, {"route": "/kycodBackend/api/forms/sign/confirm"}):
        spec = replace(COD[0], **change)
        with pytest.raises(DirectBusinessError):
            service.read(session, Budget(5), _page(spec), spec, QUERY)
    assert not session.mock_calls
