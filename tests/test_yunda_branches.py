"""Synthetic branch payouts, cash evidence and review decisions. Amounts are unrelated to production."""

from copy import deepcopy
from decimal import Decimal
from io import BytesIO
from zipfile import ZipFile

import pytest

from shared.finance import FinanceActor, FinanceValidationError
from shared.finance.yunda_reconcile import reconcile
from shared.finance.yunda_source import REPORTS, cents, page_rows, repair_secondary
from shared.finance.yunda_statement import branch_workbook, decision, statement

ACTOR = FinanceActor("examiner", "核对员")
PERIOD = "2026-04"
STAMP = PERIOD + "-06 07:08:09"


def cash(serial, project, delta, branch="HEAD", time=STAMP, **other):
    value = Decimal(delta)
    return dict(serial_no=serial, branch_code=branch, branch_name="测试" + branch, trade_time=time,
                project_name=project, sub_project_name="", old_amount="1000", new_amount=str(1000 + value),
                income=str(value) if value > 0 else "", expend=str(-value) if value < 0 else "", **other)


def primary(serial, project, amount, number="TEST_A", time=STAMP, **other):
    return dict(serial_no=serial, branch_code="HEAD", branch_name="测试HEAD", trade_time=time,
                project_parent_name=project, project_sub_name="", shipment_id=number,
                setlm_date=time[:10], setlm_exp=amount, trade_amount=amount,
                trade_type_name="扣款" if Decimal(amount) > 0 else "退款", **other)


def branch_row(code):
    return dict(super_branch_code="HEAD", super_branch_name="测试HEAD", branch_code=code,
                branch_name="测试" + code, branch_status="正常", account_status="正常")


def dispatch(number, branch="ONE"):
    return dict(shipment_id=number, sign_site_id=branch, sign_site_name="测试"+branch, sign_parent_site_id="HEAD",
                dispatch_site_id=branch, dispatch_site_name="测试"+branch, dispatch_parent_site_id="HEAD")


def detail(number="TEST_A", amount="32"):
    return dict(shipment_id=number, trade_time=STAMP, branch_code="ONE", branch_name="测试ONE", fee_belong="分部",
                branch_code_lb="21", shou_ru=amount, zhi_chu="", project_parent_name="网点派送费F")


def documents():
    sources = {kind: [] for kind in REPORTS}
    sources.update(branches=[branch_row("ONE"), branch_row("TWO")],
                   primary_waybill=[primary("H1", "派送费F(新)", "-30"), primary("H2", "测评考核罚款", "2")],
                   primary_cash=[cash("H1", "派送费F(新)", "30"), cash("H2", "测评考核罚款", "-2")],
                   secondary_cash=[cash("B1", "网点派送费F", "32", "ONE")],
                   dispatch=[dispatch("TEST_A")])
    return sources


def example():
    d = documents()
    d["primary_waybill"].append(primary("H3", "测评考核罚款", "7", ""))
    d["primary_cash"].append(cash("H3", "测评考核罚款", "-7"))
    d["primary_waybill"].append(primary("H4", "服务违规罚款", "5", "TEST_B"))
    d["primary_cash"].append(cash("H4", "服务违规罚款", "-5"))
    d["dispatch"].append(dispatch("TEST_B", "TWO"))
    return reconcile(PERIOD, d)


def test_full_fee_and_once_only_assessment_and_aggregate_credit():
    doc = statement(example())
    a, b = doc["branches"]
    assert (a["summary"]["fee"], a["summary"]["credit"], a["summary"]["net"], a["summary"]["delta"]) == (
        3000, 3200, 2800, -400)
    assert b["summary"]["delta"] == -500
    assert doc["checks"]["fallback_count"] == 2 and len(doc["pending"]) == 1
    assert "ticket_credit" not in next(r for r in a["rows"] if r["kind"] == "fee")
    for branch, forbidden in [(a, "TEST_B"), (b, "TEST_A")]:
        filename, data = branch_workbook(doc, branch["code"])
        assert filename.endswith("对账单.xlsx")
        with ZipFile(BytesIO(data)) as x:
            text = "".join(x.read(f).decode() for f in x.namelist() if f.endswith(".xml"))
            assert forbidden not in text and "H3" not in text.replace('r="H3"', "")
            assert "尚需补收" in text
    with pytest.raises(FinanceValidationError):
        branch_workbook(doc, "UNKNOWN")


def test_ownership_requires_full_local_identity_and_charge_uses_actual_branch():
    d = documents()
    d["dispatch"][0]["dispatch_parent_site_id"] = "NOT-LOCAL"
    doc = statement(reconcile(PERIOD, d))
    assert doc["branches"][0]["summary"]["delta"] is None
    assert len(doc["pending"]) == 2
    d = documents()
    d["branches"][1]["branch_name"] = "测试ONE"
    assert not statement(reconcile(PERIOD, d))["branches"][0]["summary"]["count"]
    d = documents()
    d["secondary_cash"].append(cash("B3", "测评考核罚款", "-2", "TWO"))
    a, b = statement(reconcile(PERIOD, d))["branches"]
    assert a["summary"]["assessment"] == 0 and b["summary"]["assessment_paid"] == 200
    assert b["summary"]["delta"] == 0 and "保留" in b["rows"][0]["reason"]


def test_official_ownership_partial_debit_and_ticket_total_have_separate_bases():
    d = documents()
    d["secondary_bill"] = [dict(shipment_id="TEST_A", pay_org_name="测试ONE", pay_org_id="ONE",
                                exp_type_name="网点派送费F(新)", setlm_exp_diff="-2")]
    d["secondary_cash"].append(cash("BP", "测评考核罚款", "-1", "TWO", shipment_id="TEST_A"))
    a,b = statement(reconcile(PERIOD, d))["branches"]
    assert a["summary"]["due"] == 100 and b["summary"]["paid"] == 100
    assert a["summary"]["assessment"] + b["summary"]["assessment"] == 200
    assert not b["summary"]["due"]


def test_no_guess_when_cash_is_ambiguous_or_a_case_reference_is_present():
    d = documents()
    d["secondary_cash"].append(cash("BP", "测评考核罚款", "-1", "TWO"))
    doc = statement(reconcile(PERIOD, d))
    assert {r["state"] for r in doc["pending"]} == {"review", "late"}
    assert all(b["summary"]["due"] == 0 for b in doc["branches"])
    d = documents()
    d["primary_waybill"][1].update(shipment_id="", remark_ids=[{"label":"单号", "value":"TEST_A"}])
    pending = statement(reconcile(PERIOD, d))["pending"][0]
    assert pending["number"] == "" and pending["state"] == "claim"


def test_no_fake_zero_for_unknown_nonfinite_or_rounded_amount():
    for value in ("", None, True, "2.001", "nan", "Infinity", "abc"):
        with pytest.raises(FinanceValidationError):
            cents(value)
    assert cents("0.00") == 0


def test_page_count_repeated_page_bad_balance_and_missing_serial():
    page = dict(kind="primary_cash", page=1, page_size=1, rows=[{"test":1}], total=2)
    for sequence in [[], [page], [page, dict(page,page=2)], [page, dict(page,page=2,total=3)]]:
        with pytest.raises(FinanceValidationError):
            page_rows("primary_cash", sequence)
    assert page_rows("primary_cash", [dict(page,rows=[],total=0)]) == []
    for case in ("missing", "duplicate", "balance", "time", "total"):
        d = documents()
        if case == "missing":
            d["primary_cash"].pop()
        if case == "duplicate":
            d["secondary_cash"] *= 2
        if case == "balance":
            d["primary_cash"][0]["old_amount"] = "800"
        if case == "time":
            d["primary_cash"][0]["trade_time"] = "2026-05-05 12:12:12"
        if case == "total":
            d["primary_waybill"][0]["trade_amount"] = "-31"
        with pytest.raises(FinanceValidationError):
            reconcile(PERIOD, d)


def test_requery_whole_disputed_day_without_deduping_genuine_charges():
    d = documents()
    d["secondary_waybill"] = [detail(amount="11"), detail(amount="11")]
    with pytest.raises(FinanceValidationError):
        reconcile(PERIOD, d)
    with pytest.raises(FinanceValidationError):
        repair_secondary(PERIOD, d, lambda day: [detail()])
    assert repair_secondary(PERIOD, d, lambda day: [detail(amount="16"), detail(amount="16")]) == [STAMP[:10]]
    d["dispatch"][0]["sign_parent_site_id"] = "RETURN"
    a = statement(reconcile(PERIOD, d))["branches"][0]
    assert a["summary"]["delta"] is None
    d["secondary_cash"] = [cash("B1", "网点派送费F", "30", "ONE")]
    d["secondary_waybill"] = [detail(amount="30")]
    a = statement(reconcile(PERIOD, d))["branches"][0]
    fee = next(r for r in a["rows"] if r["kind"] == "fee")
    assert fee["ticket_credit"] == 3000 and "逐票实收" in fee["source"]
    d["secondary_cash"][0]["trade_time"] = d["secondary_waybill"][0]["trade_time"] = STAMP[:-2] + "11"
    assert statement(reconcile(PERIOD, d))["pending"]


def test_claim_and_collection_preserve_the_evidence_and_block_double_application():
    snapshot = example()
    doc = statement(snapshot)
    source = deepcopy(snapshot)
    line = doc["pending"][0]
    body = dict(kind="claim", key=line["key"], branch="TWO", revision=doc["revision"], reason="已核原件")
    claim = decision(doc, body, ACTOR)
    reviewed = statement(snapshot,[claim])
    assert not reviewed["pending"] and snapshot == source
    assert reviewed["branches"][1]["summary"]["due"] == 1200
    with pytest.raises(FinanceValidationError):
        decision(reviewed,body,ACTOR)
    body.update(revision=reviewed["revision"],kind="collect",amount="7.00")
    collect = decision(reviewed, body, ACTOR)
    assert statement(snapshot,[claim, collect])["branches"][1]["summary"]["due"] == 500
    with pytest.raises(FinanceValidationError):
        statement(snapshot,[claim, claim])


def test_cross_period_late_and_refund_require_resolution_no_auto_netting():
    snap = example()
    doc = statement(snap)
    original = doc["branches"][1]["rows"][0]
    prev = decision(doc, dict(revision=doc["revision"], kind="collect", key=original["key"], branch="TWO",
                              amount="5.00", reason="收款凭证"), ACTOR)
    prev["id"] = 7
    for delta in ("-5","5"):
        d = {kind: [] for kind in REPORTS}
        d.update(branches=[branch_row("TWO"),branch_row("HEAD")])
        d["branches"][1].update(super_branch_code="BANK",super_branch_name="测试BANK")
        d["secondary_cash"]=[cash("NEW","服务违规罚款",delta,"TWO","2026-05-10 12:00:00",shipment_id="TEST_B")]
        newer = reconcile("2026-05",d)
        view=statement(newer,[prev])
        pending=view["pending"][0]
        assert pending["previous"] == [prev] and view["branches"][0]["summary"]["adjustment"] == 0
        assert view["branches"][0]["summary"]["delta"] == 0 and "adjustment" not in pending
        review=dict(revision=view["revision"],kind="resolve",key=pending["key"],branch="TWO",period=PERIOD,
                    amount="5",previous_id=7,reason="核对往期收据")
        with pytest.raises(FinanceValidationError):
            decision(view,dict(review,amount="6"),ACTOR)
        resolve=decision(view,review,ACTOR)
        final=statement(newer,[prev,resolve])
        assert final["branches"][0]["summary"]["delta"] == 500
        assert not final["pending"]
        assert statement(snap,[prev])["branches"][1]["summary"]["delta"] == 0
def test_verified_named_assessment_and_conflicting_evidence():
    d = documents()
    row = d["primary_waybill"][1]
    row.update(shipment_id="", responsible=[{"name": "测试TWO", "code": "TWO"}])
    doc = statement(reconcile(PERIOD, d))
    assert doc["branches"][1]["summary"]["due"] == 200 and not doc["pending"]
    row["shipment_id"] = "TEST_A"
    doc = statement(reconcile(PERIOD, d))
    assert "责任分部" in doc["pending"][0]["reason"] and not doc["totals"]["due"]
    row.update(responsible=[], remark_ids=[dict(label="运单号", value="TEST_B")])
    doc = statement(reconcile(PERIOD, d))
    assert "多个运单号" in doc["pending"][0]["reason"] and not doc["totals"]["due"]


def test_secondary_bill_locks_unverified_fee_and_orphan_credit():
    d = documents()
    d["secondary_waybill"] = [detail()]
    official = dict(shipment_id="TEST_A", pay_org_name="测试ONE", pay_org_id="ONE",
                    exp_type_name="网点派送费F(新)", setlm_date=STAMP[:10], setlm_exp="-32", setlm_exp_main="-29")
    d["secondary_bill"] = [official]
    doc = statement(reconcile(PERIOD, d))
    assert doc["totals"]["delta"] is None and "金额不一致" in doc["pending"][0]["reason"]
    official["setlm_exp_main"] = "-30"
    assert statement(reconcile(PERIOD, d))["totals"]["delta"] == -400
    d["secondary_waybill"][0]["shipment_id"] = "TEST_Z"
    assert statement(reconcile(PERIOD, d))["totals"]["delta"] is None
    d["secondary_waybill"][0]["shou_ru"] = "-32"
    with pytest.raises(FinanceValidationError):
        reconcile(PERIOD, d)


def test_secondary_detail_identifies_partial_charge_and_late_payer_cannot_be_swapped():
    d = documents()
    d["secondary_cash"].append(cash("B3", "测评考核罚款", "-1", "ONE"))
    cost = dict(detail(), shou_ru="", zhi_chu="1", project_parent_name="测评考核罚款")
    d["secondary_waybill"] = [detail(), cost]
    doc = statement(reconcile(PERIOD, d))
    assert doc["totals"]["due"] == doc["totals"]["paid"] == 100 and not doc["pending"]
    d["primary_waybill"].pop()
    d["primary_cash"].pop()
    doc = statement(reconcile(PERIOD, d))
    issue = doc["pending"][0]
    assert issue["number"] == "TEST_A" and issue["state"] == "late"
    for branch in ("TWO", [], None):
        with pytest.raises(FinanceValidationError):
            decision(doc, dict(kind="resolve", branch=branch, key=issue["key"], amount="1",
                               revision=doc["revision"], reason="原始凭证", period=PERIOD), ACTOR)
    d["secondary_cash"][1].update(shipment_id="TEST_B")
    with pytest.raises(FinanceValidationError):
        reconcile(PERIOD, d)
def test_return_service_goes_to_actual_recipient_once_and_never_changes_due():
    d = documents()
    # A later return may finish at a different depot than the original shipment.
    d["primary_waybill"].append(primary("H5", "返货服务费f", "-6.50"))
    d["primary_cash"].append(cash("H5", "返货服务费f", "6.50"))
    d["secondary_cash"].append(cash("B5", "返货服务费f", "6.50", "TWO"))
    d["secondary_waybill"] = [detail(), dict(detail(amount="6.50"), branch_code="TWO",
                              branch_name="测试TWO", project_parent_name="返货服务费f")]
    result = statement(reconcile(PERIOD, d))
    a, b = result["branches"]
    assert not result["pending"]
    assert a["summary"]["return_service"] == 0 and a["summary"]["delta"] == -400
    assert b["summary"]["return_service"] == b["summary"]["net"] == b["summary"]["original_net"] == 650
    assert b["summary"]["delta"] == 0 and b["summary"]["fee"] == 0 and not b["summary"]["count"]
    assert b["rows"][0]["primary_serial"] == "H5" and b["rows"][0]["number"] == "TEST_A"
    for branch, present in [("ONE", False), ("TWO", True)]:
        _, book = branch_workbook(result, branch)
        with ZipFile(BytesIO(book)) as z:
            xml = z.read("xl/worksheets/sheet7.xml").decode()
            assert ("TEST_A" in xml) is present
    d["secondary_cash"].pop()
    d["secondary_waybill"].pop()
    reviewed = statement(reconcile(PERIOD, d))
    assert reviewed["pending"][0]["kind"] == "return_service"
    assert reviewed["totals"]["return_service"] == 0 and reviewed["totals"]["delta"] == -400
def test_prior_delivery_date_does_not_change_debit_period_and_sending_charges_stay_out():
    d = documents()
    d["primary_waybill"][1]["shipment_id"] = "HISTORY"
    d["secondary_bill"] = [dict(shipment_id="HISTORY", exp_type_name="网点派送费F(新)",
                                pay_org_name="测试TWO", pay_org_id="TWO", setlm_date="2026-03-20")]
    doc = statement(reconcile(PERIOD, d))
    late, = doc["branches"][1]["rows"]
    assert late["delivery_settlements"] == ["2026-03-20"] and late["time"].startswith(PERIOD)
    assert doc["branches"][1]["summary"]["due"] == 200
    d["primary_waybill"].append(primary("S1", "差错管理费s", "5", "SENDING"))
    d["primary_cash"].append(cash("S1", "差错管理费s", "-5"))
    d["secondary_cash"].append(cash("S2", "差错管理费s", "-5", "ONE", shipment_id="SENDING"))
    d["send"] = [dict(shipment_id="SENDING", send_parent_site_id="HEAD")]
    view = statement(reconcile(PERIOD, d))
    assert view["totals"] == doc["totals"]
    assert len(view["excluded"]) == 1 and view["excluded"][0]["paid"] == 500
