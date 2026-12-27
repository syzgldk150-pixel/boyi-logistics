"""Rules shared by the Console, the Agent refresh job and the public share service.

One place defines: the three image kinds, link tokens, access codes, the
customer waybill-matching rules and the file-naming template. No environment,
database or network access happens here.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import re
from datetime import date, datetime
from typing import Any, Mapping, Sequence

# Fixed display order; a share lists the kinds it includes in this order.
IMAGE_KINDS: tuple[str, ...] = ("sender_label", "sign", "receipt")
IMAGE_KIND_LABELS: dict[str, str] = {"sender_label": "寄件单", "sign": "签收图", "receipt": "回单图"}
SHARE_SCOPES: tuple[str, ...] = ("all", "approved", "by_date")
SHARE_PLATFORMS: tuple[str, ...] = ("ronghui", "yunda", "boyi")
PLATFORM_LABELS: dict[str, str] = {"ronghui": "融辉", "yunda": "韵达", "boyi": "博益"}

# One allow-list for the rule editor, in-memory checks and each platform's SQL.
# Account identifiers, permission scopes and other internal columns are never searchable.
MATCH_GROUPS = {
    "常用字段": {
        "sender_name": "发货人", "sender_phone": "发货电话", "sender_address": "发货地址",
        "goods_name_lines": "货物品名", "remark": "备注", "waybill_no": "运单号", "any_field": "整单任一字段",
    },
    "收货信息": {
        "receiver_name": "收货人", "receiver_phone": "收货电话", "receiver_address": "收货地址",
        "destination_site": "到达站",
    },
    "货物配送": {
        "package_type_lines": "包装类型", "quantity_lines": "件数", "weight_volume": "重量 / 体积",
        "delivery_method": "送货方式",
    },
    "费用结算": {
        "payment_method": "结算方式", "freight_fee": "运费", "transfer_fee": "中转费",
        "pickup_fee": "提货费", "delivery_fee": "送货费", "recorded_cost": "录单成本",
        "to_pay_amount": "到付款", "insurance_amount": "保价金额", "cod_amount": "代收货款",
    },
    "回单绑定": {
        "receipt_required": "需要回单", "receipt_number": "回单号",
        "linked_platform": "绑定平台", "linked_waybill_no": "平台运单号",
    },
    "运单信息": {
        "source": "运单来源", "open_date": "开单日期", "status": "运单状态", "scan_status": "最新扫描",
        "created_at": "创建时间", "updated_at": "更新时间",
    },
}
MATCH_FIELDS = {key: label for fields in MATCH_GROUPS.values() for key, label in fields.items()}
MATCH_OPS = ("eq", "contains", "regex")
MAX_MATCH_CONDITIONS = 20
_MATCH_PLATFORM_ONLY = {"pickup_fee", "delivery_fee", "recorded_cost", "to_pay_amount", "receipt_number"}
_MATCH_BOYI_ONLY = {"linked_platform", "linked_waybill_no"}
_MATCH_MULTILINE = {"goods_name_lines", "package_type_lines", "quantity_lines"}
_MATCH_MIN_TWO = {"sender_name", "sender_phone", "sender_address"}
_MATCH_LABELS = {
    "source": {"manual": "博益", "ronghui": "融辉", "yunda": "韵达"},
    "status": {"pending": "待发货", "in_transit": "运输中", "signed": "已签收", "cancelled": "已取消"},
    "receipt_required": {"1": "是", "0": "否"},
    "linked_platform": {"ronghui": "融辉", "yunda": "韵达", "best": "百世"},
}


def match_field_options() -> list[dict[str, Any]]:
    """Keep available groups, plain-text defaults and examples in sync with the query."""
    return [
        {"value": key, "label": label, "group": group, "min_length": 2 if key in _MATCH_MIN_TWO else 1,
         "default_op": "eq" if key in _MATCH_MULTILINE or key in _MATCH_LABELS else "contains",
         "choices": list(_MATCH_LABELS.get(key, {}).values())}
        for group, fields in MATCH_GROUPS.items() for key, label in fields.items()
    ]

DEFAULT_NAMING_TEMPLATE = "{客户简称}-{运单号}-{单据类型}.jpg"
# Buttons the dialog offers. {序号} is no longer offered but still accepted in older links.
NAMING_FIELDS: tuple[str, ...] = ("客户简称", "运单号", "单据类型", "开单日期", "发货单号")
_ACCEPTED_NAMING_FIELDS = NAMING_FIELDS + ("序号",)
# The customer's own delivery-note number, written in the waybill remark at billing:
# a 4-digit note type and a 10-digit number, e.g. "1001-2600000001". Anything glued
# to a letter or another digit (order numbers like "S1002-2600000009", phone numbers)
# is not a delivery-note number.
_SHIPMENT_NO = re.compile(r"(?<![0-9A-Za-z])(\d{4})[ \t]*[-－—–_/ ]?[ \t]*(\d{10})(?![0-9A-Za-z])")
MAX_SHIPMENT_NOS = 3
_TEMPLATE_FIELD = re.compile(r"\{([^{}]*)\}")
_UNSAFE_FILENAME = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
_TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{22}")
# Letters, digits and a few symbols that are easy to type on a phone and safe in a URL-encoded form.
ACCESS_CODE_SYMBOLS = "!@#$&*-_=?"
_ACCESS_CODE_RE = re.compile(r"[0-9A-Za-z!@#$&*\-_=?]{4,24}")
NEW_ACCESS_CODE_MIN = 8
# Characters for generated codes: no look-alikes (0/O/o, 1/l/I).
_GENERATED_CODE_SETS = ("ABCDEFGHJKLMNPQRSTUVWXYZ", "abcdefghijkmnpqrstuvwxyz", "23456789", "!@#$&*-_=?")


class ReceiptShareError(ValueError):
    """A share setting is invalid; the message is safe to show to an administrator."""


def share_token(secret: str, share_id: int, token_version: int) -> str:
    """Derive the link code. Only its SHA-256 is stored; the Console re-derives it to copy."""

    if not secret or len(secret) < 32:
        raise ReceiptShareError("共享链接密钥未配置。")
    digest = hmac.new(secret.encode("utf-8"), f"receipt-share:{int(share_id)}:{int(token_version)}".encode("ascii"),
                      hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest[:16]).decode("ascii").rstrip("=")  # 128 bits, 22 characters


def token_sha256(token: str) -> str:
    return hashlib.sha256(str(token).encode("utf-8")).hexdigest()


def is_token_shape(value: str) -> bool:
    return bool(_TOKEN_RE.fullmatch(str(value or "")))


def normalize_access_code(value: Any, *, new: bool = False) -> str:
    """A code a customer types. ``new`` codes must be 8+ characters mixing at least three kinds.

    Codes of links made earlier (4 characters) are still accepted when checking.
    """

    code = str(value or "").strip()
    if not code:
        return ""
    if not _ACCESS_CODE_RE.fullmatch(code):
        raise ReceiptShareError("访问码只能用字母、数字和 " + " ".join(ACCESS_CODE_SYMBOLS) + "，最长 24 位。")
    if new:
        kinds = sum((any(ch.islower() for ch in code), any(ch.isupper() for ch in code),
                     any(ch.isdigit() for ch in code), any(ch in ACCESS_CODE_SYMBOLS for ch in code)))
        if len(code) < NEW_ACCESS_CODE_MIN or kinds < 3:
            raise ReceiptShareError("访问码至少 8 位，并包含大写字母、小写字母、数字、符号中的至少三种。")
    return code


def generate_access_code(length: int = 10) -> str:
    """A random code with every kind of character and no look-alikes."""

    import secrets

    length = max(NEW_ACCESS_CODE_MIN, min(int(length), 24))
    chars = [secrets.choice(group) for group in _GENERATED_CODE_SETS]
    pool = "".join(_GENERATED_CODE_SETS)
    chars += [secrets.choice(pool) for _ in range(length - len(chars))]
    secrets.SystemRandom().shuffle(chars)
    return "".join(chars)


def access_code_sha256(secret: str, share_id: int, code: str) -> str:
    """Keyed digest so a leaked table does not reveal the short code."""

    return hmac.new(secret.encode("utf-8"), f"receipt-share-code:{int(share_id)}:{code}".encode("utf-8"),
                    hashlib.sha256).hexdigest()


def _access_code_key(secret: str, share_id: int, purpose: str) -> bytes:
    return hmac.new(secret.encode("utf-8"), f"receipt-share-code-{purpose}:{int(share_id)}".encode("ascii"),
                    hashlib.sha256).digest()


def seal_access_code(secret: str, share_id: int, code: str) -> str:
    """Encrypt-then-MAC a short code for one share (HMAC-SHA256 keystream; standard library only)."""

    import os

    data = normalize_access_code(code).encode("ascii")
    if not data:
        raise ReceiptShareError("访问码为空。")
    nonce = os.urandom(16)
    stream = hmac.new(_access_code_key(secret, share_id, "enc"), nonce, hashlib.sha256).digest()
    cipher = bytes(left ^ right for left, right in zip(data, stream))
    tag = hmac.new(_access_code_key(secret, share_id, "mac"), nonce + cipher, hashlib.sha256).digest()[:16]
    return "v1." + base64.urlsafe_b64encode(nonce + cipher + tag).decode("ascii").rstrip("=")


def open_access_code(secret: str, share_id: int, sealed: str | None) -> str:
    """The code sealed for this share, or "" when absent, tampered with or sealed for another share."""

    text = str(sealed or "")
    if not text.startswith("v1."):
        return ""
    try:
        raw = base64.urlsafe_b64decode(text[3:] + "=" * (-len(text[3:]) % 4))
    except (ValueError, TypeError):
        return ""
    if len(raw) < 16 + 1 + 16:
        return ""
    nonce, cipher, tag = raw[:16], raw[16:-16], raw[-16:]
    expected = hmac.new(_access_code_key(secret, share_id, "mac"), nonce + cipher, hashlib.sha256).digest()[:16]
    if not hmac.compare_digest(tag, expected) or len(cipher) > 24:
        return ""
    stream = hmac.new(_access_code_key(secret, share_id, "enc"), nonce, hashlib.sha256).digest()
    try:
        return normalize_access_code(bytes(left ^ right for left, right in zip(cipher, stream)).decode("ascii"))
    except (UnicodeDecodeError, ReceiptShareError):
        return ""


MAX_EXPIRY_DAYS = 3650


def normalize_expiry_days(value: Any) -> int:
    """Whole days a link stays valid; 0 means no expiry."""

    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= MAX_EXPIRY_DAYS:
        raise ReceiptShareError(f"有效期请填 1–{MAX_EXPIRY_DAYS} 天，或选择长期有效。")
    return value


def normalize_image_kinds(values: Any) -> list[str]:
    chosen = {str(item) for item in values} if isinstance(values, (list, tuple, set, frozenset)) else set()
    if not chosen or not chosen <= set(IMAGE_KINDS):
        raise ReceiptShareError("图片类型至少选一项：寄件单、签收图、回单图。")
    return [kind for kind in IMAGE_KINDS if kind in chosen]


def image_kinds_text(kinds: Sequence[str]) -> str:
    return "·".join(IMAGE_KIND_LABELS[kind] for kind in IMAGE_KINDS if kind in kinds)


def _check_match_regex(pattern: str, number: int) -> None:
    """Check syntax before storing it, even if no eligible waybill exists yet.

    MySQL is authoritative at query time. Reject zero-width and nested variable
    repetitions up front, including patterns that would select every nonempty row.
    """
    import sre_parse  # CPython 3.10, the same parser used by re.compile

    def inspect(nodes, repeated=False):
        for op, args in nodes:
            if op in (sre_parse.MAX_REPEAT, sre_parse.MIN_REPEAT):
                lower, upper, child = args
                if lower > 1000 or (upper != sre_parse.MAXREPEAT and upper > 1000) or (
                    repeated and upper > 1 and lower != upper
                ):
                    raise ReceiptShareError(f"第 {number} 条正则重复次数过大或嵌套重复，请简化表达式。")
                inspect(child, repeated or upper > 1)
            elif op == sre_parse.SUBPATTERN:
                inspect(args[-1], repeated)
            elif op == sre_parse.BRANCH:
                for child in args[1]:
                    inspect(child, repeated)
            elif op in (sre_parse.ASSERT, sre_parse.ASSERT_NOT):
                inspect(args[1], repeated)

    try:
        parsed = sre_parse.parse(pattern)
        re.compile(pattern)
    except (re.error, OverflowError, RecursionError):
        raise ReceiptShareError(f"第 {number} 条正则表达式格式有误，请检查括号、转义和重复次数。") from None
    if parsed.getwidth()[0] == 0:
        raise ReceiptShareError(f"第 {number} 条正则可匹配空内容，请指定至少一个必需字符，避免误共享。")
    inspect(parsed)


def normalize_match_rules(raw: Any) -> dict[str, Any]:
    """Validate {"mode": "any"|"all", "conditions": [{field, op, value}, …]}."""
    if not isinstance(raw, Mapping) or set(raw) != {"mode", "conditions"}:
        raise ReceiptShareError("客户匹配规则格式无效。")
    mode = str(raw.get("mode") or "")
    conditions = raw.get("conditions")
    if mode not in {"any", "all"} or not isinstance(conditions, list) or not conditions:
        raise ReceiptShareError("请至少添加一条运单匹配规则。")
    if len(conditions) > MAX_MATCH_CONDITIONS:
        raise ReceiptShareError(f"匹配规则最多 {MAX_MATCH_CONDITIONS} 条。")
    result = []
    for number, item in enumerate(conditions, 1):
        if not isinstance(item, Mapping) or set(item) != {"field", "op", "value"}:
            raise ReceiptShareError("客户匹配规则格式无效。")
        field, op = str(item["field"]), str(item["op"])
        if field not in MATCH_FIELDS or op not in MATCH_OPS:
            raise ReceiptShareError(f"第 {number} 条规则请选择有效的运单字段和匹配方式。")
        if not isinstance(item["value"], str):
            raise ReceiptShareError(f"第 {number} 条匹配内容须为文字。")
        value = item["value"] if op == "regex" else item["value"].strip()
        minimum = 2 if field in _MATCH_MIN_TWO and op != "regex" else 1
        if not value.strip() or not minimum <= len(value) <= 120 or "\r" in value or "\n" in value or "\0" in value:
            raise ReceiptShareError(f"第 {number} 条匹配内容请填 {minimum}–120 个字，不能换行。")
        if op == "regex":
            _check_match_regex(value, number)
        result.append({"field": field, "op": op, "value": value})
    return {"mode": mode, "conditions": result}


def _match_fields(field: str, platform: str | None):
    """An unavailable field is a false condition; it must never disappear from an AND."""
    for key in (MATCH_FIELDS if field == "any_field" else [field]):
        if key == "any_field" or (platform == "boyi" and key in _MATCH_PLATFORM_ONLY):
            continue
        if platform in ("ronghui", "yunda") and key in _MATCH_BOYI_ONLY:
            continue
        yield key


def _field_sql(field: str, alias: str) -> str:
    column = f"{alias}.{field}"  # allow-listed identifiers only
    if field == "open_date":
        return f"LEFT(REPLACE({column}, '/', '-'), 10)"
    if field in ("created_at", "updated_at"):
        return f"CAST({column} AS CHAR CHARACTER SET utf8mb4)"
    if field in _MATCH_LABELS:
        # These are fixed internal codes and display names, never user input.
        cases = " ".join(f"WHEN '{k}' THEN '{v}'" for k, v in _MATCH_LABELS[field].items())
        return f"(CASE {column} {cases} ELSE NULL END)"
    return column


def _match_sql_part(field: str, alias: str, op: str, value: str) -> tuple[str, str]:
    column = _field_sql(field, alias)
    if op == "regex":
        # Multi-line cargo is stored with LF, CRLF or CR. Anchors apply to each item.
        flags = "cm" if field in _MATCH_MULTILINE else "c"
        return f"REGEXP_LIKE({column}, %s, '{flags}')", value
    if op == "eq" and field in _MATCH_MULTILINE:
        return f"LOCATE(%s, CONCAT(CHAR(10), REPLACE({column}, CHAR(13), CHAR(10)), CHAR(10))) > 0", f"\n{value}\n"
    if op == "eq":
        return f"{column} = %s", value
    escaped = value.replace("!", "!!").replace("%", "!%").replace("_", "!_")
    return f"{column} LIKE %s ESCAPE '!'", f"%{escaped}%"


def match_rules_sql(rules: Mapping[str, Any], *, alias: str = "w",
                    platform: str | None = None) -> tuple[str, list[str]]:
    """SQL predicate over a waybill row for validated rules; values are parameters."""
    rules = normalize_match_rules(rules)
    if not re.fullmatch(r"[a-z]\w{0,15}", alias) or (platform is not None and platform not in SHARE_PLATFORMS):
        raise ValueError("invalid waybill alias or platform")
    parts, params = [], []
    for item in rules["conditions"]:
        alternatives = []
        for field in _match_fields(item["field"], platform):
            part, param = _match_sql_part(field, alias, item["op"], item["value"])
            alternatives.append(part)
            params.append(param)
        if not alternatives:
            parts.append("0 = 1")
        elif len(alternatives) == 1:
            parts.append(alternatives[0])
        else:
            parts.append("(" + " OR ".join(alternatives) + ")")
    joiner = " OR " if rules["mode"] == "any" else " AND "
    return "(" + joiner.join(parts) + ")", params


def match_rules_match(rules: Mapping[str, Any], row: Mapping[str, Any], *, platform: str | None = None) -> bool:
    """Equivalent checks for an individual row, without querying a database."""
    rules = normalize_match_rules(rules)

    def matches(field, op, value):
        raw = row.get(field)
        if raw is None:
            return False
        actual = str(raw)
        if field in _MATCH_LABELS:
            actual = _MATCH_LABELS[field].get(actual, "")
        elif field == "open_date":
            actual = actual.replace("/", "-")[:10]
        if field in _MATCH_MULTILINE:
            actual = actual.replace("\r\n", "\n").replace("\r", "\n")
        if op == "regex":
            return bool(actual and re.search(value, actual, re.MULTILINE if field in _MATCH_MULTILINE else 0))
        if op == "eq" and field in _MATCH_MULTILINE:
            return value in actual.split("\n")
        return actual == value if op == "eq" else value in actual

    combine = any if rules["mode"] == "any" else all
    return combine(
        any(matches(key, item["op"], item["value"]) for key in _match_fields(item["field"], platform))
        for item in rules["conditions"]
    )


def normalize_naming_template(value: Any) -> str:
    template = str(value or "").strip()
    if not template or len(template) > 160:
        raise ReceiptShareError("命名规则不能为空，且不超过 160 个字。")
    fields = _TEMPLATE_FIELD.findall(template)
    if any(field not in _ACCEPTED_NAMING_FIELDS for field in fields) or "{" in _TEMPLATE_FIELD.sub("", template) \
            or "}" in _TEMPLATE_FIELD.sub("", template):
        raise ReceiptShareError("命名规则只能使用这些字段：" + "、".join(NAMING_FIELDS) + "。")
    if not {"运单号", "发货单号"} & set(fields) or "单据类型" not in fields:
        raise ReceiptShareError("命名规则必须包含 {运单号} 或 {发货单号}，以及 {单据类型}，否则同一客户的文件会重名。")
    if _UNSAFE_FILENAME.search(_TEMPLATE_FIELD.sub("", template)):
        raise ReceiptShareError('命名规则不能包含 \\ / : * ? " < > | 这些字符。')
    if not re.search(r"\.(jpg|jpeg|png)$", template, re.IGNORECASE):
        raise ReceiptShareError("命名规则要以 .jpg 或 .png 结尾。")
    return template


def shipment_numbers(remark: Any) -> str:
    """Delivery-note numbers found in a waybill remark, as "1001-2600000001" joined by "_"; "" when none."""

    found: list[str] = []
    for match in _SHIPMENT_NO.finditer(str(remark or "")):
        number = f"{match.group(1)}-{match.group(2)}"
        if number not in found:
            found.append(number)
    return "_".join(found[:MAX_SHIPMENT_NOS])


def names_by_shipment(template: str) -> bool:
    """True when a file is identified by its delivery-note number rather than its waybill number."""

    return "{运单号}" not in template and "{发货单号}" in template


def render_file_name(template: str, *, short_name: str, waybill_no: str, kind: str,
                     doc_date: date | datetime | str | None, seq: int, of: int = 1, shipment_no: str = "") -> str:
    """The one renderer of a shared file name: dialog example, list and downloads all use it.

    Several pictures of the same kind for one waybill (or, for a template named by
    {发货单号} only, one delivery note) get ``(n)`` before the extension unless the
    template already carries ``{序号}``. A waybill whose remark has no delivery-note
    number uses its waybill number in place of {发货单号}.
    """

    template = normalize_naming_template(template)
    if isinstance(doc_date, (date, datetime)):
        date_text = doc_date.strftime("%Y%m%d")
    else:
        date_text = re.sub(r"\D", "", str(doc_date or ""))[:8]
    values = {"客户简称": short_name, "运单号": waybill_no, "单据类型": IMAGE_KIND_LABELS[kind],
              "开单日期": date_text, "序号": str(int(seq)), "发货单号": shipment_no or waybill_no}
    name = _TEMPLATE_FIELD.sub(lambda match: _UNSAFE_FILENAME.sub("_", str(values[match.group(1)])), template)
    if int(of) > 1 and "{序号}" not in template:
        stem, dot, extension = name.rpartition(".")
        name = f"{stem}({int(seq)}){dot}{extension}"
    return name


def nas_image_path(platform: str, waybill_no: str, kind: str, content_sha256: str, extension: str,
                   doc_month: str) -> str:
    """Archive path relative to the share folder: by platform, month and waybill, never by customer."""

    if platform not in SHARE_PLATFORMS or kind not in IMAGE_KINDS:
        raise ValueError("invalid image identity")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", waybill_no) or not re.fullmatch(r"[0-9a-f]{64}", content_sha256):
        raise ValueError("invalid image identity")
    if not re.fullmatch(r"\d{4}-\d{2}", doc_month) or extension not in {"jpg", "png"}:
        raise ValueError("invalid image identity")
    return f"{platform}/{doc_month}/{waybill_no}/{kind}_{content_sha256[:16]}.{extension}"
