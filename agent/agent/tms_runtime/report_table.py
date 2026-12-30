"""Original-page report contract. Never pass the platform payload or hidden columns to clients."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
import math
import re
from time import monotonic

from agent.tms_runtime.direct_business import DirectBusinessError
from agent.tracking_number_validation import validate_tracking_number
from shared.platform_reports import PAGE_SIZE, ZONE, safe_column
from shared.redaction import redact_text


@dataclass(frozen=True)
class Report:
    name: str
    menu: str
    basis: str = ""
    waybill: bool = False
    required_number: bool = False
    max_days: int = 7

    def describe(self):
        return {"report": self.name, "menu": self.menu, "date_basis": self.basis,
                "max_days": self.max_days if self.basis else None,
                "waybill_filter": self.waybill, "requires_waybill": self.required_number}

    def prepare(self, params):
        result = dict(params)
        if "date_from" in params and not self.basis:
            raise ValueError("该页面不提供日期筛选，请去掉日期。")
        if self.basis:
            today = datetime.now(ZONE).date().isoformat()
            result.setdefault("date_from", today)
            result.setdefault("date_to", today)
            first, last = (datetime.fromisoformat(result[key]) for key in ("date_from", "date_to"))
            if (last - first).days >= self.max_days:
                raise ValueError(f"此报表每次最多查询 {self.max_days} 天。")
        if "waybill_no" in params and not self.waybill:
            raise ValueError("该报表没有核实单号筛选，未扩大查询范围。")
        if self.required_number and "waybill_no" not in params:
            raise ValueError("该页面要求指定完整的运单号。")
        if "waybill_no" in params:
            valid = validate_tracking_number(params["waybill_no"], provider_hint=params["platform"])
            if not valid.ok or valid.tracking_number != params["waybill_no"].upper():
                raise ValueError("运单号与指定平台不匹配。")
            result["waybill_no"] = valid.tracking_number
        return result


class Budget:
    def __init__(self, seconds):
        self.deadline = monotonic() + min(seconds, 55)

    def remaining(self, *, ceiling=20):
        left = self.deadline - monotonic()
        if left <= 0:
            raise DirectBusinessError("REPORT_TIMEOUT", "原站查询超时，本次结果不完整。")
        return min(left, ceiling)


def require(test, *, code="PLATFORM_DATA_INVALID"):
    if not test:
        raise DirectBusinessError(code, {
            "REPORT_NOT_ALLOWED": "该账号没有唯一可用的原站报表入口，请核对账号和菜单。",
            "PLATFORM_PAGE_CHANGED": "原站页面或查询条件已变化，请重新核对。",
            "PLATFORM_REJECTED": "原站拒绝查询，请核对登录、权限及查询范围。",
            "AUTH_REQUIRED": "该业务账号的登录状态不可用，请在业务账号页核对。",
            "PAGE_OUT_OF_BOUNDS": "该页超出原站返回的总条数，请从第一页重新查询。",
        }.get(code, "原站返回的表格、条数或筛选结果不符合约定，未返回不完整数据。"))


def unique(items):
    found = list(items)
    require(len(found) == 1, code="REPORT_NOT_ALLOWED")
    return found[0]


def cell(value):
    if value is None or isinstance(value, (int, bool)):
        return value
    if isinstance(value, float):
        require(math.isfinite(value))
    if isinstance(value, Decimal):
        require(value.is_finite())
    require(isinstance(value, (float, str, Decimal)))
    text = str(value)
    require(len(text) <= 256 and not re.search(r"[<>]|(?:https?|data|javascript):|[\x00-\x1f\x7f]", text, re.I))
    return redact_text(text)


def table(query, columns, rows, total, *, size=PAGE_SIZE):
    """One complete page. A failed, truncated or out-of-range page is never 'no data'."""
    require(type(total) is int and total >= 0 and type(size) is int and 1 <= size <= 500)
    first = (query["page"] - 1) * size
    require(first == 0 or first < total, code="PAGE_OUT_OF_BOUNDS")
    require(isinstance(rows, list) and len(rows) == min(size, total - first)
            and all(isinstance(row, dict) for row in rows))
    fields = [(key, title) for key, title in columns if safe_column(key, title)]
    require(fields and len(fields) == len({key for key, _ in fields}), code="PLATFORM_PAGE_CHANGED")
    rendered = [{key: cell(row[key]) for key, _ in fields if key in row} for row in rows]
    require(all(row and any(v is not None and v != "" for v in row.values()) for row in rendered))
    return {"status": "read" if rows else "no_data", "total": total, "page_size": size,
            "page": query["page"], "has_more": first + len(rows) < total,
            "columns": [{"field": key, "title": title} for key, title in fields], "rows": rendered}
