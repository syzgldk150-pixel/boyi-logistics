"""Read only the handwritten sheet's billing columns. Never infer amounts from settlement methods."""

from __future__ import annotations

import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from io import BytesIO
from zipfile import ZipFile

from openpyxl import load_workbook


class LineError(ValueError):
    """Safe message for the operator."""


ALIASES = {
    "own_no": ("运单号", "运单号码", "托运单号", "自有运单号", "手写单号", "原单号", "流水号"),
    "destination": ("目的地", "到站", "目的站", "到达站"),
    "open_date": ("开单日期", "发货日期", "开单时间", "开单日"),
    "pieces": ("件数", "数量", "总件数"),
    "revenue": ("总金额", "运费总金额", "运费合计", "总运费", "收入合计", "运费收入"),
    "cost": ("中转费", "中转费用", "中转成本", "转运费"),
    "company": ("中转公司", "专线公司", "中转物流", "分流公司", "承运公司"),
    "downstream": ("单号", "中转单号", "下游单号", "专线单号", "中转运单号"),
    "arrival": ("长沙到达日期", "到长沙日期", "到达长沙日期", "到达日期", "到长日期"),
    "payment": ("结算方式", "支付方式", "付款方式"),
}
METHODS = ("现付", "提付", "回单付", "月结")
PLATFORMS = ("融辉", "韵达", "百世")
DATE = re.compile(r"(?<!\d)(20\d{2})[.年/\-](\d{1,2})[.月/\-](\d{1,2})(?!\d)")


def day(value):
    if isinstance(value, (datetime, date)):
        return value.strftime("%Y-%m-%d")
    match = DATE.search(re.sub(r"\s+", "", str(value)))
    if match:
        try:
            return date(*map(int, match.groups())).isoformat()
        except ValueError:
            pass
    raise LineError("请填写有效开单日或到达日期。")


def amount(value):
    if value is None or value == "":
        return None
    s = str(value).strip()
    if not re.fullmatch(r"(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]{1,2})?", s):
        raise LineError("金额应为非负数字，最多两位小数。")
    try:
        n = Decimal(s.replace(",", ""))
        if n < Decimal("1e14"):
            return f"{n:.2f}"
    except InvalidOperation:
        pass
    raise LineError("金额超出范围。")


def field(cell, serial=False):
    if not cell or cell.value is None:
        return ""
    if cell.data_type in ("f", "e"):
        raise LineError("关键字段包含公式或错误，请在 Excel 中复制并粘贴为值后再导入。")
    if serial and isinstance(cell.value, (float, int)):
        if int(cell.value) != cell.value or len(str(int(cell.value))) > 15:
            raise LineError("长单号请在原表中使用文本格式。")
        fmt = cell.number_format
        return str(int(cell.value)).zfill(len(fmt) if re.fullmatch("0+", fmt) else 0)
    return str(cell.value).strip()


def read_sheet(content, default_day=""):
    try:
        with ZipFile(BytesIO(content)) as z:
            if len(z.filelist) > 500 or sum(x.file_size for x in z.filelist) > 32 * 1024**2:
                raise LineError("表格过大，请按天拆分。")
        book = load_workbook(BytesIO(content), read_only=True, keep_links=False)
        try:
            return _rows(book.active, default_day)
        finally:
            book.close()
    except LineError:
        raise
    except Exception as exc:
        raise LineError("无法读取工作表，请选择有效的 .xlsx 文件。") from exc


def _rows(sheet, default_day):
    names = {alias: key for key, aliases in ALIASES.items() for alias in aliases}
    names.update({key: key for key in METHODS})
    cols, results, titles, date_cols = {}, [], set(), []
    if (sheet.max_column or 0) > 200 or (sheet.max_row or 0) > 3000:
        raise LineError("工作表超过 200 列或 3000 行，请删除多余空白行列。")
    for line, cells in enumerate(sheet.iter_rows(max_col=200, max_row=3000), 1):
        if not cols:
            labels = [re.sub(r"\s+|[（(]元[）)]", "", str(c.value or "")) for c in cells]
            if not any(names.get(s) == "own_no" for s in labels):
                if line >= 25:
                    break
                titles.update(day(s) for s in labels if DATE.search(s))
                continue
            for i, label in enumerate(labels):
                if label == "日期":
                    date_cols.append(i)
                key = names.get(label)
                if not key:
                    continue
                if key in cols:
                    if key == "payment":
                        continue
                    raise LineError(f"第 {line} 行有重复的「{label}」列，请先明确列名。")
                cols[key] = i
            if "downstream" in cols and cols["downstream"] <= cols["own_no"]:
                raise LineError("请核对左右两列，左边应为自有运单号，右边应为中转单号。")
            continue
        try:
            item = {k: field(cells[i], k in ("own_no", "downstream")) for k, i in cols.items()}
            if item["own_no"] in ("合计", "总计", "小计") or not any(item.values()):
                continue
            if not item["own_no"]:
                raise LineError("自有运单号为空。")
            if not item.get("open_date") and len(titles) > 1 and not default_day:
                raise LineError("标题含多个日期，请指定开单日期。")
            item["open_date"] = day(item.get("open_date") or default_day or next(iter(titles), ""))
            if not item.get("arrival") and date_cols:
                values = {day(field(cells[i])) for i in date_cols if field(cells[i])}
                if len(values) > 1:
                    raise LineError("两个到长沙日期不一致。")
                item["arrival"] = next(iter(values), "")
            if item.get("arrival"):
                item["arrival"] = day(item["arrival"])
            for key in ("revenue", "cost"):
                item[key] = amount(item.get(key))
            methods = [k for k in METHODS if item.get(k) not in ("", None, "0", "0.0", "0.00")]
            item["payment"] = "、".join(methods) or item.get("payment", "")
            results.append(
                {**{k: v for k, v in item.items() if k not in METHODS and v not in ("", None)}, "line": line}
            )
        except LineError as exc:
            raise LineError(f"第 {line} 行：{exc}") from exc
        if len(results) > 500:
            raise LineError("每批最多 500 票，请拆分导入。")
    if not results:
        raise LineError("活动工作表未找到自有运单号和有效明细。")
    return results
