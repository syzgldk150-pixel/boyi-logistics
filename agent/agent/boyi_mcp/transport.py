"""Pure MCP transport checks. Caller-supplied facts never authorize a platform action."""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal

from agent.boyi_mcp import ToolProblem
from agent.tool_registry import validate_schema_instance
from agent.tracking_number_validation import validate_tracking_number
from shared.driver_dispatch import DriverError, complete, dial_numbers, proof_identity, receipt_code
from shared.redaction import REDACTED, redact_sensitive, redact_text
from shared.tracking_numbers import BEST_CHILD_LENGTH
from shared.waybill_codes import is_child_like_tracking
from shared.waybill_entry_extensions import WAYBILL_ENTRY_DRAFT_MAX_LENGTHS


def _object(properties, required=()):
    return {"type": "object", "properties": properties, "required": list(required), "additionalProperties": False}


def _choice(*values):
    return {"type": "string", "enum": list(values)}


def _text(size, description=""):
    return {"type": "string", "minLength": 1, "maxLength": size, "description": description}


_PLATFORM = _choice("ronghui", "yunda", "best")
_BILL = {**_text(40, "已正式开单的原平台主单号。"), "pattern": "^[a-zA-Z0-9]+$"}
_TARGET = {"platform": _PLATFORM, "waybill_no": _BILL}
_COUNT = {"type": "integer", "minimum": 0}
_FLAG = {"type": "boolean"}
_CODES = {"type": "array", "maxItems": 40, "items": _text(64, "原图识别出的条码，不能推测。")}
_DATE = {**_text(10, "开单日期 YYYY-MM-DD。"), "pattern": "^[0-9]{4}-[0-9]{2}-[0-9]{2}$"}
_LINES = ("goods_name_lines", "package_type_lines", "quantity_lines")
# The same explicit nine-field allowlist governs local and owner-initiated browser fill.
FORM_FIELDS = (
    "sender_name", "sender_phone", "receiver_name", "receiver_phone", "receiver_address",
    "goods_name_lines", "quantity_lines", "weight_kg", "volume_m3",
)
# Opt in individual fields. Future fields in the entry contract are not automatically exposed.
_ENTRY_FIELDS = (
    "sender_name", "sender_phone", "receiver_name", "receiver_phone", "receiver_address",
    "destination_site", *_LINES, "weight_kg", "volume_m3", "delivery_method",
)
_ENTRY = _object({
    **{key: _text(WAYBILL_ENTRY_DRAFT_MAX_LENGTHS[key]) for key in _ENTRY_FIELDS},
    "open_date": _DATE,
    "receipt_required": _FLAG,
})
_ENTRY["description"] = (
    "仅填原始资料中已有的非金额字段，缺失请省略。货名、包装、件数按行对应，件数逐行填正整数。"
    "重量和体积用不带单位的十进制字符串。电话请只填一个完整号码。"
)
# Accept query_receipts rows as returned, including explicit null metadata.
_NULLABLE_TEXT = {"oneOf": [_text(64), {"type": "null"}]}
_RECEIPT_ROW = _object({
    "platform": _PLATFORM, "direction": _choice("send", "receive"), "waybill_no": _NULLABLE_TEXT,
    "receipt_no": _NULLABLE_TEXT, "photo_count": _COUNT, "receipt_status": _NULLABLE_TEXT,
    "audit_status": _NULLABLE_TEXT, "signed_confirmed": _NULLABLE_TEXT,
}, (*_TARGET, "direction"))


def _tool(name, description, properties, required):
    return {"name": name, "description": description, "inputSchema": _object(properties, required)}


TOOLS = [
    _tool(
        "prepare_waybill_draft",
        "整理三平台非金额开单草稿和缺项。仅返回脱敏摘要，不存储、不领号。价格判断和正式开单仅限人工。",
        {"platform": _PLATFORM, "waybill": _ENTRY}, ("platform", "waybill"),
    ),
    _tool(
        "precheck_waybill_update",
        "离线比对运单修改前后同一组字段，提示潜在计费变化。不得填写金额或付款方式，不提交修改。",
        {**_TARGET, "before": _ENTRY, "after": _ENTRY}, (*_TARGET, "before", "after"),
    ),
    _tool(
        "precheck_waybill_print",
        "传入 inspect_print_label 返回的资料与实际打印历史，离线核对首打和补打风险。不读取设备、不打印。",
        {**_TARGET, "open_date": _DATE, "mode": _choice("first", "reprint"),
         "last_print": _choice("not_printed", "printed", "unknown"),
         "matched_count": _COUNT, "voided": _FLAG, "source_account_bound": _FLAG,
         "label_ready": _FLAG, "print_requested": _FLAG},
        (*_TARGET, "mode"),
    ),
    _tool(
        "precheck_delivery_sign",
        "离线核对融辉签收资料，不验原图、不提交。collection_status 仅在到付及代收均明确为零时填 zero。"
        "不确定的资料请省略，禁止推测或以运单号代填照片条码。",
        {**_TARGET, "total": _COUNT, "arrived": _COUNT, "delivered": _FLAG,
         "signed": _FLAG, "hold": _FLAG, "collection_status": _choice("zero", "nonzero", "unknown"),
         "receipt_required": _FLAG, "receipt_no": _text(64), "sign_codes": _CODES, "receipt_codes": _CODES},
        tuple(_TARGET),
    ),
    _tool(
        "precheck_receipt",
        "从调用方提供的完整回单查询结果中按平台、方向、主单号核对唯一回单、回单号与照片数量。"
        "传入 query_receipts 同一次查询的总数 total 与合并后全部 rows。不验照片、不上传、不审核。",
        {**_TARGET, "direction": _choice("send", "receive"), "receipt_no": _text(64, "待核对的回单号。"),
         "rows": {"type": "array", "items": _RECEIPT_ROW, "maxItems": 100}, "total": _COUNT},
        (*_TARGET, "direction", "rows", "total"),
    ),
]
_SCHEMAS = {tool["name"]: tool["inputSchema"] for tool in TOOLS}


def _date(value):
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        raise ToolProblem("开单日期无效，请用 YYYY-MM-DD。") from None


def _main_bill(platform, value):
    checked = validate_tracking_number(value, provider_hint=platform)
    if not checked.ok:
        raise ToolProblem(checked.error)
    number = checked.tracking_number
    if ((platform == "ronghui" and is_child_like_tracking(number))
            or (platform == "best" and len(number) == BEST_CHILD_LENGTH)):
        raise ToolProblem("请提供原平台主单号，不能以子单代替。")
    return number


def _entry(raw):
    # Validate before masking, so distinct confidential values are still counted as changes.
    entry = {}
    for key, value in raw.items():
        if key == "receipt_required":
            entry[key] = value
            continue
        if not value.strip() or value != redact_text(value) or value == REDACTED:
            raise ToolProblem("录单资料含空白、凭据或已遮蔽字段，请核对原始资料。")
        value = value.strip()
        if key == "open_date":
            value = _date(value)
        elif key in ("weight_kg", "volume_m3"):
            if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", value):
                raise ToolProblem("重量和体积应为不带单位的非负十进制数。")
            value = Decimal(value)
        elif key in _LINES:
            lines = [line.strip() for line in value.splitlines()]
            if not all(lines):
                raise ToolProblem("货名、包装和件数不能有空行。")
            if key == "quantity_lines":
                if not all(re.fullmatch(r"[0-9]+", line) and int(line) > 0 for line in lines):
                    raise ToolProblem("每行件数必须为正整数。")
                lines = [int(line) for line in lines]
            value = lines
        elif key.endswith("_phone"):
            numbers = dial_numbers(value)
            if len(numbers) != 1 or not re.fullmatch(r"[+0-9 ()（）-]+", value):
                raise ToolProblem("请核对发货和收货电话，每项只填一个完整号码。")
            value = numbers[0]
        entry[key] = value
    if len({len(entry[k]) for k in _LINES if k in entry}) > 1:
        raise ToolProblem("货名、包装和件数的行数不一致，请逐行核对。")
    return entry


def _draft(data, result):
    entry = _entry(data["waybill"])
    missing = [key for key in _ENTRY["properties"] if key not in entry]
    summary = {key: REDACTED for key in entry}
    for key in ("open_date", "receipt_required", "quantity_lines"):
        if key in entry:
            summary[key] = entry[key]
    for key in ("weight_kg", "volume_m3"):
        if key in entry:
            summary[key] = format(entry[key], "f")
    if missing:
        result["blockers"].append("交接资料有缺项，请核对原始订单和原站要求。")
    result.update(
        draft=summary, missing_fields=missing,
        total_pieces=sum(entry["quantity_lines"]) if "quantity_lines" in entry else None,
        human_only=["系统价格判断", "资金相关操作", "正式开单"],
        handoff_path="/ocr?mode=" + data["platform"],
        next_step="仅生成脱敏摘要。请本人根据原始资料核对原站表单和实时价格，决定是否开单。",
    )


def _update(data, result):
    before, after = _entry(data["before"]), _entry(data["after"])
    if not before or before.keys() != after.keys():
        raise ToolProblem("请提供待改字段对应的原值和新值，不能缺少一侧。")
    changed = sorted(k for k in before if before[k] != after[k])
    if not changed:
        result["blockers"].append("核对后无变化。")
    if set(changed).intersection(_LINES) and not set(_LINES).issubset(after):
        result["blockers"].append("修改货物信息须同时提供货名、包装和件数。")
    # Never infer a price guarantee, even for a pure contact correction.
    costing = sorted(set(changed) - {"sender_phone", "receiver_phone", "sender_name", "receiver_name"})
    result.update(
        changed_fields=changed, potential_price_fields=costing,
        next_step="原站核对最新值和改价影响。涉及金额或不能排除费用变化时仅限人工处理。",
    )
    if costing:
        result["blockers"].append("修改可能影响计费，请人工核定。")


def _print(data, result):
    platform = data["platform"]
    blockers = result["blockers"]
    result["mode"] = data["mode"]
    if "open_date" in data:
        result["open_date"] = _date(data["open_date"])
    if platform == "best":
        blockers.append("百世原站面单暂未接入，不能用博益面单替代原站面单。")
        result["next_step"] = "到百世原站核对实际打印记录。"
        return
    if data.get("print_requested") is not False or data.get("label_ready") is not True:
        blockers.append("缺少可生成面单且未发起打印的查询结果，请先检查面单和门店打印记录。")
    if platform == "yunda" and "open_date" not in data:
        blockers.append("韵达原站面单缺开单日期。")
    if data.get("matched_count") != 1 or data.get("voided") is not False:
        blockers.append("需唯一匹配未作废的寄件运单。")
    if data.get("source_account_bound") is not True:
        blockers.append("未核实运单来源账号绑定。")
    last = data.get("last_print")
    if last not in ("printed", "not_printed"):
        blockers.append("打印结果不明，请先核对门店打印机，禁止重复打印。")
    elif (last == "printed") != (data["mode"] == "reprint"):
        blockers.append("首打或补打与此前打印结果不符。")
    result.update(
        handoff_path="/waybills",
        next_step="到寄件运单查询核对原站面单、打印机与实际份数。",
        print_log_check=("融辉须读回打印次数增加一次。" if platform == "ronghui"
                         else "韵达无可回读次数，日志提交不能证明已出纸。"),
    )


def _sign(data, result):
    blockers = result["blockers"]
    if data["platform"] != "ronghui":
        blockers.append("该平台未接入融辉签收凭证校验规则。")
        result["next_step"] = "按所属平台的签收规则核验交付凭证。"
        return
    if data.get("collection_status") != "zero":
        blockers.append("到付、代收涉及金额或情况不明，必须交人工。")
    if data.get("delivered") is not True:
        blockers.append("缺少真实交付证明。")
    if data.get("signed") is not False or data.get("hold") is not False:
        blockers.append("无法确认未签收且已放货，请办公室核实。")
    if not complete({"arrived": data.get("arrived"), "total": data.get("total")}):
        blockers.append("到货件数与开单件数不完整或未到齐。")
    need = data.get("receipt_required")
    code = receipt_code(data.get("receipt_no"))
    if need is None or (need and not code) or (need is False and ("receipt_no" in data or "receipt_codes" in data)):
        blockers.append("回单要求和原站回单号缺失或冲突。")
    sign_codes = {s.strip().upper() for s in data.get("sign_codes", [])}
    receipt_codes = {s.strip().upper() for s in data.get("receipt_codes", [])}
    try:
        sign_ok, receipt_ok = proof_identity(
            result["waybill_no"], code, sign_codes, receipt_codes if need else None,
        )
    except DriverError as exc:
        blockers.append(str(exc))
    else:
        if not sign_ok:
            blockers.append("签收联条码未能匹配本票。")
        if need and not receipt_ok:
            blockers.append("回单条码未能匹配原站回单号。")
    result["next_step"] = "由司机派送系统核验原图、交付事实、收款情况和原站最新签收状态。"


def _receipt(data, result):
    platform, direction = data["platform"], data["direction"]
    blockers = result["blockers"]
    result["direction"] = direction
    if platform == "best" or (platform == "yunda" and direction == "receive"):
        blockers.append("该平台和方向尚未接入回单查询。")
        result["next_step"] = "到所属平台核对原始回单。"
        return
    result.update(handoff_path="/receipts", next_step="在回单管理中核对真实图片、原站记录和审核状态。")
    if len(data["rows"]) != data["total"]:
        blockers.append("查询结果不完整，无法判定回单是否唯一。")
        return
    if any(not (row["waybill_no"] or "").strip() for row in data["rows"]):
        blockers.append("查询结果中有记录缺少主单号，无法核对归属。")
        return
    rows = [
        row for row in data["rows"]
        if row["platform"] == platform and row["direction"] == direction
        and row["waybill_no"].strip().upper() == result["waybill_no"]
    ]
    result["matched_count"] = len(rows)
    if len(rows) != 1:
        blockers.append("未匹配到本票回单。" if not rows else "本票有多条回单，请人工核实。")
        return
    row = rows[0]
    found = (row.get("receipt_no") or "").strip().upper()
    if not found or (platform == "ronghui" and not receipt_code(found)):
        blockers.append("原平台回单号缺失或无法核实。")
    elif "receipt_no" in data and data["receipt_no"].strip().upper() != found:
        blockers.append("回单号与待核对的号码不符。")
    result["photo_count"] = row.get("photo_count")
    if result["photo_count"] is None:
        blockers.append("回单照片数量未知。")
    elif not result["photo_count"]:
        blockers.append("记录中没有回单照片。")


_CHECKS = {
    "prepare_waybill_draft": _draft,
    "precheck_waybill_update": _update,
    "precheck_waybill_print": _print,
    "precheck_delivery_sign": _sign,
    "precheck_receipt": _receipt,
}


def execute(name: str, arguments: dict) -> dict:
    """Evaluate local facts only. Never accept a principal, execution switch or authorization."""
    if not isinstance(name, str) or name not in _CHECKS:
        raise ToolProblem("运输预检工具不存在。")
    try:
        validate_schema_instance(name, arguments, _SCHEMAS[name])
    except ValueError:
        # Schema diagnostics may contain untrusted field names.
        raise ToolProblem("运输资料缺项、格式错误或包含未开放字段，请按工具参数填写。") from None
    result = {
        "action": name, "platform": arguments["platform"], "executed": False,
        "platform_verified": False, "blockers": [],
    }
    if "waybill_no" in arguments:
        result["waybill_no"] = _main_bill(arguments["platform"], arguments["waybill_no"])
    _CHECKS[name](arguments, result)
    result["status"] = "blocked" if result["blockers"] else "prechecked"
    if name == "prepare_waybill_draft" and not result["blockers"]:
        result["status"] = "human_required"
    return redact_sensitive(result)
