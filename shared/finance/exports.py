"""Bookkeeper exports (代账导出): report data → one xlsx sheet. Reads only existing reports."""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Mapping

from shared.finance.assets.imports import IMPORT_COLUMNS
from shared.finance.auxiliary.reports import query_aux_report
from shared.finance.errors import FinanceValidationError
from shared.finance.xlsx import write_xlsx

EXPORT_KINDS = ("asset-template", "assets", "asset-ledger", "asset-report", "opening-balances", "trial-balance", "journal", "ledger", "profit-loss", "balance-sheet", "cash-flow", "waybill-margin", "aging", "statement",
                "aux-balance", "aux-ledger", "multi-column")
_SIDES = ("opening_debit", "opening_credit", "period_debit", "period_credit", "closing_debit", "closing_credit")


def _n(value: Any) -> Decimal | str:
    return "" if value in (None, "") else Decimal(str(value))


def _q(params: Mapping[str, str], name: str) -> str:
    return str(params.get(name) or "").strip()


def _asset_export(repository, kind, params):
    if kind == "asset-template":
        return "存量资产导入模板.xlsx", write_xlsx(
            "存量资产", [list(IMPORT_COLUMNS.values())], widths=[22] * len(IMPORT_COLUMNS)
        )
    month = _q(params, "month")
    if kind == "asset-ledger":
        key = _q(params, "id")
        if not key.isdigit() or len(key) > 18:
            raise FinanceValidationError("请选择资产。")
        data = repository.asset_ledger(int(key), month, start=_q(params, "start"))
        title = f"资产明细账-{data['asset']['code']}-{month}"
        rows = [["月份", "摘要", "原值借方", "原值贷方", "原值余额", "折旧借方", "折旧贷方", "折旧余额", "净值"]]
        rows += [
            [
                r["month"],
                r["summary"],
                *[
                    _n(r[k])
                    for k in (
                        "original_debit",
                        "original_credit",
                        "original_balance",
                        "accum_debit",
                        "accum_credit",
                        "accum_balance",
                        "net_value",
                    )
                ],
            ]
            for r in data["rows"]
        ]
    else:
        report = kind == "asset-report"
        data = (
            repository.depreciation_report(month, by=_q(params, "by") or "category")
            if report
            else repository.list_assets(
                month, query=_q(params, "q"), include_disposed=_q(params, "include_disposed") == "1"
            )
        )
        title = ("折旧统计-" if report else "资产卡片-") + month
        keys = ("original_value", "accumulated_start", "this_month", "accumulated_end", "net_value", "year_to_date")
        rows = [
            [
                "编码",
                "名称",
                "类别",
                "部门",
                "状态或数量",
                "原值",
                "期初累计折旧",
                "本月折旧",
                "期末累计折旧",
                "净值",
                "本年折旧",
            ]
        ]
        for r in data["rows"]:
            state = r.get("count", r.get("status_text", "已生成" if r.get("generated") else "未生成"))
            rows.append(
                [
                    r["code"],
                    r["name"],
                    r.get("category_name", ""),
                    r.get("department", ""),
                    state,
                    *[_n(r[k]) for k in keys],
                ]
            )
        rows.append(["合计", "", "", "", "", *[_n(data["totals"].get(k)) for k in keys]])
    return title + ".xlsx", write_xlsx(title[:31], rows, widths=[18] * len(rows[0]))


def build_export(repository: Any, kind: str, params: Mapping[str, str]) -> tuple[str, bytes]:
    """Return ``(file name, xlsx bytes)`` for one report and its query parameters."""

    if kind not in EXPORT_KINDS:
        raise FinanceValidationError("导出类型无效。")
    rows: list[list[Any]]
    if kind in ("assets","asset-template","asset-ledger","asset-report"):
        return _asset_export(repository, kind, params)
    if kind == "opening-balances":
        return repository.opening_balances_xlsx(blank=_q(params, "blank") == "1")
    if kind in ("aux-balance", "aux-ledger", "multi-column"):
        return _aux_export(repository, kind, params)
    if kind == "trial-balance":
        data = repository.trial_balance(_q(params, "month"), include_zero=_q(params, "include_zero") == "1")
        rows = [["科目代码", "科目名称", "期初借方", "期初贷方", "本期借方", "本期贷方", "期末借方", "期末贷方"]]
        rows += [[r["code"], r["name"], *(_n(r[k]) for k in ("opening_debit", "opening_credit", "period_debit", "period_credit",
                                                            "closing_debit", "closing_credit"))] for r in data["rows"]]
        t = data["totals"]
        rows.append(["合计", "", *(_n(t[k]) for k in ("opening_debit", "opening_credit", "period_debit", "period_credit",
                                                      "closing_debit", "closing_credit"))])
        name, widths = f"科目余额表-{data['month']}", (12, 24, 14, 14, 14, 14, 14, 14)
    elif kind == "journal":
        data = repository.journal(_q(params, "month"))
        rows = [["日期", "凭证号", "状态", "摘要", "科目代码", "科目名称", "往来单位", "运单号", "网点", "业务线", "借方", "贷方"]]
        for v in data["vouchers"]:
            for line in v["lines"]:
                rows.append([v["posting_date"], v["voucher_no"], {"submitted": "已提交", "cancelled": "已作废"}.get(v["status"], v["status"]),
                             line["summary"], line["account_code"], line.get("account_name", ""), line.get("party_name") or "",
                             line["waybill_no"] or "", line["site_code"] or "", line["business_line"] or "",
                             _n(line["debit"]), _n(line["credit"])])
        name, widths = f"序时账-{data['month']}", (12, 18, 8, 30, 10, 16, 14, 16, 10, 10, 14, 14)
    elif kind == "ledger":
        data = repository.account_ledger(_q(params, "account"), start_date=_q(params, "start"), end_date=_q(params, "end"))
        rows = [["日期", "凭证号", "科目", "摘要", "运单号", "借方", "贷方", "方向", "余额"],
                [data["start_date"], "", "", "期初余额", "", "", "", data["opening"]["direction"], _n(data["opening"]["balance"])]]
        rows += [[r["posting_date"], r["voucher_no"], f"{r['account_code']} {r['account_name']}", r["summary"], r["waybill_no"] or "",
                  _n(r["debit"]), _n(r["credit"]), r["direction"], _n(r["balance"])] for r in data["rows"]]
        rows.append([data["end_date"], "", "", "本期合计 / 期末余额", "", _n(data["totals"]["debit"]), _n(data["totals"]["credit"]),
                     data["closing"]["direction"], _n(data["closing"]["balance"])])
        name, widths = f"明细账-{data['account']['code']}-{data['start_date']}-{data['end_date']}", (12, 18, 20, 30, 16, 14, 14, 6, 14)
    elif kind == "profit-loss":
        split = _q(params, "split") or None
        data = repository.profit_loss(_q(params, "month"), split=split, scope=_q(params, "scope") or "month")
        if split:
            rows = [["项目", *(c["label"] for c in data["columns"]), "合计"]]
            rows += [[r["label"], *(_n(r["values"][c["key"]]) for c in data["columns"]), _n(r["total"])] for r in data["rows"]]
            label = {"site_code": "按网点", "business_line": "按业务线"}[split]
            name, widths = f"利润表-{label}-{data['month']}", (22, *([14] * (len(data["columns"]) + 1)))
        else:
            rows = [["项目", "本月金额", "本年累计"]] + [[r["label"], _n(r["month"]), _n(r["year_to_date"])] for r in data["rows"]]
            name, widths = f"利润表-{data['month']}", (22, 16, 16)
    elif kind == "balance-sheet":
        data = repository.balance_sheet(_q(params, "month"))
        rows = [["项目", "期末余额"]]
        for title, items, total, label in (("资产", data["assets"], data["total_assets"], "资产合计"),
                                           ("负债", data["liabilities"], data["total_liabilities"], "负债合计"),
                                           ("所有者权益", data["equity"], data["total_equity"], "所有者权益合计")):
            rows.append([title, ""])
            rows += [[f"  {item['label']}", _n(item["amount"])] for item in items]
            rows.append([label, _n(total)])
        rows.append(["负债和所有者权益总计", _n(data["total_liabilities_and_equity"])])
        name, widths = f"资产负债表-{data['month']}", (28, 16)
    elif kind == "cash-flow":
        data = repository.cash_flow(_q(params, "month"))
        if not data["complete"]:
            raise FinanceValidationError("现金流尚未全部确认或净额不符，不能导出。", code="CASH_FLOW_INCOMPLETE")
        rows = [["项目", "流入", "流出", "净额"]]
        for r in data["rows"]:
            rows.append([f"{r['label']}现金流量", _n(r["inflow"]), _n(r["outflow"]), _n(r["net"])])
            rows += [[f"  {d['account']}", "", "", _n(d["amount"])] for d in r["details"]]
        rows.append(["现金净增加额", "", "", _n(data["net_change"])])
        name, widths = f"现金流量表-{data['month']}", (28, 14, 14, 14)
    elif kind == "waybill-margin":
        data = repository.waybill_margin(start_date=_q(params,"start"), end_date=_q(params,"end"),
                   filters={field: _q(params,field) for field in ("site_code","business_line","party_id","project_id")}, export=True)
        rows = [["运单号", "收入", "运单级成本", "毛利","毛利率（%）"]]
        rows += [[r["waybill_no"],_n(r["revenue"]),_n(r["cost"]),_n(r["margin"]),_n(data["rates"][r["waybill_no"]])] for r in data["rows"]]
        for key,label in (("totals","已归集合计"),("unassigned","未归集"),("coverage","全部收入与成本")):
            rows.append([label,*[_n(data[key][field]) for field in ("revenue","cost","margin")],""])
        name, widths = f"单票毛利-{data['start_date']}-{data['end_date']}", (20,14,14,14,14)
    elif kind == "aging":
        data = repository.aging(as_of=_q(params, "as_of"), kind=_q(params, "kind") or "receivable")
        keys = ("0_30", "31_60", "61_90", "over_90", "unapplied", "total")
        rows = [["往来单位", "类型", "0-30天", "31-60天", "61-90天", "90天以上", "未核销款", "合计"]]
        rows += [[r["party_name"], r["party_type"], *(_n(r[k]) for k in keys)] for r in data["rows"]]
        rows.append(["合计", "", *(_n(data["totals"][k]) for k in keys)])
        name, widths = f"{'应收' if data['kind'] == 'receivable' else '应付'}账龄-{data['as_of']}", (20, 10, 14, 14, 14, 14, 14, 14)
    else:
        party = str(params.get("party_id") or "")
        if not party.isdigit():
            raise FinanceValidationError("往来单位无效。")
        data = repository.party_statement(party_id=int(party), start_date=_q(params, "start"), end_date=_q(params, "end"))
        rows = [["日期", "凭证号", "科目", "运单号", "摘要", "增加", "减少", "余额"]]
        rows += [[r["posting_date"], r["voucher_no"] or "", f"{r['account_code']} {r['account_name']}", r["waybill_no"] or "",
                  r["summary"], _n(r["increase"]), _n(r["decrease"]), _n(r["balance"])] for r in data["rows"]]
        for title, balances in (("期初",data.get("opening",{})), ("期末",data.get("closing",{}))):
            rows += [[title, "", code, "", "", "", "", _n(value)] for code,value in balances.items()]
        if data.get("allocations"):
            rows.append(["核销日期", "核销编号", "科目", "", "备注", "核销金额（不计余额）"])
            rows += [[item["allocation_date"], str(item["id"]), item["account_code"], "", item["remark"] or "", _n(item["total_amount"])]
                     for item in data["allocations"]]
        name, widths = f"对账单-{data['party']['name']}-{data['start_date']}-{data['end_date']}", (12, 18, 20, 16, 30, 14, 14, 14)
    return f"{name}.xlsx", write_xlsx(name[:31], rows, widths=widths)


def _ledger_line(row: dict[str, Any], *middle: Any) -> list[Any]:
    """One 明细账 line; 期初、本月合计、本年累计 rows carry no voucher."""

    return [row["posting_date"], row.get("voucher_no") or "", *middle, row["summary"],
            _n(row.get("debit")), _n(row.get("credit")), row["direction"], _n(row["balance"])]


def _aux_export(repository: Any, kind: str, params: Mapping[str, str]) -> tuple[str, bytes]:
    """财务第⑥期辅助核算：辅助余额表（含多辅助）、辅助明细账、多栏账."""

    data = query_aux_report(repository, kind, params)
    if kind == "aux-balance":
        names = data["category_names"]
        ytd = _q(params, "ytd") == "1"
        sides = _SIDES[:4] + (("ytd_debit", "ytd_credit") if ytd else ()) + _SIDES[4:]
        head = ["期初借方", "期初贷方", "本期借方", "本期贷方", *(["本年累计借方", "本年累计贷方"] if ytd else []), "期末借方", "期末贷方"]
        rows: list[list[Any]] = [[*names, "科目代码", "科目名称", *head]]
        subtotals = {r["key1"]: r for r in data["subtotals"]} if len(names) == 1 else {}
        for index, r in enumerate(data["rows"]):
            rows.append([*(r[f"label{i + 1}"] for i in range(len(names))), r["account_code"], r["account_name"],
                         *(_n(r[k]) for k in sides)])
            if len(names) == 1 and (index + 1 == len(data["rows"]) or data["rows"][index + 1]["key1"] != r["key1"]):
                subtotal = subtotals[r["key1"]]
                rows.append([r["label1"], "", "小计", *(_n(subtotal[k]) for k in sides)])
        rows.append(["合计", *([""] * (len(names) + 1)), *(_n(data["totals"][k]) for k in sides)])
        title = "多辅助余额表" if len(names) == 2 else "辅助余额表"
        name = f"{title}-{'×'.join(names)}-{data['start_month']}-{data['end_month']}"
        widths: tuple[int, ...] = (*([16] * len(names)), 12, 20, *([14] * len(head)))
    elif kind == "aux-ledger":
        rows = [["日期", "凭证号", "科目", "摘要", "借方", "贷方", "方向", "余额"]]
        rows += [_ledger_line(r, f"{r['account_code']} {r['account_name']}" if r.get("account_code") else "") for r in data["rows"]]
        name = f"辅助明细账-{data['category_name']}-{data['label']}-{data['start_month']}-{data['end_month']}"
        widths = (12, 18, 22, 30, 14, 14, 6, 14)
    else:
        columns = data["columns"]
        rows = [["日期", "凭证号", "摘要", "借方", "贷方", "方向", "余额", *(f"{c['code']} {c['name']}" for c in columns)]]
        for r in data["rows"]:
            line = _ledger_line(r)
            rows.append([*line, *(_n(r.get("columns", {}).get(c["code"])) for c in columns)])
        name = f"多栏账-{data['account']['code']}-{data['start_month']}-{data['end_month']}"
        widths = (12, 18, 30, 14, 14, 6, 14, *([14] * len(columns)))
    safe = name.replace("/", "-").replace("\\", "-")
    return f"{safe}.xlsx", write_xlsx(safe[:31], rows, widths=widths)
