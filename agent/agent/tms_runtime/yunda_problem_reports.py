"""韵达问题件的原站方向和站点核对。只用同一会话中已授权的列表。"""
from __future__ import annotations

from dataclasses import replace
import re

from agent.tms_runtime.report_table import require, table, unique
from agent.tms_runtime.yunda_number_filter import REPORTS, intersect_problems
from shared.platform_reports import (
    YUNDA_PROBLEM_PUBLISHED, YUNDA_PROBLEM_QUERY, YUNDA_PROBLEM_RECEIVED, YUNDA_PROBLEM_REPORTED, problem_day,
)

_DIRECTIONS = {YUNDA_PROBLEM_RECEIVED: "1", YUNDA_PROBLEM_REPORTED: "0"}
NAMES = frozenset((*_DIRECTIONS, YUNDA_PROBLEM_QUERY, YUNDA_PROBLEM_PUBLISHED))


def variants(forms):
    original = unique(item for item in forms if item.name == YUNDA_PROBLEM_QUERY)
    require([v for k, v in original.constants if k == "issuer_site"] == ["all"])
    return tuple(replace(original, name=name, constants=tuple(
        (k, value if k == "issuer_site" else v) for k, v in original.constants))
        for name, value in _DIRECTIONS.items())


def _directory(reader):
    """A substring of the login name is not proof that a site belongs to this account."""
    spec = unique(item for item in reader.available() if item.name == "站点管理")
    data = reader.read(spec, {"page": 1})
    require(not data["has_more"] and len(data["rows"]) == data["total"])
    head = (reader.scope["websiteCode"], reader.scope["orgName"])
    sites = {}
    for row in data["rows"]:
        code, label = str(row.get("bm")), row.get("mc")
        require(re.fullmatch(r"[0-9]{8}", code) and code not in sites and isinstance(label, str)
                and label.strip() and label == label.strip() and label not in sites.values()
                and row.get("sjgs") == "正常" and ((code, label) == head or row.get("sjdw") == head[1]),
                code="ACCOUNT_PLATFORM_MISMATCH")
        sites[code] = label
    require(sites.get(head[0]) == head[1], code="ACCOUNT_PLATFORM_MISMATCH")
    return sites


def _parts(value):
    require(isinstance(value, str))
    # The table may end in <br>. Do not independently discard blanks in the middle of the paired columns.
    values = [part.strip() for part in re.split(r"<br\s*/?>", value, flags=re.I)]
    if not values[-1]:
        values.pop()
    require(values and all(v and not re.search("[<>、]", v) for v in values))
    return values


def notifications(row):
    codes = _parts(row.get("recv_site_nm_arr"))
    names = _parts(row.get("recv_site_id"))
    require(len(codes) == len(names) == len(set(codes)))
    return list(zip(codes, names))


def _member(code, name, sites):
    require(re.fullmatch("[0-9]{8}", code) and isinstance(name, str) and name.strip() == name and name)
    if code in sites or name in sites.values():
        require(sites.get(code) == name, code="ACCOUNT_PLATFORM_MISMATCH")
        return True
    return False


def _checked_rows(rows, query, sites, name, *, combined=False):
    seen, result = set(), []
    for row in rows:
        require(isinstance(row, dict))
        key, stamp, number = row.get("prob_main_id"), row.get("created_time"), row.get("ship_no")
        require(type(key) in (int, str) and re.fullmatch(r"[1-9][0-9]{0,19}", str(key)) and str(key) not in seen
                and isinstance(number, str) and re.fullmatch("[0-9]{9}|[0-9]{12}", number)
                and isinstance(stamp, str) and "/" not in stamp)
        seen.add(str(key))
        require(query["date_from"] <= problem_day(stamp) <= query["date_to"])
        if name == YUNDA_PROBLEM_PUBLISHED:
            # This separate menu only exposes the publishing name. The directory must be one-to-one.
            require(row.get("site_id") in sites.values(), code="ACCOUNT_PLATFORM_MISMATCH")
            if "site_id_bm" in row:
                require(_member(str(row["site_id_bm"]), row["site_id"], sites), code="ACCOUNT_PLATFORM_MISMATCH")
            result.append(row)
            continue
        sent = _member(str(row.get("site_id_bm")), row.get("site_id"), sites)
        targets = notifications(row)
        received = [_member(code, label, sites) for code, label in targets]
        require(sent or any(received), code="ACCOUNT_PLATFORM_MISMATCH")
        belongs = (name != YUNDA_PROBLEM_RECEIVED or any(received)) and (name != YUNDA_PROBLEM_REPORTED or sent)
        if combined and not belongs:
            continue
        require(belongs, code="ACCOUNT_PLATFORM_MISMATCH")
        result.append({**row, "recv_site_nm_arr": "、".join(code for code, _ in targets),
                       "recv_site_id": "、".join(label for _, label in targets)})
    return result


def read(reader, spec, query, fetch):
    sites = _directory(reader)
    rows, total = fetch(spec.payload(query, reader.scope))
    if "waybill_no" in query:
        # The search box disables dates and direction. Never send a fabricated combined filter.
        search = REPORTS[spec.name]
        number = query["waybill_no"]
        matches = search.select(rows, total, number, query["date_from"], query["date_to"])
        rows = _checked_rows(matches, query, sites, spec.name, combined=True)
        if spec.name in _DIRECTIONS or spec.name == YUNDA_PROBLEM_PUBLISHED:
            period = {k: query[k] for k in ("date_from", "date_to")}
            fields = spec.payload({**period, "page": 1}, reader.scope)
            directed, count = fetch({**fields, "rows": search.limit})
            require(count == len(directed) and count <= search.limit)
            original = _checked_rows(directed, query, sites, spec.name)
            confirmed = intersect_problems(matches, number, original, count, search.limit)
            # Do not interpret a lost row on either side as an empty intersection.
            require({str(row["prob_main_id"]) for row in rows} == {str(row["prob_main_id"]) for row in confirmed})
            displayed = {str(row["prob_main_id"]): row for row in original}
            require(all(all(row.get(k) == displayed[str(row["prob_main_id"])].get(k) for k, _ in spec.columns)
                        for row in rows))
        first = (query["page"] - 1) * spec.size
        rows, total = rows[first:first + spec.size], len(rows)
    else:
        rows = _checked_rows(rows, query, sites, spec.name)
    require(reader.identity() == reader.scope, code="AUTH_REQUIRED")
    return table(query, spec.columns, rows, total, size=spec.size)
