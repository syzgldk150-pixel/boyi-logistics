"""Short-lived, closed field transfers for the Chrome DevTools MCP client."""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

from jsonschema import Draft202012Validator

from agent.boyi_mcp import ToolProblem, transport

_TEMPLATE = Path(__file__).with_name("boyi_mcp_forms.js")
_LIMIT = 300
_FIELDS = (
    "sender_name", "sender_phone", "receiver_name", "receiver_phone", "receiver_address",
    "goods_name_lines", "quantity_lines", "weight_kg", "volume_m3",
)
_DRAFT = next(item["inputSchema"] for item in transport.TOOLS if item["name"] == "prepare_waybill_draft")
_PLATFORM = _DRAFT["properties"]["platform"]
_PROPERTIES = _DRAFT["properties"]["waybill"]["properties"]
_CONTACTS = ("receiver_name", "receiver_phone")
_FORM = {"type": "object", "properties": {k: _PROPERTIES[k] for k in _FIELDS},
         "additionalProperties": False, "required": list(_CONTACTS)}
TOOLS = [
    {
        "name": "prepare_waybill_lookup",
        "description": "生成单票定位操作。仅限已打开的原站查询页面。inspect 只读核实结构，locate 按明确主单号一次查询。"
                       "修改 amend，面单 print，签收 sign，回单 receipt，派件回单 incoming_receipt。"
                       "百世改单只填查询框。禁止激活编辑、保存、安全查看、签收或打印。"
                       "客户端须将 _meta.boyiForm.function 原样交给 chrome-devtools evaluate_script。",
        "inputSchema": {
            "type": "object", "additionalProperties": False, "required": ["platform", "mode", "purpose"],
            "properties": {"platform": _PLATFORM, "mode": {"type": "string", "enum": ["inspect", "locate"]},
                           "purpose": {"type": "string", "enum": ["amend", "print", "sign", "receipt", "incoming_receipt"]},
                           "waybill_no": {"type": "string", "pattern": "^[a-zA-Z0-9]{4,40}$"}},
        },
    },
    {
        "name": "prepare_form_transfer",
        "description": "制作仅供 chrome-devtools evaluate_script 的 5 分钟内存预填参数。inspect 只检查原页。"
                       "fill 在已打开的指定原站录入表单填空，revise 要求 before 与原草稿逐项一致。"
                       "仅单行货物，至少含收件人和手机号。不能修改已出单记录。"
                       "不领号、不提交。融辉请勿打开新录入页、重置或刷新，可能自动领号。客户端须支持转交 _meta 中的 function，不记录、不展示原文。",
        "inputSchema": {
            "type": "object", "additionalProperties": False, "required": ["platform", "mode"],
            "properties": {"platform": _PLATFORM, "mode": {"type": "string", "enum": ["inspect", "fill", "revise"]},
                           "waybill": _FORM, "before": _FORM},
        },
    },
]
_SCHEMAS = {item["name"]: Draft202012Validator(item["inputSchema"]) for item in TOOLS}


def _values(platform, raw):
    transport.execute("prepare_waybill_draft", {"platform": platform, "waybill": raw})
    fields = {key: value.strip() for key, value in raw.items()}
    if any(re.search(r"[\x00-\x1f\x7f<>]", value) for value in fields.values()):
        raise ToolProblem("仅支持单行纯文本资料，请核对换行、控制字符及标记。")
    for key in ("receiver_phone", "sender_phone"):
        if key in fields and not re.fullmatch("1[3-9][0-9]{9}", fields[key]):
            raise ToolProblem("当前仅对已核实的大陆手机字段预填，不猜测分机或座机。")
    if "quantity_lines" in fields and not re.fullmatch(r"[1-9][0-9]{0,5}", fields["quantity_lines"]):
        raise ToolProblem("请提供一行有效件数。")
    return fields


_PAGES = {
    "best": {"amend": "运单修改", "print": "运单补打", "sign": "签收查询", "receipt": "回单管理"},
    "ronghui": {"amend": "运单基础资料修改", "print": "主面单打印", "receipt": "回单查询"},
    "yunda": {"amend": "寄件运单管理", "receipt": "寄件回单管理", "incoming_receipt": "派件回单管理"},
}


def _lookup(params):
    platform, purpose, mode = params["platform"], params["purpose"], params["mode"]
    if purpose not in _PAGES[platform] or ("waybill_no" in params) != (mode == "locate"):
        raise ToolProblem("未接入该页面，或检查与单票定位参数不符。")
    number = transport._main_bill(platform, params["waybill_no"]) if mode == "locate" else None
    payload = dict(platform=platform, mode=mode, purpose=purpose, number=number, expires=int(time.time() + _LIMIT) * 1000)
    code = _TEMPLATE.with_name("boyi_mcp_lookup.js").read_text(encoding="utf-8").replace(
        "/*@TRANSFER@*/null", json.dumps(payload, ensure_ascii=True))
    return {
        "status": "prepared", "executed": False, "page": _PAGES[platform][purpose],
        "platform": platform, "purpose": purpose, "mode": mode, "expires_ms": payload["expires"],
        "next_step": "在对应已打开的原站页面调用 chrome-devtools evaluate_script，function 取 _meta.boyiForm.function。"
                     "不得改写或记录。只认 row_matched 为原页当前结果匹配，其他结果不得推断无数据，勿自动重试。",
        "_form_transfer": {"function": code},
    }


def execute(name, params):
    if name not in _SCHEMAS or not _SCHEMAS[name].is_valid(params):
        raise ToolProblem("原页工具不接受其他字段、路径或执行指令。")
    platform = params["platform"]
    try:
        if name == "prepare_waybill_lookup":
            return _lookup(params)
        mode = params["mode"]
        if ("waybill" in params) != (mode != "inspect") or ("before" in params) != (mode == "revise"):
            raise ToolProblem("检查模式不带草稿。预填需原始资料，修订还须提供相同字段的原值。")
        after = _values(platform, params["waybill"]) if mode != "inspect" else {}
        before = _values(platform, params["before"]) if mode == "revise" else {}
        if mode == "revise" and (before.keys() != after.keys() or before == after):
            raise ToolProblem("请核对前后字段及具体变化。")
        if mode == "revise" and any(before[k] != after[k] for k in _CONTACTS):
            raise ToolProblem("修订须保留相同收件人及手机作为定位依据，变更收件身份交人工。")
        payload = {"platform": platform, "mode": mode, "before": before, "after": after,
                   "expires": int(time.time() + _LIMIT) * 1000}
        code = _TEMPLATE.read_text(encoding="utf-8").replace("/*@TRANSFER@*/null", json.dumps(payload, ensure_ascii=True))
    except OSError:
        raise ToolProblem("本机预填模板不可用。") from None
    return {
        "status": "prepared", "executed": False, "platform": platform, "mode": mode,
        "expires_ms": payload["expires"], "fields": list(after),
        "next_step": "用 chrome-devtools 在指定已登录原页执行 evaluate_script(pageId, function)，"
                     "function 取本次结果 _meta.boyiForm.function，禁止打印、存档、改写或回显。缺少元数据就停止。"
                     "韵达需要独立录入页，融辉只用现有录入页签，百世选运单录入子页。"
                     "仅本人核价和提交，结果不明不要重试。",
        "_form_transfer": {"function": code},
    }
