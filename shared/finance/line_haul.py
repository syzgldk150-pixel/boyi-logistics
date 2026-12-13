"""Explicit, idempotent import of a reviewed Changsha ticket into the existing ledger."""

from decimal import Decimal
from collections import defaultdict
import hashlib
import json

from shared.finance.db import fetchone, fetchall
from shared.finance.models import parse_date
from shared.finance.errors import FinanceError, FinanceValidationError
from shared.finance.gl.vouchers import parse_voucher
from shared.finance.rules.doc_rules import is_cancelled, waybill_fingerprint


class LineHaulMixin:
    def import_line_ticket(self, payload, *, request_id, actor):
        keys = {"id", "revision", "receipt", "income", "cost", "settlement", "ledger"}
        if not isinstance(payload, dict) or set(payload) - keys or payload.get("ledger") != "current":
            raise FinanceValidationError("请明确选择当前账簿。")
        line_id = payload.get("id")
        if type(line_id) is not int or line_id <= 0 or type(payload.get("revision")) is not int:
            raise FinanceValidationError("请选择有效的专线运单。")

        def work(cursor):
            settings = self._load_settings(cursor, lock="FOR SHARE")
            if not settings["start_month"]:
                raise FinanceValidationError("当前总账尚未启用，请先确认启用月。")
            cursor.execute("SELECT * FROM line_waybills WHERE id=%s FOR UPDATE", (line_id,))
            row = fetchone(cursor)
            if not row or not row["confirmed"] or row["revision"] != payload["revision"]:
                raise FinanceError("LINE_STALE", "运单信息已变更或收支未确认，请刷新。")
            if row["voucher_id"]:
                cursor.execute("SELECT status FROM finance_vouchers WHERE id=%s FOR UPDATE", (row["voucher_id"],))
                previous = fetchone(cursor)
                if previous and previous["status"] != "deleted":
                    raise FinanceError("LINE_IMPORTED", "该票已导入账簿，请核对原凭证。")
            if row["boyi_id"]:
                cursor.execute(
                    "SELECT * FROM boyi_waybills WHERE id=%s AND source='manual' FOR SHARE", (row["boyi_id"],)
                )
                boyi = fetchone(cursor)
                if not boyi or is_cancelled(boyi) or boyi["linked_platform"]:
                    raise FinanceError("LINE_INELIGIBLE", "关联的博益单已作废、改走平台或不存在。")
                cursor.execute(
                    "SELECT status,total_amount,fingerprint FROM finance_doc_postings WHERE doc_type='boyi_waybill' AND doc_id=%s FOR SHARE",
                    (row["boyi_id"],),
                )
                posted = fetchone(cursor)
                if (
                    not posted
                    or posted["status"] not in ("posted", "zero")
                    or posted["total_amount"] != row["revenue"]
                    or posted["fingerprint"] != waybill_fingerprint(boyi)
                ):
                    raise FinanceError("LINE_REVIEW_BOYI", "请先在开单确认核对博益单，收入一致后仅导入专线成本。")
            lines = []

            def pair(amount, label, debit, credit):
                if amount is None or amount < 0:
                    raise FinanceValidationError("请先核实收支。")
                if amount == 0:
                    return
                if not payload.get(debit) or not payload.get(credit) or payload[debit] == payload[credit]:
                    raise FinanceValidationError("请选择不同的借贷科目。")
                for side, field in (("debit", debit), ("credit", credit)):
                    code = payload[field]
                    if not isinstance(code, str):
                        raise FinanceValidationError("请选择有效科目。")
                    cursor.execute(
                        "SELECT account_type FROM finance_accounts WHERE code=%s AND is_group=0 AND is_active=1 FOR SHARE",
                        (code,),
                    )
                    account = fetchone(cursor)
                    allowed = {
                        "receipt": ("cash", "bank", "fund", "receivable"),
                        "income": ("income",),
                        "cost": ("expense", "cost"),
                        "settlement": ("cash", "bank", "fund", "payable"),
                    }
                    if not account or account["account_type"] not in allowed[field]:
                        raise FinanceValidationError("科目类型不匹配，请重新选择。")
                    lines.append(
                        {
                            "summary": label + " " + row["own_no"],
                            "waybill_no": row["own_no"],
                            "account_code": code,
                            side: format(Decimal(amount), "f"),
                        }
                    )

            if not row["boyi_id"]:
                pair(row["revenue"], "专线运费", "receipt", "income")
            pair(row["cost"], "专线中转费", "cost", "settlement")
            if not lines:
                raise FinanceValidationError("本票没有需要生成凭证的非零金额。")
            voucher = parse_voucher(
                {"posting_date": str(row["open_date"]), "summary": "长沙专线 " + row["own_no"], "lines": lines}
            )
            self._require_not_before_start(cursor, voucher)
            self._lock_open_period(cursor, voucher["period_month"])
            self._require_known_accounts(cursor, voucher)
            vid = self._insert_draft(cursor, voucher, request_id, actor)
            cursor.execute("UPDATE line_waybills SET voucher_id=%s,revision=revision+1 WHERE id=%s", (vid, line_id))
            return {"id": line_id, "voucher_id": vid, "status": "draft"}

        return self._write(
            request_id=request_id,
            action="line_waybill.import",
            target_type="line_waybill",
            target_id=line_id,
            payload=payload,
            actor=actor,
            work=work,
        )

    @staticmethod
    def _day_review(cursor, day, *, lock=False):
        # One row per Boyi order, even if it also has a paper original or several deductions.
        cursor.execute(
            "SELECT b.id,b.waybill_no,b.open_date,b.payment_method,b.freight_fee,b.transfer_fee,b.sender_name,"
            "b.sender_phone,b.status,b.linked_platform,b.linked_waybill_no,"
            "p.status posting,p.total_amount,p.fingerprint income_hash,r.revision,r.fingerprint cost_hash,r.confirmed_cost,"
            "r.selected_lines FROM boyi_waybills b LEFT JOIN finance_doc_postings p ON p.doc_type='boyi_waybill' AND p.doc_id=b.id "
            "LEFT JOIN finance_line_charge_reviews r ON r.boyi_id=b.id WHERE b.open_date=%s AND b.source='manual' ORDER BY b.id"
            + (" FOR UPDATE" if lock else ""),
            (day,),
        )
        orders = {b["id"]: b for b in fetchall(cursor) if not is_cancelled(b)}
        cursor.execute(
            "SELECT l.id,l.boyi_id,l.own_no,l.confirmed,l.revenue,l.cost FROM line_waybills l "
            "LEFT JOIN boyi_waybills b ON b.id=l.boyi_id AND b.source='manual' WHERE l.open_date=%s "
            "AND (l.boyi_id IS NULL OR (b.id IS NOT NULL AND COALESCE(b.linked_platform,'')='' AND b.status<>'cancelled')) ORDER BY l.id",
            (day,),
        )
        records = []
        for line in fetchall(cursor):
            if line["boyi_id"]:
                orders.pop(line["boyi_id"], None)
            records.append(
                {
                    "channel": "长沙专线",
                    "own_no": line["own_no"],
                    "number": "",
                    "revenue": str(line["revenue"]) if line["confirmed"] else None,
                    "cost": str(line["cost"]) if line["confirmed"] else None,
                }
            )
        cursor.execute(
            "SELECT b.id, f.id line_id,f.business_date,f.amount,f.item_l1,f.item_l2,f.row_sha256,s.display_name,"
            "(SELECT COUNT(*) FROM boyi_waybills x WHERE x.source='manual' AND x.status<>'cancelled' "
            "AND x.linked_platform=b.linked_platform AND x.linked_waybill_no=b.linked_waybill_no) matches_count "
            "FROM boyi_waybills b JOIN finance_source_lines f ON f.waybill_no COLLATE utf8mb4_unicode_ci=b.linked_waybill_no COLLATE utf8mb4_unicode_ci "
            "JOIN finance_sources s ON s.id=f.source_id AND BINARY s.provider=BINARY b.linked_platform "
            "JOIN finance_source_batches t ON t.id=f.batch_id AND t.status='accepted' "
            "WHERE b.open_date=%s AND b.source='manual' AND b.linked_platform IN ('ronghui','yunda','best') "
            "AND b.linked_waybill_no<>'' AND BINARY f.waybill_no=BINARY b.linked_waybill_no AND f.is_active=1 ORDER BY b.id,f.id"
            + (" FOR SHARE" if lock else ""),
            (day,),
        )
        by_order = defaultdict(list)
        for charge in fetchall(cursor):
            by_order[charge["id"]].append(charge)
        for identity, b in orders.items():
            entries = by_order[identity]
            conflict = any(c["matches_count"] != 1 for c in entries)
            material = [
                b["linked_platform"],
                b["linked_waybill_no"],
                [(c["line_id"], c["row_sha256"]) for c in entries],
            ]
            digest = hashlib.sha256(json.dumps(material).encode()).hexdigest()
            cost_ok = bool(entries) and not conflict and digest == b["cost_hash"]
            posted = b["posting"] in ("posted", "zero") and b["income_hash"] == waybill_fingerprint(b)
            records.append(
                {
                    "id": identity,
                    "own_no": b["waybill_no"],
                    "number": b["linked_waybill_no"],
                    "channel": {"ronghui": "融辉", "yunda": "韵达", "best": "百世"}.get(
                        b["linked_platform"], "博益未分流"
                    ),
                    "revenue": str(b["total_amount"]) if posted else None,
                    "cost": str(b["confirmed_cost"]) if cost_ok else None,
                    "fingerprint": digest,
                    "revision": b["revision"] or 0,
                    "conflict": conflict,
                    "selected": json.loads(b["selected_lines"]) if cost_ok else [],
                    "charges": [
                        {
                            "id": c["line_id"],
                            "date": str(c["business_date"]),
                            "amount": str(c["amount"]),
                            "label": " · ".join(filter(None, (c["display_name"], c["item_l1"], c["item_l2"]))),
                        }
                        for c in entries
                    ],
                }
            )
        totals = {}
        for key in ("revenue", "cost"):
            amounts = [Decimal(r[key]) for r in records if r[key] is not None]
            totals[key] = str(sum(amounts)) if amounts else None
            totals[key + "_pending"] = len(records) - len(amounts)
        return {"rows": records, "date": day, **totals}

    def line_day_review(self, day):
        value = parse_date(day, "开单日").isoformat()
        return self._read(lambda cur: self._day_review(cur, value))

    def review_line_charges(self, payload, *, request_id, actor):
        day = parse_date(payload.get("date"), "开单日").isoformat()
        ids = payload.get("selected")
        if not isinstance(ids, list) or not ids or any(type(i) is not int for i in ids) or len(ids) != len(set(ids)):
            raise FinanceValidationError("请逐项勾选本票实际扣款和退款。")

        def work(cursor):
            rows = self._day_review(cursor, day, lock=True)["rows"]
            row = next((r for r in rows if r.get("id") and r["id"] == payload.get("id")), None)
            if (
                not row
                or row["conflict"]
                or row["revision"] != payload.get("revision")
                or row["fingerprint"] != payload.get("fingerprint")
            ):
                raise FinanceError("CHARGE_CHANGED", "单号匹配存在歧义或结算明细已变动，请刷新后重新核对。")
            charges = {c["id"]: Decimal(c["amount"]) for c in row["charges"]}
            if not set(ids) <= charges.keys():
                raise FinanceValidationError("所选明细不属于当前平台运单。")
            total = -sum(charges[i] for i in ids)
            cursor.execute(
                "INSERT INTO finance_line_charge_reviews(boyi_id,fingerprint,selected_lines,confirmed_cost,actor)"
                " VALUES (%s,%s,%s,%s,%s) ON DUPLICATE KEY UPDATE fingerprint=VALUES(fingerprint),"
                " selected_lines=VALUES(selected_lines),confirmed_cost=VALUES(confirmed_cost),actor=VALUES(actor),"
                " revision=revision+1,confirmed_at=NOW(6)",
                (row["id"], row["fingerprint"], json.dumps(ids), total, actor.label),
            )
            return {"id": row["id"], "cost": str(total), "selected": ids}

        return self._write(
            request_id=request_id,
            action="line_charge.review",
            target_type="boyi_waybill",
            target_id=payload.get("id"),
            payload=payload,
            actor=actor,
            work=work,
        )
