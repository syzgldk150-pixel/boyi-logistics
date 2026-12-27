"""Wire the trusted human order tool without registering it on the autonomous MCP server."""
from agent.waybill_order.access import Access, OrderTools
from agent.waybill_order.carrier import verified_carriers
from agent.waybill_order.ocr import OrderOCR
from agent.waybill_order.quotes import QuotePlugin
from agent.waybill_order.store import Orders
from agent.waybill_order.workflow import Workflow
from feishu.order_channel import OrderChannel, bind
from feishu.order_transport import Cards
from feishu.screenshot_quote import _download_feishu_image_sync


def bind_orders(stack, business, policy, feishu_binding, screenshots):
    identities = policy.identity_access
    access = Access(identities, feishu_binding.resolve_actor)
    store = Orders(identities.cursor)
    workflow = Workflow(store, QuotePlugin(policy), verified_carriers(), access.authorize, OrderOCR(),
                        download=_download_feishu_image_sync)
    tools = OrderTools(access, workflow)
    channel = OrderChannel(tools, Cards(store), screenshots, _download_feishu_image_sync)
    tools.notify = channel.notify
    tools.register(business)
    bind(channel)
    stack.callback(bind, None)
