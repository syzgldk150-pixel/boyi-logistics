"""Migration 101 on a real MySQL holding customer-service AI rows keyed by collector source.

2026-12-04: problems have one source, the original platform. Old suggestions, cases and automatic
replies get the business account their source was uniquely bound to (or ``source:<id>`` when the
source had none or several), keep their data, and the repository then works by account.
"""
from __future__ import annotations

import os
import re
from unittest.mock import patch
from uuid import uuid4

import pytest

from shared.customer_service_ai import CustomerServiceAIError, CustomerServiceAIRepository
from tests.mysql_isolated_fixtures import migration_helper

pytestmark = pytest.mark.skipif(
    os.getenv("RUN_MYSQL_INTEGRATION") != "1", reason="requires explicit isolated MySQL 8",
)
ONE = "11111111-1111-4111-8111-111111111111"     # bound to exactly one account
TWO = "22222222-2222-4222-8222-222222222222"     # bound to two accounts: ambiguous
NONE = "33333333-3333-4333-8333-333333333333"    # no account binding left
SID = "44444444-4444-4444-8444-444444444444"


@pytest.fixture
def helper():
    from tests.mysql_database_cleanup import drop_test_database

    assert re.fullmatch(r"[A-Za-z0-9_]+_test", os.environ["AGENT_DB_NAME"])
    helper = migration_helper("Migration101Database", "migration_101_" + uuid4().hex + "_test")
    with helper._server_connection() as connection, connection.cursor() as cursor:
        cursor.execute(f"CREATE DATABASE `{helper.database}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci")
    discover = helper.runner.discover_migrations
    try:
        with patch.object(helper.runner, "discover_migrations", lambda: [item for item in discover() if item[0] < "101"]):
            helper._run_migrations(helper.database)
        yield helper
    finally:
        with helper._server_connection() as connection, connection.cursor() as cursor:
            drop_test_database(cursor, helper.database)


def _seed(helper):
    with helper._connection() as connection, connection.cursor() as cursor:
        for source_id, provider in ((ONE, "ronghui"), (TWO, "yunda"), (NONE, "yunda")):
            cursor.execute(
                "INSERT INTO module_data_sources (source_id, identity_fingerprint, module, provider, organization_key,"
                " dataset, contract_version, dedup_contract, display_name, producer_generation, revision,"
                " last_request_id, status, created_at, updated_at) VALUES (%s, %s, 'customer_service', %s, 'org',"
                " 'problems', 'v1', 'd', 'synthetic', 1, 1, 'r', 'ACTIVE', NOW(6), NOW(6))",
                (source_id, source_id.replace("-", "")[:32] * 2, provider))
        for provider, account_id, source_id in (("ronghui", "ronghui_default", ONE), ("yunda", "yunda_a", TWO),
                                                ("yunda", "yunda_b", TWO)):
            cursor.execute("INSERT INTO module_data_source_accounts (module, provider, account_id, source_id)"
                           " VALUES ('customer_service', %s, %s, %s)", (provider, account_id, source_id))
        for index, source_id in enumerate((ONE, TWO, NONE)):
            cursor.execute(
                "INSERT INTO cs_suggestions (suggestion_id, source_id, external_id, source_direction, waybill_no,"
                " scenario_id, tier, confidence, reply_text, reason, evidence_json, knowledge_json)"
                " VALUES (%s, %s, 'p1', 'received', 'W1', 'urge', 'L1', 0.90, '合成回复', 'r', '[]', '[]')",
                (f"{index}" + SID[1:], source_id))
            cursor.execute(
                "INSERT INTO cs_cases (request_id, source_id, external_id, source_direction, platform, waybill_no,"
                " problem_type, problem_text, scenario_id, suggestion_use, reply_text, prob_status, actor_id)"
                " VALUES (%s, %s, 'p1', 'received', 'ronghui', 'W1', '催件', 't', 'urge', 'adopted', '合成回复', '已处理', 'a')",
                (f"{index}" + SID[1:], source_id))
            cursor.execute(
                "INSERT INTO cs_auto_replies (source_id, external_id, source_direction, suggestion_id, template_id,"
                " platform, waybill_no, reply_text, status) VALUES (%s, 'p1', 'received', %s, 't-1', 'ronghui', 'W1',"
                " '合成回复', 'confirmed')", (source_id, f"{index}" + SID[1:]))
        connection.commit()


def _apply(helper):
    with patch.dict(os.environ, helper._environment(helper.database), clear=False):
        helper.runner.run(check_only=False)


def _repository(helper):
    def connect():
        return helper.pymysql.connect(host=helper.host, port=helper.port, user=helper.user, password=helper.password,
                                      database=helper.database, charset="utf8mb4", autocommit=False)
    return CustomerServiceAIRepository(connect)


def test_101_backfills_accounts_keeps_old_rows_and_the_repository_works_by_account(helper):
    _seed(helper)
    _apply(helper)
    with helper._connection() as connection, connection.cursor() as cursor:
        cursor.execute("SELECT source_id, account_id, platform FROM cs_suggestions ORDER BY suggestion_id")
        suggestions = [(row["source_id"], row["account_id"], row["platform"]) for row in cursor.fetchall()]
        cursor.execute("SELECT account_id FROM cs_cases ORDER BY request_id")
        cases = [row["account_id"] for row in cursor.fetchall()]
        cursor.execute("SELECT account_id, status FROM cs_auto_replies ORDER BY account_id")
        autos = [(row["account_id"], row["status"]) for row in cursor.fetchall()]
        cursor.execute("SELECT COUNT(*) AS n FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE()"
                       " AND TABLE_NAME='cs_source_account_map'")
        leftover = cursor.fetchone()["n"]
    assert suggestions == [(ONE, "ronghui_default", "ronghui"), (TWO, f"source:{TWO}", ""), (NONE, f"source:{NONE}", "")]
    assert cases == ["ronghui_default", f"source:{TWO}", f"source:{NONE}"]
    assert sorted(autos) == sorted([("ronghui_default", "confirmed"), (f"source:{TWO}", "confirmed"),
                                    (f"source:{NONE}", "confirmed")])
    assert leftover == 0

    repository = _repository(helper)
    key = ("ronghui_default", "p1", "received")
    assert repository.auto_status([key]) == {key: "confirmed"}
    assert repository.learned_keys([key, ("ronghui_default", "p2", "received")]) == {key}
    with pytest.raises(CustomerServiceAIError) as exists:
        repository.begin_auto_reply({"account_id": "ronghui_default", "external_id": "p1", "source_direction": "received",
                                     "suggestion_id": SID, "template_id": "t", "platform": "ronghui",
                                     "waybill_no": "W1", "reply_text": "r"})
    assert exists.value.code == "AUTO_REPLY_EXISTS"
    # The same platform id under another account is a different problem.
    repository.begin_auto_reply({"account_id": "price_default", "external_id": "p1", "source_direction": "received",
                                 "suggestion_id": SID, "template_id": "t", "platform": "ronghui",
                                 "waybill_no": "W1", "reply_text": "r", "status": "started"})
    stored = repository.record_case({
        "request_id": SID, "account_id": "ronghui_default", "external_id": "p9", "source_direction": "received",
        "platform": "ronghui", "waybill_no": "W9", "problem_type": "催件", "problem_text": "t", "scenario_id": "urge",
        "suggestion_id": None, "suggestion_use": "platform", "reply_text": "原站回复", "prob_status": "已处理",
        "evidence": None, "actor_id": "learning_scan"})
    assert stored["replayed"] is False
    platform_stat = next(row for row in repository.scenario_stats() if row["scenario_id"] == "urge")
    assert platform_stat["platform"] == 1


def test_101_revokes_templates_for_customers_asking_again(helper):
    _seed(helper)
    _apply(helper)
    with helper._connection() as connection, connection.cursor() as cursor:
        cursor.execute("UPDATE cs_auto_replies SET updated_at=CURRENT_TIMESTAMP(6) - INTERVAL 2 MINUTE")
        connection.commit()
    repository = _repository(helper)
    key = ("ronghui_default", "p1", "received")
    reasked = repository.revoke_for_reasks([key])
    assert [(row["account_id"], row["waybill_no"]) for row in reasked] == [("ronghui_default", "W1")]
    assert repository.revoke_for_reasks([key]) == []  # flagged once, not again
