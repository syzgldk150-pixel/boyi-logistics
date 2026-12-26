"""Shared implementation of the warehouse MCP reads for Console and the V2 bridge."""
from __future__ import annotations

from contextlib import closing
from functools import partial

from agent.automation_plugins.errors import PluginExecutionError
from agent.automation_plugins.warehouse_connectors_v2 import ACTIONS, ROLE
from agent.connector_namespaces import WAREHOUSE_TOOL
from shared.warehouse_contract import reference
from shared.warehouse_store import observation_page, sync_status
from shared.warehouse_tools import OPERATIONS
from tools.phase7_mysql_store import _connect, list_scan_times_for_tracking


def warehouse_status():
    with closing(_connect(autocommit=False)) as connection:
        return sync_status(connection)


def _events(params):
    with closing(_connect(autocommit=False)) as connection:
        return observation_page(connection, **params)


def _scan_times(params):
    if set(params) != {"code"} or not isinstance(params["code"], str):
        raise ValueError("只接受单号参数。")
    return list_scan_times_for_tracking(params["code"])


READS = {"warehouse-scan-times": _scan_times, "warehouse-events": _events}


def _invoke(name, context, params):
    if (not context.automation_id or
            (context.tool_name, context.operation, context.action, context.role) != (WAREHOUSE_TOOL, *ACTIONS[name], ROLE)):
        raise PluginExecutionError("Warehouse read context mismatch", code="BROKER_CONTEXT_INVALID")
    result = READS[OPERATIONS[name]](dict(params))
    return {**result, "evidence_ref": reference("warehouse", context.automation_id, name, result)}


def warehouse_handlers():
    return {key: partial(_invoke, name) for name, key in ACTIONS.items()}
