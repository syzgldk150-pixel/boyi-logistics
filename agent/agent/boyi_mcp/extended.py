"""Private-only tools with separate business, station and channel permission checks."""
from __future__ import annotations

from agent.boyi_mcp import ToolProblem, after_sales, delivery_flow, fulfillment, quote_read, receipt_review, workflow

STATION = fulfillment.READ | fulfillment.WRITE | {delivery_flow.NAME}
NAMES = STATION | after_sales.NAMES | {workflow.NAME, quote_read.NAME, receipt_review.NAME}
WRITES = fulfillment.WRITE | after_sales.WRITES | {delivery_flow.NAME}
DEPENDENCIES = {
    **{write: {read} for write, read in fulfillment.WRITE_STATUS.items()},
    workflow.NAME: {workflow.TRACK}, after_sales.DETAIL: {after_sales.PROBLEMS},
    delivery_flow.NAME: delivery_flow.REQUIRES, receipt_review.NAME: receipt_review.REQUIRES,
}


def validate_grant(chosen, platforms):
    if (chosen & STATION and "ronghui" not in platforms
            or chosen & (after_sales.NAMES | {receipt_review.NAME}) and not platforms.intersection({"yunda", "ronghui"})
            or any(name in chosen and not dependency <= chosen for name, dependency in DEPENDENCIES.items())):
        raise ValueError("invalid scope")


def allowed(name, access, station, live):
    if not (station and live.refresh_access and access):
        return False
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
    if name in after_sales.NAMES:
        return bool(live.case_business) and after_sales.allowed(access, name)
    return False


def declarations(tools, station, live):
    if station:
        for spec in (*fulfillment.TOOLS, *after_sales.TOOLS, *quote_read.TOOLS,
                     *delivery_flow.TOOLS, *receipt_review.TOOLS):
            name = spec["name"]
            if name in tools and DEPENDENCIES.get(name, set()) <= tools and allowed(name, station.access, station, live):
                yield spec


async def execute(name, arguments, access, station, live):
    if not allowed(name, access, station, live):
        raise ToolProblem("当前人员或门店不再有该权限，未发起操作。")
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
    if name in after_sales.NAMES:
        return await after_sales.execute(name, arguments, business=live.case_business, **common)
    raise ToolProblem("不支持的业务操作。")
