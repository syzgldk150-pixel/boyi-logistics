"""Read-only receipt cross-checks with real query adapters and synthetic platform replies."""
import asyncio
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agent.boyi_mcp import ToolProblem, receipt_review as review
from shared.identity_permissions import IdentityAccess

ACCESS = IdentityAccess(person_id="fixture", active=True, agent={"business.query": "direct"},
                        console={"business.query": "view"})
PRINCIPAL = {"authenticated_by": "mcp_client", "actor_type": "mcp", "actor_id": "7", "roles": ["admin"]}
_ORDER = dict(platform="ronghui", waybill_no="R90000000001", receipt_no="H00077", direction="send",
              date_from="2026-12-01", date_to="2026-12-07")


def _source(order=_ORDER, *, count=1, row=None, pictures=None):
    target = {k: order[k] for k in ("platform", "waybill_no")}
    record = {**target, "direction": order["direction"], "receipt_no": order["receipt_no"],
              "photo_count": 1, "audit_status": "待审核", "receipt_status": "已返单",
              "signed_confirmed": "已签收", "attachments": ["不可回显"], **(row or {})}
    answers = [
        {"ok": True, "data": {"rows": [record] * min(count, 20), "complete": True,
                              "pagination": {"page": 1, "page_size": 20, "total": count}}},
        {"ok": True, "data": {**target, "sign_photos": ["不可回显"], "receipt_photos": ["不可回显"],
                              **(pictures or {})}},
    ]
    return SimpleNamespace(invoke=AsyncMock(side_effect=answers))


def _run(business, arguments=_ORDER, *, access=ACCESS, principal=PRINCIPAL, fresh=ACCESS):
    return asyncio.run(review.execute(review.NAME, arguments, access=access, business=business, principal=principal,
                                      refresh_access=AsyncMock(return_value=fresh)))


@pytest.mark.parametrize("fields", [
    {"platform": "best"}, {"direction": "both"}, {"receipt_no": ""}, {"receipt_no": "H00077\n"},
    {"receipt_no": "R90000000001"}, {"waybill_no": "R900000000010001"}, {"waybill_no": "R9"},
    {"date_to": "2026-12-08"}, {"date_to": "2026-11-30"}, {"date_to": "2026-12-32"},
    {"platform": "yunda", "waybill_no": "8100000001", "direction": "receive"},
    {"photo_count": 1}, {"rows": []}, {"actor_id": "1"}, {"confirm": True}, {"page": 2},
    {"result": "passed"}, {"price": 0}, {"reason": "不可回显"},
])
def test_invalid_scope_never_queries(fields):
    service = _source()
    with pytest.raises(ToolProblem) as error:
        _run(service, {**_ORDER, **fields})
    assert "不可回显" not in str(error.value)
    service.invoke.assert_not_awaited()


def test_fresh_authorization_and_private_identity_required():
    assert review.REQUIRES == {"query_receipts", "query_delivery_photos", "precheck_receipt"}
    assert not review.allowed(ACCESS, "receipts-audit")
    for denied in (replace(ACCESS, active=False), replace(ACCESS, console={}), replace(ACCESS, agent={})):
        service = _source()
        with pytest.raises(ToolProblem):
            _run(service, access=denied)
        service.invoke.assert_not_awaited()
    for patch in ({"actor_type": "console"}, {"roles": ["super_admin"]}, {"actor_id": "test"}):
        service = _source()
        with pytest.raises(ToolProblem):
            _run(service, principal={**PRINCIPAL, **patch})
        service.invoke.assert_not_awaited()
    for changed in (None, replace(ACCESS, person_id="other"), replace(ACCESS, agent={})):
        service = _source()
        with pytest.raises(ToolProblem):
            _run(service, fresh=changed)
        service.invoke.assert_awaited_once()


@pytest.mark.parametrize("platform,no,receipt,direction", [
    ("ronghui", "R90000000001", "H00077", "send"), ("ronghui", "R90000000001", "H00077", "receive"),
    ("yunda", "8100000001", "8800000001", "send"),
])
def test_exact_projection_and_no_write_or_photo_exposure(platform, no, receipt, direction):
    order = {**_ORDER, "platform": platform, "waybill_no": no, "receipt_no": receipt, "direction": direction}
    service = _source(order)
    result = _run(service, order)
    assert result["status"] == "cross_checked" and result["audit_state"] == "pending"
    assert result["photo_counts_match"] is True and not result["missing"]
    assert not result["executed"] and not result["approval_submitted"] and "不可回显" not in str(result)
    assert [call.args[0] for call in service.invoke.await_args_list] == ["receipts-query", "waybill-photos"]
    records, photos = service.invoke.await_args_list
    assert records.args[1] == {"platform": platform, "direction": direction, "date_from": order["date_from"],
                               "date_to": order["date_to"], "page": 1, "page_size": 20, "exact_waybill_no": no}
    assert photos.args[1] == {"platform": platform, "waybill_no": no}


@pytest.mark.parametrize("count,row,status", [
    (0, {}, "no_data"), (2, {}, "ambiguous"), (21, {}, "incomplete"),
    (1, {"receipt_no": "H00080"}, "identity_unconfirmed"), (1, {"receipt_no": None}, "identity_unconfirmed"),
])
def test_no_guessing_from_non_unique_or_missing_identity(count, row, status):
    source = _source(count=count, row=row)
    result = _run(source)
    assert result["status"] == status and result["missing"]
    assert result["record_count"] == count and "visible_receipt_photo_count" not in result
    source.invoke.assert_awaited_once()


@pytest.mark.parametrize("row", [
    {"platform": "yunda"}, {"waybill_no": "R90000000003"}, {"direction": "receive"}, {"photo_count": None},
])
def test_rejects_mixed_sources_before_photo_lookup(row):
    source = _source(row=row)
    with pytest.raises(ToolProblem):
        _run(source)
    source.invoke.assert_awaited_once()


@pytest.mark.parametrize("audit,state", [
    ("审核通过", "approved"), ("已审核", "reviewed_without_outcome"), ("审核不通过", "rejected"),
    ("待客方审核", "pending"), ("1", "unknown"), ("已返单", "unknown"), ("不可回显", "unknown"), (None, "unknown"),
])
def test_audit_result_must_be_explicit(audit, state):
    result = _run(_source(row={"audit_status": audit}))
    assert result["audit_state"] == state and "不可回显" not in str(result)
    assert ("audit_status" in result["missing"]) == (state == "unknown")
    assert not result["approval_submitted"]


def test_missing_zero_partial_capped_and_mismatched_counts_stay_distinct():
    partial = _run(_source(pictures={"receipt_error": "不可回显"}))
    assert partial["status"] == "incomplete" and partial["visible_receipt_photo_count"] is None
    assert partial["photo_counts_match"] is None and "不可回显" not in str(partial)
    zero = _run(_source(row={"photo_count": 0}, pictures={"receipt_photos": []}))
    assert zero["status"] == "incomplete" and zero["visible_receipt_photo_count"] == zero["record_photo_count"] == 0
    assert "record_photos" in zero["missing"] and "visible_receipt_photos" in zero["missing"] and zero["blockers"]
    capped = _run(_source(row={"photo_count": 12}, pictures={"receipt_photos": ["example"] * 12}))
    assert capped["status"] == "incomplete" and capped["photo_counts_match"] is None
    different = _run(_source(row={"photo_count": 2, "audit_status": "审核通过"}))
    assert different["status"] == "count_mismatch" and different["audit_state"] == "approved"
    unavailable = _run(_source(pictures={"waybill_no": "R90000000002"}))
    assert unavailable["status"] == "incomplete" and "visible_receipt_photo_count" not in unavailable
    assert "photo_query" in unavailable["missing"]


def test_private_mcp_requires_exact_grants_and_advertises_read_only():
    import json
    import secrets

    from agent.boyi_mcp.http import parse_grants
    from tests.test_boyi_mcp_batch import _session
    from tests.test_boyi_mcp_server import _app, _grant

    key = secrets.token_urlsafe(32)
    granted = review.REQUIRES | {review.NAME}
    grant = {**_grant(key), "tools": sorted(granted), "platforms": ["ronghui"]}
    for missing in review.REQUIRES:
        with pytest.raises(ValueError):
            parse_grants(json.dumps([{**grant, "tools": sorted(granted - {missing})}]))
    with pytest.raises(ValueError):
        parse_grants(json.dumps([{**grant, "platforms": ["best"]}]))

    async def run():
        app = _app(key, binding=grant)
        app.state.access = replace(ACCESS, person_id=app.state.access.person_id)
        app.state.business.invoke = _source().invoke
        async with _session(app, key) as session:
            tool, = [t for t in (await session.list_tools()).tools if t.name == review.NAME]
            assert tool.annotations.readOnlyHint and tool.annotations.idempotentHint
            assert not tool.annotations.destructiveHint and tool.annotations.openWorldHint
            assert tool.inputSchema["properties"]["platform"]["enum"] == ["ronghui"]
            denied = await session.call_tool(review.NAME, {**_ORDER, "platform": "yunda"})
            assert denied.isError and denied.structuredContent["code"] == "INVALID_INPUT"
            result = await session.call_tool(review.NAME, _ORDER)
            assert not result.isError and result.structuredContent["status"] == "cross_checked"
            assert "不可回显" not in result.content[0].text
            assert app.state.business.invoke.await_count == 2
        app.state.access = replace(app.state.access, console={})
        async with _session(app, key) as session:
            assert review.NAME not in {t.name for t in (await session.list_tools()).tools}
            assert (await session.call_tool(review.NAME, _ORDER)).isError

    asyncio.run(run())
