"""Missing evidence must not invent collector or source destinations."""
import json

from shared.collector_navigation import collector_invocation_navigation
from tests.test_module_data_sources_mysql import database  # noqa: F401


def test_unknown_invocation_does_not_use_current_sources(database):
    fixture, name = database
    with fixture._connection(name) as connection:
        result = collector_invocation_navigation(connection, "00000000-0000-4000-8000-000000000000")
    assert result == {"status": "unverified", "message": "运行所属来源尚未核验。", "sources": []}


class _Cursor:
    """Answers the two reads in order: this run's committed generation, then its captured sources."""

    def __init__(self, answers):
        self._answers = list(answers)
        self.description = None
        self._rows = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params):
        self._rows = self._answers.pop(0)

    def fetchall(self):
        return self._rows


class _Connection:
    def __init__(self, answers):
        self._cursor = _Cursor(answers)

    def cursor(self):
        return self._cursor


def test_customer_service_collector_links_its_main_page_although_the_module_has_sub_pages():
    """2026-12-02 起问题件处理多了“投诉/仲裁”子页；采集执行结果仍只链到主页面，不能因多个页面而报错。"""
    from shared.business_modules import BUSINESS_MODULE_BY_CODE

    assert len(BUSINESS_MODULE_BY_CODE["customer_service"].page_contributions) > 1
    manifest = {"management": {"purpose": "collector", "module": "customer_service",
                               "dataset": "customer_service.problems", "version": "1"}}
    connection = _Connection([
        [{"automation_id": "a1", "generation": 1, "plugin_id": "p1", "manifest_json": json.dumps(manifest)}],
        [{"source_id": "s1", "display_name": "合成来源"}],
    ])
    result = collector_invocation_navigation(connection, "00000000-0000-4000-8000-000000000001")
    assert result["status"] == "known"
    assert result["sources"] == [{"source_id": "s1", "display_name": "合成来源",
                                  "url": "/modules/customer-service?source_id=s1"}]
