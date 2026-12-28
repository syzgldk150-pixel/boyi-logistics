"""Real Direct admission and label drawing, with memory storage and no printer or platform."""
import asyncio
from contextlib import contextmanager, nullcontext
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest

from agent import driver_printer_settings
from agent.automation_plugins.direct_invocation import DirectPluginInvocationService, public_invocation
from agent.boyi_mcp import ToolProblem, printing
from agent.tms_runtime import driver_delivery as office
from agent.tms_runtime import platform_waybill_print as labels
from shared.identity_permissions import IdentityAccess

_TARGET = {"platform": "ronghui", "waybill_no": "R90000000001"}
_ACTOR = {"actor_id": "42", "actor_type": "mcp", "authenticated_by": "mcp_client", "roles": ["admin"]}
_REVISION = "a" * 32
_REAL_LOG = labels.ronghui_record_print
_REAL_LABEL = labels.ronghui_label


class Journal:
    def __init__(self):
        self.by_id = {}

    def by_request(self, key):
        return next((dict(r) for r in self.by_id.values() if r["request_key_sha256"] == key), None)

    def create(self, row, **_kwargs):
        assert not self.by_request(row["request_key_sha256"])
        self.by_id[row["invocation_id"]] = dict(row)
        return dict(row)

    def update(self, invocation_id, *, status, result=None, **kwargs):
        row = self.by_id[invocation_id]
        row.update(status=status, result_json=result, **kwargs)
        return dict(row)


class Direct(DirectPluginInvocationService):
    def get(self, invocation_id):
        return public_invocation(self.repository.by_id[invocation_id])


def _access(level="operate", query=True, active=True):
    return IdentityAccess(active=active, person_id="verified-person",
                          console={"waybill.write": level}, agent={"business.query": "direct"} if query else {})


def _direct(journal):
    return Direct(journal, SimpleNamespace(), None, release_hold_provider=lambda: False)


@pytest.fixture
def station(monkeypatch):
    journal = Journal()
    device = dict(host="100.64.0.2", printer="测试主面单", revision=_REVISION, source="saved")
    source = dict(status="pending", open_date="2026-12-15", source_account_id="mock-source",
                  waybill_no=_TARGET["waybill_no"])
    row = {"BILL_CODE": _TARGET["waybill_no"], "SEND_MAN": "不应回显"}
    data = labels.ronghui_label_data(row, datetime(2026, 12, 15))
    calls = labels.ronghui_label_calls(data, xcx_image="inline", site_type="")
    label = {"calls": calls, "print_count": 0}
    state = SimpleNamespace(device=device, journal=journal, label=label, rows=[source],
                            browser=Mock(return_value=nullcontext("mock-printer")), spool=Mock(return_value=True),
                            fetch=Mock(return_value=label),
                            log=Mock(return_value={**_TARGET, "submitted": True, "verified": True, "print_count": 1}))
    monkeypatch.setattr(driver_printer_settings, "read_settings", lambda: dict(device))
    monkeypatch.setattr(office, "browser", state.browser)
    monkeypatch.setattr(office, "spool_customer", state.spool)
    monkeypatch.setattr(labels, "_session_profile", lambda platform, account: "mock-profile")
    monkeypatch.setattr(labels, "ronghui_label", state.fetch)
    monkeypatch.setattr(labels, "ronghui_record_print", state.log)

    @contextmanager
    def connection():
        con = MagicMock()
        con.cursor.return_value.__enter__.return_value.fetchall.return_value = state.rows
        yield con

    state.kwargs = dict(invocations=_direct(journal), principal=_ACTOR, access=_access(),
                        waybill_connection=connection, label_printer_revision=_REVISION,
                        label_source_account="mock-source", client_id="test")
    return state


def _run(station, name=printing.WRITE, target=None, **overrides):
    return asyncio.run(printing.execute(name, target or _TARGET, **{**station.kwargs, **overrides}))


def test_tool_contracts_and_live_permissions(station):
    assert {spec["name"] for spec in printing.TOOLS} == {printing.WRITE, printing.READ}
    for spec in printing.TOOLS:
        schema = spec["inputSchema"]
        assert schema["additionalProperties"] is False
        assert set(schema["required"]) == set(schema["properties"]) == set(_TARGET)
        assert schema["properties"]["platform"]["enum"] == ["ronghui"]
    assert printing.allowed(_access("view"), printing.READ)
    for access in [None, _access("view"), _access(query=False), _access(active=False)]:
        with pytest.raises(ToolProblem):
            _run(station, access=access)
    for principal in [{}, {"actor_id": "1"}, {**_ACTOR, "actor_type": "console"}]:
        with pytest.raises(ToolProblem):
            _run(station, principal=principal)
    for target in [{"platform": "yunda", "waybill_no": "310000001"}, {**_TARGET, "platform": "best"},
                   {**_TARGET, "waybill_no": "R900000000010001"}, {**_TARGET, "money": 0},
                   {**_TARGET, "reprint": True}, {**_TARGET, "host": "100.64.0.2"}]:
        with pytest.raises(ToolProblem):
            _run(station, target=target)
    station.fetch.assert_not_called()
    station.spool.assert_not_called()


@pytest.mark.parametrize("reason", ["disabled", "default", "new", "ambiguous", "voided", "client"])
def test_no_implicit_printer_or_ambiguous_target(station, reason):
    if reason == "disabled":
        station.kwargs["label_printer_revision"] = ""
    if reason == "default":
        station.device["source"] = "default"
    if reason == "new":
        station.device["revision"] = "b" * 32
    if reason == "ambiguous":
        station.rows *= 2
    if reason == "voided":
        station.rows[0]["status"] = "voided"
    if reason == "client":
        station.kwargs["client_id"] = ""
    with pytest.raises(ToolProblem):
        _run(station)
    assert not station.journal.by_id
    station.browser.assert_not_called()


@pytest.mark.parametrize("count", [None, False, "0", -1, 1, 5])
def test_only_explicit_integer_zero_can_be_printed(station, count):
    station.label["print_count"] = count
    assert _run(station)["status"] == "blocked"
    station.browser.assert_not_called()
    station.log.assert_not_called()


def test_changed_label_and_equipment_do_not_print(station):
    for action, args in station.label["calls"]:
        if action == "ADD_PRINT_BARCODE":
            args[-1] = "R90000000002"
    assert _run(station)["status"] == "blocked"
    station.spool.assert_not_called()


def test_live_ticket_exactly_once_across_actors_and_status_is_read_only(station):
    async def concurrent():
        return await asyncio.gather(*(printing.execute(printing.WRITE, _TARGET, **station.kwargs)
                                      for _ in range(2)))

    assert _run(station, printing.READ)["status"] == "not_requested"
    station.fetch.assert_not_called()
    result = asyncio.run(concurrent())
    assert {r["status"] for r in result} <= {"queued", "pending"}
    assert "queued" in {r["status"] for r in result}
    current = _run(station, printing.READ, access=_access("view"), invocations=_direct(station.journal))
    assert current["spooler_accepted"] and current["platform_log_verified"] and current["paper_confirmed"] is None
    assert _run(station, principal={**_ACTOR, "actor_id": "43"}, invocations=_direct(station.journal)) == current
    station.spool.assert_called_once_with("mock-printer", station.label["calls"],
                                          host=station.device["host"], printer=station.device["printer"])
    station.fetch.assert_called_once_with("mock-profile", _TARGET["waybill_no"], timeout_sec=10, require_zero_amounts=True)
    station.log.assert_called_once_with("mock-profile", _TARGET["waybill_no"], timeout_sec=10, first_print_only=True)
    record, = station.journal.by_id.values()
    assert record["status"] == "COMPLETED" and record["source"] == "mcp"
    assert record["arguments_json"]["requested_by"] == "42" and record["arguments_json"]["client_id"] == "test"
    assert "不应回显" not in str(record) + str(current)
    assert station.device["host"] not in str(record) + str(current)


@pytest.mark.parametrize("failure", ["lost", "false", "log", "wrong", "count", "no_ack"])
def test_any_uncertainty_is_terminal_even_for_another_actor(station, failure):
    if failure == "lost":
        station.spool.side_effect = TimeoutError("不应回显")
    elif failure == "false":
        station.spool.return_value = False
    elif failure == "log":
        station.log.side_effect = TimeoutError("不应回显")
    elif failure == "wrong":
        station.log.return_value["waybill_no"] = "R90000000002"
    elif failure == "count":
        station.log.return_value["print_count"] = 2
    elif failure == "no_ack":
        station.log.return_value["submitted"] = False
    result = _run(station)
    assert result["status"] == "unknown" and not result["platform_log_verified"]
    assert result["executed"] is None and result["retry_allowed"] is False
    assert "不应回显" not in str(result)
    if failure in ("lost", "false"):
        station.log.assert_not_called()
        assert result["spooler_accepted"] is None
    else:
        assert result["spooler_accepted"] is True
    assert _run(station, principal={**_ACTOR, "actor_id": "43"}, invocations=_direct(station.journal)) == result
    assert _run(station, printing.READ) == result
    station.spool.assert_called_once()


def test_history_failure_never_sends(station):
    station.journal.by_request = Mock(side_effect=OSError("不应回显"))
    result = _run(station)
    assert result["status"] == "unknown" and "不应回显" not in str(result)
    station.browser.assert_not_called()


def test_no_implicit_rebinding_if_device_changes_while_label_is_loading(station):
    def replace_device(*args, **kwargs):
        station.device["revision"] = "b" * 32
        return station.label

    station.fetch.side_effect = replace_device
    assert _run(station)["status"] == "blocked"
    station.spool.assert_not_called()


def test_receipt_readback_must_belong_to_requested_waybill(station):
    assert _run(station)["status"] == "queued"
    row, = station.journal.by_id.values()
    row["arguments_json"]["waybill_no"] = "R90000000002"
    row["result_json"]["message"] = "不应回显"
    result = _run(station)
    assert result["status"] == "unknown" and result["retry_allowed"] is False
    assert "不应回显" not in str(result)
    station.spool.assert_called_once()


@pytest.mark.parametrize("before,after,ack,http_status", [
    (None, 1, True, 200), (False, 1, True, 200), ("0", 1, True, 200), (1, 2, True, 200),
    (0, 1, "false", 200), (0, 1, 1, 200), (0, 1, False, 200), (0, 1, None, 200),
    (0, None, True, 200), (0, True, True, 200), (0, 2, True, 200), (0, 1, True, 307),
    (0, 1, True, 200),
])
def test_strict_first_print_uses_real_logger_and_never_replays(station, monkeypatch, before, after, ack, http_status):
    session = Mock()
    response = session.post.return_value
    response.status_code, response.content = http_status, b"x"
    response.json.return_value = {"success": ack}
    monkeypatch.setattr(labels, "ronghui_record_print", _REAL_LOG)
    monkeypatch.setattr(labels, "_ronghui_session", lambda _profile: session)
    monkeypatch.setattr(labels, "_ronghui_print_page", lambda *_: {"html": ""})
    monkeypatch.setattr(labels, "ronghui_print_code", lambda *_: None)
    monkeypatch.setattr(labels, "_ronghui_headers", lambda *_: {})
    monkeypatch.setattr(labels, "_read_user_info", lambda *_: {
        "loginEmpName": "模拟操作员", "loginEmpCode": "E1", "loginSiteName": "模拟网点", "loginSiteCode": "S1"})
    monkeypatch.setattr(labels, "_ronghui_row", Mock(side_effect=[{"PRINT_NUM": before}, {"PRINT_NUM": after}]))
    result = _run(station)
    assert result["spooler_accepted"] is True and result["retry_allowed"] is False
    sent = type(before) is int and before == 0
    verified = sent and ack is True and http_status == 200 and type(after) is int and after == 1
    assert result["status"] == ("queued" if verified else "unknown")
    assert result["platform_log_verified"] is verified
    assert _run(station, invocations=_direct(station.journal)) == result
    station.spool.assert_called_once()
    if sent:
        session.post.assert_called_once()
        assert session.post.call_args.args == (labels.RONGHUI_SAVE_TABLES_URL,)
        assert session.post.call_args.kwargs["allow_redirects"] is False
    else:
        session.post.assert_not_called()


@pytest.mark.parametrize("source", ["", " ", "*", "mock-source ", "other-source"])
def test_station_source_must_match_single_synchronized_account(station, source):
    with pytest.raises(ToolProblem):
        _run(station, label_source_account=source)
    station.fetch.assert_not_called()
    station.spool.assert_not_called()


def test_station_history_does_not_disclose_other_source(station):
    assert _run(station)["status"] == "queued"
    with pytest.raises(ToolProblem):
        _run(station, printing.READ, label_source_account="other-source")
    station.rows[0]["source_account_id"] = "other-source"
    result = _run(station, printing.READ, label_source_account="other-source")
    assert result["status"] == "unknown" and result["spooler_accepted"] is None


@pytest.mark.parametrize("field", ["TOPAYMENT", "GOODS_PAYMENT", "INSURANCE"])
@pytest.mark.parametrize("value", [None, "", "0,0", False, "1", "0.00001", "0.00"])
def test_raw_print_row_must_have_explicit_zero_amounts(station, monkeypatch, field, value):
    row = dict(BILL_CODE=_TARGET["waybill_no"], PRINT_NUM=0, TOPAYMENT=0, GOODS_PAYMENT="0", INSURANCE=0.0)
    if value is None:
        del row[field]
    else:
        row[field] = value
    monkeypatch.setattr(labels, "ronghui_label", _REAL_LABEL)
    monkeypatch.setattr(labels, "_ronghui_session", lambda _profile: Mock())
    monkeypatch.setattr(labels, "_ronghui_print_page", lambda *_: {"html": ""})
    monkeypatch.setattr(labels, "ronghui_print_code", lambda *_: "inline")
    monkeypatch.setattr(labels, "_read_user_info", lambda *_: {})
    monkeypatch.setattr(labels, "_ronghui_row", lambda *_: row)
    result = _run(station)
    if value == "0.00":
        assert result["status"] == "queued"
        station.spool.assert_called_once()
    else:
        assert result["status"] == "blocked"
        station.spool.assert_not_called()
        station.log.assert_not_called()


def test_order_recovery_cannot_claim_another_request_or_send_twice(station):
    ref = "b" * 64
    assert _run(station, order_ref=ref)["status"] == "queued"
    reply = _run(station, printing.READ, order_ref=ref)
    assert reply["platform_log_verified"] and reply["paper_confirmed"] is None
    for change in ({"order_ref": "c" * 64}, {"principal": {**_ACTOR, "actor_id": "51"}},
                   {"client_id": "other-station"}):
        for name in (printing.READ, printing.WRITE):
            seen = _run(station, name, **{"order_ref": ref, **change})
            assert seen["status"] == "unknown" and not seen["retry_allowed"]
    station.spool.assert_called_once()
    station.log.assert_called_once()
