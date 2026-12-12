"""辅助核算（财务第⑥期，迁移 108）：项目档案、科目必填辅助项、辅助余额表 / 明细账、多辅助余额表、多栏账."""
from __future__ import annotations

import os

import pytest

from shared.finance import FinanceError
from shared.finance.exports import build_export
from tests.test_finance_gl_mysql import ACTOR, database, post, repo, require_loopback, rid, start, voucher  # noqa: F401
from tests.test_finance_transfers_mysql import generate

pytestmark = pytest.mark.skipif(os.getenv("RUN_MYSQL_INTEGRATION") != "1", reason="isolated MySQL required")


def project(repo, name, **extra):  # noqa: F811
    return repo.save_project({"name": name, **extra}, request_id=rid(), actor=ACTOR)


def require(repo, code, **flags):  # noqa: F811
    account = next(a for a in repo.list_accounts() if a["code"] == code)
    return repo.update_account(code, {**flags, "expected_revision": account["revision"]}, request_id=rid(), actor=ACTOR)


def expense(repo, code, amount, date="2026-10-15", **dims):  # noqa: F811
    return post(repo, voucher((code, amount, "", dims), ("1001", "", amount), date=date))


def test_projects_auto_code_unique_and_delete_only_unused(repo):  # noqa: F811
    first = project(repo, "示例项目甲")
    second = project(repo, "示例项目乙", note="备注")
    manual = project(repo, "示例项目丙", code="P9")
    assert (first["code"], second["code"], manual["code"]) == ("000001", "000002", "P9")
    with pytest.raises(FinanceError) as taken:
        project(repo, "示例项目甲")
    assert taken.value.code == "PROJECT_TAKEN"
    start(repo)
    expense(repo, "560202", "100", project_id=first["id"])
    listed = {p["name"]: p for p in repo.list_projects()}
    assert listed["示例项目甲"]["used"] and not listed["示例项目乙"]["used"]
    with pytest.raises(FinanceError) as used:
        repo.delete_project(first["id"], {"expected_revision": first["revision"]}, request_id=rid(), actor=ACTOR)
    assert used.value.code == "PROJECT_USED"
    repo.delete_project(second["id"], {"expected_revision": second["revision"]}, request_id=rid(), actor=ACTOR)
    stopped = repo.save_project({"id": first["id"], "name": "示例项目甲", "is_active": False,
                                 "expected_revision": first["revision"]}, request_id=rid(), actor=ACTOR)
    assert stopped["code"] == "000001" and not stopped["is_active"]
    with pytest.raises(FinanceError) as inactive:
        expense(repo, "560202", "1", project_id=first["id"])
    assert inactive.value.code == "PROJECT_INACTIVE"
    assert project(repo, "示例项目丁")["code"] == "000002"  # 删掉的编号空出来，取现有最大号 + 1


def test_required_aux_follows_parent_and_names_the_line(repo):  # noqa: F811
    start(repo)
    item = project(repo, "示例项目甲")
    require(repo, "5602", requires_site=True, requires_project=True)
    accounts = {a["code"]: a for a in repo.list_accounts()}
    assert accounts["5602"]["requires_site"] and not accounts["560202"]["requires_site"]  # 下级在记账时沿上级查
    with pytest.raises(FinanceError) as refused:
        expense(repo, "560202", "50")
    assert refused.value.code == "DIMENSION_REQUIRED"
    assert "第 1 行" in refused.value.message and "缺少网点、项目" in refused.value.message
    with pytest.raises(FinanceError) as partly:
        expense(repo, "560202", "50", site_code="示例网点A")
    assert "缺少项目" in partly.value.message
    posted = expense(repo, "560202", "50", site_code="示例网点A", project_id=item["id"])
    assert posted["status"] == "submitted" and posted["lines"][0]["project_name"] == "示例项目甲"
    # 系统生成的凭证（期末结转）不检查新的必填项。
    assert generate(repo, "profit_loss")


def test_aux_balance_ledger_and_cross_table(repo):  # noqa: F811
    start(repo)
    expense(repo, "560202", "100", site_code="示例网点A", business_line="快运")
    expense(repo, "560203", "40", site_code="示例网点A", business_line="零担")
    expense(repo, "560202", "30", site_code="示例网点B", business_line="快运")
    expense(repo, "560202", "7")  # 没填网点 → 未指定
    expense(repo, "560202", "5", date="2026-11-03", site_code="示例网点A", business_line="快运")

    balance = repo.aux_balance("site", start_month="2026-11", account="5602")
    rows = {(r["label1"], r["account_code"]): r for r in balance["rows"]}
    assert rows[("示例网点A", "560202")]["opening_debit"] == "100.0000"
    assert rows[("示例网点A", "560202")]["period_debit"] == "5.0000"
    assert rows[("示例网点A", "560202")]["closing_debit"] == "105.0000"
    assert rows[("示例网点A", "560202")]["ytd_debit"] == "105.0000"
    assert rows[("未指定", "560202")]["closing_debit"] == "7.0000"
    assert [r["label1"] for r in balance["rows"]][-1] == "未指定"
    subtotal = next(s for s in balance["subtotals"] if s["label1"] == "示例网点A")
    assert subtotal["closing_debit"] == "145.0000"
    # 余额表合计与科目余额表对得上。
    trial = {r["code"]: r for r in repo.trial_balance("2026-11")["rows"]}
    assert balance["totals"]["closing_debit"] == trial["5602"]["closing_debit"] == "182.0000"
    # 1001 从没填过网点，不进余额表。
    assert all(r["account_code"] != "1001" for r in repo.aux_balance("site", start_month="2026-10")["rows"])

    ledger = repo.aux_ledger("site", key="示例网点A", start_month="2026-10", end_month="2026-11")
    kinds = [(r["kind"], r.get("balance")) for r in ledger["rows"]]
    assert kinds == [("opening", "0.0000"), ("entry", "100.0000"), ("entry", "140.0000"), ("month_total", "140.0000"),
                     ("year_total", "140.0000"), ("entry", "145.0000"), ("month_total", "145.0000"), ("year_total", "145.0000")]
    assert ledger["rows"][-2]["debit"] == "5.0000" and ledger["rows"][-1]["debit"] == "145.0000"
    with pytest.raises(FinanceError) as no_account:
        repo.aux_ledger("site", key=None, start_month="2026-10")
    assert no_account.value.code == "AUX_ACCOUNT_REQUIRED"
    unassigned = repo.aux_ledger("site", key=None, start_month="2026-10", account="5602")
    assert [r["debit"] for r in unassigned["rows"] if r["kind"] == "entry"] == ["7.0000"]

    cross = repo.aux_balance("site", second="business_line", start_month="2026-10", account="5602")
    pairs = {(r["label1"], r["label2"], r["account_code"]): r["period_debit"] for r in cross["rows"]}
    assert pairs[("示例网点A", "快运", "560202")] == "100.0000" and pairs[("示例网点A", "零担", "560203")] == "40.0000"
    assert pairs[("未指定", "未指定", "560202")] == "7.0000"
    with pytest.raises(FinanceError):
        repo.aux_balance("site", second="site", start_month="2026-10")
    with pytest.raises(FinanceError) as crosses:
        repo.aux_balance("site", start_month="2026-12", end_month="2027-01")
    assert crosses.value.code == "AUX_RANGE_CROSSES_YEAR"

    name, content = build_export(repo, "aux-balance", {"category": "site", "start": "2026-10", "account": "5602", "ytd": "1"})
    assert name.startswith("辅助余额表-网点-2026-10") and content[:2] == b"PK"
    assert build_export(repo, "aux-ledger", {"category": "site", "key": "示例网点A", "start": "2026-10"})[1][:2] == b"PK"


def test_party_and_project_balances(repo):  # noqa: F811
    start(repo)
    customer = repo.create_party({"party_type": "customer", "name": "示例客户"}, request_id=rid(), actor=ACTOR)
    item = project(repo, "示例项目甲")
    post(repo, voucher(("112201", "300", "", {"party_id": customer["id"]}), ("500101", "", "300", {"project_id": item["id"]})))
    parties = repo.aux_balance("party", start_month="2026-10")
    assert [(r["label1"], r["account_code"], r["closing_debit"]) for r in parties["rows"]] == [("示例客户", "112201", "300.0000")]
    projects = repo.aux_balance("project", start_month="2026-10")
    assert [(r["label1"], r["closing_credit"]) for r in projects["rows"]] == [("000001 示例项目甲", "300.0000")]
    ledger = repo.aux_ledger("project", key=str(item["id"]), start_month="2026-10")
    assert ledger["label"] == "000001 示例项目甲" and ledger["rows"][1]["credit"] == "300.0000"


def test_multi_column_ledger_excludes_profit_loss_closing_by_default(repo):  # noqa: F811
    start(repo)
    expense(repo, "560202", "100")
    expense(repo, "560203", "40")
    post(repo, voucher(("1001", "500", ""), ("500101", "", "500")))
    generate(repo, "profit_loss")

    data = repo.multi_column_ledger("5602", start_month="2026-10")
    assert [c["code"] for c in data["columns"]][:3] == ["560201", "560202", "560203"]
    entries = [r for r in data["rows"] if r["kind"] == "entry"]
    assert [r["columns"] for r in entries] == [{"560202": "100.0000"}, {"560203": "40.0000"}]
    month = next(r for r in data["rows"] if r["kind"] == "month_total")
    assert (month["debit"], month["credit"], month["balance"]) == ("140.0000", "0.0000", "140.0000")
    assert month["columns"] == {"560202": "100.0000", "560203": "40.0000"}

    closed = repo.multi_column_ledger("5602", start_month="2026-10", include_closing=True)
    month = next(r for r in closed["rows"] if r["kind"] == "month_total")
    assert (month["debit"], month["credit"], month["direction"]) == ("140.0000", "140.0000", "平")
    assert month["columns"] == {"560202": "0.0000", "560203": "0.0000"}

    leaves = repo.multi_column_ledger("5602", start_month="2026-10", columns="leaves")
    assert all(not c["code"].endswith("02") or len(c["code"]) == 6 for c in leaves["columns"])
    with pytest.raises(FinanceError) as leaf:
        repo.multi_column_ledger("560202", start_month="2026-10")
    assert leaf.value.code == "ACCOUNT_NOT_GROUP"
    name, content = build_export(repo, "multi-column", {"account": "5602", "start": "2026-10"})
    assert name.startswith("多栏账-5602") and content[:2] == b"PK"


def test_multi_keeps_partial_dimensions_and_applicable_blanks(repo):  # noqa: F811
    start(repo)
    expense(repo, "560202", "10", site_code="甲")
    expense(repo, "560202", "2")
    expense(repo, "560203", "7", business_line="快运")
    expense(repo, "560201", "3")
    # No historical use, but a new inherited requirement makes this blank relevant.
    require(repo, "5602", requires_site=True)
    data = repo.aux_balance("site", second="business_line", start_month="2026-10")
    reverse = repo.aux_balance("business_line", second="site", start_month="2026-10")
    assert data["totals"] == reverse["totals"]
    assert data["totals"]["period_debit"] == "22.0000"
    assert {(r["key1"], r["key2"], r["account_code"]) for r in data["rows"]} == {
        ("甲", None, "560202"), (None, None, "560202"), (None, "快运", "560203"), (None, None, "560201")}
    assert [r["account_code"] for r in repo.aux_balance("business_line", start_month="2026-10")["rows"]] == ["560203"]


@pytest.fixture
def finance_http(repo):  # noqa: F811
    """Real Console GET dispatch, permission check, repository and XLSX bytes; synthetic session only."""
    import threading
    from console.app import ConsoleHTTPServer, LocalDocFlowApp
    from console.routes import finance

    app = LocalDocFlowApp.__new__(LocalDocFlowApp)
    app._finance_ledger_repository = repo
    app.routes = finance
    app._authenticated_user_from_request = lambda h: {"id": 7, "access_permissions": (
        ["finance:view"] if h.headers.get("X-Test-View") == "1" else [])}
    with ConsoleHTTPServer(("127.0.0.1", 0), app._build_handler()) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/finance/"
        finally:
            server.shutdown()
            thread.join(timeout=5)


def test_aux_http_workbooks_and_permissions(repo, finance_http):  # noqa: F811
    import json
    from urllib.error import HTTPError
    from urllib.parse import urlencode, unquote
    from urllib.request import Request, urlopen
    from shared.finance.xlsx import read_xlsx_rows

    start(repo)
    repo.create_account({"code": "560298", "name": "示例分组"}, request_id=rid(), actor=ACTOR)
    repo.create_account({"code": "56029801", "name": "示例末级"}, request_id=rid(), actor=ACTOR)
    expense(repo, "56029801", "100.1234", site_code="甲 & 乙", business_line="快运")
    expense(repo, "560203", "40", site_code="甲 & 乙")
    expense(repo, "560203", "7")
    generate(repo, "profit_loss")

    def get(path, params, view=True):
        req = Request(finance_http + path + "?" + urlencode(params), headers={"X-Test-View": str(int(view))})
        return urlopen(req, timeout=10)

    def compare(kind, title, **extra):
        params = dict(start="2026-10", end="2026-10", account="5602", **extra)
        with get("aux/" + kind.removeprefix("aux-"), params) as response:
            data = json.load(response)["data"]
        with get(f"exports/{kind}.xlsx", params) as response:
            assert "spreadsheetml" in response.headers["Content-Type"]
            filename = unquote(response.headers["Content-Disposition"])
            assert title in filename and "2026-10-2026-10.xlsx" in filename
            return data, read_xlsx_rows(response.read(), max_cols=256)

    data, rows = compare("aux-balance", "辅助余额表", category="site", ytd="1")
    assert rows[0][7:9] == ["本年累计借方", "本年累计贷方"]
    assert rows[1][0] == "甲 & 乙" and rows[2][5] == "100.1234"
    assert rows[3][2] == "小计" and rows[3][5] == data["subtotals"][0]["period_debit"] == "140.1234"
    assert rows[-1][0] == "合计" and rows[-1][9] == data["totals"]["closing_debit"] == "147.1234"
    data, rows = compare("aux-balance", "多辅助余额表", category="site", second="business_line")
    assert rows[0][:2] == ["网点", "业务线"] and "本年累计借方" not in rows[0]
    assert [r[:3] for r in rows[1:-1]] == [[r["label1"], r["label2"], r["account_code"]] for r in data["rows"]]
    assert rows[-1][6] == data["totals"]["period_debit"] == "147.1234"
    data, rows = compare("aux-ledger", "辅助明细账", category="site", key="甲 & 乙")
    assert rows[1][3:8] == ["期初余额", "", "", "平", "0.0000"]
    assert rows[-2][3:5] == ["本月合计", "140.1234"] and rows[-1][7] == data["rows"][-1]["balance"]
    _, rows = compare("aux-ledger", "未指定", category="site", unassigned="1")
    assert rows[-1][4] == "7.0000"
    data, rows = compare("multi-column", "多栏账", columns="leaves", include_closing="1")
    assert data["columns_mode"] == "leaves" and "56029801 示例末级" in rows[0]
    assert rows[-2][3:6] == ["147.1234", "147.1234", "平"]
    assert rows[-2][rows[0].index("56029801 示例末级")] == "0.0000"
    for kind in ("aux-balance", "aux-ledger", "multi-column"):
        with pytest.raises(HTTPError) as denied:
            get(f"exports/{kind}.xlsx", {}, view=False)
        assert denied.value.code == 403
    for params in ({"start": "2026-10"}, {"category": "site", "start": "2026-10", "include_closing": "x"},
                   {"category": "site", "start": "2026-10", "end": "2027-01"}):
        with pytest.raises(HTTPError) as invalid:
            get("exports/aux-balance.xlsx", params)
        assert invalid.value.code == 400 and not json.load(invalid.value)["ok"]
