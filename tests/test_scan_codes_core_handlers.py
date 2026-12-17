from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any, Mapping
from unittest.mock import patch

import pytest

from agent.automation_plugins.core_adapter import CoreBrokerInvocationContext
from agent.automation_plugins.errors import PluginExecutionError
from agent.automation_plugins.host_primitive_handlers import (
    HostPrimitivePorts,
    build_host_primitive_handler_map,
)
from agent.automation_plugins.manifest import canonical_json_bytes
from plugin_core_adapters.host_primitives import (
    _scan_next_identities_sha256,
    _scan_next_verify,
    build_production_host_primitive_handler_map,
)
from plugin_core_adapters.scan_snapshot import (
    replace_scan_snapshot_verified,
    scan_snapshot_identities_sha256,
)
from shared.scan_snapshot_recovery import SNAPSHOT_INITIAL_SEEN_COUNT


_SECRET = b"scan-codes-closed-handler-secret-value"


def _context(action: str) -> CoreBrokerInvocationContext:
    return CoreBrokerInvocationContext(
        automation_id="scan-instance",
        plugin_version="1.0.0",
        tool_name="scan",
        operation="browser.invoke",
        action=action,
        role="account_id",
        account_ids=("scan-account",),
    )


def _descriptor(account_id: str) -> Mapping[str, Any]:
    assert account_id == "scan-account"
    return {
        "account_id": account_id,
        "system": "ronghui",
        "session_profile": "scan-profile",
    }


def _snapshot_context() -> CoreBrokerInvocationContext:
    return CoreBrokerInvocationContext(
        automation_id="scan-instance",
        plugin_version="1.0.0",
        tool_name="scan",
        operation="projection.invoke",
        action="scan.snapshot.replace",
        role="account_id",
        account_ids=("scan-account",),
    )


def _snapshot_rows() -> list[dict[str, str]]:
    return [
        {
            "raw_code": "R12345678901",
            "destination": "总站",
            "code_type": "main",
            "main_tracking": "R12345678901",
        },
        {
            "raw_code": "R123456789010001",
            "destination": "A站",
            "code_type": "child",
            "main_tracking": "R12345678901",
        },
    ]


def _scan_source_context(tool_name: str = "scan") -> CoreBrokerInvocationContext:
    return CoreBrokerInvocationContext(
        automation_id="scan-instance",
        plugin_version="1.0.0",
        tool_name=tool_name,
        operation="browser.invoke",
        action="ronghui.scan.read_page",
        role="account_id",
        account_ids=("scan-account",),
    )


@pytest.mark.parametrize(
    "raw",
    [
        {"items": [], "returned": 0},
        {
            "items": [
                {
                    "bill_code": "R12345678901",
                    "destination": "总站",
                    "scan_type": "到货",
                    "scan_time": "2026-08-24 08:00:00",
                    "scan_site": "测试网点",
                }
            ],
            "returned": 1,
            "total": 1,
            "total_authoritative": False,
        },
    ],
    ids=["empty-missing-total", "populated-non-authoritative-total"],
)
def test_scan_source_requires_authoritative_total_before_exposing_page(
    raw: dict[str, Any],
) -> None:
    handlers = build_host_primitive_handler_map(
        HostPrimitivePorts(
            describe_account=_descriptor,
            scan_read_page=lambda *_args: raw,
        ),
        cursor_secret=_SECRET,
    )

    with pytest.raises(PluginExecutionError) as exc:
        handlers[("browser.invoke", "ronghui.scan.read_page")](
            _scan_source_context(),
            {"target_date": "2026-08-24", "page_size": 200},
        )

    assert exc.value.code == "BROKER_SOURCE_TOTAL_REQUIRED"


def test_scan_source_accepts_authoritative_zero_total() -> None:
    handlers = build_host_primitive_handler_map(
        HostPrimitivePorts(
            describe_account=_descriptor,
            scan_read_page=lambda *_args: {
                "items": [],
                "returned": 0,
                "total": 0,
                "total_authoritative": True,
            },
        ),
        cursor_secret=_SECRET,
    )

    result = handlers[("browser.invoke", "ronghui.scan.read_page")](
        _scan_source_context(),
        {"target_date": "2026-08-24", "page_size": 200},
    )

    assert result["items"] == []
    assert result["pagination_complete"] is True
    assert result["next_cursor"] is None


def test_arrival_stats_scan_read_keeps_existing_short_page_semantics() -> None:
    handlers = build_host_primitive_handler_map(
        HostPrimitivePorts(
            describe_account=_descriptor,
            scan_read_page=lambda *_args: {"items": [], "returned": 0},
        ),
        cursor_secret=_SECRET,
    )

    result = handlers[("browser.invoke", "ronghui.scan.read_page")](
        _scan_source_context("arrival_stats"),
        {"target_date": "2026-08-24", "page_size": 200},
    )

    assert result["items"] == []
    assert result["pagination_complete"] is True


def test_scan_snapshot_production_port_requires_exact_fresh_readback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = _snapshot_rows()
    writes: list[list[dict[str, str]]] = []
    reads = 0

    def write(records, target_date):
        assert target_date == "2026-08-15"
        writes.append(records)
        return {"ok": True, "upserted": len(records)}

    def read(target_date):
        assert target_date == "2026-08-15"
        nonlocal reads
        reads += 1
        return rows

    monkeypatch.setattr("tools.phase7_mysql_store.replace_scan_codes_snapshot", write)
    monkeypatch.setattr("tools.phase7_mysql_store.list_scan_codes_for_date", read)

    result = replace_scan_snapshot_verified(rows, "2026-08-15")

    assert result == {
        "ok": True,
        "verified": True,
        "record_count": 2,
        "readback_count": 2,
        "identities_sha256": scan_snapshot_identities_sha256(rows),
    }
    assert writes == [rows]
    assert reads == 1


def test_empty_scan_snapshot_rejects_stale_rows_after_write(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stale_rows = _snapshot_rows()

    monkeypatch.setattr(
        "tools.phase7_mysql_store.replace_scan_codes_snapshot",
        lambda records, target_date: {
            "ok": True,
            "replaced": len(records),
            "target_date": target_date,
        },
    )
    monkeypatch.setattr(
        "tools.phase7_mysql_store.list_scan_codes_for_date",
        lambda _target_date: stale_rows,
    )

    with pytest.raises(PluginExecutionError) as exc:
        replace_scan_snapshot_verified([], "2026-08-24")

    assert exc.value.code == "WRITE_OUTCOME_UNKNOWN"


def test_scan_snapshot_response_loss_is_reconciled_by_exact_readback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = _snapshot_rows()

    def lost_response(_records, _target_date):
        raise TimeoutError("response lost after commit")

    monkeypatch.setattr(
        "tools.phase7_mysql_store.replace_scan_codes_snapshot",
        lost_response,
    )
    monkeypatch.setattr(
        "tools.phase7_mysql_store.list_scan_codes_for_date",
        lambda _target_date: rows,
    )

    result = replace_scan_snapshot_verified(rows, "2026-08-24")

    assert result["verified"] is True
    assert result["readback_count"] == len(rows)


@pytest.mark.parametrize("rows", [[], _snapshot_rows()], ids=["empty", "populated"])
def test_scan_snapshot_store_atomically_deletes_before_insert(
    monkeypatch: pytest.MonkeyPatch,
    rows: list[dict[str, str]],
) -> None:
    from tools import phase7_mysql_store

    events: list[str] = []

    class Cursor:
        rowcount = 3

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def execute(self, statement, params=None):
            if "automation_scan_snapshot_heads" in statement:
                if statement.startswith("INSERT"):
                    events.append("head_init")
                elif statement.startswith("SELECT"):
                    assert "FOR UPDATE" in statement
                    events.append("head_lock")
                else:
                    assert statement.startswith("UPDATE")
                    events.append("head_publish")
                return
            assert "DELETE FROM scan_codes" in statement
            assert "snapshot_date = %s" in statement
            assert params == ("2026-08-24",)
            events.append("delete")

        def fetchone(self):
            return {"snapshot_date": "2026-08-24"}

        def executemany(self, statement, values):
            assert "INSERT INTO scan_codes" in statement
            assert "snapshot_date" in statement
            assert "last_seen_at" in statement
            assert len(values) == len(rows)
            assert "scanned_at" in statement
            assert all(value[-4] == "2026-08-24" for value in values)
            assert all(value[-3] == "2026-08-24" for value in values)
            assert all(value[-2] == SNAPSHOT_INITIAL_SEEN_COUNT for value in values)
            assert all(value[-1] == (row.get("scanned_at") or None) for value, row in zip(values, rows))
            events.append("insert")

    class Connection:
        def begin(self):
            events.append("begin")

        def cursor(self):
            return Cursor()

        def commit(self):
            events.append("commit")

        def rollback(self):
            events.append("rollback")

        def close(self):
            events.append("close")

    monkeypatch.setattr(phase7_mysql_store, "ensure_phase7_tables", lambda: None)
    monkeypatch.setattr(phase7_mysql_store, "_connect", Connection)

    result = phase7_mysql_store.replace_scan_codes_snapshot(rows, "2026-08-24")

    assert result == {
        "ok": True,
        "deleted": 3,
        "replaced": len(rows),
        "target_date": "2026-08-24",
    }
    assert events == [
        "begin",
        "head_init",
        "head_lock",
        "delete",
        *(["insert"] if rows else []),
        "head_publish",
        "commit",
        "close",
    ]


def test_scan_snapshot_schema_preserves_same_identity_across_dates() -> None:
    migration = (
        Path(__file__).resolve().parents[1]
        / "agent"
        / "migrations"
        / "026_scan_code_daily_identity.sql"
    ).read_text(encoding="utf-8")

    assert "ADD COLUMN snapshot_date DATE" in migration
    assert "SET snapshot_date = DATE(last_seen_at)" in migration
    assert "ADD PRIMARY KEY (snapshot_date, raw_code)" in migration


@pytest.mark.parametrize("case", ["response_loss", "zero", "multiple", "mismatch"])
def test_scan_snapshot_production_port_fails_unknown_without_retry(
    monkeypatch: pytest.MonkeyPatch,
    case: str,
) -> None:
    rows = _snapshot_rows()
    write_calls = 0
    read_calls = 0

    def write(_records, _target_date):
        nonlocal write_calls
        write_calls += 1
        if case == "response_loss":
            raise TimeoutError("lost response")
        return {"ok": True, "upserted": len(rows)}

    def read(_target_date):
        nonlocal read_calls
        read_calls += 1
        if case == "zero":
            return []
        if case == "multiple":
            return [rows[0], rows[0], rows[1]]
        changed = [dict(row) for row in rows]
        changed[1]["destination"] = "错误站"
        return changed

    monkeypatch.setattr("tools.phase7_mysql_store.replace_scan_codes_snapshot", write)
    monkeypatch.setattr("tools.phase7_mysql_store.list_scan_codes_for_date", read)

    with pytest.raises(PluginExecutionError) as exc:
        replace_scan_snapshot_verified(rows, "2026-08-15")

    assert exc.value.code == "WRITE_OUTCOME_UNKNOWN"
    assert write_calls == 1
    assert read_calls == 1


def test_scan_snapshot_core_handler_rejects_ack_or_tampered_readback_proof() -> None:
    rows = _snapshot_rows()

    for raw in (
        {"ok": True, "record_count": 2},
        {
            "ok": True,
            "verified": True,
            "record_count": 2,
            "readback_count": 2,
            "identities_sha256": "0" * 64,
        },
    ):
        calls = 0

        def replace(_records, _target_date):
            nonlocal calls
            calls += 1
            return raw

        handlers = build_host_primitive_handler_map(
            HostPrimitivePorts(
                describe_account=_descriptor,
                replace_scan_snapshot=replace,
            ),
            cursor_secret=_SECRET,
        )
        with pytest.raises(PluginExecutionError) as exc:
            handlers[("projection.invoke", "scan.snapshot.replace")](
                _snapshot_context(),
                {"records": rows, "target_date": "2026-08-15"},
            )
        assert exc.value.code == "WRITE_OUTCOME_UNKNOWN"
        assert calls == 1



def _timed_snapshot_rows() -> list[dict[str, str]]:
    times = ("2026-10-19 10:05:50", "")
    return [{**row, "scanned_at": scanned_at} for row, scanned_at in zip(_snapshot_rows(), times)]


def test_timed_scan_snapshot_is_written_and_proved_with_its_scan_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = _timed_snapshot_rows()
    written: list[list[dict[str, str]]] = []

    def read(target_date, *, include_scanned_at=False):
        assert target_date == "2026-10-19" and include_scanned_at is True
        return [dict(row) for row in written[-1]]

    monkeypatch.setattr(
        "tools.phase7_mysql_store.replace_scan_codes_snapshot",
        lambda records, _target_date: written.append(records),
    )
    monkeypatch.setattr("tools.phase7_mysql_store.list_scan_codes_for_date", read)
    handlers = build_host_primitive_handler_map(
        HostPrimitivePorts(
            describe_account=_descriptor,
            replace_scan_snapshot=replace_scan_snapshot_verified,
        ),
        cursor_secret=_SECRET,
    )

    result = handlers[("projection.invoke", "scan.snapshot.replace")](
        _snapshot_context(),
        {"records": rows, "target_date": "2026-10-19"},
    )

    expected = sorted(rows, key=lambda row: row["raw_code"])
    assert result["verified"] is True and result["record_count"] == 2
    assert result["identities_sha256"] == hashlib.sha256(canonical_json_bytes(expected)).hexdigest()
    assert written == [rows]


def test_timed_scan_snapshot_readback_must_match_the_scan_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = _timed_snapshot_rows()
    monkeypatch.setattr(
        "tools.phase7_mysql_store.replace_scan_codes_snapshot",
        lambda records, _target_date: None,
    )
    monkeypatch.setattr(
        "tools.phase7_mysql_store.list_scan_codes_for_date",
        lambda _target_date, *, include_scanned_at=False: [{**row, "scanned_at": ""} for row in rows],
    )

    with pytest.raises(PluginExecutionError) as exc:
        replace_scan_snapshot_verified(rows, "2026-10-19")

    assert exc.value.code == "WRITE_OUTCOME_UNKNOWN"


@pytest.mark.parametrize(
    "records",
    [
        [{**_snapshot_rows()[0], "scanned_at": "2026/10/19 10:05:50"}],
        [{**_snapshot_rows()[0], "scanned_at": "2026-10-19 10:05:50"}, _snapshot_rows()[1]],
    ],
    ids=["bad-time-layout", "mixed-row-shapes"],
)
def test_timed_scan_snapshot_rejects_invalid_time_before_writing(records) -> None:
    calls = 0

    def replace(_records, _target_date):
        nonlocal calls
        calls += 1

    handlers = build_host_primitive_handler_map(
        HostPrimitivePorts(describe_account=_descriptor, replace_scan_snapshot=replace),
        cursor_secret=_SECRET,
    )
    with pytest.raises(PluginExecutionError) as exc:
        handlers[("projection.invoke", "scan.snapshot.replace")](
            _snapshot_context(),
            {"records": records, "target_date": "2026-10-19"},
        )
    assert exc.value.code == "BROKER_ARGUMENT_INVALID"
    assert calls == 0

def test_scan_next_verify_requires_a_fresh_context_bound_server_read():
    items = [
        {"bill_code": "R123456789010001", "station_name": "A站"},
        {"bill_code": "R123456789010002", "station_name": "A站"},
    ]
    submit_calls = 0
    verify_calls = 0

    def submit(descriptor, requested, skip_station_errors):
        assert not skip_station_errors
        nonlocal submit_calls
        submit_calls += 1
        assert descriptor["session_profile"] == "scan-profile"
        assert requested == items
        return {
            "ok": True,
            "stage": "done",
            "write_started_at": "2026-08-15T00:00:00+00:00",
            "write_finished_at": "2026-08-15T00:00:05+00:00",
            "detail": {
                "items": items,
                "stations": [
                    {
                        "station_name": "A站",
                        "count": 1,
                        "bill_codes": ["R123456789010001"],
                    }
                ],
                "total_scanned": 1,
                "skipped_signed_codes": ["R123456789010002"],
            },
        }

    def verify(descriptor, requested, started_at, finished_at):
        nonlocal verify_calls
        verify_calls += 1
        assert descriptor["session_profile"] == "scan-profile"
        assert requested == [items[0]]
        assert started_at == "2026-08-15T00:00:00+00:00"
        assert finished_at == "2026-08-15T00:00:05+00:00"
        return {
            "ok": True,
            "verified": True,
            "record_count": 1,
            "identities_sha256": hashlib.sha256(
                canonical_json_bytes(items[:1])
            ).hexdigest(),
        }

    handlers = build_host_primitive_handler_map(
        HostPrimitivePorts(
            describe_account=_descriptor,
            scan_next_submit=submit,
            scan_next_verify=verify,
        ),
        cursor_secret=_SECRET,
    )
    submitted = handlers[("browser.invoke", "ronghui.scan_next.submit")](
        _context("ronghui.scan_next.submit"),
        {"items": items},
    )
    assert submitted["submitted"] == 2
    assert submitted["scanned"] == 1
    assert submitted["skipped_signed_codes"] == ["R123456789010002"]

    verified = handlers[("browser.invoke", "ronghui.scan_next.verify")](
        _context("ronghui.scan_next.verify"),
        {
            "operation_id": submitted["operation_id"],
            "items_sha256": submitted["items_sha256"],
            "submitted": submitted["submitted"],
            "scanned": submitted["scanned"],
            "skipped_signed_codes": submitted["skipped_signed_codes"],
        },
    )
    assert verified | {
        "verified": True,
        "postcondition": "server_ledger_verified",
        "readback_count": 1,
    } == verified
    assert submit_calls == 1
    assert verify_calls == 1

    with pytest.raises(PluginExecutionError) as exc:
        handlers[("browser.invoke", "ronghui.scan_next.verify")](
            _context("ronghui.scan_next.verify"),
            {
                "operation_id": submitted["operation_id"],
                "items_sha256": submitted["items_sha256"],
                "submitted": submitted["submitted"],
                "scanned": 2,
                "skipped_signed_codes": [],
            },
        )
    assert exc.value.code == "BROKER_SOURCE_IDENTITY_MISMATCH"
    assert verify_calls == 1


def test_scan_next_operation_token_stays_within_signed_payload_limit_for_full_batch():
    items = [
        {
            "bill_code": f"R12345678901{index:04d}",
            "station_name": "邵阳大祥S站",
        }
        for index in range(50)
    ]

    def submit(_descriptor, requested, skip_station_errors):
        assert not skip_station_errors
        return {
            "ok": True,
            "stage": "done",
            "write_started_at": "2026-08-26T14:00:00+00:00",
            "write_finished_at": "2026-08-26T14:03:00+00:00",
            "detail": {
                "items": requested,
                "stations": [
                    {
                        "station_name": "邵阳大祥S站",
                        "count": len(requested),
                        "bill_codes": [item["bill_code"] for item in requested],
                    }
                ],
                "total_scanned": len(requested),
                "skipped_signed_codes": [],
            },
        }

    def verify(_descriptor, requested, _started_at, _finished_at):
        return {
            "ok": True,
            "verified": True,
            "record_count": len(requested),
            "identities_sha256": _scan_next_identities_sha256(requested),
        }

    handlers = build_host_primitive_handler_map(
        HostPrimitivePorts(
            describe_account=_descriptor,
            scan_next_submit=submit,
            scan_next_verify=verify,
        ),
        cursor_secret=_SECRET,
    )
    submitted = handlers[("browser.invoke", "ronghui.scan_next.submit")](
        _context("ronghui.scan_next.submit"),
        {"items": items},
    )

    assert len(submitted["operation_id"]) <= 2048
    verified = handlers[("browser.invoke", "ronghui.scan_next.verify")](
        _context("ronghui.scan_next.verify"),
        {
            "operation_id": submitted["operation_id"],
            "items_sha256": submitted["items_sha256"],
            "submitted": submitted["submitted"],
            "scanned": submitted["scanned"],
            "skipped_signed_codes": submitted["skipped_signed_codes"],
        },
    )
    assert verified["verified"] is True


@pytest.mark.parametrize(
    "raw",
    [
        {"ok": True, "stage": "upload_success", "detail": {}},
        {
            "ok": True,
            "stage": "done",
            "detail": {
                "items": [{"bill_code": "R1", "station_name": "A站"}],
                "stations": [],
                "total_scanned": 0,
                "skipped_signed_codes": [],
            },
        },
    ],
)
def test_scan_next_submit_rejects_ack_without_closed_postcondition(raw):
    handlers = build_host_primitive_handler_map(
        HostPrimitivePorts(
            describe_account=_descriptor,
            scan_next_submit=lambda descriptor, items, skip_station_errors: raw,
            scan_next_verify=lambda descriptor, items, started, finished: {
                "ok": True,
                "verified": True,
                "record_count": len(items),
                "identities_sha256": _scan_next_identities_sha256(items),
            },
        ),
        cursor_secret=_SECRET,
    )

    with pytest.raises(PluginExecutionError):
        handlers[("browser.invoke", "ronghui.scan_next.submit")](
            _context("ronghui.scan_next.submit"),
            {"items": [{"bill_code": "R1", "station_name": "A站"}]},
        )


def test_production_scan_next_calls_low_level_run_flow_and_never_whole_tool():
    class Manager:
        def require_active_binding_descriptor(self, account_id: str) -> dict[str, str]:
            assert account_id == "scan-account"
            return {
                "account_id": account_id,
                "system": "ronghui",
                "account_purpose": "general",
                "session_profile": "scan-profile",
            }

        def require_authenticated_binding(self, _account_id: str) -> dict[str, str]:
            raise AssertionError("production describe_account must not authenticate online")

    items = [{"bill_code": "R1", "station_name": "A站"}]
    low_level = {
        "ok": True,
        "stage": "done",
        "detail": {
            "items": items,
            "stations": [
                {"station_name": "A站", "count": 1, "bill_codes": ["R1"]}
            ],
            "total_scanned": 1,
            "skipped_signed_codes": [],
        },
    }
    handlers = build_production_host_primitive_handler_map(
        account_manager=Manager(),
        cursor_secret=_SECRET,
        capability_authorizer=lambda _descriptor, _capability: None,
    )
    with (
        patch(
            "agent.tms_runtime.scripts.scan_next.run_flow",
            return_value=low_level,
        ) as run_flow,
        patch(
            "agent.tms_runtime.scripts.scan_next.run_once",
            side_effect=AssertionError("whole-tool fallback is forbidden"),
        ) as run_once,
    ):
        result = handlers[("browser.invoke", "ronghui.scan_next.submit")](
            _context("ronghui.scan_next.submit"),
            {"items": items},
        )

    assert result["scanned"] == 1
    assert run_flow.call_args.kwargs == {
        "skip_station_errors": False,
        "items": items,
        "session_profile": "scan-profile",
    }
    run_once.assert_not_called()


def _authoritative_scan_row(*, row_id: str = "row-1") -> dict[str, str]:
    return {
        "BILL_CODE": "R123456789010001",
        "DATA_FROM": "K13",
        "PRE_OR_NEXT_STATION": "A站",
        "REGISTER_DATE": "2026-08-15 08:00:02",
        "ROW_ID": row_id,
        "SCAN_DATE": "2026-08-15 08:00:02",
        "SCAN_SITE_CODE": "site-1",
        "SCAN_TYPE": "发件",
    }


class _ScanReadbackResponse:
    status_code = 200

    def __init__(self, rows: list[dict[str, str]], total: int | None = None) -> None:
        self._rows = rows
        self._total = len(rows) if total is None else total

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict[str, object]:
        return {"data": self._rows, "total": self._total}


def test_scan_next_adapter_reads_the_fresh_authoritative_send_scan_ledger():
    class Session:
        def __init__(self) -> None:
            self.calls: list[dict[str, Any]] = []

        def post(self, _url, **kwargs):
            self.calls.append(kwargs)
            return _ScanReadbackResponse([_authoritative_scan_row()])

    session = Session()
    items = [{"bill_code": "R123456789010001", "station_name": "A站"}]
    with (
        patch(
            "agent.tms_runtime.scripts.login_manager.TMSAuth"
        ) as auth_factory,
        patch(
            "agent.tms_runtime.scripts.receipts_sync._read_user_info_cookie",
            return_value={"siteCode": "site-1"},
        ),
        patch(
            "agent.tms_runtime.scripts.receipts_sync._resolve_login_site_code_from_user_info",
            return_value="site-1",
        ),
    ):
        auth_factory.return_value.login_and_get_session.return_value = session
        result = _scan_next_verify(
            _descriptor("scan-account"),
            items,
            "2026-08-15T00:00:00+00:00",
            "2026-08-15T00:00:05+00:00",
        )

    assert result == {
        "ok": True,
        "verified": True,
        "record_count": 1,
        "identities_sha256": _scan_next_identities_sha256(items),
    }
    assert len(session.calls) == 1
    assert session.calls[0]["params"] == {"id": "FIND_SEND_SCAN_RECORD"}
    # The 扫描记录查询 page's 单号 query; a date-range query ignores the bills.
    assert session.calls[0]["data"] == {
        "BILL_CODE": "R123456789010001",
        "LOGIN_SITE_CODE": "site-1",
        "pageIndex": "0",
        "pageSize": "500",
        "sortField": "",
        "sortOrder": "",
    }


def test_scan_next_adapter_joins_multiple_waybills_with_commas():
    class Session:
        def __init__(self) -> None:
            self.calls: list[dict[str, Any]] = []

        def post(self, _url, **kwargs):
            self.calls.append(kwargs)
            return _ScanReadbackResponse(
                [
                    _authoritative_scan_row(row_id="row-1"),
                    {
                        **_authoritative_scan_row(row_id="row-2"),
                        "BILL_CODE": "R123456789010002",
                    },
                ]
            )

    session = Session()
    items = [
        {"bill_code": "R123456789010001", "station_name": "A站"},
        {"bill_code": "R123456789010002", "station_name": "A站"},
    ]
    with (
        patch("agent.tms_runtime.scripts.login_manager.TMSAuth") as auth_factory,
        patch(
            "agent.tms_runtime.scripts.receipts_sync._read_user_info_cookie",
            return_value={"siteCode": "site-1"},
        ),
        patch(
            "agent.tms_runtime.scripts.receipts_sync._resolve_login_site_code_from_user_info",
            return_value="site-1",
        ),
    ):
        auth_factory.return_value.login_and_get_session.return_value = session
        result = _scan_next_verify(
            _descriptor("scan-account"),
            items,
            "2026-08-15T00:00:00+00:00",
            "2026-08-15T00:00:05+00:00",
        )

    assert result["record_count"] == 2
    assert session.calls[0]["data"]["BILL_CODE"] == "R123456789010001,R123456789010002"
    assert "searchOrderInput" not in session.calls[0]["data"]


@pytest.mark.parametrize("case", ["zero", "multiple", "incomplete", "paged"])
def test_scan_next_authoritative_readback_fails_unknown_for_non_exact_rows(case):
    total = None
    if case == "zero":
        rows: list[dict[str, str]] = []
    elif case == "paged":
        # Ledger pages have no stable order; a result beyond one page is not proof.
        rows = [_authoritative_scan_row()]
        total = 501
    elif case == "multiple":
        rows = [
            _authoritative_scan_row(row_id="row-1"),
            _authoritative_scan_row(row_id="row-2"),
        ]
    else:
        incomplete = _authoritative_scan_row()
        incomplete.pop("DATA_FROM")
        rows = [incomplete]

    class Session:
        def post(self, _url, **_kwargs):
            return _ScanReadbackResponse(rows, total)

    with (
        patch(
            "agent.tms_runtime.scripts.login_manager.TMSAuth"
        ) as auth_factory,
        patch(
            "agent.tms_runtime.scripts.receipts_sync._read_user_info_cookie",
            return_value={"siteCode": "site-1"},
        ),
        patch(
            "agent.tms_runtime.scripts.receipts_sync._resolve_login_site_code_from_user_info",
            return_value="site-1",
        ),
    ):
        auth_factory.return_value.login_and_get_session.return_value = Session()
        with pytest.raises(PluginExecutionError) as exc:
            _scan_next_verify(
                _descriptor("scan-account"),
                [{"bill_code": "R123456789010001", "station_name": "A站"}],
                "2026-08-15T00:00:00+00:00",
                "2026-08-15T00:00:05+00:00",
            )

    assert exc.value.code == "WRITE_OUTCOME_UNKNOWN"


def test_scan_next_submit_logs_page_failure_reason(caplog):
    from agent.tms_runtime.scripts import scan_next
    from plugin_core_adapters import host_primitives as host_primitives_adapter

    failed = {
        "ok": False,
        "stage": "input_bill_code",
        "message": "RuntimeError: 录入单号后出现未预期提示: 测试提示",
        "detail": {"bill_code": "R0000000001", "stations": []},
    }
    with (
        patch.object(scan_next, "run_flow", return_value=failed),
        patch.object(host_primitives_adapter, "_required_profile", return_value="default"),
        caplog.at_level("WARNING", logger=host_primitives_adapter.__name__),
    ):
        raw = host_primitives_adapter._scan_next_submit({}, [{"bill_code": "R0000000001", "station_name": "测试站"}])

    assert raw["ok"] is False
    assert "stage=input_bill_code" in caplog.text
    assert "bill_code=R0000000001" in caplog.text
    assert "uploaded_stations=0" in caplog.text
    assert "录入单号后出现未预期提示: 测试提示" in caplog.text
