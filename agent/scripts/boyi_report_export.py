"""Local CSV export of the approved report projection. Does not call TMS export jobs."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
import csv
import hashlib
import io
import os
from pathlib import Path
import re
import tempfile
from uuid import uuid4

from shared.platform_reports import checked, validated_result

NAME = "export_platform_report"
ROOT = Path(__file__).resolve().parents[2] / "outputs" / "boyi_mcp" / "exports"
_STABLE = ("platform", "account_id", "account", "report", "menu", "date_basis", "scope_note", "date_from", "date_to",
           "period", "snapshot", "waybill_no", "destination", "requires_destination",
           "columns", "total", "page_size", "max_days", "waybill_filter", "requires_waybill")


class ExportError(ValueError):
    """Deliberately contains no raw response, file content, or upstream error."""


def _safe(value):
    text = "" if value is None else str(value).lower() if type(value) is bool else str(value)
    if ((re.match(r"^\s*[=+@\-＝＋＠－]", text) and not re.fullmatch(r"-?[0-9]+(?:\.[0-9]+)?", text))
            or re.fullmatch(r"0[0-9]+|[0-9]{15,}", text)):
        return "'" + text
    return text


def _encode(page, *, header=False):
    output = io.StringIO(newline="")
    writer = csv.writer(output, quoting=csv.QUOTE_ALL)
    columns = page["columns"]
    if header:
        writer.writerow(_safe(col["title"]) for col in columns)
    else:
        writer.writerows([_safe(row.get(col["field"])) for col in columns] for row in page["rows"])
    return output.getvalue()


def _location():
    # No filename or folder comes from the model, the TMS or a shared network drive.
    ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    if ROOT.resolve() != ROOT or ROOT.stat().st_uid != os.getuid() or ROOT.stat().st_mode & 0o077:
        raise ExportError("导出目录须为本机当前用户的私有目录。")
    return ROOT


@contextmanager
def private_csv(*, bills=False):
    """Publish the complete file only after the caller verifies the last page."""
    folder = _location()
    prefix = "prepayment" if bills else "report"
    target = folder / (prefix + "-" + uuid4().hex + ".csv")
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8-sig", newline="", dir=folder,
                                     prefix=".pending-", suffix=".tmp") as tmp:
        yield tmp, target
        tmp.flush()
        os.fsync(tmp.fileno())
        os.link(tmp.name, target)


async def export(args, query):
    """Write only a complete verified result and re-read page one before committing a multi-page export."""
    base = checked({**args, "action": "query"})
    one = "page" in args

    async def read(num):
        scope = {**base, "page": num}
        response = await query({k: v for k, v in scope.items() if k != "action"})
        if response.isError or not isinstance(response.structuredContent, dict):
            raise ExportError("原站查询未通过核验，未生成导出文件。")
        payload = {k: v for k, v in response.structuredContent.items() if k != "request_id"}
        return validated_result(scope, {"ok": True, "data": payload})

    first = await read(base["page"])
    summary = {k: first[k] for k in ("platform", "account_id", "account", "report", "total", "fetched_at",
                                     "date_from", "date_to", "period", "date_basis", "scope_note", "destination") if k in first}
    if not first["total"]:
        return dict(summary, status="no_data", exported=0)
    if first["date_basis"]:
        base.update(date_from=first["date_from"], date_to=first["date_to"])
    size, total = first["page_size"], first["total"]
    pages = 1 if one else (total + size - 1) // size
    if pages > 5000:
        raise ExportError("超过原站分页上限，请缩小查询范围。")
    with private_csv() as (tmp, target):
        tmp.write(_encode(first, header=True))
        seen = set()
        count = 0
        for index in range(pages):
            if index:
                await asyncio.sleep(1)
            data = await read(index + 1) if index else first
            body = _encode(data)
            digest = hashlib.sha256(body.encode("utf-8")).digest()
            if (any(data.get(k) != first.get(k) for k in _STABLE) or not body or digest in seen):
                raise ExportError("原站报表已变化或出现重复页，未生成导出文件。")
            seen.add(digest)
            tmp.write(body)
            count += len(data["rows"])
        if not one and count != total:
            raise ExportError("记录条数与原站总数不符，未生成导出文件。")
        if pages > 1:
            await asyncio.sleep(1)
            last = await read(1)
            if any(last.get(k) != first.get(k) for k in (*_STABLE, "rows")):
                raise ExportError("导出期间首页已变化，未生成导出文件。")
    return dict(summary, status="exported", exported=count, pages=pages, page=base["page"] if one else None,
                path=str(target))
