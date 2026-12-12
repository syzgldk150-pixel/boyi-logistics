"""Connector intake (migration 071; 财务第③期起只存不记账，等银行对账): sources, files, batches on loopback MySQL."""
from __future__ import annotations

import copy
import os
import pytest

from shared.finance import FinanceError
from tests.test_finance_gl_mysql import ACTOR, database, post, repo, require_loopback, rid, start, voucher  # noqa: F401

pytestmark = pytest.mark.skipif(os.getenv("RUN_MYSQL_INTEGRATION") != "1", reason="isolated MySQL required")
PLUGIN = "finance-demo-1"


def online_source(repo, *, key="rh_main", fund="101203", provider="ronghui"):  # noqa: F811
    return repo.create_source({"source_key": key, "display_name": "融辉主发货", "kind": "online", "provider": provider,
                               "producer_instance_id": PLUGIN, "fund_account": fund}, request_id=rid(), actor=ACTOR)


def rows(*items):
    return [{"source_key": key, "business_date": day, "amount": amount, "item_l1": item, **extra}
            for key, day, amount, item, *rest in items for extra in [rest[0] if rest else {}]]


def batch(rows_, *, key="rh_main", start_="2026-10-01", end="2026-10-31", refs=("ref-1",), kind="http_observation"):
    return {"contract": "finance.source_batch/v1", "source_key": key, "period": {"start": start_, "end": end},
            "declares": {"balance_chain": False, "summary": False, "opening_closing": False, "complete_period": True},
            "rows": rows_, "evidence": {"kind": kind, "refs": list(refs)}}


def submit(repo, payload, observed=("ref-1",), automation=PLUGIN):  # noqa: F811
    return repo.submit_source_batch(automation_id=automation, plugin_version="1.0.0", payload=payload, observed_read_refs=observed)


def tb(repo, month="2026-10"):  # noqa: F811
    return {row["code"]: row for row in repo.trial_balance(month)["rows"]}


def lines_of(repo, batch_id):  # noqa: F811
    return {row["source_key"]: row for row in repo.list_source_lines(batch_id)["rows"]}


BASE = rows(("A1", "2026-10-03", "-12.5", "运费"), ("A2", "2026-10-03", "30", "到付回款"), ("A3", "2026-10-04", "-2", "短信费"))


def test_production_connector_uses_a_finance_transaction(database, repo, monkeypatch):  # noqa: F811
    from plugin_core_adapters.finance_source import build_production_finance_source_ports

    monkeypatch.setenv("AGENT_DB_NAME", database.database)
    start(repo)
    online_source(repo)
    ports = build_production_finance_source_ports()
    assert ports.list_sources(PLUGIN) == repo.producer_sources(PLUGIN)
    result = ports.submit_batch(PLUGIN, "1.0.0", batch(BASE), ("ref-1",))
    assert result["status"] == "accepted" and result["row_count"] == len(BASE)
    assert set(lines_of(repo, result["batch_id"])) == {row["source_key"] for row in BASE}


def test_lines_are_stored_without_posting(repo):  # noqa: F811
    start(repo)
    online_source(repo)
    result = submit(repo, batch(BASE))
    assert result["status"] == "accepted" and result["row_count"] == 3 and result["closed_period_days"] == []
    assert tb(repo) == {}
    assert {key: row["posting_status"] for key, row in lines_of(repo, result["batch_id"]).items()} == {
        "A1": "unposted", "A2": "unposted", "A3": "unposted"}
    statement = repo.list_statement_lines(account_code="101203", date_from="2026-10-01", date_to="2026-10-31")
    assert [(r["summary"], r["origin"], r["reconciled"]) for r in statement["rows"]] == [
        ("运费", "connector", False), ("到付回款", "connector", False), ("短信费", "connector", False)]


def test_source_producer_and_evidence_are_enforced(repo):  # noqa: F811
    start(repo)
    online_source(repo)
    wrong = submit(repo, batch(BASE), automation="someone-else")
    assert (wrong["status"], wrong["error_code"], wrong["batch_id"]) == ("rejected", "INTAKE_SOURCE", None)
    unseen = submit(repo, batch(BASE, refs=("forged",)))
    assert (unseen["status"], unseen["error_code"]) == ("rejected", "INTAKE_EVIDENCE")
    assert [b["status"] for b in repo.list_source_batches(repo.list_sources()[0]["id"])] == ["rejected"]
    assert tb(repo) == {}


def test_resubmission_supersedes_and_keeps_matches_of_unchanged_lines(repo):  # noqa: F811
    start(repo)
    online_source(repo)
    first = submit(repo, batch(BASE))
    again = submit(repo, batch(BASE))
    assert again["replayed"] and again["batch_id"] == first["batch_id"]
    a3 = lines_of(repo, first["batch_id"])["A3"]["id"]
    post(repo, voucher(("560301", "2", ""), ("101203", "", "2"), date="2026-10-04"))
    entry = repo.reconcile_view(account_code="101203", date_from="2026-10-01", date_to="2026-10-31")["entries"][0]
    repo.manual_reconcile("101203", {"line_ids": [a3], "entry_ids": [entry["id"]]}, request_id=rid(), actor=ACTOR)
    changed = copy.deepcopy(BASE)
    changed[0]["amount"] = "-15"
    second = submit(repo, batch(changed))
    assert second["status"] == "accepted" and second["superseded_batch_id"] == first["batch_id"]
    new_a3 = lines_of(repo, second["batch_id"])["A3"]["id"]
    view = repo.reconcile_view(account_code="101203", date_from="2026-10-01", date_to="2026-10-31")
    assert [(s["id"], s["reconciled"]) for s in view["statements"] if s["reconciled"]] == [(new_a3, True)]
    # A matched line that changes refuses the batch until the match is cancelled.
    refused = submit(repo, batch([row for row in changed if row["source_key"] != "A3"]))
    assert (refused["status"], refused["error_code"]) == ("rejected", "INTAKE_RECONCILED")
    repo.cancel_reconciliations("101203", {"line_ids": [new_a3]}, request_id=rid(), actor=ACTOR)
    assert submit(repo, batch([row for row in changed if row["source_key"] != "A3"]))["status"] == "accepted"
    statuses = [b["status"] for b in repo.list_source_batches(repo.list_sources()[0]["id"])]
    assert statuses == ["accepted", "rejected", "superseded", "superseded"]


def test_conflicts_and_overlaps_are_refused(repo):  # noqa: F811
    start(repo)
    online_source(repo)
    submit(repo, batch(BASE))
    overlap = submit(repo, batch(rows(("B1", "2026-10-20", "1", "运费")), start_="2026-10-15", end="2026-11-14"))
    assert overlap["error_code"] == "INTAKE_PERIOD_OVERLAP"
    conflict = submit(repo, batch(rows(("A1", "2026-11-02", "-1", "运费")), start_="2026-11-01", end="2026-11-30"))
    assert conflict["error_code"] == "INTAKE_CONFLICT"


def test_closed_period_drift_is_recorded(repo, database):  # noqa: F811
    start(repo)
    online_source(repo)
    submit(repo, batch(BASE))
    with database._connection() as connection, connection.cursor() as cursor:
        cursor.execute("INSERT INTO finance_periods (period_month, status) VALUES ('2026-10', 'closed')"
                       " ON DUPLICATE KEY UPDATE status='closed'")
        connection.commit()
    changed = copy.deepcopy(BASE)
    changed[2]["amount"] = "-3"
    result = submit(repo, batch(changed))
    assert result["status"] == "accepted" and result["closed_period_days"] == ["2026-10-04"]
    assert tb(repo) == {}
    anomalies = repo.list_anomalies()
    assert [a["kind"] for a in anomalies] == ["CLOSED_PERIOD_DRIFT"]
    repo.acknowledge_anomaly(anomalies[0]["id"], {"reason": "平台事后调整，下月处理"}, request_id=rid(), actor=ACTOR)
    assert repo.list_anomalies() == []


def test_file_source_upload_read_and_consume(repo):  # noqa: F811
    start(repo)
    source = repo.create_source({"source_key": "wechat_shop", "display_name": "微信商户", "kind": "file", "provider": "wechat",
                                 "producer_instance_id": PLUGIN, "fund_account": "101201"}, request_id=rid(), actor=ACTOR)
    content = ("交易时间,金额\n" + "2026-10-07,9.90\n" * 120_000).encode("utf-8")
    uploaded = repo.upload_source_file(source["id"], file_name="账单.csv", content_type="text/csv", data=content,
                                       request_id=rid(), actor=ACTOR)
    with pytest.raises(FinanceError) as duplicate:
        repo.upload_source_file(source["id"], file_name="账单2.csv", content_type="text/csv", data=content, request_id=rid(), actor=ACTOR)
    assert duplicate.value.code == "SOURCE_FILE_DUPLICATE"
    listed = repo.producer_sources(PLUGIN)
    assert [f["id"] for f in listed[0]["pending_files"]] == [uploaded["id"]]
    assert repo.producer_sources("other") == []
    chunks, offset = [], 0
    while True:
        part = repo.read_source_file(PLUGIN, uploaded["id"], offset, 700_000)
        chunks.append(part["data"])
        offset += len(part["data"])
        if part["eof"]:
            break
    assert b"".join(chunks) == content
    with pytest.raises(FinanceError) as forbidden:
        repo.read_source_file("other", uploaded["id"], 0, 10)
    assert forbidden.value.code == "SOURCE_FILE_FORBIDDEN"
    result = submit(repo, batch(rows(("F1", "2026-10-07", "9.9", "收款")), key="wechat_shop", refs=(str(uploaded["id"]),), kind="file"),
                    observed=())
    assert result["status"] == "accepted"
    assert submit(repo, batch(rows(("F1", "2026-10-07", "9.9", "收款")), key="wechat_shop", refs=(str(uploaded["id"]),), kind="file"),
                  observed=())["replayed"]
    with pytest.raises(FinanceError) as consumed:
        repo.read_source_file(PLUGIN, uploaded["id"], 0, 10)
    assert consumed.value.code == "SOURCE_FILE_NOT_PENDING"
    assert tb(repo) == {}  # 对账单流水不记账，在银行对账里核对或生成日记账
