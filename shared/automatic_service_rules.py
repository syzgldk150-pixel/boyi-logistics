"""Server-side restrictions shared by unattended customer-service connectors.

These checks can only remove permission. They never authorize a reply or a charge.
"""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping

_FINANCE = re.compile(
    r"赔|罚|款|费|补贴|补偿|补差|折扣|减免|保价|价格|单价|定价|改价|调价|核价|报价|扣减|扣除|代收|加收|"
    r"到付|现付|付款|收钱|转账|转帐|金额|定损|付现|退款|理赔|[￥¥$€£]|[0-9零一二三四五六七八九十百千万]\s*元|"
    r"账|结算|垫付|仲裁|责任认定|判责|免单|返现|月结|佣金|保证金|支付|汇钱|"
    r"\b(?:cod|refunds?|payments?|compensation|claims?|penalt(?:y|ies)|prices?|fees?|surcharges?|cash)\b", re.I)
# Split native snake_case / camelCase names. 'feedback', 'code' and 'defined' are not amounts.
_AMOUNT = re.compile(
    r"(?:^|_)(?:amount|money|claim|deduct(?:ion)?|penalty|fine|price|payment|compensation|fee|cod|"
    r"surcharge|refund|freight|topay|balance|commission)(?:_|$)|"
    r"(?:amount|price|fee|money|fund|penalty|fine|surcharge|compensation|payment)$")
_SPLIT = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])|[^a-zA-Z0-9]+")
_ZERO = re.compile(r"0+(?:[.]0+)?")
_INVISIBLE = re.compile(r"[\s\u200b-\u200f\u2060\ufeff]+")
REVIEW = "原站内容缺失、发生变化，或涉及资金、价格、责任认定。已停止自动回复，请人工复核。"


def financial_text(value: str) -> bool:
    text = unicodedata.normalize("NFKC", value)
    return bool(_FINANCE.search(text) or _FINANCE.search(_INVISIBLE.sub("", text)))


def requires_review(value: object, *, depth: int = 0) -> bool:
    """Inspect current detail including replies, notes and structured charge fields."""
    if depth > 12:
        return True
    if isinstance(value, Mapping):
        for key, item in value.items():
            name = _SPLIT.sub("_", str(key)).strip("_").lower()
            if _AMOUNT.search(name) or financial_text(str(key)):
                if not _ZERO.fullmatch(str(item).strip()):
                    return True
            elif requires_review(item, depth=depth + 1):
                return True
        return False
    if isinstance(value, (list, tuple)):
        return any(requires_review(v, depth=depth + 1) for v in value)
    return isinstance(value, str) and financial_text(value)


def automatic_reply_blocked(detail: Mapping, field: str, reply: object) -> bool:
    source = detail.get(field)
    return (not isinstance(source, str) or not source.strip()
            or not isinstance(reply, str) or not reply.strip()
            or requires_review(detail) or financial_text(reply))
