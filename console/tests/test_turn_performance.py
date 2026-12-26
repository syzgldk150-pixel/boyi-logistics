"""Exercise the actual aggregation offline, translating only MySQL clock/parameter syntax."""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta
from http import HTTPStatus
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from console.routes.llm_settings import handle_get
from console.tests import test_llm_settings as settings

_PATH = "/settings/llm/performance"
_NOW = datetime(2026, 12, 23, 9, 30)


@pytest.fixture
def case():
    test = settings.LLMSettingsConsoleTests()
    test.setUp()
    test.app.repository = SimpleNamespace(connect=Mock(side_effect=RuntimeError("do not expose DB details")))
    return test


def _get(case, query=None, user=None):
    handler = settings._Handler(user=user or case._user("super_admin"))
    assert handle_get(case.app, handler, _PATH, _PATH, query or {})
    assert not case.agent_calls
    return case.sent_payload


@contextmanager
def _database(rows):
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.create_function("NOW", 1, lambda _precision: str(_NOW))
    db.create_function("TIMESTAMPADD", 3, lambda _unit, hours, now: str(datetime.fromisoformat(now) + timedelta(hours=hours)))
    try:
        db.execute("CREATE TABLE agent_conversation_turns (channel, outcome, model, duration_ms, error_code, created_at)")
        db.executemany(
            "INSERT INTO agent_conversation_turns VALUES (?, ?, ?, ?, ?, ?)",
            [(*fields, str(_NOW - timedelta(seconds=age))) for *fields, age in rows],
        )
        db.execute("PRAGMA query_only = ON")
        cursor = db.cursor()

        def execute(sql, args):
            cursor.execute(sql.replace("%s", "?").replace("TIMESTAMPADD(HOUR,", "TIMESTAMPADD('HOUR',"), args)

        yield SimpleNamespace(cursor=lambda: nullcontext(SimpleNamespace(execute=execute, fetchall=cursor.fetchall)))
    finally:
        db.close()


def test_recorded_turns_exact_percentiles_and_channels(case):
    rows = [
        ("feishu", "FIXED", None, ms, None, 3600) for ms in range(20)
    ] + [
        ("feishu", "READ", "private-model", 800, None, 30),
        ("feishu", "ERROR", None, 70, "REDACTED", 1),
        ("wechat", "REPLY", "   ", 100, None, 3601),
        ("console", "PLUGIN", None, 55, None, 86400),
        ("console", "READ", "private-model", 901, "REDACTED", 10),
        ("console", "READ", "private-model", 777, None, 86401),
        ("feishu", "FIXED", None, 300, None, 0),
    ]
    case.app.repository.connect = lambda: _database(rows)
    data = _get(case)["data"]
    assert case.sent_status == HTTPStatus.OK
    assert data["channel"] == "all" and data["hours"] == 24 and data["cost"] is None
    assert data["groups"]["all"] == {"turns": 25, "errors": 2, "p50_ms": 12, "p95_ms": 800, "share_pct": 100}
    assert data["groups"]["fixed"] == {"turns": 20, "errors": 0, "p50_ms": 9, "p95_ms": 18, "share_pct": 80}
    assert data["groups"]["model"] == {"turns": 2, "errors": 1, "p50_ms": 800, "p95_ms": 901, "share_pct": 8}
    assert data["groups"]["unclassified"] == {"turns": 3, "errors": 1, "p50_ms": 70, "p95_ms": 100, "share_pct": 12}
    assert "private-model" not in json.dumps(data) and "REDACTED" not in json.dumps(data)
    feishu = _get(case, {"channel": ["feishu"], "hours": ["1"]})["data"]["groups"]
    assert feishu["all"]["turns"] == 22
    assert feishu["fixed"]["share_pct"] == 90.9
    assert _get(case, {"hours": ["168"]})["data"]["groups"]["all"]["turns"] == 26


def test_zero_duration_is_not_an_empty_group_or_query(case):
    case.app.repository.connect = lambda: _database([("wechat", "FIXED", None, 0, None, 10)])
    groups = _get(case, {"channel": ["wechat"]})["data"]["groups"]
    assert groups["fixed"]["p50_ms"] == groups["fixed"]["p95_ms"] == 0
    assert groups["model"] == {"turns": 0, "errors": 0, "p50_ms": None, "p95_ms": None, "share_pct": 0}
    empty = _get(case, {"channel": ["console"]})["data"]["groups"]
    assert empty["all"]["turns"] == 0 and all(group["share_pct"] is None for group in empty.values())


@pytest.mark.parametrize("query", [{"hours": ["0"]}, {"hours": ["1", "24"]}, {"channel": ["other"]}, {"actor": ["one"]}])
def test_reject_unbounded_or_ambiguous_filters_before_reading(case, query):
    assert _get(case, query)["error_code"] == "INVALID_PERFORMANCE_FILTER"
    assert case.sent_status == HTTPStatus.BAD_REQUEST
    case.app.repository.connect.assert_not_called()


@pytest.mark.parametrize("user", [
    {"id": 1, "role": "admin"}, {"id": 0, "role": "super_admin"},
    {"id": 1, "role": "super_admin", "is_legacy_basic_auth": True},
])
def test_only_real_super_admin_can_load_or_see_performance(case, user):
    assert _get(case, user=user)["error_code"] == "SUPER_ADMIN_REQUIRED"
    assert case.sent_status == HTTPStatus.FORBIDDEN
    case.app._send_html = lambda handler, body: setattr(case, "html", body)
    case.app.llm_settings.render(settings._Handler(user=user), {})
    assert "data-turn-performance" not in case.html
    case.app.repository.connect.assert_not_called()


def test_unavailable_statistics_are_neither_empty_nor_exported_as_raw_errors(case):
    result = _get(case)
    assert case.sent_status == HTTPStatus.SERVICE_UNAVAILABLE
    assert result["error_code"] == "TURN_PERFORMANCE_UNAVAILABLE"
    assert "data" not in result and "DB details" not in str(result)
    case.app._send_html = lambda handler, body: setattr(case, "html", body)
    case.app.llm_settings.render(settings._Handler(user=case._user("super_admin")), {})
    assert "data-turn-performance" in case.html and "费用不可用" in case.html
    assert "旧版固定处理可能漏计" in case.html
