"""Compatibility checks for V2 operations not normally needed on a fresh business run.

These are direct Host contract tests with synthetic ports. They deliberately do
not change an installed package or force a dormant business action to run.
"""
from __future__ import annotations

import asyncio
from unittest.mock import Mock

import pytest

from agent.automation_plugins.connector_registry import (
    ConnectorBindingRef, ConnectorInvocationError, ConnectorRegistry, ConnectorResourceBindingRef,
)
from agent.automation_plugins.core_adapter import CoreBrokerInvocationContext
from agent.automation_plugins.daily_send_connectors_v2 import build_daily_send_connectors
from agent.automation_plugins.daily_send_handlers import build_daily_send_handler_map
from agent.automation_plugins.daily_sign_connectors_v2 import build_daily_sign_connectors
from plugin_core_adapters.daily_sign_ports import build_daily_sign_port_handlers
from shared.mcp_execution import active_tools
from tests.test_daily_send_core_handlers import _ports


@pytest.mark.parametrize(("role", "system", "action"), [
    ("daily_sign_r13", "r13", "source_scope"),
    ("daily_sign_tms", "ronghui", "source_scope"),
    ("daily_sign_tms", "ronghui", "describe"),
])
def test_existing_account_metadata_tools_use_only_the_bound_role(role, system, action):
    service = f"connector.boyi.{role}@1"
    observed = []

    def describe(account_id):
        observed.append((account_id, active_tools()))
        return {"account_id": account_id, "system": system}

    ports = build_daily_sign_port_handlers(
        account_manager=Mock(require_active_binding_descriptor=describe), store=Mock(), tms=Mock(), feishu=Mock(),
    )
    registry = ConnectorRegistry(build_daily_sign_connectors(ports))

    def resolve(requirement):
        assert (requirement.service, requirement.account_role) == (service, role)
        return binding

    context = CoreBrokerInvocationContext(
        automation_id="local-sign", plugin_version="2.0.0", tool_name="service.sync_daily_should_sign_v2",
        operation="service.invoke", action=action, role="__system__", connector_binding_resolver=resolve,
    )
    binding = ConnectorBindingRef(service, role, "isolated-source", system, context)
    values = {"prefix": "account"} if action == "source_scope" else {}
    reply = asyncio.run(registry.invoke(
        resolved=registry.require_operation(service, action), binding=binding, arguments={"values": values},
    ))
    assert observed == [("isolated-source", (f"connector.boyi.{role}.v1.{action}",))]
    if action == "describe":
        assert reply == {"value": {"system": system}}
    else:
        assert reply["value"].startswith("account:") and "isolated-source" not in reply["value"]


def test_existing_bitable_cleanup_contract_accepts_only_a_fresh_bound_reference():
    service, role = "connector.boyi.send_order_bitable@1", "send_order_bitable"
    observed = []

    def remove(resource, rows):
        observed.append((resource, rows, active_tools()))
        return {"ok": True, "verified": True, "deleted": len(rows)}

    def resolve(requirement):
        assert (requirement.service, requirement.resource_role) == (service, role)
        return binding

    handlers = build_daily_send_handler_map(_ports(bitable_delete=remove), cursor_secret=bytes(range(32)))
    handlers[("network.request", "nas.send_data.ronghui.replace_site")] = Mock(side_effect=AssertionError)
    registry = ConnectorRegistry(build_daily_send_connectors(handlers))
    context = CoreBrokerInvocationContext(
        automation_id="local-send", plugin_version="1.0.0", tool_name="service.sync_daily_send_orders_v2",
        operation="service.invoke", action="list_records", role="__system__", connector_binding_resolver=resolve,
    )
    binding = ConnectorResourceBindingRef(service, role, "local-table", "feishu_bitable", context)

    def invoke(action, values):
        return asyncio.run(registry.invoke(
            resolved=registry.require_operation(service, action), binding=binding, arguments=values,
        ))

    listed = invoke("list_records", {"offset": 0, "page_size": 200, "fields": ["运单编号", "发件日期"]})
    reference = listed["items"][0]["record_ref"]
    assert "external-record-1" not in reference
    with pytest.raises(ConnectorInvocationError):
        invoke("delete_records", {"record_refs": ["external-record-1"]})
    assert not observed
    result = invoke("delete_records", {"record_refs": [reference]})
    assert observed == [("local-table", ("external-record-1",), ("connector.boyi.send_order_bitable.v1.delete_records",))]
    assert result == {"committed": True, "deleted": 1}
