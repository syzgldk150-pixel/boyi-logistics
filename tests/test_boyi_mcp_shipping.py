"""Order matching must be exact, current and complete."""
import asyncio
from datetime import timedelta
from pathlib import Path
from runpy import run_path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agent.boyi_mcp import ToolProblem, native_orders as native, order_watch as orders
from shared.automation_project_authorization import canonical_sha256
from tests.test_boyi_mcp_order_watch_mysql import DRAFT, BILL, SHIPPING, _issued, _source

REVIEW = run_path(str(Path(__file__).resolve().parents[1] /
                      "agent/service_v2_plugins/transport_desk_v2/payload/decisions.py"))["review"]


@pytest.mark.parametrize("patch", [
    {"receiver_phone": "138****9999"}, {"volume_m3": "0"}, {"weight_kg": "-1"},
    {"receiver_name": "＊＊甲"}, {"goods_name_lines": "货物\n另一种货"}, {"open_date": "2021-02-19"},
    {"fee": "0"}, {"quantity_lines": "0"}, {"receiver_address": ""}, {"destination_site": "…"},
])
def test_requires_exact_identity_and_no_money(patch):
    with pytest.raises(ToolProblem):
        native.fingerprint("ronghui", native.today(), {**DRAFT, **patch})


@pytest.mark.parametrize(("patch", "expected"), [
    ({"cod_amount": "0", "to_pay_amount": "0.0000"}, "zero"), ({"insurance_amount": "2.5"}, "due"),
    ({"payment_method": "到付"}, "due"), ({"cod_amount": "-500"}, "unknown"),
    ({"payment_method": "部分现付＋到 付"}, "due"), ({"payment_method": "代\u200b收货款"}, "due"),
    ({"payment_method": "ＣＯＤ"}, "due"), ({"payment_method": "现付"}, "zero"),
    ({"payment_method": {"value": "到付"}}, "unknown"), ({"payment_method": "月结+加收"}, "due"),
    ({"cod_amount": None}, "unknown"), ({"cod_amount": None, "to_pay_amount": "1"}, "due"),
    ({"to_pay_amount": 0.0}, "unknown"), ({"cod_amount": "0e1"}, "unknown"), ({"cod_amount": False}, "unknown"),
])
def test_funds_have_no_default(patch, expected):
    assert native.funds(_issued(native.today(), **patch)) == expected


@pytest.mark.parametrize(("condition", "expected"), [
    ("new", None), ("hidden", "incomplete_candidates"), ("hidden_before", None), ("matching_twice", "ambiguous"),
    ("unrelated", "not_observed"), ("changed_account", "conflict"), ("was_present", "conflict"),
    ("new_scope", "source_changed"), ("signed_disagrees", "detail_disagreement"), ("altered", "details_changed"),
    ("cancelled", "unconfirmed"), ("no_date", "read_error"), ("missing_day", "date_or_record_changed"),
    ("mismatch", "read_error"), ("extra_detail", "read_error"), ("detail_failure", "read_error"),
])
def test_no_ambiguous_or_stale_match(monkeypatch, condition, expected):
    day = native.today()
    if condition == "missing_day":
        day -= timedelta(days=1)
    primary = _issued(day, status="cancelled" if condition == "cancelled" else "in_transit")
    other_no = "R99999999901"
    other = _issued(day, waybill_no=other_no, source_record_id=other_no)
    material = [primary]
    if condition.startswith("hidden"):
        material.append({**other, "receiver_phone": "138****0000"})
    elif condition == "matching_twice":
        material.append(other)
    elif condition in ("missing_day", "unrelated"):
        material = [{**other, "receiver_name": "另一位收件方"}]
    if condition == "no_date":
        primary["open_date"] = ""
    identity, evidence = native.fingerprint("ronghui", day, DRAFT)

    def call():
        accounts, resolve = _source(material, day=day)(["ronghui"])
        instance = resolve("ronghui")
        def exact(number):
            if condition == "signed_disagrees":
                return [{**primary, "status": "signed"}]
            if condition == "altered":
                return [{**primary, "receiver_name": "另一位收件方"}]
            if condition == "mismatch":
                return [other]
            if condition == "extra_detail":
                return [primary, primary]
            if condition == "detail_failure":
                raise TimeoutError("sensitive")
            return [primary]

        from agent.send_waybills_business import WaybillQuerySource
        snapshot = native._collect("ronghui", day, accounts, lambda _: WaybillQuerySource(
            instance.scope, instance.fetch_day, exact))
        row = dict(platform="ronghui", business_day=day, scope_hash=snapshot.scope, waybill_no=None,
                   fields=sorted(DRAFT), identity_hash=identity, evidence_hash=evidence, before=(), account_hash=None)
        if condition == "hidden_before":
            row["before"] = [canonical_sha256(other_no)]
        if condition == "changed_account":
            row["account_hash"] = "b" * 64
        if condition == "was_present":
            row["before"] = [canonical_sha256(BILL)]
        if condition == "new_scope":
            row["scope_hash"] = "a" * 64
        monkeypatch.setattr(native, "snapshot", AsyncMock(return_value=snapshot))
        async def read(**kwargs):
            return await kwargs["handler"]()
        return asyncio.run(orders._record(SimpleNamespace(invocations=SimpleNamespace(call_read=read)), row))

    if expected == "read_error":
        with pytest.raises(ToolProblem) as err:
            call()
        assert "sensitive" not in str(err.value)
        return
    record, reason, current = call()
    assert current.day == day and reason == expected
    assert (record.number if record else None) == (BILL if expected is None else None)


@pytest.mark.parametrize("patch", [
    {"funds": "due", "note": "ignored"}, {"printing": "send"}, {"funds": 0}, {"receipt": False},
    {"platform": "other"}, {"kind": "unknown"}, {"shipment": "canceled"},
])
def test_plugin_does_not_accept_unreviewed_facts(patch):
    with pytest.raises((KeyError, ValueError)):
        REVIEW([{**SHIPPING, **patch}])


def test_shipping_actions_are_suggestions_not_authority():
    rows = [SHIPPING, {**SHIPPING, "funds": "due"}, {**SHIPPING, "funds": "unknown"},
            {**SHIPPING, "platform": "yunda"}, {**SHIPPING, "shipment": "signed"},
            {**SHIPPING, "shipment": "cancelled"}, {**SHIPPING, "printing": "queued"}]
    result = REVIEW(rows)
    assert result["facts_sha256"] == canonical_sha256(rows)
    assert [item["next"] for item in result["decisions"]] == [
        "first_copy", "human_funds", "verify_funds", "human_print", "review_receipt", "human_exception", "track"]

@pytest.mark.parametrize(("facts", "proposed", "expected"), [
    ({**SHIPPING, "funds": "due"}, "first_copy", "human_funds"),
    ({**SHIPPING, "funds": "unknown"}, "track", "verify_funds"),
    ({**SHIPPING, "printing": "queued"}, "first_copy", "human_exception"),
    ({"kind": "delivery", "platform": "ronghui", "funds": "zero", "proof": "ready"}, "verified", "human_exception"),
    ({"kind": "delivery", "platform": "ronghui", "funds": "due"}, "sign", "human_funds"),
    ({"kind": "delivery", "platform": "ronghui", "funds": None}, "archive", "verify_funds"),
    ({"kind": "service", "platform": "ronghui", "risk": "money", "ready": True}, "acknowledge", "human_funds"),
    ({"kind": "service", "platform": "ronghui", "risk": "unknown"}, "acknowledge", "human_exception"),
])
def test_host_guards_even_structurally_valid_plugin_output(facts, proposed, expected):
    async def record(route, invocation):
        return {"arguments_json": invoke.call_args.kwargs["inputs"], "status": "COMPLETED",
                "result_json": {"status": "SUCCESS", "meta": {"source_system": "transport",
                "pagination_complete": True, "record_count": 1}, "data": {
                "facts_sha256": canonical_sha256([facts]), "decisions": [{"index": 0, "next": proposed}]}}}
    invoke = AsyncMock(return_value={"status": "COMPLETED", "invocation_id": "a"})
    bridge = SimpleNamespace(grant=SimpleNamespace(platforms=["ronghui"]), binding=lambda _: True, record=record,
                             invoke=invoke)
    assert asyncio.run(orders.desk.decisions(bridge, [facts])) == [expected]
