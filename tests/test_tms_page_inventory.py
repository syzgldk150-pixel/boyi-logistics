"""Read-only page inventory, historical evidence and anonymized live menu matching."""
from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path

import pytest

from scripts import tms_page_inventory as inventory


def _page(**overrides):
    return dict({"platform": "best", "scope": "scope1", "path": ["V5", "运单录入"],
                 "actions": ["查询", "查询", "查看详情"]}, **overrides)


def _evidence(root, *pages, stamp="2026-12-24T10:00:00+08:00", filename="pages.json"):
    path = root / filename
    path.write_text(json.dumps({"captured_at": stamp, "pages": pages}, ensure_ascii=False), encoding="utf-8")
    return path


def test_source_baseline_and_published_inventory_stay_in_sync():
    data = inventory.build_inventory()
    assert not data["observed"] and not data["gaps"] and not data["summary"]
    reference = data["reference_review"]
    assert set(reference["counts"]) == set(inventory.PLATFORMS)
    for counts in reference["counts"].values():
        assert sum(counts["entries"]) == sum(counts[k] for k in (
            "direct", "candidates", "historical", "ambiguous", "unmatched"))
        assert counts["labeled"] <= sum(counts["entries"])
        assert counts["disabled"] <= counts["labels"]
    samples = {(p, path) for p, path, labels, _ in reference["samples"] if labels}
    assert len(samples) == len(reference["samples"])
    assert ("best", "基础服务/日常跟踪/开单列表") in samples
    assert ("yunda", "运单管理/惠填仓管理/寄件填仓管理") in samples
    assert set(data["platforms_without_evidence"]) == {"ronghui", "yunda", "best"}
    mappings = data["mappings"]
    sources = {(r["platform"], r["path"], r["source"]) for r in mappings}
    assert len(sources) == len(mappings)
    paths = {(platform, tuple(path.split("/"))) for platform, path, _ in sources}
    assert set(inventory.ALIASES.values()) <= paths
    assert {(r["platform"], tuple(r["path"].split("/"))) for r in data["registered"]} <= paths
    assert len(data["historical"]) == 71
    assert all(row["captured_at"] == "2026-03-25" for row in data["historical"])
    paths = {row["path"] for row in data["historical"]}
    assert "运单管理/延迟扣款管理" not in paths
    assert "运单管理/延迟扣款管理/延迟扣款确认" in paths
    assert Counter((r["platform"], r["table"]) for r in data["registered"]) == {
        ("ronghui", "PROCESS"): 17, ("ronghui", "LOOKUP"): 17,
        ("yunda", "PROCESS"): 20, ("yunda", "LOOKUP"): 11,
    }
    assert any(r["operation"] == "mark_seen" and r["table"] == "PROCESS" for r in data["registered"])
    published = inventory.ROOT / "docs/tms_page_inventory.md"
    assert published.read_text(encoding="utf-8") == inventory.markdown(data)
    for relative in re.findall(r"\]\(([^)]+)\)", published.read_text(encoding="utf-8")):
        assert (published.parent / relative).is_file()
    assert "资金变动" in inventory.markdown(data) and "最终开单均由人工" in inventory.markdown(data)


def test_review_covers_the_original_gap_counts_and_keeps_current_matches_separate():
    report = inventory.build_inventory()
    assert report["implementation_summary"] == {}
    reference = report["reference_review"]
    expected = {
        "ronghui": (103, 52, 0, 103, 0),
        "yunda": (121, 121, 3, 118, 0),
        "best": (113, 113, 0, 113, 0),
    }
    for platform, values in expected.items():
        totals = reference["implementation_summary"][platform]
        assert tuple(totals[k] for k in ("entries", "paths", *inventory.REVIEW_STATES)) == values
        assert totals["entries"] == sum(totals[s] for s in inventory.REVIEW_STATES)
        assert reference["counts"][platform]["unmatched"] == totals["entries"] - totals[inventory.IMPLEMENTED]
    assert sum(g["entries"] for g in reference["groups"]) == 337
    assert sum(g["paths"] for g in reference["groups"]) == 286
    assert "| 合计 | 337 | 286 | 3 | 334 | 0 |" in inventory.markdown(report)


def test_origin_review_resolves_the_previous_22_entries_without_counting_related_pages():
    report = inventory.build_inventory()
    groups = [g for g in report["reference_review"]["groups"] if "origin" in g]
    # Distinguish the two transaction reports and the two dispatch screens even though each pair
    # shares a comparison source. Repeated paths in different accounts still count separately.
    expected = {
        "ronghui": {"客户资料": (2, "FIND_TAB_CUSTOMER_ALL"), "网点管理": (4, "FIND_MAG_SITE_PAGE"),
                    "工单查询": (4, "FIND_TAB_WORK_ORDER_REGISTER")},
        "yunda": {"网点查询": (1, "getSpecialRange"), "仲裁留言查询": (1, "arbitration/list"),
                  "单号交易明细及汇总": (1, "langbenli_mx_all"), "一级交易明细(运单号)": (1, "trade_bill_es"),
                  "账户余额": (1, "account_bal_rebuild"), "批量开单查询": (1, "下载模板"),
                  "派件运单管理": (1, "delivery"), "首页": (1, "systemlink/systemhome")},
        "best": {"综合查询": (1, "traceOrder/queryAll"), "派件任务单": (1, "dispatchCarQuery"),
                 "派件列表": (1, "dispatchList"), "网络表查询": (1, "netListQuery")},
    }
    assert len(groups) == 15
    assert sum(g["entries"] for g in groups) == 22
    for g in groups:
        n, marker = expected[g["platform"]].pop(g["topic"])
        assert g["entries"] == n and g["paths"] == 1 and marker in g["origin"]
        mapped = {"首页", "一级交易明细(运单号)"}
        status = inventory.IMPLEMENTED if g["topic"] in mapped else inventory.NOT_IMPLEMENTED
        assert g["status"] == status
    text = inventory.markdown(report)
    assert "上轮待核实的 22 个入口对应 15 条路径" in text
    for g in groups:
        assert text.count(g["origin"]) == text.count(g["finding"]) == 1


def test_home_initialization_is_scoped_to_yunda_and_never_supplies_controls(tmp_path):
    evidence = _evidence(
        tmp_path,
        _page(platform="yunda", path=["首页"], actions=[]),
        _page(platform="yunda", path=["首页"], scope="scope2", entry="e1"),
        _page(platform="yunda", path=["其他", "首页"]),
        _page(platform="best", path=["首页"]),
        _page(platform="yunda", path=["运单管理", "运单管理", "批量开单查询"], actions=["查询"]),
    )
    report = inventory.build_inventory([evidence])
    linked = [row for row in report["observed"] if row["implementation"]]
    assert len(linked) == 2
    home = next(r for r in linked if r["path"] == ["首页"])
    assert home["platform"] == "yunda" and home["match"] == "同路径有代码线索"
    assert home["implementation"]["source"] == inventory.SESSION and "工单" in home["implementation"]["finding"]
    assert home["implementation"]["status"] == inventory.IMPLEMENTED
    assert not home["actions"] and not home["reviews"] and not home["complete"] and not home["control_hints"]
    batch = next(r for r in linked if r["path"][-1] == "批量开单查询")
    assert "下载模板" in batch["implementation"]["origin"]
    assert batch["actions"] == ["查询"] and not batch["control_hints"] and not batch["complete"]
    assert report["summary"]["yunda"]["direct"] == 1 and report["summary"]["yunda"]["unmatched"] == 2
    assert report["implementation_summary"]["yunda"]["entries"] == 2
    text = inventory.markdown(report)
    assert "上轮待核实的 22 个入口" not in text and "原站与代码逐项对照" not in text
    assert "已实现但遗漏（1 个入口）" in text and "尚未实现（1 个入口）" in text


def test_review_links_only_the_exact_path_without_merging_accounts_or_implying_actions(tmp_path):
    work = ["客服管理", "工单管理", "工单查询"]
    evidence = _evidence(
        tmp_path,
        _page(platform="yunda", path=["消息管理", "待办事项"], actions=[]),
        _page(platform="ronghui", path=work, actions=["查询"]),
        _page(platform="ronghui", path=work, actions=[], scope="scope2"),
        _page(platform="ronghui", path=["扫描管理", "交接班次管理"], actions=["查询"]),
        _page(platform="best", path=["基础服务", "日常跟踪", "综合查询"], actions=["打印寄件清单"]),
        _page(platform="best", path=["消息管理", "待办事项"]),
        _page(platform="yunda", path=["另一分组", "待办事项"]),
        _page(platform="yunda", path=["消息管理/待办事项"]),
        _page(platform="yunda", path=["消息管理", "待办事项"], scope="scope2", entry="e1"),
    )
    report = inventory.build_inventory([evidence])
    rows = report["observed"]
    bound = [r for r in rows if r["implementation"]]
    assert len(bound) == 5
    todo = next(r for r in bound if r["platform"] == "yunda")
    assert todo["match"] == "同路径有代码线索"
    assert todo["implementation"]["status"] == inventory.IMPLEMENTED
    assert not todo["actions"] and not todo["complete"] and not todo["control_hints"]
    assert "未读取待办列表" in todo["implementation"]["finding"]
    assert todo["implementation"]["source"] == inventory.SESSION
    assert len([r for r in report["mappings"] if r["platform"] == "yunda" and r["path"] == "消息管理/待办事项"]) == 1
    duplicate = [r for r in bound if r["path"] == work]
    assert [r["actions"] for r in duplicate] == [["查询"], []]
    assert len({r["path_id"] for r in duplicate}) == 1
    assert all(r["implementation"]["status"] == inventory.NOT_IMPLEMENTED for r in duplicate)
    assert all("FIND_TAB_WORK_ORDER_REGISTER" in r["implementation"]["origin"] for r in duplicate)
    assert next(r for r in bound if r["platform"] == "best")["implementation"]["status"] == inventory.NOT_IMPLEMENTED
    totals = report["implementation_summary"]["ronghui"]
    assert (totals["entries"], totals["paths"]) == (3, 2)
    assert totals[inventory.NOT_IMPLEMENTED] == 3 and totals[inventory.PENDING] == 0
    assert report["implementation_summary"]["yunda"]["entries"] == 1
    text = inventory.markdown(report)
    assert "#### 待核实" not in text and "尚未实现（4 个入口）" in text
    assert text.count("**原站复查**") == 3 and "traceOrder/queryAll" in text
    assert "尚未复核的未映射菜单" in text and "上轮未映射的入口共 337" not in text


@pytest.mark.parametrize("invalid", [
    "duplicate", "no_mapping", "stale", "bad_source", "status", "count", "raw_path",
    "raw_origin", "empty_origin", "shared_origin",
])
def test_review_rejects_invalid_or_stale_classifications(tmp_path, monkeypatch, invalid):
    data = json.loads(inventory.MENU_REVIEW.read_text(encoding="utf-8"))
    known = next(g for g in data["yunda"] if g["status"] == inventory.IMPLEMENTED)
    absent = next(g for g in data["ronghui"] if g["status"] == inventory.NOT_IMPLEMENTED)
    if invalid == "duplicate":
        data["ronghui"].append(absent)
    elif invalid == "no_mapping":
        absent["status"] = inventory.IMPLEMENTED
    elif invalid == "stale":
        known["status"] = inventory.PENDING
    elif invalid == "bad_source":
        known["source"] = "../missing.py"
    elif invalid == "status":
        absent["status"] = "猜测"
    elif invalid == "count":
        absent["paths"][next(iter(absent["paths"]))] = True
    elif invalid == "raw_path":
        absent["paths"] = {"示例页": 1}
    elif invalid == "raw_origin":
        absent["origin"] = "https://example.invalid/details"
    elif invalid == "empty_origin":
        absent["origin"] = ""
    elif invalid == "shared_origin":
        absent["origin"] = "只核对了一个页面"
        absent["paths"]["a" * 64] = 1
    file = tmp_path / "review.json"
    file.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setattr(inventory, "MENU_REVIEW", file)
    with pytest.raises(ValueError):
        inventory.build_inventory()


def test_optional_coverage_check_matches_paths_and_counts_not_only_the_total(tmp_path, monkeypatch):
    pages = [
        _page(platform="ronghui", path=["扫描管理", "交接班次管理"]),
        _page(platform="yunda", path=["消息管理", "待办事项"]),
        _page(platform="best", path=["基础服务", "日常跟踪", "综合查询"]),
    ]
    data = json.loads(inventory.MENU_REVIEW.read_text(encoding="utf-8"))
    for page in pages:
        platform = page["platform"]
        key = inventory._path_id(platform, tuple(page["path"]))
        review = next(g for g in data[platform] if key in g["paths"])
        data[platform] = [{**review, "paths": {key: 1}}]
    source = tmp_path / "review.json"
    source.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setattr(inventory, "MENU_REVIEW", source)
    valid = _evidence(tmp_path, *pages)
    report = inventory.build_inventory([valid], verify_review=True)
    assert report["implementation_summary"] == report["reference_review"]["implementation_summary"]
    controls = _rh_file(tmp_path, [_rh_check(pages[0])])
    observed = inventory.build_inventory([valid], ronghui_controls=controls)["ronghui_controls"]
    monkeypatch.setattr(inventory, "RH_REVIEW", observed)
    verified = inventory.build_inventory([valid], verify_review=True, ronghui_controls=controls)
    assert verified["ronghui_controls"] == observed
    renamed = _rh_file(tmp_path, [_rh_check(pages[0], ["导出"])])
    current = inventory.build_inventory([valid], ronghui_controls=renamed)
    assert current["ronghui_controls"]["accounts"] == observed["accounts"]
    assert current["ronghui_controls"]["fingerprint"] != observed["fingerprint"]
    assert "操作场（scope1）" not in inventory.markdown(current)
    with pytest.raises(ValueError, match="按钮记录"):
        inventory.build_inventory([valid], verify_review=True, ronghui_controls=renamed)
    duplicate = {**pages[0], "scope": "scope2"}
    for batch in (pages[:-1], [*pages[:-1], duplicate], [*pages, duplicate],
                  [*pages, _page(path=["其他", "新增入口"])]):
        partial = _evidence(tmp_path, *batch)
        assert inventory.build_inventory([partial])["observed"]
        with pytest.raises(ValueError, match="复核表与实采路径"):
            inventory.build_inventory([partial], verify_review=True)


def test_best_v5_shipping_list_has_one_read_only_mapping(tmp_path):
    evidence = _evidence(tmp_path, _page(path=["V5", "开单列表"], actions=["查询"]))
    report = inventory.build_inventory([evidence])
    rows = [r for r in report["mappings"] if r["platform"] == "best" and r["path"] == "V5/开单列表"]
    assert len(rows) == 1
    row = rows[0]
    assert row["source"] == "agent/agent/tms_runtime/scripts/best_send_waybills.py"
    assert "只读" in row["boundary"]
    assert report["observed"][0]["match"] == "同路径有代码线索"


def test_inventory_distinguishes_readback_from_submission_and_menu_hints(tmp_path):
    evidence = _evidence(
        tmp_path,
        _page(path=["V5", "开单列表"], actions=["查询"]),
        _page(path=["基础服务", "派签", "签收查询"], actions=["查询"]),
        _page(path=["其他", "签收查询"], actions=["查询"]),
        _page(platform="ronghui", path=["扫描管理", "交接任务管理"], actions=["查询"]),
        _page(platform="yunda", path=["运单管理", "回单管理", "派件回单管理"], actions=["查询"]),
    )
    report = inventory.build_inventory([evidence])
    matches = {"/".join(r["path"]): r["match"] for r in report["observed"]}
    assert matches["扫描管理/交接任务管理"] == "同路径有代码线索"
    assert matches["基础服务/派签/签收查询"] == "候选关联 · V5/签收查询"
    assert matches["其他/签收查询"] == "未映射路径"
    assert not inventory.phase_rows(report["observed"], "best", "scope1", "开单")
    text = "\n".join(inventory.priority_rows(report["observed"]))
    assert "review_best_delivery" in text and "不登记签收" in text
    assert "派件回单管理仅能在已打开的原页定位单号" in text


def test_live_aliases_and_button_hints_are_scoped_and_do_not_merge_duplicate_entries(tmp_path):
    shipping = ["基础服务", "日常跟踪", "开单列表"]
    special = ["运单管理", "惠填仓管理", "寄件填仓管理"]
    labels = ["查询", "打印主单", "打印子单", "打印三联单", "打印回单标签", "打印回箱标签"]
    evidence = _evidence(
        tmp_path,
        _page(path=shipping, actions=["查询", "发件", "留仓"]),
        _page(path=["其他", "开单列表"], actions=["查询"]),
        _page(platform="yunda", path=special, actions=labels),
        _page(platform="yunda", path=["其他", "寄件填仓管理"], actions=labels),
        _page(platform="yunda", path=["客服系统", "快件跟踪"], entry="e1", actions=["查询"]),
        _page(platform="yunda", path=["客服系统", "快件跟踪"], entry="e2", actions=[]),
        _page(platform="yunda", path=["运单管理", "运单管理", "批量开单查询"], actions=["查询"]),
        _page(platform="ronghui", path=["客服管理", "快件跟踪新"], actions=["查询"]),
    )
    data = inventory.build_inventory([evidence])
    observed = data["observed"]
    by_path = {tuple(row["path"]): row for row in observed if not row["entry"]}
    assert by_path[tuple(shipping)]["match"] == "候选关联 · V5/开单列表"
    assert by_path[tuple(special)]["match"] == "候选关联 · 网点运营系统/寄件填仓"
    assert by_path[("客服管理", "快件跟踪新")]["match"] == "候选关联 · 客服管理/快件跟踪"
    assert set(by_path[tuple(special)]["control_hints"]) == set(labels[1:-1])
    assert set(inventory.YUNDA_PRINT_HINTS.values()) <= {
        row["path"] for row in data["mappings"] if row["platform"] == "yunda"
    }
    assert not by_path[("其他", "寄件填仓管理")]["control_hints"]
    duplicates = [row for row in observed if row["entry"]]
    assert [row["actions"] for row in duplicates] == [["查询"], []]
    assert all(row["match"] == "同名入口待核" for row in duplicates)
    assert sum(row["ambiguous"] for row in data["gaps"]) == 2
    for platform, path in (("best", shipping), ("yunda", special)):
        assert [r["path"] for r in inventory.phase_rows(observed, platform, "scope1", "寄件清单")] == [path]
        assert not inventory.phase_rows(observed, platform, "scope1", "开单")
    text = inventory.markdown(data)
    assert "按钮候选 · 打印子单 → 网点运营系统/子单打印" in text
    gaps = "\n".join(inventory._unmapped_rows(observed))
    assert "| 百世 scope1 | 其他 | 1 | **开单列表** |" in gaps
    assert "| 韵达 scope1 | 其他 | 1 | **寄件填仓管理** |" in gaps
    assert "快件跟踪" not in gaps and "日常跟踪" not in gaps


def _notes(root, *notes, stamp="2026-12-24T10:00:00+08:00"):
    file = root / "control_notes.json"
    file.write_text(json.dumps({"captured_at": stamp, "notes": notes}, ensure_ascii=False), encoding="utf-8")
    return file


def test_template_labels_are_isolated_from_menu_actions_and_review_hints(tmp_path):
    page = _page(platform="yunda", path=["运单管理", "运单管理", "面单补打"], actions=["查询", "打印主单"])
    menu = _evidence(tmp_path, page, _page(platform="ronghui", path=["其他", "模板页"], actions=[]))
    notes = _notes(tmp_path, dict(platform="yunda", scope="scope1", path=page["path"],
                                  disabled=["打印主单"], template_actions=["打印主单", "打印子单"]),
                   dict(platform="ronghui", scope="scope1", path=["其他", "模板页"],
                        disabled=[], template_actions=["上传并打印"]))
    result = inventory.build_inventory([menu], control_notes=notes)
    rh, yd = result["observed"]
    assert yd["disabled"] == ["打印主单"] and list(yd["control_hints"]) == ["打印主单"]
    assert not rh["actions"] and not rh["reviews"] and not rh["complete"]
    assert not inventory.phase_rows(result["observed"], "ronghui", "scope1", "打印")
    assert sum(r["labels"] for r in result["gaps"]) == 2
    assert sum(r["template_labels"] for r in result["gaps"]) == 3
    assert result["summary"]["yunda"]["disabled"] == 1
    assert result["summary"]["ronghui"]["labeled"] == 0
    assert result["summary"]["ronghui"]["templates"] == 1
    assert "best" not in result["summary"]
    body = inventory.markdown(result)
    assert "打印主单（禁用）" in body
    assert "本批未导入百世" in body and "原站只读核对" not in body
    assert "| 融辉 scope1 | 其他 / 模板页 | 上传并打印 |" in body
    with pytest.raises(ValueError):
        inventory.load_evidence(notes)


@pytest.mark.parametrize("changes", [
    {"scope": "scope2"}, {"entry": "e2"}, {"disabled": ["未出现"]},
    {"template_actions": ["https://example.invalid"]}, {"template_actions": "保存"}, {"extra": True},
])
def test_control_notes_must_match_one_page_in_same_capture(tmp_path, changes):
    page = _page(actions=["查询"], entry="e1")
    menu = _evidence(tmp_path, page)
    note = {k: v for k, v in page.items() if k != "actions"}
    note.update(disabled=["查询"], template_actions=["查询"])
    with pytest.raises(ValueError):
        inventory.build_inventory([menu], control_notes=_notes(tmp_path, {**note, **changes}))


def test_duplicate_or_stale_notes_are_rejected(tmp_path):
    menu = _evidence(tmp_path, _page())
    note = dict(platform="best", scope="scope1", path=["V5", "运单录入"], disabled=[], template_actions=["保存"])
    with pytest.raises(ValueError):
        inventory.build_inventory([menu], control_notes=_notes(tmp_path, note, note))
    with pytest.raises(ValueError):
        inventory.build_inventory([menu], control_notes=_notes(tmp_path, note, stamp="2026-12-23T08:00:00Z"))


def test_ronghui_reference_distinguishes_role_totals_from_first_capture_and_local_details():
    report = inventory.build_inventory()
    reference = report["reference_review"]
    summary = reference["ronghui_controls"]
    assert not report["ronghui_controls"]
    assert len(summary["fingerprint"]) == 64
    assert (summary["paths"], summary["common"], summary["different_paths"]) == (127, 34, 18)
    accounts = summary["accounts"]
    assert list(accounts) == list(inventory.RH_ROLES)
    assert [c["entries"] for c in accounts.values()] == reference["counts"]["ronghui"]["entries"]
    assert [c["unique"] for c in accounts.values()] == [16, 1, 0, 3]
    totals = Counter()
    for c in accounts.values():
        totals.update(c)
        assert c["entries"] == c["checked"] + c["limited"] + c["skipped"]
        assert c["labeled"] <= c["entries"] - c["skipped"] and c["disabled"] <= c["visible"]
    assert (totals["checked"], totals["limited"], totals["skipped"]) == (328, 7, 2)
    assert (totals["labeled"], totals["visible"], totals["hidden"], totals["obscured"]) == (327, 1205, 576, 28)
    assert len({(p["left"], p["right"]) for p in summary["pairs"]}) == len(summary["pairs"]) == 6
    for pair in summary["pairs"]:
        assert pair["left_only"] + pair["shared"] == accounts[pair["left"]]["entries"]
        assert pair["right_only"] + pair["shared"] == accounts[pair["right"]]["entries"]
        assert pair["different"] <= pair["compared"] <= pair["shared"]
    sites, = (q for q in summary["pairs"] if (q["left"], q["right"]) == ("scope2", "scope3"))
    assert (sites["shared"], sites["left_only"], sites["right_only"], sites["different"]) == (107, 1, 0, 4)
    assert sites["compared"] == 104
    public = inventory.markdown(report)
    assert "融辉账号的菜单与按钮差异" in public and "完整菜单路径 | 操作场" not in public
    assert "大祥 S 站" in public and "导出-加密" in public and summary["fingerprint"] not in public
    assert "其他账号的按钮显示情况仍待核" not in public


def _rh_check(page, visible=("查询",), **overrides):
    return {
        "scope": page["scope"], "path_id": inventory._path_id("ronghui", tuple(page["path"])),
        "checked_at": "2026-12-24T11:00:00+08:00", "visible": list(visible), "disabled": [],
        "hidden": [], "obscured": [], "limits": [], **overrides,
    }


def _rh_file(tmp_path, checks, *, stamp="2026-12-24T10:00:00+08:00"):
    file = tmp_path / "controls.json"
    file.write_text(json.dumps({"menu_captured_at": stamp, "checks": checks}, ensure_ascii=False), encoding="utf-8")
    return file


def test_ronghui_comparison_keeps_visible_disabled_hidden_and_limited_evidence_distinct(tmp_path):
    shared = ["扫描管理", "交接任务管理"]
    original = _page(platform="ronghui", path=shared, actions=["首次标签"])
    pages = [original, {**original, "scope": "scope2"}, {**original, "scope": "scope3"},
             {**original, "path": ["运单管理", "运单录入"]},
             {**original, "path": ["客服管理", "其他"], "scope": "scope2"}]
    menu = _evidence(tmp_path, *pages, _page(platform="best", path=shared, actions=[]))
    controls = _rh_file(tmp_path, [
        _rh_check(pages[0], ["查询", "导出"], hidden=["新增"]),
        _rh_check(pages[1], ["导出", "查询"], disabled=["导出"]),
        _rh_check(pages[2], ["查询"], limits=["初始化读取受限"]),
        _rh_check(pages[3], [], limits=["录入可能领号"]),
        _rh_check(pages[4], ["查询"]),
    ])
    report = inventory.build_inventory([menu], ronghui_controls=controls)
    summary = report["ronghui_controls"]
    assert (summary["paths"], summary["common"], summary["different_paths"]) == (3, 1, 1)
    assert summary["accounts"]["scope1"] == dict(entries=2, unique=1, checked=1, limited=0, skipped=1,
                                                  labeled=1, visible=2, disabled=0, hidden=1, obscured=0)
    assert summary["accounts"]["scope2"]["disabled"] == 1 and summary["accounts"]["scope3"]["limited"] == 1
    assert summary["pairs"][0] == dict(left="scope1", right="scope2", shared=1, left_only=1, right_only=1,
                                       compared=1, different=1)
    assert all(p["compared"] == p["different"] == 0 for p in summary["pairs"][1:])
    assert report["summary"]["ronghui"]["labels"] == 5
    for row in report["observed"]:
        if row["platform"] == "best":
            assert "control_check" not in row
        else:
            assert row["actions"] == ["首次标签"] and not row["disabled"] and not row["complete"]
            assert not row["control_hints"] and len(row["reviews"]) == 1
    text = inventory.markdown(report)
    assert "同一菜单的按钮有差异（1 条）" in text and "仅部分账号列出的菜单（2 条）" in text
    assert "查询、导出<br>隐藏　新增 | 导出（禁用）、查询 | **初始化读取受限**<br>查询" in text
    assert "未列菜单" in text and "录入可能领号" in text
    with pytest.raises(ValueError):
        inventory.load_evidence(controls)


def test_control_comparison_does_not_count_order_or_hidden_only_differences(tmp_path):
    one = _page(platform="ronghui", path=["测试", "同名"])
    two = {**one, "scope": "scope2"}
    other = {**two, "path": ["另一分组", "同名"]}
    evidence = _evidence(tmp_path, one, two, other)
    controls = _rh_file(tmp_path, [
        _rh_check(one, ["查询", "导出"]), _rh_check(two, ["导出", "查询"], hidden=["修改"]), _rh_check(other),
    ])
    result = inventory.build_inventory([evidence], ronghui_controls=controls)
    pair, = result["ronghui_controls"]["pairs"]
    assert pair["compared"] == pair["shared"] == pair["right_only"] == 1 and not pair["different"]
    baseline = inventory.build_inventory([evidence])
    assert baseline["ronghui_controls"] == {} and all("control_check" not in r for r in baseline["observed"])
    assert "融辉账号的菜单与按钮差异" not in inventory.markdown(baseline)


@pytest.mark.parametrize("change", [
    {"scope": "scope4"}, {"path_id": "a" * 64}, {"checked_at": "2026-12-24T09:00:00+08:00"},
    {"checked_at": "2026-12-24T10:00:00"}, {"checked_at": None}, {"visible": ["查询", "查询"]},
    {"disabled": ["删除"]}, {"hidden": ["查询"]}, {"visible": []}, {"visible": "查询"},
    {"limits": ["未证实的原因"]}, {"limits": ["录入可能领号"]}, {"hidden": ["https://example.invalid/details"]},
    {"extra": "不接受额外字段"}, {"path_id": []}, {"scope": {}},
    {"obscured": ["保存"]}, {"limits": ["外部系统未加载"]}, {"limits": ["原站拒绝访问"]},
    {"content_only": True}, {"visible": [], "content_only": 1},
    {"visible": [], "content_only": True, "limits": ["页面未就绪"]},
    {"obscured": ["查询"], "limits": ["页面遮挡"]},
    {"obscured": ["保存"], "hidden": ["保存"], "limits": ["页面遮挡"]},
])
def test_controls_reject_unknown_scope_path_state_and_unredacted_labels(tmp_path, change):
    page = _page(platform="ronghui", path=["扫描管理", "到件清单"])
    menu = _evidence(tmp_path, page)
    controls = _rh_file(tmp_path, [{**_rh_check(page), **change}])
    with pytest.raises(ValueError):
        inventory.build_inventory([menu], ronghui_controls=controls)


def test_controls_reject_missing_duplicate_stale_or_ambiguous_pages(tmp_path):
    one = _page(platform="ronghui", path=["运单管理", "回单打印"])
    two = {**one, "scope": "scope2"}
    menu = _evidence(tmp_path, one, two)
    checks = [_rh_check(one), _rh_check(two)]
    for bad in ([], checks[:1], [checks[0], checks[0]], [*checks, checks[0]]):
        with pytest.raises(ValueError):
            inventory.build_inventory([menu], ronghui_controls=_rh_file(tmp_path, bad))
    stale = _rh_file(tmp_path, checks, stamp="2026-12-23T10:00:00+08:00")
    with pytest.raises(ValueError):
        inventory.build_inventory([menu], ronghui_controls=stale)
    with pytest.raises(ValueError):
        inventory.build_inventory([_evidence(tmp_path, {**one, "entry": "e1"}, two)],
                                  ronghui_controls=_rh_file(tmp_path, checks))


def test_loaded_notice_with_no_buttons_is_distinct_from_a_page_that_did_not_load(tmp_path):
    one = _page(platform="ronghui", path=["新开网点须知"], actions=[])
    two = {**one, "scope": "scope2"}
    evidence = _evidence(tmp_path, one, two)
    controls = _rh_file(tmp_path, [
        _rh_check(one, [], content_only=True), _rh_check(two, [], limits=["页面未就绪"]),
    ])
    report = inventory.build_inventory([evidence], ronghui_controls=controls)
    accounts = report["ronghui_controls"]["accounts"]
    assert accounts["scope1"]["checked"] == accounts["scope2"]["limited"] == 1
    assert accounts["scope1"]["labeled"] == accounts["scope2"]["labeled"] == 0
    assert "说明页，未见按钮 | **页面未就绪**" in inventory.markdown(report)


def test_obscured_controls_are_not_visible_or_comparable(tmp_path):
    one = _page(platform="ronghui", path=["问题件管理", "问题件录入"], actions=[])
    two = {**one, "scope": "scope2"}
    evidence = _evidence(tmp_path, one, two)
    controls = _rh_file(tmp_path, [
        _rh_check(one, [], obscured=["保存", "导入"], limits=["页面遮挡", "初始化读取受限"]),
        _rh_check(two, ["保存", "导入"]),
    ])
    report = inventory.build_inventory([evidence], ronghui_controls=controls)
    account = report["ronghui_controls"]["accounts"]["scope1"]
    assert account["obscured"] == 2 and account["limited"] == 1
    assert account["visible"] == account["hidden"] == account["labeled"] == 0
    assert report["ronghui_controls"]["pairs"][0]["compared"] == 0
    assert "被遮挡　保存、导入 | 保存、导入" in inventory.markdown(report)


def test_same_path_is_separate_by_platform_and_scope_and_labels_are_not_permissions(tmp_path):
    evidence = _evidence(tmp_path, _page(), _page(scope="scope2", actions=[], complete=True),
                         _page(platform="yunda"), _page(platform="ronghui", path=["运单管理", "电子标签打印"]),
                         _page(path=["基础服务", "录单", "运单录入"]))
    report = inventory.build_inventory([evidence])
    assert report["platforms_without_evidence"] == []
    assert len(report["observed"]) == 5
    observed = {(r["platform"], r["scope"], tuple(r["path"])): r for r in report["observed"]}
    row = observed["best", "scope1", ("V5", "运单录入")]
    assert row["actions"] == ["查询", "查看详情"] and not row["complete"]
    assert row["match"] == "同路径有代码线索"
    assert observed["best", "scope2", ("V5", "运单录入")]["actions"] == []
    assert observed["yunda", "scope1", ("V5", "运单录入")]["match"] == "未映射路径"
    assert observed["ronghui", "scope1", ("运单管理", "电子标签打印")]["match"] == "仅历史同路径"
    assert observed["best", "scope1", ("基础服务", "录单", "运单录入")]["match"].startswith("候选关联")
    assert "未见按钮" in inventory.markdown(report)
    assert len(report["gaps"]) == 4
    gap = next(r for r in report["gaps"] if (r["platform"], r["scope"]) == ("best", "scope1"))
    assert gap["observed"] == 2 and gap["buttons_unverified"] == 2
    assert ["V5", "微信扫码登录"] in gap["absent_hints"]


def test_distinct_entries_need_unique_synthetic_ids(tmp_path):
    first = _evidence(tmp_path, _page(entry="e1"))
    second = _evidence(tmp_path, _page(entry="e2"), filename="other.json", stamp="2026-12-24T10:00:00Z")
    report = inventory.build_inventory([first, second])
    assert report["gaps"][0]["observed"] == 2
    assert "(e1)" in inventory.markdown(report) and "(e2)" in inventory.markdown(report)
    with pytest.raises(ValueError):
        inventory.build_inventory([first, first])
    with pytest.raises(ValueError):
        inventory.build_inventory([first, _evidence(tmp_path, _page(), filename="mixed.json")])


@pytest.mark.parametrize("record", [
    _page(extra_field=True), _page(path=[]), _page(path=["从表格提取\n号码"]), _page(scope="1234"),
    _page(platform="unknown"), _page(scope="unreviewed@example.invalid"), _page(actions=["12345678910"]),
    _page(actions=["https://example.invalid/"]), _page(actions=["<img>"]), _page(actions="文字"),
    _page(complete=1), _page(entry="raw-entry"), _page(path=["x|y"]),
])
def test_bad_evidence_fails_without_echo(tmp_path, record):
    with pytest.raises(ValueError):
        inventory.build_inventory([_evidence(tmp_path, record)])


def test_no_empty_capture_or_ambiguous_time(tmp_path):
    with pytest.raises(ValueError):
        inventory.build_inventory([_evidence(tmp_path)])
    with pytest.raises(ValueError):
        inventory.build_inventory([_evidence(tmp_path, _page(), stamp="2026-12-24T12:00:00")])


def test_disallowed_file_names_rejected_before_open(monkeypatch, tmp_path):
    def fail(*args, **kwargs):
        pytest.fail("the file must never be opened")

    monkeypatch.setattr(Path, "read_text", fail)
    for name in (".env.json", "credentials.json", "secrets.json", "private-key.json", "cookies.json"):
        with pytest.raises(ValueError, match="仅接收脱敏菜单"):
            inventory.load_evidence(tmp_path / name)


def test_local_report_keeps_one_row_per_entry_counts_labels_and_uses_repo_links(tmp_path, monkeypatch):
    report = inventory.build_inventory([_evidence(tmp_path, _page(), _page(scope="scope2", actions=[]))])
    root = inventory.ROOT
    monkeypatch.setattr(inventory, "ROOT", tmp_path)
    inventory.save_local_report(report)
    dest = tmp_path / "outputs/boyi_mcp/三平台页面与操作清单.md"
    result = dest.read_text(encoding="utf-8")
    assert "本批实采 2 个账号内菜单入口" in result
    assert "1 个入口取得了 2 个控件标签" in result
    assert report["gaps"][0]["labels"] == 2 and report["gaps"][1]["labels"] == 0
    assert "录入页的上传、保存或上传并打印" in result
    for target in re.findall(r"\]\(([^)]+)\)", result):
        assert target.startswith("../../") and (root / target[6:]).is_file()
    columns = 0
    for line in result.splitlines():
        if line.startswith("|"):
            columns = columns or line.count("|")
            assert line.count("|") == columns
        else:
            columns = 0
    with pytest.raises(ValueError):
        inventory.save_local_report({"observed": []})
    assert dest.read_text(encoding="utf-8") == result


def test_each_observed_label_has_a_cautious_review_and_never_grants_permission(tmp_path):
    evidence = _evidence(
        tmp_path,
        _page(path=["基础服务", "录单", "运单录入"], actions=["上传并打印", "测算", "未知动作"]),
        _page(platform="yunda", path=["财务管理", "账户钱包"], actions=["充值", "查询"]),
        _page(platform="yunda", path=["运单管理", "签收单打印"], actions=["打印"]),
        _page(platform="ronghui", path=["回单管理", "派方回单处理"], actions=["开单", "导出"]),
    )
    data = inventory.build_inventory([evidence])
    observed = data["observed"]
    assert all(r["actions"] == [a["label"] for a in r["reviews"]] for r in observed)
    hints = {item["label"]: item["review"] for row in observed for item in row["reviews"]}
    assert hints == {"上传并打印": "保留人工", "测算": "只读候选", "未知动作": "副作用待核",
                     "充值": "保留人工", "查询": "保留人工", "打印": "副作用待核",
                     "开单": "保留人工", "导出": "副作用待核"}
    text = inventory.markdown(data)
    assert "菜单清单不授予写权限" in text
    assert "百世回单服务端查询、预检、上传和审核均未接通" in text
    assert "query_receipts 查寄件和派件回单" in text
    assert "query_receipts 查寄件回单" in text
    assert "| 签收 | 运单管理 / 签收单打印" not in text
    assert "| 开单 | 回单管理 / 派方回单处理" not in text
    assert "| 回单 | 回单管理 / 派方回单处理 | **保留人工** 开单" in text
