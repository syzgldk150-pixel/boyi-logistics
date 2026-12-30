"""Apply reviewed evidence to a snapshot, then build branch-only figures and exports."""

from collections import defaultdict
from decimal import Decimal

from shared.finance.db import request_sha256
from shared.finance.models import parse_month
from shared.finance.xlsx import write_xlsx
from shared.finance.yunda_source import cents, check, ordered

COSTS = {"assessment", "penalty"}


def _figures(rows, blocked):
    sums = defaultdict(int)
    numbers = set()
    for row in rows:
        kind = row["kind"]
        amount = row["amount"]
        sums[kind] += amount
        if kind == "fee":
            numbers.add(row["number"])
        if kind == "credit" and row.get("held"):
            sums["held"] += amount
        if kind in COSTS:
            check(type(row["paid"]) is int, "存在尚未核实的扣款状态。")
            sums[kind + "_paid"] += row["paid"]
            sums["collected"] += row.get("collected", 0)
    fees, credit = sums["fee"], sums["credit"]
    paid = sums["assessment_paid"] + sums["penalty_paid"]
    costs = sums["assessment"] + sums["penalty"]
    due = costs - paid - sums["collected"]
    fee_change = None if blocked else fees - (credit - sums["held"])
    delta = None if blocked else fee_change - due + sums["adjustment"]
    return dict(count=len(numbers), fee=fees, credit=credit, held=sums["held"], fee_change=fee_change,
                assessment=sums["assessment"], penalty=sums["penalty"], paid=paid, costs=costs,
                assessment_paid=sums["assessment_paid"], penalty_paid=sums["penalty_paid"],
                collected=sums["collected"], due=due, adjustment=sums["adjustment"],
                return_service=sums["return_service"], net=fees + sums["return_service"] - costs,
                delta=delta, original_net=credit + sums["return_service"] - paid)


def _previous(line, prior):
    # Exact shipment evidence only. Case references never create an automatic link.
    return [d for d in prior if line["number"] and line["number"] == d["number"]
            and line["project"] == d["project"] and line["sub"] == d["sub"]]


def statement(snapshot, decisions=()):
    month = snapshot["month"]
    by_key = defaultdict(dict)
    earlier = []
    for d in decisions:
        if d["month"] == month:
            check(d["kind"] not in by_key[d["key"]], "同一笔明细存在重复处理。")
            by_key[d["key"]][d["kind"]] = d
        elif d["month"] < month and d["kind"] == "collect":
            earlier.append(d)
    branches = {code: {"code": code, "name": name, "rows": []} for code, name in snapshot["branches"].items()}
    pending, excluded, actions = [], [], []
    for source in snapshot["lines"]:
        line = dict(source)
        reviews = by_key.pop(line["key"], {})
        for kind in ("claim", "collect", "resolve"):
            if kind in reviews:
                actions.append(reviews[kind])
        if "claim" in reviews:
            claim = reviews["claim"]
            check(line["state"] == "claim" and line["kind"] == "assessment"
                  and line["amount"] == claim["amount"] and claim["branch"] in branches,
                  "测评原始依据或责任分部发生变化，请复核认领记录。")
        if line["state"] == "excluded":
            check(not reviews, "已处理项目的归属有变，请先核实原记录。")
            excluded.append(line)
            continue
        if line["state"] == "claim" and (claim := reviews.get("claim")):
            line.update(branch=claim["branch"], state="ready", source="财务已认领测评", reason="")
        if line["kind"] in COSTS:
            prior = _previous(line, earlier)
            if line["state"] == "ready" and prior and line["paid"] > 0:
                line.update(state="late", reason="存在往期补收，本期又有平台实扣，待确认处理")
            if line["state"] in ("late", "refund"):
                line.update(previous=prior, offset=None)
            if paid := reviews.get("collect"):
                check(line["state"] == "ready" and line["branch"] == paid["branch"]
                      and line["amount"] - line["paid"] == paid["amount"], "原扣款证据有变，需复核已补收记录。")
                line["collected"] = paid["amount"]
        if resolve := reviews.get("resolve"):
            branch = resolve["branch"]
            check(line["state"] in ("late", "refund") and branch in branches,
                  "跨期处理对应的原始依据或分部有变，请先核对。")
            branches[branch]["rows"].append({
                "key": line["key"], "kind": "adjustment", "branch": branch, "number": line["number"],
                "serial": line["serial"], "project": line["project"], "sub": line["sub"],
                "time": line["time"], "amount": resolve["amount"], "source": "人工确认",
                "period": resolve["period"], "state": "ready", "paid": None, "reason": "",
            })
            if line["state"] == "refund":
                continue
            line.update(state="ready", reason="按实扣保留，跨期处理另列")
        if line["state"] != "ready":
            pending.append(line)
            # A late debit stays with the actual payer. No offset is inferred.
            if line["state"] != "late":
                continue
        check(line["branch"] in branches, "原责任分部已变化，请复核。")
        branches[line["branch"]]["rows"].append(line)
    check(not by_key, "新数据缺少已人工处理的原始流水，请先核实新旧证据。")
    blocked = snapshot["checks"]["fee_unbounded"]
    for item in branches.values():
        item["rows"] = ordered(item["rows"])
        item["summary"] = _figures(item["rows"], blocked)
    totals = _figures([row for b in branches.values() for row in b["rows"]], blocked)
    return {"month": month, "checks": snapshot["checks"], "branches": list(branches.values()), "totals": totals,
            "pending": pending, "actions": actions, "excluded": excluded,
            "revision": request_sha256("branch-review", month, [snapshot, list(decisions)])}


def decision(doc, body, actor):
    """All facts except the explicit review fields come from the immutable server snapshot."""
    check(body.get("revision") == doc["revision"], "明细已更新，请重新读取后确认。")
    kind, key, branch = body.get("kind"), body.get("key"), body.get("branch")
    check(kind in ("claim", "collect", "resolve"), "未知的处理方式。")
    check(isinstance(key, str) and isinstance(branch, str) and branch in {b["code"] for b in doc["branches"]},
          "请选择当前账套内的有效分部和流水。")
    allowed = {"revision", "kind", "key", "branch", "reason"}
    if kind in ("collect", "resolve"):
        allowed.add("amount")
    if kind == "resolve":
        allowed.update(("period", "previous_id"))
    check(not body.keys() - allowed, "处理参数无效。")
    rows = (r for b in doc["branches"] for r in b["rows"]) if kind == "collect" else iter(doc["pending"])
    line = next((r for r in rows if r["key"] == key and r["kind"] in COSTS), None)
    check(line and not any(a["key"] == key and a["kind"] == kind for a in doc["actions"]), "未找到可处理的原始流水。")
    reason = body.get("reason")
    check(isinstance(reason, str) and 0 < len(reason.strip()) <= 300, "请填写核对依据，最多 300 字。")
    result = {k: line[k] for k in ("key", "number", "project", "sub", "serial")}
    result.update(month=doc["month"], branch=branch, kind=kind, actor=actor.label, reason=reason.strip())
    if kind == "claim":
        check(line["state"] == "claim" and line["kind"] == "assessment" and line["paid"] == 0,
              "只能认领尚未扣至分部的测评。")
        result.update(amount=line["amount"])
    elif kind == "collect":
        check(line["branch"] == branch and line["state"] == "ready" and line["amount"] > line["paid"]
              and not line.get("collected"), "该笔没有可登记的补收。")
        amount = cents(body.get("amount"))
        check(amount == line["amount"] - line["paid"], "请核实本笔实际补收金额，须与未收金额一致。")
        result.update(amount=amount)
    else:
        check(line["state"] in ("late", "refund"), "仅可处理跨期迟扣或退回。")
        period = parse_month(body.get("period"))
        amount = cents(body.get("amount"))
        check(period <= doc["month"] and abs(amount) <= abs(line["amount"]), "关联账期或调整金额超出范围。")
        prev = body.get("previous_id")
        if "previous_id" in body or line.get("previous"):
            check(type(prev) is int and prev > 0, "请选择关联的原始补收记录。")
            match = next((h for h in line["previous"] if h["id"] == prev), None)
            check(match and match["month"] == period and match["branch"] == branch
                  and abs(amount) <= match["amount"], "请核对原账期、补收记录、分部及调整金额。")
            result.update(previous_id=prev)
        elif line["branch"]:
            check(branch == line["branch"], "请按原扣款分部处理，不能转记至其他分部。")
        result.update(amount=amount, period=period)
    return result


def _yuan(value):
    return Decimal(value).scaleb(-2) if value is not None else "待核"


def branch_tables(doc, code):
    """Pass only the selected branch and explicit public columns to either workbook renderer."""
    branch = next((b for b in doc["branches"] if b["code"] == code), None)
    check(branch and branch["rows"], "该分部本期无可导出明细。")
    month, name = doc["month"], branch["name"]
    s = branch["summary"]
    title = f"{month[:4]}年{month[5:]}月"
    suffix = name[-3:]
    short = (suffix if suffix in ("一分部", "二分部") and (len(name) == 3 or name[-4] not in "一二三四五六七八九十百")
             and sum(b["name"].endswith(suffix) for b in doc["branches"]) == 1 else name + "_" + code)
    summary = [
        ["结算项目", "金额（元）", "核对说明"],
        ["账期", title, "按结算日核对派费，按实际交易日核对扣款"],
        ["二级网点", name, "网点编码 " + code],
        ["派件票数", str(s["count"]), "按完整运单号去重，保留每条费用明细"],
        ["应得派费", _yuan(s["fee"]), "总部结算给一级的已核派费，全额归本分部"],
        ["原账派费", _yuan(s["credit"]), "二级资金流水合计，同票多项的票级金额只列一次"],
        ["原账暂留", _yuan(s["held"]), "归属未核清的原账派费本期不调整"],
        ["派费调整", _yuan(s["fee_change"]), "应得派费 −（原账派费 − 原账暂留）"],
        ["测评考核", _yuan(s["assessment"]), "本期已确认由本分部承担的测评费用"],
        ["其他罚款", _yuan(s["penalty"]), "按实扣保留，未扣部分按派件归属核实"],
        ["返货服务费收入", _yuan(s["return_service"]), "归实际入账分部，已到账不再补付"],
        ["已核净额", _yuan(s["net"]), "应得派费 ＋ 返货服务费 − 测评考核 − 其他罚款"],
        ["平台已扣", _yuan(s["paid"]), "已扣金额不再补收"],
        ["已登记补收", _yuan(s["collected"]), "仅计入财务已确认收取的金额"],
        ["尚需补收费用", _yuan(s["due"]), "测评考核 ＋ 其他罚款 − 平台已扣 − 已登记补收"],
        ["已确认调整", _yuan(s["adjustment"]), "仅计人工确认的跨期调整，正数增加分部应得"],
        ["相对原账变动", _yuan(s["delta"]), "派费调整 − 尚需补收费用 ＋ 已确认调整"],
        ["本期应补应退", ("待核" if s["delta"] is None else
                     "分部应补" if s["delta"] < 0 else "应退分部" if s["delta"] > 0 else "无需补退"),
         "负数由分部补交，正数退给分部。仅含已核项目，未操作账户。"],
    ]
    fees = [["运单号", "结算日期", "交易时间", "费用项目", "本项派费（元）", "本票应得（元）",
             "本票实入（元）", "本票差额（元）", "归属依据", "一级交易流水号"]]
    credits = [["交易时间", "费用项目", "实入派费（元）", "原账暂留（元）", "二级交易流水号"]]
    costs = {k: [["运单号", "扣款时间", "费用项目", "应承担（元）", "平台已扣（元）", "已补收（元）",
                  "尚需补收（元）", "核对依据", "交易流水号"]] for k in COSTS}
    returns = [["运单号", "入账时间", "费用项目", "实收金额（元）", "核对依据", "一级交易流水号", "二级交易流水号"]]
    actions = [["原账期", "本期交易时间", "运单号", "费用项目", "调整金额（元）", "关联交易流水号"]]
    for r in branch["rows"]:
        check(r["branch"] == code, "分部导出范围不符。")
        kind, amount = r["kind"], _yuan(r["amount"])
        label = r["sub"] or r["project"]
        number = r["number"] or "未提供"
        if kind == "fee":
            fee, credit = r.get("ticket_fee"), r.get("ticket_credit")
            ticket = ([None, None, None] if r.get("same_ticket") else
                      [_yuan(fee), _yuan(credit), _yuan(fee - credit)] if credit is not None else
                      [_yuan(fee), "按分部核对", None])
            fees.append([number, r["settlement"], r["time"], label, amount, *ticket, r["source"], r["serial"]])
        elif kind == "credit":
            credits.append([r["time"], label, amount, amount if r.get("held") else _yuan(0), r["serial"]])
        elif kind == "return_service":
            returns.append([number, r["time"], label, amount, r["source"], r.get("primary_serial", "未唯一匹配"), r["serial"]])
        elif kind in COSTS:
            paid, collected = _yuan(r["paid"]), _yuan(r.get("collected", 0))
            costs[kind].append([number, r["time"], label, amount, paid, collected, amount - paid - collected,
                                r["source"], r["secondary_serial"] or r["serial"]])
        elif kind == "adjustment":
            actions.append([r["period"], r["time"], number, label, amount, r["serial"]])
    cost_widths = [20, 23, 28, 17, 18, 16, 18, 40, 44]
    sheets = [("结算汇总", summary, [24, max(28, len(name) * 2 + 3), 66]),
              ("派费明细", fees, [20, 16, 23, 24, 19, 19, 19, 19, 42, 44]),
              ("原账派费", credits, [23, 22, 21, 21, 44]),
              ("测评考核", costs["assessment"], cost_widths),
              ("其他罚款", costs["penalty"], cost_widths),
              ("已确认调整", actions, [15, 23, 20, 25, 19, 44]),
              ("返货服务费", returns, [20, 23, 22, 20, 40, 44, 44])]
    return f"{title}_{short}对账单.xlsx", sheets


def branch_workbook(doc, code):
    filename, sheets = branch_tables(doc, code)
    name, rows, widths = sheets[0]
    return filename, write_xlsx(name, rows, widths=widths, extra_sheets=sheets[1:])
