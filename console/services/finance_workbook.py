"""Excel preview only. Position, not the displayed heading, identifies a column."""

from hashlib import sha256
from io import BytesIO
import json
from decimal import Decimal
from zipfile import ZipFile

from openpyxl import load_workbook

from console.line_import import ALIASES, METHODS, LineError, day, field
from shared.finance.errors import FinanceValidationError
from shared.finance.models import parse_amount

EXTRA = {
    "customer": ("发货方", "发货人", "寄件人"),
    "provider_account": ("业务账号", "平台账号"),
    "business_date": ("扣款日期", "业务日期", "交易日期", "发生日期"),
    "waybill": ("平台单号", "平台运单号"),
    "line_key": ("流水标识", "明细编号", "流水编号", "流水ID", "交易流水号"),
    "label": ("费用项目", "费用名称", "结算类型", "收费项目"),
    "amount": ("实际流水", "发生金额", "交易金额", "扣款金额", "实际金额"),
}
NAMES = {**ALIASES, **EXTRA, **{k: (k,) for k in METHODS}}
CHANNEL = {"融辉": "ronghui", "韵达": "yunda", "百世": "best"}
PLATFORM_AMOUNTS = frozenset(("revenue", "cost", "amount", *METHODS))


def parse_book(content, *, mode, provider, account, fallback, mapping, templates):
    from shared.finance.business import require, PLATFORMS

    fees = mode == "fees"
    require(not fees or provider in PLATFORMS, "请选择费用所属平台。")
    with ZipFile(BytesIO(content)) as z:
        require(len(z.filelist) < 500 and sum(x.file_size for x in z.filelist) <= 32 * 1024**2, "表格过大，请拆分。")
    wb = load_workbook(BytesIO(content), read_only=True, data_only=False)
    result = {"rows": [], "issues": [], "sheets": [], "fields": {k: n[0] for k, n in NAMES.items()}}
    try:
        for ws in wb:
            headings = None
            dates = set()
            require((ws.max_column or 0) <= 200 and (ws.max_row or 0) <= 5000, "单表最多 5000 行、200 列。")
            for index, cells in enumerate(ws.iter_rows(), 1):
                if not headings:
                    names = ["".join(str(x.value or "").split()) for x in cells]
                    if sum(any(v in aliases for aliases in NAMES.values()) for v in names) < 2:
                        for v in names:
                            try:
                                dates.add(day(v))
                            except LineError:
                                pass
                        continue
                    headings = names
                    signature = sha256(json.dumps([mode, names], ensure_ascii=False).encode()).hexdigest()
                    cols = {}
                    for k, aliases in NAMES.items():
                        found = [i for i, v in enumerate(names) if v in aliases]
                        if len(found) == 1:
                            cols[k] = found[0]
                    if fees:
                        if "waybill" not in cols and "own_no" in cols:
                            cols["waybill"] = cols.pop("own_no")
                        if "流水号" in names and "line_key" not in cols:
                            cols["line_key"] = names.index("流水号")
                        if "运单号" in names:
                            cols.setdefault("waybill", names.index("运单号"))
                    cols = mapping.get(signature, templates.get(signature, cols))
                    require(
                        isinstance(cols, dict)
                        and all(k in NAMES and type(v) is int and 0 <= v < len(names) for k, v in cols.items()),
                        "映射无效。",
                    )
                    result["sheets"].append(
                        {"title": ws.title, "signature": signature, "headers": names, "columns": cols}
                    )
                    continue
                if not any(cell.value is not None for cell in cells):
                    continue
                try:
                    raw = {
                        str(i + 1) + "." + headings[i]: str(x.value)
                        for i, x in enumerate(cells)
                        if i < len(headings) and x.value is not None
                    }
                    data = {
                        k: field(cells[i], k in ("own_no", "downstream", "waybill", "line_key", "provider_account"))
                        for k, i in cols.items()
                        if mode != "platform" or k not in PLATFORM_AMOUNTS
                    }
                    data.update(sheet=ws.title, row=index, raw=raw)
                    if fees:
                        data.update(provider=provider, account=data.get("provider_account") or account)
                        if not all(
                            data.get(k) for k in ("line_key", "label", "waybill", "business_date", "account", "amount")
                        ):
                            raise LineError("缺少平台账号、运单号、流水标识、费用名称、日期或有符号金额。")
                        data["business_date"] = day(data["business_date"])
                        parse_amount(data["amount"].removeprefix("-"), "费用金额")
                    else:
                        if mode == "platform":
                            number = data.get("waybill") or data.get("own_no")
                            if not number:
                                raise LineError("缺少平台运单号。")
                            if any(data.get(k) and data[k] != number for k in ("own_no", "downstream")):
                                raise LineError("单号不一致，请只映射平台运单号，导入后再人工匹配自有单。")
                            data["own_no"] = number
                        elif not data.get("own_no"):
                            raise LineError("缺少自有运单号。")
                        title = next(iter(dates)) if len(dates) == 1 else None
                        date_value = day(data["open_date"]) if data.get("open_date") else None
                        if not fallback and (len(dates) > 1 or (title and date_value and title != date_value)):
                            raise LineError("开单日有歧义，请指定日期。")
                        data["open_date"] = day(fallback or date_value or title)
                        if data.get("arrival"):
                            data["arrival"] = day(data["arrival"])
                        company = data.get("company", "")
                        matches = [p for n, p in CHANNEL.items() if n in company]
                        if len(matches) > 1:
                            raise LineError("请核对中转公司。")
                        data["channel"] = provider or (matches[0] if matches else ("line" if company else "pending"))
                        if mode == "platform" and data["channel"] not in PLATFORMS:
                            raise LineError("平台寄件清单需明确选择平台。")
                        data["origin"] = data["channel"] if mode == "platform" else "paper"
                        data["provider_account"] = data.get("provider_account") or account
                        if mode == "platform" and not data["provider_account"]:
                            raise LineError("平台寄件清单需明确业务账号。")
                        for k in ("revenue", "cost", *METHODS):
                            if data.get(k):
                                data[k] = str(parse_amount(data[k], NAMES[k][0]))
                        paid = [Decimal(data[k]) for k in METHODS if data.get(k)]
                        if paid and data.get("revenue") and sum(paid) != Decimal(data["revenue"]):
                            raise LineError("支付方式合计与总金额不符。")
                    result["rows"].append(data)
                except (LineError, FinanceValidationError) as exc:
                    result["issues"].append(f"{ws.title} 第{index}行 · {exc}")
            if not headings:
                result["issues"].append(ws.title + " 未识别到表头")
    finally:
        wb.close()
    require(len(result["rows"]) <= 500, "每次确认最多 500 条明细，请拆分文件。")
    result["file_hash"] = sha256(content).hexdigest()
    for k in ("revenue", "cost", "amount"):
        values = [Decimal(r[k].replace(",", "")) for r in result["rows"] if r.get(k)]
        result[k] = str(sum(values)) if values else None
    return result


def preview(handler, ledger):
    try:
        size = int(handler.headers.get("Content-Length", "0"))
        if not 0 < size <= 10 * 1024**2:
            raise FinanceValidationError("请选择 10 MB 以内的 xlsx 表格。")
        data = handler.rfile.read(size)
        options = json.loads(bytes.fromhex(handler.headers.get("X-Workbook-Options", "7b7d")).decode())

        from shared.finance.business import imported_workbook

        def read(c):
            action = "charges" if options.get("mode") == "fees" else "orders"
            imported = imported_workbook(c, action, sha256(data).hexdigest())
            c.execute("SELECT signature,mapping FROM finance_import_templates")
            return imported, {r["signature"]: json.loads(r["mapping"]) for r in c.fetchall()}

        imported, templates = ledger._read(read)
        result = parse_book(
            data,
            mode=options.get("mode"),
            provider=options.get("provider"),
            account=options.get("account"),
            fallback=options.get("date"),
            mapping=options.get("mapping", {}),
            templates=templates,
        )
        result["already_imported"] = imported
        return result
    except FinanceValidationError:
        raise
    except Exception as exc:
        raise FinanceValidationError("无法解析工作簿，请检查格式、字段映射及日期。") from exc
