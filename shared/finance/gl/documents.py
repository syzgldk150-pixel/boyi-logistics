"""Book-bound voucher originals. Bytes are transported separately from ledger data."""
from __future__ import annotations

import json
from collections import Counter

from shared.finance.books import denied, positive
from shared.finance.db import fetchall, fetchone, json_text
from shared.finance.driver_finance import PAYMENT_TABLES
from shared.finance.errors import FinanceError, FinanceNotFoundError, FinanceValidationError
from shared.finance.gl.vouchers import line_view
from shared.finance.models import expected_revision, DIMENSIONS

_SNAPSHOT = ("line_no", "account_code", "summary", "debit", "credit", "party_id", "project_id", "source_line_id", *DIMENSIONS)
_RESTRICTED = {"asset", "payroll"}


def _snapshot(line):
    return {k: line.get(k) for k in _SNAPSHOT}


def _decode(value):
    return json.loads(value) if isinstance(value, (str, bytes)) else value


def _check_revision(actual, required):
    if expected_revision(required) != actual:
        raise FinanceError("STALE_REVISION", "凭证或附件已变更，请刷新后核对。", http_status=409)


def _permission(c, repo):
    if not repo.book_id or not repo.principal:
        denied()
    if repo.principal.is_super_admin:
        return True, True
    c.execute("SELECT role_code,can_payroll FROM finance_book_members WHERE book_id=%s AND user_id=%s",
              (repo.book_id, repo.principal.actor_id))
    member = fetchone(c)
    if not member:
        denied()
    accountant = member["role_code"] == "accountant"
    return accountant, accountant or bool(member["can_payroll"])


def _context(c, repo, vid, *, write=False, revision=None, rebind=False):
    can_edit, restricted = _permission(c, repo)
    voucher = repo._voucher_row(c, vid, lock="FOR UPDATE" if write else "")
    if voucher["voucher_type"] in _RESTRICTED and not restricted:
        denied()
    c.execute("SELECT archived FROM finance_books WHERE id=%s", (c.book_id,))
    archived = fetchone(c)["archived"]
    c.execute("SELECT status FROM finance_periods WHERE period_month=%s", (voucher["period_month"],))
    period = fetchone(c)
    locked = bool(period and period["status"] != "open")
    reason = ""
    if archived:
        reason = "账套已归档，仅可查阅。"
    elif locked:
        reason = "该期间已结账，仅可查阅。"
    elif voucher["status"] not in ("draft", "submitted"):
        reason = "凭证已作废或删除，仅可查阅。"
    elif not can_edit:
        reason = "当前岗位仅可查阅。"
    if write:
        if reason:
            raise FinanceError("VOUCHER_DOCUMENT_READ_ONLY", reason, http_status=403)
        if rebind and voucher["reviewed_at"]:
            raise FinanceError("SCAN_REVIEWED", "已审核凭证只能追加原件，不能更改已有对应关系。")
        _check_revision(voucher["revision"], revision)
    return voucher, reason


def _target_line(c, repo, vid, line_no):
    if line_no is None:
        return None
    if type(line_no) is not int:
        raise FinanceValidationError("请选择有效分录。")
    number = positive(line_no)
    lines = [line for line in repo._voucher_lines(c, vid) if line["line_no"] == number]
    if len(lines) != 1:
        raise FinanceValidationError("所选分录不在这张凭证中。")
    return json_text(_snapshot(lines[0]))


def _evidence(c, links, wanted):
    """One read per kind. List queries never transfer the original base64 images."""
    rows = {}
    for group, kinds in (("cash", ("cash",)), ("delivery", ("delivery", "delivery_clear")),
                         ("adjustment", ("adjustment",)), ("pickup", ("pickup", "pickup_cost")),
                         ("xinxiang", ("xinxiang",))):
        ids = sorted({link["source_id"] for link in links if link["kind"] in kinds
                      and (not wanted or wanted == f"source-{link['id']}")})
        if not ids:
            continue
        marks = ",".join(["%s"] * len(ids))
        if group == "cash":
            photo = "JSON_UNQUOTE(JSON_EXTRACT(payload,'$.attachment'))"
            has_image = "JSON_TYPE(JSON_EXTRACT(payload,'$.attachment'))='STRING'"
            field = f"IF({has_image},{photo},NULL)" if wanted else f"({has_image} AND LENGTH({photo})>0)"
            c.execute(f"SELECT id,revision,{field} attachment FROM finance_cash_registrations "
                      f"WHERE returned='' AND id IN ({marks})", tuple(ids))
        elif group == "xinxiang":
            c.execute(
                "SELECT p.id,p.voucher_id,p.statement_id,x.date_from,x.date_to,"
                "JSON_UNQUOTE(JSON_EXTRACT(p.snapshot,'$.mode')) AS mode,"
                "JSON_EXTRACT(p.snapshot,'$.total') AS amounts "
                "FROM finance_xinxiang_postings p JOIN finance_xinxiang_statements x "
                f"ON x.book_id=p.book_id AND x.id=p.statement_id WHERE p.id IN ({marks})", tuple(ids),
            )
        elif group == "pickup":
            c.execute(f"SELECT id,revision,attachment FROM finance_driver_pickup_payments WHERE id IN ({marks})", tuple(ids))
        else:
            field = "p.attachment" if wanted else "LENGTH(p.attachment)>0"
            c.execute(f"SELECT d.id,d.revision,{field} attachment FROM {PAYMENT_TABLES[group]} d "
                      "JOIN finance_driver_payments p ON p.source_id=d.id AND p.book_id=d.book_id AND p.kind=%s "
                      f"WHERE d.book_id=%s AND d.id IN ({marks})", (group, c.book_id, *ids))
        for row in fetchall(c):
            for kind in kinds:
                rows[kind, row["id"]] = row
    return rows


_SCAN_LABELS = {"cash": "出纳原件", "order": "开单原件", "statement": "当前结算单原件", "pickup": "接货费用原件",
                "payroll": "工资表原件", "asset": "资产卡片原件"}


def _business_scans(c, vid, links, voucher_type):
    """Follow explicit, book-bound source ids. Card and payroll scans require the restricted voucher check."""
    if voucher_type in _RESTRICTED:
        if voucher_type == "asset":
            c.execute("SELECT p.* FROM finance_asset_changes a JOIN finance_scan_pages p ON p.asset_id=a.asset_id "
                      "WHERE a.voucher_id=%s ORDER BY p.position_no,p.id", (vid,))
        else:
            c.execute("SELECT p.* FROM finance_payrolls t JOIN finance_scan_pages p ON p.payroll_id=t.id "
                      "WHERE t.payment_voucher_id=%s ORDER BY p.position_no,p.id", (vid,))
        return {None: fetchall(c)}
    if not links:
        return {}
    kinds = {s["kind"] for s in links}
    result = {}

    def read(joins):
        c.execute("SELECT s.id AS link_id,p.* FROM finance_voucher_sources s " + joins +
                  " WHERE s.book_id=%s AND s.voucher_id=%s AND s.active=1 ORDER BY s.line_no,p.position_no,p.id",
                  (c.book_id, vid))
        for page in fetchall(c):
            result.setdefault(page.pop("link_id"), []).append(page)

    if kinds & {"cost", "revenue", "cost_delta", "revenue_delta"}:
        order = ("LEFT JOIN finance_order_adjustments d ON s.kind IN ('cost_delta','revenue_delta') AND d.id=s.source_id "
                 "JOIN finance_business_orders o ON o.book_id=s.book_id AND "
                 "(s.kind IN ('revenue','cost') AND o.id=s.source_id OR o.id=d.order_id) ")
        read(order + "JOIN finance_business_orders t ON t.book_id=o.book_id AND (t.id=o.id OR t.merged_into=o.id) "
             "JOIN finance_scan_pages p ON p.order_id=t.id")
        if kinds & {"revenue", "revenue_delta"}:
            read(order + "JOIN finance_order_prices t ON t.active_order=o.id AND s.kind IN ('revenue','revenue_delta') "
                 "JOIN finance_scan_pages p ON p.statement_id=t.statement_id")
    if "cash" in kinds:
        read("JOIN finance_scan_pages p ON s.kind='cash' AND p.registration_id=s.source_id")
    if kinds & {"pickup", "pickup_cost"}:
        read("JOIN finance_driver_pickup_payments m ON s.kind IN ('pickup','pickup_cost') AND m.id=s.source_id "
             "JOIN finance_driver_pickups t ON t.settlement_id=m.settlement_id "
             "JOIN finance_scan_pages p ON p.pickup_id=t.id")
    return result


def _sources(c, vid, lines, *, voucher_type, allow_lines, wanted=None):
    """Read active source links, never infer ownership from a similar amount, name or tracking number."""
    c.execute("SELECT id,kind,source_id,source_revision,line_no FROM finance_voucher_sources "
              "WHERE book_id=%s AND voucher_id=%s AND active=1 ORDER BY line_no,id", (c.book_id, vid))
    links = fetchall(c)
    evidence = _evidence(c, links, wanted)
    originals = _business_scans(c, vid, links, voucher_type)
    starts = Counter(link["line_no"] for link in links)
    results = []
    line_numbers = {row["line_no"] for row in lines}

    def append(key, label, data=None, *, text=None, issue=None, ref=None):
        entry = {"key": key, "label": label, "lines": span}
        if issue:
            entry["issue"] = issue
        elif text:
            entry["reference"] = text
        elif data or ref:
            entry["available"] = True
            if wanted == key:
                entry["content"] = data
                entry["line_file"] = ref
        else:
            return
        results.append(entry)

    scan_entries = {}

    def add_page(page, prefix, scope):
        # A single statement may back several tickets of this voucher. Count each file only once.
        if page["id"] in scan_entries:
            existing = scan_entries[page["id"]]
            existing["lines"] = sorted(set(existing["lines"]) | set(scope))
            return
        file_key = f"{prefix}-page-{page['id']}"
        if wanted and wanted != file_key:
            return
        entry = {"key": file_key, "label": _SCAN_LABELS[page["area"]] + " · " + page["file_name"],
                 "lines": scope, "available": True, "mime_type": page["mime_type"], "pages": page["pages"]}
        if wanted == file_key:
            entry.update({k: page[k] for k in ("file_size", "file_name", "nas_path", "content_sha256")},
                         from_inbox=True)
        results.append(entry)
        scan_entries[page["id"]] = entry

    for page in originals.get(None, []):
        add_page(page, "source-card", [])

    for ix, link in enumerate(links):
        kind, source_id, revision = link["kind"], link["source_id"], link["source_revision"]
        start = link["line_no"]
        stop = links[ix + 1]["line_no"] if ix + 1 < len(links) else len(lines) + 1
        span = list(range(start, stop)) if 1 <= start < stop <= len(lines) + 1 else []
        if not set(span) <= line_numbers or starts[start] > 1:
            span = []
        key = "source-" + str(link["id"])
        if wanted and not (wanted == key or wanted.startswith(key + "-")):
            continue
        for page in originals.get(link["id"], []):
            add_page(page, key, span)
        row = evidence.get((kind, source_id))
        if kind == "cash":
            if row and row["revision"] == revision:
                append(key, "出纳登记凭据", row["attachment"])
            else:
                append(key, "出纳登记凭据", issue="来源已变更，请核对。")
        elif kind == "xinxiang":
            if row and row["voucher_id"] == vid:
                totals = _decode(row["amounts"])
                name = "应收调整" if row["mode"] == "delta" else "应收"
                append(key, f"新湘结账单 #{row['statement_id']}",
                       text=f"{row['date_from']} 至 {row['date_to']} · 本次 {totals['orders']} 票 · {name} {totals['total']} 元")
            else:
                append(key, "新湘结账单", issue="来源与凭证不符，请核对导入记录。")
        elif kind in ("delivery", "delivery_clear", "adjustment"):
            if row and row["attachment"]:
                append(key, "司机补差凭据" if kind == "adjustment" else "司机付款凭据", row["attachment"],
                       issue="来源已变更，请在付款记录核对。" if row["revision"] != revision else None)
        elif kind in ("pickup", "pickup_cost"):
            if row and row["attachment"]:
                append(key, "接货付款凭据", text=row["attachment"],
                       issue="来源已变更，请核对。" if row["revision"] != revision else None)
        elif allow_lines and kind in ("revenue", "cost"):
            c.execute("SELECT o.revision,l.original FROM finance_business_links l JOIN finance_business_orders o "
                      "ON o.id=l.order_id WHERE o.book_id=%s AND o.id=%s AND l.source_key LIKE 'line::%%' "
                      "ORDER BY l.source_key", (c.book_id, source_id))
            for origin in fetchall(c):
                original = _decode(origin["original"])
                line_id = original.get("id") if isinstance(original, dict) else None
                if type(line_id) is not int or origin["revision"] != revision:
                    append(key, "专线运单", issue="专线来源已变更，请核对。")
                    continue
                c.execute("SELECT l.own_no FROM line_waybills l JOIN line_waybill_archives a ON a.line_id=l.id "
                          "WHERE l.id=%s AND l.own_no=%s", (line_id, original.get("own_no")))
                archived = fetchone(c)
                if archived:
                    for variant, title in (("original", "原图"), ("scan", "扫描图")):
                        append(f"{key}-{line_id}-{variant}", f"专线{title} · {archived['own_no']}", ref=(line_id, variant))
    if allow_lines:
        # Historical direct imports have an explicit voucher_id on the original line ticket.
        span = []
        c.execute("SELECT l.id,l.own_no FROM line_waybills l JOIN line_waybill_archives a ON a.line_id=l.id "
                  "JOIN finance_vouchers v ON v.id=l.voucher_id WHERE v.id=%s", (vid,))
        for row in fetchall(c):
            for variant, title in (("original", "原图"), ("scan", "扫描图")):
                append(f"line-{row['id']}-{variant}", f"专线{title} · {row['own_no']}", ref=(row["id"], variant))
    return results


class VoucherDocumentsMixin:
    def _scan_counts(self, c, rows):
        if not self.book_id or not self.principal or not rows:
            return {}
        _, restricted = _permission(c, self)
        ids = [r["id"] for r in rows if restricted or r["voucher_type"] not in _RESTRICTED]
        counts = dict.fromkeys(ids, 0)
        for start in range(0, len(ids), 500):
            chunk = ids[start:start + 500]
            c.execute("SELECT voucher_id, COUNT(*) AS total FROM finance_voucher_scans WHERE voucher_id IN ("
                      + ",".join(["%s"] * len(chunk)) + ") GROUP BY voucher_id", tuple(chunk))
            counts.update((r["voucher_id"], r["total"]) for r in fetchall(c))
        return counts

    def voucher_documents(self, voucher_id, *, allow_lines=False):
        vid = positive(voucher_id)

        def read(c):
            voucher, reason = _context(c, self, vid)
            lines = self._voucher_lines(c, vid)
            by_no = {line["line_no"]: line for line in lines}
            c.execute("SELECT s.id,s.line_no,s.line_snapshot,s.file_name,s.mime_type,s.file_size,s.created_by,s.created_at,"
                      "s.revision,p.pages,p.transform_json FROM finance_voucher_scans s LEFT JOIN finance_scan_pages p "
                      "ON p.voucher_scan_id=s.id WHERE s.voucher_id=%s ORDER BY s.id", (vid,))
            scans = fetchall(c)
            for scan in scans:
                stored = _decode(scan.pop("line_snapshot"))
                scan["transform"]=_decode(scan.pop("transform_json"))
                number = scan["line_no"]
                scan["created_at"] = scan["created_at"].strftime("%Y-%m-%d %H:%M")
                scan["needs_review"] = bool(number and (number not in by_no or
                                             json_text(stored) != json_text(_snapshot(by_no[number]))))
                if scan["needs_review"]:
                    scan["previous"] = {k: stored.get(k) for k in ("summary", "account_code", "debit", "credit")}
            return {"voucher_id": vid, "voucher_no": voucher["voucher_no"], "revision": voucher["revision"],
                    "paper_count": voucher["attachment_count"], "can_upload": not reason,
                    "can_rebind": not reason and not voucher["reviewed_at"], "read_only_reason": reason,
                    "lines": [line_view(line) for line in lines], "scans": scans,
                    "sources": _sources(c, vid, lines, voucher_type=voucher["voucher_type"], allow_lines=allow_lines)}
        return self._read(read)

    def voucher_document_file(self, voucher_id, key, *, allow_lines=False):
        vid = positive(voucher_id)

        def read(c):
            voucher, _ = _context(c, self, vid)
            if key.startswith("scan-"):
                c.execute("SELECT s.nas_path,s.content_sha256,s.file_size,s.mime_type,s.file_name,p.id AS from_inbox "
                          "FROM finance_voucher_scans s LEFT JOIN finance_scan_pages p ON p.voucher_scan_id=s.id "
                          "WHERE s.voucher_id=%s AND s.id=%s", (vid,positive(key[5:])))
                item = fetchone(c)
                if item:
                    return item
            elif key.startswith(("source-", "line-")):
                sources = _sources(c, vid, self._voucher_lines(c, vid), voucher_type=voucher["voucher_type"],
                                   allow_lines=allow_lines, wanted=key)
                for source in sources:
                    if source["key"] == key and source.get("available"):
                        return source
            raise FinanceNotFoundError("未找到附件或无权查阅。")
        return self._read(read)

    def check_document_upload(self, vid, revision, line_no):
        with self._transaction(write=True) as c:
            _context(c, self, positive(vid), write=True, revision=revision)
            _target_line(c, self, vid, line_no)

    def attach_document(self, vid, data, *, actor, request_id):
        vid = positive(vid)

        def work(c):
            _context(c, self, vid, write=True, revision=data.get("expected_revision"))
            snapshot = _target_line(c, self, vid, data.get("line_no"))
            c.execute("SELECT id,line_no FROM finance_voucher_scans WHERE voucher_id=%s AND content_sha256=%s",
                      (vid, data["content_sha256"]))
            existing = fetchone(c)
            if existing:
                if existing["line_no"] != data.get("line_no"):
                    raise FinanceError("DUPLICATE_SCAN", "原件已存在，请在原记录重新指定分录。", http_status=409)
                return {"id": existing["id"], "duplicate": True}
            c.execute("INSERT INTO finance_voucher_scans (voucher_id,line_no,line_snapshot,file_name,mime_type,file_size,"
                      "content_sha256,nas_path,created_by_id,created_by) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                      (vid, data.get("line_no"), snapshot, data["file_name"], data["mime_type"], data["file_size"],
                       data["content_sha256"], data["nas_path"], actor.actor_id, actor.label))
            return {"id": c.lastrowid, "line_no": data.get("line_no"), "duplicate": False}
        return self._write(request_id=request_id, action="voucher.scan.add", target_type="voucher",
                           target_id=vid, payload=data, actor=actor, work=work)

    def rebind_document(self, vid, data, *, actor, request_id):
        if set(data) != {"scan_id", "expected_revision", "scan_revision", "line_no"}:
            raise FinanceValidationError("请核对原件、凭证版本和对应分录。")
        vid, scan_id = positive(vid), positive(data.get("scan_id"))

        def work(c):
            _context(c, self, vid, write=True, revision=data.get("expected_revision"), rebind=True)
            snapshot = _target_line(c, self, vid, data.get("line_no"))
            c.execute("SELECT revision,line_no FROM finance_voucher_scans WHERE id=%s AND voucher_id=%s FOR UPDATE",
                      (scan_id, vid))
            scan = fetchone(c)
            if not scan:
                raise FinanceNotFoundError("未找到原件。")
            _check_revision(scan["revision"], data.get("scan_revision"))
            c.execute("UPDATE finance_voucher_scans SET line_no=%s,line_snapshot=%s,revision=revision+1 "
                      "WHERE id=%s AND voucher_id=%s", (data.get("line_no"), snapshot, scan_id, vid))
            return {"id": scan_id, "previous_line": scan["line_no"], "line_no": data.get("line_no")}
        return self._write(request_id=request_id, action="voucher.scan.rebind", target_type="voucher",
                           target_id=vid, payload=data, actor=actor, work=work)
