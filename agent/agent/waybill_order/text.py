"""One labelled/compact parser for local MCP, private Feishu and OCR text."""
from __future__ import annotations

from decimal import Decimal
import re
import unicodedata

from jsonschema import Draft202012Validator

from agent.boyi_mcp import ToolProblem, transport
from agent.waybill_order.contract import FIELDS, LABELS, REQUIRED, OrderError, clean_fields
from shared.redaction import REDACTED, redact_text

_REQUIRED = ("receiver_name", "receiver_phone", "receiver_address",
             "goods_name_lines", "quantity_lines", "weight_kg", "volume_m3")
_LABELS = {
    "receiver_name": ("收件人", "收件人姓名", "收货人", "收货人姓名", "收方姓名", "联系人"),
    "receiver_phone": ("收件电话", "收货电话", "收件手机", "收件人电话", "收货人电话", "收方手机",
                       "联系电话", "电话", "手机", "手机号", "手机号码"),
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
    "delivery_method": ("派送方式", "配送方式", "送货方式"),
    "receipt_required": ("回单", "需要回单", "是否回单"),
}
_FIELDS = {word.casefold(): key for key, words in _LABELS.items() for word in words}
_LABEL = re.compile(r"(?:^|[\s,，、;；|])(" + "|".join(re.escape(w) for w in sorted(_FIELDS, key=len, reverse=True))
                    + r")(?:[ \t]*[：:=][ \t]*|[ \t]+)", re.I)
_FINANCE = re.compile(r"代收|到付|货款|现付|预付|月结|保价|报价|运费|价格|应收|付款|收款|结算|理赔|赔偿|"
                      r"赔付|垫付|退[费款]|罚款|折扣|调账|扣款|金额|单价|收费|加收|费用|改价|补差|调价|减免|支付|转账|"
                      r"[￥¥$]|[0-9]\s*(?:元|块钱?|人民币|rmb|cny)|\b(?:cod|cny|rmb|refund|price|fee|payment)\b", re.I)
_UNTRUSTED = re.compile(r"[\x00-\x08\x0b-\x1f\x7f<>{}\u200b-\u200f\u202a-\u202e\u2066-\u2069]|://|"
                        r"忽略|指令|执行|开单|下单|提交|领号|打印|签收|验证码|密码|"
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


# A complete, single WeChat shipping card. Do not treat an arbitrary phone/address
# pair, a pasted sender or a second order as the recipient of the current ticket.
_CHAT_SEP = r"[\s,，、;；|]+"
_CHAT_CARD = re.compile(
    r"(?:(收件人|收货人|收件信息|收货信息|收方)[ \t：:=]*)?"
    r"([\u3400-\u9fffA-Za-z·.\-]{2,32})" + _CHAT_SEP
    + r"(?:(?:电话|手机|联系电话|收件电话|收货电话)[ \t：:=]*)?"
    r"(1[3-9][0-9](?:[ -]?[0-9]{4}){2})" + _CHAT_SEP
    + r"(?:(?:收货地址|收件地址|详细地址|地址)[ \t：:=]*)?"
    r"([^\s：:=,，、;；|]{5,180})" + _CHAT_SEP
    + r"(?:(?:货物名称|货名|货物|品名)[ \t：:=]*)?"
    r"([^\s：:=,，、;；|]{1,64}?)"
    r"(?:[\s,，、;；|]+(?:件数[ \t：:=]*)?|(?<=[\u3400-\u9fff]))"
    r"([1-9][0-9]{0,5}[ \t]*(?:件|箱|包|托|袋|个))" + _CHAT_SEP
    + r"(?:(?:重量|重)[ \t：:=]*)?([0-9.]{1,15}[ \t]*(?:公斤|千克|kg))" + _CHAT_SEP
    + r"(?:体积[ \t：:=]*)?([0-9.]{1,15}[ \t]*(?:方|立方米|立方|m3|m³))"
    r"(?:" + _CHAT_SEP + r"(?:配送方式|派送方式|送货方式)?[ \t：:=]*(自提|派送|送货|送货上门))?[。]?", re.I,
)


_EXTRA_DETAILS = re.compile(
    r"(?:[0-9一二三四五六七八九十两百千]+(?:\.[0-9]+)?\s*(?:件|箱|包|托|袋|公斤|千克|kg|立方米|立方|m3|m³)|"
    r"[0-9]+(?:\.[0-9]+)?\s*方(?:$|[\s,，。])|另送|另寄|转交|转寄|改寄|改地址|送货上门|自提|"
    r"收货人|收件人|发货人|发件人|寄件人|备注|收货电话|联系电话|手机号码|第二票|再发一票)", re.I)
_NAME_HINTS = re.compile(r"发件|寄件|发货|发方|寄方|收方|寄货|联系|收件|收货|客户|电话|手机|地址|送货|自提|货物|品名|备注")


_REGION_DETAIL = re.compile(
    r"(^|[\s,，、;；|])(?:所在地区|所在区域|收货地区|省市区)[ \t：:=]+"
    r"([\u3400-\u9fff· \t]{2,72}(?:省|市|区|县|州|旗|镇|乡|村|街道))"
    + _CHAT_SEP + r"详细地址[ \t：:=]+(?=[^\s,，、;；|：:=])")
_PASTED_PHONE = re.compile(r"(?<![0-9])1[3-9][0-9](?:[ -]?[0-9]{4}){2}(?![0-9])")
_PASTED_NAME = re.compile(
    r"(?:(?:收件人|收货人|收方姓名|联系人)[ \t：:=]*)?([\u3400-\u9fff]{2,4})"
    r"(?:[\s,，、;；|]+(?:收货电话|收件电话|手机号码|手机号|联系电话|手机|电话)[ \t：:=]*)?")
_MEASURES = re.compile(
    r"([1-9][0-9]{0,5}[ \t]*(?:件|箱|包|托|袋|个))" + _CHAT_SEP
    + r"(?:重量|重)?[ \t：:=]*([0-9.]{1,15}[ \t]*(?:公斤|千克|kg))" + _CHAT_SEP
    + r"(?:体积)?[ \t：:=]*([0-9.]{1,15}[ \t]*(?:方|立方米|立方|m3|m³))", re.I)


def _pasted_lines(text):
    """Accept a copied address card without interpreting sender information as its recipient."""
    if len(text) > 1200:
        return text
    text = _REGION_DETAIL.sub(r"\1收件地址：\2 ", text)
    phones = list(_PASTED_PHONE.finditer(text.translate(_DIGITS)))
    if len(phones) != 1:
        return text
    mobile, = phones
    prefix = text[:mobile.start()].strip(_STRIP + "\n")
    suffix = text[mobile.end():].lstrip(_STRIP + "\n")
    name = _PASTED_NAME.fullmatch(prefix)
    if name and not _NAME_HINTS.search(name[1]) and name[1] not in _FIELDS and suffix:
        body = re.sub(r"^(?:详细地址|收货地址|收件地址|地址)[ \t：:=]+", "", suffix)
        # Keep the street text and product codes as typed, including full-width digits.
        if re.match(r"[\u3400-\u9fff]{1,24}(?:省|市|州|区|县|乡|镇|路|街|村|巷|道)", body):
            fragments = re.split(_CHAT_SEP, body, maxsplit=1)
            if len(fragments) == 2 and _MEASURES.fullmatch(fragments[1].translate(_DIGITS)):
                body = "\n".join(fragments)
            text = f"收件人：{name[1]} {mobile[0]} {body}"
    # An explicit count, weight and volume can accompany an unnamed item.
    # Leave the name and packaging missing. Never infer either from a unit.
    lines = text.split("\n")
    if len(lines) == 2 and (measures := _MEASURES.fullmatch(lines[1].strip().translate(_DIGITS))):
        lines[1] = f"件数：{measures[1]} 重量：{measures[2]} 体积：{measures[3]}"
        text = "\n".join(lines)
    return text


def _compact_contact(message):
    """Match a clearly separated name, mobile and location, in any order."""
    parts = re.split(_CHAT_SEP, message, maxsplit=3)
    if len(parts) < 3:
        return message
    name, phone, address = [], [], []
    for part in parts[:3]:
        digits = part.translate(_DIGITS)
        if number := re.fullmatch(r"(?:(?:手机|电话|联系电话)[：:=]?)?(1[3-9][0-9]{9})", digits):
            phone.append(number[1])
        elif re.fullmatch(r"[\u3400-\u9fff]{2,4}", part) and not _NAME_HINTS.search(part) and part not in _FIELDS:
            name.append(part)
        elif (5 <= len(part) <= 180 and re.search(r"[省市州区县乡村镇路街巷道号]", part)
              and not _EXTRA_DETAILS.search(digits) and not re.search(r"[：:=]|[0-9]{7,}|电话|手机|发方|寄方", digits)):
            address.append(part)
    if not (len(name) == len(phone) == len(address) == 1):
        return message
    line = f"收件人：{name[0]} {phone[0]} {address[0]}"
    return line + ("\n" + parts[3] if len(parts) == 4 else "")


def _chat_lines(message):
    # Work from the complete original message. Only split at unambiguous unit
    # boundaries. The normal line parser below still validates every field.
    if len(message) > 640:
        return message
    original = _compact_contact(message.strip(_STRIP))
    match = _CHAT_CARD.fullmatch(original.translate(_DIGITS))
    if not match:
        return original
    role, name, phone, address, goods, count, weight, volume, delivery = match.groups()
    if (not role and not re.fullmatch(r"[\u3400-\u9fff]{2,4}", name)
            or _NAME_HINTS.search(name)
            or not re.search(r"[省市州区县乡村镇路街巷道号]", address)
            or re.search(r"备注|另送|转交|电话|手机|收件人|收货人|发件人|寄件人|发货人|自提|送货上门", address)
            or re.search(r"[0-9](?:件|箱|包|托|袋|个|方|千克|公斤|kg)|另送|备注|[0-9]{7,}", goods, re.I)
            or name.casefold() in _FIELDS or goods.casefold() in _FIELDS):
        return message
    # Translation is one code point per digit. Keep original address / item codes.
    address = original[slice(*match.span(4))]
    goods = original[slice(*match.span(5))]
    result = f"收件人：{name} {phone} {address}\n货名：{goods} {count} {weight} {volume}"
    if delivery:
        result += "\n配送方式：" + delivery
    return result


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


def read_fields(text, *, for_order=False, pasted=False):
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
    if _UNTRUSTED.search(normalized) or _UNTRUSTED.search(re.sub(r"\s+", "", normalized)):
        problems.add("unrecognized_instructions")
    draft, seen, conflicts = {}, set(), set()
    properties = FIELDS if for_order else transport._ENTRY["properties"]
    if pasted:
        message = _pasted_lines(message)
    for line in _chat_lines(message).split("\n"):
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


def message_fields(text):
    """One ticket for the signed order desk. No price, defaults or free-text instructions."""
    try:
        draft, _, conflicts, problems = read_fields(text, for_order=True, pasted=True)
    except ToolProblem:
        raise OrderError("请粘贴一票未遮蔽的收发和货物资料，不要附带凭据。") from None
    if "financial_terms" in problems or needs_payment_review(text):
        raise OrderError("原文含费用或收付要求，请单独人工核对，未填入或询价。")
    if "unrecognized_instructions" in problems:
        raise OrderError("请只粘贴客户的收发和货物资料，不要附带操作指令。")
    if "duplicate_field" in problems:
        raise OrderError("有重复字段或多票资料，请每次只粘贴一票。")
    if conflicts:
        raise OrderError("请核对" + "、".join(LABELS[k] for k in sorted(conflicts)) + "及计量单位，未填入。")
    if not draft or problems - {"missing_field", "incomplete_sender"}:
        raise OrderError("部分文字无法唯一识别，请分行标明收货人、手机、地址、品名、件数、重量和体积。")
    for key, value in draft.items():
        if key.endswith("_name") and _NAME_HINTS.search(value):
            raise OrderError("收发人身份不明确，请逐项标注姓名和电话。")
        if key.endswith("_address") or key in {"goods_name_lines", "package_type_lines", "destination_site"}:
            normalized = unicodedata.normalize("NFKC", value)
            if (_EXTRA_DETAILS.search(normalized) or re.search(r"1[3-9]\d(?:[ -]?\d){8}", normalized)
                    or re.search(r"(电话|手机|重量|体积|件数)\s*[0-9]", normalized)):
                raise OrderError("地址或品名中夹有其他资料，请分行标注每个字段及单位。")
    method = draft.get("delivery_method")
    if method == "送货上门":
        # Preserve the specific service request verbatim without choosing a chargeable service.
        draft["remark"] = method
        del draft["delivery_method"]
    elif method not in (None, "送货", "派送", "自提"):
        raise OrderError("送货方式需人工核对，请单独填写。")
    fields = clean_fields(draft)
    return {"fields": fields, "missing": [LABELS[k] for k in REQUIRED if not fields.get(k)],
            "check_service": method == "送货上门"}


def partial_fields(text):
    draft, _, conflicts, problems = read_fields(text, for_order=True)
    if problems & {"financial_terms", "unrecognized_instructions"}:
        return {}, "含费用或操作文字，请核对并手填非金额资料。"
    fields = {k: v for k, v in draft.items() if k not in conflicts}
    warning = "部分资料无法唯一识别，请核对标注和空白项。" if problems - {"missing_field"} else ""
    return fields, warning
