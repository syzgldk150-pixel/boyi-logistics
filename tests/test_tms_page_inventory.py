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
    assert not data["observed"] and not data["gaps"]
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
