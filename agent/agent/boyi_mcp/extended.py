"""Private-only tools with separate business, station and channel permission checks."""
from __future__ import annotations

from agent.boyi_mcp import (
    ToolProblem, after_sales, best_order, delivery_desk, delivery_flow, dispatch_scan, fulfillment, order_draft, order_watch, plugin_gate,
    prepayment, quote_live, quote_read, receipt_review, reports, service_ack, service_desk, service_pickup, site_lookup, workflow,
)

STATION = fulfillment.READ | fulfillment.WRITE | {delivery_flow.NAME}
PLUGIN_ROUTES = {quote_live.NAME: plugin_gate.QUOTING, **dispatch_scan.TOOL_ROUTES,
                 **dict.fromkeys(order_watch.NAMES | delivery_desk.NAMES | service_desk.NAMES, plugin_gate.PLANNING)}
MULTI = frozenset({quote_live.NAME}) | order_draft.NAMES
NAMES = STATION | {prepayment.NAME} | reports.NAMES | order_draft.NAMES | frozenset(PLUGIN_ROUTES) | after_sales.NAMES | {workflow.NAME, quote_read.NAME, receipt_review.NAME, best_order.NAME, site_lookup.NAME}
WRITES = {order_draft.CREATE} | fulfillment.WRITE | after_sales.WRITES | order_watch.WRITES | {delivery_flow.NAME, dispatch_scan.WRITE, delivery_desk.PROCESS,
                                                                        service_ack.ACK, service_pickup.ACCEPT}
DEPENDENCIES = {
    reports.QUERY: {reports.LIST},
    order_draft.CREATE: {order_draft.STATUS},
    **order_watch.DEPENDENCIES,
    **delivery_desk.DEPENDENCIES,
    **service_desk.DEPENDENCIES,
    best_order.NAME: {"query_tracking"},
    dispatch_scan.WRITE: {dispatch_scan.PREVIEW, dispatch_scan.STATUS},
    **{write: {read} for write, read in fulfillment.WRITE_STATUS.items()},
    workflow.NAME: {workflow.TRACK}, after_sales.DETAIL: {after_sales.PROBLEMS},
    delivery_flow.NAME: delivery_flow.REQUIRES, receipt_review.NAME: receipt_review.REQUIRES,
}


def validate_grant(chosen, platforms, projects=()):
    if chosen & order_draft.NAMES and (chosen != order_draft.NAMES or projects):
        raise ValueError("draft tools require a dedicated client")
    if ({p.plugin for p in projects} != {route.plugin for name, route in PLUGIN_ROUTES.items() if name in chosen}
            or (chosen & MULTI and not quote_live.PLATFORMS <= platforms)
            or (chosen & (order_watch.NAMES | service_desk.NAMES) and not platforms.intersection({"ronghui", "yunda"}))
            or (chosen & (dispatch_scan.NAMES | delivery_desk.NAMES | {order_watch.PRINT}) and "ronghui" not in platforms)):
        raise ValueError("invalid plugin scope")
    if (chosen & {service_ack.ACK, service_ack.STATUS} and "ronghui" not in platforms
            or best_order.NAME in chosen and "best" not in platforms
            or chosen & STATION and "ronghui" not in platforms
            or chosen & (after_sales.NAMES | {receipt_review.NAME, site_lookup.NAME}) and not platforms.intersection({"yunda", "ronghui"})
            or any(name in chosen and not dependency <= chosen for name, dependency in DEPENDENCIES.items())):
        raise ValueError("invalid scope")


def allowed(name, access, station, live):
    if not (station and live.refresh_access and access):
        return False
    if name in order_draft.NAMES:
        return bool(station.draft_inbox and station.draft_inbox.allowed(access))
    if name == prepayment.NAME:
        return bool(live.reports) and prepayment.allowed(access)
    if name in reports.NAMES:
        return bool(live.reports) and reports.allowed(access)
    if name == best_order.NAME:
        return bool(live.business) and best_order.allowed(access)
    if name in PLUGIN_ROUTES:
        bridge = station.plugins
        route = PLUGIN_ROUTES[name]
        return bool(bridge and name in bridge.grant.tools and bridge.binding(route)
                    and plugin_gate.allowed(access, route)
                    and (name not in service_desk.NAMES or (live.case_business and service_desk.allowed(name, access, station)))
                    and (name not in delivery_desk.NAMES or delivery_desk.allowed(name, access, station))
                    and (name not in order_watch.NAMES or order_watch.allowed(name, access, station, live))
                    and (name != quote_live.NAME or quote_live.PLATFORMS <= bridge.grant.platforms))
    if name == quote_read.NAME:
        return bool(getattr(station.invocations, "repository", None)) and quote_read.allowed(access, name)
    if name == receipt_review.NAME:
        return bool(live.business) and receipt_review.allowed(access)
    if not station.connection_factory:
        return False
    if name == delivery_flow.NAME:
        return bool(station.invocations) and station.receipt_archive_store is not None and delivery_flow.allowed(access)
    if name in STATION:
        if name in fulfillment.ARCHIVE_TOOLS and station.receipt_archive_store is None:
            return False
        return (bool(station.invocations) and fulfillment.allowed(access, name)
                and (name not in fulfillment.WRITE or fulfillment.allowed(access, fulfillment.WRITE_STATUS[name])))
    if name == site_lookup.NAME:
        return bool(live.case_business) and site_lookup.allowed(access)
    if name in after_sales.NAMES:
        return bool(live.case_business) and after_sales.allowed(access, name)
    return False


def declarations(tools, station, live):
    if station:
        for spec in (*order_draft.TOOLS, best_order.TOOL, site_lookup.TOOL, prepayment.TOOL, *reports.TOOLS, *fulfillment.TOOLS, *after_sales.TOOLS, *quote_read.TOOLS, *quote_live.TOOLS, *dispatch_scan.TOOLS,
                     *order_watch.TOOLS, *delivery_desk.TOOLS, *service_desk.TOOLS, *delivery_flow.TOOLS, *receipt_review.TOOLS):
            name = spec["name"]
            if name in tools and DEPENDENCIES.get(name, set()) <= tools and allowed(name, station.access, station, live):
                yield spec


async def execute(name, arguments, access, station, live):
    if not allowed(name, access, station, live):
        raise ToolProblem("当前人员或门店不再有该权限，未发起操作。")
    if name in order_draft.NAMES:
        return await station.draft_inbox.execute(name, arguments, access)
    if name == prepayment.NAME:
        return await prepayment.execute(arguments, live)
    if name in reports.NAMES:
        return await reports.execute(name, arguments, live)
    if name == best_order.NAME:
        return await best_order.execute(arguments, live)
    if name == quote_live.NAME:
        return await quote_live.execute(arguments, station.plugins)
    if name in dispatch_scan.NAMES:
        return await dispatch_scan.execute(name, arguments, station.plugins)
    if name in service_desk.NAMES:
        return await service_desk.execute(name, arguments, station, live)
    if name in delivery_desk.NAMES:
        return await delivery_desk.execute(name, arguments, station, live)
    if name in order_watch.NAMES:
        return await order_watch.execute(name, arguments, station, live)
    if name == delivery_flow.NAME:
        return await delivery_flow.execute(arguments, station, live)
    if name == receipt_review.NAME:
        return await receipt_review.execute(name, arguments, access=access, principal=live.principal,
                                            business=live.business, refresh_access=live.refresh_access)
    if name == quote_read.NAME:
        return await quote_read.execute(name, arguments, access=access, principal=live.principal,
                                        invocations=station.invocations)
    common = dict(access=access, connection_factory=station.connection_factory, principal=live.principal)
    if name in STATION:
        return await fulfillment.execute(name, arguments, invocations=station.invocations,
                                         receipt_archive_store=station.receipt_archive_store, **common)
    if name == site_lookup.NAME:
        return await site_lookup.execute(arguments, station, live)
    if name in after_sales.NAMES:
        if "account_id" in arguments and not allowed(reports.QUERY, access, station, live):
            raise ToolProblem("当前人员无权按业务账号读取原站问题件。")
        return await after_sales.execute(name, arguments, business=live.case_business,
                                         refresh_access=live.refresh_access, **common)
    raise ToolProblem("不支持的业务操作。")
