"""Fixtures use synthetic cells only. No login material or platform records are needed."""
from datetime import datetime
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

from agent.tms_runtime import best_analysis as bi, best_embedded as embedded
from agent.tms_runtime.direct_business import DirectBusinessError
from shared.platform_reports import BEST_BOARD_DAYS, ZONE, board_period, validated_result

QUERY = dict(platform="best", account_id="best_default", action="query", page=1)
TODAY = datetime.now(ZONE).date()


def _spec(name):
    return next(s for s in embedded.BOARDS if s.name == name)


def _read(name, data):
    spec = _spec(name)
    packet = {"success": True, "code": "200", "data": {"resultType": spec.layout, **data}}
    period = board_period(spec.name, TODAY)
    return bi.render_board(spec, QUERY, packet, [period["start"], period["end"]])


def _header(titles):
    return [dict(text=v, dId=f"test{idx}") for idx, v in enumerate(titles)]


def _cells(fields, values):
    return [{"dId": field["dId"], "value": val} for field, val in zip(fields, values, strict=True)]


def test_original_period_is_required_and_not_client_selectable():
    from shared.platform_reports import ACCOUNTS

    assert {s.name for s in embedded.BOARDS if s.layout} == set(BEST_BOARD_DAYS)
    for name in BEST_BOARD_DAYS:
        spec = _spec(name)
        with pytest.raises(ValueError):
            spec.prepare({"date_from": str(TODAY), "date_to": str(TODAY)})
        assert spec.path.startswith("/examineAndException/qualityBoard/")
        data = {**QUERY, **spec.describe(), "columns": [{"field": "v0", "title": "日期"}], "page_size": 20,
                "account": dict(ACCOUNTS["best"])["best_default"], "rows": [], "status": "no_data",
                "has_more": False, "total": 0, "fetched_at": str(TODAY) + " 11:30:00"}
        params = dict(QUERY, report=name)
        with pytest.raises(ValueError):
            validated_result(params, {"ok": True, "data": data})
        data["period"] = board_period(name, TODAY)
        assert validated_result(params, {"ok": True, "data": data}) == data
        data["period"]["end"] = "invalid"
        with pytest.raises(ValueError):
            validated_result(params, {"ok": True, "data": data})


@pytest.mark.parametrize("name", [s.name for s in embedded.BOARDS if s.layout == "DETAIL"])
def test_details_require_real_rows_and_checked_headers_without_free_text(name):
    head = _header(_spec(name).titles)
    data = dict(header=head, items=[], row=0, hasNext=False, hasPrevious=False)
    assert _read(name, data)["status"] == "no_data"
    cells = _cells(head, [0] * len(head))
    data.update(row=1, items=[dict(values=cells)])
    assert _read(name, data)["rows"][0]["v0"] == 0
    assert "最终关单小结" not in {c["title"] for c in _read(name, data)["columns"]}
    for invalid in (dict(header=list(reversed(head))), dict(items=[]), dict(row=0), dict(hasNext=True),
                    dict(hasPrevious=True), dict(items=[dict(values=list(reversed(cells)))])):
        with pytest.raises(DirectBusinessError):
            _read(name, {**data, **invalid})


@pytest.mark.parametrize("name", [s.name for s in embedded.BOARDS if s.layout == "BIGROUP"])
def test_empty_totals_are_not_business_rows_and_a_real_zero_is_not_missing(name):
    spec = _spec(name)
    head = _header(spec.titles)
    metrics = head[spec.dimensions:]
    root = dict(children=[], text=None, values=_cells(metrics, [None] * len(metrics)))
    data = dict(header=head, hasNext=False, hasPrev=False, items=[root])
    assert _read(name, data)["status"] == "no_data"
    node = root
    for i in range(spec.dimensions):
        branch = dict(text=f"列{i}", children=[])
        node["children"] = [branch]
        node = branch
    node["values"] = _cells(metrics, [0] * len(metrics))
    node["values"][-1]["formatText"] = "0%"
    result = _read(name, data)
    assert result["total"] == 1 and result["rows"][0][f"v{len(head)-1}"] == "0%"
    node["values"].pop()
    with pytest.raises(DirectBusinessError):
        _read(name, data)


def test_scan_cross_table_ignores_only_the_null_placeholder_and_requires_complete_axes():
    name = "扫描率看板(新)（汇总）"
    spec = _spec(name)
    top = dict(header=_header(["指标名称"]), items=[dict(children=_header(spec.titles[2:]))])
    leaf = dict(text="合计", values=[dict(value=None) for _ in spec.titles[2:]])
    root = dict(text=None, children=[dict(text="合计", children=[leaf])])
    left = dict(header=_header([*spec.titles[:2], *(["--"] * 18)]), items=[root], hasNext=False, hasPrev=False)
    data = dict(top=top, left=left, hasXNext=False, hasXPrev=False, hasYNext=False, hasYPrev=False)
    assert _read(name, data)["status"] == "no_data"
    leaf["values"][0]["value"] = 0
    assert _read(name, data)["rows"][0]["v2"] == 0
    for key in ("hasXNext", "hasXPrev", "hasYNext", "hasYPrev"):
        with pytest.raises(DirectBusinessError):
            _read(name, {**data, key: True})
    top["items"][0]["children"].reverse()
    with pytest.raises(DirectBusinessError):
        _read(name, data)


def test_bi_redirect_must_stay_on_the_reviewed_view_and_report():
    gate = bi.Analysis(_spec("签收订单分析"))
    req = SimpleNamespace(method="GET", resource_type="xhr", url="https://v5.800best.com" + bi._EMBED)
    value = "q" * 32
    for qs in ("", "?reportId=bad", "?reportId=" + value + "&_=12345678901&extra=1"):
        assert not gate.allow(req, urlsplit(req.url + qs), True)
    assert gate.allow(req, urlsplit(req.url + "?reportId=" + value + "&_=12345678901"), True) == "embed"
    for dest in ("https://www.invalid/view", "/anything/view", "//www.invalid/ltlv5-war/bi-proxy/a/b/c/view"):
        with pytest.raises(DirectBusinessError):
            gate.redirect(req, SimpleNamespace(status=302, headers={"location": dest}))
    gate.redirect(req, SimpleNamespace(status=302, headers={"location": "/ltlv5-war/bi-proxy/a/b/c/view"}))
    req.method = "POST"
    base = bi._API + "v5/design/report/"
    assert not gate.allow(req, urlsplit(base + "other/widgets/detail"), False)
    assert not gate.allow(req, urlsplit(bi._WIDGET), False)
    assert gate.allow(req, urlsplit(base + value + "/widgets/detail"), False) == "layout"
    assert gate.allow(req, urlsplit(bi._WIDGET), False) == "widget"
    assert not gate.allow(req, urlsplit(bi._API + "v5/design/widget/save"), False)


def test_both_widgets_must_be_from_the_same_original_frame():
    gate = bi.Analysis(_spec("扫描率看板(新)（明细）"))
    frame = object()
    assert gate.accept(frame, {"success": True, "data": {"resultType": "DETAIL"}}) is None
    with pytest.raises(DirectBusinessError):
        gate.accept(object(), {"success": True, "data": {"resultType": "BICROSS"}})
