"""Read one authorised shipping account and day without using the capped waybill preview."""

from __future__ import annotations

from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

from agent.send_waybills_business import WaybillQuerySource
from agent.tms_runtime.direct_execution import call_blocking
from agent.tms_runtime.direct_business import DirectBusinessError

# This projection deliberately excludes platform prices and private account metadata.
_FIELDS = (
    "status",
    "sender_name",
    "receiver_name",
    "receiver_phone",
    "destination_site",
    "goods_name_lines",
    "quantity_lines",
    "weight_volume",
    "parcels",
)


def _require(test, reason):
    if not test:
        raise DirectBusinessError("SHIPPING_SOURCE_INCOMPLETE", reason)


def _collect(resolve, source, day, account):
    bound = resolve(source)
    if isinstance(bound, tuple):
        _require(len(bound) == 1, "请选择一个已授权的寄件账号。")
        bound = bound[0]
    _require(
        isinstance(bound, WaybillQuerySource) and bound.scope.account_id == account and bound.scope.source == source,
        "寄件账号或站点已变化，请重新核对。",
    )
    captured = datetime.now(timezone.utc)
    rows, count = bound.fetch_day(day)
    _require(
        isinstance(rows, list) and type(count) is int and len(rows) == count <= 20000,
        "分页合计与寄件清单不一致，未归集。",
    )
    output, seen = [], set()
    for row in rows:
        _require(
            isinstance(row, dict) and row.get("source", source) == source and row.get("open_date") == day.isoformat(),
            "寄件来源或开单日期与查询范围不符。",
        )
        number = row.get("waybill_no")
        _require(
            isinstance(number, str)
            and number
            and number == number.strip() == row.get("source_record_id")
            and number not in seen
            and len(number) <= 100,
            "原站单号缺失、重复或身份不明确。",
        )
        seen.add(number)
        item = {"waybill_no": number, **{k: row[k] for k in _FIELDS if k in row}}
        if source == "yunda":
            _require(row.get("finance_route") in ("ordinary", "xinxiang", "pending"), "韵达取件员归属未核实。")
            item["finance_route"] = row["finance_route"]
        output.append(item)
    return {
        "source": source,
        "account": account,
        "day": day.isoformat(),
        "captured_at": captured.isoformat(),
        "complete": True,
        "count": count,
        "rows": output,
    }


def build_shipping_register(prepare, lifecycle):
    async def read(params, timeout_sec):
        source, account = params.get("source"), params.get("account")
        _require(source in ("best", "ronghui", "yunda"), "请选择寄件平台。")
        day = None
        if "day" in params or account is not None:
            try:
                day = date.fromisoformat(params["day"])
            except (KeyError, TypeError, ValueError):
                raise DirectBusinessError("INVALID_BUSINESS_INPUT", "请选择有效的寄件日期。") from None
            _require(
                day <= datetime.now(ZoneInfo("Asia/Shanghai")).date()
                and isinstance(account, str)
                and 0 < len(account) <= 120,
                "请选择已开单日期和已授权的业务账号。",
            )
        try:
            accounts, resolve, names = await call_blocking(
                lambda: prepare(source, account), timeout_sec=min(20, timeout_sec)
            )
            _require(accounts and len(accounts) == len(set(accounts)), "没有唯一可用的寄件账号，请检查账号和同步范围。")
            if day is None:
                return {"source": source, "accounts": list(accounts), "account_names": {k: names[k] for k in accounts}}
            _require(tuple(accounts) == (account,), "账号不在已授权的寄件范围内。")

            async def work():
                return await call_blocking(_collect, resolve, source, day, account, timeout_sec=min(timeout_sec, 90))

            return await lifecycle.call_read(
                operation="finance-shipping-provider-day", account_ids=accounts, handler=work
            )
        except DirectBusinessError:
            raise
        except Exception as exc:
            if (
                getattr(exc, "code", "") in ("AUTH_REQUIRED", "AUTH_PENDING_CODE")
                or str(exc) == "WAYBILL_SOURCE_LOGIN_REQUIRED"
            ):
                raise DirectBusinessError(
                    "SHIPPING_LOGIN_REQUIRED", "寄件账号登录已失效，请先到业务账号重新登录。"
                ) from None
            raise DirectBusinessError(
                "SHIPPING_SOURCE_INCOMPLETE", "原站不可用或账号、日期、分页不完整，未归集，请核实后重试。"
            ) from None

    return read
