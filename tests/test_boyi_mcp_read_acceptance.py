"""Local, entirely synthetic evidence. Never consult platform sessions from this report."""
from __future__ import annotations

import csv
from copy import deepcopy
from types import SimpleNamespace

import pytest

from scripts import boyi_mcp_read_acceptance as audit


def sample(monkeypatch):
    monkeypatch.setattr(audit, "ACCOUNTS_BY_ID", {"example": ("best", "合成站点")})
    spec = SimpleNamespace(name="记录", menu="日常/记录", basis="日期", waybill=True, required_number=False)
    monkeypatch.setattr(audit, "_adapter", lambda p: SimpleNamespace(REPORTS=(spec,)))
    scope = {"platform": "best", "account": "example"}
    unit = {**scope, "name": "记录", "date": "2026-12-30", "time": "2026-12-31T01:00:00+08:00"}
    page = {**unit, "status": "read", "rows": 20, "total": 21, "cols": 3, "more": True, "csv": True,
            "next_verified": True}
    catalog = {**scope, "menus": [["日常", "记录"], ["日常", "其他"], ["日常", "其他"]]}
    return {"menus": [catalog], "lists": [{**scope, "reports": ["记录"], "count": 1, "time": unit["time"]}],
            "exact": [{**unit, "samples": 2, "match": True}], "reads": [page],
            "exports": [{**unit, "stable": True, "total": 21, "pages": 2, "exported": 21}],
            "finance": [{**unit, "name": "detail", "status": "no_data", "total": 0}]}


def test_keeps_duplicate_menus_and_independent_acceptance_dimensions(tmp_path, monkeypatch):
    evidence = sample(monkeypatch)
    accounts, checked, notes = audit.assemble(evidence)
    assert accounts[0][2:] == [3, 1, 1, 1, 0, 0, 0, 2]
    assert len(notes) == 2 and notes[0][2] != notes[1][2]
    assert checked[0][10:] == ["已核对", "整表核对", "精确命中"]
    folder = tmp_path / "acceptance"
    audit.write_report(evidence, folder)
    assert "明细首页" in (folder / "index.html").read_text(encoding="utf-8")
    with (folder / "checks.csv").open(encoding="utf-8-sig") as f:
        assert len(list(csv.reader(f))) == 4
    with pytest.raises(FileExistsError):
        audit.write_report(evidence, folder)


def test_permission_list_scopes_only_actual_denials_and_escapes_menu_text(monkeypatch):
    data = sample(monkeypatch)
    assert 'id="permissions"' not in audit.render(data)[0]
    data["menus"][0]["menus"][-1] = ["日常", "附加"]
    data["conditions"] = [{"platform": "best", "account": "example", "path": "日常/" + name, "reason": "denied"}
                          for name in ("其他", "附加")]
    html, _ = audit.render(data)
    assert "原站拒绝读取的 2 项菜单" in html and "百世 · 合成站点（2 项）" in html and 'id="show-denied"' in html
    overview = audit._permission_overview([
        ("融辉", "示例站", "业务/名称&符号", "", "原站未授权"),
        ("韵达", "韵达一级网点", "业务/示例", "", "原站未授权"),
        ("百世", "合成网点", "业务/其他错误", "", "原站查询 500"),
    ])
    assert "融辉 · 示例站" in overview and "名称&amp;符号" in overview and "其他错误" not in overview
    assert "韵达一级网点（1 项）" in overview and "韵达 · 韵达" not in overview


def test_whole_bill_checks_keep_distinct_scopes_and_reject_partial_evidence(monkeypatch):
    evidence = sample(monkeypatch)
    item = dict(evidence["finance"][0], status="verified", pages=2, total=21, groups=4, verified_rows=21,
                verified=True, summary_only_zero=0, gross_differs=False, prior_total=21, prior_unique=19,
                prior_at="2026-12-31T00:00:00+08:00")
    evidence["finance_full"] = [item]
    html, _ = audit.render(evidence)
    assert "核对" in html and "分类和净额一致" in html and "仅 19 个不同流水号" in html
    later = {**item, "status": "failed", "time": "2026-12-31T03:00:00+08:00"}
    assert "分类和净额一致" not in audit._bill_checks([item, later])
    assert ">核对失败<" in audit._bill_checks([later, item])
    success = {**item, "time": "2026-12-31T04:00:00+08:00"}
    retried = audit._bill_checks([success, later, item])
    assert "分类和净额一致" in retried and "1 次，最近 12-31 03:00:00" in retried
    assert ">核对失败<" not in retried
    week = {**item, "date": "2026-12-24", "date_to": "2026-12-30"}
    assert "2026-12-24 至 2026-12-30" in audit._bill_checks([week, item])
    with pytest.raises(ValueError):
        audit._bill_checks([{**item, "date_to": "2026-12-01"}])
    for bad in ({"pages": 1}, {"verified_rows": 20}, {"verified": False}, {"total": True},
                {"prior_unique": 22}, {"prior_at": later["time"]}, {"summary_only_zero": 1},
                {"name": "detail-branch-1"}, {"status": "no_data"}):
        with pytest.raises(ValueError):
            audit._bill_checks([{**item, **bad}])


def test_followup_guidance_requires_one_unmatched_menu_and_no_duplicate_claims(monkeypatch):
    evidence = sample(monkeypatch)
    evidence["menus"][0]["menus"] = [["日常", "记录"], ["订单", "满帮专线订单管理"], ["账户", "安全日志"]]
    condition = dict(platform="best", account="example", path="订单/满帮专线订单管理", reason="unbound")
    evidence["conditions"] = [condition]
    html, rows = audit.render(evidence)
    assert "原站未绑定" in html and "账户关系由本人" in html and "人员与安全管理" in html
    assert [row[4] for row in rows] == ["有记录", "原站未绑定", "人员与安全管理"]
    for claims in ([condition, condition], [{**condition, "path": "日常/记录"}],
                   [{**condition, "path": "订单/不存在"}], [{**condition, "reason": "assumed"}]):
        with pytest.raises(ValueError):
            audit.assemble({**evidence, "conditions": claims})
    evidence["menus"][0]["menus"].append(["订单", "满帮专线订单管理"])
    with pytest.raises(ValueError):
        audit.assemble(evidence)


def test_newer_failure_is_visible_without_prior_counts(monkeypatch):
    evidence = sample(monkeypatch)
    latest = {**evidence["reads"][0], "failed": True, "time": "2026-12-30T18:00:00+00:00"}
    evidence["reads"].insert(0, latest)
    accounts, checked, _ = audit.assemble(evidence)
    assert accounts[0][7] == 1 and checked[0][4] == "查询失败" and not any(checked[0][7:])


def test_export_cannot_rely_on_another_day_another_volume_or_prior_success(monkeypatch):
    data = sample(monkeypatch)
    for changes, label in (({"date": "2026-12-29"}, "首页转换"), ({"exported": 20}, "整表未通过"),
                           ({"pages": 3}, "整表未通过"), ({"stable": False}, "整表未通过")):
        evidence = deepcopy(data)
        evidence["exports"][0].update(changes)
        assert audit.assemble(evidence)[1][0][11] == label
    data["exact"][0]["date"] = "2026-12-28"
    assert audit.assemble(data)[1][0][12] == "精确命中（2026-12-28）"


@pytest.mark.parametrize("fault", ["menu", "shape", "zero", "duplicate", "account", "time", "unknown"])
def test_reject_untrusted_labels_and_mismatched_evidence(fault, monkeypatch):
    evidence = sample(monkeypatch)
    if fault == "menu":
        evidence["menus"][0]["menus"].append(["=1+1"])
    if fault == "shape":
        evidence["reads"][0]["total"] = 19
    if fault == "zero":
        evidence["finance"][0]["total"] = 1
    if fault == "duplicate":
        evidence["menus"][0]["menus"].append(["日常", "记录"])
    if fault == "account":
        evidence["lists"][0]["platform"] = "ronghui"
    if fault == "time":
        evidence["reads"][0]["time"] = "2026-12-30"
    if fault == "unknown":
        evidence["lists"][0]["reports"] = ["未知"]
    with pytest.raises(ValueError):
        audit.render(evidence)


@pytest.mark.parametrize("name", sorted(audit.COUNT_VIEWS))
def test_real_zero_from_count_view_is_distinct_from_empty_or_missing_evidence(name):
    spec = SimpleNamespace(name=name, basis="日期" if "任务" in name else "", waybill=False, required_number=False)
    row = dict(platform="best", status="read", time="2026-12-31T07:53:00+08:00", total=1, rows=1,
               cols=1, more=False, date="2026-12-30" if spec.basis else "")
    for value in (0, 12):
        result = audit._result(spec, {**row, "source_count": value}, None, None)
        assert result[0] == "仅核对计数" and result[3:6] == [value, 1, 1]
    for change in ({}, {"source_count": False}, {"source_count": -1}, {"source_count": 0, "cols": 2}):
        with pytest.raises(ValueError):
            audit._result(spec, {**row, **change}, None, None)


def test_distinct_days_have_separate_outcomes_and_counts(monkeypatch):
    evidence = sample(monkeypatch)
    row = evidence["reads"][0]
    evidence["reads"].extend([
        {**row, "failed": True, "time": "2026-12-31T05:00:00+08:00"},
        {**row, "date": "2026-12-31", "time": "2026-12-31T04:30:00+08:00", "total": 0,
         "rows": 0, "status": "no_data", "more": False},
    ])
    detail = audit._date_comparison(evidence)
    assert "2026-12-30</td><td>查询失败</td><td></td>" in detail
    assert "2026-12-31</td><td>无数据</td><td>0</td>" in detail
    assert audit.render(evidence)[1][0][4] == "查询失败"


def test_failed_attempts_remain_separate_from_the_current_result(monkeypatch):
    data = sample(monkeypatch)
    row = data["reads"][0]
    data["reads"].extend([
        {**row, "time": "2026-12-29T01:00:00+08:00", "failed": True, "reason": "REPORT_TIMEOUT"},
        {**row, "date": "2026-12-28", "failed": True, "reason": "unsafe content"},
    ])
    details = audit._rechecks(data)
    assert "查询异常和复查结果" in details and "页面超时" in details and "有记录" in details
    assert "2026-12-28" in details and "查询失败" in details and "unsafe content" not in details
    assert "2026-12-30" in details and "查询异常和复查结果" in audit.render(data)[0]


def test_last_page_proof_is_not_a_full_export(monkeypatch):
    evidence = sample(monkeypatch)
    evidence["exports"] = []
    base = {**evidence["reads"][0], "pages": 2, "tail_size": 1, "consistent": True,
            "unchanged": True, "different": True, "prior_same": True, "ok": True}
    evidence["tails"] = [base]
    row = audit.assemble(evidence)[1][0]
    assert row[10:12] == ["已核对，末页第2页共1行", "首页转换"]
    for error in ({"pages": 3}, {"tail_size": 2}, {"total": 22}, {"unchanged": False}, {"ok": 1}):
        evidence["tails"] = [{**base, **error}]
        with pytest.raises(ValueError):
            audit.assemble(evidence)
    for older in ({"date": "2026-12-29"}, {"time": "2026-12-30T17:00:00+08:00"}):
        evidence["tails"] = [{**base, **older}]
        assert audit.assemble(evidence)[1][0][10] == "已核对"
    evidence["tails"] = [{**base, "ok": False}]
    assert audit.assemble(evidence)[1][0][10] == "末页未通过"


def test_paging_controls_never_replace_older_totals_or_call_an_empty_list_verified(monkeypatch):
    monkeypatch.setattr(audit, "ACCOUNTS_BY_ID", {"example": ("ronghui", "合成站点")})
    unit = dict(platform="ronghui", account="example", name="模拟记录", date="2026-12-30")
    old = dict(unit, time="2026-12-31T09:10:00+08:00", rows=20, more=True, total=46)
    current = dict(unit, time="2026-12-31T10:20:00+08:00", total=31, pages=2)
    batch = dict(current, mode="batch", matched=True, batch_rows=31)
    ids = dict(current, mode="ids", unique=31, repeated=0, stable=True)
    filtered = dict(current, mode="filtered", matched=True, unique=41, source_rows=41, stable=True)
    empty = dict(current, mode="empty", total=0, pages=0)

    def render(*rows):
        return audit._paging_rechecks({"reads": [old], "paging_rechecks": list(rows)})

    for ok in (batch, ids, filtered):
        info = render(ok)
        assert ">46<" in info and ">31<" in info and "10:20:00" in info and "09:10:00" in info
    assert "本次无数据，未复验多页" in render(empty)
    for change in (dict(ids, repeated=1), dict(ids, unique=30), dict(ids, stable=False), dict(batch, matched=False),
                   dict(filtered, unique=40), dict(filtered, source_rows=30), dict(empty, total=31),
                   dict(ids, time="2026-12-30T10:20:00+08:00"), dict(ids, pages=3), dict(batch, date="2026-12-31")):
        with pytest.raises(ValueError):
            render(change)
    with pytest.raises(ValueError):
        render(batch, ids)


def test_problem_week_keeps_repeated_page_failure_after_success():
    day = dict(platform="ronghui", account="price_default", name="收到问题件查询", date="2026-12-24",
               date_to="2026-12-30", total=32, pages=2, daily_rows=32)
    bad = dict(day, time="2026-12-31T09:10:00+08:00", overlap=True, unique=20, distinct_daily=32, matched=False)
    good = dict(day, time="2026-12-31T09:30:00+08:00", exported=32, matched=True, fingerprint=True, stable=True,
                full_identifiers=True, by_day=True, days=7, empty=0, parsed=True)
    other = dict(good, platform="yunda", account="yunda_default", name=audit.PROBLEM_REPORTS["yunda"][1])
    del other["full_identifiers"]
    html = audit._issue_exports({"issue_exports": [good, other, bad]})
    assert html.index("重复 12 行") < html.index("逐日逐行一致") and html.count("逐日逐行一致") == 2
    for row, changes in ((bad, {"unique": 32}), (bad, {"distinct_daily": 20}), (bad, {"matched": True}),
                         (good, {"by_day": False}), (good, {"full_identifiers": False}), (good, {"pages": 3}),
                         (other, {"exported": 31}), (other, {"daily_rows": 31}), (other, {"name": "问题件发布"}),
                         (good, {"date": "2026-12-25"}), (good, {"fingerprint": False}), (good, {"empty": 7})):
        with pytest.raises(ValueError):
            audit._issue_exports({"issue_exports": [{**row, **changes}]})


def test_separate_period_export_never_credits_an_unstable_or_partial_read():
    item = {"account": "yunda_default", "platform": "yunda", "name": "签收扫描表", "date": "2026-12-24",
            "date_to": "2026-12-30", "time": "2026-12-31T03:03:00+08:00", "pages": 3, "total": 49,
            "exported": 49, "fingerprint": True, "stable": True}
    assert "跨日完整导出复核" in audit._range_exports({"ranges": [item]})
    for fault in ({"date_to": "2026-12-31"}, {"stable": False}, {"exported": 48}, {"pages": 4}, {"fingerprint": 1}):
        with pytest.raises(ValueError):
            audit._range_exports({"ranges": [{**item, **fault}]})


def test_station_comparison_requires_newer_same_day_scoped_read():
    base = {"name": "签收扫描表", "platform": "yunda", "account": "yunda_default", "date": "2026-12-30",
            "time": "2026-12-31T02:10:00+08:00", "total": 201, "rows": 20, "cols": 4, "status": "read", "more": True}
    old = {**base, "superseded_scope": True}
    new = {**base, "time": "2026-12-31T07:10:00+08:00", "total": 61, "station_checked": True}
    html = audit._station_rechecks({"reads": [new, old]})
    assert "旧筛选条数（弃用）" in html and "201" in html and "61" in html
    for fault in ({"date": "2026-12-29"}, {"time": old["time"]}, {"station_checked": 1}):
        with pytest.raises(ValueError):
            audit._station_rechecks({"reads": [old, {**new, **fault}]})


def test_only_the_verified_duplicate_tracking_menu_is_counted(monkeypatch):
    monkeypatch.setattr(audit, "ACCOUNTS_BY_ID", {"example": ("yunda", "合成网点")})
    spec = SimpleNamespace(name="快件跟踪", menu="客服系统/快件跟踪", basis="", waybill=True, required_number=True)
    monkeypatch.setattr(audit, "_adapter", lambda p: SimpleNamespace(REPORTS=(spec,)))
    scope = {"platform": "yunda", "account": "example"}
    unit = {**scope, "name": "快件跟踪", "date": "", "time": "2026-12-31T01:00:00+08:00"}
    page = {**unit, "status": "read", "rows": 1, "total": 1, "cols": 4, "more": False,
            "sites": 0, "mentions": 1, "states": 1, "required": True,
            "source_start": "2026-12-30", "source_end": "2026-12-30"}
    catalog = {**scope, "menus": [["客服系统", "快件跟踪"], ["客服系统", "快件跟踪"]]}
    data = {"menus": [catalog], "lists": [{**scope, "reports": ["快件跟踪"], "count": 1, "time": unit["time"]}],
            "reads": [page], "exact": [], "exports": [], "finance": []}
    with pytest.raises(ValueError):
        audit.assemble(data)
    catalog["tracking_index"] = 2
    accounts, verified, other = audit.assemble(data)
    assert accounts[0][2:5] == [2, 1, 1]
    assert "同名入口 2" in verified[0][2] and "同名入口 1" in other[0][2]
    assert "实单轨迹抽样" in audit.render(data)[0]
    catalog["relay_index"] = 2
    with pytest.raises(ValueError):
        audit.assemble(data)
    catalog["relay_index"] = 1
    assert "结算页跳转" in audit.assemble(data)[2][0][4]
    page["mentions"] = 2
    with pytest.raises(ValueError):
        audit.render(data)


def test_fixed_dashboard_period_must_be_verified(monkeypatch):
    row = {**sample(monkeypatch)["reads"][0], "name": "签收订单分析", "date": ""}
    spec = SimpleNamespace(name=row["name"], basis="", waybill=False, required_number=False)
    with pytest.raises(ValueError):
        audit._result(spec, row, None, None)
    row.update(original_start="2026-12-30", original_end="2026-12-30")
    assert audit._result(spec, row, None, None)[1] == "原站 2026-12-30 至 2026-12-30"


def test_route_evidence_retains_independent_district_results(monkeypatch):
    data = sample(monkeypatch)
    current = "湖南省/长沙市/雨花区"
    other = "湖南省/邵阳市/大祥区"
    site = SimpleNamespace(name="路由查询", basis="星期", waybill=False, required_number=False)
    monkeypatch.setattr(audit, "_adapter", lambda p: SimpleNamespace(REPORTS=(site,)))
    row = {**data["reads"][0], "name": site.name, "destination": current}
    data["reads"] = [row, {**row, "time": "2026-12-31T05:00:00+08:00", "destination": other, "failed": True}]
    detail = audit._date_comparison(data)
    assert current + "</td><td>有记录" in detail and other + "</td><td>查询失败" in detail
    check = audit._rechecks(data)
    assert other in check and current not in check and "查询失败" in check
    for bad in (None, "湖南省/长沙市/雨花区/详细地址", "雨花区", "http://other.invalid/"):
        with pytest.raises(ValueError):
            audit._result(site, {**row, "destination": bad}, None, None)


def test_scoped_registration_samples_are_distinct_from_tracking_evidence():
    item = dict(platform="best", account="best_default", name=audit.DELAY.name, time="2026-12-31T01:00:00+08:00",
                date="", source_start="2026-12-17", source_end="2026-12-23", sample_index=1,
                status="no_data", total=0, rows=0, cols=6, more=False, required=True)
    html = audit._tracking_checks({"reads": [item, dict(item, sample_index=0)]})
    assert html.count("延期派送登记记录") == 2 and "非空行和导出" in html and "无数据" in html
    assert "有登记" in audit._tracking_checks({"reads": [dict(item, rows=1, total=1, status="read")]})
    for bad in ({"required": False}, {"rows": 1}, {"status": "read"}, {"cols": 7}, {"source_end": "2026-12-24"},
                {"platform": "yunda", "account": "yunda_default"}):
        with pytest.raises(ValueError):
            audit._tracking_checks({"reads": [{**item, **bad}]})


def test_single_bill_summary_separates_lookup_only_incomplete_and_empty(monkeypatch):
    data = sample(monkeypatch)
    html, rows = audit.render(data)
    assert 'href="#number-checks"' in html and 'id="number-checks"' in html
    sample_row, = [entry for entry in rows if entry[-1] == "精确命中"]
    records = [[*sample_row[:-1], status] for status in (
        "精确命中（2026-12-30）", "部分命中，2 行未核实", "带单号查询", "不适用",
        "缺少样本", "无合规样本", "待核对", "未通过", "缺少样本")]
    summary = audit._number_summary(records)
    assert "涉及 8 个账号与报表组合" in summary
    assert "<td>合计</td><td></td>" + "".join(f"<td>{n}</td>" for n in [1, 1, 1, 2, 1, 1, 1]) in summary
    assert audit._number_summary([records[3]]) == ""


def test_last_failed_scope_is_visible_without_exposing_diagnostics(monkeypatch):
    data = sample(monkeypatch)
    monkeypatch.setattr(audit._adapter("best").REPORTS[0], "max_days", 7, raising=False)
    failed = {**data["reads"][0], "date_to": "2026-12-30", "failed": True, "reason": "request",
              "code": "PLATFORM_REJECTED", "error": "原站私有内容"}
    prior = {**failed, "time": "2026-12-31T00:00:00+08:00", "code": "内部错误正文"}
    ok = {**data["reads"][0], "date_to": "2026-12-30", "field": True, "status": "no_data",
          "rows": 0, "total": 0, "more": False, "samples": 0, "time": "2026-12-31T02:00:00+08:00"}
    other = {**ok, "date": "2026-12-29", "date_to": "2026-12-29"}
    history = [failed, other, prior]
    html, _ = audit.render({**data, "sampling": history})
    assert 'id="number-gaps"' in html and "仍有 1 组未核实" in html and "含 2 次查询失败" in html
    assert html.count("原站拒绝本次查询") == 2 and "原站私有内容" not in html and "内部错误正文" not in html
    html, _ = audit.render({**data, "sampling": [ok, *history]})
    assert 'id="number-gaps"' not in html and "含 2 次查询失败" in html
    assert html.count("原站拒绝本次查询") == 1


def test_range_filters_preserve_the_original_day_and_show_failed_attempts(monkeypatch):
    data = sample(monkeypatch)
    monkeypatch.setattr(audit._adapter("best").REPORTS[0], "max_days", 7, raising=False)
    data["exact"] = []
    source = {**data["reads"][0], "date": "2026-12-24", "date_to": "2026-12-30", "rows": 2, "total": 2,
              "more": False, "samples": 2, "field": True, "found": 1, "exact": True, "known_positive": True,
              "snapshot_matches": True}
    data["sampling"] = [{**source, "failed": True, "time": "2026-12-31T00:00:00+08:00"}, source]
    html, rows = audit.render(data)
    assert "含 1 次查询失败" in html and "单号筛选补充核对" in html
    assert rows[0][5] == "2026-12-30" and rows[0][7:9] == [21, 20]
    assert rows[0][12] == "精确命中（2026-12-24 至 2026-12-30）"
    for changes in ({"snapshot_matches": False}, {"exact": False}, {"found": 0}, {"known_positive": False}):
        data["sampling"] = [{**source, **changes}]
        assert audit.assemble(data)[1][0][12] == "未通过"
    data["sampling"] = [source, {**source, "failed": True, "time": "2026-12-31T02:00:00+08:00"}]
    assert audit.assemble(data)[1][0][12] == "待核对"
    for bad in ({"field": False}, {"name": "别的报表"}, {"date": "2026-12-23"}, {"date_to": "2027-01-01"},
                {"samples": 3}, {"samples": False}, {"samples": 0}, {"status": "no_data"},
                {"account": "other"}, {"found": True}, {"total": 1}):
        with pytest.raises(ValueError):
            audit.render({**data, "sampling": [{**source, **bad}]})


def test_all_waybills_must_reconstruct_the_same_source_table(monkeypatch):
    data = sample(monkeypatch)
    monkeypatch.setattr(audit._adapter("best").REPORTS[0], "max_days", 7, raising=False)
    entry = {**data["reads"][0], "date": "2026-12-17", "date_to": "2026-12-23",
             "time": "2026-12-31T02:00:00+08:00", "rows": 7, "total": 7, "more": False, "samples": 4,
             "field": True, "found": 7, "exact": True, "known_positive": True, "snapshot_matches": True,
             "reviewed": 4, "original_stable": True}
    html, _ = audit.render({**data, "sampling": [entry]})
    assert "1 组逐单一致" in html and "4 个单号" in html and "回查共 7 行" in html
    for change in ({"reviewed": 3}, {"found": 4}, {"original_stable": False}, {"reviewed": True}):
        with pytest.raises(ValueError):
            audit.render({**data, "sampling": [{**entry, **change}]})
    latest = {**entry, "time": "2026-12-31T02:30:00+08:00", "failed": True}
    assert "1 组逐单一致" not in audit.render({**data, "sampling": [latest, entry]})[0]


def test_skipped_identifiers_cannot_receive_whole_list_credit(monkeypatch):
    data = sample(monkeypatch)
    monkeypatch.setattr(audit._adapter("best").REPORTS[0], "max_days", 7, raising=False)
    source = {**data["reads"][0], "date": "2026-12-24", "date_to": "2026-12-30",
              "time": "2026-12-31T02:00:00+08:00", "rows": 9, "total": 9, "more": False,
              "samples": 7, "found": 7, "field": True, "reviewed": 7, "exact": True, "known_positive": True,
              "snapshot_matches": True, "original_stable": True, "skipped": 2}
    failed = {**source, "time": "2026-12-31T01:30:00+08:00", "failed": True, "reason": "ineligible"}
    html, matrix = audit.render({**data, "sampling": [source, failed]})
    assert "单号格式待核对" in html and "2 行未核实" in html and "1 组逐单一致" not in html
    assert "部分命中" in matrix[0][-1] and "2 行未核实" in matrix[0][-1]
    for bad in ({"skipped": 0}, {"skipped": True}, {"skipped": -1}, {"reviewed": 8, "samples": 8}):
        with pytest.raises(ValueError):
            audit.render({**data, "sampling": [{**source, **bad}]})


def test_command_checks_keep_workstation_isolated_from_live_reads(monkeypatch):
    evidence = sample(monkeypatch)
    when = "2026-12-31T09:30:00+08:00"
    trial = {
        "workstation": {"mode": "local_only", "reason": "PRIVATE_READS_NOT_CONFIGURED",
                        "tools": 16, "drafts": 1, "refused": 1, "time": when},
        "bills": {"date": "2026-12-31", "units": sum(map(len, audit.PLATFORM_BILL_ACCOUNTS.values())) + 2,
                  "totals": sum(map(len, audit.PLATFORM_BILL_ACCOUNTS.values())), "branches": 2,
                  "no_data": 2, "failed": 0, "complete": True, "time": when},
        "issues": [{"account": "example", "platform": "best", "name": "本公司问题件处理（登记方）",
                    "date": "2026-12-30", "time": when, "rows": 20, "total": 25,
                    "parsed": True, "status": "read", "untrusted": "DO_NOT_SHOW"}],
    }
    html, matrix = audit.render({**evidence, "trial": trial})
    assert "仅 16 个本机工具" in html and "查询今天的预付款账单" in html
    assert "昨天登记的问题件" in html and "共 25 条" in html and "DO_NOT_SHOW" not in html
    assert "未通过生产入口调用" in html and "证据截至 2026-12-31 09:30:00" in html and len(matrix) == 3
    for part, updates in [
        ("workstation", {"mode": "connected"}), ("workstation", {"refused": False}),
        ("bills", {"branches": 1}), ("bills", {"failed": 1, "no_data": 1}), ("bills", {"date": "2026-12-30"}),
        ("issues", {"name": "问题件发布"}), ("issues", {"date": "2026-12-31"}), ("issues", {"rows": 21}),
        ("issues", {"status": "no_data"}), ("issues", {"parsed": False}), ("issues", {"account": "unknown"}),
    ]:
        wrong = deepcopy(trial)
        unit = wrong[part][0] if part == "issues" else wrong[part]
        unit.update(updates)
        with pytest.raises(ValueError):
            audit._command_checks(wrong)
    for invalid in ([], trial["issues"] * 2):
        with pytest.raises(ValueError):
            audit._command_checks({**trial, "issues": invalid})


def test_directional_command_proof_never_counts_the_combined_or_publish_page_as_a_direction(monkeypatch):
    monkeypatch.setattr(audit, "ACCOUNTS_BY_ID", {"example": ("yunda", "合成网点")})
    stamp = "2026-12-31T09:30:00+08:00"
    size = sum(map(len, audit.PLATFORM_BILL_ACCOUNTS.values()))

    def entry(name, count):
        return {"platform": "yunda", "account": "example", "date": "2026-12-30", "name": name, "time": stamp,
                "total": count, "rows": count, "status": "read" if count else "no_data", "parsed": True}

    received, sent = audit.PROBLEM_REPORTS["yunda"]
    trial = {
        "workstation": {"mode": "local_only", "reason": "PRIVATE_READS_NOT_CONFIGURED",
                        "tools": 16, "drafts": 1, "refused": 1, "time": stamp},
        "bills": {"date": "2026-12-31", "units": size, "totals": size, "branches": 0,
                  "no_data": 0, "failed": 0, "complete": True, "time": stamp},
        "issues": [entry(received, 6), entry(sent, 5)],
        "yunda_views": [entry("问题件查询", 10), entry("问题件发布", 3)],
    }
    info = audit._command_checks(trial)
    assert "收到 6 条，登记 5 条" in info and "综合查询 10 条，单独的发布页 3 条" in info
    for patch in ({"issues": [entry(sent, 4)]}, {"issues": [entry(sent, 1), entry(sent, 1)]},
                  {"yunda_views": [entry("问题件查询", 7), entry(sent, 3)]},
                  {"yunda_views": [entry("问题件查询", 7), {**entry("问题件发布", 3), "date": "2026-12-29"}]},
                  {"issues": [entry("问题件查询", 4), entry("问题件发布", 3)]}):
        with pytest.raises(ValueError):
            audit._command_checks({**trial, **patch})


def test_history_proof_keeps_empty_control_separate_and_redacts_original_text(monkeypatch):
    monkeypatch.setattr(audit, "ACCOUNTS_BY_ID", {"example": ("best", "合成网点")})
    received, sent = audit.PROBLEM_REPORTS["best"]
    shared = dict(platform="best", account="example", time="2026-12-31T14:30:00+08:00",
                  date="2026-12-25", date_to="2026-12-31", matched=True, source_stable=True, parsed=True,
                  csv=True, sample_role=0, recent=True, user_data="DO_NOT_SHOW")
    first = dict(shared, name=received, original=22, total=2, status="read")
    second = dict(shared, name=sent, original=0, total=0, status="no_data")
    text = audit._history_checks([first, second])
    assert "2 条，逐行一致" in text and "缺登记样本" in text and "DO_NOT_SHOW" not in text
    positive = dict(second, original=3, total=1, status="read", sample_role=1)
    assert "1 条，逐行一致" in audit._history_checks([first, positive])
    assert audit._history_checks(None) == ""
    for invalid in ([], [first], [first, first], [first, second, positive]):
        with pytest.raises(ValueError):
            audit._history_checks(invalid)
    for patch in ({"account": "other"}, {"platform": "ronghui"}, {"status": "read"}, {"sample_role": 1},
                  {"name": "问题件发布"}, {"original": 1}, {"total": False}, {"csv": 1}, {"recent": False},
                  {"date": "2026-12-24"}, {"parsed": False}, {"matched": False}, {"source_stable": False},
                  {"date": "2026-12-26", "recent": False}, {"date_to": "2027-01-01", "recent": False}):
        with pytest.raises(ValueError):
            audit._history_checks([first, {**second, **patch}])
    for patch in ({"total": 4}, {"sample_role": 0}, {"sample_role": True}):
        with pytest.raises(ValueError):
            audit._history_checks([first, {**positive, **patch}])


def test_service_detail_evidence_requires_all_records_and_only_displays_counts(monkeypatch):
    monkeypatch.setattr(audit, "ACCOUNTS_BY_ID", {"rh": ("ronghui", "合成站"), "yd": ("yunda", "合成网点")})
    base = dict(time="2026-12-31T15:30:00+08:00", date="2026-12-25", date_to="2026-12-31", status="verified",
                authoritative=True, site_check=True, role_verified=True, matched=True, stable=True, exact_number=True,
                original=2, returned=2, checked=2, positive=1, amount=3, external_id="绝不能出现在验收页")
    items = [dict(base, account=account, platform=platform, role=role)
             for account, platform in (("rh", "ronghui"), ("yd", "yunda")) for role in (0, 1)]
    items[1].update(positive=0, amount=0)
    result = audit._service_details(items)
    assert "融辉核对 4 条" in result and "韵达核对 4 条" in result
    assert "列出 0 张图片" in result and "回复 3 条" in result and "绝不能" not in result
    assert audit._service_details(None) == ""
    for invalid in (items[1:], [*items, items[1]], []):
        with pytest.raises(ValueError):
            audit._service_details(invalid)
    for patch in ({"amount": 0}, {"positive": 3}, {"matched": False}, {"role_verified": False}, {"site_check": 1},
                  {"original": 3}, {"returned": True}, {"checked": 0}, {"exact_number": False}, {"stable": False},
                  {"role": True}, {"account": "rh"}, {"date": "2026-12-24"}, {"date_to": "2027-01-01"}):
        with pytest.raises(ValueError):
            audit._service_details([*items[:3], {**items[3], **patch}])


def test_per_command_account_check_keeps_failed_cutoff_after_later_success():
    first = {"name": "detail", "platform": "yunda", "account": "yunda_default", "date": "2026-12-30",
             "time": "2026-12-31T08:00:00+08:00", "file_created": False, "command": True}
    mismatch = dict(first, status="failed", earlier=21, complete_size=27, internal="不应显示")
    recent = dict(first, status="verified", total=29, pages=2, groups=1, verified=True, verified_rows=29,
                  gross_differs=False, summary_only_zero=0, time="2026-12-31T08:15:00+08:00")
    html = audit._command_bills([mismatch, recent])
    assert "前 21 笔" in html and "完整流水为 27 笔" in html and "不应显示" not in html
    assert html.index("分类和净额一致") < html.index("核对未通过")
    assert "前 21 笔" not in audit._bill_checks([mismatch, recent])
    assert "1 个分类有实际收支" in audit._bill_checks([{**recent, "offset_groups": 1}])
    for value in (True, -1, 2):
        with pytest.raises(ValueError):
            audit._bill_checks([{**recent, "offset_groups": value}])
    assert "收支同时留空" in audit._command_bills([{**first, "status": "failed", "reason": "blank_sides"}])
    for change in ({"command": 1}, {"file_created": True}, {"name": "detail-branch-1"}, {"total": 22},
                   {"date": "2027-01-01"}, {"earlier": 27}, {"verified": True}):
        with pytest.raises(ValueError):
            audit._command_bills([{**mismatch, **change}])


def test_empty_list_has_no_sample_instead_of_an_invalid_number(monkeypatch):
    data = sample(monkeypatch)
    data["reads"][0].update(status="no_data", rows=0, total=0, more=False)
    data["exact"][0].update(samples=0, match=False)
    assert audit.assemble(data)[1][0][-1] == "缺少样本"


def test_branch_number_is_not_an_account_identifier_across_runs(monkeypatch):
    monkeypatch.setattr(audit, "ACCOUNTS_BY_ID", {"example": ("yunda", "一级网点")})
    scope = {"platform": "yunda", "account": "example", "date": "2026-12-30", "name": "detail-branch-1"}
    first = {**scope, "time": "2026-12-31T09:00:07+08:00", "status": "failed"}
    second = {**scope, "time": "2026-12-31T10:10:10+08:00", "batch_at": "2026-12-31T10:09:00+08:00",
              "status": "read", "total": 3}
    pages = audit._finance([first, second])
    assert len(pages) == 2 and pages[0][5] == 3 and pages[1][5] == ""
    assert "10:09:00 批次" in pages[0][1] and "当次分部" in pages[1][1]
    full = {**second, "verified": True, "status": "verified", "verified_rows": 3, "pages": 1, "groups": 1,
            "summary_only_zero": 0, "gross_differs": False}
    html = audit._bill_checks([first, full])
    assert html.count("当次分部 1") == 2 and ">核对失败<" in html and "分类和净额一致" in html
    assert html.index("分类和净额一致") < html.index(">核对失败<")
    for change in ({"batch_at": "2026-12-31T11:00:00+08:00"}, {"prior_total": 20, "prior_unique": 19,
                                                               "prior_at": first["time"]}):
        with pytest.raises(ValueError):
            audit._bill_checks([{**full, **change}])


def test_bill_difference_stays_with_its_failed_check(monkeypatch):
    monkeypatch.setattr(audit, "ACCOUNTS_BY_ID", {"example": ("yunda", "一级网点"), "other": ("best", "站")})
    scope = dict(platform="yunda", account="example", name="detail", date="2026-12-30")
    failed = dict(scope, time="2026-12-31T02:10:22+08:00", status="failed", earlier=7, complete_size=12)
    changed = dict(scope, time="2026-12-31T02:09:22+08:00", status="failed", reason="summary_changed")
    html = audit._bill_checks([failed, changed])
    assert ">核对失败<" in html and "前 7 笔一致，完整流水为 12 笔" in html and "未截取流水或生成文件" in html
    assert "汇总已变化" not in html and "2 次，最近" in html
    assert "原站汇总已变化" in audit._bill_checks([changed])
    passed = dict(scope, time="2026-12-31T03:00:00+08:00", status="verified", total=12, verified_rows=12,
                  pages=1, verified=True, summary_only_zero=0, groups=1, gross_differs=False)
    html = audit._bill_checks([failed, passed])
    assert "分类和净额一致" in html and "前 7 笔" not in html and "1 次，最近" in html
    for change in ({"earlier": True}, {"earlier": 0}, {"earlier": 12}, {"complete_size": None},
                   {"verified": True}, {"reason": "summary_changed"}, {"platform": "best", "account": "other"}):
        with pytest.raises(ValueError):
            audit._bill_checks([{**failed, **change}, passed])
    for invalid in ({**changed, "reason": "原站内容"}, {**passed, "earlier": 1, "complete_size": 12}):
        with pytest.raises(ValueError):
            audit._bill_checks([invalid])


def test_historical_timing_check_is_not_partial_success(monkeypatch):
    monkeypatch.setattr(audit, "ACCOUNTS_BY_ID", {"example": ("yunda", "一级网点")})
    row = dict(platform="yunda", account="example", name="detail", date="2026-12-30",
               summary_stable=True, first_stable=True, daily_valid=True, daily_identity=True,
               dates=True, daily_same_summary=True, rows=12, groups=3, matched=10, mismatch=1,
               time="2026-12-31T02:10:22+08:00")
    info = audit._bill_timing([row])
    assert "韵达账单差异记录" in info and "较早吻合笔数" in info
    assert "未生成文件" in info and "分类和净额一致" not in info
    assert "当次分部 2" in audit._bill_timing([{**row, "name": "detail-branch-2"}])
    for change in ({"rows": False}, {"matched": 0}, {"matched": 12}, {"mismatch": 0}, {"mismatch": 4},
                   {"first_stable": False}, {"summary_stable": False}, {"daily_same_summary": False},
                   {"daily_identity": 1}, {"name": "任意名称"}, {"platform": "best"}):
        with pytest.raises(ValueError):
            audit._bill_timing([{**row, **change}])
