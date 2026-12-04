"""Migration 102 on a real MySQL still holding the uninstalled customer-problem collector's rows.

2026-12-04: problems are read live from the original platform. With the collector instance
uninstalled, 102 exports and drops its five tables and removes the collector package versions
left behind, while action packages and the customer-service AI history stay. It refuses while a
collector instance is still installed.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from unittest.mock import patch
from uuid import uuid4

import pytest

from shared.automation_plugin_repository import AutomationPluginRepository
from tests.mysql_isolated_fixtures import migration_helper

pytestmark = pytest.mark.skipif(
    os.getenv("RUN_MYSQL_INTEGRATION") != "1", reason="requires explicit isolated MySQL 8",
)
SOURCE = "11111111-1111-4111-8111-111111111111"
COLLECTOR = {"purpose": "collector", "module": "customer_service", "dataset": "customer_service.problems", "version": "1"}
ACTION = {"purpose": "action", "module": "automation", "dataset": "", "version": ""}
TABLES = ("customer_problem_manual_fields", "customer_problem_records", "customer_problem_publications",
          "module_data_source_accounts", "module_data_sources")


@pytest.fixture
def helper(tmp_path):
    from tests.mysql_database_cleanup import drop_test_database

    assert re.fullmatch(r"[A-Za-z0-9_]+_test", os.environ["AGENT_DB_NAME"])
    helper = migration_helper("Migration102Database", "migration_102_" + uuid4().hex + "_test")
    with helper._server_connection() as connection, connection.cursor() as cursor:
        cursor.execute(f"CREATE DATABASE `{helper.database}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci")
    discover = helper.runner.discover_migrations
    helper.backups = tmp_path / "migration-backups"
    try:
        with patch.object(helper.runner, "discover_migrations", lambda: [item for item in discover() if item[0] < "102"]):
            helper._run_migrations(helper.database)
        yield helper
    finally:
        with helper._server_connection() as connection, connection.cursor() as cursor:
            drop_test_database(cursor, helper.database)


def _register(connection, plugin_id, version, management):
    digest = hashlib.sha256(f"{plugin_id}:{version}".encode()).hexdigest()
    hashes = {field: digest for field in (
        "package_sha256", "manifest_sha256", "tool_contract_sha256", "config_schema_sha256",
        "allowed_entrypoints_sha256", "invocation_contracts_sha256", "worker_requirement_sha256",
        "runtime_sha256", "scheduling_sha256", "install_root_metadata_sha256")}
    AutomationPluginRepository(connection).register_package_version(
        package={"plugin_id": plugin_id, "display_name": plugin_id, "description": "migration fixture"},
        version={**hashes, "version": version, "manifest_json": {"management": management},
                 "trust_source": "super_admin_upload", "install_root_metadata_json": {},
                 "runtime_model": "SERVICE_V2", "plugin_api": "2.0.0",
                 "installed_by_actor_id": "isolated-admin", "project_full_auto_allowed": False})


def _seed(helper, *, installed_collector=False):
    with helper._connection() as connection:
        _register(connection, "sync_customer_service_problems_v2", "2.2.0", COLLECTOR)
        _register(connection, "customer_problem_auto_reply_v2", "1.2.2", ACTION)
        if installed_collector:
            AutomationPluginRepository(connection).install_project_instance({
                "automation_id": "collector-still-here", "plugin_id": "sync_customer_service_problems_v2",
                "plugin_version": "2.2.0", "display_name": "collector", "install_request_id": str(uuid4()),
                "install_payload_sha256": "3" * 64, "installed_by_actor_id": "isolated-admin",
                "migration_authority": False})
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO module_data_sources (source_id, identity_fingerprint, module, provider, organization_key,"
                " dataset, contract_version, dedup_contract, display_name, producer_generation, revision,"
                " last_request_id, status, created_at, updated_at) VALUES (%s, %s, 'customer_service', 'ronghui',"
                " 'org', 'customer_service.problems', '1', 'd', 'synthetic', 1, 2, 'r', 'history_only', NOW(6), NOW(6))",
                (SOURCE, "a" * 64))
            cursor.execute("INSERT INTO module_data_source_accounts (module, provider, account_id, source_id)"
                           " VALUES ('customer_service', 'ronghui', 'ronghui_default', %s)", (SOURCE,))
            cursor.execute(
                "INSERT INTO customer_problem_publications (publication_id, source_id, run_id, producer_instance_id,"
                " producer_generation, source_revision, record_count, content_sha256, published_at)"
                " VALUES (%s, %s, 'run-1', 'gone', 1, 1, 1, %s, NOW(6))", ("22222222-2222-4222-8222-222222222222", SOURCE, "b" * 64))
            cursor.execute(
                "INSERT INTO customer_problem_records (source_id, external_id, source_direction, publication_id, waybill_no,"
                " source_status, resolved, source_updated_at, source_json, first_published_at, last_published_at)"
                " VALUES (%s, 'p1', 'received', %s, 'W1', '待处理', 0, '2026-12-01', '{}', NOW(6), NOW(6))",
                (SOURCE, "22222222-2222-4222-8222-222222222222"))
            cursor.execute(
                "INSERT INTO customer_problem_manual_fields (source_id, external_id, source_direction, note, revision,"
                " updated_at) VALUES (%s, 'p1', 'received', '合成备注', 1, NOW(6))", (SOURCE,))
            cursor.execute(
                "INSERT INTO cs_cases (request_id, source_id, account_id, external_id, source_direction, platform, waybill_no,"
                " problem_type, problem_text, scenario_id, suggestion_use, reply_text, prob_status, actor_id)"
                " VALUES (%s, %s, 'ronghui_default', 'p1', 'received', 'ronghui', 'W1', '催件', 't', 'urge', 'adopted',"
                " '合成回复', '已处理', 'a')", (str(uuid4()), SOURCE))
        connection.commit()


def _apply(helper):
    environment = {**helper._environment(helper.database), "MIGRATION_BACKUP_DIRECTORY": str(helper.backups)}
    with patch.dict(os.environ, environment, clear=False):
        helper.runner.run(check_only=False)


def _tables(helper):
    with helper._connection() as connection, connection.cursor() as cursor:
        cursor.execute("SELECT TABLE_NAME AS name FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE()")
        return {row["name"] for row in cursor.fetchall()}


def test_102_exports_and_drops_collector_tables_and_packages_but_keeps_ai_history(helper):
    _seed(helper)
    _apply(helper)

    assert not set(TABLES) & _tables(helper)
    with helper._connection() as connection, connection.cursor() as cursor:
        cursor.execute("SELECT plugin_id FROM automation_plugin_versions ORDER BY plugin_id")
        versions = [row["plugin_id"] for row in cursor.fetchall()]
        cursor.execute("SELECT plugin_id FROM automation_plugin_packages ORDER BY plugin_id")
        packages = [row["plugin_id"] for row in cursor.fetchall()]
        cursor.execute("SELECT account_id, source_id FROM cs_cases")
        cases = [(row["account_id"], row["source_id"]) for row in cursor.fetchall()]
        cursor.execute("SELECT version FROM schema_migrations WHERE version='102'")
        applied = cursor.fetchone()
    assert versions == packages == ["customer_problem_auto_reply_v2"]
    assert cases == [("ronghui_default", SOURCE)]
    assert applied is not None

    exports = sorted(helper.backups.glob("*-migration-102-removed-rows.jsonl"))
    assert len(exports) == 1
    records = [json.loads(line) for line in exports[0].read_text(encoding="utf-8").splitlines()]
    removed = records[-1]["removed_rows"]
    assert removed["automation_plugin_versions"] == 1
    assert removed["automation_plugin_packages"] == 1
    for table in TABLES:
        assert removed[table] == 1
    kept = next(row for row in records if row.get("table") == "customer_problem_records")["rows"][0]
    assert (kept["external_id"], kept["waybill_no"]) == ("p1", "W1")


def test_102_refuses_while_a_collector_instance_is_installed(helper):
    _seed(helper, installed_collector=True)
    with pytest.raises(Exception, match="(?i)cp102_collector_instance_still_installed"):
        _apply(helper)
    assert set(TABLES) <= _tables(helper)
