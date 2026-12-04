"""Customer auto-reply Connector over the Host's bound account pool.

2026-12-04: problems are read live from the original platform; the plugin only gets an opaque signed
problem handle (business account ids never cross the Connector boundary). The collector's
``connector.boyi.customer_sources@1`` (list_page/detail) was removed with the collector.
"""
from agent.connector_namespaces import CUSTOMER_AUTO_REPLY_TOOL
from agent.automation_plugins.connector_registry import ConnectorBindingKind as Kind, ConnectorDescriptor, ConnectorOperation
from agent.automation_plugins.connector_schemas import BOOL, TEXT, array_schema as arr, object_schema as obj
from agent.automation_plugins.host_capability_registry import CapabilityEffect as Effect
from agent.automation_plugins.reviewed_connectors import reviewed_connector_handler


def build_customer_connectors(reviewed):
    handle = {'type':'string','minLength':1,'maxLength':2048}
    candidate = obj({'problem':handle,'platform':TEXT,'waybill_no':TEXT},['problem','platform','waybill_no'])
    reasked = obj({'platform':TEXT,'waybill_no':TEXT},['platform','waybill_no'])
    failure = obj({'message':TEXT},['message'])
    auto_specs = (
        ('candidates','projection.invoke','customer_auto_reply.candidates',Effect.READ,
         obj({'max_items':{'type':'integer','minimum':1,'maximum':50}}),
         obj({'items':arr(candidate),'reasked':arr(reasked),'failures':arr(failure)},['items','reasked','failures'])),
        ('draft','projection.invoke','customer_auto_reply.draft',Effect.READ,obj({'problem':handle},['problem']),
         obj({'eligible':BOOL,'reason':TEXT,'suggestion_id':TEXT,'scenario_id':TEXT,'confidence':TEXT},
             ['eligible','reason','suggestion_id'])),
        ('reply','browser.invoke','customer_auto_reply.reply',Effect.EXTERNAL_WRITE,
         obj({'suggestion_id':{'type':'string','pattern':'^[0-9a-f-]{36}$'}},['suggestion_id']),
         obj({'sent':BOOL,'confirmed':BOOL,'skipped':TEXT,'message':TEXT,'platform':TEXT,'waybill_no':TEXT,'reply_text':TEXT},
             ['sent','confirmed','skipped'])),
        ('notify','network.request','customer_auto_reply.notify',Effect.EXTERNAL_WRITE,
         obj({'text':{'type':'string','minLength':1,'maxLength':1000}},['text']),obj({'sent':BOOL},['sent'])),
    )
    auto_operations = tuple(ConnectorOperation(name=name,effect=effect,input_schema=inputs,output_schema=outputs,
        handler=reviewed_connector_handler(reviewed,tool=CUSTOMER_AUTO_REPLY_TOOL,operation=operation,action=action,
            role='customer_service_source',account_collection_role='customer_service_source'),
        max_input_bytes=64*1024,max_output_bytes=1024*1024)
        for name,operation,action,effect,inputs,outputs in auto_specs)
    return (ConnectorDescriptor(service='connector.boyi.customer_auto_reply@1',title='客服自动回复',binding_kind=Kind.HOST_INTERNAL,
        account_role=None,allowed_systems=(),operations=auto_operations),)
