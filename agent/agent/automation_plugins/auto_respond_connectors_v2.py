"""Host Connector for the work-order auto-respond plugins: read pending, receive, respond, notify."""
from agent.automation_plugins.auto_respond_handlers import (
    MAX_ITEMS_PER_ACCOUNT, MAX_NOTICE, MAX_REPLY, NOTIFY_ACTION, PENDING_ACTION, RECEIVE_ACTION, RESPOND_ACTION,
    ROLE, TOOL, WECHAT_ACTION,
)
from agent.automation_plugins.connector_registry import ConnectorBindingKind as Kind, ConnectorDescriptor, ConnectorOperation
from agent.automation_plugins.connector_schemas import BOOL, COUNT, TEXT, array_schema as arr, object_schema as obj
from agent.automation_plugins.host_capability_registry import CapabilityEffect as Effect
from agent.automation_plugins.reviewed_connectors import reviewed_connector_handler

SERVICE = "connector.boyi.auto_respond@1"
SLOT = {"type": "integer", "minimum": 0, "maximum": 31}
STATE = {"type": "string", "maxLength": 16}


def build_auto_respond_connectors(reviewed):
    system = {"type": "string", "maxLength": 16}
    short = {"type": "string", "maxLength": 128}
    account = obj({"slot": SLOT, "system": system, "ok": BOOL, "error": TEXT, "count": COUNT})
    item = obj({"slot": SLOT, "external_id": TEXT, "title": TEXT, "content": TEXT, "source_label": TEXT,
                "waybill_no": TEXT, "bill_code": TEXT, "work_type": TEXT, "work_name": TEXT})
    notice = obj({"text": {"type": "string", "minLength": 1, "maxLength": MAX_NOTICE}})
    specs = (
        ("pending", PENDING_ACTION, Effect.READ, obj({}),
         obj({"accounts": arr(account, maximum=32), "items": arr(item, maximum=32 * MAX_ITEMS_PER_ACCOUNT)})),
        ("receive", RECEIVE_ACTION, Effect.EXTERNAL_WRITE, obj({"slot": SLOT}),
         obj({"state": STATE, "received": COUNT, "message": TEXT})),
        ("respond", RESPOND_ACTION, Effect.EXTERNAL_WRITE,
         obj({"slot": SLOT, "external_id": {"type": "string", "minLength": 1, "maxLength": 128},
              "bill_code": short, "work_type": short, "work_name": short,
              "text": {"type": "string", "minLength": 1, "maxLength": MAX_REPLY}}),
         obj({"state": STATE, "message": TEXT})),
        ("notify", NOTIFY_ACTION, Effect.EXTERNAL_WRITE, notice, obj({"sent": BOOL})),
        ("notify_wechat", WECHAT_ACTION, Effect.EXTERNAL_WRITE, notice, obj({"sent": BOOL})),
    )
    operations = tuple(ConnectorOperation(name=name, effect=effect, input_schema=inputs, output_schema=outputs,
        handler=reviewed_connector_handler(reviewed, tool=TOOL, operation=operation, action=action, role=ROLE,
                                           account_collection_role=ROLE),
        max_input_bytes=64 * 1024, max_output_bytes=4 * 1024 * 1024)
        for name, (operation, action), effect, inputs, outputs in specs)
    return (ConnectorDescriptor(service=SERVICE, title="工单自动响应", binding_kind=Kind.HOST_INTERNAL,
        account_role=None, allowed_systems=(), operations=operations),)
