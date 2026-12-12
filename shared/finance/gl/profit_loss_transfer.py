"""当月损益按辅助组合结转。历史差额只作提示，不能挤入本月损益。"""
from __future__ import annotations

from collections import Counter
from decimal import Decimal
from typing import Any

from shared.finance.db import fetchall
from shared.finance.gl.vouchers import MAX_LINES, amount_text

ZERO = Decimal("0")
FIELDS = ("account_code", "site_code", "business_line", "party_id", "project_id")


def _balances(cursor: Any, month: str, *, own: str | None = None, history: bool = False) -> list[dict[str, Any]]:
    # net 已包含当月所有有效结转，历史月份不参与测算。
    scope = "g.period_month < %s AND p.status='closed'" if history else "g.period_month = %s"
    cursor.execute(
        "SELECT g.period_month, g.account_code, a.name, a.normal_balance, NULLIF(g.site_code,'') AS site_code,"
        " NULLIF(g.business_line,'') AS business_line, g.party_id, g.project_id,"
        " MAX(pr.name) AS project_name, MAX(pa.name) AS party_name,"
        " SUM(g.debit-g.credit) AS net,"
        " SUM(CASE WHEN v.ref_type='transfer_template' AND v.ref_id=%s THEN g.debit-g.credit ELSE 0 END) AS posted"
        " FROM finance_gl_entries g JOIN finance_accounts a ON a.code=g.account_code"
        " JOIN finance_vouchers v ON v.id=g.voucher_id JOIN finance_periods p ON p.period_month=g.period_month"
        " LEFT JOIN finance_projects pr ON pr.id=g.project_id LEFT JOIN finance_parties pa ON pa.id=g.party_id"
        f" WHERE g.is_cancelled=0 AND a.root_type='profit_loss' AND {scope}"
        " GROUP BY g.period_month, g.account_code, a.name, a.normal_balance, NULLIF(g.site_code,''),"
        " NULLIF(g.business_line,''), g.party_id, g.project_id HAVING net<>0 OR posted<>0"
        " ORDER BY g.period_month, g.account_code, site_code, business_line, g.party_id, g.project_id",
        (own, month),
    )
    return fetchall(cursor)


def _line(row: dict[str, Any], signed: Decimal, summary: str) -> dict[str, Any]:
    return {**{field: row.get(field) for field in FIELDS}, "summary": summary,
            "debit": amount_text(signed) if signed > 0 else "", "credit": amount_text(-signed) if signed < 0 else ""}


def measure_profit_loss(cursor: Any, template: dict[str, Any], month: str, offset: str) -> dict[str, Any]:
    rows = _balances(cursor, month, own=f"{template['id']}:{month}")
    summary = (template["summary"] or "结转损益").replace("{月份}", month).replace("{年份}", month[:4])
    separate = template["content"].get("separate")
    parts: dict[str, list[dict[str, Any]]] = {"income": [], "expense": [], "all": []}
    should = posted = pending = ZERO
    for row in rows:
        net, own = Decimal(row["net"]), Decimal(row["posted"])
        should += abs(net - own)
        posted += abs(own)
        pending += abs(net)
        if net:
            part = ("income" if row["normal_balance"] == "credit" else "expense") if separate else "all"
            parts[part].append(row)
    proposals = []
    for part, sources in parts.items():
        label = summary + {"income": "（收入）", "expense": "（支出）", "all": ""}[part]
        # 按查询的固定顺序分批，每批预留一行本年利润。保存一张后页面重新测算。
        for start in range(0, len(sources), MAX_LINES - 1):
            batch = sources[start:start + MAX_LINES - 1]
            lines = [_line(row, -Decimal(row["net"]), label) for row in batch]
            net = sum((Decimal(row["net"]) for row in batch), ZERO)
            if net:
                lines.append(_line({"account_code": offset}, net, label))
            lines.sort(key=lambda line: (not line["debit"], line["account_code"]))
            proposals.append({"part": part, "summary": label, "lines": lines})
    return {"should_total": amount_text(should), "already_total": amount_text(posted),
            "pending_total": amount_text(pending), "proposals": proposals}


def matches_proposal(lines: list[dict[str, Any]], proposals: list[dict[str, Any]]) -> bool:
    """Inactive objects may only be cleared by an exact current batch, including its balancing line."""
    def signature(items):
        return Counter(tuple(item.get(field) for field in FIELDS)
                       + (Decimal(item["debit"] or 0), Decimal(item["credit"] or 0)) for item in items)

    actual = signature(lines)
    return any(actual == signature(proposal["lines"]) for proposal in proposals)


def profit_checks(cursor: Any, month: str) -> list[dict[str, Any]]:
    def detail(row):
        net = Decimal(row["net"])
        return (f"{row['period_month']} {row['account_code']} {row['name']}（网点 {row['site_code'] or '未指定'}、"
                f"业务线 {row['business_line'] or '未指定'}、项目 {row['project_name'] or row['project_id'] or '未指定'}、"
                f"往来单位 {row['party_name'] or row['party_id'] or '未指定'}）{'借' if net > 0 else '贷'} {abs(net):.4f}")

    current = _balances(cursor, month)
    checks = [{"key": "profit_loss_transferred", "group": "transfer", "label": "当月损益各辅助组合已结平",
               "ok": not current, "blocking": True,
               "detail": ("请在“期末结转”页生成结转损益凭证。未结转：" + "；".join(map(detail, current))) if current else ""}]
    history = _balances(cursor, month, history=True)
    if history:
        checks.append({"key": "profit_loss_history", "group": "transfer", "label": "历史已结账月份辅助差额（不计入本月）",
                       "ok": False, "blocking": False, "detail": "；".join(map(detail, history))})
    return checks
