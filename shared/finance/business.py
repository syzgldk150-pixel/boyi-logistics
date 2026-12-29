"""Daily transport register. Source documents do not post to the general ledger."""

import json
import re
from decimal import Decimal

from shared.finance.books import denied, positive
from shared.finance.db import fetchall, fetchone, json_text, request_sha256
from shared.finance.errors import FinanceError, FinanceValidationError
from shared.finance.models import month_bounds, parse_amount, parse_date, parse_month
from shared.finance.rules.doc_rules import is_cancelled
from shared.finance.yunda_routes import require_ordinary

PLATFORMS = ("ronghui", "yunda", "best")
CHANNELS = (*PLATFORMS, "line", "pending")


def require(ok, message):
    if not ok:
        raise FinanceValidationError(message)


def confirmed_amount(value, label):
    require(value is not None and str(value).strip(), f"请填写{label}。")
    return parse_amount(value, label)


def source_differences(c, ids, *, lock=False):
    """Compare the original source of each linked ticket, including merged tickets."""
    changes = {}
    if not ids:
        return changes
    lock_sql = " FOR SHARE" if lock else ""
    for first in range(0, len(ids), 500):
        chunk = ids[first : first + 500]
        marks = ",".join(["%s"] * len(chunk))
        c.execute(
            f"SELECT order_id,source_key,original FROM finance_business_links WHERE order_id IN ({marks})"
            " AND (source_key LIKE 'boyi::%%' OR source_key LIKE 'line::%%')" + lock_sql,
            tuple(chunk),
        )
        links = fetchall(c)
        for origin, table, fields in (
            (
                "boyi",
                "boyi_waybills",
                "waybill_no,open_date,sender_name,freight_fee,transfer_fee,linked_platform,linked_waybill_no,status",
            ),
            (
                "line",
                "line_waybills",
                "own_no,boyi_id,open_date,destination,company,downstream,arrival,revenue,cost,voucher_id",
            ),
        ):
            targets = [(x, json.loads(x["original"])) for x in links if x["source_key"].startswith(origin + "::")]
            if not targets:
                continue
            keys = tuple(positive(old.get("id")) for _, old in targets)
            slots = ",".join(["%s"] * len(keys))
            c.execute(f"SELECT id,{fields} FROM {table} WHERE id IN ({slots})" + lock_sql, keys)
            current = {v["id"]: v for v in fetchall(c)}
            for link, old in targets:
                new = current.get(old["id"])
                changed = not new or any(json_text(new[k]) != json_text(old.get(k)) for k in fields.split(","))
                if not changed:
                    continue
                valid = new and not is_cancelled(new) and not new.get("voucher_id")
                editable = valid and all(
                    json_text(new[k]) == json_text(old.get(k))
                    for k in (
                        ("open_date", "waybill_no", "linked_platform", "linked_waybill_no")
                        if origin == "boyi"
                        else ("open_date", "own_no", "boyi_id")
                    )
                )
                update = None
                if editable:
                    update = dict(old, **new)
                    if origin == "boyi":
                        update.update(revenue=new["freight_fee"], cost=new["transfer_fee"], customer=new["sender_name"])
                changes.setdefault(link["order_id"], []).append((link["source_key"], update))
    return changes


def selected(c, order, *, lock=False):
    if order["channel"] not in PLATFORMS or not order["downstream"] or not order["provider_account"]:
        return []
    c.execute(
        "SELECT * FROM finance_order_charges WHERE book_id=%s AND provider=%s AND account=%s AND waybill=%s AND inactive=0 ORDER BY id"
        + (" FOR UPDATE" if lock else ""),
        (c.book_id, order["channel"], order["provider_account"], order["downstream"]),
    )
    return fetchall(c)


def fingerprint(rows):
    return request_sha256("charges", "v1", [(r["id"], r["revision"], r["amount"]) for r in rows])


def valid_cost(c, row):
    return row["cost"] is not None and (
        not row["charge_digest"] or row["charge_digest"] == fingerprint(selected(c, row))
    )


def owned(c, order_id, book, revision=None, *, allow_unassigned=False):
    c.execute("SELECT * FROM finance_business_orders WHERE id=%s FOR UPDATE", (positive(order_id),))
    row = fetchone(c)
    if not row or (row["book_id"] != book and not (allow_unassigned and row["book_id"] is None)):
        denied()
    if revision is not None and revision != row["revision"]:
        raise FinanceError("STALE_ORDER", "业务单已变更，请重新核对。")
    return row


def audit(c, row, actor, action):
    c.execute(
        "INSERT INTO finance_order_changes(order_id,actor,action,snapshot) VALUES(%s,%s,%s,%s)",
        (row["id"], actor.actor_id, action, json_text(row)),
    )


def posted(c, oid):
    c.execute(
        "SELECT kind,voucher_id FROM finance_voucher_sources WHERE kind IN ('revenue','cost') AND source_id=%s AND active=1",
        (oid,),
    )
    return {r["kind"]: r["voucher_id"] for r in fetchall(c)}


def no_pickup_allocations(c, oid):
    c.execute("SELECT id FROM finance_driver_pickup_allocations WHERE order_id=%s LIMIT 1 FOR UPDATE", (oid,))
    require(not c.fetchone(), "开单已分摊接货等发货费用，不可改派或合并。")


def register(c, data, actor, book_id):
    origin = data.get("origin", "paper")
    require(origin in ("paper", "boyi", "line", *PLATFORMS), "开单来源无效。")
    day = parse_date(data.get("open_date"), "开单日期")
    number = str(data.get("own_no") or "").strip()
    channel = data.get("channel") or (origin if origin in PLATFORMS else "pending")
    account = str(data.get("provider_account") or "").strip()
    down = str(data.get("downstream") or (number if origin in PLATFORMS else "")).strip()
    require(
        number and len(number) <= 100 and channel in CHANNELS and len(account) <= 120 and len(down) <= 128,
        "请检查开单渠道及单号。",
    )
    require(origin not in PLATFORMS or (origin == channel and account), "请明确平台和业务账号。")
    keys = [f"{origin}:{account if origin in PLATFORMS else ''}:{number}"]
    if origin in ("paper", "line"):
        keys.append("paper::" + number)
    if data.get("boyi_id"):
        keys.append("boyi-id:" + str(positive(data["boyi_id"])))
    if down and channel in PLATFORMS and account:
        keys.append(f"{channel}:{account}:{down}")
    keys = sorted(set(keys))
    require_ordinary(c, keys, register=True)
    binds = ",".join(["%s"] * len(keys))
    c.execute(f"SELECT source_key FROM finance_legacy_order_keys WHERE source_key IN ({binds}) LIMIT 1", tuple(keys))
    require(not c.fetchone(), "该来源已有历史记账记录，请先核对原账套。")
    c.execute(
        f"SELECT source_key,order_id,original FROM finance_business_links WHERE source_key IN ({binds}) FOR UPDATE",
        tuple(keys),
    )
    matches = fetchall(c)
    ids = {m["order_id"] for m in matches}
    require(len(ids) <= 1, "多个来源分别关联了不同业务，请先人工核对合并。")
    raw = json_text(data)
    if ids:
        oid = next(iter(ids))
        row = owned(c, oid, book_id)
        if row["dispatch_status"] in ("excluded", "merged"):
            require("link_revision" not in data, "已排除或合并的原单不能重新关联。")
            return {"id": oid, "duplicate": True, "state": row["dispatch_status"]}
        require(row["open_date"] == day, "同号不同开单日，请核实原单。")
        existing = {m["source_key"] for m in matches}
        if existing == set(keys) and any(json_text(json.loads(m["original"])) == raw for m in matches):
            return {"id": oid, "duplicate": True}
        require(data.get("link_revision") == row["revision"], "单号已存在，请在原业务中核对后关联，不能覆盖。")
        from shared.finance.order_review import has_workflow
        require(not posted(c, oid) and not has_workflow(c,row), "已有结算或入账记录，请先更正。")
        require(not row.get("confirmed_at"), "已核对的单据请使用匹配平台单或改单。")
        no_pickup_allocations(c, oid)
        require(origin == row["origin"] and number == row["own_no"], "请通过业务关联操作合并其他来源。")
        c.execute(
            "UPDATE finance_order_charges SET selected_order=NULL WHERE selected_order=%s AND book_id=%s",
            (oid, book_id),
        )
        audit(c, row, actor, "link")
        c.execute(
            "UPDATE finance_business_orders SET channel=%s,downstream=%s,provider_account=%s,revenue=NULL,cost=NULL,"
            "charge_digest=NULL,revision=revision+1 WHERE id=%s",
            (channel, down, account, oid),
        )
    else:
        require("link_revision" not in data, "待关联的原运单不存在。")
        c.execute(
            "INSERT INTO finance_business_orders(book_id,open_date,origin,own_no,channel,downstream,provider_account,customer,raw_json,created_by)"
            " VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (
                book_id,
                day,
                origin,
                number,
                channel,
                down,
                account,
                str(data.get("customer") or "")[:160],
                raw,
                actor.actor_id,
            ),
        )
        oid = c.lastrowid
        if any(data.get(k) not in (None, "") for k in ("settlement_type","quoted_price","order_note","carrier","company","price_basis")):
            from shared.finance.order_review import pricing, text
            mode,basis,quote = pricing({},data)
            c.execute("UPDATE finance_business_orders SET settlement_type=%s,price_basis=%s,quoted_price=%s,"
                      "order_note=%s,carrier=%s WHERE id=%s",
                      (mode,basis,quote,text(data.get("order_note"),"备注",500),
                       text(data.get("carrier") or (data.get("company") if channel=="line" else ""),"承运商",160),oid))
        existing = set()
    for key in keys:
        if key not in existing:
            c.execute(
                "INSERT INTO finance_business_links(source_key,order_id,original) VALUES(%s,%s,%s)", (key, oid, raw)
            )
    return {"id": oid, "duplicate": False}


def charge(c, data, batch):
    values = [str(data.get(k) or "").strip() for k in ("provider", "account", "waybill", "line_key", "label")]
    require(all(values) and values[0] in PLATFORMS, "请完整填写平台、业务账号、单号、流水标识和费用名称。")
    date = parse_date(data.get("business_date"), "扣款日")
    text = str(data.get("amount", "")).strip()
    require(text and text != "-", "费用金额缺失。")
    amount = parse_amount(text.removeprefix("-"), "扣款金额") * (-1 if text.startswith("-") else 1)
    provider, account, waybill, key, label = values
    if provider == "yunda":
        # The wallet detail uses an unsplit serial. Do not reapply it after a per-waybill match.
        from shared.finance.yunda_routes import routes
        routes(c, [f"yunda:{account}:{waybill}"], ensure=True)
        if ":" not in key:
            pattern = key.replace("!", "!!").replace("%", "!%").replace("_", "!_") + ":%"
            c.execute("SELECT id FROM finance_order_charges WHERE provider='yunda' AND account=%s "
                      "AND line_key LIKE %s ESCAPE '!' AND inactive=0 "
                      "AND JSON_UNQUOTE(JSON_EXTRACT(raw_json,'$.source'))='trade_bill_es' LIMIT 1 FOR UPDATE",
                      (account, pattern))
            require(not fetchone(c), "该交易已按运单匹配新湘实扣，不能重复归集整笔流水。")
    c.execute(
        "SELECT * FROM finance_order_charges WHERE provider=%s AND account=%s AND line_key=%s FOR UPDATE",
        (provider, account, key),
    )
    old = fetchone(c)
    if old:
        if old["book_id"] != c.book_id:
            denied()
        if (old["amount"], old["waybill"], old["business_date"], old["label"], bool(old["inactive"])) == (
            amount,
            waybill,
            date,
            label,
            bool(data.get("inactive")),
        ):
            return {"id": old["id"], "duplicate": True}
        require(not old["xinxiang_posting_id"], "该流水已在新湘结账单入账，请另录补扣或退款。")
        if provider == "yunda":
            require(json.loads(old["raw_json"]).get("source") != "trade_bill_es",
                    "该流水来自韵达逐票明细，请从新湘结账单重新拉取。")
        require(data.get("revision") == old["revision"], "相同流水有变动，请核实后更新。")
        c.execute("SELECT id FROM finance_voucher_sources WHERE kind='platform' AND active_id=%s FOR UPDATE",(old["id"],))
        require(not fetchone(c), "已结算扣款不可覆盖，请另录补费或退款。")
        if old["selected_order"]:
            row = owned(c, old["selected_order"], c.book_id)
            c.execute(
                "UPDATE finance_business_orders SET issue='费用明细发生变化',revision=revision+1 WHERE id=%s",
                (row["id"],),
            )
        c.execute(
            "UPDATE finance_order_charges SET amount=%s,label=%s,business_date=%s,waybill=%s,raw_json=%s,batch=%s,"
            "inactive=%s,revision=revision+1 WHERE id=%s",
            (amount, label, date, waybill, json_text(data), batch, bool(data.get("inactive")), old["id"]),
        )
        return {"id": old["id"]}
    c.execute(
        "INSERT INTO finance_order_charges(book_id,provider,account,waybill,line_key,label,business_date,amount,raw_json,batch)"
        " VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (c.book_id, *values, date, amount, json_text(data), batch),
    )
    return {"id": c.lastrowid, "duplicate": False}


def imported_workbook(c, action, digest):
    if not digest:
        return False
    require(isinstance(digest, str) and re.fullmatch("[0-9a-f]{64}", digest), "表格校验值无效。")
    c.execute(
        "SELECT 1 FROM finance_events WHERE target_type='workbook' AND target_id=%s AND action=%s LIMIT 1",
        (digest, "business." + action),
    )
    return bool(c.fetchone())


def order_details(c, rows, include_charges):
    """Load each order's associated records in batches; the caller has checked ownership."""
    by_id = {r["id"]: r for r in rows}
    for row in rows:
        row.update(links=[], charges=[], posted={}, pickup_allocations=[], pickup_cost=Decimal("0") if include_charges else None)
    for i in range(0, len(rows), 500):
        keys = tuple(r["id"] for r in rows[i : i + 500])
        marks = ",".join(["%s"] * len(keys))
        c.execute(
            f"SELECT order_id,source_key FROM finance_business_links WHERE order_id IN ({marks}) ORDER BY source_key",
            keys,
        )
        for link in fetchall(c):
            by_id[link["order_id"]]["links"].append(link["source_key"])
        c.execute(
            "SELECT source_id,kind,voucher_id FROM finance_voucher_sources WHERE book_id=%s AND active=1 "
            f"AND kind IN ('revenue','cost') AND source_id IN ({marks})",
            (c.book_id, *keys),
        )
        for source in fetchall(c):
            by_id[source["source_id"]]["posted"][source["kind"]] = source["voucher_id"]
        if not include_charges:
            continue
        c.execute(
            "SELECT a.order_id,a.amount,p.id AS pickup_id,p.fee_name,p.business_date,p.reference,p.allocated_at"
            " FROM finance_driver_pickup_allocations a JOIN finance_driver_pickups p ON p.id=a.pickup_id"
            f" WHERE a.order_id IN ({marks}) AND p.status IN ('confirmed','settled','paid') ORDER BY a.id",
            keys,
        )
        for allocation in fetchall(c):
            row = by_id[allocation["order_id"]]
            row["pickup_allocations"].append(allocation)
            row["pickup_cost"] += allocation["amount"]
        c.execute(
            "SELECT o.id AS order_key,f.* FROM finance_order_charges f JOIN finance_business_orders o "
            "ON f.book_id=o.book_id AND f.provider=o.channel AND f.account=o.provider_account AND f.waybill=o.downstream "
            f"WHERE f.book_id=%s AND f.inactive=0 AND o.id IN ({marks}) ORDER BY f.id",
            (c.book_id, *keys),
        )
        for fee in fetchall(c):
            key = fee.pop("order_key")
            by_id[key]["charges"].append(fee)


class BusinessMixin:
    def order_changes(self, order_id):
        def read(c):
            row = owned(c, order_id, self.book_id)
            c.execute(
                "SELECT actor,action,snapshot,created_at FROM finance_order_changes WHERE order_id=%s ORDER BY id DESC",
                (row["id"],),
            )
            result = []
            for change in fetchall(c):
                data = json.loads(change.pop("snapshot"))
                if data["book_id"] == self.book_id:
                    result.append(
                        dict(change, **{k: data.get(k) for k in ("revision", "own_no", "channel", "revenue", "cost",
                                                                "order_note", "change_reason", "quoted_price", "customer","source_alert","check_reason")})
                    )
            return json.loads(json_text(result))

        return self._read(read)

    def daily_orders(self, month, *, unassigned=False, excluded=False):
        start, end = month_bounds(parse_month(month))

        def read(c):
            condition = "book_id IS NULL" if unassigned else "book_id=%s"
            args = () if unassigned else (self.book_id,)
            condition += " AND dispatch_status='excluded'" if excluded else " AND dispatch_status IN ('confirmed','pending')"
            c.execute(
                f"SELECT * FROM finance_business_orders WHERE {condition} AND open_date BETWEEN %s AND %s ORDER BY open_date,id",
                (*args, start, end),
            )
            result = fetchall(c)
            changed = source_differences(c, [r["id"] for r in result])
            clerk = False
            if self.principal and not self.principal.is_super_admin:
                c.execute(
                    "SELECT role_code FROM finance_book_members WHERE book_id=%s AND user_id=%s",
                    (self.book_id, self.principal.actor_id),
                )
                clerk = fetchone(c)["role_code"] == "clerk"
            order_details(c, result, not (unassigned or clerk))
            if not unassigned:
                from shared.finance.order_review import enrich
                enrich(c,result,clerk=clerk)
            for row in result:
                row["raw"] = json.loads(row.pop("raw_json"))
                row["current_digest"] = fingerprint(row["charges"])
                if not (unassigned or clerk) and row["charge_digest"] and row["charge_digest"] != row["current_digest"]:
                    row["cost"] = None
                    row["issue"] = "费用已变更，需要重新核对"
                if row["source_alert"]:
                    row["issue"] = row["source_alert"]
                if row["id"] in changed:
                    row["issue"] = "原始运单已变更，请核对"
                    row["can_refresh"] = not row["posted"] and all(v for _, v in changed[row["id"]])
                if clerk:
                    row.update(cost=None, cost_basis=None, charge_digest=None, cost_mode=None, cost_party_id=None, posted={})
                    for key in ("cost", "transfer_fee", "cost_basis", "recorded_cost"):
                        row["raw"].pop(key,None)
                row["total_cost"] = None if None in (row["cost"], row["pickup_cost"]) else row["cost"] + row["pickup_cost"]
                row["margin"] = None if None in (row["revenue"], row["total_cost"]) else row["revenue"] - row["total_cost"]
            return json.loads(json_text(result))

        return self._read(read)

    def save_business(self, action, data, *, actor, request_id, allow_source_void=False):
        file_hash = data.get("file_hash") if action in ("orders", "charges") else None

        def work(c):
            if action in ("edit","dispatch","bind","unbind","exclude","remove","return","confirm","accrue","carrier","acknowledge"):
                from shared.finance.order_review import dispatch
                return dispatch(self,c,action,data,actor,allow_source_void=allow_source_void)
            if action in ("orders", "charges"):
                require(not imported_workbook(c, action, file_hash), "该文件已在本账套导入，请核对已有记录。")
                rows = data.get("rows") or [data]
                require(
                    isinstance(rows, list) and 0 < len(rows) <= 500 and all(isinstance(v, dict) for v in rows),
                    "每批最多导入 500 条。",
                )
                if any("link_revision" in v for v in rows) and self.capability == "orders" and not actor.is_super_admin:
                    c.execute(
                        "SELECT role_code FROM finance_book_members WHERE book_id=%s AND user_id=%s",
                        (self.book_id, actor.actor_id),
                    )
                    if fetchone(c)["role_code"] != "accountant":
                        denied()
                if data.get("unassigned") and not actor.is_super_admin and self.capability != "assign":
                    denied()
                for signature, mapping in data.get("templates", {}).items():
                    require(len(signature) == 64 and isinstance(mapping, dict), "表格映射无效。")
                    c.execute(
                        "INSERT INTO finance_import_templates(signature,mapping) VALUES(%s,%s) ON DUPLICATE KEY UPDATE mapping=VALUES(mapping)",
                        (signature, json_text(mapping)),
                    )
                if action == "orders":
                    require(
                        all(x.get("origin") not in ("boyi", "line") or x.get("link_revision") for x in rows),
                        "电子单和专线单请从原单归集。",
                    )
                if action == "orders" and not data.get("unassigned"):
                    start = self._load_settings(c)["start_month"]
                    for item in rows:
                        month = str(parse_date(item.get("open_date"), "开单日期"))[:7]
                        require(not start or month >= start, "开单早于账套启用月。")
                        require(not self._period_is_closed(c, month), "已结账月份不可新增开单。")
                result = []
                for item in rows:
                    if action=="charges":
                        result.append(charge(c,item,request_id))
                        continue
                    row=dict(item)
                    if row.get("origin") in PLATFORMS:
                        for key in ("revenue","freight_fee","quoted_price","price_basis","cost","transfer_fee","recorded_cost"):
                            row.pop(key,None)
                    scans=row.pop("scan_items",None)
                    require(not any(str(k).startswith("_") for k in row),"开单资料含有未知字段。")
                    current=register(c,row,actor,None if data.get("unassigned") else self.book_id)
                    if scans:
                        from shared.finance.scans import file_pages
                        require(not data.get("unassigned") and not current["duplicate"] and "link_revision" not in row,
                                "该票已有记录或未分配账套，请核对后在原运单补充附件。")
                        file_pages(c,self,actor,"order",current["id"],1,scans)
                    result.append(current)
                return {"rows": result, "duplicates": sum(bool(x.get("duplicate")) for x in result)}
            if action == "batch":
                items = data.get("items")
                require(isinstance(items, list) and 0 < len(items) <= 500, "请选择需确认的开单。")
                for item in items:
                    require(isinstance(item, dict), "请核对所选业务。")
                    row = owned(c, item.get("id"), self.book_id, positive(item.get("revision")))
                    self._lock_open_period(c, row["open_date"].isoformat()[:7])
                    require(
                        not row["source_alert"] and row["dispatch_status"] in ("pending","confirmed") and row["settlement_type"]=="spot" and
                        row["revenue"] is None and "revenue" not in posted(c, row["id"]),
                        "所选单据包含已确认收入，请刷新。",
                    )
                    require(not source_differences(c, [row["id"]], lock=True), "原始运单已变更，请先核实。")
                    amount = confirmed_amount(item.get("revenue"), "总运费")
                    audit(c, row, actor, "confirm_revenue")
                    c.execute(
                        "UPDATE finance_business_orders SET revenue=%s,dispatch_status='confirmed',"
                        "confirmed_at=COALESCE(confirmed_at,CURRENT_TIMESTAMP(6)),revision=revision+1 WHERE id=%s",
                        (amount, row["id"]),
                    )
                return {"count": len(items)}
            if action == "collect":
                day = parse_date(data.get("date"), "开单日期")
                target=None
                if data.get("current") is True:
                    target=self.book_id
                    start=self._load_settings(c)["start_month"]
                    require(not start or str(day)[:7]>=start, "开单早于账套启用月。")
                    self._lock_open_period(c,day.isoformat()[:7])
                return self._collect_day(c,day,actor,target=target)
            if action == "assignments":
                target = data.get("target")
                if target is not None:
                    target = positive(target)
                    if not actor.is_super_admin:
                        c.execute(
                            "SELECT user_id FROM finance_book_members WHERE book_id=%s AND user_id=%s AND can_assign=1 FOR SHARE",
                            (target, actor.actor_id),
                        )
                        if not c.fetchone():
                            denied()
                    c.execute("SELECT id FROM finance_books WHERE id=%s AND archived=0 FOR UPDATE", (target,))
                    require(fetchone(c), "请选择可用账套。")
                items = data.get("items")
                require(isinstance(items, list) and 0 < len(items) <= 500, "请选择待分配运单。")
                for item in items:
                    row = owned(c, item["id"], self.book_id, positive(item.get("revision")), allow_unassigned=True)
                    from shared.finance.order_review import has_workflow
                    require(not posted(c, row["id"]) and not has_workflow(c,row), "已记账或结算，请先在原账套更正。")
                    require(not row["customer_party_id"] and not row["cost_party_id"], "请先解除本账套的往来单位。")
                    c.execute("SELECT id FROM finance_business_orders WHERE merged_into=%s FOR UPDATE",(row["id"],))
                    require(not fetchone(c), "已匹配，请先解除平台绑定。")
                    no_pickup_allocations(c, row["id"])
                    if row["book_id"]:
                        c.execute("SELECT id FROM finance_scan_pages WHERE order_id=%s LIMIT 1",(row["id"],))
                        require(not c.fetchone(),"已归档原件不能改派到其他账套。")
                    for owner in {target, row["book_id"]} - {None}:
                        ledger = c.scoped(owner)
                        period = row["open_date"].isoformat()[:7]
                        ledger.execute("SELECT status FROM finance_periods WHERE period_month=%s", (period,))
                        require((fetchone(ledger) or {}).get("status") != "closed", "已结账月份不可改派。")
                        ledger.execute("SELECT start_month FROM finance_settings WHERE id=1")
                        start = fetchone(ledger)["start_month"]
                        require(not start or start <= period, "开单日期早于目标账套启用月。")
                    if target and row["book_id"] and row["channel"] in PLATFORMS:
                        c.execute(
                            "UPDATE finance_order_charges SET book_id=%s WHERE book_id=%s AND provider=%s AND account=%s AND waybill=%s",
                            (target, row["book_id"], row["channel"], row["provider_account"], row["downstream"]),
                        )
                    audit(c, row, actor, "assign")
                    c.execute(
                        "UPDATE finance_business_orders SET book_id=%s,revision=revision+1 WHERE id=%s",
                        (target, row["id"]),
                    )
                return {"count": len(items)}
            row = owned(c, data.get("id"), self.book_id, positive(data.get("revision")))
            self._lock_open_period(c, row["open_date"].isoformat()[:7])
            from shared.finance.order_review import has_workflow
            require(not has_workflow(c,row), "已结算、排除或合并，不能覆盖。")
            done = posted(c, row["id"])
            changes = source_differences(c, [row["id"]], lock=True).get(row["id"], [])
            if action == "refresh":
                require(changes and not done and all(v for _, v in changes), "请先处理原单冲突或更正已入账凭证。")
                audit(c, row, actor, "refresh")
                for key, item in changes:
                    c.execute(
                        "UPDATE finance_business_links SET original=%s WHERE order_id=%s AND source_key=%s",
                        (json_text(item), row["id"], key),
                    )
                    if item["origin"] == row["origin"]:
                        c.execute(
                            "UPDATE finance_business_orders SET raw_json=%s,customer=%s WHERE id=%s",
                            (json_text(item), item.get("customer") or row["customer"], row["id"]),
                        )
                c.execute(
                    "UPDATE finance_order_charges SET selected_order=NULL WHERE selected_order=%s AND book_id=%s",
                    (row["id"], self.book_id),
                )
                c.execute(
                    "UPDATE finance_business_orders SET revenue=NULL,cost=NULL,charge_digest=NULL,issue='',"
                    "dispatch_status='pending',confirmed_at=NULL,revenue_date=NULL,cost_date=NULL,cost_mode=NULL,"
                    "cost_basis=NULL,revision=revision+1 WHERE id=%s",
                    (row["id"],),
                )
                return {"id": row["id"]}
            require(not changes, "原始运单已变更，请先核实。")
            if action == "link":
                # Older clients use /link. Keep the same auditable one-to-one relation as /bind.
                from shared.finance.order_review import dispatch
                return dispatch(self,c,"bind",data,actor)
            require(False, "未知的复核操作。")

        return self._write(
            request_id=request_id,
            action="business." + action,
            target_type="workbook" if file_hash else "transport",
            target_id=file_hash or "business",
            payload=data,
            actor=actor,
            work=work,
        )

    @staticmethod
    def _collect_day(c, day, actor, *, target=None):
        c.execute(
            "SELECT id,own_no,boyi_id,open_date,destination,company,downstream,arrival,revenue,cost,voucher_id FROM line_waybills WHERE open_date=%s",
            (day,),
        )
        source = [dict(x, channel="line", origin="line") for x in fetchall(c)]
        linked = {x["boyi_id"] for x in source if x["boyi_id"]}
        c.execute(
            "SELECT id,waybill_no,open_date,sender_name,freight_fee,transfer_fee,linked_platform,linked_waybill_no,status"
            " FROM boyi_waybills WHERE source='manual' AND open_date=%s",
            (day,),
        )
        for x in fetchall(c):
            if x["id"] in linked or is_cancelled(x):
                continue
            source.append(
                dict(
                    x,
                    origin="boyi",
                    boyi_id=x["id"],
                    own_no=x["waybill_no"],
                    customer=x["sender_name"],
                    channel=x["linked_platform"] or "pending",
                    downstream=x["linked_waybill_no"],
                    revenue=x["freight_fee"],
                    cost=x["transfer_fee"],
                )
            )
        imported = 0
        conflicts = []
        for item in source:
            if item.get("voucher_id"):
                conflicts.append(item["own_no"])
                continue
            if item.get("boyi_id"):
                c.execute(
                    "SELECT status FROM finance_doc_postings WHERE doc_type='boyi_waybill' AND doc_id=%s",
                    (item["boyi_id"],),
                )
                if (fetchone(c) or {}).get("status") in ("posted", "zero"):
                    conflicts.append(item["own_no"])
                    continue
            try:
                result = register(c, item, actor, target)
                imported += int(not result["duplicate"])
            except (FinanceValidationError, FinanceError):
                conflicts.append(item["own_no"])
        result={"total":len(source),"created":imported,"conflicts":conflicts}
        if target is not None:
            result.update(duplicates=len(source)-len(conflicts)-imported,day=str(day),complete=not conflicts)
        return result
