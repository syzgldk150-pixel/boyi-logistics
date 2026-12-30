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
    assert accounts[0][2:] == [3, 1, 1, 1, 0, 0, 2]
    assert len(notes) == 2 and notes[0][2] != notes[1][2]
    assert checked[0][10:] == ["已核对", "整表核对", "精确命中"]
    folder = tmp_path / "acceptance"
    audit.write_report(evidence, folder)
    assert "明细首页" in (folder / "index.html").read_text(encoding="utf-8")
    with (folder / "checks.csv").open(encoding="utf-8-sig") as f:
        assert len(list(csv.reader(f))) == 4
    with pytest.raises(FileExistsError):
        audit.write_report(evidence, folder)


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


def test_fixed_dashboard_period_must_be_verified(monkeypatch):
    row = {**sample(monkeypatch)["reads"][0], "name": "签收订单分析", "date": ""}
    spec = SimpleNamespace(name=row["name"], basis="", waybill=False, required_number=False)
    with pytest.raises(ValueError):
        audit._result(spec, row, None, None)
    row.update(original_start="2026-12-30", original_end="2026-12-30")
    assert audit._result(spec, row, None, None)[1] == "原站 2026-12-30 至 2026-12-30"
