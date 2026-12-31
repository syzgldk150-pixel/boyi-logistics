"""Role, site and period checks for the same original reports in MCP and Console."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from agent.tms_runtime import reports_ronghui as rh, reports_yunda as yd
from agent.tms_runtime.direct_business import DirectBusinessError
from shared.platform_reports import (
    ACCOUNTS, PROBLEM_REPORTS, YUNDA_PROBLEM_PUBLISHED, YUNDA_PROBLEM_QUERY, checked, validated_result,
)

DAY = "2026-12-30"
NUMBER = "123456789"
QUERY = {"date_from": DAY, "date_to": DAY, "page": 1}
INBOX, OUTBOX = PROBLEM_REPORTS["yunda"]
SCOPE = {"websiteCode": "10000000", "orgName": "合成网点"}
MAIN = {"bm": 10000000, "mc": "合成网点", "sjgs": "正常", "sjdw": "测试中心"}
BRANCH = {"bm": 10000001, "mc": "合成网点一部", "sjgs": "正常", "sjdw": MAIN["mc"]}
IN = {"ship_no": NUMBER, "prob_main_id": 11, "created_time": DAY + " 08:10:00",
      "site_id": "外站", "site_id_bm": 20000000,
      "recv_site_id": "他站<br/>合成网点一部<br>", "recv_site_nm_arr": "30000000<br>10000001<br>"}
OUT = {**IN, "site_id": "合成网点", "site_id_bm": 10000000, "prob_main_id": 12,
       "recv_site_id": "外站<br>", "recv_site_nm_arr": "20000000<br>"}
PUBLISHED = {k: OUT[k] for k in ("ship_no", "prob_main_id", "created_time", "site_id")}


def form(source, name):
    spec, = (s for s in source.REPORTS if s.name == name)
    return spec


def session(rows=None, more=False):
    sites = rows if rows is not None else [MAIN, BRANCH]
    directory = Mock(return_value={"rows": sites, "total": len(sites), "has_more": more})
    return SimpleNamespace(available=lambda: yd.REPORTS, read=directory, identity=Mock(return_value=SCOPE), scope=SCOPE)


def run(name, fetch, reader=None, **filters):
    return yd.problems.read(reader or session(), form(yd, name), {**QUERY, **filters}, fetch)


@pytest.mark.parametrize("name,flag,hit", [(INBOX, "1", IN), (OUTBOX, "0", OUT)])
def test_inbox_and_outbox_check_the_original_filter_and_intersect_by_id(name, flag, hit):
    fetch = Mock(side_effect=[([IN, OUT], 2), ([hit], 1)])
    reader = session()
    answer = run(name, fetch, reader, waybill_no=NUMBER)
    assert answer["total"] == 1 and answer["rows"][0]["site_id"] == hit["site_id"]
    assert "prob_main_id" not in str(answer) and "<br" not in str(answer)
    assert reader.read.call_args.args == (form(yd, "站点管理"), {"page": 1})
    one, two = (call.args[0] for call in fetch.call_args_list)
    assert one == {"LogisticsId[]": NUMBER, "page": 1, "rows": 200}
    assert two["issuer_site"] == flag and two["rows"] == 200 and two["page"] == 1
    assert two["start_date"] == two["end_date"] == DAY and "LogisticsId[]" not in two
    with pytest.raises(DirectBusinessError):
        run(name, Mock(return_value=([IN, OUT], 2)))
    assert run(name, Mock(side_effect=[([OUT if hit is IN else IN], 1), ([], 0)]),
               waybill_no=NUMBER)["status"] == "no_data"


def test_original_combined_query_and_separate_publish_page_remain_distinct():
    query = Mock(return_value=([IN, OUT], 2))
    result = run(YUNDA_PROBLEM_QUERY, query)
    assert result["total"] == 2 and result["rows"][0]["recv_site_id"] == "他站、合成网点一部"
    assert query.call_args.args[0]["issuer_site"] == "all"
    published = Mock(side_effect=[([PUBLISHED], 1), ([PUBLISHED], 1)])
    assert run(YUNDA_PROBLEM_PUBLISHED, published, waybill_no=NUMBER)["total"] == 1
    assert published.call_args_list[0].args[0]["shipNo[]"] == NUMBER
    assert "issuer_site" not in published.call_args.args[0]
    with pytest.raises(DirectBusinessError):
        run(YUNDA_PROBLEM_PUBLISHED, Mock(return_value=([{**PUBLISHED, "site_id": "合成网点二部"}], 1)))


@pytest.mark.parametrize("bad", [
    {"recv_site_id": "合成网点一部<br>他站"}, {"recv_site_nm_arr": "30000000<br>99999999"},
    {"recv_site_id": "他站<br><br>合成网点一部"}, {"recv_site_nm_arr": "10000001<br>10000001"},
    {"recv_site_id": "他站<br>合成网点二部", "recv_site_nm_arr": "30000000<br>10000002"},
    {"recv_site_id": "合成网点"}, {"recv_site_id": None}, {"site_id": "合成网点"},
    {"prob_main_id": None}, {"prob_main_id": True}, {"created_time": "2026-12-29 09:30:00"},
    {"ship_no": ""}, {"ship_no": "12345678*"}, {"created_time": DAY + " 24:01:00"},
])
def test_yunda_rejects_inferred_membership_shifted_cells_or_bad_fields(bad):
    with pytest.raises((DirectBusinessError, ValueError)):
        run(INBOX, Mock(return_value=([{**IN, **bad}], 1)))


@pytest.mark.parametrize("sites,more", [
    ([BRANCH], False), ([MAIN, BRANCH], True), ([MAIN, MAIN], False),
    ([MAIN, {**BRANCH, "mc": MAIN["mc"]}], False), ([MAIN, {**BRANCH, "sjdw": "其他"}], False),
    ([MAIN, {**BRANCH, "sjgs": "暂停"}], False), ([MAIN, {**BRANCH, "bm": "X"}], False),
])
def test_site_directory_must_be_complete_active_and_unambiguous(sites, more):
    fetch = Mock()
    with pytest.raises(DirectBusinessError):
        run(INBOX, fetch, session(sites, more))
    fetch.assert_not_called()


@pytest.mark.parametrize("source,total", [
    ([], 0), ([IN], 2), ([IN, IN], 2), ([OUT], 1), ([{**IN, "prob_main_id": 15}], 1),
    ([{**IN, "prob_status": "已变化"}], 1),
    ([{**IN, "ship_no": "123456780"}], 1), ([{**IN, "created_time": DAY + " 08:11:00"}], 1),
])
def test_exact_query_never_accepts_changed_or_partial_directional_results(source, total):
    with pytest.raises((ValueError, DirectBusinessError)):
        run(INBOX, Mock(side_effect=[([IN], 1), (source, total)]), waybill_no=NUMBER)


def test_account_drift_and_duplicate_problems_abort_before_returning_a_page():
    reader = session()
    reader.identity.return_value = {**SCOPE, "websiteCode": "90000000"}
    with pytest.raises(DirectBusinessError):
        run(INBOX, Mock(return_value=([IN], 1)), reader)
    with pytest.raises(DirectBusinessError):
        run(INBOX, Mock(return_value=([IN, IN], 2)))


@pytest.mark.parametrize("name,field", [("收到问题件查询", "SEND_SITE"), ("登记问题件查询", "REGISTER_SITE")])
def test_ronghui_form_and_original_row_must_match_the_same_role(name, field):
    spec = form(rh, name)
    info = {"loginSiteCode": "001", "loginSiteName": "合成操作场"}
    reader = SimpleNamespace(info=info, site="001")
    args = spec.payload({**QUERY, "waybill_no": "R12345678901"}, info)
    assert args[field] == "合成操作场" and args[field + "_CODE"] == "001" and args["BILL_CODE"] == "R12345678901"
    if field == "REGISTER_SITE":
        assert args["LOGIN_SITE_CODE"] == "001" and args["BL_REPLY"] == "0"
    row = {field: "合成操作场", field + "_CODE": "001", "REGISTER_DATE": "2026/12/30 22:45:59",
           "GUID": "first", "BILL_CODE": "R12345678901"}
    rh._problem_rows(reader, spec, QUERY, [row, {**row, "GUID": "second"}])
    for change in ({field: "合成操作场一部"}, {field + "_CODE": "002"}, {"REGISTER_DATE": ""},
                   {"REGISTER_DATE": "2026/12/31 00:00:00"}, {"GUID": "first"}, {"GUID": None}, {"BILL_CODE": ""}):
        with pytest.raises((ValueError, DirectBusinessError)):
            rh._problem_rows(reader, spec, QUERY, [row, {**row, "GUID": "second", **change}])


@pytest.mark.parametrize("name,field", [("收到问题件查询", "SEND_SITE"), ("登记问题件查询", "REGISTER_SITE")])
def test_ronghui_problem_pages_validate_the_whole_original_set_before_slicing(monkeypatch, name, field):
    spec = form(rh, name)
    info = {"loginSiteCode": "001", "loginSiteName": "合成操作场"}
    response = SimpleNamespace(status_code=200, text=spec.call)
    reader = SimpleNamespace(info=info, site="001", session=Mock(), pages={spec.menu: [{"url": "fixture"}]},
                             budget=Mock())
    reader.session.get.return_value = response
    monkeypatch.setattr(rh, "resolve_login_site_code", Mock())
    cols = [{"field": key, "title": title} for key, title in [
        ("BILL_CODE", "运单号"), ("REGISTER_DATE", "登记时间"), ("REGISTER_SAVE_DATE", "保存时间"), ("TYPE", "类型")]]
    monkeypatch.setattr(rh, "ronghui_columns", lambda *_: cols)
    stamp = "2026/12/30 22:45:59"
    rows = [{"GUID": f"hidden-{i}", "BILL_CODE": f"R{(i // 2):011d}", "REGISTER_DATE": stamp,
             "REGISTER_SAVE_DATE": stamp, "TYPE": str(i), field: "合成操作场", field + "_CODE": "001"} for i in range(32)]
    source = Mock(return_value={"rows": rows, "total": len(rows)})
    monkeypatch.setattr(rh, "_ronghui_rows", source)
    query = checked(dict(QUERY, platform="ronghui", account_id="ronghui_default", report=name, action="query"))
    first = rh.Reader.read(reader, spec, query)
    rows.reverse()
    second = rh.Reader.read(reader, spec, {**query, "page": 2})
    assert first["snapshot"] == second["snapshot"] and first["total"] == second["total"] == 32
    for req in source.call_args_list:
        assert req.args[3]["pageIndex"] == 0 and req.args[3]["pageSize"] == rh.SNAPSHOT_SIZE
    visible = first["rows"] + second["rows"]
    assert len(first["rows"]) == 20 and len(second["rows"]) == 12
    assert len({r["BILL_CODE"] for r in visible}) == 16 and {r["TYPE"] for r in visible} == set(map(str, range(32)))
    assert all("GUID" not in row for row in visible)
    data = {**query, **spec.describe(), "account": dict(ACCOUNTS["ronghui"])["ronghui_default"],
            "fetched_at": DAY + " 23:00:00", **first}
    assert validated_result(query, {"ok": True, "data": data}) == data
    for update in ({"snapshot": None}, {"total": 501}, {"page_size": 21}, {"snapshot": "remove"}):
        bad = {**data, **update}
        if bad["snapshot"] == "remove":
            del bad["snapshot"]
        with pytest.raises(ValueError):
            validated_result(query, {"ok": True, "data": bad})
    for rejected, total in ((rows[:20], 32), (rows, 501), (rows[:20] + rows[:12], 32),
                            ([*rows[:-1], {**rows[-1], field + "_CODE": "002"}], 32)):
        source.return_value = {"rows": rejected, "total": total}
        with pytest.raises(DirectBusinessError):
            rh.Reader.read(reader, spec, query)
    source.return_value = {"rows": rows, "total": 32}
    rows[0]["TYPE"] = "已经变化"
    assert rh.Reader.read(reader, spec, query)["snapshot"] != first["snapshot"]


def test_shared_response_rejects_wrong_menu_date_or_number_even_if_original_name_matches():
    query = checked({**QUERY, "platform": "yunda", "account_id": "yunda_default", "action": "query",
                     "report": INBOX, "waybill_no": NUMBER})
    data = {**query, **form(yd, INBOX).describe(), "account": dict(ACCOUNTS["yunda"])["yunda_default"],
            "fetched_at": DAY + " 23:00:00", **run(INBOX, Mock(return_value=([IN], 1)))}
    assert validated_result(query, {"ok": True, "data": data}) == data
    for bad in ({"menu": "客服系统/问题件发布"}, {"report": YUNDA_PROBLEM_QUERY}, {"date_basis": "接收日期"},
                {"waybill_filter": False}, {"scope_note": ""}, {"rows": [{"ship_no": "888888888"}]}):
        with pytest.raises(ValueError):
            validated_result(query, {"ok": True, "data": {**data, **bad}})
