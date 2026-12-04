"""Host-owned plugin config fields are hidden from and rejected in administrator input.

2026-12-04: the customer-problem collector (its ``recheck_items``) was removed; no current
plugin has Host-owned fields, so administrator config passes through as a detached copy.
"""
from __future__ import annotations

import pytest

from agent.automation_plugins.code_owned_fields import (
    code_owned_config_fields,
    without_code_owned_config,
)


@pytest.mark.parametrize(
    ("plugin_id", "trust_source"),
    (
        ("sync_customer_service_problems_v2", "super_admin_upload"),
        ("customer_problem_auto_reply_v2", "builtin_bundle"),
        ("sync_scan_codes_v2", "super_admin_upload"),
        ("sync_scan_codes_v2", ""),
    ),
)
def test_no_current_plugin_has_host_owned_fields(plugin_id: str, trust_source: str) -> None:
    assert code_owned_config_fields(plugin_id=plugin_id, trust_source=trust_source) == ()


def test_without_code_owned_config_returns_a_detached_copy() -> None:
    config = {"recheck_items": [{"id": "x"}], "page_size": 50, "nested": {"keep": True}}

    normalized = without_code_owned_config(
        plugin_id="sync_customer_service_problems_v2",
        trust_source="super_admin_upload",
        config=config,
    )

    assert normalized == config
    normalized["nested"]["keep"] = False
    assert config["nested"] == {"keep": True}
