"""The host must refuse a charged or ambiguous response before any carrier write."""
from unittest.mock import Mock

import pytest

from agent.tms_runtime.scripts import original_page_processing as original
from shared.automatic_service_rules import automatic_reply_blocked, requires_review, ronghui_work_order_reply_blocked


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


def _pending_reminder():
    row = {"WORK_ORDER_CODE": "W1", "BILL_CODE": "B1", "WORK_TYPE": "咨询单", "WORK_NAME": "催派送-已到网点",
           "WORK_CONTENT": "请核实预计派送时间，30min内回电。",
           "WORK_STATE": "待责任方响应", "RESPONSIBLE_PARTY": "测试站", "VERDICT_STATUS": 0,
           "WORK_VERDICT_STATE": "待裁定", "VERDICT_DATE": None, "VERDICT_STATUS_TEXT": None,
           "APPEAL_STATUS": None, "APPEAL_DATE": None, "APPEAL_CLAIM_AMOUNT": None,
           "HANDLE_VERDIST_CONTENT": None, "HANDLE_APPEAL_CONTENT": None}
    for prefix in ("VERDICT", "APPEAL"):
        row[prefix + "_COMP_AMOUNT"] = None
        for i in (1, 2, 3):
            row[f"{prefix}_DEDUCT_AMOUNT{i}"] = None
            row[f"{prefix}_DEDUCT_SITE{i}"] = None
            row[f"{prefix}_DEDUCT_SITE_CODE{i}"] = None
    return row


def _pending_notice():
    return {**_pending_reminder(), "WORK_TYPE": "通知类-无需响应完结", "WORK_NAME": "运输物流信息咨询",
            "WORK_CONTENT": "请告知测试站营业时间", "WORK_VERDICT_STATE": None, "VERDICT_STATUS": None}


@pytest.mark.parametrize("make_row", [_pending_reminder, _pending_notice])
def test_only_the_inactive_ronghui_template_is_exempt_and_native_row_is_unchanged(make_row):
    row = make_row()
    assert len([k for k, v in row.items() if requires_review({k: v})]) == 21
    assert automatic_reply_blocked(row, "WORK_CONTENT", "已收到")
    assert not ronghui_work_order_reply_blocked(row, "已收到")
    assert row == make_row()
    assert ronghui_work_order_reply_blocked(row, "同意退款")
    for key in row:
        if requires_review({key: row[key]}):
            assert ronghui_work_order_reply_blocked({**row, key: 1}, "已收到")
            assert ronghui_work_order_reply_blocked({k: v for k, v in row.items() if k != key}, "已收到")


def test_ronghui_notice_requires_exact_type_and_explicit_nulls():
    row = _pending_notice()
    for key in ("WORK_TYPE", "WORK_VERDICT_STATE", "VERDICT_STATUS", "APPEAL_STATUS"):
        assert ronghui_work_order_reply_blocked({k: v for k, v in row.items() if k != key}, "收到")
    for changes in ({"WORK_TYPE": "咨询单"}, {"WORK_TYPE": "通知类-其他"}, {"WORK_VERDICT_STATE": "待裁定"},
                    {"VERDICT_STATUS": 0}, {"VERDICT_STATUS": ""}, {"APPEAL_STATUS": 0},
                    {"VERDICT_COMP_AMOUNT": 0}, {"HANDLE_APPEAL_CONTENT": "核实中"}):
        assert ronghui_work_order_reply_blocked({**row, **changes}, "收到")
    without_slots = {k: v for k, v in row.items() if not requires_review({k: v})}
    assert ronghui_work_order_reply_blocked(without_slots, "收到")


@pytest.mark.parametrize("make_row", [_pending_reminder, _pending_notice])
@pytest.mark.parametrize("changes", [
    {"VERDICT_STATUS": 1}, {"VERDICT_STATUS": False}, {"WORK_VERDICT_STATE": "已裁定"}, {"APPEAL_STATUS": 1},
    {"VERDICT_DATE": "2026-04-01"}, {"APPEAL_SITE": "测试站"}, {"HANDLE_VERDIST_CONTENT": "待跟进"},
    {"VERDICT_DEDUCT_AMOUNT1": ""}, {"VERDICT_DEDUCT_AMOUNT4": None}, {"APPEAL_CLAIM_AMOUNT": 0.01},
    {"CODAmount": None}, {"paymentFee": "0.01"}, {"WORK_CONTENT": "请赔付"}, {"WORK_CONTENT": None},
    {"notes": [{"text": "要求责任认定"}]}, {"memo": {"VERDICT_COMP_AMOUNT": None}},
])
def test_ronghui_exemption_never_covers_fees_or_ambiguous_evidence(make_row, changes):
    assert ronghui_work_order_reply_blocked({**make_row(), **changes}, "收到")


@pytest.mark.parametrize("make_row", [_pending_reminder, _pending_notice])
@pytest.mark.parametrize("case", ["pending", "handled", "already_responded", "changed_site", "changed_bill",
                                  "changed_kind", "changed_name", "history_fee", "history_partial", "history_missing",
                                  "history_error", "decision", "outgoing_fee"])
def test_scheduled_ronghui_response_only_saves_first_safe_reply(monkeypatch, case, make_row):
    from agent.tms_runtime import monitoring_ronghui as monitor

    row = make_row()
    item = {k: row[k] for k in ("BILL_CODE", "WORK_TYPE", "WORK_NAME")}
    item["external_id"] = row["WORK_ORDER_CODE"]
    row.update({"handled": {"WORK_STATE": "待责任方处理"}, "changed_site": {"RESPONSIBLE_PARTY": "其他站"},
                "changed_bill": {"BILL_CODE": "B2"}, "changed_kind": {"WORK_TYPE": "其他"},
                "changed_name": {"WORK_NAME": "其他"}, "decision": {"VERDICT_DEDUCT_AMOUNT3": 15}}.get(case, {}))
    history = [{"HANDLE_CONTENT": {"history_fee": "客户要求退款", "history_missing": None}.get(case, row["WORK_CONTENT"])}]
    read = Mock(return_value=(history, 2 if case == "history_partial" else 1))
    if case == "history_error":
        read.side_effect = monitor.RonghuiMonitoringError("不可用")
    monkeypatch.setattr(monitor, "_read_history", read)
    user = {"loginSiteName": "测试站", "loginSiteCode": "S1", "loginEmpName": "测试员工", "loginEmpCode": "E1"}
    monkeypatch.setattr(original, "_user_info", lambda *_: user)
    monkeypatch.setattr(original.base, "_resolve_ronghui_page_context", lambda *_: {})
    monkeypatch.setattr(original, "_work_order", lambda *_: (row, [row]))
    monkeypatch.setattr(original, "_find", lambda *_: [{}] if case == "already_responded" else [])
    monkeypatch.setattr(original, "_subpage_context", lambda *_: {})
    monkeypatch.setattr(original, "_server_now", lambda *_: "2026-04-01 09:00:00")
    reserve, save, verify = Mock(), Mock(return_value={"success": True}), Mock(return_value=None)
    monkeypatch.setattr(original, "_save", save)
    monkeypatch.setattr(original, "_automatic_response_check", verify)
    reply = "同意退款" if case == "outgoing_fee" else "已收到，将核实进度。"
    request = {"kind": "work_order", "operation": "respond", "item": item,
               "payload": {"automatic": True, "HANDLE_CONTENT": reply}}

    if case == "pending":
        result = original.run("ronghui", "process", object(), request, before_send=reserve)
        assert result["verified"] and result["external_id"] == "W1"
        reserve.assert_called_once_with(row)
        save.assert_called_once()
        assert save.call_args.args[2][0][1][0]["HANDLE_CONTENT"] == reply
        verify.assert_called_once()
    else:
        with pytest.raises(original.ProcessingError) as exc:
            original.run("ronghui", "process", object(), request, before_send=reserve)
        assert exc.value.code == "REPLY_RULE_REJECTED"
        reserve.assert_not_called()
        save.assert_not_called()
        verify.assert_not_called()


@pytest.mark.parametrize("case, expected, attempts", [
    ("immediate", None, 1), ("delayed_detail", None, 2), ("delayed_state", None, 3),
    ("read_timeout", None, 2), ("closed_after_second", None, 1),
    ("missing", "detail_missing", 3), ("other_response_only", "detail_missing", 3),
    ("bad_guid", "detail_missing", 3), ("ambiguous_detail", "conflict", 1),
    ("wrong_order", "conflict", 1), ("wrong_author", "conflict", 1),
    ("wrong_site", "conflict", 1), ("wrong_content", "conflict", 1),
    ("missing_time", "conflict", 1), ("wrong_action", "conflict", 1),
    ("wrong_bill", "conflict", 1), ("ambiguous_order", "conflict", 1),
    ("missing_order", "state_unavailable", 3), ("no_response_date", "state_pending", 3),
    ("unrelated_time", "state_pending", 3), ("still_pending", "state_pending", 3),
    ("expired_login", "read_unavailable", 1), ("state_failure", "state_unavailable", 3),
    ("missing_finish_time", "state_pending", 3), ("invalid_time", "state_pending", 3),
    ("split_evidence", "state_pending", 3), ("finish_too_early", "state_pending", 3),
])
def test_automatic_response_requires_this_exact_follow_up_and_current_order(monkeypatch, case, expected, attempts):
    from agent.tms_runtime import monitoring_ronghui as monitor

    before = _pending_notice()
    sent = {"WORK_ORDER_CODE": "W1", "GUID": "our-detail", "HANDLE_CONTENT": "已收到",
            "HANDLE_SITE_CODE": "S1", "HANDLE_MAN_CODE": "E1", "HANDLE_DATE": "2026-04-01 09:00:00"}
    own = {**sent, "HANDLE_STATE": "工单跟进"}
    later = {**own, "GUID": "another", "HANDLE_DATE": "2026-04-01 09:01:00", "HANDLE_CONTENT": "另一次跟进"}
    after = {**before, "WORK_STATE": "待责任方处理", "RESPONSE_DATE": sent["HANDLE_DATE"]}
    if case in ("missing_finish_time", "finish_too_early"):
        after.update(WORK_STATE="已完结", OVER_TIME=None if case == "missing_finish_time" else "2026-04-01 08:59:59")
    if case == "invalid_time":
        after["RESPONSE_DATE"] = sent["HANDLE_DATE"] = own["HANDLE_DATE"] = "invalid"
    reads, sleeps = [], []
    changes = {"bad_guid": {"GUID": "other"}, "wrong_order": {"WORK_ORDER_CODE": "W2"},
               "wrong_author": {"HANDLE_MAN_CODE": "E2"}, "wrong_site": {"HANDLE_SITE_CODE": "S2"},
               "wrong_content": {"HANDLE_CONTENT": "不同内容"}, "missing_time": {"HANDLE_DATE": None},
               "wrong_action": {"HANDLE_STATE": "工单完结"}}
    own.update(changes.get(case, {}))

    def read(session, parent, call, params, *, timeout):
        assert 0 < timeout <= 3
        if call == "FIND_TAB_WORK_ORDER_DETAILS":
            assert params == {"WORK_ORDER_CODE": "W1", "HANDLE_STATE": 2}
            reads.append(call)
            if case == "expired_login":
                raise original.base.TMSAuthStateError("AUTH_REQUIRED", "private error")
            if case == "read_timeout" and len(reads) == 1:
                raise TimeoutError
            if (case == "missing" or (case == "delayed_detail" and len(reads) == 1)
                    or (case == "split_evidence" and len(reads) > 1)):
                return [], 0
            if case in ("closed_after_second", "other_response_only"):
                after.update(WORK_STATE="已完结", RESPONSE_DATE=later["HANDLE_DATE"], OVER_TIME="2026-04-01 09:02:00")
                return ([later, own], 2) if case == "closed_after_second" else ([later], 1)
            return ([own, own], 2) if case == "ambiguous_detail" else ([own], 1)
        assert call == "FIND_TAB_WORK_ORDER"
        assert params == {k: before[k] for k in ("BILL_CODE", "WORK_TYPE", "WORK_NAME")}
        if case == "state_failure":
            raise monitor.RonghuiMonitoringError("private error")
        if case == "missing_order":
            return [], 0
        if case in ("still_pending", "split_evidence") or (case == "delayed_state" and len(reads) < 3):
            return [before], 1
        if case == "wrong_bill":
            return [{**after, "BILL_CODE": "B2"}], 1
        if case in ("no_response_date", "unrelated_time"):
            after["RESPONSE_DATE"] = None if case == "no_response_date" else later["HANDLE_DATE"]
        return ([after, after], 2) if case == "ambiguous_order" else ([after], 1)

    monkeypatch.setattr(monitor, "_read", read)
    monkeypatch.setattr(original.time, "sleep", sleeps.append)
    assert original._automatic_response_check(object(), {}, before, sent) == expected
    assert len(reads) == attempts and sleeps == [0.5, 1.5][:attempts - 1]
