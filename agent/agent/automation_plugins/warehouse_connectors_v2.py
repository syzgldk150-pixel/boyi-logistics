"""Static Host-internal warehouse reads. No account secrets or file access."""
from agent.automation_plugins.connector_registry import (
    ConnectorBindingKind, ConnectorDescriptor, ConnectorOperation,
)
from agent.automation_plugins.host_capability_registry import CapabilityEffect
from agent.automation_plugins.reviewed_connectors import reviewed_connector_handler
from agent.connector_namespaces import WAREHOUSE_TOOL
from shared.warehouse_tools import INPUTS, OPERATIONS, OUTPUTS, WAREHOUSE_SERVICE

ROLE = "host_internal"
ACTIONS = {name: ("projection.invoke", f"warehouse.{name}") for name in OPERATIONS}


def build_warehouse_connectors(reviewed):
    return (ConnectorDescriptor(
        service=WAREHOUSE_SERVICE, title="仓库扫码和搬运证据", binding_kind=ConnectorBindingKind.HOST_INTERNAL,
        account_role=None, allowed_systems=(),
        operations=tuple(ConnectorOperation(
            name=name, effect=CapabilityEffect.READ, input_schema=INPUTS[operation], output_schema=OUTPUTS[operation],
            handler=reviewed_connector_handler(
                reviewed, tool=WAREHOUSE_TOOL, operation=ACTIONS[name][0], action=ACTIONS[name][1], role=ROLE,
            ),
            max_input_bytes=32 * 1024, max_output_bytes=3 * 1024 * 1024,
        ) for name, operation in OPERATIONS.items()),
    ),)
