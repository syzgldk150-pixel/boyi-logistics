"""Local-only synthetic exports. Never touch a business account or a user folder."""
import asyncio
import csv
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agent.boyi_mcp import bill_reconciliation as checks, prepayment
from scripts import boyi_bill_export as bills, boyi_report_export as files
from tests.test_boyi_mcp_prepayment import fixture

TODAY = "2026-12-30"
WHEN = TODAY + " 09:30:45"
ARGS = {"platform": "ronghui", "account_id": "price_default", "date_from": TODAY, "date_to": TODAY}


@pytest.fixture
def root(tmp_path, monkeypatch):
    target = tmp_path / "private"
    monkeypatch.setattr(files, "ROOT", target)
    monkeypatch.setattr(checks.asyncio, "sleep", AsyncMock())
    return target


def _envelope(query, items, *, footer=None, total=None, count=None):
    size = query.get("page_size", max(1, len(items)))
    start = (query.get("page", 1) - 1) * size
    return {"ok": True, "data": {**query, "fetched_at": WHEN, "page": query.get("page", 1),
                                  "page_size": size, "rows": items[start:start + size] if total != 0 else [],
                                  "columns": [{"field": k, "title": k} for k in items[0]],
                                  "total": len(items) if total is None else total, "footer": footer or {},
                                  **({"transaction_count": count} if count is not None else {})}}


def ronghui(q):
    common = {"CENTER_NAME": "中心", "SITE_NAME": "本站", "BALANCE_TYPE": "甲"}
    if q["action"] == "summary":
        return _envelope(q, [{**common, "BALANCE_CUR_MONEY": "-2.10"},
                             {**common, "BALANCE_TYPE": "乙", "BALANCE_CUR_MONEY": 0}])
    return _envelope(q, [{**common, "BALANCE_DATE": WHEN, "FINANCE_DATE": WHEN,
                          "BALANCE_ORDER": f"T{i}", "BALANCE_CUR_MONEY_TEXT": "-0.10",
                          "BALANCE_PRE_CONFIRM_MONEY": "8.10", "BALANCE_BACK_CONFIRM_MONEY": "8.00",
                          "BILL_CODE": "=bad"} for i in range(21)])


def workstation(source, calls, change=None):
    async def read(q):
        return source(q)

    async def invoke(args):
        calls.append(args)
        data = await prepayment.collect(args, read)
        if change:
            change(len(calls), data)
        return SimpleNamespace(isError=False, structuredContent={**data, "request_id": "a" * 32})
    return invoke


def test_verified_transaction_file_only_after_second_summary(root):
    calls = []
    out = asyncio.run(bills.export(ARGS, workstation(ronghui, calls)))
    path = Path(out["path"])
    assert path.parent == root and not path.stat().st_mode & 0o077
    with path.open(encoding="utf-8-sig", newline="") as source:
        table = list(csv.reader(source))
    assert len(table) == 22 and len({r[table[0].index("BALANCE_ORDER")] for r in table[1:]}) == 21
    assert all(row[-1] == "'=bad" for row in table[1:])
    assert out["exported"] == 21 and out["pages"] == 2 and out["summary_only_zero"] == 1
    assert out["detail_totals"]["net"] == "-2.10"
    assert [(q["action"], q.get("page")) for q in calls] == [
        ("summary", None), ("detail", 1), ("detail", 2), ("detail", 1), ("summary", None)]
    assert all(q["account_id"] == "price_default" and q["date_from"] == q["date_to"] == TODAY for q in calls)


@pytest.mark.parametrize("fault", ["duplicate", "category", "changed", "money", "date", "cancelled", "new_head",
                                   "partial", "duplicate_zero", "unreported", "hidden", "scope"])
def test_changed_pages_or_recalled_access_leave_no_file(root, fault):
    def change(i, data):
        a = data["accounts"][0]
        r = a["rows"][0]
        if i == 3:
            if fault == "cancelled":
                raise asyncio.CancelledError
            if fault == "duplicate":
                r["BALANCE_ORDER"] = "T0"
            if fault == "category":
                r["BALANCE_TYPE"] = "乙"
            if fault == "money":
                r["BALANCE_CUR_MONEY_TEXT"] = "0.10"
            if fault == "hidden":
                r["hidden"] = "unchecked"
            if fault == "unreported":
                r.update(BALANCE_CUR_MONEY_TEXT="-0.05", BALANCE_BACK_CONFIRM_MONEY="8.05")
            if fault == "date":
                r["BALANCE_DATE"] = "2026-01-01"
            if fault == "partial":
                data["complete"] = False
            if fault == "scope":
                a["account_id"] = "ronghui_daxiang_s"
        if i == 4 and fault == "new_head":
            r["BALANCE_ORDER"] = "T89"
        if i == 5 and fault == "changed":
            a["rows"][-1]["BALANCE_TYPE"] = "丙"
        if i == 5 and fault == "duplicate_zero":
            a["rows"].append(dict(a["rows"][-1]))
            a["total"] += 1

    with pytest.raises((files.ExportError, asyncio.CancelledError)):
        asyncio.run(bills.export(ARGS, workstation(ronghui, [], change)))
    assert not root.exists() or not list(root.iterdir())


@pytest.mark.parametrize("extra", [{"path": "/tmp"}, {"page": 1}, {"action": "balance"}, {"branch": "A"},
                                   {"date_from": "2026-02-30"}, {"account_id": "best_default"}])
def test_account_export_never_accepts_actions_or_user_paths(root, extra):
    query = AsyncMock()
    with pytest.raises(files.ExportError):
        asyncio.run(bills.export({**ARGS, **extra}, query))
    query.assert_not_awaited()
    assert not root.exists()


def test_yunda_level_one_checks_only_its_own_ledger_and_never_creates_csv(root):
    def source(q):
        assert q["action"] != "branches" and "filters" not in q
        group = {"branch_code": "101", "account_type_name": "资金", "department_name": "网点",
                 "super_group_name": "组"}
        if q["action"] == "summary":
            return _envelope(q, [{**group, "parent_project_name": "派件", "project_name_sub": "甲",
                                  "income": "", "expend": "0.10", "balance_inc_exp": "-0.10"}],
                             footer=["收入", "0", "支出", "0.10", "收支差", "-0.10"])
        return _envelope(q, [{**group, "project_name": "派件", "sub_project_name": "甲", "trade_time": WHEN,
                              "serial_no": "A", "old_amount": "1.10", "new_amount": "1.00",
                              "income": "", "expend": "0.10"}])

    args = {**ARGS, "platform": "yunda", "account_id": "yunda_default"}
    calls = []
    reply = asyncio.run(bills.verify(args, workstation(source, calls)))
    assert reply["status"] == "verified" and reply["verified_rows"] == 1 and reply["file_created"] is False
    assert [q.get("head_only") for q in calls] == [True, None, True]
    assert not root.exists() and "rows" not in reply and "path" not in reply


@pytest.mark.parametrize("fault", [None, "no_net", "missing_side", "wrong_net", "wrong_footer", "missing_label",
                                   "missing_branch", "missing_detail", "blank_transaction", "different_group"])
def test_yunda_blank_aggregate_sides_require_explicit_zero_and_the_complete_ledger(root, fault):
    import json
    from agent.boyi_mcp import report_chat

    def source(q):
        common = {"branch_code": "101", "account_type_name": "资金", "department_name": "网点",
                  "super_group_name": "合成"}
        if q["action"] == "summary":
            row = {**common, "parent_project_name": "派件", "project_name_sub": "甲", "income": "", "expend": "",
                   "balance_inc_exp": "0.00"}
            if fault == "no_net":
                row["balance_inc_exp"] = ""
            elif fault == "missing_side":
                del row["expend"]
            elif fault == "wrong_net":
                row["balance_inc_exp"] = "0.10"
            elif fault == "missing_label":
                row["parent_project_name"] = " "
            elif fault == "missing_branch":
                row["branch_code"] = None
            footer = ["收入", "0.10" if fault == "wrong_footer" else "0.00", "支出", "0", "收支差", "0"]
            return _envelope(q, [row], footer=footer)
        row = {**common, "project_name": "派件", "sub_project_name": "甲", "trade_time": WHEN, "serial_no": "A",
               "old_amount": "1.10", "new_amount": "1.00", "income": "", "expend": "0.10"}
        reverse = {**row, "serial_no": "B", "old_amount": "1.00", "new_amount": "1.10", "income": "0.10", "expend": ""}
        if fault == "blank_transaction":
            row.update(expend="", new_amount="1.10")
        elif fault == "different_group":
            reverse.update(sub_project_name="乙")
        return _envelope(q, [row, reverse], total=0 if fault == "missing_detail" else 2)

    args = {**ARGS, "platform": "yunda", "account_id": "yunda_default"}
    query = workstation(source, [])
    if fault:
        with pytest.raises(files.ExportError):
            asyncio.run(bills.export(args, query))
        assert not root.exists() or not list(root.iterdir())
        return
    reply = asyncio.run(bills.verify(args, query))
    assert reply["status"] == "verified" and reply["offset_groups"] == 1 and reply["verified_rows"] == 2
    assert all(prepayment._number(v) == 0 for v in reply["summary_totals"].values())
    assert reply["detail_totals"] == {"income": "0.1", "expense": "0.1", "net": "0.0"}
    assert "有实际收支" in report_chat.check_text(reply)
    assert "serial_no" not in json.dumps(reply) and not root.exists()
    result = asyncio.run(bills.export(args, query))
    assert result["exported"] == 2 and result["offset_groups"] == 1


def test_yunda_branch_reconciles_gross_cash_against_net_project(root):
    def source(q):
        if q["action"] == "branches":
            return fixture(q)
        assert q["filters"]["account"] == "division01"
        group = {"branch_code": "201", "branch_name": "测试分部", "account_type_name": "资金",
                 "department_name": "网点", "super_group_name": "组"}
        if q["action"] == "summary":
            return _envelope(q, [{**group, "parent_project_name": "派件", "project_name_sub": "甲",
                                  "income": "", "expend": "0.10", "balance_inc_exp": "-0.10"}],
                             footer=["收入", "0", "支出", "0.10", "收支差", "-0.10"])
        base = {**group, "project_name": "派件", "sub_project_name": "甲", "trade_time": WHEN}
        return _envelope(q, [{**base, "serial_no": "A", "old_amount": "1.10", "new_amount": "1.00",
                              "income": "", "expend": "0.10"},
                             {**base, "serial_no": "B", "old_amount": "1.00", "new_amount": "1.10",
                              "income": "0.10", "expend": ""},
                             {**base, "serial_no": "C", "old_amount": "1.10", "new_amount": "1.00",
                              "income": "", "expend": "0.10"}])

    args = {**ARGS, "platform": "yunda", "account_id": "yunda_default", "branch": "测试分部"}
    calls = []
    out = asyncio.run(bills.export(args, workstation(source, calls)))
    assert out["summary_totals"]["expense"] == "0.10" and out["detail_totals"]["expense"] == "0.2"
    assert out["branch_code"] == "201" and out["exported"] == 3
    assert calls[0]["branch"] == "测试分部" and all(c["branch"] == "201" for c in calls[1:])


@pytest.mark.parametrize("empty", (False, True))
def test_best_empty_and_balanced_documents(root, empty):
    def source(q):
        group = {"priceType": "派件", "balanceType": "结算"}
        if q["action"] == "summary":
            return _envelope(q, [{**group, "count": 1, "income": "0.10", "expend": "0", "net": "0.10"}],
                             count=0 if empty else 1, total=0 if empty else 1)
        return _envelope(q, [{**group, "calTime": WHEN, "balanceBefore": 1, "money": "0.10",
                              "balanceAfter": "1.10", "serialNumber": "A1"}], total=0 if empty else 1)

    args = {**ARGS, "platform": "best", "account_id": "best_default"}
    out = asyncio.run(bills.export(args, workstation(source, [])))
    if empty:
        assert out["status"] == "no_data" and "path" not in out and not root.exists()
    else:
        assert out["exported"] == 1 and out["status"] == "exported"


@pytest.mark.parametrize("mode,expected", [
    ("unique", "前 1 笔一致，与完整的 2 笔流水不符"),
    ("tied", "汇总分类与明细净额不符"),
    ("multiple", "汇总分类与明细净额不符"),
    ("new_summary", "核对期间原站汇总已变化"),
    ("other_group", "汇总分类与明细净额不符"),
])
def test_yunda_partial_timeline_is_only_a_diagnostic_and_leaves_no_file(root, mode, expected):
    calls = []
    args = {**ARGS, "platform": "yunda", "account_id": "yunda_default", "branch": "201"}

    def source(q):
        if q["action"] == "branches":
            return fixture(q)
        fields = {"branch_name": "测试分部", "branch_code": "201", "department_name": "网点",
                  "account_type_name": "资金", "super_group_name": "组"}
        if q["action"] == "summary":
            value = "0.20" if mode == "new_summary" and len(calls) == 3 else "0.10"
            return _envelope(q, [{**fields, "parent_project_name": "派件", "project_name_sub": "甲",
                                  "income": "", "expend": value, "balance_inc_exp": "-" + value}],
                             footer=["收入", "0", "支出", value, "收支差", "-" + value])
        rows = []
        for i in range(4 if mode == "multiple" else 2):
            stamp = WHEN if mode == "tied" else f"{TODAY} 08:30:0{i}"
            row = {**fields, "trade_time": stamp, "serial_no": f"S{i}", "project_name": "派件",
                   "sub_project_name": "乙" if mode == "other_group" else "甲",
                   "income": "", "expend": "0.10", "old_amount": "1.10", "new_amount": "1.00"}
            if i == 2:
                row.update(income="0.10", expend="", old_amount="1.00", new_amount="1.10")
            rows.append(row)
        return _envelope(q, list(reversed(rows)))

    with pytest.raises(files.ExportError, match=expected):
        asyncio.run(bills.export(args, workstation(source, calls)))
    assert [q["action"] for q in calls] == ["summary", "detail", "summary"]
    assert not root.exists() or not list(root.iterdir())
