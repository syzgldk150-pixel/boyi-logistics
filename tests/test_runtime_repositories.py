from __future__ import annotations

from datetime import datetime
import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch

from tools import phase7_mysql_store
from shared.runtime_repositories import (
    ScheduledTaskRepository,
    WaybillRepository,
    WorkflowResourceRepository,
)


class _Cursor:
    def __init__(self, rows=None, row=None):
        self.rows = list(rows or [])
        self.row = row
        self.rowcount = 0
        self.calls = []

    def execute(self, sql, params=None):
        self.calls.append((" ".join(sql.split()), params))

    def fetchall(self):
        return list(self.rows)

    def fetchone(self):
        return self.row

    def close(self):
        pass


class _Connection:
    def __init__(self, cursor):
        self._cursor = cursor
        self.closed = False

    def cursor(self, _cursor_factory=None):
        return self._cursor

    def close(self):
        self.closed = True


class RuntimeRepositoryTests(unittest.TestCase):
    def test_waybill_projection_preserves_numeric_zero_and_missing_values(self):
        row = WaybillRepository._normalized_record({
            "waybill_no": "TEST-1", "recorded_cost": 0, "receipt_required": 0,
            "to_pay_amount": None, "cod_amount": "10.15",
        })
        self.assertEqual("0", row["recorded_cost"])
        self.assertEqual("0", row["receipt_required"])
        self.assertEqual("", row["to_pay_amount"])
        self.assertEqual("10.15", row["cod_amount"])

    def test_waybill_list_by_numbers_uses_bounded_binary_exact_read(self):
        cursor = _Cursor(
            rows=[
                {"id": 1, "waybill_no": "WB-1"},
                {"id": 2, "waybill_no": "WB-1"},
                {"id": 3, "waybill_no": "wb-2"},
            ]
        )
        connection = _Connection(cursor)
        repository = WaybillRepository(lambda: connection)

        rows = repository.list_by_numbers(["WB-1", "wb-2"])

        self.assertEqual(["WB-1", "WB-1", "wb-2"], [row["waybill_no"] for row in rows])
        sql, params = cursor.calls[0]
        self.assertIn("WHERE BINARY waybill_no IN (%s, %s)", sql)
        self.assertIn("ORDER BY BINARY waybill_no, id", sql)
        self.assertEqual(["WB-1", "wb-2"], params)
        self.assertNotIn("LIMIT 1", sql)
        self.assertTrue(connection.closed)

    def test_waybill_list_by_numbers_rejects_invalid_identity_sets(self):
        repository = WaybillRepository(lambda: _Connection(_Cursor()))

        for identities in ([], [""], ["WB-1", "WB-1"]):
            with self.subTest(identities=identities), self.assertRaises(ValueError):
                repository.list_by_numbers(identities)

    def test_waybill_list_by_numbers_rejects_database_extra_identity(self):
        cursor = _Cursor(rows=[{"id": 1, "waybill_no": "WB-EXTRA"}])
        repository = WaybillRepository(lambda: _Connection(cursor))

        with self.assertRaisesRegex(RuntimeError, "extra identity"):
            repository.list_by_numbers(["WB-1"])

    def test_waybill_status_update_uses_binary_exact_identity_match(self):
        cursor = _Cursor()
        cursor.rowcount = 1
        repository = WaybillRepository(lambda: _Connection(cursor))

        result = repository.update_statuses(
            ["WB-1"],
            "signed",
            validate_schema=False,
        )

        sql, params = cursor.calls[0]
        self.assertIn("WHERE BINARY waybill_no IN (%s)", sql)
        self.assertEqual(["signed", "WB-1", "ronghui"], params)
        self.assertEqual(3, result["updated"])
        self.assertEqual(["ronghui", "yunda", "ocr"], [params[-1] for _, params in cursor.calls])

    def test_projection_status_update_marks_after_schema_validation_and_before_update(self):
        marks: list[str] = []
        testcase = self

        class MarkerCursor(_Cursor):
            def execute(self, sql, params=None):
                if "UPDATE " in sql:
                    testcase.assertEqual(["started"], marks)
                super().execute(sql, params)

        cursor = MarkerCursor(
            rows=[
                {"COLUMN_NAME": column}
                for column in ("id", "waybill_no", "insurance_amount", "cod_amount", "status", "scan_status")
            ]
        )
        cursor.rowcount = 1
        connection = _Connection(cursor)

        with patch.object(phase7_mysql_store, "_connect", return_value=connection):
            result = phase7_mysql_store.update_console_waybill_statuses(
                ["WB-1"],
                "signed",
                mark_write_started=lambda: marks.append("started"),
            )

        self.assertEqual(3, result["updated"])
        self.assertEqual(["started"], marks)
        self.assertIn("information_schema.COLUMNS", cursor.calls[0][0])
        self.assertIn("UPDATE ronghui_waybills", cursor.calls[1][0])

    def test_projection_schema_failure_does_not_mark_or_update(self):
        marks: list[str] = []
        cursor = _Cursor(rows=[])
        connection = _Connection(cursor)

        with patch.object(phase7_mysql_store, "_connect", return_value=connection):
            with self.assertRaisesRegex(RuntimeError, "schema is not migrated"):
                phase7_mysql_store.update_console_waybill_statuses(
                    ["WB-1"],
                    "signed",
                    mark_write_started=lambda: marks.append("started"),
                )

        self.assertEqual([], marks)
        self.assertEqual(1, len(cursor.calls))
        self.assertIn("information_schema.COLUMNS", cursor.calls[0][0])

    def test_scheduled_task_list_decodes_json_and_formats_timestamps(self):
        cursor = _Cursor(
            rows=[
                {
                    "id": "daily",
                    "name": "每日任务",
                    "tool_name": "sync",
                    "tool_params": '{"scope":"today"}',
                    "cron_expression": "0 1 * * *",
                    "enabled": 1,
                    "last_run": datetime(2026, 8, 8, 1, 0, 0),
                    "last_status": "success",
                    "last_duration_ms": 12,
                    "last_message": None,
                    "configuration_version": 3,
                    "updated_at": datetime(2026, 8, 8, 1, 1, 0),
                    "created_at": datetime(2026, 8, 1, 1, 0, 0),
                }
            ]
        )
        connection = _Connection(cursor)
        repository = ScheduledTaskRepository(lambda: connection)

        rows = repository.list_tasks(enabled_only=True)

        self.assertEqual({"scope": "today"}, rows[0]["tool_params"])
        self.assertEqual("2026-08-08 01:00:00", rows[0]["last_run"])
        self.assertEqual(3, rows[0]["configuration_version"])
        self.assertEqual("2026-08-08 01:01:00", rows[0]["updated_at"])
        self.assertIn("WHERE enabled=TRUE", cursor.calls[0][0])
        self.assertTrue(connection.closed)

    def test_workflow_resource_record_decodes_config(self):
        cursor = _Cursor(
            row={
                "resource_key": "phase7.source",
                "config_json": '{"table_id":"tbl"}',
                "source": "manual",
                "configuration_version": 4,
                "config_sha256": "a" * 64,
                "computed_config_sha256": "a" * 64,
                "updated_at": datetime(2026, 8, 8, 1, 0, 0),
                "created_at": datetime(2026, 8, 1, 1, 0, 0),
            }
        )
        repository = WorkflowResourceRepository(lambda: _Connection(cursor))

        row = repository.get_record("phase7.source")

        self.assertEqual({"table_id": "tbl"}, row["config"])
        self.assertEqual(4, row["configuration_version"])
        self.assertEqual("2026-08-08 01:00:00", row["updated_at"])
        self.assertEqual(("phase7.source",), cursor.calls[0][1])

    def test_filtered_resource_read_is_bounded_and_checks_integrity(self):
        cursor = _Cursor(rows=[{
            "resource_key": "fixed", "configuration_version": 1, "config_json": '{"route_key":"a"}',
            "config_sha256": "a" * 64, "computed_config_sha256": "a" * 64,
        }])
        repository = WorkflowResourceRepository(lambda: _Connection(cursor))
        self.assertEqual([], repository.list_records(resource_keys=()))
        self.assertEqual([], cursor.calls)
        rows = repository.list_records(resource_keys=("fixed", "missing"))
        self.assertEqual({"route_key": "a"}, rows[0]["config"])
        self.assertEqual(1, len(cursor.calls))
        self.assertIn("WHERE resource_key IN (%s, %s)", cursor.calls[0][0])
        self.assertEqual(("fixed", "missing"), cursor.calls[0][1])
        cursor.rows[0]["computed_config_sha256"] = "b" * 64
        with self.assertRaisesRegex(ValueError, "revision is invalid"):
            repository.list_records(resource_keys=("fixed",))

    def test_workflow_resource_upsert_bumps_revision_only_for_changed_state(self):
        cursor = _Cursor()
        repository = WorkflowResourceRepository(lambda: _Connection(cursor))

        repository.upsert(
            "phase7.scan_webhook",
            {"resource_kind": "webhook_route", "path": "webhook/phase7/scan"},
            source="migration",
        )

        sql, params = cursor.calls[0]
        self.assertIn("configuration_version = configuration_version + IF", sql)
        self.assertIn("config_sha256 = SHA2", sql)
        self.assertEqual("phase7.scan_webhook", params[0])
        self.assertEqual(params[1], params[2])
        self.assertEqual("migration", params[3])

    def test_scheduled_task_group_write_uses_one_connection(self):
        cursor = _Cursor()
        connection = _Connection(cursor)
        repository = ScheduledTaskRepository(lambda: connection)

        repository.replace_tasks(
            [
                {
                    "id": "daily__slot_1",
                    "name": "每日任务",
                    "tool_name": "sync",
                    "tool_params": {},
                    "cron_expression": "0 1 * * *",
                    "enabled": True,
                }
            ],
            stale_task_ids={"daily__slot_0"},
        )

        self.assertEqual(2, len(cursor.calls))
        self.assertIn("INSERT INTO scheduled_tasks", cursor.calls[0][0])
        self.assertIn("configuration_version = configuration_version + IF", cursor.calls[0][0])
        self.assertNotIn("NOT (name <=> VALUES(name))", cursor.calls[0][0])
        self.assertEqual(("daily__slot_0",), cursor.calls[1][1])

    def test_runtime_updates_do_not_increment_task_configuration_version(self):
        cursor = _Cursor()
        repository = ScheduledTaskRepository(lambda: _Connection(cursor))

        repository.update_runtime(
            "daily",
            last_status="success",
            last_duration_ms=15,
            last_message=None,
        )

        sql, params = cursor.calls[0]
        self.assertIn("updated_at=updated_at", sql)
        self.assertNotIn("configuration_version", sql)
        self.assertEqual(("success", 15, None, "daily"), params)

    def test_migration_runner_discovers_ordered_sql_without_loading_configuration(self):
        project_root = Path(__file__).resolve().parents[1]
        script_path = project_root / "agent" / "scripts" / "run_migrations.py"
        spec = importlib.util.spec_from_file_location("test_run_migrations", script_path)
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(module)

        migrations = module.discover_migrations(project_root / "agent" / "migrations")

        self.assertEqual(
            [f"{number:03d}" for number in range(1, 150)],
            [version for version, _ in migrations],
        )
        self.assertEqual(
            ["126_driver_dispatch.sql", "127_driver_contacts.sql",
             "128_finance_delivery_drafts.sql", "129_finance_delivery_adjustments.sql", "130_finance_delivery_date_source.sql",
             "131_driver_manual.sql", "132_driver_pickups.sql", "133_driver_claims.sql", "134_driver_finance.sql",
             "135_driver_problem_reports.sql", "136_driver_route_settings.sql", "137_driver_day_handover.sql",
             "138_warehouse_events.sql", "139_mcp_transport_watches.sql", "140_mcp_client_controls.sql",
             "141_automatic_service_claims.sql", "142_waybill_orders.sql",
             "143_receipt_share_controls.sql", "144_finance_voucher_scans.sql", "145_finance_order_workflow.sql",
             "146_finance_scan_inbox.sql", "147_finance_settlement_defaults.sql", "148_finance_xinxiang.sql", "149_driver_scan_claims.sql"],
            [path.name for version, path in migrations if version >= "126"],
        )
        self.assertEqual(
            ["050_normalize_local_waybill_dates.sql", "051_separate_boyi_waybills.sql", "052_boyi_waybill_receipt_required.sql", "053_problem_write_intents.sql", "054_boyi_waybill_sender_address.sql"],
            [path.name for version, path in migrations if version in {"050", "051", "052", "053", "054"}],
        )
        self.assertEqual(
            [
                "109_finance_cash_flow.sql",
                "110_finance_cod.sql",
                "111_finance_daily_checks.sql",
                "112_finance_dimension_snapshots.sql",
                "113_finance_query_presets.sql",
                "114_finance_daily_scope.sql",
                "115_line_waybills.sql",
            ],
            [path.name for version, path in migrations if "109" <= version <= "115"],
        )
        self.assertNotIn("load_dotenv", script_path.read_text(encoding="utf-8").split("def _connect", 1)[0])
        for _, path in migrations:
            self.assertTrue(module.split_sql_statements(path.read_text(encoding="utf-8")))

    def test_feishu_queue_migration_recovers_before_installing_single_active_guard(self):
        project_root = Path(__file__).resolve().parents[1]
        migration = (
            project_root
            / "agent"
            / "migrations"
            / "023_feishu_approval_queue_single_active.sql"
        ).read_text(encoding="utf-8")

        normalize_at = migration.index("UPDATE feishu_approval_deliveries AS delivery")
        recovery_at = migration.index("UPDATE outbox_events AS outbox")
        transaction_at = migration.index("START TRANSACTION")
        commit_at = migration.index("COMMIT")
        guard_at = migration.index("uq_feishu_approval_delivery_active_binding")
        self.assertLess(transaction_at, normalize_at)
        self.assertLess(normalize_at, guard_at)
        self.assertLess(recovery_at, guard_at)
        self.assertLess(recovery_at, commit_at)
        self.assertLess(commit_at, guard_at)
        self.assertIn("ROW_NUMBER() OVER", migration)
        self.assertIn("COUNT(*) OVER (PARTITION BY delivery.binding_id)", migration)
        self.assertIn("delivery.status='QUEUED'", migration)
        self.assertIn("delivery.activated_at=NULL", migration)
        self.assertIn("delivery.notified_at=NULL", migration)
        self.assertIn("DELETE consumption", migration)
        self.assertIn("outbox.status='PENDING'", migration)
        self.assertIn("outbox.attempt_count=0", migration)
        self.assertIn("outbox.published_at=NULL", migration)
        self.assertIn("CHECK (recovery_proven=TRUE)", migration)
        self.assertIn("requested_event.event_count=1", migration)
        self.assertIn("requested_event.outbox_count=1", migration)
        self.assertIn("information_schema.columns", migration)
        self.assertIn("information_schema.statistics", migration)
        self.assertIn("ADD COLUMN active_binding_id", migration)
        self.assertIn("CASE WHEN status=''ACTIVE'' THEN binding_id ELSE NULL END", migration)
        self.assertIn("END) VIRTUAL", migration)
        self.assertNotIn("END) STORED", migration)
        self.assertIn("ADD UNIQUE INDEX uq_feishu_approval_delivery_active_binding", migration)
        self.assertNotIn("ADD COLUMN IF NOT EXISTS", migration)
        self.assertNotIn("ADD UNIQUE INDEX IF NOT EXISTS", migration)


if __name__ == "__main__":
    unittest.main()
