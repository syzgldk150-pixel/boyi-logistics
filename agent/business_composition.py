"""Composition of ordinary Console reads; no scheduler or historical Run."""

from __future__ import annotations

from agent.tms_runtime.direct_business import DirectBusinessService
from agent.tms_runtime.direct_execution import call_blocking
from agent.tms_runtime.receipts_query import fetch_receipt_image_async, query_receipts_async
from agent.tms_runtime.waybill_photos import query_waybill_photos_async
from agent.tms_runtime.platform_reports import platform_reports_async
from agent.tms_runtime.platform_waybill_print import build_print_log_handler, platform_label_async
from agent.tms_runtime.platform_prepay_bills import (
    delivery_bill_balance_types_async, delivery_bill_settlements_async, platform_prepay_bills_async)
from agent.send_waybills_business import build_direct_waybill_query_service
from agent.shipping_register import build_shipping_register
from agent.waybill_order.paper import read_paper
from plugin_core_adapters.warehouse import READS
from shared.warehouse_tools import INPUTS, OUTPUTS
from plugin_core_adapters.waybill_query import prepare_shipping_sources, prepare_waybill_sources, waybill_connection
from plugin_core_adapters.xinxiang_query import build_xinxiang_read


def build_business_service(*, catalog, plugin_catalog, invocations):
    service = DirectBusinessService(registry=catalog, invocation_service=invocations)
    service.register_read("receipts-query", lambda params, timeout_sec: query_receipts_async(params, timeout_sec, read_lifecycle=invocations))
    service.register_read("receipt-attachment-image", lambda params, timeout_sec: fetch_receipt_image_async(
        params, timeout_sec, read_lifecycle=invocations))
    service.register_read("waybill-photos", lambda params, timeout_sec: query_waybill_photos_async(
        params, timeout_sec, read_lifecycle=invocations))
    # 寄件查询的“打印”：融辉/韵达原站面单（只读），打印后回写原站打印记录（写）。
    service.register_read("platform-waybill-print", platform_label_async)
    service.register_call("platform-waybill-print-log", build_print_log_handler(invocations))
    # 财务“融辉对账单/韵达对账单”：平台预付款账单原样即时读取（只读，不入库）。
    service.register_read("platform-prepay-bills", platform_prepay_bills_async)
    service.register_read("platform-original-reports", platform_reports_async)
    service.register_read("xinxiang-reconciliation", build_xinxiang_read(invocations))
    # 财务“派件账单”：大祥S站融辉结算明细按结算日期读全（只读，不入库）。
    service.register_read("delivery-bill-settlements", delivery_bill_settlements_async)
    # 派送费规则选增值费对应的融辉结算类型：原站完整列表＋近三个月各类型合计（只读，2026-12-06）。
    service.register_read("delivery-bill-balance-types", delivery_bill_balance_types_async)
    service.register_read("finance-paper-read", read_paper)
    service.register_read("finance-shipping-day", build_shipping_register(
        lambda source, account: prepare_shipping_sources(source, account, catalog=plugin_catalog), invocations))
    service.register_read("send-waybills-query", build_direct_waybill_query_service(
        connection_factory=waybill_connection,
        # Ronghui accounts come from plugin instances, not the tool registry.
        prepare_sources=lambda providers: prepare_waybill_sources(providers, catalog=plugin_catalog),
        read_lifecycle=invocations))

    for operation, reader in READS.items():
        async def warehouse_read(params, timeout_sec, *, read=reader):
            try:
                return await call_blocking(read, params, timeout_sec=timeout_sec)
            except ValueError as exc:
                return {"ok": False, "error_code": "INVALID_BUSINESS_INPUT", "error": str(exc)}

        service.register_read(operation, warehouse_read, schema=INPUTS[operation], output_schema=OUTPUTS[operation])
    return service
