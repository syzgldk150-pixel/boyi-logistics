"""Prevent full-network defaults, mismatched stations and unstable server-side offsets."""
from __future__ import annotations

from datetime import datetime, timedelta
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from agent.tms_runtime import reports_ronghui as rh, reports_yunda as yd, yunda_signed_scans as scans
from agent.tms_runtime.direct_business import DirectBusinessError
from agent.tms_runtime.report_table import Budget, SNAPSHOT_SIZE, table

DAY = "2026-12-30"
QUERY = {"date_from": DAY, "date_to": DAY, "page": 1}
SCOPE = {"websiteCode": "00000001", "orgName": "合成网点", "orgAndCode": "合成网点(00000001)"}


def _form(module, name):
    spec, = (s for s in module.REPORTS if s.name == name)
    return spec


def item(i):
    return {"ship_id": f"TEST0000{i:04}", "scan_site_cd": "2", "scan_wd_cd": SCOPE["websiteCode"],
            "scan_wd_nm": SCOPE["orgName"], "scan_typ": "签收", "cfm_rcv_typ": "正常",
            "scan_tm": (datetime.fromisoformat(DAY) + timedelta(minutes=i * 6)).isoformat(" "),
            "scan_pers": "不得返回"}


def signed(spec, fetch, **opts):
    query = {**QUERY, **opts}
    return scans.read(spec, query, SCOPE, spec.payload(query, SCOPE), Budget(25), fetch)


@pytest.mark.parametrize("name,kind", scans.KINDS.items())
def test_signed_scans_always_pin_first_tier_branch_and_kind(name, kind):
    spec = _form(yd, name)
    row = {**item(0), "cfm_rcv_typ": "异常" if kind == "1" else "正常"}
    reader = Mock(return_value=([row], 1))
    result = signed(spec, reader)
    args, = reader.call_args.args
    assert args["limit"] == 200 and args["offset"] == 0 and args["wd_cd"] == args["pmtNum"] == "00000001"
    assert args["site_typ"] == "1" and args["cfm_rcv_typ"] == kind
    assert "不得返回" not in str(result) and "scan_wd_cd" not in str(result)
    assert signed(spec, lambda _: ([], 0))["status"] == "no_data"
    with pytest.raises(DirectBusinessError):
        signed(spec, reader, page=2)
    bad = [{k: "其他"} for k in ("scan_wd_cd", "scan_wd_nm", "cfm_rcv_typ", "scan_tm")]
    bad.extend([{"ship_id": ""}, {"scan_tm": "2026-12-29 23:59:59"}, {"scan_tm": "2026-12-40 00:00:00"}])
    if kind:
        bad.append({"cfm_rcv_typ": "正常" if kind == "1" else "异常"})
    for change in bad:
        with pytest.raises(DirectBusinessError):
            signed(spec, lambda _: ([{**row, **change}], 1))


def test_signed_scan_bisection_verifies_every_row_before_paging(monkeypatch):
    monkeypatch.setattr(scans, "sleep", lambda _: None)
    spec = _form(yd, scans.BASE)
    source = [item(i) for i in range(215)]
    calls = []

    def fetch(form):
        calls.append(form)
        assert form["limit"] == 200 and form["offset"] == 0 and form["wd_cd"] == SCOPE["websiteCode"]
        rows = [row for row in source if form["start_time"] <= row["scan_tm"] <= form["end_time"]]
        return rows[:200], len(rows)

    first = signed(spec, fetch)
    assert first["total"] == 215 and first["page_size"] == 20 and first["has_more"]
    assert len(calls) == 3 and calls[1]["end_time"].endswith("11:59:59") and calls[2]["start_time"].endswith("12:00:00")
    source.reverse()
    second = signed(spec, fetch, page=2)
    assert first["snapshot"] == second["snapshot"]
    assert not ({r["ship_id"] for r in first["rows"]} & {r["ship_id"] for r in second["rows"]})
    assert signed(spec, fetch)["rows"] == first["rows"]
    assert len(signed(spec, fetch, page=11)["rows"]) == 15

    def moved(form):
        rows, total = fetch(form)
        if total < 200:
            rows = [{**r, "cfm_rcv_typ": "异常"} for r in rows]
        return rows, total

    for bad in (moved, lambda f: (source[:200], 501), lambda f: (source[:10], 11),
                lambda f: ([source[0], source[0]], 2)):
        with pytest.raises(DirectBusinessError):
            signed(spec, bad)


def test_current_payment_settings_do_not_include_other_sites():
    spec = _form(yd, "到付代收")
    assert spec.payload({"page": 1}, SCOPE)["bm"] == SCOPE["websiteCode"]
    with pytest.raises(DirectBusinessError):
        spec.payload({"page": 2}, SCOPE)
    row = {"bm": SCOPE["websiteCode"], "mc": SCOPE["orgName"], "Balance": 0}

    def payments(rows):
        data = {"total": len(rows), "rows": rows}
        response = SimpleNamespace(content=json.dumps(data).encode(), status_code=200, is_redirect=False)
        return yd._report_page(spec, response, SCOPE)

    assert payments([row]) == ([row], 1)
    assert payments([]) == ([], 0)
    for bad in ([row, row], [{**row, "mc": "另一个网点"}], [{**row, "bm": 1}], [{}]):
        with pytest.raises(DirectBusinessError):
            payments(bad)


def test_area_directory_allows_only_outer_line_breaks_in_signing_time():
    col = "TIME_LIMIT_FOR_SIGNING"
    row = {col: "48小时\n", "SITE_NAME": "合成网点"}
    result = rh._area_row(row)
    assert result == {col: "48小时", "SITE_NAME": "合成网点"} and row[col].endswith("\n")
    assert rh._area_row({col: "\r\n12:00"}) == {col: "12:00"}
    assert rh._area_row({col: None}) == {col: None} and rh._area_row({}) == {}
    for bad in ({col: "1\n2"}, {col: "\r\n"}, {col: "<b>2</b>\n"}, {col: "https://example.test\n"},
                {col: "0" * 256 + "\n"}, {"SITE_NAME": "合成网点\n"}, {col: "\t2\n"}):
        with pytest.raises(DirectBusinessError):
            table({"page": 1}, [(col, "签收时限"), ("SITE_NAME", "网点")], [rh._area_row(bad)], 1)


def test_ronghui_site_records_never_include_network_defaults():
    spec = _form(rh, "网点异常报备")
    site = SimpleNamespace(info={"loginSiteName": "合成网点", "loginSiteCode": "07"}, site="07")
    row = {"SITE_CODE": "07", "SITE_NAME": "合成网点"}
    assert spec.payload({"page": 1}, site.info)["SITE_CODE"] == "07"
    rh._check_record_station(site, [row])
    rh._check_record_station(site, [])
    for bad in ({"SITE_NAME": "其他网点"}, {"SITE_CODE": "7"}, {"SITE_CODE": None}):
        with pytest.raises(DirectBusinessError):
            rh._check_record_station(site, [row, {**row, **bad}])
    with pytest.raises(DirectBusinessError):
        spec.payload({"page": 1}, {})


@pytest.mark.parametrize("provider,name,size", [
    (rh, "全国区域表查询", 100), (rh, "车辆信息查询", 500), (rh, "收件客户管理", 100),
    (rh, "网点异常报备", 100), (rh, "云呼263通话记录", 100), (yd, "路由查询", 100), (yd, "入仓查询", 100),
])
def test_large_forms_only_use_verified_original_page_sizes(provider, name, size):
    spec = _form(provider, name)
    params = spec.payload({**QUERY, "page": 2}, {"loginSiteCode": "07"})
    assert spec.size == size
    if provider is rh:
        assert (params["pageSize"], params["pageIndex"]) == (size, 1)
    else:
        assert (params["rows"], params["page"]) == (size, 2)


def test_trial_history_only_reads_past_imports_of_current_branch():
    spec = _form(yd, "批量试算（试算记录）")
    assert spec.method == "POST" and spec.route.endswith("/batch_trial/list.html")
    assert spec.payload(QUERY, SCOPE) == {
        "start_date": DAY, "start_time": "00:00:00", "end_date": DAY, "end_time": "23:59:59",
        "sex": "0", "page": 1, "rows": 50}
    assert not {"Trial_Description", "Create_Man", "Recipient", "Phone"} & dict(spec.columns).keys()
    with pytest.raises(ValueError):
        spec.prepare({**QUERY, "date_from": "2026-12-29"})
    row = {"Create_Site": SCOPE["orgName"], "Create_Time": DAY + " 10:29:55"}
    yd._trial_history([row], QUERY, SCOPE)
    for bad in ({"Create_Site": "异地"}, {"Create_Site_Code": "9"}, {"Create_Time": "2026-12-31 03:20:00"},
                {"Create_Time": DAY + " 27:00:00"}, {"Create_Time": None}):
        with pytest.raises(DirectBusinessError):
            yd._trial_history([{**row, **bad}], QUERY, SCOPE)


def documents(monkeypatch, spec, parts, **extra):
    r = SimpleNamespace(site="07", info={"loginSiteName": "本站", "loginSiteCode": "07"},
                        session=object(), budget=Budget(30))
    reads = Mock(side_effect=[{"total": len(p), "rows": p} for p in parts])
    check = Mock()
    monkeypatch.setattr(rh, "resolve_login_site_code", check)
    monkeypatch.setattr(rh, "_ronghui_rows", reads)
    monkeypatch.setattr(rh, "sleep", lambda _: None)
    q = {**QUERY, **extra}
    out = rh._site_documents(r, spec, q, {}, spec.payload(q, r.info), (("BILL_CODE", "运单号"),))
    check.assert_called_once_with(r.session, explicit_site_code=r.site)
    return out, [call.args[3] for call in reads.call_args_list]


def test_ronghui_receipts_merge_only_the_same_verified_record(monkeypatch):
    spec = _form(rh, "回单查询")
    local = {"SEND_SITE_CODE": "07", "SEND_SITE": "本站", "DISPATCH_SITE_CODE": "07", "DISPATCH_SITE": "本站",
             "ROW_ID": "1", "REGISTER_DATE": DAY + " 08:00:00", "BILL_CODE": "R12345678901"}
    outgoing = {**local, "DISPATCH_SITE_CODE": "02", "DISPATCH_SITE": "异地", "ROW_ID": "2"}
    incoming = {**local, "SEND_SITE_CODE": "02", "SEND_SITE": "异地", "ROW_ID": "3"}
    result, calls = documents(monkeypatch, spec, [[local, outgoing], [incoming, local]])
    assert result["total"] == 3 and len(result["rows"]) == 3 and "ROW_ID" not in str(result)
    assert [(p["SEND_SITE_CODE"], p["DISPATCH_SITE_CODE"]) for p in calls] == [("07", ""), ("", "07")]
    assert all(p["pageIndex"] == 0 and p["pageSize"] == SNAPSHOT_SIZE for p in calls)
    for parts in ([[incoming], []], [[], [outgoing]], [[local, local], []],
                  [[local], [{**local, "BILL_CODE": "OTHER"}]], [[{**local, "ROW_ID": None}], []],
                  [[local], [{**local, "SEND_SITE_CODE": "02"}]]):
        with pytest.raises(DirectBusinessError):
            documents(monkeypatch, spec, parts)
    assert documents(monkeypatch, spec, [[], []])[0]["total"] == 0


def test_ronghui_print_log_cannot_return_other_sites_or_dates(monkeypatch):
    spec = _form(rh, "打印日志查询")
    row = {"CREATE_SITE_CODE": "07", "CREATE_SITE": "本站", "CREATE_DATE": DAY, "BILL_CODE": "R12345678901", "ROW_ID": 4}
    result, (args,) = documents(monkeypatch, spec, [[row]], waybill_no=row["BILL_CODE"])
    assert args["CREATE_SITE_CODE"] == "07" and args["BILL_CODE"] == row["BILL_CODE"] and result["total"] == 1
    assert _form(rh, "收件客户管理").payload(QUERY, {"loginSiteCode": "07"})["OWNER_SITE_CODE"] == "07"
    for change in ({"CREATE_SITE_CODE": "02"}, {"CREATE_SITE": "异地"}, {"CREATE_DATE": "2026-12-31"},
                   {"BILL_CODE": "OTHER"}, {"ROW_ID": False}):
        with pytest.raises(DirectBusinessError):
            documents(monkeypatch, spec, [[{**row, **change}]], waybill_no=row["BILL_CODE"])
