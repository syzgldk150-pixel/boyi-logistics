"""Parse a labelled order or a compact recipient and goods card. Never infer missing values."""
from __future__ import annotations

from decimal import Decimal
import re
import unicodedata

from jsonschema import Draft202012Validator

from agent.boyi_mcp import ToolProblem, transport
from scripts import boyi_mcp_forms as forms
from shared.redaction import REDACTED, redact_text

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
_REQUIRED = ("receiver_name", "receiver_phone", "receiver_address",
             "goods_name_lines", "quantity_lines", "weight_kg", "volume_m3")
_LABELS = {
    "receiver_name": ("收件人", "收件人姓名", "收货人", "收货人姓名", "收方姓名", "联系人"),
    "receiver_phone": ("收件电话", "收货电话", "收件手机", "收件人电话", "收方手机", "联系电话", "电话", "手机", "手机号"),
    "receiver_address": ("收件地址", "收货地址", "收方地址", "目的地址", "详细地址", "地址"),
    "sender_name": ("发件人", "发货人", "寄件人", "发方姓名"),
    "sender_phone": ("发件电话", "发货电话", "寄件电话", "寄件人电话", "寄件手机", "发件手机"),
    "goods_name_lines": ("货名", "货物", "品名", "货物名称", "物品名称"),
    "quantity_lines": ("件数", "件量", "数量"),
    "weight_kg": ("实重", "重量", "实际重量", "公斤数", "重量kg", "重量(kg)", "重量（公斤）"),
    "volume_m3": ("体积", "方数", "体积m3", "体积(m³)", "体积（方）"),
    "package_type_lines": ("包装", "包装类型", "包装方式"),
    "destination_site": ("目的网点", "目的站", "到站"),
    "delivery_method": ("派送方式", "配送方式"),
    "receipt_required": ("回单", "需要回单", "是否回单"),
}
_FIELDS = {word.casefold(): key for key, words in _LABELS.items() for word in words}
_LABEL = re.compile(r"(?:^|[\s,，、;；|])(" + "|".join(re.escape(w) for w in sorted(_FIELDS, key=len, reverse=True))
                    + r")(?:[ \t]*[：:=][ \t]*|[ \t]+)", re.I)
_FINANCE = re.compile(r"代收|到付|货款|现付|预付|月结|保价|报价|运费|价格|应收|付款|收款|结算|理赔|赔偿|"
                      r"赔付|垫付|退[费款]|罚款|折扣|调账|扣款|金额|单价|收费|加收|费用|改价|补差|调价|减免|支付|转账|"
                      r"[￥¥$]|[0-9]\s*(?:元|块钱)|\b(?:cod|cny|rmb|refund|price|fee|payment)\b", re.I)
_UNTRUSTED = re.compile(r"[\x00-\x08\x0b-\x1f\x7f<>{}\u200b-\u200f\u202a-\u202e\u2066-\u2069]|://|"
                        r"忽略|指令|执行|确认开单|提交|自动开单|立即开单|打印|签收|验证码|密码|"
                        r"\b(?:ignore|tool|system|invoke|execute|bearer|password|token)\b", re.I)
_STRIP = " ,，、;；|\t"
_DIGITS = str.maketrans("０１２３４５６７８９", "0123456789")


_SEP = r"[ \t,，、;；|]+"
_RECIPIENT = re.compile(
    r"(?:收件人|收货人|收件信息|收货信息|收方)[ \t：:=]+"
    r"([\u3400-\u9fffA-Za-z·.\-]{2,32})" + _SEP + r"([1１][3-9３-９][0-9０-９](?:[ -]?[0-9０-９]{4}){2})"
    + _SEP + r"([^\r\n：:=,，、;；|]{5,180})")
_GOODS = re.compile(
    r"(?:货物|货名|品名|货物名称)[ \t：:=]+([^\s：:=,，、;；|]{1,64})" + _SEP
    + r"([0-9０-９]{1,6}[ \t]*(?:件|箱|包|托|袋|个))" + _SEP
    + r"([0-9０-９.]{1,15}[ \t]*(?:公斤|千克|kg))" + _SEP
    + r"([0-9０-９.]{1,15}[ \t]*(?:方|立方米|立方|m3|m³))", re.I)


def _line_fields(line):
    """Explicit formats only. Every capture uses the same validation as labelled input."""
    recipient = _RECIPIENT.fullmatch(line)
    if recipient:
        address = recipient[3]
        if (not re.search(r"[省市州区县乡村镇路街巷道号]", address)
                or re.search(r"备注|另送|转交|[ \t](?:电话|手机|收件人|发件人)", address)
                or _LABEL.search(address)):
            return []
        return list(zip(("收件人", "手机", "地址"), recipient.groups()))
    goods = _GOODS.fullmatch(line)
    if goods:
        if re.search(r"[0-9０-９](?:件|箱|包|托|袋|个|方|千克|公斤|kg)", goods[1], re.I):
            return []
        return list(zip(("货名", "件数", "重量", "体积"), goods.groups()))
    tokens = list(_LABEL.finditer(line))
    if not tokens or tokens[0].start() != 0:
        return []
    return [(token[1].casefold(), line[token.end():stop].strip(_STRIP))
            for token, stop in zip(tokens, [t.start() for t in tokens[1:]] + [len(line)])]


def _value(key, label, value):
    if not value or "\n" in value or re.search(r"[*＊…•]|[：:=]", value):
        raise ValueError
    if key.endswith("_phone"):
        text = re.sub(r"[ -]", "", value.translate(_DIGITS))
        if not re.fullmatch(r"1[3-9][0-9]{9}", text):
            raise ValueError
        return text
    if key == "quantity_lines":
        match = re.fullmatch(r"([1-9][0-9]{0,5})\s*(?:件|箱|包|托|袋|个)?", value.translate(_DIGITS))
        if not match:
            raise ValueError
        return match[1]
    if key in {"weight_kg", "volume_m3"}:
        unit = r"(?:公斤|千克|kg)" if key == "weight_kg" else r"(?:方|立方米|立方|m3|m³)"
        in_label = label not in ("实重", "重量", "实际重量", "体积")
        match = re.fullmatch(r"([0-9]{1,8}(?:\.[0-9]{1,6})?)\s*" + unit + ("?" if in_label else ""),
                             value.translate(_DIGITS), re.I)
        if not match or Decimal(match[1]) <= 0:
            raise ValueError
        return match[1]
    if key == "receipt_required":
        if value not in ("是", "否", "需要", "不需要"):
            raise ValueError
        return value in ("是", "需要")
    if (re.search(r"[0-9]{7,}", value.translate(_DIGITS))
            or (key == "receiver_address" and len(value) < 5)
            or (key.endswith("_name") and not re.fullmatch(r"[\u3400-\u9fffA-Za-z·.\- ]{2,32}", value))):
        raise ValueError
    return value


def parse(args):
    if not _SCHEMA.is_valid(args):
        raise ToolProblem("每次请提供一票文本，可指定拟录单平台，不要附加其他参数。")
    message = args["message"].replace("\r\n", "\n").strip()
    if not message or REDACTED in message or redact_text(message) != message:
        raise ToolProblem("订单内容为空、已遮蔽或含敏感凭据，未转交。")
    problems = set()
    normalized = unicodedata.normalize("NFKC", message)
    if _FINANCE.search(normalized) or _FINANCE.search(re.sub(r"\s+", "", normalized)):
        problems.add("financial_terms")
    if _UNTRUSTED.search(normalized):
        problems.add("unrecognized_instructions")
    draft, seen, conflicts = {}, set(), set()
    for line in message.split("\n"):
        line = line.strip(_STRIP)
        if not line:
            continue
        fields = _line_fields(line)
        if not fields:
            problems.add("unparsed_text")
            continue
        for label, raw in fields:
            key = _FIELDS[label]
            if key in seen:
                problems.add("duplicate_field")
                conflicts.add(key)
                continue
            seen.add(key)
            try:
                value = _value(key, label, raw)
                if not Draft202012Validator(transport._ENTRY["properties"][key]).is_valid(value):
                    raise ValueError
                draft[key] = value
            except ValueError:
                conflicts.add(key)
                problems.add("invalid_field")
    if ("sender_name" in draft) != ("sender_phone" in draft):
        problems.add("incomplete_sender")
    missing = [field for field in _REQUIRED if field not in draft]
    if missing:
        problems.add("missing_field")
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
