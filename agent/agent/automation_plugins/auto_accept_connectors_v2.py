"""Host Connector for the auto-accept plugins: read pending, accept one, send the Feishu notice."""
from agent.automation_plugins.auto_accept_handlers import (
    ACCEPT_ACTION, MAX_ITEMS_PER_ACCOUNT, MAX_NOTICE, NOTIFY_ACTION, PENDING_ACTION, ROLE, TOOL,
)
from agent.automation_plugins.connector_registry import ConnectorBindingKind as Kind, ConnectorDescriptor, ConnectorOperation
from agent.automation_plugins.connector_schemas import BOOL, COUNT, TEXT, array_schema as arr, object_schema as obj
from agent.automation_plugins.host_capability_registry import CapabilityEffect as Effect
from agent.automation_plugins.reviewed_connectors import reviewed_connector_handler

SERVICE = "connector.boyi.auto_accept@1"
SLOT = {"type": "integer", "minimum": 0, "maximum": 31}


def build_auto_accept_connectors(reviewed):
    system = {"type": "string", "maxLength": 16}
    account = obj({"slot": SLOT, "system": system, "ok": BOOL, "error": TEXT, "count": COUNT})
    item = obj({"slot": SLOT, "external_id": TEXT, "title": TEXT, "content": TEXT, "source_label": TEXT,
                "blocked": TEXT, "confirm": TEXT})
    specs = (
        ("pending", PENDING_ACTION, Effect.READ, obj({}),
         obj({"accounts": arr(account, maximum=32), "items": arr(item, maximum=32 * MAX_ITEMS_PER_ACCOUNT)})),
        ("accept", ACCEPT_ACTION, Effect.EXTERNAL_WRITE,
         obj({"slot": SLOT, "external_id": {"type": "string", "minLength": 1, "maxLength": 128}}),
         obj({"state": {"type": "string", "maxLength": 16}, "message": TEXT})),
        ("notify", NOTIFY_ACTION, Effect.EXTERNAL_WRITE,
         obj({"text": {"type": "string", "minLength": 1, "maxLength": MAX_NOTICE}}), obj({"sent": BOOL})),
    )
    operations = tuple(ConnectorOperation(name=name, effect=effect, input_schema=inputs, output_schema=outputs,
        handler=reviewed_connector_handler(reviewed, tool=TOOL, operation=operation, action=action, role=ROLE,
                                           account_collection_role=ROLE),
        max_input_bytes=64 * 1024, max_output_bytes=4 * 1024 * 1024)
        for name, (operation, action), effect, inputs, outputs in specs)
    return (ConnectorDescriptor(service=SERVICE, title="自动接单", binding_kind=Kind.HOST_INTERNAL,
        account_role=None, allowed_systems=(), operations=operations),)
