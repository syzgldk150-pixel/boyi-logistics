"""Personal scan inbox, hand-off and atomic filing. All reads are scoped by the document owner."""

from __future__ import annotations

import json
from math import isfinite

from shared.finance.books import denied, positive
from shared.finance.business import require
from shared.finance.db import fetchall, fetchone, json_text
from shared.finance.errors import FinanceError
from shared.finance.gl.documents import _context, _target_line
from shared.finance.models import parse_request_id
from shared.finance.order_review import text

# Column, current document table, review month. User input never supplies a SQL identifier.
_TARGETS = {
    "voucher": ("voucher_scan_id", "finance_vouchers", "period_month"),
    "order": ("order_id", "finance_business_orders", "open_date"),
    "cash": ("registration_id", "finance_cash_registrations", "posting_date"),
    "payroll": ("payroll_id", "finance_payrolls", "period_month"),
    "asset": ("asset_id", "finance_assets", "entry_month"),
    "pickup": ("pickup_id", "finance_driver_pickups", "business_date"),
    "statement": ("statement_id", "finance_order_statements", "settlement_date"),
}
_PUBLIC = (
    "id",
    "file_name",
    "mime_type",
    "file_size",
    "pages",
    "batch",
    "position_no",
    "group_name",
    "created_at",
    "revision",
    "area",
    "filed_at",
    "filed_by",
)
_PENDING = "owner_id=%s AND filed_at IS NULL AND discarded=0"


def _allowed(c, repo, area, *, write):
    if not repo.principal or not isinstance(area, str) or area not in _TARGETS:
        denied()
    if repo.principal.is_super_admin:
        return True
    c.execute(
        "SELECT role_code,can_payroll FROM finance_book_members WHERE book_id=%s AND user_id=%s",
        (c.book_id, repo.principal.actor_id),
    )
    member = fetchone(c)
    if not member:
        denied()
    role = member["role_code"]
    if role == "accountant" or (role == "cashier" and area == "cash") or (role == "clerk" and area == "order"):
        return True
    if not write and role == "reader" and (area not in ("asset", "payroll") or member["can_payroll"]):
        return False
    denied()


def _target(c, repo, area, target, *, write=False, revision=None, reason=""):
    can_edit = _allowed(c, repo, area, write=write)
    target = positive(target)
    if area == "voucher":
        voucher, message = _context(c, repo, target, write=write, revision=revision)
        if write and voucher["reviewed_at"]:
            require(reason, "已审核凭证补充原件须注明原因。")
        return voucher["revision"], bool(can_edit and not message), bool(voucher["reviewed_at"])
    _, table, month = _TARGETS[area]
    extra = {"order": ",dispatch_status", "pickup": ",status"}.get(area, "")
    version = "1" if area == "statement" else "revision"
    c.execute(
        f"SELECT {version} AS revision,{month} AS month{extra} FROM {table} WHERE book_id=%s AND id=%s"
        + (" FOR UPDATE" if write else ""),
        (c.book_id, target),
    )
    row = fetchone(c)
    if not row:
        denied()
    if row.get("status") == "void" or row.get("dispatch_status") in ("excluded", "merged"):
        can_edit = False
    locked = repo._period_is_closed(c, str(row["month"])[:7])
    if write:
        require(can_edit, "单据已作废、合并或无权补充附件。")
        require(row["revision"] == positive(revision), "单据已变化，请重新核对。")
        require(not locked or reason, "已封账，仅可注明原因后补充原件。")
    return row["revision"], can_edit, locked


def _public(row):
    data = {k: row[k] for k in _PUBLIC}
    data["transform"] = json.loads(row["transform_json"]) if row.get("transform_json") else None
    return data


def _history(c, actor, page, action, *, reason="", to=None, detail=None):
    c.execute(
        "INSERT INTO finance_scan_history(page_id,action,actor_id,actor_name,owner_before,owner_after,reason,detail)"
        " VALUES(%s,%s,%s,%s,%s,%s,%s,%s)",
        (
            page["id"],
            action,
            actor.actor_id,
            actor.label,
            page["owner_id"],
            to or page["owner_id"],
            reason,
            json_text(detail or {}),
        ),
    )


def _selection(c, repo, items, area):
    _allowed(c, repo, area, write=True)
    require(
        isinstance(items, list) and 0 < len(items) <= 500 and all(isinstance(x, dict) for x in items),
        "请选择 1 至 500 份暂存原件。",
    )
    keys = tuple(positive(item.get("id")) for item in items)
    require(len(set(keys)) == len(keys), "选择了重复的附件。")
    marks = ",".join(["%s"] * len(keys))
    c.execute(
        f"SELECT * FROM finance_scan_pages WHERE {_PENDING} AND area=%s AND id IN ({marks}) FOR UPDATE",
        (repo.principal.actor_id, area, *keys),
    )
    pages = {row["id"]: row for row in fetchall(c)}
    if len(pages) != len(keys):
        raise FinanceError("SCAN_OWNER_CHANGED", "附件已被移交、归档或不可用。请刷新暂存区。")
    result = []
    for key, item in zip(keys, items):
        page = pages[key]
        require(page["revision"] == positive(item.get("revision")), "暂存附件已变化，请重新选择。")
        result.append(page)
    return result


def _transformation(item, page):
    view = item.get("transform")
    if view is None:
        return None
    require(
        page["mime_type"] != "application/pdf"
        and isinstance(view, dict)
        and set(view) == {"turns", "crop"}
        and type(view["turns"]) is int
        and view["turns"] in range(4),
        "请核对图片角度。",
    )
    crop = view["crop"]
    require(
        isinstance(crop, list)
        and len(crop) == 4
        and all(type(x) in (int, float) and 0 <= x <= 1 and isfinite(x) for x in crop)
        and crop[2] - crop[0] >= 0.02
        and crop[3] - crop[1] >= 0.02,
        "请核对裁剪范围。",
    )
    return json_text(view)


def _insert_voucher_scan(c, repo, actor, vid, page, line):
    snapshot = _target_line(c, repo, vid, line)
    c.execute(
        "SELECT id FROM finance_voucher_scans WHERE voucher_id=%s AND content_sha256=%s", (vid, page["content_sha256"])
    )
    require(not c.fetchone(), "这份原件已挂入该凭证，请取消重复选择。")
    c.execute(
        "INSERT INTO finance_voucher_scans(voucher_id,line_no,line_snapshot,file_name,mime_type,file_size,"
        "content_sha256,nas_path,created_by_id,created_by) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (
            vid,
            line,
            snapshot,
            page["file_name"],
            page["mime_type"],
            page["file_size"],
            page["content_sha256"],
            page["nas_path"],
            actor.actor_id,
            actor.label,
        ),
    )
    return c.lastrowid


def file_pages(c, repo, actor, area, target, revision, items, reason=""):
    """Invoked in the same transaction as draft creation, order capture or an explicit filing."""
    target = positive(target)
    reason = text(reason, "补充原因", 255)
    _target(c, repo, area, target, write=True, revision=revision, reason=reason)
    pages = _selection(c, repo, items, area)
    column = _TARGETS[area][0]
    if area != "voucher":
        c.execute(f"SELECT position_no,content_sha256 FROM finance_scan_pages WHERE {column}=%s", (target,))
        existing = fetchall(c)
        hashes = {p["content_sha256"] for p in existing}
        offset = max((p["position_no"] for p in existing), default=0)
    else:
        offset = 0
    for index, (item, page) in enumerate(zip(items, pages), start=1):
        if area == "voucher":
            key = _insert_voucher_scan(c, repo, actor, target, page, item.get("line_no"))
        else:
            require(page["content_sha256"] not in hashes, "单据已有相同原件，请取消重复选择。")
            key = target
        c.execute(
            f"UPDATE finance_scan_pages SET {column}=%s,filed_at=CURRENT_TIMESTAMP(6),filed_by=%s,"
            "position_no=%s,revision=revision+1 WHERE id=%s",
            (key, actor.actor_id, offset + index, page["id"]),
        )
        _history(
            c, actor, page, "file", reason=reason, detail={"area": area, "target": target, "position": offset + index}
        )
    return {"id": target, "count": len(pages), "pages": sum(p["pages"] for p in pages)}


def _recipients(c, repo):
    c.execute(
        "SELECT a.id,COALESCE(NULLIF(a.display_name,''),a.username) name FROM finance_book_members m "
        "JOIN admin_users a ON a.id=m.user_id WHERE m.book_id=%s AND a.is_active=1 AND m.role_code='accountant' "
        "AND a.id<>%s ORDER BY a.id",
        (c.book_id, repo.principal.actor_id),
    )
    return fetchall(c)


def _list_attached(c, area, target):
    if area == "voucher":
        c.execute(
            "SELECT p.*,s.line_no FROM finance_scan_pages p JOIN finance_voucher_scans s ON s.id=p.voucher_scan_id "
            "WHERE s.voucher_id=%s ORDER BY s.id",
            (target,),
        )
    elif area == "order":
        c.execute(
            "SELECT p.* FROM finance_scan_pages p JOIN finance_business_orders o ON o.id=p.order_id "
            "WHERE o.book_id=%s AND (o.id=%s OR o.merged_into=%s) ORDER BY p.order_id,p.position_no,p.id",
            (c.book_id, target, target),
        )
    else:
        column = _TARGETS[area][0]
        c.execute(f"SELECT * FROM finance_scan_pages WHERE {column}=%s ORDER BY position_no,id", (target,))
    return fetchall(c)


def _group(data):
    batch = parse_request_id(data.get("batch"))
    require(batch, "缺少扫描批次。")
    return batch, text(data.get("group_name"), "分组名称", 120)


def _edit(c, repo, actor, action, data):
    area = data.get("area")
    if action == "file":
        return file_pages(
            c, repo, actor, area, data.get("target"), data.get("target_revision"), data.get("items"), data.get("reason")
        )
    pages = _selection(c, repo, data.get("items"), area)
    detail = {}
    recipient = None
    if action == "transfer":
        uid = positive(data.get("user_id"))
        require(any(int(m["id"]) == uid for m in _recipients(c, repo)), "请选择同账套的在岗会计人员。")
        recipient = str(uid)
        batch, _ = _group(data)
        detail = {"batch": batch, "previous_owner": actor.actor_id}
    elif action == "arrange":
        batch, name = _group(data)
        detail = {"batch": batch, "group": name}
    else:
        require(action == "discard", "未知的暂存区操作。")
    for position, (page, item) in enumerate(zip(pages, data["items"]), start=1):
        if action == "transfer":
            c.execute(
                "SELECT id FROM finance_scan_pages WHERE owner_id=%s AND area=%s AND inbox_hash=%s",
                (recipient, area, page["content_sha256"]),
            )
            require(not c.fetchone(), "接收人的暂存区已有相同文件，请核实后移交。")
            c.execute(
                "UPDATE finance_scan_pages SET owner_id=%s,revision=revision+1,batch=%s,position_no=%s WHERE id=%s",
                (recipient, batch, position, page["id"]),
            )
        elif action == "arrange":
            view = _transformation(item, page) if "transform" in item else page["transform_json"]
            c.execute(
                "UPDATE finance_scan_pages SET batch=%s,group_name=%s,position_no=%s,transform_json=%s,"
                "revision=revision+1 WHERE id=%s",
                (batch, name, position, view, page["id"]),
            )
        else:
            c.execute("UPDATE finance_scan_pages SET discarded=1,revision=revision+1 WHERE id=%s", (page["id"],))
        _history(
            c, actor, page, action, to=recipient, detail={**detail, "from_batch": page["batch"], "position": position}
        )
    return {"count": len(pages)}


class ScanInboxMixin:
    def check_scan_access(self, area):
        with self._transaction(write=True) as c:
            _allowed(c, self, area, write=True)

    def scan_inbox(self, area):
        def read(c):
            _allowed(c, self, area, write=True)
            c.execute(
                f"SELECT * FROM finance_scan_pages WHERE {_PENDING} AND area=%s ORDER BY batch,position_no,id",
                (self.principal.actor_id, area),
            )
            pages = [_public(p) for p in fetchall(c)]
            c.execute(
                "SELECT h.page_id,h.actor_name,h.owner_before,h.owner_after,h.created_at FROM finance_scan_history h "
                "JOIN finance_scan_pages p ON p.id=h.page_id WHERE h.action='transfer' AND p.area=%s "
                "AND (h.owner_before=%s OR h.owner_after=%s) ORDER BY h.id DESC LIMIT 100",
                (area, self.principal.actor_id, self.principal.actor_id),
            )
            history = fetchall(c)
            return json.loads(json_text({"items": pages, "members": _recipients(c, self), "handoffs": history}))

        return self._read(read)

    def scan_documents(self, area, target):
        target = positive(target)

        def read(c):
            revision, can_edit, reason = _target(c, self, area, target)
            pages = _list_attached(c, area, target)
            return json.loads(
                json_text(
                    {
                        "target": target,
                        "revision": revision,
                        "can_upload": can_edit,
                        "reason_required": reason,
                        "items": [_public(p) for p in pages],
                    }
                )
            )

        return self._read(read)

    def scan_file(self, area, page_id, *, target=None):
        key = positive(page_id)

        def read(c):
            if target:
                tid = positive(target)
                _target(c, self, area, tid)
                for page in _list_attached(c, area, tid):
                    if page["id"] == key:
                        return page
            else:
                _allowed(c, self, area, write=True)
                c.execute(
                    f"SELECT * FROM finance_scan_pages WHERE {_PENDING} AND area=%s AND id=%s",
                    (self.principal.actor_id, area, key),
                )
                page = fetchone(c)
                if page:
                    return page
            denied()

        return self._read(read)

    def stage_scan(self, data, *, actor, request_id):
        batch, name = _group(data)
        area = data.get("area")

        def work(c):
            _allowed(c, self, area, write=True)
            c.execute(
                "SELECT * FROM finance_scan_pages WHERE owner_id=%s AND area=%s AND inbox_hash=%s FOR UPDATE",
                (actor.actor_id, area, data["content_sha256"]),
            )
            page = fetchone(c)
            duplicate = bool(page)
            if not page:
                position = positive(data.get("position_no"))
                require(position <= 1000000, "页序无效。")
                c.execute(
                    "INSERT INTO finance_scan_pages(owner_id,uploaded_by,file_name,mime_type,file_size,pages,"
                    "content_sha256,nas_path,area,batch,group_name,position_no) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                    (
                        actor.actor_id,
                        actor.actor_id,
                        data["file_name"],
                        data["mime_type"],
                        data["file_size"],
                        data["pages"],
                        data["content_sha256"],
                        data["nas_path"],
                        area,
                        batch,
                        name,
                        position,
                    ),
                )
                c.execute("SELECT * FROM finance_scan_pages WHERE id=%s", (c.lastrowid,))
                page = fetchone(c)
                _history(c, actor, page, "receive", detail={"batch": batch, "position": position})
            return json.loads(json_text({**_public(page), "duplicate": duplicate}))

        return self._write(
            request_id=request_id,
            action="scan.receive",
            target_type="scan",
            target_id=batch,
            actor=actor,
            payload=data,
            work=work,
        )

    def manage_scans(self, action, data, *, actor, request_id):
        require(action in ("transfer", "arrange", "discard", "file"), "原件操作无效。")
        return self._write(
            request_id=request_id,
            action="scan." + action,
            target_type="scan",
            target_id=action,
            actor=actor,
            payload=data,
            work=lambda c: _edit(c, self, actor, action, data),
        )
