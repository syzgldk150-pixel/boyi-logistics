"""Read only the current Yunda first-tier site's delivery scan records."""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
import re
from time import sleep

from agent.tms_runtime.report_table import SNAPSHOT_SIZE, require, snapshot_table

PAGE_LIMIT = 200  # Maximum in the original table's page selector.
BASE = "签收扫描表"
KINDS = {BASE: "", BASE + "（正常）": "0", BASE + "（异常）": "1"}


def variants(original):
    return tuple(
        replace(original, name=name, basis="本站扫描时间" + name[len(BASE):],
                constants=tuple((field, kind if field == "cfm_rcv_typ" else value)
                                for field, value in original.constants))
        for name, kind in KINDS.items() if name != BASE
    )


def _index(rows, start, end, kind, scope):
    allowed = {"": {"正常", "异常"}, "0": {"正常"}, "1": {"异常"}}[kind]
    indexed = {}
    for row in rows:
        require(isinstance(row, dict) and str(row.get("scan_wd_cd")) == scope["websiteCode"]
                and row.get("scan_wd_nm") in (scope["orgName"], scope["orgAndCode"]),
                code="ACCOUNT_PLATFORM_MISMATCH")
        stamp = row.get("scan_tm")
        require(isinstance(stamp, str) and re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d", stamp))
        try:
            instant = datetime.fromisoformat(stamp)
        except ValueError:
            require(False)
        require(start <= instant <= end and row.get("cfm_rcv_typ") in allowed)
        key = tuple(row.get(k) for k in ("ship_id", "scan_site_cd", "scan_tm", "scan_typ"))
        require(all(type(v) in (int, str) and str(v).strip() for v in key) and key not in indexed)
        indexed[key] = row
    return indexed


def read(spec, query, scope, form, budget, fetch):
    """An offset is not stable on this report. Reconcile disjoint time ranges before local paging."""
    kind = KINDS[spec.name]
    require(form["wd_cd"] == form["pmtNum"] == scope["websiteCode"] and form["site_typ"] == "1"
            and form["search_tm_typ"] == "0" and form["roleSign"] == "brch1" and form["cfm_rcv_typ"] == kind
            and form["limit"] == PAGE_LIMIT and form["offset"] == 0, code="ACCOUNT_PLATFORM_MISMATCH")
    calls = 0

    def window(start, end):
        nonlocal calls
        if calls:
            require(calls < 15 and budget.remaining() > 1, code="REPORT_TIMEOUT")
            sleep(1)
        calls += 1
        args = {**form, "start_time": start.isoformat(" "), "end_time": end.isoformat(" ")}
        rows, total = fetch(args)
        require(type(total) is int and 0 <= total and isinstance(rows, list) and len(rows) == min(total, PAGE_LIMIT))
        require(total <= SNAPSHOT_SIZE, code="REPORT_SNAPSHOT_LIMIT")
        seen = _index(rows, start, end, kind, scope)
        if total <= PAGE_LIMIT:
            return seen
        require(start < end)
        middle = start + timedelta(seconds=int((end - start).total_seconds()) // 2)
        left = window(start, middle)
        right = window(middle + timedelta(seconds=1), end)
        require(not (left.keys() & right.keys()) and len(left) + len(right) == total)
        combined = {**left, **right}
        # Flags or the original visible fields changing mid-read invalidate this projection.
        require(all(k in combined and all(row.get(f) == combined[k].get(f) for f, _ in spec.columns)
                    for k, row in seen.items()))
        return combined

    rows = window(datetime.fromisoformat(form["start_time"]), datetime.fromisoformat(form["end_time"]))
    return snapshot_table(query, spec.columns, list(rows.values()), len(rows))
