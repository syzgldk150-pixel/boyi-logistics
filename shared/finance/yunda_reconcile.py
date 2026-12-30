"""按真实资金流水核对派费、测评与其他派件罚款。只产生对账证据，不操作账户。"""

from collections import Counter, defaultdict

from shared.finance.yunda_source import (
    REPORTS, cash_delta, cents, check, customer_evidence, customer_key, explicit_number, explicit_numbers, fund_scope,
    ordered, period_dates, remark_refs, required, secondary_delta, stable_key, text, verify_funding, verify_secondary, waybill,
)

DELIVERY = frozenset(("派送费F(新)", "派送费F", "韵安达派送费f"))
RECEIPT = frozenset(("网点派送费F", "网点派送费F(新)", "韵安达派送费f"))
RETURN_SERVICE = frozenset(("返货服务费f", "返货服务费F", "返货服务费"))
CUSTOMER = frozenset(("客服类罚款", "收仲裁罚款", "差错管理费s", "付仲裁奖励"))


def category(project, sub=""):
    label = project + sub
    if "奖励" in label and "测评" not in label:
        return ""
    if "测评" in label:
        return "assessment"
    if any(part in label for part in ("罚款", "处罚", "考核", "差错管理费", "违约金", "理赔", "赔偿")):
        return "penalty"
    return ""


def evidence_numbers(rows):
    """Only actual Yunda shipment fields and explicitly labelled waybills can establish ownership."""
    result = set()
    for r in rows:
        project = text(r, "project_parent_name")
        if project in DELIVERY or category(project, text(r, "project_sub_name")):
            if value := explicit_number(r):
                result.add(value)
    return sorted(result)


def _unique(code, name, branches):
    if not name or list(branches.values()).count(name) != 1:
        return ""
    if code:
        return code if branches.get(code) == name else ""
    return next(k for k, v in branches.items() if v == name)


def _local_branch(rows, branches, parent):
    candidates = set()
    for r in rows:
        sign = text(r, "sign_site_id")
        if (text(r, "data_status_name") == "是" or not sign or sign != text(r, "dispatch_site_id") or text(r, "sign_parent_site_id") != parent
                or text(r, "dispatch_parent_site_id") != parent or text(r, "sign_site_name") != text(r, "dispatch_site_name")):
            return ""
        code = _unique(sign, text(r, "sign_site_name"), branches)
        if not code:
            return ""
        candidates.add(code)
    return next(iter(candidates)) if len(candidates) == 1 else ""


def _index(rows):
    index = defaultdict(list)
    for row in rows:
        if number := waybill(row):
            index[number].append(row)
    return index


def _ownership(sources, branches, parent):
    by_bill = _index(sources["secondary_bill"])
    dispatch = _index(sources["dispatch"])

    def find(number):
        if not number:
            return "", "缺少完整运单号"
        original = [r for r in by_bill[number] if text(r, "exp_type_name") in RECEIPT | DELIVERY]
        if original:
            codes = {_unique(text(r, "pay_org_id"), text(r, "pay_org_name"), branches) for r in original}
            if len(codes) == 1 and "" not in codes:
                return next(iter(codes)), "二级对账单（新）"
            return "", "二级对账单网点编码、全名或归属不唯一"
        if not dispatch[number]:
            return "", "二级对账单缺票，派件运单费用表未找到该票"
        code = _local_branch(dispatch[number], branches, parent)
        return (code, "派件运单费用表（二级对账单缺票）") if code else ("", "签收、目的网点或所属一级不一致")

    return find


def _label(row, cash=False):
    parent = text(row, "project_name" if cash else "project_parent_name")
    sub = text(row, "sub_project_name" if cash else "project_sub_name")
    return parent, sub


def _line(row, kind, amount, *, cash=False, number=None):
    project, sub = _label(row, cash)
    number = explicit_number(row) if number is None else number
    serial = required(row, "serial_no", "流水号")
    fields = dict(number=number, time=text(row, "trade_time"), amount=amount, project=project,
                  sub=sub, serial=serial, project_id=text(row, "project_id"))
    return {**fields, "key": stable_key(kind, **fields, cash=cash, ref=text(row, "prpmt_serial_no")),
            "kind": kind, "branch": text(row, "branch_code") if cash else "", "paid": None,
            "secondary_serial": serial if cash else "", "state": "ready", "reason": "",
            "source": "二级资金流水" if cash else "一级资金流水", "settlement": text(row, "setlm_date"),
            "references": [label + " " + value for label, value in remark_refs(row)]}


def _verified_recipient(line, actual, branches):
    # A return can finish at a different depot. Only an exact, unique book entry identifies its recipient.
    if len(actual) != 1:
        return ""
    row = actual[0]
    if (line["time"] != text(row, "trade_time") or line["amount"] <= 0
            or line["amount"] != secondary_delta(row)
            or ("韵安达" in line["project"]) != ("韵安达" in text(row, "project_parent_name"))):
        return ""
    return _unique(text(row, "branch_code"), text(row, "branch_name"), branches)


def _compare_official(group, records, actual):
    """Check amounts when the secondary statement covers this ticket and settlement date."""
    for special in (False, True):
        items = [r for r in group if ("韵安达" in r["project"]) == special]
        if not items:
            continue
        dates = {r["settlement"] for r in items}
        same = [r for r in records if text(r, "exp_type_name") in RECEIPT | DELIVERY
                and ("韵安达" in text(r, "exp_type_name")) == special and text(r, "setlm_date") in dates]
        if not same:
            continue
        primary = sum(r["amount"] for r in items)
        original = [r for r in actual if ("韵安达" in text(r, "project_parent_name")) == special]
        if (primary != -sum(cents(r.get("setlm_exp_main")) for r in same)
                or (original and sum(secondary_delta(r) for r in original) != -sum(cents(r.get("setlm_exp")) for r in same))):
            for line in items:
                line.update(state="review", reason="二级对账单与两级逐票资金金额不一致")


def _fees(sources, find, lines, branches):
    credited = defaultdict(list)
    official = _index(sources["secondary_bill"])
    for row in sources["secondary_waybill"]:
        if text(row, "project_parent_name") in RECEIPT and waybill(row):
            credited[waybill(row)].append(row)
    charges = defaultdict(list)
    for r in sources["primary_waybill"]:
        if _label(r)[0] not in DELIVERY:
            continue
        line = _line(r, "fee", -cents(r["setlm_exp"]))
        number = line["number"]
        code, reason = find(number)
        actual = credited.get(number, [])
        beneficiaries = {text(row, "branch_code") for row in actual}
        if not code and reason.startswith(("签收", "二级对账单缺票")):
            if recipient := _verified_recipient(line, actual, branches):
                code, reason = recipient, "二级单号交易明细（逐票实收）"
        if beneficiaries and beneficiaries != {code}:
            code, reason = "", "二级实收网点与派件归属不一致"
        charges[number].append(line)
        if not line["settlement"] or line["settlement"][:7] != line["time"][:7]:
            line.update(state="review", reason="派费结算日缺失或跨月，请核对结算账期")
        elif line["amount"] < 0 or text(r, "trade_type_name") != "退款":
            line.update(state="review", reason="派费冲回或方向异常，请核对原始结算")
        elif not code:
            line.update(state="review", reason=reason)
        else:
            line.update(branch=code, source=reason)
        lines.append(line)
    for number, group in charges.items():
        _compare_official(group, official[number], credited.get(number, []))
        if any(r["state"] != "ready" for r in group):
            continue
        # Do not allocate a multi-line credit by guessing proportions. Show it once for this full number.
        group.sort(key=lambda r: (r["time"], r["key"]))
        if number in credited:
            group[0]["ticket_credit"] = sum(secondary_delta(r) for r in credited[number])
        group[0]["ticket_fee"] = sum(r["amount"] for r in group)
        for line in group[1:]:
            line["same_ticket"] = True
    unmatched = credited.keys() - charges.keys()
    for r in sources["secondary_cash"]:
        if _label(r, True)[0] in RECEIPT:
            line = _line(r, "credit", cash_delta(r), cash=True)
            if line["amount"] < 0:
                line.update(state="review", reason="二级派费冲回，请核对原结算")
            lines.append(line)
    return bool(unmatched)


def _match_key(row, cash=False):
    parent, sub = _label(row, cash)
    # The same case may be charged several times. A case reference is not a waybill.
    references = tuple((k, v) for k, v in remark_refs(row) if k not in ("运单号", "运单编号", "快运单号", "运单"))
    return (text(row, "trade_time"), parent, sub, references)


def _reported_payment(row):
    # The customer table renders income/outflow as “收…” / “付…”. It is never a substitute for cash.
    raw = str(row.get("shoufu_amount", ""))
    return cents(row.get("manual_amount")) or cents(raw[1:] if raw.startswith(("收", "付")) else raw)


def _penalty_evidence(row, customers, find, sending, parent, branches):
    amount = cents(row["setlm_exp"])
    project, sub = _label(row)
    line = _line(row, category(project, sub), amount)
    number = line["number"]
    branch, basis = find(number)
    named = row.get("responsible", []) if line["kind"] == "assessment" else []
    owners = {_unique(text(r, "code"), text(r, "name"), branches) for r in named}
    if not number and len(owners) == 1 and "" not in owners:
        branch, basis = next(iter(owners)), "一级测评明确注明责任分部"
    line.update(branch=branch, source=basis if branch else "一级资金流水")
    evidence = customers.get(customer_key(row), [])
    flags = {text(c, "send_sign_flag_name") for c in evidence}
    recorded = {text(c, "send_sign_site_name") for c in evidence if text(c, "send_sign_flag_name") == "派件"}
    if evidence:
        line["customer_status"] = "、".join(sorted({text(c, "shoufu_status_name") for c in evidence}))
    if amount < 0 or text(row, "trade_type_name") == "退款":
        reason = "测评奖励，待核实归属与处理方式" if "奖励" in project + sub else "罚款退回，需核对原账期及已补收记录"
        line.update(state="review" if "奖励" in project + sub else "refund", reason=reason)
    elif len(explicit_numbers(row)) > 1:
        line.update(state="review", reason="同笔流水存在多个运单号，需核实原始凭证")
    elif owners and (not branch or owners != {branch}):
        line.update(state="review", reason="测评注明的责任分部与有效账户或派件归属不一致")
    elif text(row, "trade_type_name") != "扣款":
        line.update(state="review", reason="罚款方向不一致，需核实原始凭证")
    elif flags == {"寄件"} or (number in sending and not branch and
                            all(text(r, "send_parent_site_id") == parent for r in sending[number])):
        line.update(state="excluded", reason="原站确认属于寄件侧")
    elif project in CUSTOMER and not evidence:
        line.update(state="review", reason="缺少同一笔客服奖罚原始记录")
    elif "寄件" in flags or (recorded and branch and recorded != {branches[branch]}):
        line.update(state="review", reason="客服奖罚与派件归属存在冲突")
    elif any(_reported_payment(c) for c in evidence):
        line.update(state="review", reason="客服奖罚记录有分部收付或人工补收，需核对资金流水")
    elif branch:
        line.update(paid=0)
    elif not number and line["kind"] == "assessment":
        line.update(state="claim", paid=0, reason="无运单和明确责任分部，测评待认领")
    elif not number:
        line.update(state="review", reason="无结构化运单号或明确责任分部，需核实原始凭证")
    else:
        line.update(state="review", reason=basis)
    return line


def _paid_line(row, primary=None, *, grouped=False):
    kind = category(*_label(row, True))
    amount = -cash_delta(row)
    line = _line(row, kind, amount, cash=True)
    line.update(paid=amount, source="二级资金流水实扣")
    if amount < 0:
        line.update(state="refund", reason="二级罚款退回，待核对原账期及补收记录")
    if primary:
        line.update(number=primary["number"] or line["number"], primary_serial=primary["serial"],
                    source="两级流水已核，按实扣保留")
        if primary["branch"] and primary["branch"] != line["branch"]:
            line["reason"] = "派件与实扣分部不同，保留原扣款"
    elif grouped:
        line.update(source="两级同组金额、笔数一致，按实扣保留")
    else:
        line.update(state="refund" if amount < 0 else "late", reason="二级实扣或退回未唯一对应本月一级流水，核对跨期记录")
    return line


def _secondary_entries(sources):
    """Enrich only one-to-one, same-second ledger entries with a verified structured waybill."""
    by_cash, by_detail = defaultdict(list), defaultdict(list)
    for cash, table, ledger in [(True, "secondary_cash", by_cash), (False, "secondary_waybill", by_detail)]:
        for row in sources[table]:
            label = _label(row, cash)
            if not category(*label) and label[0] not in RETURN_SERVICE:
                continue
            delta = cash_delta(row) if cash else secondary_delta(row)
            key = (text(row, "trade_time"), text(row, "branch_code"), label, delta)
            ledger[key].append(row)
    for key, group in by_cash.items():
        details = by_detail[key]
        if len(group) == len(details) == 1 and (number := waybill(details[0])):
            numbers = explicit_numbers(group[0])
            check(not numbers or numbers == {number}, "二级单号交易与对应实扣流水的运单号冲突。")
            yield dict(group[0], shipment_id=number)
        else:
            yield from group


def _returns(sources, receipts, lines):
    """The recipient keeps the actual return-service income. It is outside both fee adjustment and penalties."""
    primary = defaultdict(list)
    for r in sources["primary_waybill"]:
        if _label(r)[0] in RETURN_SERVICE:
            original = _line(r, "return_service", -cents(r["setlm_exp"]))
            primary[original["number"], original["amount"]].append(original)
    counts = Counter((explicit_number(r), cash_delta(r)) for r in receipts)
    for r in receipts:
        entry = _line(r, "return_service", cash_delta(r), cash=True)
        number = entry["number"]
        evidence = primary[number, entry["amount"]]
        entry.update(source="二级预付款已入账，归实收分部")
        if entry["amount"] < 0:
            entry.update(state="review", reason="返货服务费冲回，请核对原账")
        if number and len(evidence) == counts[number, entry["amount"]] == 1:
            entry.update(primary_serial=evidence.pop()["serial"], source="两级流水已核，归二级实收分部")
        lines.append(entry)
    for group in primary.values():
        for entry in group:
            entry.update(state="review", reason="返货服务费未唯一对应二级实收，暂不分配")
            lines.append(entry)


def _costs(sources, find, branches, parent, lines, month):
    customers = customer_evidence(month, sources["customer"])
    sending = _index(sources["send"])
    original, actual = defaultdict(list), defaultdict(list)
    for row in sources["primary_waybill"]:
        if category(*_label(row)):
            original[_match_key(row)].append(_penalty_evidence(row, customers, find, sending, parent, branches))
    receipts = []
    for row in _secondary_entries(sources):
        if _label(row, True)[0] in RETURN_SERVICE:
            receipts.append(row)
        else:
            actual[_match_key(row, True)].append(row)
    _returns(sources, receipts, lines)

    for key in original.keys() | actual.keys():
        primary, debits = original[key], actual[key]
        # Exact cost, time, project, direction and reference. Never pair by row order.
        for amount in {r["amount"] for r in primary} & {-cash_delta(r) for r in debits}:
            left = [r for r in primary if r["amount"] == amount]
            right = [r for r in debits if -cash_delta(r) == amount]
            if len(left) != len(right) or amount <= 0:
                continue
            identities = {r["number"] for r in left if r["number"]}
            identifiers = {explicit_number(r) for r in right if explicit_number(r)}
            if ((identifiers and identities and identifiers != identities) or len(identities) > 1
                    or len(identifiers) > 1 or any(len(explicit_numbers(r)) > 1 for r in right)):
                continue
            exclusions = {r["state"] == "excluded" for r in left}
            if len(exclusions) > 1:
                continue
            for r in right:
                paid_line = _paid_line(r, left[0] if len(left) == 1 else None, grouped=len(left) > 1)
                if exclusions == {True}:
                    paid_line.update(state="excluded", reason="寄件侧实扣，保留原账，不计入派件罚款")
                lines.append(paid_line)
                debits.remove(r)
            for r in left:
                primary.remove(r)
        if len(primary) == len(debits) == 1:
            line, debit = primary[0], debits[0]
            paid = -cash_delta(debit)
            number = explicit_number(debit)
            if (0 < paid < line["amount"] and line["state"] == "ready" and line["number"]
                    and number == line["number"]):
                lines.append(_paid_line(debit, line))
                line.update(amount=line["amount"] - paid, paid=0, reason="已扣部分按实扣分部保留，仅补差额")
                debits.clear()
            elif (paid < 0 and paid == line["amount"] and line["state"] == "refund"
                  and number and number == line["number"]):
                line.update(branch=text(debit, "branch_code"), paid=paid, secondary_serial=text(debit, "serial_no"))
                debits.clear()
        for line in primary:
            if debits and line["state"] not in ("refund", "excluded"):
                line.update(state="review", paid=None, reason="两级扣款金额、笔数或标识不一致")
            lines.append(line)
        lines.extend(_paid_line(r) for r in debits)
    # A missing exact-time match is not proof of non-payment if an unmatched debit could cover it.
    uncertain = {(r["project"], r["sub"]) for r in lines if r["state"] == "late"}
    for line in lines:
        if (line["state"] in ("ready", "claim") and line["paid"] == 0
                and (line["project"], line["sub"]) in uncertain):
            line.update(state="review", paid=None, reason="同项目有无法唯一对应的实扣，暂不补收")


def _trace_settlements(lines, sources):
    """Retain the fee settlement date separately from the actual penalty debit date."""
    dates = defaultdict(set)
    for r in sources["secondary_bill"]:
        if text(r, "exp_type_name") in RECEIPT | DELIVERY and (day := text(r, "setlm_date")):
            dates[waybill(r)].add(day)
    for row in lines:
        if row["kind"] == "fee" and row["state"] == "ready":
            dates[row["number"]].add(row["settlement"])
    for row in lines:
        if row["kind"] not in ("assessment", "penalty") or not row["number"]:
            continue
        if days := dates.get(row["number"]):
            row["delivery_settlements"] = sorted(days)
            note = "派费结算日 " + "、".join(sorted(days))
            row["reason"] = "。".join(filter(None, (row["reason"], note)))


def reconcile(month, sources):
    period_dates(month)
    check(all(isinstance(sources.get(k), list) for k in REPORTS), "缺少完整的韵达报表，不能生成对账结果。")
    parent, name, branches, groups, primary, secondary = fund_scope(month, sources)
    verify_funding(groups, primary)
    verify_secondary(month, sources)
    find = _ownership(sources, branches, parent)
    lines = []
    unmatched_credit = _fees(sources, find, lines, branches)
    _costs(sources, find, branches, parent, lines, month)
    _trace_settlements(lines, sources)
    fee_unbounded = _hold_unknown_fees(lines) or unmatched_credit
    check(len(lines) == len({r["key"] for r in lines}), "对账明细主键重复，请核对交易来源。")
    fallback = [r for r in lines if r["source"].startswith("派件运单费用表") and r["state"] == "ready"]
    checks = {"fee_unbounded": fee_unbounded, "counts": {k: len(sources[k]) for k in REPORTS},
              "primary_net": sum(cash_delta(r) for r in primary.values()),
              "secondary_net": sum(cash_delta(r) for r in secondary.values()),
              "fallback_count": len({r["number"] for r in fallback}),
              "fallback_fee": sum(r["amount"] for r in fallback if r["kind"] == "fee"),
              "fallback_penalty": sum(r["amount"] for r in fallback if r["kind"] != "fee")}
    return {"month": month, "parent": parent, "parent_name": name, "branches": branches,
            "lines": ordered(lines), "checks": checks}


def _hold_unknown_fees(lines):
    """Do not turn a missing owner into an apparent clawback of an actual branch credit."""
    slots = defaultdict(lambda: defaultdict(list))
    for r in lines:
        if r["kind"] in ("fee", "credit"):
            slots[r["time"], "韵安达" in r["project"]][r["kind"]].append(r)
    blocked = False
    for pair in slots.values():
        if not any(r["state"] != "ready" for group in pair.values() for r in group):
            continue
        if (len(pair["credit"]) == len(pair["fee"]) == 1
                and pair["credit"][0]["amount"] == pair["fee"][0]["amount"] > 0
                and pair["credit"][0]["state"] == "ready"):
            pair["credit"][0].update(held=True, reason="同秒同额的派件归属待核，本笔原账保留")
        else:
            blocked = True
    return blocked
