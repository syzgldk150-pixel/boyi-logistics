"""Book provisioning and per-transaction membership checks."""

import json
import re

from shared.finance.book_tables import BOOK_TABLES
from shared.finance.db import fetchall, fetchone, json_text, request_sha256
from shared.finance.errors import FinanceError, FinanceValidationError
from shared.finance.models import parse_month, parse_request_id


def denied():
    raise FinanceError("BOOK_FORBIDDEN", "无权访问该账套或执行此操作。", http_status=403)


def positive(value):
    if not re.fullmatch(r"[1-9][0-9]{0,17}", str(value)):
        raise FinanceValidationError("请选择有效的账套或记录。")
    return int(value)


def populate(cursor, book_id, start):
    cursor.execute("SELECT entity,seed FROM finance_book_defaults ORDER BY position_no")
    refs = {}
    for row in fetchall(cursor):
        table = row["entity"]
        data = json.loads(row["seed"])
        ref = data.pop("_ref", None)
        if table not in BOOK_TABLES or not all(re.fullmatch("[a-z_0-9]+", k) for k in data):
            raise RuntimeError("unexpected book default")
        if table == "finance_settings":
            data["start_month"] = start
        for key, parent in (("fixed_party_id", "finance_parties"), ("import_source_id", "finance_sources")):
            if data.get(key):
                data[key] = refs[parent, data[key]]
        keys = ",".join(f"`{k}`" for k in data)
        values = ",".join(["%s"] * len(data))
        cursor.execute(f"INSERT INTO {table} (book_id,{keys}) VALUES (%s,{values})", (book_id, *data.values()))
        if ref:
            refs[table, ref] = cursor.lastrowid
    cursor.execute("SELECT code FROM finance_accounts WHERE book_id=%s AND code='560208'", (book_id,))
    if not cursor.fetchone():
        raise RuntimeError("incomplete standard chart")


class BooksMixin:
    def for_book(self, book_id, actor, capability="ledger"):
        return type(self)(self._connection_factory, book_id=positive(book_id), principal=actor, capability=capability)

    def _book_lock(self, cursor, write):
        if self.book_id is None:
            return
        cursor.execute(
            "SELECT archived FROM finance_books WHERE id=%s " + ("FOR UPDATE" if write else "FOR SHARE"),
            (self.book_id,),
        )
        book = fetchone(cursor)
        if not book:
            denied()
        if write and book["archived"]:
            raise FinanceError("BOOK_ARCHIVED", "账套已归档，仅可查阅。")
        if self.principal is None or self.principal.is_super_admin:
            return
        cursor.execute(
            "SELECT * FROM finance_book_members WHERE user_id=%s AND book_id=%s FOR SHARE",
            (self.principal.actor_id, self.book_id),
        )
        member = fetchone(cursor)
        if not member:
            denied()
        role, cap = member["role_code"], self.capability
        if cap == "assign" and not member["can_assign"]:
            denied()
        if cap == "inbox" and role in ("accountant", "cashier", "clerk"):
            return
        if role == "accountant" and (cap != "cash" or not write):
            return
        if role == "reader" and not write and cap != "assign" and (cap != "payroll" or member["can_payroll"]):
            return
        if role == "cashier" and (cap in {"cash", "funds"} or (not write and cap == "reference")):
            return
        if role == "clerk" and cap == "orders":
            return
        denied()

    def list_books(self, actor):
        with self._transaction(global_access=True) as c:
            c.execute(
                "SELECT b.*,s.start_month,m.role_code,m.can_assign,m.can_payroll,"
                "(SELECT MAX(period_month) FROM finance_periods p WHERE p.book_id=b.id AND p.status='closed') last_closed,"
                "EXISTS(SELECT 1 FROM finance_gl_entries g WHERE g.book_id=b.id) locked "
                "FROM finance_books b JOIN finance_settings s ON s.book_id=b.id "
                "LEFT JOIN finance_book_members m ON m.book_id=b.id AND m.user_id=%s "
                "WHERE %s OR m.user_id IS NOT NULL ORDER BY b.archived,b.id",
                (actor.actor_id, actor.is_super_admin),
            )
            result = fetchall(c)
            for row in result:
                row.pop("created_at")
                if actor.is_super_admin:
                    row["role_code"] = "admin"
                    c.execute(
                        "SELECT user_id,role_code,can_assign,can_payroll FROM finance_book_members WHERE book_id=%s",
                        (row["id"],),
                    )
                    row["members"] = fetchall(c)
            return result

    def manage_book(self, data, *, actor, request_id):
        if not actor.is_super_admin:
            denied()
        request_id = parse_request_id(request_id)
        action = data.get("action", "create")
        digest = request_sha256(action, actor.actor_id, data)
        with self._transaction(global_access=True) as c:
            c.execute("SELECT * FROM finance_book_actions WHERE request_id=%s FOR UPDATE", (request_id,))
            previous = fetchone(c)
            if previous:
                if previous["digest"] != digest:
                    raise FinanceError("REQUEST_ID_REUSED", "请求标识已使用。")
                return json.loads(previous["result"])
            company = str(data.get("company") or "").strip()
            name = str(data.get("name") or "").strip() or company
            fields = (company, name, str(data.get("credit_code") or "").strip(), str(data.get("remark") or "").strip())
            if action in {"create", "update"}:
                if not company or any(len(v) > n for v, n in zip(fields, (150, 150, 32, 500))):
                    raise FinanceValidationError("请填写公司名称并检查字段长度。")
                c.execute("SELECT id FROM finance_books WHERE name=%s FOR UPDATE", (name,))
                same = fetchone(c)
                if same and (action == "create" or same["id"] != positive(data.get("id"))):
                    raise FinanceError("BOOK_DUPLICATE", "账套名称已存在。")
            if action == "create":
                start = parse_month(data["start_month"]) if data.get("start_month") else None
                c.execute(
                    "INSERT INTO finance_books(company,name,credit_code,remark,created_by) VALUES(%s,%s,%s,%s,%s)",
                    (*fields, actor.actor_id),
                )
                book = c.lastrowid
                populate(c, book, start)
            else:
                book = positive(data.get("id"))
                c.execute("SELECT * FROM finance_books WHERE id=%s FOR UPDATE", (book,))
                row = fetchone(c)
                if not row or row["revision"] != data.get("revision"):
                    raise FinanceError("BOOK_STALE", "账套已变更，请刷新。")
                if action == "members":
                    uid = positive(data.get("user_id"))
                    role = data.get("role")
                    if role not in ("clerk", "cashier", "reader", "accountant", "remove"):
                        raise FinanceValidationError("岗位无效。")
                    c.execute("SELECT id FROM admin_users WHERE id=%s", (uid,))
                    if not c.fetchone():
                        raise FinanceValidationError("未找到后台人员。")
                    c.execute("DELETE FROM finance_book_members WHERE book_id=%s AND user_id=%s", (book, uid))
                    if role != "remove":
                        c.execute(
                            "INSERT INTO finance_book_members(book_id,user_id,role_code,can_assign,can_payroll) VALUES(%s,%s,%s,%s,%s)",
                            (
                                book,
                                uid,
                                role,
                                role == "accountant" and data.get("can_assign") is True,
                                data.get("can_payroll") is True,
                            ),
                        )
                elif action == "archive":
                    c.execute("UPDATE finance_books SET archived=1 WHERE id=%s", (book,))
                elif action == "update" and not row["archived"]:
                    c.execute(
                        "UPDATE finance_books SET company=%s,name=%s,credit_code=%s,remark=%s WHERE id=%s",
                        (*fields, book),
                    )
                else:
                    raise FinanceValidationError("不支持该账套操作。")
                c.execute("UPDATE finance_books SET revision=revision+1 WHERE id=%s", (book,))
            result = {"id": book}
            c.execute(
                "INSERT INTO finance_book_actions(request_id,actor_id,operation,digest,result) VALUES(%s,%s,%s,%s,%s)",
                (request_id, actor.actor_id, action, digest, json_text(result)),
            )
            return result

    def producer_book(self, automation_id):
        with self._transaction(global_access=True) as c:
            c.execute(
                "SELECT DISTINCT s.book_id FROM finance_sources s JOIN finance_books b ON b.id=s.book_id"
                " WHERE s.producer_instance_id=%s AND s.is_enabled=1 AND b.archived=0",
                (automation_id,),
            )
            ids = fetchall(c)
            if len(ids) != 1:
                raise FinanceError("SOURCE_BOOK_AMBIGUOUS", "请给采集实例明确绑定唯一的在用账套。")
            return self.for_book(ids[0]["book_id"], None)

    def scheduled_books(self):
        with self._transaction(global_access=True) as c:
            c.execute(
                "SELECT b.id FROM finance_books b JOIN finance_settings s ON s.book_id=b.id"
                " WHERE b.archived=0 AND s.start_month IS NOT NULL ORDER BY b.id"
            )
            return [self.for_book(x["id"], None) for x in fetchall(c)]

    def identity_book(self, identity):
        if not identity or not identity.active or not identity.person_id:
            denied()
        from shared.finance.models import FinanceActor

        with self._transaction(global_access=True) as c:
            c.execute(
                "SELECT DISTINCT b.id,a.id uid FROM admin_users a JOIN finance_books b ON b.archived=0"
                " JOIN finance_settings s ON s.book_id=b.id AND s.start_month IS NOT NULL"
                " LEFT JOIN finance_book_members m ON m.user_id=a.id AND m.book_id=b.id"
                " WHERE a.person_id=%s AND (%s OR m.role_code IN ('accountant','reader'))",
                (identity.person_id, identity.super_admin),
            )
            candidates = fetchall(c)
            if len(candidates) != 1:
                raise FinanceError("BOOK_REQUIRED", "无法确定唯一授权账套，请在财务账簿选择公司查询。")
            row = candidates[0]
            return self.for_book(row["id"], FinanceActor(str(row["uid"]), "财务查询", identity.super_admin))
