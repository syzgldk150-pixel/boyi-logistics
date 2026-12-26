"""Short-lived pages of an authorized operations review. Nothing is written to disk."""
from __future__ import annotations

from collections import Counter
from time import monotonic
from uuid import uuid4

from agent.boyi_mcp import ToolProblem

PAGE_SIZE = 20
MAX_REPORTS = 4
MAX_ROWS = 30000
AGE_SECONDS = 900
SECTIONS = ("manual", "money", "verification", "todo", "all")


def _reason(item):
    if (item.get("next") in {"human_funds", "verify_funds"} or item.get("funds") in {"due", "unknown"}
            or item.get("risk") == "money" or item.get("reason") in {"funds_due", "funds_unknown"}):
        return "money"
    if item.get("status") in {"unknown", "partial", "printing", "verify_print", "pending"}:
        return "verification"
    return "manual"


def _page(rows, offset):
    if offset >= len(rows) and offset != 0:
        raise ToolProblem("页码超出本次清单范围。")
    return {"total": len(rows), "offset": offset, "items": rows[offset:offset + PAGE_SIZE],
            "next_offset": offset + PAGE_SIZE if offset + PAGE_SIZE < len(rows) else None}


class Reports:
    """One cache per authenticated stdio process. Recheck the live grant on every access."""

    def __init__(self):
        self._reports = {}

    def _trim(self):
        now = monotonic()
        for key in list(self._reports):
            if self._reports[key][0] <= now:
                del self._reports[key]

    def add(self, result, scope):
        self._trim()
        operations = result["operations"]
        if len(operations) > MAX_ROWS:
            raise ToolProblem("清单过大，请按平台分批查询。")
        while self._reports and (len(self._reports) >= MAX_REPORTS or
                                 sum(len(r[2]) for r in self._reports.values()) + len(operations) > MAX_ROWS):
            del self._reports[next(iter(self._reports))]
        key = str(uuid4())
        indices = result["manual_indices"]
        manual = [{"index": index, "review": _reason(operations[index]), **operations[index]} for index in indices]
        todo = result.get("todo_indices", [])
        self._reports[key] = (monotonic() + AGE_SECONDS, scope, operations, manual, todo)
        counts = Counter(row["review"] for row in manual)
        return {**{k: v for k, v in result.items() if k not in {"operations", "manual_indices", "todo_indices"}},
                "report_id": key, "expires_in_seconds": AGE_SECONDS, "operations_total": len(operations),
                "manual_total": len(manual), "money_total": counts["money"], "verification_total": counts["verification"],
                "other_review_total": counts["manual"], "manual": _page(manual, 0),
                "todo_total": len(todo),
                "not_started_total": sum(operations[i]["status"] == "not_started" for i in todo),
                "notice": "按事项计数，一票可有多项。先查 coverage，再查 manual 与 todo。待办含本次未执行项，"
                          "不代表有权提交。之前的结果不明时先查原记录，禁止重发。"}

    def page(self, scope, *, report_id, section="manual", offset=0):
        self._trim()
        record = self._reports.get(report_id)
        if not record or record[1] != scope or section not in SECTIONS or type(offset) is not int or offset < 0:
            raise ToolProblem("清单已过期、权限已变化或页码无效，请重新查询。")
        _, _, operations, manual, todo = record
        if section in {"all", "todo"}:
            page = _page(todo if section == "todo" else range(len(operations)), offset)
            page["items"] = [{"index": idx, **operations[idx]} for idx in page["items"]]
        else:
            rows = manual if section == "manual" else [row for row in manual if row["review"] == section]
            page = _page(rows, offset)
        return {"report_id": report_id, "section": section, **page}
