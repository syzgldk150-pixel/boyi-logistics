"""Ephemeral, complete native shipping lists. No legacy rows or public customer fields."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal
import re
import unicodedata
from zoneinfo import ZoneInfo

from agent.boyi_mcp import ToolProblem, transport
from agent.send_waybills_business import WaybillQuerySource
from agent.tms_runtime.direct_execution import call_blocking
from shared.automation_project_authorization import canonical_sha256
from shared.waybill_source_coverage import WaybillSourceRepository

ZONE = ZoneInfo("Asia/Shanghai")
FIELDS = ("receiver_name", "receiver_phone", "receiver_address", "goods_name_lines", "quantity_lines",
          "weight_kg", "volume_m3")
_MONEY = ("cod_amount", "to_pay_amount", "insurance_amount")
_STATES = {"pending", "in_transit", "signed", "cancelled"}


@dataclass(frozen=True, repr=False)
class Record:
    binding: WaybillQuerySource
    row: dict

    @property
    def number(self):
        return self.row["waybill_no"]

    @property
    def account(self):
        return self.binding.scope.account_id

    def facts(self, *, printing="not_applicable"):
        return {
            "kind": "shipping", "platform": self.binding.scope.source,
            "shipment": self.row.get("status") if self.row.get("status") in _STATES else "unknown",
            "funds": funds(self.row), "printing": printing,
            "receipt": {"1": "yes", "0": "no"}.get(self.row.get("receipt_required"), "unknown"),
        }


@dataclass(frozen=True, repr=False)
class Snapshot:
    day: date
    observed: datetime
    scope: str
    records: tuple[Record, ...]

    @property
    def before(self):
        return [canonical_sha256(r.number) for r in self.records]


def today():
    return datetime.now(ZONE).date()


def funds(row):
    # Missing amounts and invalid representations can never be coerced to zero.
    unknown = False
    for field in _MONEY:
        value = row.get(field)
        if type(value) not in (int, str, Decimal) or not re.fullmatch("[0-9]{1,18}(?:[.][0-9]{1,8})?", str(value)):
            unknown = True
        elif not Decimal(value).is_zero():
            return "due"
    # Compound terms such as 部分现付＋到付 override even a zero numeric snapshot.
    method = row.get("payment_method")
    if method is not None and not isinstance(method, str):
        return "unknown"
    method = re.sub(r"[\s\u200b-\u200f\u2060\ufeff]+", "", unicodedata.normalize("NFKC", method or ""))
    if re.search(r"到付|代收|货到收|加收|保价|扣款|垫付|退款|赔付|收款|付现给|cod|cashondelivery", method, re.I):
        return "due"
    return "unknown" if unknown else "zero"


def _measure(raw, label):
    items = [s[len(label):].strip() for s in str(raw or "").split(" / ") if s.startswith(label + " ")]
    return items[0] if len(items) == 1 else ""


def as_draft(row, fields):
    values = {k: row.get(k) for k in fields}
    for key, label in (("weight_kg", "实际重量"), ("volume_m3", "体积")):
        if key in fields:
            values[key] = _measure(row.get("weight_volume"), label)
    if "receipt_required" in fields:
        values["receipt_required"] = {"1": True, "0": False}.get(row.get("receipt_required"))
    if any(type(value) is not (bool if key == "receipt_required" else str) for key, value in values.items()):
        raise ValueError
    return values


def fingerprint(platform, day, raw):
    if (not set(FIELDS) <= raw.keys() or raw.get("open_date", day.isoformat()) != day.isoformat()
            or not raw.keys() <= transport._ENTRY["properties"].keys()):
        raise ToolProblem("核对新单需要当日完整收件资料、货名、件数、重量和体积。")
    if any(isinstance(v, str) and (len(v) > 2048 or re.search(r"[*＊…•\x00-\x09\x0b\x0c\x0e-\x1f]", v))
           for v in raw.values()):
        raise ToolProblem("资料缺失、存在遮蔽或格式无效，不能自动关联。")
    normalized = transport._entry(raw)
    if (not re.fullmatch("1[3-9][0-9]{9}", normalized["receiver_phone"])
            or normalized["weight_kg"] <= 0 or normalized["volume_m3"] <= 0):
        raise ToolProblem("需要收件人完整手机号及正数重量和体积。")
    for key in ("weight_kg", "volume_m3"):
        # Decimal equality without rounding or context-dependent quantization.
        text = format(normalized[key], "f")
        normalized[key] = text.rstrip("0").rstrip(".") if "." in text else text
    def digest(keys):
        return canonical_sha256([platform, day.isoformat(), {k: normalized[k] for k in keys}])
    return digest(FIELDS), digest(sorted(normalized))


def _require(value):
    if not value:
        raise ToolProblem("寄件清单的范围、总数、日期或主单号不完整，已停止本次核对。")


def _check(row, platform, day):
    _require(isinstance(row, dict) and row.get("open_date") == day.isoformat()
             and row.get("source", platform) == platform
             and isinstance(row.get("waybill_no"), str) and row["waybill_no"] == row.get("source_record_id")
             and re.fullmatch(r"[A-Za-z0-9]{4,40}", row["waybill_no"]))
    return row


def _collect(platform, day, accounts, resolve):
    sources = resolve(platform)
    sources = sources if isinstance(sources, tuple) else (sources,)
    _require(sources and all(isinstance(b, WaybillQuerySource) and b.scope.source == platform for b in sources))
    _require(len(set(accounts)) == len(sources) == len(accounts)
             and set(accounts) == {b.scope.account_id for b in sources})
    observed = datetime.now(timezone.utc)
    scopes, records = [], {}
    for binding in sources:
        scope = binding.scope
        scopes.append((scope.account_id, scope.source_scope, scope.permission_scope))
        rows, total = binding.fetch_day(day)
        _require(isinstance(rows, list) and type(total) is int and len(rows) == total and len(records) + total <= 20000)
        for row in rows:
            record = Record(binding, _check(row, platform, day))
            _require(record.number not in records)
            records[record.number] = record
    return Snapshot(day, observed, canonical_sha256(sorted(scopes)), tuple(records[n] for n in sorted(records)))


async def snapshot(station, platform, day):
    _require(platform in {"ronghui", "yunda", "best"} and type(day) is date)
    try:
        accounts, resolve = await call_blocking(station.day_sources, [platform], timeout_sec=10)
        _require(accounts)

        async def work():
            return await call_blocking(_collect, platform, day, accounts, resolve, timeout_sec=95)
        return await station.invocations.call_read(operation="mcp-shipping-day", account_ids=accounts, handler=work)
    except ToolProblem:
        raise
    except Exception:
        raise ToolProblem("读取原站寄件失败，未使用历史资料。请核对账号登录状态和寄件同步范围。") from None


async def confirm(station, record, day):
    """Fetch a separate, exact detail under the same account, not a cached summary."""
    async def work():
        rows = await call_blocking(record.binding.fetch_exact, record.number, timeout_sec=40)
        _require(isinstance(rows, list) and len(rows) == 1)
        item = Record(record.binding, _check(rows[0], record.binding.scope.source, day))
        _require(item.number == record.number)
        return item
    try:
        return await station.invocations.call_read(
            operation="mcp-shipping-detail", account_ids=(record.account,), handler=work)
    except ToolProblem:
        raise
    except Exception:
        raise ToolProblem("未能读取同账号下的原站单票详情，无法确认本票。") from None


def publish_exact(factory, record, day, observed):
    # A point publication cannot delete other rows or certify a full day.
    return WaybillSourceRepository(factory).publish(
        [record.row], scope=record.binding.scope, business_date=day, captured_at=observed, complete=False)
