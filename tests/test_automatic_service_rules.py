"""The host must refuse a charged or ambiguous response before any carrier write."""
from unittest.mock import Mock

import pytest

from agent.tms_runtime.scripts import original_page_processing as original
from shared.automatic_service_rules import automatic_reply_blocked, requires_review


@pytest.mark.parametrize("source", [
    {"DEDUCT_AMOUNT": 0.01}, {"claimAmount": "unknown"}, {"CODE": "A", "serviceFee": "100"},
    {"CODAmount": None}, {"fee": False}, {"remark": "要求免除运费"}, {"charge": {"reply": [{"text": "赔 付"}]}},
    {"attachments": [{"title": "扣款单"}]}, {"claim": {"VERDICT": "同意"}}, {"liability": "责任认定"},
    {"message": "请返现２０元"}, {"price": "0.0001"}, {"history": ["这笔需要退款"]},
])
def test_financial_or_incomplete_evidence_is_never_automated(source):
    assert requires_review(source)


@pytest.mark.parametrize("reply", ["请支付运费", "负责理赔", "价格同意", "报价不变", "单号同上，退\u200b款",
                                    "Refund confirmed", "可以月结", 5, "", None])
def test_unattended_outgoing_reply(reply):
    assert automatic_reply_blocked({"content": "请催派"}, "content", reply)


def test_neutral_request_with_native_zeroes_and_tracking_fields():
    info = {"WORK_ORDER_CODE": "ORDER001", "feedback": "尽快派送", "WORK_CONTENT": "请核实到货时间",
            "PENALTY_AMOUNT": 0, "codAmount": "0.00", "TYPE": "咨询", "details": [{"deliverFee": 0.0}]}
    assert not automatic_reply_blocked(info, "WORK_CONTENT", "已收到，将核实进度。")


@pytest.mark.parametrize("carrier", ["ronghui", "yunda"])
@pytest.mark.parametrize(("source", "reply"), [
    ("请确认调账", "已收到"), ("催派", "已减免邮费"), (None, "已收到"), ("", "已收到"),
])
def test_fixed_work_connectors_recheck_at_last_read_before_any_save(monkeypatch, carrier, source, reply):
    item = {"external_id": "X1"}
    save = Mock(side_effect=AssertionError("no upstream write allowed"))
    if carrier == "ronghui":
        monkeypatch.setattr(original, "_user_info", lambda session: {})
        monkeypatch.setattr(original.base, "_resolve_ronghui_page_context", lambda *_: {})
        monkeypatch.setattr(original, "_work_order", lambda *_: ({"WORK_CONTENT": source}, []))
        monkeypatch.setattr(original, "_save", save)
        request = {"kind": "work_order", "operation": "respond", "item": item,
                   "payload": {"automatic": True, "HANDLE_CONTENT": reply}}
    else:
        monkeypatch.setattr(original, "_cssp_detail", lambda *_: {"compContent": source})
        monkeypatch.setattr(original, "_cssp", save)
        request = {"kind": "cssp", "operation": "prompt_resp", "item": item,
                   "payload": {"contact": "complainant", "dealContent": reply}}
    with pytest.raises(original.ProcessingError) as exc:
        original.run(carrier, "process", object(), request)
    assert exc.value.code == "REPLY_RULE_REJECTED" and "人工复核" in str(exc.value)
    save.assert_not_called()
