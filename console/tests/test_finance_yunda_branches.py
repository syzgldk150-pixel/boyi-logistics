"""Monthly fetch, authenticated boundaries and copy isolation. All records are fixtures."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from console.services import finance_workbench as workbench
from console.services import finance_yunda_branches as service
from console.tests.test_finance_platform_bills import Handler, app  # noqa: F401
from shared.finance import FinanceActor, FinanceError, FinanceValidationError
from shared.finance.yunda_source import BILL_ACTION, REPORTS
from shared.finance.yunda_statement import statement
from shared.identity_routes import console_permission
from tests.test_yunda_branches import ACTOR, PERIOD, documents, example

CONTEXT = {"_console_principal": {"actor_id": "examiner"}}
ROOT = service.ROOT


def response(query, rows):
    page, size = query["page"], query["page_size"]
    return {"ok": True, "data": dict(platform=query["platform"], account_id=query["account_id"],
            action=query["action"], kind=query["filters"]["report"], dates=[query["start"], query["end"]],
            page=page, page_size=size, total=len(rows), rows=rows[(page-1)*size:page*size],
            waybills=query.get("waybills", []), window=query["filters"].get("window"))}


def test_signed_fetch_and_supplement_are_bound_to_the_original_account(app):  # noqa: F811
    requests = []
    data = documents()
    def agent(method, endpoint, **kwargs):
        assert method == "POST" and endpoint == "/internal/v1/mcp/business/platform-prepay-bills"
        assert kwargs["console_principal"] == CONTEXT["_console_principal"]
        params = kwargs["payload"]["params"]
        requests.append(params)
        assert params["action"] == BILL_ACTION and params["account_id"] == "yunda_default"
        assert params["start"] == "2026-04-01" and params["end"] == "2026-04-30"
        return response(params, data[params["filters"]["report"]])
    app._agent_request = agent
    result = statement(service.pull(app, CONTEXT, PERIOD, lambda msg: None))
    assert result["totals"]["delta"] == -400 and not result["pending"]
    assert set(REPORTS) == {p["filters"]["report"] for p in requests}
    assert [p["filters"]["report"] for p in requests if p.get("waybills") == ["TEST_A"]] == ["secondary_bill", "send"]
    with pytest.raises(ValueError):
        app._platform_bill_params("yunda", {"action":[BILL_ACTION]})


@pytest.mark.parametrize("failure", ["login", "total", "wrong_account", "range", "repeat", "empty"])
def test_invalid_or_partial_responses_never_become_a_new_result(monkeypatch, failure):
    def read(app, op, params, **kwargs):
        if failure == "login":
            return {"ok":False, "error_code":"AUTH_REQUIRED"}
        data = response(params, [{"index":i} for i in range(400)])
        if failure == "repeat":
            data["data"]["rows"] = [{"index":i} for i in range(200)]
        if params["page"] == 2:
            if failure == "total":
                data["data"]["total"] += 1
            if failure == "wrong_account":
                data["data"]["account_id"] = "other"
            if failure == "range":
                data["data"]["dates"] = []
            if failure == "empty":
                data["data"]["rows"] = []
        return data
    monkeypatch.setattr(service, "call_business", read)
    with pytest.raises(FinanceError, match="一级资金流水"):
        service._retrieve(object(), CONTEXT, PERIOD, "primary_cash", lambda msg: None)


def test_day_split_and_unexpected_shipment_are_checked(monkeypatch):
    stamps = ["2026-04-10 02:03:04"] * 140 + ["2026-04-10 19:20:21"] * 70
    def read(app, op, params, **kwargs):
        if params.get("waybills"):
            return response(params, [{"shipment_id":"UNRELATED"}])
        start, end = params["filters"]["window"]
        return response(params, [{"trade_time":t} for t in stamps if start <= t <= end])
    monkeypatch.setattr(service, "call_business", read)
    window = ["2026-04-10 00:00:00", "2026-04-10 23:59:59"]
    run = lambda: service._retrieve(object(), CONTEXT, PERIOD, "secondary_waybill", lambda msg: None, window=window)
    assert [r["trade_time"] for r in run()] == stamps
    stamps[:] = ["2026-04-10 01:00:00"] * 210
    with pytest.raises(FinanceValidationError, match="同秒"):
        run()
    with pytest.raises(FinanceValidationError, match="范围外"):
        service._retrieve(object(), CONTEXT, PERIOD, "dispatch", lambda msg: None, numbers=["TEST_A"])


def test_jobs_do_not_leak_progress_or_save_failed_pulls(monkeypatch):
    ledger = SimpleNamespace(check_yunda_pull=Mock(), principal=ACTOR, book_id=3, save_yunda_statement=Mock())
    jobs = service.PullJobs()
    pending = []
    monkeypatch.setattr(service, "Thread", lambda **kw: SimpleNamespace(start=lambda: pending.append(kw)))
    with pytest.raises(FinanceError):
        jobs.start(None, {}, ledger, PERIOD, ACTOR, "id")
    job = jobs.start(None, CONTEXT, ledger, PERIOD, ACTOR, "id")
    assert jobs.start(None, CONTEXT, ledger, PERIOD, ACTOR, "again") == job and len(pending) == 1
    other = FinanceActor("other", "其他用户")
    with pytest.raises(FinanceError, match="正在读取"):
        jobs.start(None, CONTEXT, ledger, PERIOD, other, "id2")
    for attr, value in (("book_id", 4), ("principal", other)):
        changed = SimpleNamespace(**{**vars(ledger), attr:value})
        with pytest.raises(FinanceError):
            jobs.get(changed, PERIOD, job["job"])
    monkeypatch.setattr(service, "pull", Mock(side_effect=FinanceError("FAILED", "原站查询出错")))
    pending[0]["target"](*pending[0]["args"])
    assert jobs.get(ledger, PERIOD, job["job"]) == {"status":"failed","message":"原站查询出错"}
    ledger.save_yunda_statement.assert_not_called()


def test_http_scoping_and_revision_binding(app, monkeypatch):  # noqa: F811
    doc, handler = statement(example()), Handler()
    ledger = SimpleNamespace(yunda_statement=lambda month: doc)
    scope = Mock(return_value=ledger)
    monkeypatch.setattr(workbench, "scoped", scope)
    app._send_bytes = Mock()
    app._finance_run = Mock()
    app._finance_write_body = lambda handler: ({"month": PERIOD}, ACTOR, "q")
    query = {"month":[PERIOD],"branch":["ONE"],"revision":[doc["revision"]]}
    for route in service.GET | service.POST:
        writing = route in service.POST
        assert console_permission("POST" if writing else "GET", route) == ("finance:operate" if writing else "finance:view")
        assert workbench.dispatch(app, handler, route, query, write=writing)
        scope.assert_called_with(app, handler, "assign" if writing or route.endswith("/progress") else "ledger")
    app._send_bytes.assert_called_once()
    assert app._send_bytes.call_args.kwargs["cache_control"] == "no-store"
    assert app._send_bytes.call_args.args[2].startswith(b"PK")
    for changes in ({"revision":["old"]}, {"branch":["OTHER"]}):
        with pytest.raises(FinanceError):
            workbench.dispatch(app, handler, ROOT + "/export", {**query, **changes}, write=False)
    app._send_bytes.assert_called_once()
