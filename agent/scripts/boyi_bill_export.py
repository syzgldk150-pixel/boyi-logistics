"""Workstation-only export of one confirmed billing account. No server-side export jobs."""
from __future__ import annotations

from contextlib import ExitStack
from copy import deepcopy

from agent.boyi_mcp import bill_reconciliation
from scripts import boyi_report_export as files

NAME = "export_prepayment_bills"


def input_schema(source):
    result = deepcopy(source)
    for field in ("page", "action"):
        del result["properties"][field]
    result["required"] = ["platform", "account_id"]
    return result


async def export(args, query):
    async def read(params):
        result = await query(params)
        if result.isError or not isinstance(result.structuredContent, dict):
            raise files.ExportError("无法核实预付款原站查询，未生成文件。")
        return {k: v for k, v in result.structuredContent.items() if k != "request_id"}

    with ExitStack() as stack:
        stream = target = None

        def write(page):
            nonlocal stream, target
            if stream is None:
                stream, target = stack.enter_context(files.private_csv(bills=True))
                stream.write(files._encode(page, header=True))
            stream.write(files._encode(page))

        try:
            data = await bill_reconciliation.reconcile(args, read, write)
        except bill_reconciliation.BillCheckError as exc:
            raise files.ExportError(str(exc)) from None
        if data["status"] == "no_data":
            return data
        if target is None or data["status"] != "verified":
            raise files.ExportError("明细核对未完成，未生成文件。")
    data.update(status="exported", exported=data.pop("verified_rows"), path=str(target))
    if data["platform"] == "yunda":
        data["notice"] = "明细收支按逐笔统计，汇总按费用项目抵扣后统计。已核对分类净额。一级与分部不能相加。"
    return data
