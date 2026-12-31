"""Only the Yunda GIS site list for the current station, with a synthetic sign-in chain."""
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import urlencode

import pytest

from agent.tms_runtime import reports_yunda, yunda_gis as gis
from agent.tms_runtime.direct_business import DirectBusinessError
from agent.tms_runtime.report_table import Budget

SCOPE = dict(orgName="合成网点", orgCode="ORG", websiteCode="00000123")
SITE = {"code": SCOPE["websiteCode"], "name": SCOPE["orgName"]}
OTHER = {"code": "00000456", "name": "合成网点分部"}
BODY = {"total": 2, "rows": [OTHER, SITE], "code": 200, "msg": "查询成功"}
SEARCH = gis._ORIGIN + gis._SEARCH + "?" + urlencode(
    dict(pageNum="1", pageSize="5", name=SCOPE["orgName"], sjgs="7"))
FIRST = gis._AUTH + "?" + urlencode(dict(
    response_type="code", scope="all", state="synthetic", client_id="abcdefghijklmnop",
    redirect_uri=gis._CODE, code_challenge="example", code_challenge_method="S256"))
CODE = gis._CODE + "?code=synthetic&state=synthetic"
CALLBACK = gis._CALLBACK + "?token=synthetic"


def reply(status, url, target=None):
    return SimpleNamespace(status_code=status, url=url, is_redirect=status == 302, content=b"/static/js/app.js",
                           headers={"Location": target} if target else {})


def reader():
    return SimpleNamespace(scope=SCOPE, broker=object(), session=Mock(), budget=Budget(5), available=lambda: [gis.SITE])


def gate():
    return gis._Gate(reader(), SimpleNamespace(url=gis.ENTRY, content=b"fixture"),
                     SimpleNamespace(main_frame=object()), "operator")


def req(g, url, kind="xhr", **updates):
    return SimpleNamespace(**{"url": url, "resource_type": kind, "frame": g.page.main_frame, "post_data": None,
                              "method": "GET", "redirected_from": None, **updates})


def test_menu_and_session_are_pinned_to_one_origin_and_one_approved_chain():
    assert reports_yunda._match(gis.SITE, gis.ENTRY)
    for url in (gis.ENTRY.replace("https", "http"), gis.ENTRY + "&embed=1", gis.ENTRY + "#fragment", gis._START):
        assert not reports_yunda._match(gis.SITE, url)
    r = reader()
    r.session.get.side_effect = [reply(302, gis._START, FIRST), reply(302, FIRST, CODE), reply(302, CODE, CALLBACK),
                                 reply(200, CALLBACK)]
    assert gis._authorize(r) == (CALLBACK, b"/static/js/app.js")
    assert [call.args[0] for call in r.session.get.call_args_list] == [gis._START, FIRST, CODE, CALLBACK]
    assert all(not c.kwargs["allow_redirects"] and 0 < c.kwargs["timeout"] <= 5 for c in r.session.get.call_args_list)


@pytest.mark.parametrize("hop,changed", [
    (0, FIRST.replace("https:", "http:")), (0, FIRST.replace("ky-sso.", "unknown.")),
    (0, FIRST.replace("S256", "plain")), (0, FIRST + "&state=second"),
    (0, FIRST.replace("ky-map.", "offsite.")), (1, CODE.replace("state=synthetic", "state=other")),
    (1, CODE + "&target=unexpected"), (2, CALLBACK + "#fragment"),
    (2, CALLBACK.replace("ky-map.", "other.")), (2, CALLBACK + "&token=additional"),
])
def test_login_redirects_never_follow_a_wrong_target_or_mismatched_state(hop, changed):
    r = reader()
    targets = [FIRST, CODE, CALLBACK]
    targets[hop] = changed
    r.session.get.side_effect = [reply(302, u, v) for u, v in zip([gis._START, FIRST, CODE], targets)]
    with pytest.raises(DirectBusinessError) as error:
        gis._authorize(r)
    assert error.value.code == "AUTH_REQUIRED" and "synthetic" not in str(error.value)
    assert r.session.get.call_count == hop + 1


def test_site_query_is_allowed_once_only_after_the_bound_users_own_session(monkeypatch):
    g = gate()
    assert not g.allow(req(g, SEARCH))
    monkeypatch.setattr(gis, "_authorize", lambda reader: (CALLBACK, b"callback"))
    for url in (gis.ENTRY, gis._START, CALLBACK):
        route = Mock(request=req(g, url, "document"))
        g.handle(route)
        route.fetch.assert_not_called()
        route.fulfill.assert_called_once()
        assert not g.allow(req(g, url, "document"))
    assert not g.pending and g.at_callback
    assert g.allow(req(g, gis._ORIGIN + gis._INFO)) == "identity"
    with pytest.raises(DirectBusinessError):
        g.accept("identity", Mock(status=200, json=lambda: {"code": 200, "user": {"userName": "another"}}))
    assert not g.matched and not g.allow(req(g, SEARCH))
    g.accept("identity", Mock(status=200, json=lambda: {"code": 200, "user": {"userName": "operator"}}))
    assert g.allow(req(g, gis._ORIGIN + gis._MENUS)) == "menus"
    g.accept("menus", Mock(status=200, json=lambda: {"code": 200}))
    assert not g.allow(req(g, SEARCH))
    g.requested = True
    assert g.allow(req(g, SEARCH)) == "site"
    route = Mock(request=req(g, SEARCH))
    route.fetch.return_value = Mock(status=200, json=lambda: BODY)
    g.handle(route)
    assert route.fetch.call_args.kwargs["max_redirects"] == route.fetch.call_args.kwargs["max_retries"] == 0
    route.fetch.return_value.dispose.assert_called_once()
    assert g.result == SITE and not g.allow(req(g, SEARCH))


def test_map_address_logout_other_sites_and_unexpected_assets_have_no_network_access():
    g = gate()
    g.opened = g.at_callback = g.matched = g.menus = g.requested = True
    assert g.allow(req(g, gis._ORIGIN + "/static/js/app-48.js", "script")) == "asset"
    denied = [
        req(g, SEARCH + "&name=second"), req(g, SEARCH + "&address=elsewhere"),
        req(g, SEARCH.replace("sjgs=7", "sjgs=0")), req(g, SEARCH.replace("pageNum=1", "pageNum=2")),
        req(g, SEARCH.replace("pageSize=5", "pageSize=50")), req(g, SEARCH.replace("name=", "name=bad")),
        req(g, SEARCH, method="POST"), req(g, SEARCH, frame=object()), req(g, SEARCH, post_data="extra"),
        req(g, SEARCH, redirected_from=object()), req(g, gis._ORIGIN + "/prod-api/logout"),
        req(g, gis._ORIGIN + "/prod-api/system/map/gaode/bootstrap"), req(g, "https://other.invalid/map", "script"),
        req(g, gis._ORIGIN + "/static/js/../app.js", "script"), req(g, gis._ORIGIN + "/static/js/app.js?x", "script"),
    ]
    for request in denied:
        route = Mock(request=request)
        g.handle(route)
        route.abort.assert_called_once()
        route.fetch.assert_not_called()
    assert g.result is None


@pytest.mark.parametrize("change", [
    {"code": 401}, {"msg": "拒绝"}, {"rows": [], "total": 0}, {"total": 3}, {"rows": [SITE, SITE]},
    {"rows": [OTHER, dict(SITE, code=OTHER["code"])]}, {"rows": [SITE, dict(OTHER, name=SITE["name"])]},
    {"rows": [SITE, dict(OTHER, code=SITE["code"])]}, {"rows": [OTHER, dict(SITE, extra="hidden")]},
    {"rows": [SITE, *([OTHER] * 5)], "total": 6}, {"rows": [SITE, None]}, {"more": True},
])
def test_mismatched_or_incomplete_results_cannot_be_no_data(change):
    with pytest.raises(DirectBusinessError):
        gis._site({**BODY, **change}, SCOPE)


def test_original_filters_and_unavailable_menu_block_before_browser_open():
    r = reader()
    original = SimpleNamespace(url=gis.ENTRY)
    for part in ({"page": 2}, {"date_from": "2026-12-30"}, {"destination": "other"}, {"waybill_no": "ABC123"}):
        with pytest.raises(DirectBusinessError):
            gis.read(r, original, {"page": 1, **part})
    r.available = lambda: []
    with pytest.raises(DirectBusinessError):
        gis.read(r, original, {"page": 1})
