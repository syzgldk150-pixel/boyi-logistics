"""Registration evidence for the daily-sign sheet, independent of the ledger."""
from datetime import datetime, timezone
from unittest.mock import Mock

import pytest

from service_v2_plugins.sync_daily_should_sign_v2.payload.business import daily_sign_pipeline as pipeline


NOW = datetime(2026, 12, 25, 18, 0, 1)
STATION = "邵阳大祥S站"


def registration(identity="a", number="R-DEMO", kind="客户要求延迟派送", **overrides):
    return {
        "external_id": identity,
        "waybill_no": number,
        "problem_type": kind,
        "registered_at": "2026-12-25 16:59:59",
        "registered_site": STATION,
        "source_direction": "registered",
        **overrides,
    }


def page(*rows, **stats):
    return {"data": {
        "ok": True, "source_site_code": "7390017", "rows": list(rows),
        "stats": {"total_authoritative": True, "total": len(rows), "returned": len(rows), **stats},
    }}


def collect(monkeypatch, *pages, now=NOW, **params):
    read = Mock(side_effect=pages)
    monkeypatch.setattr(pipeline, "call_http_service", read)
    numbers, proof = pipeline.collect_daily_exemptions(params, account_id="daily_sign_tms", now=now)
    return numbers, proof, read


def test_exact_problem_names_are_independent_of_ledger_postponement(monkeypatch):
    accepted = [
        "客户要求延迟派送", "客户原因要求自提", "联系不上收件人", "客户拒收/拒付费用",
        "特殊区域时效件/乡村镇组件", "超区/盲区件", "预约进仓", "拦截件", "转件", "退件",
        "弃件", "等放货通知", "有发未到", "少货/分批",
    ]
    assert pipeline.DAILY_EXEMPTION_TYPES == set(accepted)
    others = ["开单为自提件", "改派送地址", "催查/加急件", "客户要求延迟派送通知", "少货", "破损问题通知"]
    rows = [registration(str(i), f"R-DEMO-{i}", kind) for i, kind in enumerate(accepted + others)]
    for name in ("_scope_name", "problem_event_flags", "persist_daily_sign_snapshot"):
        monkeypatch.setattr(pipeline, name, Mock(side_effect=AssertionError("No ledger calls")))
    numbers, proof, _ = collect(monkeypatch, page(*rows))
    assert numbers == {f"R-DEMO-{i}" for i in range(len(accepted))}
    assert proof == {"rows": 20, "declared_total": 20, "pages": 1, "complete": True,
                     "business_date": "2026-12-25", "exempt_waybills": 14}


def test_any_timely_local_registration_survives_later_records_across_pages(monkeypatch):
    first = page(registration("1", "000123"), registration("2", "R-OTHER", registered_site="外站"), total=4)
    second = page(registration("3", "000123", "催查/加急件", registered_site="外站"),
                  registration("4", "000123", registered_at="2026-12-25 17:00:00"), total=4)
    numbers, proof, read = collect(monkeypatch, first, second, problem_page_size=2)
    assert numbers == {"000123"}
    assert proof["rows"] == 4 and proof["pages"] == 2 and proof["exempt_waybills"] == 1
    assert read.call_count == 2
    for index, call in enumerate(read.call_args_list, 1):
        endpoint, body = call.args
        assert endpoint == "/customer_service_problem"
        assert body["params"] == {
            "account_id": "daily_sign_tms", "action": "query", "platform": "ronghui", "direction": "registered",
            "filters": {"direction": "registered", "date_from": "2026-12-25", "date_to": "2026-12-25",
                        "start_time": "00:00:00", "end_time": "18:00:01", "page": index, "page_size": 2},
        }


def test_beijing_cutoff_is_strict_and_next_day_does_not_reuse_results(monkeypatch):
    numbers, _, _ = collect(monkeypatch, page(
        registration("1", "R-MIDNIGHT", registered_at="2026-12-25 00:00:00"),
        registration("2", "R-TIMELY", registered_at="2026-12-25T08:59:59Z"),
        registration("3", "R-LATE", registered_at="2026-12-25 17:00:00"),
        registration("4", "R-LATER", registered_at="2026/12/25 17:00:01"),
    ))
    assert numbers == {"R-MIDNIGHT", "R-TIMELY"}
    numbers, proof, read = collect(monkeypatch, page(), now=datetime(2026, 12, 25, 16, 1, tzinfo=timezone.utc))
    assert numbers == set()
    assert proof["business_date"] == "2026-12-26" and proof["rows"] == 0 and proof["complete"] is True
    filters = read.call_args.args[1]["params"]["filters"]
    assert filters["date_from"] == filters["date_to"] == "2026-12-26"
    assert filters["end_time"] == "00:01:00"


@pytest.mark.parametrize("field", ["external_id", "waybill_no", "problem_type", "registered_site", "registered_at"])
def test_missing_registration_fields_do_not_count_as_no_exemption(monkeypatch, field):
    row = registration()
    del row[field]
    with pytest.raises(pipeline.DailySignSyncError) as failure:
        collect(monkeypatch, page(row))
    assert failure.value.code == "SOURCE_FIELD_MISSING"


@pytest.mark.parametrize("pages,code", [
    ([page(registration(registered_at="2026-12-25"))], "SOURCE_FIELD_MISSING"),
    ([page(registration(registered_at="2026-12-24 16:00:00"))], "SOURCE_WINDOW_MISMATCH"),
    ([page(registration(registered_at="2026-12-25 18:00:02"))], "SOURCE_WINDOW_MISMATCH"),
    ([page(registration(source_direction="received"))], "SOURCE_RESPONSE_INVALID"),
    ([page(total_authoritative=False)], "PAGINATION_INCOMPLETE"),
    ([page(site_hidden=1)], "PAGINATION_INCOMPLETE"),
    ([page(returned=1)], "PAGINATION_INCOMPLETE"),
    ([page(registration(), total=2), page(total=2)], "PAGINATION_INCOMPLETE"),
    ([page(registration(), total=2), page(registration(), total=2)], "PAGINATION_INCOMPLETE"),
    ([page(registration(), total=2), page(registration(kind="转件"), total=2)], "SOURCE_DUPLICATE_CONFLICT"),
    ([page(registration(), total=2), page(registration("b"), total=3)], "PAGINATION_CHANGED"),
    ([page(registration(), total=2), {"ok": False, "error_code": "SOURCE_QUERY_FAILED"}], "SOURCE_QUERY_FAILED"),
    ([{"ok": False, **page()}], "SOURCE_QUERY_FAILED"),
    ([RuntimeError("read unavailable")], "SOURCE_QUERY_FAILED"),
    ([{"ok": True, "rows": []}], "SOURCE_RESPONSE_INVALID"),
])
def test_invalid_or_incomplete_evidence_blocks_the_decision(monkeypatch, pages, code):
    with pytest.raises(pipeline.DailySignSyncError) as failure:
        collect(monkeypatch, *pages, problem_retry_attempts=1)
    assert failure.value.code == code


def test_no_default_account_and_no_call_for_missing_binding(monkeypatch):
    read = Mock()
    monkeypatch.setattr(pipeline, "call_http_service", read)
    with pytest.raises(pipeline.DailySignSyncError) as failure:
        pipeline.collect_daily_exemptions({}, account_id=" ", now=NOW)
    assert failure.value.code == "ACCOUNT_AMBIGUOUS"
    read.assert_not_called()

@pytest.mark.parametrize("site", [None, "7390004", ""])
def test_wrong_login_site_is_not_proof_of_zero_or_another_complete_page(monkeypatch, site):
    empty = page()
    empty["data"]["source_site_code"] = site
    second = page(registration("b"), total=2)
    second["data"]["source_site_code"] = site
    for batch in ((empty,), (page(registration("a"), total=2), second)):
        with pytest.raises(pipeline.DailySignSyncError) as failure:
            collect(monkeypatch, *batch)
        assert failure.value.code == "SOURCE_SITE_MISMATCH"
