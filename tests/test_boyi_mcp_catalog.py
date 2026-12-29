"""In-memory menu fixtures exercise inventory metadata only, never live accounts or controls."""
import json
from pathlib import Path

import pytest

from agent.boyi_mcp import ToolProblem, after_sales, delivery, fulfillment, printing, queries, receipt_review, transport
from scripts import boyi_mcp_catalog as catalog
from scripts import boyi_mcp_forms, boyi_mcp_local, tms_page_inventory

RH = {"platform": "ronghui", "scope": "scope2"}
YD = {"platform": "yunda", "scope": "scope1"}
BEST = {"platform": "best", "scope": "scope1"}
KNOWN = {entry["name"] for mod in (after_sales, delivery, fulfillment, printing, queries, receipt_review,
                                                      transport, boyi_mcp_forms)
         for entry in mod.TOOLS}


def write(path, pages):
    path.write_text(json.dumps({"captured_at": "2026-12-24T20:00:00+08:00", "pages": pages}, ensure_ascii=False),
                    encoding="utf-8")
    return path


def row(path, *actions, context=RH, **extra):
    return {**context, "path": path.split("/"), "actions": list(actions), "complete": False, **extra}


def call(menu, name=catalog.LIST, context=RH, **kwargs):
    return catalog.execute(name, {**context, **kwargs}, menu_path=menu)


def inspect(menu, context=RH):
    entry = call(menu, context=context)["rows"][0]
    return call(menu, catalog.INSPECT, context=context, entry_id=entry["entry_id"], page_size=20)


def test_inventory_covers_reviewed_menu_bindings_and_all_lookup_purposes(tmp_path):
    # These are already reviewed paths, not a guess based on the last menu label.
    form_paths = catalog._DRAFT | set(catalog._LOOKUP)
    paths = form_paths | set(catalog._READ) | {(p, path) for p, _, path, _ in catalog._WRITES}
    evidence = write(tmp_path / "pages.json", [
        row(path, context={"platform": platform, "scope": "scope1"}) for platform, path in sorted(paths)
    ])
    report = tms_page_inventory.build_inventory([evidence])
    for entry in report["observed"]:
        match = entry["match"]
        assert match == "同路径有代码线索" or match.startswith("候选关联 · "), entry
    mapped = {(r["platform"], tuple(r["path"].split("/"))) for r in report["mappings"]
              if r["source"] == "agent/scripts/boyi_mcp_forms.py"}
    for platform, path in form_paths:
        key = platform, tuple(path.split("/"))
        assert tms_page_inventory.ALIASES.get(key, key) in mapped
    purposes = {(p, purpose) for (p, _), value in catalog._LOOKUP.items() for purpose in value.split(" / ")}
    assert purposes == {(p, purpose) for p, pages in boyi_mcp_forms._PAGES.items() for purpose in pages}


def test_disjoint_scope_stage_and_page_totals(tmp_path, monkeypatch):
    sample = [row("运单管理/运单录入", "解析地址", "保存"), row("运单管理/主面单打印", "查询", "打印面单"),
              row("签收管理/签收录入", "上传", "删除"), row("投诉管理/投诉方登记", "查询", "新增"),
              row("基础资料/说明"), row("运单管理/主面单打印", "打印面单", context={**RH, "scope": "scope1"}),
              row("客服系统/快件跟踪", "查询", context=YD, entry="e1"),
              row("客服系统/快件跟踪", "查询", context=YD, entry="e2")]
    menu = write(tmp_path / "pages.json", sample)
    monkeypatch.setattr(boyi_mcp_local, "_MENU", menu)
    first = boyi_mcp_local.execute(catalog.LIST, {**RH, "page_size": 2})
    assert first["scope_entries"] == first["total"] == 5
    assert first["stage"] == 1 and first["scope_entries_by_stage"] == {str(n): 1 for n in range(2, 7)}
    assert first["control_count"] == 8 == sum(first["grade_counts"].values())
    assert first["entries_without_controls"] == 1 and first["controls_complete_entries"] == 0
    assert first["has_more"] and not first["executed"]
    assert "2026-12-24" in first["as_of"]
    ids = [item["entry_id"] for page in range(1, 4) for item in call(menu, page_size=2, page=page)["rows"]]
    assert len(ids) == len(set(ids)) == 5 and not call(menu, page=3, page_size=2)["has_more"]
    assert set(ids) == {call(menu, stage=n)["rows"][0]["entry_id"] for n in range(2, 7)}
    assert call(menu, stage=6)["rows"][0]["gap"] == "未采到控件"
    other = call(menu, context={**RH, "scope": "scope1"})["rows"][0]
    assert other["entry_id"] not in ids and "controlled_write" not in other["grade_counts"]
    yunda = call(menu, context=YD)["rows"]
    assert len({r["entry_id"] for r in yunda}) == 2
    assert all(r["grade_counts"] == {"unverified": 1} for r in yunda)
    # Neither a changed menu order, nor a new control, nor a different partial capture changes page identity.
    sample[0]["actions"].append("刷新")
    write(menu, list(reversed(sample)))
    assert [r["entry_id"] for r in call(menu)["rows"]] == ids
    for item in yunda:
        params = {**YD, "entry_id": item["entry_id"]}
        assert catalog.resolve_entry(params, menu_path=menu)["entry"] == item["entry"]
        with pytest.raises(ToolProblem):
            catalog.resolve_entry({**RH, "entry_id": item["entry_id"]}, menu_path=menu)
        with pytest.raises(ToolProblem):
            catalog.resolve_entry({**params, "account_id": "other"}, menu_path=menu)


@pytest.mark.parametrize("context,path,label,tool,grade", [
    (RH, "签收管理/签收录入", "上传", "process_delivery_proof", "controlled_write"),
    (RH, "运单管理/主面单打印", "打印面单", "print_waybill_once", "controlled_write"),
    (RH, "运单管理/电子标签打印", "打印面单", None, "unverified"),
    (RH, "运单管理/中心主面单打印", "打印面单", None, "unverified"),
    (RH, "回单管理/寄方回单跟踪", "查询", "query_receipts", "bounded_read"),
    (RH, "问题件管理/收到问题件查询", "查询", "query_service_problems", "bounded_read"),
    (YD, "客服系统/仲裁管理/仲裁查询", "查询", "query_service_cases", "bounded_read"),
    (YD, "运单管理/运单管理/面单补打", "打印主单", None, "unverified"),
    (BEST, "基础服务/日常跟踪/快件跟踪查询", "查询", "query_tracking", "bounded_read"),
    (BEST, "基础服务/其他/回单管理", "查询", "prepare_waybill_lookup", "preparation"),
    (BEST, "考核与异常/其他/本公司问题件处理", "查询", "prepare_waybill_lookup", "preparation"),
    (BEST, "基础服务/扫描/扫描综合查询", "刷新", None, "unverified"),
    (BEST, "基础服务/录单/运单录入", "上传并打印", None, "human_required"),
    (RH, "运单管理/运单录入", "重置", None, "human_required"),
    (YD, "运单管理/运单管理/运单录入", "保存", None, "human_required"),
    (YD, "运单管理/调拨件管理/调拨件确认", "确认开单", None, "human_required"),
    (YD, "财务管理/账户钱包/交易明细及汇总查询", "查询", None, "human_required"),
    (RH, "预付款管理/结算明细查询", "查询", None, "human_required"),
    (BEST, "设置/用户管理/用户审核", "查询", None, "human_required"),
    (RH, "投诉管理/被投诉方查询", "承诺赔偿", None, "human_required"),
    (BEST, "基础服务/其他/回单管理", "开启安全查看", None, "human_required"),
])
def test_grades_exact_paths_and_platform_limits(tmp_path, context, path, label, tool, grade):
    menu = write(tmp_path / "pages.json", [row(path, label, context=context)])
    page = inspect(menu, context)
    item = page["rows"][0]
    assert item["grade"] == grade and item["human_required"] == (grade == "human_required")
    assert item["review"] and item["label"] == label
    assert (item["tool"]["tool"] if item["tool"] else None) == tool
    assert all(link["tool"] in KNOWN and link["limit"] for link in page["related_tools"])
    assert not item["tool"] or item["tool"]["tool"] in KNOWN
    if "扫描综合查询" in path:
        assert "scan" in page["related_tools"][0]["limit"]
    if "本公司问题件处理" in path:
        assert "problem_received" in item["tool"]["limit"] and "problem_reported" in item["tool"]["limit"]


def test_control_identity_pagination_and_duplicates(tmp_path):
    menu = write(tmp_path / "pages.json", [row("运单管理/主面单打印", "查询", "打印面单", "打印面单", "撤销")])
    entry_id = call(menu)["rows"][0]["entry_id"]
    rows = [call(menu, catalog.INSPECT, entry_id=entry_id, page=i, page_size=1)["rows"][0] for i in range(1, 5)]
    assert len({item["action_id"] for item in rows}) == 4
    assert rows[1]["tool"] is None and rows[2]["tool"] is None
    for item in rows:
        match = call(menu, catalog.INSPECT, entry_id=entry_id, action_id=item["action_id"])
        assert match["rows"] == [item] and match["total"] == 1 and not match["has_more"]
    with pytest.raises(ToolProblem):
        call(menu, catalog.INSPECT, entry_id=entry_id, action_id="a" * 64)


@pytest.mark.parametrize("inputs", [{"stage": True}, {"page": 1.0}, {"stage": 7}, {"page_size": 21},
                                     {"scope": "other"}, {"platform": "all"}, {"menu_path": "private.json"},
                                     {"path": ["运单管理"]}, {"account_id": "other"}])
def test_no_unscoped_read_or_custom_payload(tmp_path, inputs):
    menu = write(tmp_path / "pages.json", [row("说明")])
    with pytest.raises(ToolProblem):
        catalog.execute(catalog.LIST, {**RH, **inputs}, menu_path=menu)


def test_missing_ambiguous_and_personal_data_fail_closed(tmp_path):
    menu = tmp_path / "pages.json"
    for sample in ([row("说明"), row("说明")], [row("说明", entry="e1"), row("说明")],
                   [row("说明", "收件人：某客户")], [row("说明", "13800000000")], [row("说明", "https://example.invalid")]):
        write(menu, sample)
        with pytest.raises(ToolProblem) as failure:
            call(menu)
        assert "某客户" not in str(failure.value) and "13800000000" not in str(failure.value)
    write(menu, [row("说明", context=YD)])
    with pytest.raises(ToolProblem, match="没有该平台"):
        call(menu)
    missing = Path(tmp_path, "absent.json")
    with pytest.raises(ToolProblem):
        call(missing)
    missing.symlink_to(menu)
    with pytest.raises(ToolProblem):
        call(missing, context=YD)
