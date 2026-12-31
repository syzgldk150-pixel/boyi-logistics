"""The workflow page may read its own counters, without opening a work item."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from agent.tms_runtime import reports_yunda, yunda_browser_identity, yunda_workflow as flow
from agent.tms_runtime.direct_business import DirectBusinessError
from agent.tms_runtime.report_table import Budget

ENTRY = flow._ORIGIN + flow.COUNTS.path + "?menuHidden=1"
SSO = ("https://ky-sso.yunda56.com/oauth/authorize?" + flow._CALLBACK
       + "&client_id=abcdefghijklmnop&response_type=code&scope=all")
COUNTS = {k: "0" for k, _ in flow._COLUMNS}
SCOPE = {"orgCode": "A", "websiteCode": "B", "orgName": "本站"}


def _gate():
    original = SimpleNamespace(url=ENTRY, content=b"fixture")
    return flow._Gate(SimpleNamespace(main_frame=object()), original, "staff", Budget(4))


def _request(gate, url, kind="xhr", method="GET"):
    return SimpleNamespace(frame=gate.page.main_frame, url=url, resource_type=kind, method=method)


def _reply(body=None, location=None):
    return SimpleNamespace(status=302 if location else 200, headers={"location": location}, json=lambda: body)


def test_verified_login_is_required_before_personal_counts():
    gate = _gate()
    assert reports_yunda._match(flow.COUNTS, ENTRY)
    assert not reports_yunda._match(flow.COUNTS, ENTRY + "&url=other")
    assert not reports_yunda._match(flow.COUNTS, ENTRY.replace("https", "http"))
    counts = _request(gate, flow._ORIGIN + flow._TOTALS)
    login = _request(gate, flow._ORIGIN + flow._LOGIN + "?code=fixture")
    auth = _request(gate, SSO, "document")
    assert gate.allow(auth) is None and gate.allow(counts) is None
    route = Mock(request=_request(gate, ENTRY, "document"))
    gate.handle(route)
    route.fetch.assert_not_called()
    route.fulfill.assert_called_once()
    assert gate.allow(auth) == "authorize"
    assert gate.allow(login) is None and gate.allow(counts) is None
    gate.accept("authorize", SSO, _reply(location=flow._CALLBACK + "?code=fixture"))
    assert gate.allow(auth) is None and gate.allow(login) == "login"
    gate.accept("login", login.url, _reply())
    assert gate.allow(login) is None and gate.allow(counts) is None
    user = _request(gate, flow._ORIGIN + flow._INFO)
    assert gate.allow(user) == "actor"
    gate.accept("actor", user.url, _reply({"code": 200, "user": {"userName": "staff", "userId": "staff"}}))
    assert gate.allow(counts) == "counts"
    gate.accept("counts", counts.url, _reply({"code": 200, "data": {**COUNTS, "secretField": "exclude"}}))
    assert gate.allow(counts) is None and gate.result == {k: 0 for k in COUNTS}


@pytest.mark.parametrize("url", [
    flow._CALLBACK, "http://soa-flow.yunda56.com/sso?code=fixture",
    "https://outside.invalid/sso?code=fixture", flow._CALLBACK + "?code=one&code=two",
    flow._CALLBACK + "?code=fixture&redirect=https://outside.invalid", flow._CALLBACK + "?code=fixture#outside",
])
def test_wrong_redirect_is_rejected(url):
    gate = _gate()
    with pytest.raises(DirectBusinessError):
        gate.accept("authorize", SSO, _reply(location=url))
    assert not gate.authorized


@pytest.mark.parametrize("change", [
    {"username": ""}, {"orgName": "其他网点"}, {"websiteCode": "C"}, {"enabled": False},
    {"accountNonExpired": False}, {"accountNonLocked": False},
])
def test_browser_session_and_source_must_be_the_same_person_and_site(change):
    actor = dict(SCOPE, username="staff", enabled=True, accountNonExpired=True, accountNonLocked=True)
    assert yunda_browser_identity.actor(actor, SCOPE) == "staff"
    with pytest.raises(DirectBusinessError):
        yunda_browser_identity.actor({**actor, **change}, SCOPE)
    gate = _gate()
    with pytest.raises(DirectBusinessError):
        gate.accept("actor", "", _reply({"code": 200, "user": {"userId": "staff", "userName": "elsewhere"}}))
    assert not gate.matched


@pytest.mark.parametrize("body", [
    {"code": 500, "data": COUNTS}, {"code": 200, "data": {}}, {"code": 200, "data": []},
    *[{"code": 200, "data": {**COUNTS, "waitProcessCount": v}} for v in (True, None, "", "NaN", "-1", "1.0")],
    {"code": 200, "data": {**COUNTS, "myStartCountToday": 1}},
    {"code": 200, "data": {**COUNTS, "finishedProcessCountToDay": 1}},
])
def test_missing_and_inconsistent_counters_do_not_become_zero(body):
    with pytest.raises(DirectBusinessError):
        flow._row(body)


def test_no_approval_details_arbitrary_urls_assets_or_writes():
    gate = _gate()
    gate.opened = True
    for url in (SSO + "&more=extra", SSO.replace("soa-flow", "outside"), SSO.replace("all", "changed")):
        assert not gate.allow(_request(gate, url, "document"))
    gate.authorized = gate.login = gate.matched = True
    assert gate.allow(_request(gate, flow._ORIGIN + "/static/js/app~first.123.js", "script")) == "asset"
    for path, kind in (("/prod-api/bpm/approve", "xhr"), ("/prod-api/bpm/task", "xhr"),
                       ("/prod-api/dockYunHome/getFlowsGroupByType", "xhr"), ("/prod-api/write.js", "script"),
                       ("/static/js/../other.js", "script"), (flow._TOTALS + "?site=other", "xhr")):
        route = Mock(request=_request(gate, flow._ORIGIN + path, kind))
        gate.handle(route)
        route.abort.assert_called_once()
        route.fetch.assert_not_called()
    assert not gate.allow(_request(gate, flow._ORIGIN + flow._TOTALS, method="POST"))
    assert not gate.allow(_request(gate, "https://outside.invalid" + flow._TOTALS))
    foreign = _request(gate, flow._ORIGIN + flow._TOTALS)
    foreign.frame = object()
    assert not gate.allow(foreign)
