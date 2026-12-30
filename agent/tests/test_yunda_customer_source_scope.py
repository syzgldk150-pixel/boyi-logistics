"""Real adapter contract: identity, both native directions, and genuine empty pages."""
import json

import pytest

from agent.tms_runtime.scripts import customer_service_problem as problem
from agent.tms_runtime.yunda_business_identity import read_yunda_business_identity


class Response:
    status_code = 200
    headers = {"content-type": "application/json"}

    def __init__(self, payload, url=""):
        self.payload = payload
        self.url = url
        self.text = json.dumps(payload)

    def json(self):
        return self.payload

    def raise_for_status(self):
        pass


class Session:
    def __init__(self, rows=None, site="site-a"):
        self.details = {"orgCode": "organization-a", "websiteCode": site,
                        "orgType": "2", "superAdmin": False, "subPrincipal": None}
        self.page = {"total": len(rows or []), "rows": rows or [], "footer": []}
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append(("get", url, kwargs))
        return Response({"code": 200, "details": self.details}, url)

    def post(self, url, **kwargs):
        self.calls.append(("post", url, kwargs))
        return Response(self.page, url)


@pytest.mark.parametrize("direction,url", [
    ("query", problem.YUNDA_QUERY_LIST_URL), ("published", problem.YUNDA_ISSUE_LIST_URL),
])
def test_raw_source_has_fresh_bound_site_and_exact_native_direction(direction, url):
    session = Session([{"prob_main_id": "issue-a", "ship_no": "bill-a", "prob_status": "待处理"}])
    result = problem._yunda_query(session, {"raw_source": True, "direction": direction,
                                          "source_site_code": "caller-forged-site"})
    assert result["source_site_code"] == "site-a"
    assert result["stats"] == {"total": 1, "returned": 1, "total_authoritative": True}
    assert result["rows"][0]["source_direction"] == direction
    assert result["rows"][0]["external_id"] == "issue-a"
    assert session.calls[-1][1] == url
    if direction == "query":
        assert session.calls[-1][2]["data"]["issuer_site"] == "1"
    session.details["websiteCode"] = "site-b"
    assert problem._yunda_query(session, {"raw_source": True})["source_site_code"] == "site-b"


def test_exact_problem_list_uses_original_array_key_and_cross_checks_inbox():
    number = "123456789"
    filters = dict(waybill_no=number, date_from="2026-12-30", date_to="2026-12-30", direction="published_to_me",
                   page=1, rows=20)
    hit = {"prob_main_id": "A", "ship_no": number, "created_time": "2026-12-30 23:59:59"}
    other = dict(hit, prob_main_id="B")
    yesterday = dict(hit, prob_main_id="C", created_time="2026-12-29 23:59:59")

    class Inbox(Session):
        def post(self, url, **kwargs):
            form = kwargs["data"]
            if "LogisticsId[]" in form:
                assert form == {"LogisticsId[]": number, "page": 1, "rows": 200}
                return Response({"total": 3, "rows": [hit, other, yesterday]})
            assert form["issuer_site"] == "1" and form["start_date"] == form["end_date"] == "2026-12-30"
            return Response({"total": 2, "rows": [hit, dict(other, ship_no="123456780", prob_main_id="D")]})

    result = problem._yunda_query(Inbox(), {"filters": filters, "raw_source": True})
    assert result["stats"] == {"total": 1, "total_authoritative": True, "returned": 1}
    assert [r["external_id"] for r in result["rows"]] == ["A"]
    session = Session([hit, yesterday])
    result = problem._yunda_query(session, {"filters": dict(filters, direction="my_published")})
    assert result["stats"] == {"total": 1, "total_authoritative": True, "returned": 1}
    assert session.calls[1][2]["data"] == {"shipNo[]": number, "page": 1, "rows": 200}
    for body in ({"total": 2, "rows": [hit]}, {"total": 1, "rows": [dict(hit, ship_no="123456780")]},
                 {"total": 0, "rows": [], "error": True}, {"total": 0, "rows": [], "code": 400}):
        session.page = body
        with pytest.raises(problem.CustomerServiceProblemError):
            problem._yunda_query(session, {"filters": filters})


def test_authoritative_empty_page_is_valid_and_not_fabricated_records():
    result = problem._yunda_query(Session(), {"raw_source": True})
    assert result["rows"] == []
    assert result["stats"] == {"total": 0, "returned": 0, "total_authoritative": True}


@pytest.mark.parametrize("page", [{}, {"rows": []}, {"rows": [None], "total": 1},
                                   {"rows": [{"ship_no": "bill-a"}], "total": 1}])
def test_invalid_or_unidentified_source_does_not_pass_as_empty(page):
    session = Session()
    session.page = page
    with pytest.raises(problem.CustomerServiceProblemError):
        problem._yunda_query(session, {"raw_source": True})


@pytest.mark.parametrize("field", ["websiteCode", "orgCode", "orgType", "superAdmin", "subPrincipal"])
def test_missing_identity_prevents_list_request(field):
    session = Session()
    del session.details[field]
    with pytest.raises(problem.CustomerServiceProblemError, match="网点身份无法核验"):
        problem._yunda_query(session, {"raw_source": True})
    assert [call[0] for call in session.calls] == ["get"]


def test_business_identity_does_not_copy_unrelated_profile_fields():
    session = Session()
    session.details["unrelated_field"] = "never-return-this"
    identity = read_yunda_business_identity(session)
    assert set(identity) == {"orgCode", "websiteCode", "orgType", "super_admin", "sub_principal"}
    assert "never-return-this" not in repr(identity)


def test_manual_query_preserves_existing_filters_and_needs_no_profile_request():
    session = Session()
    result = problem._yunda_query(session, {"filters": {"issuer_site": "all"}})
    assert result["ok"] is True
    assert [call[0] for call in session.calls] == ["post"]
    assert session.calls[-1][2]["data"]["issuer_site"] == "all"
