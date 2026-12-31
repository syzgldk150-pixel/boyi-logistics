"""Verify one authorised prepayment scope against all original transactions."""
from __future__ import annotations

import asyncio
from collections import Counter, defaultdict
from datetime import datetime
from decimal import Decimal, localcontext

from agent.boyi_mcp import ToolProblem, prepayment as bills
from shared.finance.prepayment_detail import amount, entry_key, movement


class BillCheckError(ValueError):
    """Safe refusal without an upstream payload."""


def _require(ok, message="预付款原站明细或查询范围发生变化，未生成文件。"):
    if not ok:
        raise BillCheckError(message)


def _group(row, platform, *, summary):
    if platform == "ronghui":
        fields = ("CENTER_NAME", "SITE_NAME", "BALANCE_TYPE")
    elif platform == "yunda":
        projects = ("parent_project_name", "project_name_sub") if summary else ("project_name", "sub_project_name")
        fields = (*projects, "department_name", "account_type_name", "branch_code", "super_group_name")
    else:
        fields = ("priceType", "balanceType")
    values = tuple("" if row[k] is None else str(row[k]).strip() for k in fields)
    _require(all(values) if platform != "yunda" else bool(values[0] and values[4]))
    return values


def _same_summary(a, b):
    # The platform can change the order of fee types without changing their amounts.
    scope = ("platform", "account_id", "account", "branch_code", "branch", "status", "total", "columns",
             "date_basis", "detail", "totals", "transaction_count")
    return (all(a.get(k) == b.get(k) for k in scope)
            and Counter(tuple(sorted(row.items())) for row in a["rows"])
            == Counter(tuple(sorted(row.items())) for row in b["rows"]))


class _Ledger:
    def __init__(self, summary):
        self.platform = p = summary["platform"]
        self.args = summary["detail"]
        self.wanted, self.found = defaultdict(Decimal), defaultdict(Decimal)
        self.counts, self.expected_counts = Counter(), Counter()
        self.income, self.expense = Decimal(0), Decimal(0)
        self.entries = set()
        self.by_time = defaultdict(list)
        for row in summary["rows"]:
            group = _group(row, p, summary=True)
            key = {"ronghui": "BALANCE_CUR_MONEY", "yunda": "balance_inc_exp", "best": "net"}[p]
            self.wanted[group] += amount(row[key])
            if p == "best":
                self.expected_counts[group] += row["count"]

    def add(self, row):
        p, args = self.platform, self.args
        delta = movement(p, row)
        group = _group(row, p, summary=False)
        if p == "best":
            # A document may have multiple charges. Refuse indistinguishable entries across pages.
            key = tuple(sorted(row.items()))
        else:
            stamp, key = entry_key(p, row, args["date_from"], args["date_to"],
                                   date_type=args.get("date_type", "BALANCE_DATE"))
            if p == "yunda":
                self.by_time[datetime.fromisoformat(stamp)].append((group, delta))
        _require(key not in self.entries, "跨页发现重复流水或无法区分的明细，未生成文件。")
        self.entries.add(key)
        self.found[group] += delta
        self.counts[group] += 1
        self.income += max(delta, 0)
        self.expense += max(-delta, 0)

    def _earlier_match(self):
        """Explain a mismatch only at a unique whole timestamp, never use a partial ledger for export."""
        sums, different = defaultdict(Decimal), set(self.wanted)
        seen, matched = 0, None
        for stamp in sorted(self.by_time):
            for key, delta in self.by_time[stamp]:
                seen += 1
                sums[key] += delta
                if key in self.wanted and self.wanted[key] == sums[key]:
                    different.discard(key)
                else:
                    different.add(key)
            if not different:
                if matched is not None:
                    return None
                matched = seen
        return matched

    def verify(self, summary, count):
        _require(len(self.entries) == count)
        if self.platform == "best":
            _require(self.expected_counts == self.counts and count == summary["transaction_count"])
        if self.platform == "yunda" and self.wanted != self.found:
            earlier = self._earlier_match()
            if earlier is not None:
                raise BillCheckError(f"韵达汇总的分类净额仅与按交易时间排列的前 {earlier} 笔一致，"
                                     f"与完整的 {count} 笔流水不符。未删减流水，未生成文件。")
        # Some Ronghui summary rows are explicit zero categories without a transaction.
        unmatched = self.wanted.keys() - self.found.keys()
        _require((not unmatched or self.platform == "ronghui" and all(self.wanted[k] == 0 for k in unmatched))
                 and all(k in self.wanted and self.wanted[k] == v for k, v in self.found.items()),
                 "预付款汇总分类与明细净额不符，未生成文件。")
        if not count:
            return {"status": "no_data", "exported": 0, "summary_only_zero": len(unmatched)}
        net = self.income - self.expense
        totals = summary["totals"]
        _require(totals and net == amount(totals["net"]), "收支净额与原站合计不符，未生成文件。")
        if self.platform == "best":
            _require(self.income == amount(totals["income"]) and self.expense == amount(totals["expense"]))
        # A zero net does not imply zero activity. Count only offsetting groups proved by the full ledger.
        extra = {}
        if self.platform == "yunda":
            positives = {key for entries in self.by_time.values() for key, delta in entries if delta > 0}
            extra["offset_groups"] = sum(self.found[group] == 0 for group in positives)
        return {"status": "verified", "verified_rows": count, "groups": len(self.wanted), **extra,
                "summary_only_zero": len(unmatched), "detail_totals": bills._format_totals((self.income, self.expense, net)),
                "summary_totals": totals}


async def verify(args, query, *, today=None):
    """Use the full ledger checks without opening a file or returning individual records."""
    result = await reconcile(args, query, lambda _page: None, today=today)
    result.pop("exported", None)
    result["file_created"] = False
    if result["platform"] == "yunda":
        result["notice"] = "明细收支按逐笔统计，汇总按费用项目抵扣后统计。一级与分部不能相加。"
    return result


def _summary_request(args, start, end):
    request = {**args, "action": "summary", "date_from": start, "date_to": end}
    if request["platform"] == "yunda" and "branch" not in request:
        request["head_only"] = True
    return request


async def reconcile(args, query, consume, *, today=None):
    """The caller must discard buffered rows on any failure, including a change during the final read."""
    try:
        return await _reconcile(args, query, consume, today or datetime.now(bills._CLOCK).date())
    except BillCheckError:
        raise
    except (ArithmeticError, AttributeError, KeyError, ValueError, TypeError, ToolProblem):
        raise BillCheckError("预付款范围、字段或金额未能核对，未生成文件。") from None


async def _reconcile(args, query, consume, today):
    _require(isinstance(args, dict) and {"platform", "account_id"} <= args.keys()
             <= {"platform", "account_id", "branch", "date_type", "date_from", "date_to"})
    targets, _, start, end = bills._scope({**args, "action": "detail"}, today)
    _require(len(targets) == 1)
    request = _summary_request(args, start, end)
    calls = 0

    async def read(params):
        nonlocal calls
        if calls:
            await asyncio.sleep(1)
        calls += 1
        data = bills.validate_result(params, await query(params), today=today)
        units = [u for u in data["accounts"] if ("branch" in u) == ("branch" in params)]
        _require(len(units) == 1, "指定账号或分部的预付款账单范围不唯一，未生成文件。")
        if units[0]["status"] == "failed":
            phase = "汇总" if params["action"] == "summary" else "明细"
            raise BillCheckError(f"预付款{phase}读取失败，{units[0]['reason']}未生成文件。")
        _require(units[0]["status"] in ("read", "no_data"))
        return units[0]

    summary = await read(request)
    ledger = _Ledger(summary)
    request = _summary_request(summary["detail"], start, end)
    base = summary["detail"]
    first = await read({**base, "page": 1})
    scope = ("platform", "account_id", "account", "branch", "branch_code", "date_basis")
    _require(all(summary.get(k) == first.get(k) for k in scope))
    result = {k: first[k] for k in (*scope, "total", "fetched_at") if k in first}
    result.update(date_from=start, date_to=end)
    total = first["total"]
    pages = max(1, (total + 19) // 20)
    _require(pages <= 10000, "明细超过原站分页上限，请缩短日期范围。")
    stable = (*scope, "columns", "total", "status")
    count = 0
    for num in range(1, pages + 1):
        data = first if num == 1 else await read({**base, "page": num})
        _require(all(data.get(k) == first.get(k) for k in stable))
        with localcontext() as ctx:
            ctx.prec = 40
            for row in data["rows"]:
                ledger.add(row)
        if data["rows"]:
            consume(data)
        count += len(data["rows"])
    _require(count == total)
    if pages > 1:
        last = await read({**base, "page": 1})
        _require(all(last.get(k) == first.get(k) for k in (*stable, "rows")),
                 "翻页期间首屏流水已变化，未生成文件。")
    final = await read(request)
    _require(_same_summary(summary, final), "核对期间原站汇总已变化，未生成文件。")
    result["summary_checked_at"] = final["fetched_at"]
    with localcontext() as ctx:
        ctx.prec = 40
        result.update(ledger.verify(summary, count))
    result.update(pages=pages)
    return result
