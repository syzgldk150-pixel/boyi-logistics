"""Synthetic CSV exports at the workstation boundary. No business files or platform login."""
import asyncio
import csv
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from scripts import boyi_report_export as exports
from shared.platform_reports import ACCOUNTS, SCOPE_NOTES

ARGS = {"platform": "best", "account_id": "best_default", "report": "签收查询"}
DAY = "2026-01-01"
COLUMNS = [{"field": "code", "title": "单号"}, {"field": "total", "title": "金额"}]


def _response(page, **updates):
    body = {**ARGS, "request_id": "a" * 32, "action": "query", "account": dict(ACCOUNTS["best"])["best_default"],
            "status": "read", "date_basis": "签收日期", "date_from": DAY, "date_to": DAY, "page": page,
            "fetched_at": DAY + " 21:11:37", "menu": "派送/签收查询", "page_size": 1, "max_days": 7,
            "waybill_filter": False, "requires_waybill": False, "total": 2, "has_more": page == 1, "columns": COLUMNS,
            "rows": [{"code": "0202" if page == 1 else "=1+1", "total": -2 if page == 1 else 0}], **updates}
    return SimpleNamespace(isError=False, structuredContent=body)


@pytest.fixture
def root(tmp_path, monkeypatch):
    folder = tmp_path / "exports"
    monkeypatch.setattr(exports, "ROOT", folder)
    monkeypatch.setattr(exports.asyncio, "sleep", AsyncMock())
    return folder


def test_directory_scope_survives_export_and_rejects_any_missing_or_modified_notice(root):
    from agent.boyi_mcp.page_chat import report_text

    menu = "客服管理/云呼263通话记录"
    note = SCOPE_NOTES[menu]
    args = dict(platform="ronghui", account_id="price_default", report="云呼263通话记录",
                date_from=DAY, date_to=DAY)
    fields = dict(args, account=dict(ACCOUNTS["ronghui"])["price_default"], menu=menu,
                  date_basis="通话开始时间", total=1, has_more=False)
    page = _response(1, **fields, scope_note=note)
    actual = asyncio.run(exports.export(args, AsyncMock(return_value=page)))
    assert actual["scope_note"] == note and note in report_text(page.structuredContent)
    assert Path(actual["path"]).exists()
    for bad in ({}, {"scope_note": "仅限本站"}, {"scope_note": None}):
        with pytest.raises(ValueError):
            asyncio.run(exports.export(args, AsyncMock(return_value=_response(1, **fields, **bad))))
    assert len(list(root.iterdir())) == 1


def test_unordered_original_cannot_mix_different_snapshots(root):
    args = {"platform": "yunda", "account_id": "yunda_default", "report": "单号交易明细及汇总"}
    scope = dict(args, account=dict(ACCOUNTS["yunda"])["yunda_default"])
    read = AsyncMock(side_effect=[_response(1, snapshot="a" * 64, **scope), _response(2, snapshot="b" * 64, **scope)])
    with pytest.raises(exports.ExportError):
        asyncio.run(exports.export(args, read))
    assert not list(root.iterdir())


def test_all_pages_with_same_date_and_verified_header_only_no_formula(root):
    read = AsyncMock(side_effect=[_response(1), _response(2), _response(1)])
    out = asyncio.run(exports.export(ARGS, read))
    assert out["exported"] == out["total"] == 2 and out["status"] == "exported"
    path = Path(out["path"])
    assert path.parent == root and not path.stat().st_mode & 0o077
    assert not root.stat().st_mode & 0o077 and list(root.iterdir()) == [path]
    with path.open(encoding="utf-8-sig") as handle:
        assert list(csv.reader(handle)) == [["单号", "金额"], ["'0202", "-2"], ["'=1+1", "0"]]
    assert [c.args[0]["page"] for c in read.call_args_list] == [1, 2, 1]
    assert all(c.args[0]["date_from"] == DAY for c in read.call_args_list[1:])


@pytest.mark.parametrize("fault", ["repeat", "wrong", "missing", "changed", "revoked", "cancelled"])
def test_bad_or_changed_page_never_leaves_half_a_report(root, fault):
    second = {"repeat": _response(2, rows=_response(1).structuredContent["rows"]),
              "wrong": _response(2, account_id="other"), "missing": _response(2, rows=[]),
              "changed": _response(2), "revoked": SimpleNamespace(isError=True),
              "cancelled": asyncio.CancelledError()}[fault]
    read = AsyncMock(side_effect=[_response(1), second, _response(1, rows=[{"code": "123"}])])
    with pytest.raises((ValueError, asyncio.CancelledError)):
        asyncio.run(exports.export(ARGS, read))
    assert not list(root.iterdir())


def test_explicit_page_and_empty_results(root):
    empty = _response(1, rows=[], total=0, status="no_data", has_more=False)
    assert asyncio.run(exports.export(ARGS, AsyncMock(return_value=empty)))["status"] == "no_data"
    assert not root.exists()
    read = AsyncMock(return_value=_response(2))
    result = asyncio.run(exports.export({**ARGS, "page": 2}, read))
    assert read.await_count == result["exported"] == 1 and result["page"] == 2
    assert len(list(root.iterdir())) == 1


def test_export_root_cannot_follow_a_link(root):
    other = root.with_name("other")
    other.mkdir(mode=0o700)
    root.symlink_to(other, target_is_directory=True)
    with pytest.raises(exports.ExportError):
        asyncio.run(exports.export(ARGS, AsyncMock(return_value=_response(1))))
    assert not list(other.iterdir())


@pytest.mark.parametrize("value", ["=3", "+0", "@abcd", " -SUM(2)", "＋SUM(1)", "001", "123456789123456789"])
def test_potential_formulas_and_long_ids_are_quoted(value):
    assert exports._safe(value).startswith("'")


def test_route_export_keeps_only_the_queried_district(root):
    from agent.tms_runtime.best_site_views import ROUTE

    menu = ROUTE.describe()
    args = {**ARGS, "report": ROUTE.name, "destination": "湖南省/长沙市/雨花区"}
    page = _response(1, **menu, destination=args["destination"], total=1, has_more=False)
    read = AsyncMock(return_value=page)
    result = asyncio.run(exports.export(args, read))
    assert result["destination"] == args["destination"] and result["exported"] == 1
    assert result["scope_note"] == menu["scope_note"]
    read.assert_awaited_once_with({**args, "page": 1})
    page.structuredContent["destination"] = "湖南省/邵阳市/大祥区"
    with pytest.raises(ValueError):
        asyncio.run(exports.export(args, read))
    assert len(list(root.iterdir())) == 1
