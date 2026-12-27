"""Parse a labelled order or a compact recipient and goods card. Never infer missing values."""
from __future__ import annotations

from jsonschema import Draft202012Validator

from agent.boyi_mcp import ToolProblem, transport
from scripts import boyi_mcp_forms as forms
from agent.waybill_order.text import read_fields

NAME = "parse_customer_order"
TOOL = {
    "name": NAME,
    "description": "本机整理一票客户文字或 OCR 文本。未选平台时只核对通用资料。支持逐字段填写，或按收件人姓名、手机、地址一行，"
                   "货名、件数、重量、体积一行，两行分别以收件人和货名开头。字段间用换行、逗号或空格，"
                   "例如收件人、手机、地址、货名、件数、重量（公斤）、体积（方）。金额、重复字段、"
                   "无法识别的行和缺项交人工。只向受信任本地客户端在 _meta.boyiDraft 返回齐全资料。"
                   "不发消息、不自动选平台、不写原站。",
    "inputSchema": {"type": "object", "required": ["message"], "additionalProperties": False,
                    "properties": {"platform": forms._PLATFORM,
                                   "message": {"type": "string", "minLength": 1, "maxLength": 4000}}},
}
_SCHEMA = Draft202012Validator(TOOL["inputSchema"])


def parse(args):
    if not _SCHEMA.is_valid(args):
        raise ToolProblem("每次请提供一票文本，可指定拟录单平台，不要附加其他参数。")
    draft, missing, conflicts, problems = read_fields(args["message"])
    platform = args.get("platform")
    if not problems:
        if platform is None:
            transport._entry(draft)
        else:
            transport.execute("prepare_waybill_draft", {"platform": platform, "waybill": draft})
            forms._values(platform, {k: v for k, v in draft.items() if k in forms._FIELDS})
    summary = {"platform": platform, "status": "needs_review" if problems else "prepared",
               "recognized": sorted(draft), "missing": missing, "check_fields": sorted(conflicts),
               "reasons": sorted(problems), "issued_by_agent": False, "price_accepted": False,
               "submitted": False, "executed": False}
    return {**summary, "_customer_draft": None if problems else draft}
