"""Read the two Yunda send grids for one day without updating the waybill store."""

from __future__ import annotations

from datetime import date
from time import monotonic
from typing import Any

import requests

from agent.tms_runtime.errors import TMSAuthStateError
from agent.tms_runtime.scripts import yunda_send_waybills as yunda
from service_v2_plugins.sync_yunda_send_waybills_v2.payload.yunda_send_fields import normalize_fields
from shared.xinxiang_reconciliation import COLUMNS, PICKERS, parse_day, parse_number

_SPECIAL_RENDERER = (
    f"{yunda.YUNDA_INMS_ORIGIN}/ky_inms/public/index.php/business/specialLine/specialLineManage/renderer.html"
)
_DAY_SECONDS = 560


class _TimedReader:
    """Bound serial list, renderer and detail reads to one direct invocation."""

    def __init__(self, session: Any):
        self.session = session
        self.deadline = monotonic() + _DAY_SECONDS

    def post(self, url, **kwargs):
        remaining = self.deadline - monotonic()
        if remaining <= 0:
            raise requests.Timeout
        kwargs["timeout"] = min(remaining, kwargs.get("timeout", 30))
        return self.session.post(url, **kwargs)


class _SourceIssue(ValueError):
    """Only these fixed explanations can be put on the statement."""


def _text(value):
    return str(value).strip() if value is not None else ""


def _picker(name: object) -> str:
    if not isinstance(name, str) or not name.strip() or "*" in name or name.strip().isdecimal():
        raise _SourceIssue("取件员缺失或无法确认")
    return name.strip()


def _renderer(session, row, code, special):
    if not _text(row.get("Created_Dot_Code")):
        raise _SourceIssue("寄件网点编码缺失")
    if special:
        # The special-line grid has no picker column. Its editor explicitly
        # sets the collecting salesperson from Package_By_Name.
        result = yunda._post_list_page(
            session, {}, url=_SPECIAL_RENDERER, referer=yunda.SPECIAL_LINE_INDEX_URL,
            form={"LogisticsId": code, "createDotCode": row["Created_Dot_Code"]},
            label="填仓运单编辑详情",
        )
    else:
        result = yunda.fetch_send_waybill_renderer(session, code, row, {})
    if not isinstance(result, dict) or _text(result.get("Logistics_Id")) != code:
        raise _SourceIssue("运单详情与列表单号不匹配")
    return result


def _cost(row, renderer):
    price = renderer.get("price")
    value = _text(price.get("Total")) if isinstance(price, dict) else ""
    listed = _text(row.get("Total_Cost_Money"))
    try:
        cost = parse_number(value, "录单成本")
        # Both grids can mask this column. The edit form uses price.Total.
        if listed and "*" not in listed and parse_number(listed, "总金额") != cost:
            raise _SourceIssue("列表总金额和录单成本不一致")
    except _SourceIssue:
        raise
    except ValueError as exc:
        raise _SourceIssue("原页面总金额缺失或格式无效") from exc
    return value


def _check_numbers(row, detail):
    for key, label in (("Item_Total_Number", "件数"), ("Settlement_Total_Number", "结算重量")):
        values = [_text(data.get(key)) for data in (row, detail)]
        try:
            numbers = {parse_number(v, label) for v in values if v}
        except ValueError as exc:
            raise _SourceIssue(f"{label}格式无效") from exc
        if len(numbers) != 1:
            raise _SourceIssue(f"{label}缺失或列表与详情不一致")

    # 到付款仅供展示，也需在通用适配器去掉分组逗号之前校验选中的原始数值。
    cod = _text(detail.get("COD")) or _text(row.get("COD"))
    if cod and cod != "*":
        try:
            parse_number(cod, "到付款")
        except ValueError as exc:
            raise _SourceIssue("到付款格式无效") from exc


def _owner(session, row, code, special):
    # The regular list shows the name in Package_By_Code. The editor uses
    # this key for a staff ID. For special-line rows, read the name from the editor.
    if not special:
        listed = _picker(row.get("Package_By_Code"))
        if listed not in PICKERS:
            return listed, None
    renderer = _renderer(session, row, code, special)
    name = _picker(renderer.get("Package_By_Name"))
    if not special and name != listed:
        raise _SourceIssue("取件员与运单详情不一致")
    return name, renderer


def finance_routes(session, day, send, special):
    """Check both grids before merging. Keep ambiguous tickets in the day count."""
    owners = {}
    pending = set()
    for is_special, rows in ((False, send), (True, special)):
        for row in rows:
            code = _text(row.get("Logistics_Id"))
            if not code or _text(row.get("Mail_Date"))[:10] != day.isoformat():
                raise _SourceIssue("运单编号缺失或寄件日期不符")
            try:
                name, _ = _owner(session, row, code, is_special)
            except _SourceIssue:
                pending.add(code)
                continue
            if owners.setdefault(code, name) != name:
                pending.add(code)
    return {code: ("pending" if code in pending else "xinxiang" if owners[code] in PICKERS else "ordinary")
            for code in owners.keys() | pending}


def _selected(session, rows, day, special, errors, label, excluded):
    for number, row in enumerate(rows, 1):
        try:
            code = _text(row.get("Logistics_Id"))
            if not code or _text(row.get("Mail_Date"))[:10] != day.isoformat():
                raise _SourceIssue("运单编号缺失或寄件日期不符")
            name, renderer = _owner(session, row, code, special)
            if name not in PICKERS:
                excluded.add(code)
                continue
            cost = _cost(row, renderer)
            yield number, code, {**row, "Total_Cost_Money": cost}, renderer, name
        except _SourceIssue as exc:
            errors.append(f"{label}第 {number} 条：{exc}。")


def _contacts(session, code):
    contact = yunda.fetch_original_data(session, code, {})
    if not isinstance(contact, dict) or not any(
        _text(contact.get(key)) for key in ("Sender_Name", "Buyer_Name", "Sender_Phone", "Sender_Mobile",
                                            "Buyer_Phone", "Buyer_Mobile")
    ):
        raise _SourceIssue("原始收寄信息缺失")
    if "Logistics_Id" in contact and _text(contact["Logistics_Id"]) != code:
        raise _SourceIssue("原始收寄信息与运单编号不匹配")
    # Prefer verified contact fields over a masked mobile in the list,
    # including when the original record supplies a landline only.
    original = dict(contact)
    for party in ("Sender", "Buyer"):
        mobile = party + "_Mobile"
        for key in (mobile, party + "_Phone"):
            number = _text(contact.get(key))
            if number and "*" not in number:
                original[mobile] = number
                break
    return original


def _read_source(session, day: date, special, records, errors, label, excluded):
    collect = yunda.collect_special_line_rows if special else yunda.collect_send_rows
    rows, total = collect(session, {}, target_date=day, page_size=yunda.YUNDA_LIST_MAX_ROWS, max_pages=100)
    if total != len(rows):
        raise _SourceIssue("运单分页数量不完整")
    source = yunda.SOURCE_SPECIAL_LINE if special else yunda.SOURCE_SEND_WAYBILL
    selected = list(_selected(session, rows, day, special, errors, label, excluded))
    for pos in range(0, len(selected), yunda.DETAIL_BATCH_SIZE):
        batch = selected[pos:pos + yunda.DETAIL_BATCH_SIZE]
        details = yunda.fetch_waybill_details(session, [item[1] for item in batch], {})
        for number, code, row, renderer, name in batch:
            try:
                contact = _contacts(session, code)
                detail = details[code]
                if _text(detail.get("Logistics_Id")) != code:
                    raise _SourceIssue("收寄信息缺失或详情单号不符")
                _check_numbers(row, detail)
                normalized = normalize_fields(
                    row, detail, contact, renderer, target_date=day, source=source,
                )
                normalized["取件员"] = name
                records.append({key: normalized[key] for key in COLUMNS})
            except _SourceIssue as exc:
                errors.append(f"{label}第 {number} 条：{exc}。")
            except (KeyError, ValueError, TypeError, ArithmeticError):
                errors.append(f"{label}第 {number} 条：运单详情或计费字段不完整，请核对原页面。")


def query_xinxiang_day(target_date: str, *, session) -> dict:
    day = parse_day(target_date)
    reader = _TimedReader(session)
    records, errors, excluded = [], [], set()
    for special, label in ((False, "寄件运单"), (True, "寄件填仓")):
        try:
            _read_source(reader, day, special, records, errors, label, excluded)
        except TMSAuthStateError:
            raise
        except _SourceIssue as exc:
            errors.append(f"{label}：{exc}。")
        except requests.Timeout:
            errors.append(f"{label}：韵达查询超时，请重新查询。")
            break
        except requests.RequestException:
            errors.append(f"{label}：韵达请求失败，请检查平台连接。")
        except (ValueError, KeyError, TypeError, RuntimeError, ArithmeticError):
            errors.append(f"{label}：平台响应、分页数量或运单详情异常，请核对原页面。")
    if any(row["运单编号"] in excluded for row in records):
        records = [row for row in records if row["运单编号"] not in excluded]
        errors.append("寄件与填仓存在同号但取件员不一致的记录，请核对归属。")
    return {"date": target_date, "rows": records, "errors": errors}
