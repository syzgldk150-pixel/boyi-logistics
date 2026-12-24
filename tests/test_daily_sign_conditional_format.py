from copy import deepcopy
from unittest.mock import Mock
import json

import pytest

from agent.automation_plugins.connector_registry import (
    ConnectorSensitiveDataDenied, _reject_sensitive_result, _validate_schema_value,
)
from agent.automation_plugins.daily_sign_connectors_v2 import _schemas
from service_v2_plugins.sync_daily_should_sign_v2.payload.business.daily_sign_format import (
    ALERT_COLOR, QUANTITY_COLOR, QUANTITY_FORMULA, sync_quantity_format, validate_alert_tracking_numbers,
)
from tests.daily_sign_format_fixture import SheetFormats
from tools.feishu_sheet_formats import sheet_format_operation


def sync(server, rows):
    return sync_quantity_format(server, "bound-sheet", "bound", rows)


def test_growth_shrink_repeat_zero_and_return_preserve_one_rule_and_other_formats():
    server = SheetFormats()
    other = {"rule_id": "other", "properties": {"rule_type": "containsBlanks", "ranges": ["C2:C5"]}}
    server.rules.append(deepcopy(other))
    for count in [26, 30, 5, 5, 0, 3]:
        result = sync(server, count)
        assert result["verified"]
        assert len(server.rules) == 2
        assert server.rules[0] == other
        if count:
            assert server.rules[1]["properties"] == {
                "rule_type": "expression", "attrs": [{"formula": [QUANTITY_FORMULA]}],
                "style": {"back_color": QUANTITY_COLOR}, "ranges": [f"A2:L{count+1}"]}
    assert len(server.writes) == 4
    assert all(w.get("rule_id") == "rule-2" for w in server.writes[1:])
    server.rules[1]["properties"]["style"]["font"] = "bold"
    sync(server, 12)
    assert server.rules[1]["properties"]["style"]["font"] == "bold"


def test_lost_create_ack_is_read_back_without_second_write():
    server = SheetFormats()
    def operation(name, params):
        result = server(name, params)
        if name == "write_sheet_format":
            raise TimeoutError("response lost after commit")
        return result
    assert sync(operation, 26)["verified"]
    assert len(server.writes) == len(server.rules) == 1


def test_sheet_refresh_grows_and_deletes_rows_before_updating_format(monkeypatch):
    from service_v2_plugins.sync_daily_should_sign_v2.payload.business import daily_sign_sync_tool as report
    from tools.phase7_sync_common import parse_a1_range
    server = SheetFormats()
    sheet = [report.SHEET_HEADERS] + [[""] * 12 for _ in range(100)]
    def operation(name, params):
        if name in {"read_sheet_formats", "write_sheet_format"}:
            assert len(sheet) == expected_rows + 1
            return server(name, params)
        info = parse_a1_range(params["range"])
        start, end = info["start_row"] - 1, info["end_row"]
        if name == "read_sheet":
            return {"values": deepcopy(sheet[start:end])}
        if name == "write_sheet":
            sheet[start:end] = deepcopy(params["values"])
        elif name == "clear_sheet":
            del sheet[start:end]
        return {"ok": True}
    monkeypatch.setattr(report, "resolve_sheet_target", lambda *_: ("bound", "tab!A2:L101"))
    monkeypatch.setattr(report, "feishu_operation", operation)
    for expected_rows in [26, 30, 5]:
        rows = [{"tracking_number": f"R{i}", "expected_quantity": 10, "arrived_quantity": 5}
                for i in range(expected_rows)]
        result = report._sync_sheet(rows, {})
        assert result["ok"] and result["readback"]["record_count"] == expected_rows
        assert result["format_readback"]["range"] == f"A2:L{expected_rows+1}"
        assert len(server.rules) == 1


def test_missing_read_and_ambiguous_existing_rules_fail_before_format_write():
    with pytest.raises(RuntimeError, match="READ_FAILED"):
        sync(lambda *_: {"ok": True}, 26)
    server = SheetFormats()
    sync(server, 26)
    server.rules.append({**deepcopy(server.rules[0]), "rule_id": "duplicate"})
    with pytest.raises(RuntimeError, match="AMBIGUOUS"):
        sync(server, 30)
    assert len(server.writes) == 1


def test_ack_without_saved_format_never_reports_success(monkeypatch):
    from agent import feishu_readback
    monkeypatch.setattr(feishu_readback.time, "sleep", lambda _: None)
    with pytest.raises(Exception):
        sync(lambda name, _: {"rules": []} if name == "read_sheet_formats" else {"ok": True}, 5)


def test_real_sheet_ai_envelopes_and_exact_bound_write():
    from tools.phase7_sync_common import parse_a1_range
    cells = parse_a1_range("bound!A2:L29")
    cells.pop("sheet")
    _validate_schema_value({"values": {"cells": cells}},
        _schemas("daily_sign_sheet", "read_sheet_formats")[0], subject="input")
    rule = {"rule_type": "expression", "ranges": ["A2:L29"],
        "attrs": [{"formula": [QUANTITY_FORMULA]}], "style": {"back_color": QUANTITY_COLOR}}
    output = {"sheets": [{"sheet_id": "actual-tab", "sheet_name": "应签明细", "conditional_formats": [
        {"conditional_format_id": "format-id", "details": rule}]}], "total": 1, "revision": 13126}
    api = Mock(return_value={"code": 0, "data": {"output": json.dumps(output)}})
    info = Mock(return_value={"sheet_id": "actual-tab"})
    params = {"spreadsheet_token": "bound-token", "range": "title!A2:L29"}
    result = sheet_format_operation("read_sheet_formats", params, call_api=api, sheet_info=info)
    assert result == {"rules": [{"rule_id": "format-id", "properties": rule}]}
    _reject_sensitive_result(result, sensitive_identifiers=("bound-token",), reject_wrapped_identifiers=False)
    _validate_schema_value({"value": result}, _schemas("daily_sign_sheet", "read_sheet_formats")[1], subject="result")
    api.return_value = {"code": 0, "data": {"output": '{"conditional_format_id":"format-id","revision":13127}'}}
    marked = Mock()
    sheet_format_operation("write_sheet_format", {**params, "rule_id": "format-id",
        "properties": {**rule, "ranges": ["wrong-sheet!A1:Z100"]}},
        call_api=api, sheet_info=info, mark_write_started=marked)
    marked.assert_called_once()
    body = json.loads(api.call_args.args[2]["input"])
    assert body["sheet_id"] == "actual-tab" and body["operation"] == "update"
    assert body["properties"]["ranges"] == ["A2:L29"]
    assert "invoke_write" in api.call_args.args[1]


@pytest.mark.parametrize("output", [{}, {"sheets": [], "total": 1},
    {"sheets": [{"sheet_id": "different-tab", "conditional_formats": []}], "total": 0}])
def test_invalid_or_partial_api_read_cannot_look_empty(output):
    with pytest.raises(RuntimeError):
        sheet_format_operation("read_sheet_formats", {"spreadsheet_token": "bound", "range": "tab!A2:L3"},
            call_api=lambda *_a, **_k: {"code": 0, "data": {"output": json.dumps(output)}},
            sheet_info=lambda *_a, **_k: {"sheet_id": "tab"})


@pytest.mark.parametrize("value", ["https://private.example", "/private/file", "private-tab!A2:L29"])
def test_format_range_exception_does_not_allow_private_targets(value):
    with pytest.raises(ConnectorSensitiveDataDenied):
        _reject_sensitive_result({"ranges": [value]}, sensitive_identifiers=("private-tab",), reject_wrapped_identifiers=False)


def test_update_ack_without_rule_id_is_accepted_but_create_still_requires_it():
    # Feishu answers a successful update without echoing conditional_format_id;
    # the plugin's mandatory readback proves the range afterwards.
    api = Mock(return_value={"code": 0, "data": {"output": '{"revision":13128}'}})
    info = Mock(return_value={"sheet_id": "actual-tab"})
    params = {"spreadsheet_token": "bound-token", "range": "title!A2:L7",
              "properties": {"rule_type": "expression", "attrs": [{"formula": [QUANTITY_FORMULA]}]}}
    assert sheet_format_operation("write_sheet_format", {**params, "rule_id": "format-id"},
        call_api=api, sheet_info=info) == {"ok": True}
    with pytest.raises(RuntimeError, match="FEISHU_SHEET_FORMAT_ACK_MISSING"):
        sheet_format_operation("write_sheet_format", params, call_api=api, sheet_info=info)
    api.return_value = {"code": 0, "data": {"output": '{"conditional_format_id":""}'}}
    with pytest.raises(RuntimeError, match="FEISHU_SHEET_FORMAT_ACK_MISSING"):
        sheet_format_operation("write_sheet_format", {**params, "rule_id": "format-id"},
            call_api=api, sheet_info=info)


def sync_alerts(server, codes, rows=10):
    return sync_quantity_format(server, "bound-sheet", "bound", rows, alert_tracking_numbers=codes)


def _formula(rule):
    return rule["properties"]["attrs"][0]["formula"][0]


def test_alerts_replace_only_legacy_quantity_rule_and_keep_row_colors_exclusive():
    server = SheetFormats()
    sync(server, 10)
    server.rules[0]["properties"].update(has_ref=True, style={"font": "bold"})
    other = {"rule_id": "unrelated", "properties": {"rule_type": "expression",
             "attrs": [{"formula": ['=$A2="abc"']}], "style": {"back_color": ALERT_COLOR}}}
    server.rules.append(deepcopy(other))
    codes = {"001234", "1234", "R-DEMO-275", "12345678901234567890"}
    result = sync_alerts(server, codes)
    assert result["verified"] and result["alert_count"] == len(codes)
    assert result["background_color"] == QUANTITY_COLOR
    assert result["alert_background_color"] == "#F76964"
    assert "R-DEMO-275" not in json.dumps(result)
    yellow, unchanged, red = server.rules
    assert unchanged == other
    assert yellow["rule_id"] == "rule-1" == result["rule_id"]
    assert yellow["properties"]["style"] == {"font": "bold", "back_color": QUANTITY_COLOR}
    assert yellow["properties"]["has_ref"] is True
    assert red["rule_id"] == result["alert_rule_id"]
    assert red["properties"]["style"] == {"back_color": "#F76964"}
    assert red["properties"]["ranges"] == yellow["properties"]["ranges"] == ["A2:L11"]
    assert _formula(red) == (
        '=ISNUMBER(FIND("|"&IF(ISNUMBER($A2),TEXT($A2,"0"),$A2)&"|",'
        '"DAILY_SIGN_V1|001234|1234|12345678901234567890|R-DEMO-275|"))'
    )
    assert _formula(yellow) == f'=AND(NOT({_formula(red)[1:]}),{QUANTITY_FORMULA[1:]})'


def test_no_alerts_then_different_alerts_same_rows_and_range_changes_reuse_two_rule_ids():
    server = SheetFormats()
    ids = []
    for rows, codes in [(3, []), (3, ["R2", "R1"]), (3, ["R1", "R2", "R2"]),
                        (3, []), (8, ["R2"]), (2, ["R1"]), (2, ["R1"])]:
        before = len(server.writes)
        result = sync_alerts(server, codes, rows)
        assert result["alert_count"] == len(set(codes))
        assert len(server.rules) == 2
        ids.append((result["rule_id"], result["alert_rule_id"]))
        for rule in server.rules:
            assert rule["properties"]["ranges"] == [f"A2:L{rows+1}"]
            for number in ("R1", "R2"):
                assert (f"|{number}|" in _formula(rule)) == (number in codes)
        if len(ids) in (3, 7):
            assert len(server.writes) == before
    assert len(set(ids)) == 1
    assert len(server.writes) == 10


def test_large_batch_preserves_all_members_and_roundtrips_connector_contract():
    codes = [f"R{n:011}" for n in range(1000)]
    server = SheetFormats()
    validate_alert_tracking_numbers(codes)
    result = sync_alerts(server, codes, len(codes))
    assert result["alert_count"] == len(codes)
    assert sync_alerts(server, reversed(codes), len(codes)) == result
    assert len(server.writes) == 2
    for rule in server.rules:
        formula = _formula(rule)
        assert len(formula) <= 16384
        assert '"DAILY_SIGN_V1|' + "|".join(codes) + '|"' in formula.replace('"&"', '')
    response = {"value": {"rules": server.rules}}
    _validate_schema_value(response, _schemas("daily_sign_sheet", "read_sheet_formats")[1], subject="result")
    _reject_sensitive_result(response, sensitive_identifiers=("bound-sheet",), reject_wrapped_identifiers=False)


@pytest.mark.parametrize("codes", [[""], ["R1|R2"], ['R1")'], ["R1\n"], [None], "R1"])
def test_unsafe_or_incomplete_waybills_rejected_before_sheet_io(codes):
    operation = Mock()
    with pytest.raises(ValueError, match="TRACKING_NUMBER_INVALID"):
        sync_alerts(operation, codes)
    operation.assert_not_called()


def test_too_many_alerts_fail_before_any_sheet_io_without_truncation():
    codes = {f"R{n:011}" for n in range(1400)}
    operation = Mock()
    with pytest.raises(ValueError, match="FORMULA_TOO_LONG"):
        validate_alert_tracking_numbers(codes)
    with pytest.raises(ValueError, match="FORMULA_TOO_LONG"):
        sync_alerts(operation, codes, len(codes))
    operation.assert_not_called()


def test_rule_capacity_and_ambiguous_ownership_checked_before_mutation():
    server = SheetFormats()
    server.rules = [{"rule_id": str(n), "properties": {"rule_type": "containsText"}} for n in range(19)]
    with pytest.raises(RuntimeError, match="RULE_LIMIT"):
        sync_alerts(server, {"R1"})
    assert not server.writes
    server.rules.pop()
    sync_alerts(server, {"R1"})
    assert len(server.rules) == 20
    server.rules[0] = {**deepcopy(server.rules[-2]), "rule_id": "other"}
    with pytest.raises(RuntimeError, match="AMBIGUOUS"):
        sync_alerts(server, {"R2"})
    assert len(server.writes) == 2
    server.rules[0]["properties"]["attrs"][0]["formula"][0] += "+1"
    with pytest.raises(RuntimeError, match="AMBIGUOUS"):
        sync_alerts(server, {"R3"})
    assert len(server.writes) == 2


def test_lost_write_ack_and_second_mutation_cannot_mask_first_rule_loss(monkeypatch):
    from agent import feishu_readback
    monkeypatch.setattr(feishu_readback.time, "sleep", lambda _: None)
    server = SheetFormats()

    def lost_ack(name, params):
        result = server(name, params)
        if name == "write_sheet_format":
            raise TimeoutError("response lost after commit")
        return result

    assert sync_alerts(lost_ack, {"R1"})["verified"]
    assert len(server.writes) == len(server.rules) == 2

    def corrupt(name, params):
        result = server(name, params)
        if name == "write_sheet_format" and len(server.writes) == 4:
            server.rules[0]["properties"]["ranges"] = ["A2:L2"]
        return result

    with pytest.raises(Exception, match="fresh readback did not match"):
        sync_alerts(corrupt, {"R2"})
    assert len(server.writes) == 4


def test_unchanged_sheet_refresh_recolors_without_rewriting_any_of_the_twelve_columns(monkeypatch):
    from service_v2_plugins.sync_daily_should_sign_v2.payload.business import daily_sign_sync_tool as report

    server = SheetFormats()
    rows = [{"tracking_number": "R1", "expected_quantity": 2, "arrived_quantity": 1,
             "delivery_method": "派送", "calculation_trace": {"r13_publication": {
                 "problemType": "开单为自提件", "problemRegisterDate": "2026-12-22 14:36:30",
                 "problemCause": "自提", "problemRegisterSite": "邵阳大祥S站",
             }}}]
    snapshot = [report.SHEET_HEADERS, *report._build_ledger_sheet_values(rows)]

    def operation(name, params):
        if name == "read_sheet":
            assert params["range"] == "tab!A1:L2"
            return {"values": deepcopy(snapshot)}
        assert name in {"read_sheet_formats", "write_sheet_format"}
        assert params["range"] == "tab!A2:L2"
        return server(name, params)

    monkeypatch.setattr(report, "resolve_sheet_target", lambda *_: ("bound", "tab!A2:L2"))
    monkeypatch.setattr(report, "feishu_operation", operation)
    for alerts in ({"R1"}, set(), {"R1"}):
        result = report._sync_sheet(rows, {}, alert_tracking_numbers=alerts)
        assert result["unchanged"] and not result["written"]
        assert result["format_readback"]["alert_count"] == len(alerts)
        assert len(server.rules) == 2
        assert ("|R1|" in _formula(server.rules[0])) == bool(alerts)
    assert len(server.writes) == 6
