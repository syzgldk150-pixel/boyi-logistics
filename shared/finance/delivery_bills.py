"""财务 · 派件账单（邵阳大祥S站）：纯规则，无环境、无 I/O。

2026-11-24 用户定的口径：

- 账单行＝每日到货表（到货统计，``arrival_stat_*``）里出现过的单（不限原目的站），且在融辉
  “预付款管理 / 结算明细查询”（大祥S站账号）里已有“付派送费”记录（只算融辉已结算的单）。
  按单号查询时，缺到货记录的单按有效“付派送费”的首次结算日和融辉配送方式计费。
- “融辉结算金额”＝该单所有以“付”开头的结算类型之和（融辉付给网点的派件收入：派送费、折让、
  回单服务费、到付/代收手续费、上楼/卸货/清点等增值收入），不算派到付款与罚款；设置里可加例外。
- 应付（给司机）＝派送费（按融辉结算重量分公斤段，每段有自己的起步价（含若干公斤）与超出单价；
  重量正好等于分界时按下一段算；规则按计费日期选版本，2026-11-25 用户定；页面用语 2026-11-26
  改为“起步价／起步价含／超出单价”，存储字段仍是 first_price/first_weight/extra_price）
  ＋增值费。
- 2026-11-26 用户改口径：增值费以融辉结算明细为准，取设置里的“增值费结算类型”（默认“付上楼费收入”
  “付卸货费”“付清点费收入”，算给司机），不再人工按业务手册选；融辉结算金额里其余计入的类型（付派送费除外，如代收
  货款手续费、到付款手续费、等通知放货费、围板箱服务费；以“付派送费”开头的如付派送费折让属于派送费，不算）是“其他收入”，单独一列，不给司机。到货时为免派费方式
  的单先复核融辉当前配送方式，仍属免派费方式才留空派送费。改派单保留首次到货日，按司机规则计费。

计算全部走 ``shared.fee_engine``（与业务手册同一引擎）；金额用 ``Decimal``，存四位、显示两位。
"""

from __future__ import annotations

import datetime as dt
import hashlib
import re
from decimal import Decimal
from typing import Any, Iterable, Mapping, Sequence

from shared.fee_engine import calculate, parse_rule
from shared.finance.db import json_text
from shared.finance.errors import FinanceValidationError
from shared.finance.money import ZERO, InvalidAmountError, MissingAmountError, quantize_storage, to_decimal
from shared.handbook_fee_rules import FeeRuleError

STATION_NAME = "邵阳大祥S站"
SETTLEMENT_ACCOUNT_ID = "ronghui_daxiang_s"
DELIVERY_FEE_TYPE = "付派送费"
COUNTED_PREFIX = "付"
# 到付：融辉把派件网点代收的到付款记成“派到付款”（负数，转给融辉），金额取它的相反数，只显示、不进应付（2026-12-02）。
TO_PAY_TYPE = "派到付款"


def to_pay_from_types(types: Any) -> Decimal:
    """确认时存下的融辉结算分项（``ronghui_detail_json``）里的到付：“派到付款”合计取反，没有为 0（2026-12-03）。"""
    total = Decimal("0")
    for item in types if isinstance(types, list) else ():
        if isinstance(item, Mapping) and item.get("type") == TO_PAY_TYPE:
            total += Decimal(str(item.get("amount") or "0"))
    return -total if total else Decimal("0")
MAX_SPAN_DAYS = 31
MAX_BATCH = 200
MAX_TYPES = 60
MAX_METHODS = 10
DEFAULT_VALUE_ADDED_TYPES = ("付上楼费收入", "付卸货费", "付清点费收入")
DEFAULT_NO_FEE_METHODS = ("自提",)
SETTINGS_FIELDS = ("include_types", "exclude_types", "value_added_types", "no_fee_methods")
MAX_AMOUNT = Decimal("1000000")
ROUNDINGS = {"exact": "按实际重量", "ceil_kg": "不足 1 公斤按 1 公斤"}
RULE_FIELDS = ("effective_from", "segments", "rounding", "note")
SEGMENT_FIELDS = ("from", "first_weight", "first_price", "extra_price")
MAX_SEGMENTS = 20
MAX_CODES = 5000  # 批量上传单号（2026-11-29）：一次最多只看这么多单
_CODE_RE = re.compile(r"^[A-Z0-9-]{1,64}$")
MAX_DRIVER_NAME = 40
MAX_SETTLEMENT_ITEMS = 5000  # 一张司机结算单最多这么多单
MAX_EXTRA_REASON = 200  # 其他增值费原因（2026-12-03）


def _invalid(message: str, code: str = "DELIVERY_BILL_INVALID") -> FinanceValidationError:
    return FinanceValidationError(message, code=code)


def _money(value: Any, label: str, *, allow_negative: bool = False) -> Decimal:
    try:
        amount = to_decimal(value)
    except (MissingAmountError, InvalidAmountError):
        raise _invalid(f"{label}不是有效数字。") from None
    if amount.as_tuple().exponent < -4:
        raise _invalid(f"{label}最多保留 4 位小数。")
    if abs(amount) > MAX_AMOUNT or (amount < 0 and not allow_negative):
        raise _invalid(f"{label}必须在 0 到 {MAX_AMOUNT} 之间。")
    return amount


def _text(amount: Decimal | None) -> str | None:
    return None if amount is None else format(quantize_storage(amount), "f")


def parse_day(value: Any, label: str) -> dt.date:
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    try:
        text = str(value or "").strip()
        if len(text) != 10:
            raise ValueError(text)
        return dt.date.fromisoformat(text)
    except ValueError:
        raise _invalid(f"{label}格式应为 YYYY-MM-DD。") from None


def bill_range(start: Any, end: Any) -> tuple[dt.date, dt.date]:
    first, last = parse_day(start, "开始日期"), parse_day(end, "结束日期")
    if last < first:
        raise _invalid("结束日期不能早于开始日期。")
    if (last - first).days + 1 > MAX_SPAN_DAYS:
        raise _invalid(f"一次最多查询 {MAX_SPAN_DAYS} 天到货表，请缩短日期范围。")
    return first, last


def parse_codes(value: Any, *, max_codes: int | None = MAX_CODES) -> list[str] | None:
    """批量上传的单号清单：去空白、转大写、去重保持顺序；None/空列表表示不限单号。"""
    if value is None:
        return None
    if not isinstance(value, list):
        raise _invalid("单号清单无效。")
    codes: list[str] = []
    seen: set[str] = set()
    for item in value:
        code = str(item if item is not None else "").strip().upper()
        if not code:
            continue
        if not isinstance(item, (str, int)) or isinstance(item, bool) or not _CODE_RE.fullmatch(code) or not any(ch.isalnum() for ch in code):
            raise _invalid(f"单号“{code[:40]}”无效，只能是字母、数字和连字符。")
        if code not in seen:
            seen.add(code)
            codes.append(code)
    if max_codes is not None and len(codes) > max_codes:
        raise _invalid(f"一次最多上传 {max_codes} 个单号，当前 {len(codes)} 个。")
    return codes or None


# -- 设置 ------------------------------------------------------------------------------------

def parse_extra_fee(payload: Any) -> tuple[Decimal, str]:
    """其他增值费（2026-12-03 用户定）：人工录入，金额 0 或正数，大于 0 时必须写原因；0 时原因清空。"""
    if not isinstance(payload, Mapping) or set(payload) - {"amount", "reason"}:
        raise _invalid("其他增值费内容无效。")
    raw = payload.get("amount")
    amount = ZERO if raw in (None, "") else _money(raw, "其他增值费")
    reason = payload.get("reason")
    if reason is not None and not isinstance(reason, str):
        raise _invalid("其他增值费原因无效。")
    reason = " ".join((reason or "").split())
    if len(reason) > MAX_EXTRA_REASON:
        raise _invalid(f"其他增值费原因不能超过 {MAX_EXTRA_REASON} 个字。")
    if amount > 0 and not reason:
        raise _invalid("填了其他增值费，请写明原因。", code="DELIVERY_EXTRA_FEE_REASON_REQUIRED")
    return quantize_storage(amount), (reason if amount > 0 else "")


def parse_driver_name(value: Any) -> str:
    """司机名字（2026-12-01 只登记名字）：去掉首尾空白，1–40 个字，不能有换行等控制字符。"""
    name = value.strip() if isinstance(value, str) else ""
    if not name:
        raise _invalid("请填写司机名字。", "DELIVERY_DRIVER_INVALID")
    if len(name) > MAX_DRIVER_NAME or any(ord(char) < 32 or ord(char) == 127 for char in name):
        raise _invalid(f"司机名字最多 {MAX_DRIVER_NAME} 个字，不能有换行。", "DELIVERY_DRIVER_INVALID")
    return name


def parse_driver_id(value: Any, *, allow_none: bool = False) -> int | None:
    if value is None and allow_none:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise _invalid("司机无效。", "DELIVERY_DRIVER_INVALID")
    text = str(value).strip()
    if not text.isdigit() or not 1 <= len(text) <= 18 or int(text) < 1:
        raise _invalid("司机无效。", "DELIVERY_DRIVER_INVALID")
    return int(text)


def type_counted(kind: str, include: Iterable[str], exclude: Iterable[str]) -> bool:
    if kind in set(exclude):
        return False
    return kind in set(include) or kind.startswith(COUNTED_PREFIX)


def _type_list(value: Any, label: str, *, limit: int = MAX_TYPES, what: str = "结算类型") -> list[str]:
    if not isinstance(value, list) or len(value) > limit:
        raise _invalid(f"{label}格式无效。")
    items = []
    for item in value:
        if not isinstance(item, str) or not 0 < len(item.strip()) <= 60:
            raise _invalid(f"{label}里有无效的{what}。")
        items.append(item.strip())
    return list(dict.fromkeys(items))


def parse_settings(payload: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, Mapping) or set(payload) - set(SETTINGS_FIELDS):
        raise _invalid("设置内容无效。")
    include = _type_list(payload.get("include_types", []), "额外计入的结算类型")
    exclude = _type_list(payload.get("exclude_types", []), "不计入的结算类型")
    if set(include) & set(exclude):
        raise _invalid("同一个结算类型不能既计入又不计入。")
    value_added_types = _type_list(payload.get("value_added_types", list(DEFAULT_VALUE_ADDED_TYPES)), "增值费结算类型")
    if any(kind.startswith(DELIVERY_FEE_TYPE) for kind in value_added_types):
        raise _invalid(f"以“{DELIVERY_FEE_TYPE}”开头的结算类型属于派送费，不能设为增值费。")
    if set(value_added_types) & set(exclude):
        raise _invalid("增值费结算类型不能同时设为不计入。")
    methods = _type_list(payload.get("no_fee_methods", list(DEFAULT_NO_FEE_METHODS)), "不算派送费的配送方式",
                         limit=MAX_METHODS, what="配送方式")
    return {"include_types": include, "exclude_types": exclude,
            "value_added_types": value_added_types, "no_fee_methods": methods}


# -- 融辉结算明细 ----------------------------------------------------------------------------

# -- 规则里勾选的增值费（2026-12-04 用户定） --------------------------------------------------
# 每版派送费规则从业务手册“计算规则”里勾选算给司机的增值费，每项对应一个融辉结算类型，金额仍取融辉结算明细。
# None＝沿用设置里的“增值费结算类型”（2026-12-04 前的规则）；[]＝这一版不算增值费。
MAX_VALUE_ADDED_FEES = 30
VALUE_ADDED_FIELDS = ("fee_kind", "fee_name", "ronghui_type")


def parse_value_added(value: Any) -> list[dict[str, str]] | None:
    if value is None:
        return None
    if not isinstance(value, list) or len(value) > MAX_VALUE_ADDED_FEES:
        raise _invalid(f"勾选的增值费无效（最多 {MAX_VALUE_ADDED_FEES} 项）。")
    result: list[dict[str, str]] = []
    kinds: set[str] = set()
    for item in value:
        if not isinstance(item, Mapping) or set(item) - set(VALUE_ADDED_FIELDS):
            raise _invalid("勾选的增值费无效。")
        fee_kind, fee_name, kind = (str(item.get(key) or "").strip() for key in VALUE_ADDED_FIELDS)
        if not fee_kind or len(fee_kind) > 64 or not fee_name or len(fee_name) > 40:
            raise _invalid("勾选的增值费缺少业务手册里的费用。")
        if not kind:
            raise _invalid(f"“{fee_name}”还没选对应的融辉结算类型。")
        if len(kind) > 60:
            raise _invalid(f"“{fee_name}”对应的融辉结算类型太长。")
        if kind.startswith(DELIVERY_FEE_TYPE):
            raise _invalid(f"“{fee_name}”不能对应“{kind}”：以“付派送费”开头的类型算派送费。")
        if fee_kind in kinds:
            raise _invalid(f"“{fee_name}”勾选了两次。")
        # 2026-12-06 用户定：几项费用可以对同一个融辉结算类型（开箱清点、码放都是“付清点费收入”），钱只算一次。
        kinds.add(fee_kind)
        result.append({"fee_kind": fee_kind, "fee_name": fee_name, "ronghui_type": kind})
    return result


def value_added_types_for(rule: Mapping[str, Any] | None, settings: Mapping[str, Any]) -> list[str]:
    """这单算给司机的增值费结算类型：适用规则勾选了就按规则，否则按设置。"""
    chosen = None if rule is None else rule.get("value_added")
    if chosen is None:
        return list(settings["value_added_types"])
    return list(dict.fromkeys(item["ronghui_type"] for item in chosen))


def value_added_groups(chosen: Iterable[Mapping[str, Any]]) -> str:
    """“开箱清点/码放（付清点费收入）、上楼费（付上楼费收入）”：对同一个结算类型的费用合在一起写。"""
    groups: dict[str, list[str]] = {}
    for item in chosen:
        groups.setdefault(item["ronghui_type"], []).append(item["fee_name"])
    return "、".join(f"{'/'.join(names)}（{kind}）" for kind, names in groups.items())


def value_added_basis(rule: Mapping[str, Any] | None) -> str:
    chosen = None if rule is None else rule.get("value_added")
    if chosen is None:
        return "增值费按设置里的“增值费结算类型”算。"
    if not chosen:
        return f"增值费按派送费规则（{rule['effective_from']} 起执行）：这一版没有勾选增值费，不算。"
    return f"增值费按派送费规则（{rule['effective_from']} 起执行）勾选的：{value_added_groups(chosen)}。"


def settlement_entries(rows: Iterable[Any]) -> dict[str, list[dict[str, Any]]]:
    """按运单号分组的融辉结算明细行；不挂运单的（系统费、充值等）不进派件账单，已删除的不算。"""
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        if not isinstance(row, Mapping):
            raise _invalid("融辉结算明细格式与核实时不一致。", "DELIVERY_SETTLEMENT_INVALID")
        code = str(row.get("BILL_CODE") or "").strip().upper()
        if not code:
            continue
        deleted = str(row.get("BL_DEL") or "").strip()
        if deleted == "是":
            continue
        if deleted not in {"否", ""} or "BALANCE_TYPE" not in row or "BALANCE_CUR_MONEY" not in row:
            raise _invalid("融辉结算明细缺少结算类型、金额或删除状态，页面可能已变化。", "DELIVERY_SETTLEMENT_INVALID")
        kind = str(row.get("BALANCE_TYPE") or "").strip()
        if not kind:
            raise _invalid(f"融辉结算明细里运单 {code} 有一行没有结算类型。", "DELIVERY_SETTLEMENT_INVALID")
        try:
            amount = to_decimal(row.get("BALANCE_CUR_MONEY"))
        except (MissingAmountError, InvalidAmountError):
            raise _invalid(f"融辉结算明细里运单 {code} 的金额无效。", "DELIVERY_SETTLEMENT_INVALID") from None
        try:
            stamp = dt.datetime.fromisoformat(str(row.get("BALANCE_DATE") or "").strip())
            day = stamp.date().isoformat() if stamp.year >= 1000 else ""
        except ValueError:
            day = ""
        grouped.setdefault(code, []).append({
            "type": kind, "amount": amount, "date": day,
            "weight": row.get("SETTLEMENT_WEIGHT"), "pieces": row.get("PIECE_NUMBER"),
            "remark": str(row.get("REMARK") or "").strip()[:200],
        })
    return grouped


def _first_fee_day(fees: Sequence[Mapping[str, Any]]) -> str:
    """补结不改变计费日期。日期已规范为 ISO 日或空串，任一无效时无法确定首日。"""
    return min((entry["date"] for entry in fees), default="")


def method_check_codes(codes: Sequence[str], arrivals: Mapping[str, Any], settings: Mapping[str, Any]) -> list[str]:
    """缺到货记录或到货时免派费的单需核对融辉现行配送方式。平台只对已付派费的单查询详情。"""
    known = set(arrivals["known"])
    exempt = set(settings["no_fee_methods"])
    recheck = set()
    for row in arrivals["arrivals"]:
        code = row["tracking_number"]
        known.add(code)
        if row.get("delivery_method") in exempt:
            recheck.add(code)
    return [code for code in codes if code not in known or code in recheck]


def _verified_method(detail: Mapping[str, str] | None) -> tuple[str, str]:
    if isinstance(detail, Mapping):
        if detail.get("error"):
            return "", detail["error"]
        method = detail.get("delivery_method")
        if isinstance(method, str) and method.strip():
            return method.strip(), ""
    return "", "融辉配送方式缺失，请重新查询。"


def historical_pricing(
    codes: Sequence[str], known: set[str], settlements: Mapping[str, Sequence[Mapping[str, Any]]],
    methods: Mapping[str, Mapping[str, str]],
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """只为明确查询的缺单构造计费依据，不写到货统计，不把其他收支日期当成派费日期。"""
    pricing, errors = [], {}
    for code in codes:
        if code in known:
            continue
        fees = [entry for entry in settlements.get(code, ()) if entry["type"] == DELIVERY_FEE_TYPE]
        if not fees:
            continue
        try:
            day = parse_day(_first_fee_day(fees), "“付派送费”结算日期")
        except FinanceValidationError:
            errors[code] = "融辉“付派送费”的结算日期缺失或无效。"
            continue
        method, error = _verified_method(methods.get(code))
        if error:
            errors[code] = error
            continue
        pricing.append({"tracking_number": code, "arrival_date": day.isoformat(), "date_source": "settlement",
                        "delivery_method": method})
    return pricing, errors


def _part(kind: str, value_added_types: Iterable[str]) -> str:
    """计入的结算类型属于哪一部分：派送费、增值费（给司机）或其他收入。

    以“付派送费”开头的（付派送费、付派送费折让等）都属于派送费：折让是融辉对派送费本身的调整
    （如自提件原派费 39、折让 −19.5、实际 19.5），已算在融辉结算金额里，不是其他收入（2026-11-26 用户定）。
    """
    if kind.startswith(DELIVERY_FEE_TYPE):
        return "delivery"
    return "value_added" if kind in set(value_added_types) else "other"


def summarize_settlement(entries: Sequence[Mapping[str, Any]], include: Iterable[str],
                         exclude: Iterable[str], value_added_types: Iterable[str] = DEFAULT_VALUE_ADDED_TYPES) -> dict[str, Any]:
    """一单的融辉结算：计入的合计及其中的增值费、其他收入，按结算类型的分项、是否已结算派送费、结算重量与件数。"""
    include, exclude, value_added_types = list(include), list(exclude), list(value_added_types)
    types: dict[str, dict[str, Any]] = {}
    remarks: dict[str, list[str]] = {}  # 融辉每笔的备注（如“拆托费”“码放费”），只给人看，不参与计算、不存库
    for entry in entries:
        counted = type_counted(entry["type"], include, exclude)
        item = types.setdefault(entry["type"], {"type": entry["type"], "amount": ZERO, "count": 0, "date": "",
                                                "counted": counted,
                                                "part": _part(entry["type"], value_added_types) if counted else ""})
        item["amount"] += entry["amount"]
        item["count"] += 1
        item["date"] = max(item["date"], entry["date"])
        remark = entry.get("remark") or ""
        if remark and remark not in remarks.setdefault(entry["type"], []):
            remarks[entry["type"]].append(remark)
    counted_items = [item for item in types.values() if item["counted"]]
    total = sum((item["amount"] for item in counted_items), ZERO)
    value_added_total = sum((item["amount"] for item in counted_items if item["part"] == "value_added"), ZERO)
    other_total = sum((item["amount"] for item in counted_items if item["part"] == "other"), ZERO)
    fee_rows = [entry for entry in entries if entry["type"] == DELIVERY_FEE_TYPE]
    to_pay_rows = [entry for entry in entries if entry["type"] == TO_PAY_TYPE]
    to_pay = -sum((entry["amount"] for entry in to_pay_rows), ZERO) if to_pay_rows else None
    problems: list[str] = []
    weight = pieces = None
    weight_missing = False
    if fee_rows:
        # 同票各笔金额已按类型相加。重量、件数是整票数据，不能随补结累加或任选一笔。
        try:
            weights = {to_decimal(row["weight"]) for row in fee_rows}
        except (MissingAmountError, InvalidAmountError):
            weights = set()
        if not weights or min(weights) < 0:
            weight_missing = True
        elif len(weights) > 1:
            problems.append("融辉多笔“付派送费”的结算重量不一致，请核对。")
        else:
            weight, = weights
        try:
            counts = {int(str(row["pieces"]).strip()) for row in fee_rows}
            if len(counts) == 1:
                pieces, = counts
        except (TypeError, ValueError):
            pieces = None
    return {
        "amount": total, "value_added": value_added_total, "other_income": other_total, "to_pay": to_pay,
        "settled": bool(fee_rows), "settled_on": _first_fee_day(fee_rows),
        "settlement_weight": weight, "weight_missing": weight_missing, "pieces": pieces, "problems": problems,
        "remarks": remarks,
        "types": sorted(({**item, "amount": item["amount"]} for item in types.values()),
                        key=lambda item: (not item["counted"], item["type"] != DELIVERY_FEE_TYPE, item["type"])),
    }


# -- 派送费规则 ------------------------------------------------------------------------------

def _fmt(number: Decimal) -> str:
    text = format(number.normalize(), "f")
    return text if text not in {"-0", ""} else "0"


def _segment_node(segment: Mapping[str, Decimal], rounding: str) -> dict[str, Any]:
    over: dict[str, Any] = {"excess": "settlement_weight", "over": _fmt(segment["first_weight"])}
    of = {"ceil": over, "per": "1"} if rounding == "ceil_kg" else over
    return {"type": "sum", "items": [
        {"type": "fixed", "label": f"起步价（含 {_fmt(segment['first_weight'])} 公斤）", "amount": _fmt(segment["first_price"])},
        {"type": "rate", "label": f"超出 {_fmt(segment['first_weight'])} 公斤的部分", "rate": _fmt(segment["extra_price"]),
         "unit": "元/kg", "of": of},
    ]}


def delivery_rule_content(segments: Sequence[Mapping[str, Decimal]], rounding: str) -> dict[str, Any]:
    """公斤段表 → ``shared.fee_engine`` 规则内容：按结算重量分档（起点含、终点不含，正好等于分界按下一段），
    每档＝该段起步价＋超过“起步价含”重量的部分 × 该段超出单价。"""
    tiers = []
    for index, segment in enumerate(segments):
        tier: dict[str, Any] = {"over": _fmt(segment["from"]), "then": _segment_node(segment, rounding)}
        if index + 1 < len(segments):
            tier["up_to"] = _fmt(segments[index + 1]["from"])
        tiers.append(tier)
    return {
        "schema": 1,
        "params": [{"key": "settlement_weight", "label": "结算重量", "type": "number", "unit": "kg", "min": "0",
                    "prefill": "settlement_weight"}],
        "formula": {"type": "tiers", "label": "派送费", "by": "settlement_weight", "closed": "left", "tiers": tiers},
    }


def parse_segments(value: Any) -> list[dict[str, Decimal]]:
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_SEGMENTS:
        raise _invalid(f"公斤段要有 1 到 {MAX_SEGMENTS} 段。")
    segments: list[dict[str, Decimal]] = []
    for index, item in enumerate(value, 1):
        if not isinstance(item, Mapping) or set(item) != set(SEGMENT_FIELDS):
            raise _invalid(f"第 {index} 段的内容不完整。")
        label = f"第 {index} 段"
        # 页面上每段填“到多少公斤”，第 N 段的起点就是第 N−1 段的“到”，错误按页面上填的位置说。
        segment = {"from": _money(item["from"], f"第 {index - 1} 段的“到”" if index > 1 else "第 1 段的起点"),
                   "first_weight": _money(item["first_weight"], f"{label}的“起步价含”"),
                   "first_price": _money(item["first_price"], f"{label}的起步价"),
                   "extra_price": _money(item["extra_price"], f"{label}的超出单价")}
        if index == 1 and segment["from"] != 0:
            raise _invalid("第 1 段必须从 0 公斤起。")
        if segments and segment["from"] <= segments[-1]["from"]:
            raise _invalid(f"第 {index - 1} 段的“到”必须大于这一段的起点 {_fmt(segments[-1]['from'])} 公斤。")
        segments.append(segment)
    return segments


def parse_rule_form(form: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(form, Mapping) or set(form) - set(RULE_FIELDS):
        raise _invalid("派送费规则内容无效。")
    effective = parse_day(form.get("effective_from"), "执行日期")
    segments = parse_segments(form.get("segments"))
    rounding = form.get("rounding")
    if rounding not in ROUNDINGS:
        raise _invalid("超出部分零头的算法无效。")
    note = form.get("note")
    if note is not None and (not isinstance(note, str) or len(note.strip()) > 200):
        raise _invalid("备注不能超过 200 个字符。")
    content = delivery_rule_content(segments, rounding)
    try:
        parse_rule(content)
    except FeeRuleError as exc:  # pragma: no cover - the form only produces valid content
        raise _invalid(exc.message) from None
    return {"effective_from": effective, "segments": segments, "rounding": rounding,
            "note": (note or "").strip() or None, "content": content}


def segments_text(segments: Sequence[Mapping[str, Any]]) -> list[dict[str, str]]:
    """存储用：公斤段的数字一律存成文本（不经浮点）。"""
    return [{key: _fmt(Decimal(str(segment[key]))) for key in SEGMENT_FIELDS} for segment in segments]


def describe_rule(rule: Mapping[str, Any]) -> str:
    segments = rule["segments"]
    parts = []
    for index, segment in enumerate(segments):
        low = _fmt(Decimal(str(segment["from"])))
        span = (f"{low}–{_fmt(Decimal(str(segments[index + 1]['from'])))} 公斤" if index + 1 < len(segments)
                else f"{low} 公斤以上")
        parts.append(f"{span}：起步价 {_fmt(Decimal(str(segment['first_price'])))} 元"
                     f"（含 {_fmt(Decimal(str(segment['first_weight'])))} 公斤），"
                     f"超出每公斤 {_fmt(Decimal(str(segment['extra_price'])))} 元")
    return "；".join(parts) + f"；超出部分{ROUNDINGS[rule['rounding']]}；正好在分界按下一段算"


def segment_examples(rule: Mapping[str, Any]) -> list[list[dict[str, str]]]:
    """每段的示例金额：段起点、到下一段前 1 公斤（最后一段只给起点）。

    设置人不用试算就能看出每段收多少、分界前后怎么变；金额用规则本身（``content``）算，与账单同一引擎。
    """

    segments = rule["segments"]
    examples: list[list[dict[str, str]]] = []
    for index, segment in enumerate(segments):
        low = Decimal(str(segment["from"]))
        points = [low]
        if index + 1 < len(segments):
            high = Decimal(str(segments[index + 1]["from"])) - 1
            if high > low:
                points.append(high)
        examples.append([{"weight": _fmt(point), "amount": format(delivery_fee(rule, point)[0], "f")}
                         for point in points])
    return examples


def select_delivery_rule(rules: Iterable[Mapping[str, Any]], day: dt.date,
                         driver_id: int | None = None) -> Mapping[str, Any] | None:
    """在用的规则里执行日期不晚于 ``day`` 的最新一版（同一执行日期只能有一版在用，由数据库保证）。

    2026-12-01：每个司机可以单独设一套规则；这单分给了司机且司机有执行日期不晚于 ``day`` 的在用版本，
    就用司机的，否则用默认规则（``driver_id`` 为空的那套）。"""
    rules = list(rules)

    def latest(scope: int | None) -> Mapping[str, Any] | None:
        candidates = [rule for rule in rules if rule["status"] == "active" and rule.get("driver_id") == scope
                      and parse_day(rule["effective_from"], "执行日期") <= day]
        return max(candidates, key=lambda rule: parse_day(rule["effective_from"], "执行日期")) if candidates else None

    return (latest(driver_id) if driver_id is not None else None) or latest(None)


def delivery_fee(rule: Mapping[str, Any], weight: Decimal) -> tuple[Decimal, list[str]]:
    content = rule["content"]
    try:
        outcome = calculate(parse_rule(content), {"settlement_weight": _fmt(weight)})
    except FeeRuleError as exc:
        raise _invalid(f"派送费规则无法计算：{exc.message}") from None
    if outcome.outcome != "AMOUNT" or outcome.amount is None:
        raise _invalid(f"派送费规则没有给出金额：{outcome.reason}")
    return outcome.amount, list(outcome.steps)


# -- 组账单 ----------------------------------------------------------------------------------

def fingerprint(row: Mapping[str, Any]) -> str:
    keys = ("tracking_number", "arrival_date", "date_source", "delivery_method", "ronghui_amount", "settlement_weight", "pieces",
            "delivery_rule_id", "delivery_fee", "value_added_total", "extra_fee", "other_income", "item_revision",
            "status", "driver_id", "settlement_id", "value_added_rule_id", "value_added_rule_revision")
    return hashlib.sha256(json_text({key: row.get(key) for key in keys}).encode("utf-8")).hexdigest()


# 刷新金额时比较的项（2026-12-03）：这些都和确认时记下的一样就不重写。
REFRESH_COMPARED = ("arrival_date", "date_source", "settlement_weight", "pieces", "delivery_rule_id", "delivery_fee",
                    "value_added_total", "payable_total")


def as_unconfirmed(items: Mapping[str, Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """把已确认的记录当作没确认（司机、其他增值费、版本照旧），用来按融辉最新数据和当前规则重算。"""
    return {code: ({**item, "status": "open"} if item.get("status") == "confirmed" else dict(item))
            for code, item in items.items()}


def refresh_plan(codes: Sequence[str], current: Sequence[Mapping[str, Any]],
                 fresh: Sequence[Mapping[str, Any]], *,
                 saved_items: Mapping[str, Mapping[str, Any]]) -> tuple[list[Mapping[str, Any]], list[dict[str, Any]]]:
    """刷新金额（2026-12-03 用户：先保存了，后来补申请的增值费要能刷新补上；定为全部按最新重算）。

    ``current`` 是本次账单行（已确认的单显示确认时记下的金额），``fresh`` 是同一批数据把已确认单当作
    没确认重算的行。返回要重新确认的行和每单结果：只处理已确认、没进结算单、能确认且金额有变化的单。"""
    now = {row["tracking_number"]: row for row in current}
    again = {row["tracking_number"]: row for row in fresh}
    writes: list[Mapping[str, Any]] = []
    results: list[dict[str, Any]] = []
    for code in codes:
        row = now.get(code)
        if row is None:
            results.append({"tracking_number": code, "outcome": "skipped",
                            "message": "不在账单里，请核对融辉结算及计费依据。"})
        elif row.get("status") != "confirmed":
            results.append({"tracking_number": code, "outcome": "skipped", "message": "还没确认，显示的已是最新金额。"})
        elif row.get("settlement_id") is not None:
            results.append({"tracking_number": code, "outcome": "skipped",
                            "message": f"已在司机结算单 #{row['settlement_id']} 里，不能刷新；要改请先作废那张结算单。"})
        elif row.get("entry_source") == "manual" or row.get("driver_edited"):
            results.append({"tracking_number": code, "outcome": "skipped", "message": "手工单或已手改，保留人工核对的金额。"})
        elif not again[code].get("can_confirm"):
            reason = "；".join(again[code].get("problems") or ()) or "按最新数据现在不能确认。"
            results.append({"tracking_number": code, "outcome": "failed", "message": f"没有刷新：{reason}"})
        # 两次组账都用融辉最新流水。派费和其他费用可能一增一减，须核对确认时保存的分项。
        elif code not in saved_items or saved_items[code]["revision"] != row["item_revision"]:
            results.append({"tracking_number": code, "outcome": "failed", "message": "确认记录已变化，请重新查询后再刷新。"})
        elif (row["confirmed_ronghui_amount"] == again[code]["ronghui_amount"]
              and all(row.get(key) == again[code].get(key) for key in REFRESH_COMPARED)
              and saved_items[code]["ronghui_types"] == again[code]["ronghui_types"]):
            results.append({"tracking_number": code, "outcome": "unchanged", "message": "金额没有变化。"})
        else:
            writes.append(again[code])
            results.append({"tracking_number": code, "outcome": "refresh",
                            "before": {key: row.get(key) for key in ("delivery_fee", "value_added_total", "payable_total")},
                            "after": {key: again[code].get(key)
                                      for key in ("delivery_fee", "value_added_total", "payable_total")}})
    return writes, results


def _type_view(types: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    return [{"type": item["type"], "amount": _text(item["amount"]), "count": item["count"], "date": item["date"],
             "counted": item["counted"], "part": item.get("part", "")} for item in types]


def ronghui_fee_fields(types: Sequence[Mapping[str, Any]] | None) -> dict[str, Any]:
    """实时查询和草稿快照均按已分组的“付派送费”取网点派费，折让等留在分项。"""
    if types is None:
        return {"ronghui_types": None, "ronghui_delivery_fee": None}
    details = _type_view(types)
    fees = [part["amount"] for part in details if part["type"] == DELIVERY_FEE_TYPE]
    if len(fees) > 1:
        raise _invalid("融辉结算分项中“付派送费”分组重复，请核对。", "DELIVERY_SETTLEMENT_INVALID")
    return {"ronghui_types": details, "ronghui_delivery_fee": fees[0] if fees else None}


def manual_pricing_rows(*, codes, arrivals, settlements, settings, items, drivers):
    """只查实际结算，不加载司机规则。没有可信日期时留给经办人核实，不采用扫码日。"""
    arrival_days = {row["tracking_number"]: parse_day(row["arrival_date"], "到货日期").isoformat()
                    for row in arrivals}
    rows = []
    for code in codes:
        item = items.get(code, {})
        summary = summarize_settlement(settlements.get(code, ()), settings["include_types"],
                                       settings["exclude_types"], settings["value_added_types"])
        day = arrival_days.get(code) or summary["settled_on"] or None
        source = ("arrival" if code in arrival_days else "settlement") if day else None
        messages = list(summary["problems"])
        if not summary["settled"]:
            messages.append("融辉暂无付派送费。")
        if not day:
            messages.append("计费日期待填。")
        rows.append({
            "tracking_number": code, "arrival_date": day, "date_source": source,
            "settlement_weight": _text(summary["settlement_weight"]), "pieces": summary["pieces"],
            "ronghui_amount": _text(summary["amount"]) if summary["settled"] else None,
            **ronghui_fee_fields(summary["types"]), "to_pay_amount": _text(summary["to_pay"]),
            "driver_id": item.get("driver_id"), "driver_name": drivers.get(item.get("driver_id")),
            "settlement_id": item.get("settlement_id"), "draft_id": item.get("draft_id"),
            "draft_name": item.get("draft_name"), "item_revision": item.get("revision"),
            "entry_source": "manual", "status": "pending", "delivery_fee": None, "value_added_total": None,
            "extra_fee": "0.0000", "payable_total": None, "problems": messages,
        })
    return rows


def build_bill(*, arrivals: Sequence[Mapping[str, Any]],
               settlements: Mapping[str, Sequence[Mapping[str, Any]]], known_arrivals: Iterable[str],
               missing_dates: Sequence[str], settings: Mapping[str, Any], rules: Sequence[Mapping[str, Any]],
               items: Mapping[str, Mapping[str, Any]], codes: Sequence[str] | None = None,
               drivers: Mapping[int, str] | None = None, preview_driver_id: int | None = None,
               delivery_methods: Mapping[str, Mapping[str, str]] | None = None) -> dict[str, Any]:
    """账单行与汇总。``arrivals`` 是日期范围内第一次出现在每日到货表的单（已去重）；
    ``known_arrivals`` 是融辉已结算单号里在每日到货表任何日期出现过的；``items`` 是已保存的记录。
    ``codes``（批量上传的单号）给了就只看这些单：账单行、未结算、到货表缺单和汇总都只算清单里的，
    清单里没进任何一类的单列在 ``codes.absent`` 并写明原因。``drivers`` 是司机编号到名字（2026-12-01 分给司机），
    没确认的单按所分司机的派送费规则算（司机没单独设就用默认规则）。"""
    wanted = set(codes) if codes else None
    if wanted is not None:
        arrivals = [item for item in arrivals if item["tracking_number"] in wanted]
        settlements = {code: entries for code, entries in settlements.items() if code in wanted}
    arrival_codes = {item["tracking_number"] for item in arrivals}
    known = set(known_arrivals) | arrival_codes
    historical, errors = historical_pricing(codes or (), known, settlements, delivery_methods or {})
    pricing = [*arrivals, *historical]
    include, exclude = settings["include_types"], settings["exclude_types"]
    value_added_types, no_fee_methods = settings["value_added_types"], set(settings["no_fee_methods"])
    rows, unsettled = [], []
    totals = {key: ZERO for key in ("ronghui", "delivery", "value_added", "extra", "other_income", "payable", "to_pay")}
    to_pay_count = 0
    counts = {"confirmed": 0, "pending": 0, "blocked": 0}
    # 有上传单号时按上传顺序排（2026-11-29 用户要求），否则按到货表日期、单号。
    order = {code: index for index, code in enumerate(codes or ())}
    sort_key = ((lambda item: order[item["tracking_number"]]) if wanted is not None
                else (lambda item: (str(item["arrival_date"]), item["tracking_number"])))
    for arrival in sorted(pricing, key=sort_key):
        code = arrival["tracking_number"]
        item = items.get(code) or {}
        confirmed = item.get("status") == "confirmed"
        source = arrival.get("date_source", "arrival")
        day = parse_day(arrival["arrival_date"], "计费日期")
        # 已确认的日期与金额一起保留。显式刷新用 as_unconfirmed 按最新实际来源重新计算。
        if confirmed and item.get("arrival_date"):
            day = parse_day(item["arrival_date"], "确认计费日期")
            source = item.get("date_source") or ("manual" if item.get("entry_source") == "manual" else "arrival")
        driver_id = item.get("driver_id")
        # 适用的派送费规则也决定哪些结算类型算增值费（2026-12-04）；自提单不算派送费，但增值费照样按它分。
        # 扫码预览只改变待分配单的计价范围，真实归属留给分配和确认时校验。
        pricing_driver = driver_id
        if driver_id is None and item.get("status") != "confirmed" and item.get("settlement_id") is None:
            pricing_driver = preview_driver_id
        manual = item.get("entry_source") == "manual"
        rule = None if manual else select_delivery_rule(rules, day, pricing_driver)
        summary = summarize_settlement(settlements.get(code, ()), include, exclude,
                                       value_added_types_for(rule, settings))
        method = arrival.get("delivery_method") or ""
        base = {"tracking_number": code, "arrival_date": day.isoformat(), "goods_name": arrival.get("goods_name") or "",
                "delivery_method": method, "package_type": arrival.get("package_type") or ""}
        if not summary["settled"]:
            # 日期查询只提醒本站原定到货的待结算单。明确上传/扫描的单号始终给出核对结果。
            if wanted is not None or arrival.get("destination_station", STATION_NAME) == STATION_NAME:
                unsettled.append({**base, "types": _type_view(summary["types"])})
            continue
        base["date_source"] = source
        problems = list(summary["problems"])
        # 到货日仍决定规则版本。开单自提后来改派的，以同票融辉详情确定当前配送方式。
        original_method = method
        method_error = ""
        if code in arrival_codes and method in no_fee_methods and not manual and not item.get("driver_edited"):
            method, method_error = _verified_method((delivery_methods or {}).get(code))
            base["delivery_method"] = method
            if method_error:
                problems.append(method_error)
        no_fee = method in no_fee_methods
        # 其他增值费（2026-12-03）：人工录入、默认 0，算进应付；确认时随确认记下的应付一起锁定。
        extra = Decimal(str(item.get("extra_fee") or "0"))
        if confirmed:
            fee = None if item.get("delivery_fee") is None else Decimal(str(item["delivery_fee"]))
            rule_id = item.get("delivery_rule_id")
            if fee is not None:
                no_fee = False
            elif method and original_method != method and not no_fee:
                problems.append(f"融辉已改为“{method}”，确认时未计派送费，请核对已确认金额。")
            steps = list(item.get("delivery_steps") or [])
            value_total = Decimal(str(item.get("value_added_total") or "0"))
            payable = Decimal(str(item["payable_total"]))
            if item.get("entry_source") == "manual" or item.get("driver_edited"):
                summary["settlement_weight"] = (None if item.get("settlement_weight") is None
                                                else Decimal(str(item["settlement_weight"])))
                if item.get("driver_to_pay") is not None:
                    summary["to_pay"] = Decimal(str(item["driver_to_pay"]))
                steps = ["司机结算行已由人工核对，派送费取保存金额。"]
                no_fee = fee is None
            if manual:
                if item.get("ronghui_amount") is None:
                    problems.append("这单已有手工结算行，融辉现已结算，请核对原单，勿重复结算。")
                elif Decimal(str(item["ronghui_amount"])) != summary["amount"]:
                    problems.append("融辉实结金额已变化，请在财务核对，司机手填费用保持不变。")
            else:
                confirmed_amount = to_decimal(item["ronghui_amount"])
                base["confirmed_ronghui_amount"] = _text(confirmed_amount)
                if confirmed_amount != summary["amount"]:
                    problems.append(f"融辉结算金额与确认时（{base['confirmed_ronghui_amount']}）不同，请核对。")
            ready = True
        elif manual:
            fee = None if item.get("delivery_fee") is None else Decimal(str(item["delivery_fee"]))
            value_total = None if item.get("value_added_total") is None else Decimal(str(item["value_added_total"]))
            rule_id = payable = None
            ready = no_fee = False
            steps = ["人工填费，不套用派送费规则。"]
            problems.append("手工单待填，请在司机结算中核对计费日期、派送费和增值费。")
        else:
            fee = rule_id = None
            steps: list[str] = []
            value_total = summary["value_added"]
            if method_error:
                ready = False
            elif no_fee:
                steps = [f"配送方式为“{method}”，不算派送费。"]
                ready = True
            else:
                if summary["weight_missing"]:
                    problems.append("融辉结算明细缺少结算重量，不能算派送费。")
                if rule is None:
                    problems.append("计费日期没有适用的派送费规则，请先设置派送费规则。")
                elif summary["settlement_weight"] is not None:
                    fee, steps = delivery_fee(rule, summary["settlement_weight"])
                    rule_id = rule["id"]
                    if rule.get("driver_id") is not None:
                        name = (drivers or {}).get(rule["driver_id"]) or f"#{rule['driver_id']}"
                        steps.insert(0, f"用司机“{name}”单独的派送费规则（{rule['effective_from']} 起执行）。")
                ready = fee is not None
            if method and original_method != method:
                steps.insert(0, f"到货时为“{original_method}”，融辉当前为“{method}”，计费日期仍按首次到货日。")
            payable = (fee or ZERO) + value_total + extra if ready else None
        row = {**base, "status": "confirmed" if confirmed else "pending", "no_delivery_fee": no_fee,
               "ronghui_amount": _text(summary["amount"]), **ronghui_fee_fields(summary["types"]),
               # 2026-12-06：详情里每个结算类型旁边显示融辉备注，分得清“付其他费用”里是拆托还是别的。
               "ronghui_remarks": summary["remarks"],
               "settled_on": summary["settled_on"],
               "settlement_weight": _text(summary["settlement_weight"]), "pieces": summary["pieces"],
               "delivery_rule_id": rule_id, "delivery_fee": _text(fee), "delivery_steps": steps,
               "value_added_total": _text(value_total), "extra_fee": _text(extra),
               "value_added_rule_id": None if rule is None else rule["id"],
               "value_added_rule_revision": None if rule is None else rule.get("revision"),
               "value_added_basis": value_added_basis(rule),
               "extra_fee_reason": item.get("extra_fee_reason") or "", "other_income": _text(summary["other_income"]),
               "to_pay_amount": _text(summary["to_pay"]),
               "payable_total": _text(payable),
               "difference": _text(summary["amount"] - payable) if payable is not None else None,
               "item_revision": item.get("revision"), "confirmed_by": item.get("confirmed_by"),
               "confirmed_at": item.get("confirmed_at"), "problems": problems,
               "entry_source": item.get("entry_source", "ronghui"), "driver_edited": bool(item.get("driver_edited")),
               "draft_id": item.get("draft_id"), "draft_name": item.get("draft_name"),
               "driver_id": driver_id, "driver_name": (drivers or {}).get(driver_id) if driver_id is not None else None,
               "settlement_id": item.get("settlement_id"),
               "can_confirm": not confirmed and ready and not summary["problems"]}
        if not confirmed and rule_id is not None:
            row["delivery_rule_effective_from"] = str(rule["effective_from"])
            row["delivery_rule_driver_id"] = rule.get("driver_id")
        row["fingerprint"] = fingerprint(row)
        rows.append(row)
        totals["ronghui"] += summary["amount"]
        if not manual or confirmed:
            if fee is not None:
                totals["delivery"] += fee
            totals["value_added"] += value_total
            totals["extra"] += extra
        totals["other_income"] += summary["other_income"]
        if summary["to_pay"] is not None:
            totals["to_pay"] += summary["to_pay"]
            to_pay_count += 1
        if payable is not None:
            totals["payable"] += payable
        counts["confirmed" if confirmed else "pending"] += 1
        if not confirmed and not row["can_confirm"]:
            counts["blocked"] += 1
    priced_codes = arrival_codes | {item["tracking_number"] for item in historical}
    known.update(priced_codes)
    missing_in_arrival = []
    for code, entries in sorted(settlements.items(), key=lambda pair: order.get(pair[0], 0) if wanted is not None else pair[0]):
        if code in known:
            continue
        summary = summarize_settlement(entries, include, exclude, value_added_types)
        if summary["settled"]:
            missing_in_arrival.append({"tracking_number": code, "settled_on": summary["settled_on"],
                                       "ronghui_amount": _text(summary["amount"]),
                                       **({"reason": errors[code]} if code in errors else {})})
    code_view = None
    if codes:
        listed = priced_codes | {item["tracking_number"] for item in missing_in_arrival}
        absent = []
        for code in codes:
            if code in listed:
                continue
            if code in known:
                reason = "到货表日期不在所选范围内"
            elif code in settlements:
                reason = "每日到货表里没有这单，融辉明细里也没有“付派送费”"
            else:
                reason = "每日到货表里没有这单，融辉大祥S站也没有结算记录"
            absent.append({"tracking_number": code, "reason": reason})
        code_view = {"count": len(codes), "absent": absent}
    return {
        "codes": code_view,
        "rows": rows, "unsettled": unsettled, "missing_in_arrival": missing_in_arrival,
        "missing_dates": list(missing_dates),
        "summary": {"arrival_count": len(rows) + len(unsettled) - len(historical), "settled_count": len(rows), "unsettled_count": len(unsettled),
                    "confirmed_count": counts["confirmed"], "pending_count": counts["pending"],
                    "blocked_count": counts["blocked"], "ronghui_total": _text(totals["ronghui"]),
                    "delivery_total": _text(totals["delivery"]), "value_added_total": _text(totals["value_added"]),
                    "extra_fee_total": _text(totals["extra"]),
                    "other_income_total": _text(totals["other_income"]), "payable_total": _text(totals["payable"]),
                    "to_pay_total": _text(totals["to_pay"]), "to_pay_count": to_pay_count,
                    "difference_total": _text(totals["ronghui"] - totals["payable"])},
    }
