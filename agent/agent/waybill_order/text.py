"""One labelled/compact parser for local MCP, private Feishu and OCR text."""
from __future__ import annotations

from decimal import Decimal
import re
import unicodedata

from jsonschema import Draft202012Validator

from agent.boyi_mcp import ToolProblem, transport
from agent.waybill_order.contract import FIELDS
from shared.redaction import REDACTED, redact_text

_REQUIRED = ("receiver_name", "receiver_phone", "receiver_address",
             "goods_name_lines", "quantity_lines", "weight_kg", "volume_m3")
_LABELS = {
    "receiver_name": ("收件人", "收件人姓名", "收货人", "收货人姓名", "收方姓名", "联系人"),
    "receiver_phone": ("收件电话", "收货电话", "收件手机", "收件人电话", "收方手机", "联系电话", "电话", "手机", "手机号"),
    "receiver_address": ("收件地址", "收货地址", "收方地址", "目的地址", "详细地址", "地址"),
    "sender_name": ("发件人", "发货人", "寄件人", "发方姓名"),
    "sender_address": ("发件地址", "发货地址", "寄件地址", "寄方地址", "发方地址"),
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
_SPECIAL_PAYMENT = re.compile(r"到付|货到付款|代收(?:货款|金额|款)?|保价(?:金额)?|垫付|代垫|收取货款|(?<![a-z])cod(?![a-z])", re.I)


def needs_payment_review(text):
    """A handling flag only. Do not extract a cash value or alter a price."""
    normalized = unicodedata.normalize("NFKC", text or "")
    pending = ""
    for line in normalized.splitlines():
        # Empty preprinted labels and explicit negatives are not instructions.
        compact = re.sub(r"[ \t]", "", line)
        if not compact:
            continue
        # A printed label and its amount can land on different OCR lines.
        if pending and re.match(r"[+\-0-9¥￥壹贰叁肆伍陆柒捌玖拾佰仟万]|人民币", compact):
            compact = pending + compact
        pending = ""
        if re.fullmatch(r"(?:代收金额|保价金额|代收货款|代收|保价|COD)[:=]?(?:无|否|不需要|[-—]+|[¥￥]?0+(?:\.0+)?元?)", compact, re.I):
            continue
        if re.fullmatch(r"(?:代收金额|保价金额)[:=]?", compact):
            pending = compact
            continue
        if re.fullmatch(r"(?:无需|不需要|不|无)(?:代收(?:货款)?|保价|到付)[。.]?", compact):
            continue
        if _SPECIAL_PAYMENT.search(compact):
            return True
    return False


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
            or (key.endswith("_address") and len(value) < 5)
            or (key.endswith("_name") and not re.fullmatch(r"[\u3400-\u9fffA-Za-z·.\- ]{2,32}", value))):
        raise ValueError
    return value


def read_fields(text, *, for_order=False):
    """Keep uncertain fields separate. Callers decide whether a partial draft may be shown."""
    if not isinstance(text, str) or len(text) > 4000:
        raise ToolProblem("请只输入一票开单资料，最长 4000 字。")
    message = text.replace("\r\n", "\n").strip()
    if not message or REDACTED in message or redact_text(message) != message:
        raise ToolProblem("订单内容为空、已遮蔽或含敏感凭据，未转交。")
    problems = set()
    normalized = unicodedata.normalize("NFKC", message)
    if _FINANCE.search(normalized) or _FINANCE.search(re.sub(r"\s+", "", normalized)):
        problems.add("financial_terms")
    if _UNTRUSTED.search(normalized):
        problems.add("unrecognized_instructions")
    draft, seen, conflicts = {}, set(), set()
    properties = FIELDS if for_order else transport._ENTRY["properties"]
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
                if key not in properties or not Draft202012Validator(properties[key]).is_valid(value):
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
    return draft, missing, conflicts, problems


def partial_fields(text):
    draft, _, conflicts, problems = read_fields(text, for_order=True)
    if problems & {"financial_terms", "unrecognized_instructions"}:
        return {}, "含费用或操作文字，请核对并手填非金额资料。"
    fields = {k: v for k, v in draft.items() if k not in conflicts}
    warning = "部分资料无法唯一识别，请核对标注和空白项。" if problems - {"missing_field"} else ""
    return fields, warning
