from __future__ import annotations

from service_v2_plugins.split_pending_problem_upload_v2.payload.split_rules import arrival_split_projection

from copy import deepcopy
from datetime import date
from decimal import Decimal
from typing import Any

import pytest

from agent.automation_plugins.errors import PluginExecutionError
from plugin_core_adapters import arrival
from tools.daily_sign_store import snapshot_fingerprint


_FIELDS = arrival._ARRIVE_FIELDS


def _record(tracking_number: str = "A-100") -> dict[str, Any]:
    row: dict[str, Any] = {field: "" for field in _FIELDS}
    row.update(
        {
            "tracking_number": tracking_number,
            "quantity": 2,
            "actual_weight": "3.50",
            "volume": "0.125",
            "settlement_weight": "3.50",
            "volumetric_weight": "2.50",
            "shipping_fee": "12.34",
            "pay_on_arrival": "0.00",
        }
    )
    return row


def _stats_record(tracking_number: str = "A-100") -> dict[str, Any]:
    return {**_record(tracking_number), "arrived_quantity": 1}


def _arrival_record(tracking_number: str = "A-100") -> dict[str, Any]:
    stats = _stats_record(tracking_number)
    return {
        "tracking_number": tracking_number,
        "destination_station": stats["destination_station"],
        "expected_quantity": stats["quantity"],
        "arrived_quantity": stats["arrived_quantity"],
        "goods_name": stats["goods_name"],
        "package_type": stats["package_type"],
        "delivery_method": stats["delivery_method"],
        "recipient_address": stats["recipient_address"],
    }


def test_waybill_projection_accepts_lost_response_only_after_exact_fresh_readback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stored: list[dict[str, Any]] = []

    def write(records: list[dict[str, Any]]) -> dict[str, Any]:
        stored[:] = deepcopy(records)
        raise TimeoutError("response lost after commit")

    monkeypatch.setattr(arrival, "_write_waybills", write)
    monkeypatch.setattr(arrival, "_read_waybills", lambda: deepcopy(stored))

    result = arrival._replace_waybill_snapshot([_record()], "2026-08-15")

    assert result["ok"] is True
    assert result["verified"] is True
    assert result["record_count"] == 1
    assert len(result["readback_sha256"]) == 64


def test_waybill_projection_treats_mysql_decimals_as_the_same_signed_numbers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    desired = _record()
    observed = deepcopy(desired)
    for field in (
        "actual_weight",
        "volume",
        "settlement_weight",
        "volumetric_weight",
        "shipping_fee",
        "pay_on_arrival",
    ):
        observed[field] = Decimal(str(observed[field]))

    monkeypatch.setattr(arrival, "_write_waybills", lambda _records: {"ok": True})
    monkeypatch.setattr(arrival, "_read_waybills", lambda: [observed])

    result = arrival._replace_waybill_snapshot([desired], "2026-08-15")

    assert result["verified"] is True
    assert result["record_count"] == 1


def test_waybill_projection_rejects_zero_or_incomplete_fresh_readback_as_unknown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(arrival, "_write_waybills", lambda _records: {"ok": True})
    monkeypatch.setattr(arrival, "_read_waybills", lambda: [])

    with pytest.raises(PluginExecutionError) as exc:
        arrival._replace_waybill_snapshot([_record()], "2026-08-15")

    assert exc.value.code == "WRITE_OUTCOME_UNKNOWN"


def test_forecast_projection_binds_one_new_run_identity_items_and_fingerprint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = [_record()]
    runs: list[dict[str, Any]] = [
        {
            "run_id": "prior-run",
            "business_date": "2026-08-15",
            "status": "success",
            "row_count": 1,
            "fingerprint": snapshot_fingerprint([_record("A-OLD")]),
            "items": [_record("A-OLD")],
        }
    ]

    def write(business_date: date, records: list[dict[str, Any]]) -> dict[str, Any]:
        runs.append(
            {
                "run_id": "fresh-run",
                "business_date": business_date.isoformat(),
                "status": "success",
                "row_count": len(records),
                "fingerprint": snapshot_fingerprint(records),
                "items": deepcopy(records),
            }
        )
        raise TimeoutError("response lost after commit")

    monkeypatch.setattr(arrival, "_write_forecast", write)
    monkeypatch.setattr(arrival, "_snapshot_run_ids", lambda *_: {run["run_id"] for run in runs})
    monkeypatch.setattr(arrival, "_read_forecast_runs", lambda _target: deepcopy(runs))

    result = arrival._replace_arrival_forecast_snapshot(rows, "2026-08-15")

    assert result["verified"] is True
    assert result["record_count"] == 1
    assert len(result["run_id_sha256"]) == 64


def test_forecast_projection_rejects_no_new_run_as_unknown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runs: list[dict[str, Any]] = []
    monkeypatch.setattr(arrival, "_write_forecast", lambda _date, _rows: {"ok": True})
    monkeypatch.setattr(arrival, "_snapshot_run_ids", lambda *_: {run["run_id"] for run in runs})
    monkeypatch.setattr(arrival, "_read_forecast_runs", lambda _target: deepcopy(runs))

    with pytest.raises(PluginExecutionError) as exc:
        arrival._replace_arrival_forecast_snapshot([_record()], "2026-08-15")

    assert exc.value.code == "WRITE_OUTCOME_UNKNOWN"


def test_arrival_projection_accepts_only_one_new_active_run_with_exact_items(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    records = [_arrival_record()]
    runs = [
        {
            "run_id": "prior-active-run",
            "business_date": "2026-08-15",
            "status": "success",
            "row_count": 1,
            "fingerprint": snapshot_fingerprint([_arrival_record("A-OLD")]),
            "items": [_arrival_record("A-OLD")],
        }
    ]

    def write(business_date: date, desired: list[dict[str, Any]]) -> dict[str, Any]:
        fresh = {
            "run_id": "fresh-active-run",
            "business_date": business_date.isoformat(),
            "status": "success",
            "row_count": len(desired),
            "fingerprint": snapshot_fingerprint(desired),
            "items": deepcopy(desired),
        }
        runs[:] = [fresh]
        raise TimeoutError("response lost after active snapshot commit")

    monkeypatch.setattr(arrival, "_write_arrival", write)
    monkeypatch.setattr(arrival, "_snapshot_run_ids", lambda *_: {run["run_id"] for run in runs})
    monkeypatch.setattr(arrival, "_read_arrival_runs", lambda _target: deepcopy(runs))

    result = arrival._replace_arrival_snapshot(records, "2026-08-15")

    assert result["verified"] is True
    assert result["record_count"] == 1


def test_split_pending_projection_reads_back_exact_classified_identities(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    records = [_stats_record()]
    stored: list[dict[str, Any]] = []

    def write(candidates: list[dict[str, Any]]) -> dict[str, Any]:
        stored[:] = deepcopy(candidates)
        raise TimeoutError("response lost after split projection commit")

    monkeypatch.setattr(arrival, "_write_split_projection", write)
    monkeypatch.setattr(arrival, "_read_split_projection", lambda: deepcopy(stored))

    result = arrival._refresh_split_pending_snapshot(arrival_split_projection(records)[0], "2026-08-15")

    assert result["verified"] is True
    assert result["record_count"] == 1
    assert result["candidate_count"] == 1


def test_scan_cleanup_requires_fresh_absence_of_stale_rows_and_preserves_fresh_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = [
        {"snapshot_date": "2026-07-01", "raw_code": "STALE", "stale": True},
        {"snapshot_date": "2026-08-24", "raw_code": "FRESH", "stale": False},
    ]

    def cleanup(_retention_days: int) -> dict[str, Any]:
        rows[:] = [row for row in rows if not row["stale"]]
        raise TimeoutError("response lost after cleanup")

    monkeypatch.setattr(arrival, "_cleanup_scans", cleanup)
    monkeypatch.setattr(arrival, "_observe_cleanup", lambda _days: deepcopy(rows))

    result = arrival._cleanup_scan_snapshot(30)

    assert result == {
        "ok": True,
        "verified": True,
        "deleted": 1,
        "skipped": False,
    }


def test_scan_cleanup_verifies_each_daily_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    before = [
        {"snapshot_date": "2026-08-23", "raw_code": "SAME", "stale": False},
        {"snapshot_date": "2026-08-24", "raw_code": "SAME", "stale": False},
    ]
    observations = iter([before, [before[1]]])

    monkeypatch.setattr(arrival, "_cleanup_scans", lambda _days: {"ok": True, "deleted": 0})
    monkeypatch.setattr(arrival, "_observe_cleanup", lambda _days: deepcopy(next(observations)))

    with pytest.raises(PluginExecutionError) as exc:
        arrival._cleanup_scan_snapshot(30)

    assert exc.value.code == "WRITE_OUTCOME_UNKNOWN"


def test_arrive_sheet_uses_exact_resource_and_accepts_only_exact_dated_readback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    resource_id = "resource-arrive-primary"
    resource = {
        "resource_kind": "feishu_sheet",
        "spreadsheet_token": "managed-token",
        "range": "Arrive!A2:R100",
        "clear_range": "Arrive!A2:R100",
        "title_range": "Arrive!A1:R1",
        "_meta": {"resource_key": resource_id},
    }
    rows = [[_record().get(field) for field in _FIELDS]]
    from tools.arrive_list_sync_tool import _build_title

    monkeypatch.setattr(arrival, "_load_resource", lambda exact: resource if exact == resource_id else None)
    monkeypatch.setattr(arrival, "_write_sheet_call", lambda _action, _params: False)

    def fresh(_resource, value_range, *, width, compatibility_text_columns=frozenset()):
        assert _resource == resource
        assert width == 18
        if value_range == resource["clear_range"]:
            return arrival._canonical_rows(rows, width=width)
        if value_range == resource["title_range"]:
            return arrival._canonical_rows(
                [_build_title({"target_date": "2026-08-15"})],
                width=width,
            )
        raise AssertionError(value_range)

    monkeypatch.setattr(arrival, "_fresh_sheet_rows", fresh)

    result = arrival._replace_arrive_sheet(resource_id, rows, "2026-08-15")

    assert result["verified"] is True
    assert result["target_date"] == "2026-08-15"


def test_arrive_sheet_accepts_feishu_numeric_readback_formatting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    resource_id = "resource-arrive-primary"
    resource = {
        "resource_kind": "feishu_sheet",
        "spreadsheet_token": "managed-token",
        "range": "Arrive!A2:R100",
        "clear_range": "Arrive!A2:R100",
        "title_range": "Arrive!A1:R1",
        "_meta": {"resource_key": resource_id},
    }
    expected = [[_record().get(field) for field in _FIELDS]]
    observed_after_write = deepcopy(expected)
    observed_after_write[0][4] = 2.0
    observed_after_write[0][6] = 3.5
    observed_after_write[0][7] = Decimal("0.1250")
    observed_after_write[0][13] = 3.5
    observed_after_write[0][14] = 2.5
    observed_after_write[0][15] = 12.34
    observed_after_write[0][17] = 0
    clear_reads = iter([[], observed_after_write])

    monkeypatch.setattr(
        arrival,
        "_load_resource",
        lambda exact: resource if exact == resource_id else None,
    )
    monkeypatch.setattr(arrival, "_write_sheet_call", lambda _action, _params: True)

    def fresh(_resource, value_range, *, width, compatibility_text_columns=frozenset()):
        if value_range == resource["clear_range"]:
            return arrival._canonical_rows(next(clear_reads), width=width)
        if value_range == resource["title_range"]:
            from tools.arrive_list_sync_tool import _build_title

            return arrival._canonical_rows(
                [_build_title({"target_date": "2026-08-15"})],
                width=width,
            )
        raise AssertionError(value_range)

    monkeypatch.setattr(arrival, "_fresh_sheet_rows", fresh)

    result = arrival._replace_arrive_sheet(resource_id, expected, "2026-08-15")

    assert result["verified"] is True


def test_sheet_mismatch_shape_reports_only_position_and_lengths() -> None:
    summary = arrival._sheet_mismatch_shape(
        [["private-expected", "same"]],
        [["private-observed", "same"]],
    )

    assert summary == {
        "expected_rows": 1,
        "observed_rows": 1,
        "first_row": 0,
        "first_column": 0,
        "expected_length": 16,
        "observed_length": 16,
    }
    assert "private" not in repr(summary)


def test_canonical_rows_treats_sheet_line_endings_and_unicode_nfc_as_equivalent() -> None:
    expected = arrival._canonical_rows([["说明\r第二行", "Cafe\u0301"]], width=2)
    observed = arrival._canonical_rows([["说明\n第二行", "Café"]], width=2)

    assert expected == observed


def test_arrive_readback_normalizes_feishu_compatibility_text_fields() -> None:
    expected = arrival._canonical_arrive_readback(
        [[
            "Ｘ１２３",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "备注\u00a0ＡＢＣ",
            "",
            "",
            "",
            "地址\u00a0ＡＢＣ",
        ]],
        width=13,
    )
    observed = arrival._canonical_arrive_readback(
        [[
            "X123",
            "",
            "",
            "",
            "",
            "",
            "",
            "",
            "备注 ABC",
            "",
            "",
            "",
            "地址 ABC",
        ]],
        width=13,
    )

    assert expected[0][8] == observed[0][8]
    assert expected[0][12] == observed[0][12]
    assert expected[0][0] == "Ｘ１２３"
    assert observed[0][0] == "X123"
    assert expected != observed


def test_arrive_sheet_readback_respects_template_offset_within_clear_range(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    resource_id = "resource-arrive-primary"
    resource = {
        "resource_kind": "feishu_sheet",
        "spreadsheet_token": "managed-token",
        "range": "Arrive!A3:R100",
        "clear_range": "Arrive!A2:R100",
        "title_range": "Arrive!A1:R1",
        "_meta": {"resource_key": resource_id},
    }
    expected = [[_record().get(field) for field in _FIELDS]]
    clear_reads = iter([[], [[""] * 18, *deepcopy(expected)]])

    monkeypatch.setattr(
        arrival,
        "_load_resource",
        lambda exact: resource if exact == resource_id else None,
    )
    monkeypatch.setattr(arrival, "_write_sheet_call", lambda _action, _params: True)

    def fresh(_resource, value_range, *, width, compatibility_text_columns=frozenset()):
        if value_range == resource["clear_range"]:
            return arrival._canonical_rows(next(clear_reads), width=width)
        if value_range == resource["title_range"]:
            from tools.arrive_list_sync_tool import _build_title

            return arrival._canonical_rows(
                [_build_title({"target_date": "2026-08-24"})],
                width=width,
            )
        raise AssertionError(value_range)

    monkeypatch.setattr(arrival, "_fresh_sheet_rows", fresh)

    result = arrival._replace_arrive_sheet(resource_id, expected, "2026-08-24")

    assert result["verified"] is True


def test_empty_arrive_sheet_reconciles_clear_response_loss_and_updates_title(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    resource_id = "resource-arrive-primary"
    resource = {
        "resource_kind": "feishu_sheet",
        "spreadsheet_token": "managed-token",
        "range": "Arrive!A2:R100",
        "clear_range": "Arrive!A2:R100",
        "title_range": "Arrive!A1:R1",
        "_meta": {"resource_key": resource_id},
    }
    writes: list[tuple[str, list[list[Any]]]] = []
    observed: dict[str, list[list[Any]]] = {
        resource["clear_range"]: [],
        resource["title_range"]: [["旧日期运单编号"]],
    }

    monkeypatch.setattr(
        arrival,
        "_load_resource",
        lambda exact: resource if exact == resource_id else None,
    )

    def write(_action: str, params: dict[str, Any]) -> bool:
        value_range = str(params["range"])
        values = deepcopy(params["values"])
        writes.append((value_range, values))
        if value_range == resource["clear_range"]:
            observed[value_range] = []
            return False
        observed[value_range] = values
        return True

    def fresh(_resource: dict[str, Any], value_range: str, *, width: int, compatibility_text_columns=frozenset()):
        assert _resource == resource
        return arrival._canonical_rows(observed[value_range], width=width)

    monkeypatch.setattr(arrival, "_write_sheet_call", write)
    monkeypatch.setattr(arrival, "_fresh_sheet_rows", fresh)

    result = arrival._replace_arrive_sheet(resource_id, [], "2026-08-24")

    assert result["verified"] is True
    assert result["record_count"] == 0
    assert result["target_date"] == "2026-08-24"
    assert [value_range for value_range, _values in writes] == [
        resource["clear_range"],
        resource["title_range"],
    ]
    assert writes[1][1][0][0] == "08.24运单编号"


def test_arrive_sheet_without_optional_title_range_verifies_only_managed_data(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    resource_id = "resource-arrive-legacy"
    resource = {
        "resource_kind": "feishu_sheet",
        "spreadsheet_token": "managed-token",
        "range": "Arrive!A2:R100",
        "clear_range": "Arrive!A2:R100",
        "_meta": {"resource_key": resource_id},
    }
    rows = [[_record().get(field) for field in _FIELDS]]
    reads: list[str] = []
    monkeypatch.setattr(arrival, "_load_resource", lambda exact: resource if exact == resource_id else None)
    monkeypatch.setattr(arrival, "_write_sheet_call", lambda _action, _params: False)

    def fresh(_resource, value_range, *, width, compatibility_text_columns=frozenset()):
        reads.append(value_range)
        return arrival._canonical_rows(rows, width=width)

    monkeypatch.setattr(arrival, "_fresh_sheet_rows", fresh)

    result = arrival._replace_arrive_sheet(resource_id, rows, "2026-08-15")

    assert result["verified"] is True
    assert reads == [resource["clear_range"]]


def test_arrive_sheet_mismatch_after_write_is_unknown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    resource_id = "resource-arrive-primary"
    monkeypatch.setattr(
        arrival,
        "_load_resource",
        lambda _exact: {
            "resource_kind": "feishu_sheet",
            "spreadsheet_token": "managed-token",
            "range": "Arrive!A2:R100",
            "clear_range": "Arrive!A2:R100",
            "title_range": "Arrive!A1:R1",
            "_meta": {"resource_key": resource_id},
        },
    )
    monkeypatch.setattr(arrival, "_write_sheet_call", lambda _action, _params: True)
    monkeypatch.setattr(arrival, "_fresh_sheet_rows", lambda *_args, **_kwargs: [])
    sleeps: list[float] = []
    monkeypatch.setattr(arrival.time, "sleep", sleeps.append)

    with pytest.raises(PluginExecutionError) as exc:
        arrival._replace_arrive_sheet(
            resource_id,
            [[_record().get(field) for field in _FIELDS]],
            "2026-08-15",
        )

    assert exc.value.code == "WRITE_OUTCOME_UNKNOWN"
    assert sleeps == [0.5, 1.0, 2.0]


def test_arrive_sheet_binding_failure_stays_prewrite_and_never_calls_feishu(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    writes: list[object] = []
    monkeypatch.setattr(arrival, "_load_resource", lambda _resource_id: None)
    monkeypatch.setattr(
        arrival,
        "_write_sheet_call",
        lambda action, params: writes.append((action, params)) or True,
    )

    with pytest.raises(PluginExecutionError) as exc:
        arrival._replace_arrive_sheet(
            "missing-resource",
            [[_record().get(field) for field in _FIELDS]],
            "2026-08-15",
        )

    assert exc.value.code == "BROKER_RESOURCE_UNAVAILABLE"
    assert writes == []


def test_arrive_sheet_invalid_expected_numeric_value_stays_prewrite(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    resource_id = "resource-arrive-primary"
    resource = {
        "resource_kind": "feishu_sheet",
        "spreadsheet_token": "managed-token",
        "range": "Arrive!A2:R100",
        "clear_range": "Arrive!A2:R100",
        "title_range": "Arrive!A1:R1",
        "_meta": {"resource_key": resource_id},
    }
    row = [_record().get(field) for field in _FIELDS]
    row[4] = "not-a-number"
    writes: list[object] = []
    monkeypatch.setattr(arrival, "_load_resource", lambda _resource_id: resource)
    monkeypatch.setattr(
        arrival,
        "_write_sheet_call",
        lambda action, params: writes.append((action, params)) or True,
    )

    with pytest.raises(PluginExecutionError) as exc:
        arrival._replace_arrive_sheet(resource_id, [row], "2026-08-15")

    assert exc.value.code == "BROKER_ARGUMENT_INVALID"
    assert writes == []


def test_arrival_stats_sheet_accepts_lost_response_only_after_exact_fresh_readback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    resource_id = "resource-stats-primary"
    resource = {
        "resource_kind": "feishu_sheet",
        "spreadsheet_token": "managed-token",
        "snapshot_range": "Stats!A2:S100",
        "clear_range": "Stats!A2:S100",
        "title_range": "Stats!A1:S1",
        "_meta": {"resource_key": resource_id},
    }
    records = [_stats_record()]
    values = arrival._stats_values("stats", records, "2026-08-15")
    expected_data = arrival._canonical_rows(values[1:], width=19)
    expected_title = arrival._canonical_rows([values[0]], width=19)
    monkeypatch.setattr(arrival, "_load_resource", lambda _exact: resource)
    monkeypatch.setattr(arrival, "_write_sheet_call", lambda _action, _params: False)

    def fresh(_resource, value_range, *, width, compatibility_text_columns=frozenset()):
        assert _resource == resource
        assert width == 19
        if value_range == "Stats!A2:S100":
            return expected_data
        if value_range == "Stats!A1:S1":
            return expected_title
        raise AssertionError(value_range)

    monkeypatch.setattr(arrival, "_fresh_sheet_rows", fresh)

    result = arrival._replace_arrival_stats_sheet(
        resource_id,
        "stats",
        records,
        "2026-08-15",
    )

    assert result["verified"] is True
    assert result["record_count"] == 1


def test_arrival_stats_sheet_accepts_feishu_compatibility_folding_of_remarks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Production 2026-10-30: a remark with a no-break space was stored by
    # Feishu with a plain space, so the exact readback never matched.
    resource_id = "resource-stats-primary"
    resource = {
        "resource_kind": "feishu_sheet",
        "spreadsheet_token": "managed-token",
        "snapshot_range": "Stats!A2:S100",
        "clear_range": "Stats!A2:S100",
        "title_range": "Stats!A1:S1",
        "_meta": {"resource_key": resource_id},
    }
    record = {**_stats_record("A-NBSP"), "remarks": "202603220052\u00a0 电车"}
    values = arrival._stats_values("stats", [record], "2026-08-15")
    written: list[list[object]] = []

    def feishu(action, params):
        if action == "write_sheet":
            if params["range"].startswith("Stats!A2") and any(any(cell for cell in row) for row in params["values"]):
                written.extend(params["values"])
            return {"data": {}}
        assert action == "read_sheet"
        if params["range"] == "Stats!A1:S1":
            return {"data": {"valueRange": {"values": [values[0]]}}}
        stored = [[str(cell).replace("\u00a0", " ") for cell in row] for row in values[1:]]
        return {"data": {"valueRange": {"values": stored}}}

    monkeypatch.setattr(arrival, "_load_resource", lambda _exact: resource)
    monkeypatch.setattr(arrival, "_invoke_feishu", feishu)
    monkeypatch.setattr(arrival.time, "sleep", lambda _delay: None)

    result = arrival._replace_arrival_stats_sheet(resource_id, "stats", [record], "2026-08-15")

    assert result["verified"] is True
    assert written[0][8] == "202603220052\u00a0 电车"  # written exactly as received


def test_arrival_stats_sheet_still_rejects_a_changed_remark(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    resource_id = "resource-stats-primary"
    resource = {
        "resource_kind": "feishu_sheet",
        "spreadsheet_token": "managed-token",
        "snapshot_range": "Stats!A2:S100",
        "clear_range": "Stats!A2:S100",
        "title_range": "Stats!A1:S1",
        "_meta": {"resource_key": resource_id},
    }
    record = {**_stats_record("A-CHANGED"), "remarks": "202603220052 电车"}
    values = arrival._stats_values("stats", [record], "2026-08-15")

    def feishu(action, params):
        if action == "write_sheet":
            return {"data": {}}
        if params["range"] == "Stats!A1:S1":
            return {"data": {"valueRange": {"values": [values[0]]}}}
        stored = [list(row) for row in values[1:]]
        stored[0][8] = "202603220053 电车"
        return {"data": {"valueRange": {"values": stored}}}

    monkeypatch.setattr(arrival, "_load_resource", lambda _exact: resource)
    monkeypatch.setattr(arrival, "_invoke_feishu", feishu)
    monkeypatch.setattr(arrival.time, "sleep", lambda _delay: None)

    with pytest.raises(PluginExecutionError) as failure:
        arrival._replace_arrival_stats_sheet(resource_id, "stats", [record], "2026-08-15")
    assert failure.value.code == "WRITE_OUTCOME_UNKNOWN"


def test_arrival_stats_sheet_unconfirmed_write_logs_only_the_mismatch_position(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    resource_id = "resource-stats-primary"
    resource = {
        "resource_kind": "feishu_sheet",
        "spreadsheet_token": "managed-token",
        "snapshot_range": "Stats!A2:S100",
        "clear_range": "Stats!A2:S100",
        "title_range": "Stats!A1:S1",
        "_meta": {"resource_key": resource_id},
    }
    records = [_stats_record("SECRET-WAYBILL-1")]
    values = arrival._stats_values("stats", records, "2026-08-15")
    expected_data = arrival._canonical_rows(values[1:], width=19)
    expected_title = arrival._canonical_rows([values[0]], width=19)
    changed = [list(expected_data[0])]
    changed[0][3] = "reformatted"

    monkeypatch.setattr(arrival, "_load_resource", lambda _exact: resource)
    monkeypatch.setattr(arrival, "_write_sheet_call", lambda _action, _params: True)
    monkeypatch.setattr(arrival.time, "sleep", lambda _delay: None)
    monkeypatch.setattr(arrival, "_fresh_sheet_rows", lambda _resource, value_range, *, width, compatibility_text_columns=frozenset(): (
        changed if value_range == "Stats!A2:S100" else expected_title))

    with caplog.at_level("WARNING"), pytest.raises(PluginExecutionError) as failure:
        arrival._replace_arrival_stats_sheet(resource_id, "stats", records, "2026-08-15")

    assert failure.value.code == "WRITE_OUTCOME_UNKNOWN"
    messages = [record.getMessage() for record in caplog.records if "readback mismatch" in record.getMessage()]
    assert any("stage=arrival-statistics-data" in message and "first_row=0 first_column=3" in message
               for message in messages)
    assert all("SECRET-WAYBILL-1" not in message and "reformatted" not in message for message in messages)


def test_arrival_stats_sheet_rechecks_acknowledged_write_until_exact_match(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    resource_id = "resource-stats-primary"
    resource = {
        "resource_kind": "feishu_sheet",
        "spreadsheet_token": "managed-token",
        "snapshot_range": "Stats!A2:S100",
        "clear_range": "Stats!A2:S100",
        "title_range": "Stats!A1:S1",
        "_meta": {"resource_key": resource_id},
    }
    records = [_stats_record()]
    values = arrival._stats_values("stats", records, "2026-08-15")
    expected_data = arrival._canonical_rows(values[1:], width=19)
    expected_title = arrival._canonical_rows([values[0]], width=19)
    data_reads = iter([[], expected_data])
    sleeps: list[float] = []

    monkeypatch.setattr(arrival, "_load_resource", lambda _exact: resource)
    monkeypatch.setattr(arrival, "_write_sheet_call", lambda _action, _params: True)

    def fresh(_resource, value_range, *, width, compatibility_text_columns=frozenset()):
        assert _resource == resource
        assert width == 19
        if value_range == "Stats!A2:S100":
            return next(data_reads)
        if value_range == "Stats!A1:S1":
            return expected_title
        raise AssertionError(value_range)

    monkeypatch.setattr(arrival, "_fresh_sheet_rows", fresh)
    monkeypatch.setattr(arrival.time, "sleep", sleeps.append)

    result = arrival._replace_arrival_stats_sheet(
        resource_id,
        "stats",
        records,
        "2026-08-15",
    )

    assert result["verified"] is True
    assert sleeps == [0.5]


@pytest.mark.parametrize("stale_readback", [False, True])
def test_complete_empty_statistics_clears_split_projection_and_verifies_readback(
    monkeypatch: pytest.MonkeyPatch, stale_readback: bool,
) -> None:
    previous, _ = arrival_split_projection([_stats_record()])
    stored = deepcopy(previous)
    writes = []

    def write(records):
        writes.append(deepcopy(records))
        stored[:] = deepcopy(records)
        return {"ok": True}

    monkeypatch.setattr(arrival, "_write_split_projection", write)
    monkeypatch.setattr(arrival, "_read_split_projection", lambda: previous if stale_readback else stored)
    if stale_readback:
        with pytest.raises(PluginExecutionError) as exc:
            arrival._refresh_split_pending_snapshot([], "2026-08-15")
        assert exc.value.code == "WRITE_OUTCOME_UNKNOWN"
    else:
        result = arrival._refresh_split_pending_snapshot([], "2026-08-15")
        assert result["verified"] is True
        assert result["record_count"] == result["candidate_count"] == 0
    assert writes == [[]]
    assert stored == []


def test_complete_empty_statistics_clears_split_sheet_but_empty_external_source_still_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tools.split_pending_snapshot import TARGET_HEADERS, classify_sheet_values

    resource_id = "resource-split-pending"
    stored = arrival_split_projection([_stats_record()])[1]
    calls = []
    monkeypatch.setattr(arrival, "_load_resource", lambda _exact: {
        "resource_kind": "feishu_sheet", "spreadsheet_token": "isolated-token",
        "sheet_id": "Split", "range": "Split!A1:S1", "clear_range": "Split!A2:S5000",
        "_meta": {"resource_key": resource_id},
    })

    def write(action, params):
        calls.append(action)
        if action == "clear_sheet":
            stored[:] = stored[:1]
        else:
            stored[:] = deepcopy(params["values"])
        return True

    monkeypatch.setattr(arrival, "_write_sheet_call", write)
    monkeypatch.setattr(arrival, "_fresh_sheet_rows", lambda *_a, **_kw: deepcopy(stored))
    result = arrival._replace_arrival_stats_sheet(resource_id, "split_pending", arrival_split_projection([])[1], "2026-08-15")
    assert result["verified"] is True and result["record_count"] == 0
    assert stored == [list(TARGET_HEADERS)]
    assert calls == ["clear_sheet", "write_sheet"]
    for unreadable in ([], stored):
        with pytest.raises(ValueError):
            classify_sheet_values(unreadable)


def test_split_pending_sheet_uses_exact_resource_and_rejects_mismatch_as_unknown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    resource_id = "resource-split-pending"
    monkeypatch.setattr(
        arrival,
        "_load_resource",
        lambda _exact: {
            "resource_kind": "feishu_sheet",
            "spreadsheet_token": "managed-token",
            "sheet_id": "Split",
            "range": "Split!A1:S1",
            "clear_range": "Split!A2:S5000",
            "_meta": {"resource_key": resource_id},
        },
    )
    monkeypatch.setattr(arrival, "_write_sheet_call", lambda _action, _params: True)
    monkeypatch.setattr(arrival, "_fresh_sheet_rows", lambda *_args, **_kwargs: [])
    sleeps: list[float] = []
    monkeypatch.setattr(arrival.time, "sleep", sleeps.append)

    with pytest.raises(PluginExecutionError) as exc:
        arrival._replace_arrival_stats_sheet(
            resource_id,
            "split_pending",
            arrival_split_projection([_stats_record()])[1],
            "2026-08-15",
        )

    assert exc.value.code == "WRITE_OUTCOME_UNKNOWN"
    assert sleeps == [0.5, 1.0, 2.0]


def test_split_pending_sheet_rechecks_after_lost_write_response_without_rewriting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    resource_id = "resource-split-pending"
    resource = {
        "resource_kind": "feishu_sheet",
        "spreadsheet_token": "managed-token",
        "sheet_id": "Split",
        "range": "Split!A1:S1",
        "clear_range": "Split!A2:S5000",
        "_meta": {"resource_key": resource_id},
    }
    records = [_stats_record()]
    values = arrival_split_projection(records)[1]
    expected = arrival._canonical_rows(values, width=19)
    write_calls: list[str] = []
    reads = iter([[], expected])
    sleeps: list[float] = []

    monkeypatch.setattr(arrival, "_load_resource", lambda _exact: resource)

    def write(action: str, _params: dict[str, object]) -> bool:
        write_calls.append(action)
        return action == "clear_sheet"

    monkeypatch.setattr(arrival, "_write_sheet_call", write)
    monkeypatch.setattr(
        arrival,
        "_fresh_sheet_rows",
        lambda *_args, **_kwargs: next(reads),
    )
    monkeypatch.setattr(arrival.time, "sleep", sleeps.append)

    result = arrival._replace_arrival_stats_sheet(
        resource_id,
        "split_pending",
        arrival_split_projection(records)[1],
        "2026-08-15",
    )

    assert result["verified"] is True
    assert result["record_count"] == 1
    assert write_calls == ["clear_sheet", "write_sheet"]
    assert sleeps == [0.5]


def test_split_pending_sheet_rechecks_acknowledged_write_until_exact_match(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    resource_id = "resource-split-pending"
    resource = {
        "resource_kind": "feishu_sheet",
        "spreadsheet_token": "managed-token",
        "sheet_id": "Split",
        "range": "Split!A1:S1",
        "clear_range": "Split!A2:S5000",
        "_meta": {"resource_key": resource_id},
    }
    records = [_stats_record()]
    expected = arrival._canonical_rows(
        arrival_split_projection(records)[1],
        width=19,
    )
    reads = iter([[], expected])
    sleeps: list[float] = []

    monkeypatch.setattr(arrival, "_load_resource", lambda _exact: resource)
    monkeypatch.setattr(arrival, "_write_sheet_call", lambda _action, _params: True)
    monkeypatch.setattr(
        arrival,
        "_fresh_sheet_rows",
        lambda *_args, **_kwargs: next(reads),
    )
    monkeypatch.setattr(arrival.time, "sleep", sleeps.append)

    result = arrival._replace_arrival_stats_sheet(
        resource_id,
        "split_pending",
        arrival_split_projection(records)[1],
        "2026-08-15",
    )

    assert result["verified"] is True
    assert sleeps == [0.5]


def test_arrival_archive_binds_target_date_sheet_and_exact_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    resource_id = "resource-stats-archive"
    resource = {
        "resource_kind": "feishu_sheet",
        "spreadsheet_token": "managed-token",
        "default_write_range": "A1:S100",
        "_meta": {"resource_key": resource_id},
    }
    records = [_stats_record()]
    values = arrival._stats_values("stats", records, "2026-08-15")
    monkeypatch.setattr(arrival, "_load_resource", lambda _exact: resource)
    from tools import arrival_stats_sync_tool as archive_tool

    monkeypatch.setattr(
        archive_tool,
        "_find_archive_sheet",
        lambda _resource, title, **_kwargs: {
            "sheet_id": "Archive",
            "title": title,
            "row_count": len(values),
        },
    )
    monkeypatch.setattr(
        archive_tool,
        "_archive_clear_range",
        lambda *_args, **_kwargs: "Archive!A1:S100",
    )
    monkeypatch.setattr(
        archive_tool,
        "_resolve_archive_template_range",
        lambda *_args, **_kwargs: "Archive!A1:S100",
    )
    monkeypatch.setattr(arrival, "_write_sheet_call", lambda _action, _params: False)
    monkeypatch.setattr(
        arrival,
        "_fresh_sheet_rows",
        lambda _resource, value_range, *, width, compatibility_text_columns=frozenset(): (
            arrival._canonical_rows(values, width=width)
            if value_range == "Archive!A1:S100"
            else pytest.fail(value_range)
        ),
    )

    formats = _FakeArchiveFormats()
    monkeypatch.setattr(arrival, "_invoke_feishu", formats)

    result = arrival._archive_arrival_stats_sheet(
        resource_id,
        records,
        "2026-08-15",
    )

    assert result["verified"] is True
    assert result["target_date"] == "2026-08-15"
    assert result["format_verified"] is True
    assert formats.rules[0]["properties"]["ranges"] == ["A2:S2"]


def test_arrival_archive_rejects_add_ack_for_another_fresh_sheet(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    resource_id = "resource-stats-archive"
    resource = {
        "resource_kind": "feishu_sheet",
        "spreadsheet_token": "managed-token",
        "default_write_range": "A1:S100",
        "_meta": {"resource_key": resource_id},
    }
    monkeypatch.setattr(arrival, "_load_resource", lambda _exact: resource)
    from tools import arrival_stats_sync_tool as archive_tool

    lookups = iter(
        [
            None,
            {
                "sheet_id": "fresh-target-sheet",
                "title": "2026-08-15",
                "row_count": 0,
            },
        ]
    )
    monkeypatch.setattr(
        archive_tool,
        "_find_archive_sheet",
        lambda *_args, **_kwargs: next(lookups),
    )
    monkeypatch.setattr(
        archive_tool,
        "_sheet_id_from_add_result",
        lambda _result: "acknowledged-other-sheet",
    )
    monkeypatch.setattr(arrival, "_invoke_feishu", lambda *_args, **_kwargs: {"ok": True})
    monkeypatch.setattr(arrival, "_list_archive_sheets", lambda _token: [])
    writes: list[object] = []
    monkeypatch.setattr(
        arrival,
        "_write_sheet_call",
        lambda *args, **kwargs: writes.append((args, kwargs)) or True,
    )
    sleeps: list[float] = []
    monkeypatch.setattr(arrival.time, "sleep", sleeps.append)

    with pytest.raises(PluginExecutionError) as exc:
        arrival._archive_arrival_stats_sheet(
            resource_id,
            [_stats_record()],
            "2026-08-15",
        )

    assert exc.value.code == "WRITE_OUTCOME_UNKNOWN"
    assert writes == []
    assert sleeps == [0.5, 1.0, 2.0]


def test_arrival_archive_lookup_rejects_duplicate_target_date_titles(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tools import arrival_stats_sync_tool as archive_tool

    monkeypatch.setattr(
        archive_tool,
        "_spreadsheet_sheet_ref_map",
        lambda _token: {"2026-08-15": "first-id"},
    )
    monkeypatch.setattr(
        archive_tool,
        "_spreadsheet_sheet_title_count",
        lambda _token, _title: 2,
    )

    with pytest.raises(ValueError, match="ambiguous"):
        archive_tool._find_archive_sheet(
            {"spreadsheet_token": "managed-token"},
            "2026-08-15",
        )


def _archive_tabs(
    count: int, *, extra: list[str] = (), start_month: int = 1
) -> list[dict[str, str]]:
    from datetime import date, timedelta

    start = date(2026, start_month, 1)
    titles = [*extra, *[(start + timedelta(days=i)).isoformat() for i in range(count - len(extra))]]
    return [{"sheet_id": f"id-{title.strip()}", "title": title} for title in titles]


def test_archive_room_is_untouched_below_the_tab_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(arrival, "_list_archive_sheets", lambda _token: _archive_tabs(299))
    monkeypatch.setattr(arrival, "_delete_archive_sheet", lambda *_args: pytest.fail("deleted"))

    arrival._make_archive_room("managed-token", "2026-11-29")


def test_archive_room_deletes_only_the_oldest_dated_tab_when_full(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Legacy "MMDD\n" titles count as 2026 and are older than the ISO tabs;
    # a non-date tab is never a candidate.
    tabs = _archive_tabs(300, extra=["汇总", "0301\n"])
    state = {"tabs": tabs}
    deleted: list[str] = []

    def delete(_token: str, sheet_id: str) -> dict:
        deleted.append(sheet_id)
        state["tabs"] = [tab for tab in state["tabs"] if tab["sheet_id"] != sheet_id]
        return {"code": 0}

    monkeypatch.setattr(arrival, "_list_archive_sheets", lambda _token: list(state["tabs"]))
    monkeypatch.setattr(arrival, "_delete_archive_sheet", delete)

    arrival._make_archive_room("managed-token", "2026-11-29")

    assert deleted == ["id-2026-01-01"]
    assert len(state["tabs"]) == 299


def test_archive_room_prefers_legacy_tab_older_than_iso_tabs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tabs = [{"sheet_id": "legacy", "title": "0104\n"}, *_archive_tabs(299, start_month=2)[::-1]]
    state = {"tabs": tabs}
    deleted: list[str] = []

    def delete(_token: str, sheet_id: str) -> dict:
        deleted.append(sheet_id)
        state["tabs"] = [tab for tab in state["tabs"] if tab["sheet_id"] != sheet_id]
        return {"code": 0}

    monkeypatch.setattr(arrival, "_list_archive_sheets", lambda _token: list(state["tabs"]))
    monkeypatch.setattr(arrival, "_delete_archive_sheet", delete)

    arrival._make_archive_room("managed-token", "2026-11-29")

    assert deleted == ["legacy"]


def test_archive_room_fails_without_a_safe_dated_candidate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tabs = [{"sheet_id": f"custom-{i}", "title": f"表{i}"} for i in range(300)]
    monkeypatch.setattr(arrival, "_list_archive_sheets", lambda _token: tabs)
    monkeypatch.setattr(arrival, "_delete_archive_sheet", lambda *_args: pytest.fail("deleted"))

    with pytest.raises(PluginExecutionError) as exc:
        arrival._make_archive_room("managed-token", "2026-11-29")

    assert exc.value.code == "BROKER_RESOURCE_UNAVAILABLE"
    assert "full" in str(exc.value)


def test_archive_room_unconfirmed_deletion_is_unknown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tabs = _archive_tabs(300)
    monkeypatch.setattr(arrival, "_list_archive_sheets", lambda _token: tabs)
    monkeypatch.setattr(arrival, "_delete_archive_sheet", lambda *_args: {"code": 0})
    monkeypatch.setattr(arrival.time, "sleep", lambda _delay: None)

    with pytest.raises(PluginExecutionError) as exc:
        arrival._make_archive_room("managed-token", "2026-11-29")

    assert exc.value.code == "WRITE_OUTCOME_UNKNOWN"


def test_archive_add_rejected_by_feishu_fails_explicitly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    resource = {
        "resource_kind": "feishu_sheet",
        "spreadsheet_token": "managed-token",
        "default_write_range": "A1:S100",
        "_meta": {"resource_key": "resource-stats-archive"},
    }
    monkeypatch.setattr(arrival, "_load_resource", lambda _exact: resource)
    from tools import arrival_stats_sync_tool as archive_tool

    monkeypatch.setattr(archive_tool, "_find_archive_sheet", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(arrival, "_list_archive_sheets", lambda _token: _archive_tabs(10))
    monkeypatch.setattr(
        arrival, "_invoke_feishu", lambda *_args, **_kwargs: {"code": 90001, "msg": "rejected"}
    )

    with pytest.raises(PluginExecutionError) as exc:
        arrival._archive_arrival_stats_sheet(
            "resource-stats-archive", [_stats_record()], "2026-08-15"
        )

    assert exc.value.code == "BROKER_WRITE_FAILED"


class _FakeArchiveFormats:
    """In-memory Feishu conditional-format API for the archive tab."""

    def __init__(self, rules=None, *, lose_ack=False):
        self.rules = list(rules or [])
        self.writes = []
        self.lose_ack = lose_ack

    def __call__(self, action, params):
        assert params["range"].startswith("Archive!")
        if action == "read_sheet_formats":
            return {"rules": [dict(rule) for rule in self.rules]}
        assert action == "write_sheet_format"
        self.writes.append(params)
        cells = params["range"].split("!", 1)[1]
        rule = {"rule_id": params.get("rule_id") or f"r{len(self.rules) + 1}",
                "properties": {**params["properties"], "ranges": [cells]}}
        self.rules = [item for item in self.rules if item["rule_id"] != rule["rule_id"]] + [rule]
        if self.lose_ack:
            raise RuntimeError("ack lost")
        return {"ok": True}


def _archive_rule(cells, rule_id="keep", formula=arrival.ARCHIVE_QUANTITY_FORMULA):
    return {"rule_id": rule_id, "properties": {
        "rule_type": "expression", "attrs": [{"formula": [formula]}],
        "style": {"back_color": "#FFFF00"}, "ranges": [cells]}}


def test_archive_format_creates_yellow_mismatch_rule_on_data_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    other = _archive_rule("A2:A9", rule_id="other", formula="=$A2>1")
    formats = _FakeArchiveFormats([other])
    monkeypatch.setattr(arrival, "_invoke_feishu", formats)

    result = arrival._sync_archive_quantity_format("managed-token", "Archive", 156)

    assert result["verified"] is True and result["range"] == "A2:S157"
    created = formats.writes[0]
    assert "rule_id" not in created
    assert created["properties"]["attrs"] == [{"formula": ['=AND($S2<>"",$E2<>"",VALUE($S2)<>VALUE($E2))']}]
    assert created["properties"]["style"]["back_color"] == "#FFFF00"
    assert other in formats.rules  # 不动其他规则


def test_archive_format_reranges_existing_rule_and_skips_when_already_exact(monkeypatch: pytest.MonkeyPatch) -> None:
    formats = _FakeArchiveFormats([_archive_rule("A2:S10")])
    monkeypatch.setattr(arrival, "_invoke_feishu", formats)
    arrival._sync_archive_quantity_format("managed-token", "Archive", 20)
    assert [write.get("rule_id") for write in formats.writes] == ["keep"]
    assert formats.rules[0]["properties"]["ranges"] == ["A2:S21"]

    arrival._sync_archive_quantity_format("managed-token", "Archive", 20)
    assert len(formats.writes) == 1


def test_archive_format_lost_ack_is_proved_by_readback_without_replay(monkeypatch: pytest.MonkeyPatch) -> None:
    formats = _FakeArchiveFormats(lose_ack=True)
    monkeypatch.setattr(arrival, "_invoke_feishu", formats)
    monkeypatch.setattr(arrival.time, "sleep", lambda _seconds: None)
    assert arrival._sync_archive_quantity_format("managed-token", "Archive", 3)["verified"] is True
    assert len(formats.writes) == 1


def test_archive_format_rejects_duplicate_rules(monkeypatch: pytest.MonkeyPatch) -> None:
    formats = _FakeArchiveFormats([_archive_rule("A2:S3", "a"), _archive_rule("A2:S3", "b")])
    monkeypatch.setattr(arrival, "_invoke_feishu", formats)
    with pytest.raises(arrival.PluginExecutionError):
        arrival._sync_archive_quantity_format("managed-token", "Archive", 2)
    assert formats.writes == []


@pytest.mark.parametrize("rows", [None, [{"run_id": None}], [{"run_id": ""}], [{"run_id": "dup"}] * 2])
def test_invalid_pre_write_identity_evidence_aborts_forecast(monkeypatch, rows):
    from contextlib import nullcontext
    from unittest.mock import Mock
    from tools import phase7_mysql_store

    db, cursor, write = Mock(), Mock(), Mock()
    db.cursor.return_value = nullcontext(cursor)
    cursor.fetchall.return_value = rows
    monkeypatch.setattr(phase7_mysql_store, "_connect", lambda: db)
    monkeypatch.setattr(arrival, "_write_forecast", write)
    with pytest.raises(PluginExecutionError) as error:
        arrival._replace_arrival_forecast_snapshot([_record()], "2026-08-15")
    assert error.value.code == "BROKER_PROJECTION_FAILED"
    write.assert_not_called()
    db.close.assert_called_once()


def test_forecast_light_precheck_still_reads_and_verifies_full_fresh_items(monkeypatch):
    from contextlib import nullcontext
    from unittest.mock import Mock
    from tools import phase7_mysql_store

    snapshots = []
    original = [_record()]

    def connect():
        db, cursor = Mock(), Mock()
        db.cursor.return_value = nullcontext(cursor)
        snapshots.append((db, cursor))
        cursor.fetchall.return_value = (
            [{"run_id": "prior"}] if len(snapshots) == 1 else
            [{"run_id": "fresh", "status": "success", "business_date": "2026-08-15",
              "row_count": 1, "fingerprint": snapshot_fingerprint(original), "payload_json": _record("different")}]
        )
        return db

    write = Mock(return_value={"run_id": "fresh"})
    monkeypatch.setattr(phase7_mysql_store, "_connect", connect)
    monkeypatch.setattr(arrival, "_write_forecast", write)
    with pytest.raises(PluginExecutionError) as error:
        arrival._replace_arrival_forecast_snapshot(original, "2026-08-15")
    assert error.value.code == "WRITE_OUTCOME_UNKNOWN"
    write.assert_called_once()
    assert len(snapshots) == 2
    before, after = [cur.execute.call_args.args[0] for _, cur in snapshots]
    assert "AS run_id" in before and "JSON_TYPE" in before and "LEFT JOIN" not in before
    assert "item.payload_json" in after and "LEFT JOIN" in after
    for db, _ in snapshots:
        db.close.assert_called_once()
