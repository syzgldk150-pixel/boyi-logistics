"""Transactional Changsha line-haul operations. All writes use the Console MySQL transaction."""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from decimal import Decimal
from urllib.parse import quote

from pymysql.err import IntegrityError

from console.line_import import PLATFORMS, LineError, amount, day
from shared.receipt_nas_store import NasStoreError, ReceiptNasStore

CONTACT = "id, company_name, service_area, address, contact_name, phone_numbers"
COLS = ("open_date", "destination", "pieces", "payment", "revenue", "cost", "arrival", "downstream")
BASE = """SELECT l.*, v.status voucher_status, b.waybill_no boyi_no, b.linked_platform, b.status boyi_status,
 CASE WHEN a.archived_at IS NOT NULL THEN '已存档' WHEN a.line_id IS NULL THEN '未存档' ELSE '待存档' END archive
 FROM line_waybills l LEFT JOIN finance_vouchers v ON v.id=l.voucher_id LEFT JOIN line_waybill_archives a ON a.line_id=l.id
 LEFT JOIN boyi_waybills b ON l.boyi_id=b.id AND b.source='manual' """
VISIBLE = " (l.boyi_id IS NULL OR (b.id IS NOT NULL AND COALESCE(b.linked_platform,'')='' AND COALESCE(b.status,'') <> 'cancelled')) "
FILTERS = {
    "": "1=1",
    "unbound": "(l.contact_id IS NULL OR l.downstream IS NULL)",
    "bound": "l.contact_id IS NOT NULL AND l.downstream IS NOT NULL",
    "unscanned": "a.archived_at IS NULL",
    "cost": "(l.cost IS NULL OR l.confirmed=0)",
}


def safe_text(value, n):
    text = "" if value is None else str(value).strip()
    if len(text) > n:
        raise LineError(f"输入内容不能超过 {n} 个字符。")
    return text or None


def serial(value):
    text = str(value or "").strip().upper()
    if not re.fullmatch(r"(?:BY)?[0-9]{1,62}", text):
        raise LineError("请输入数字预印号或博益 BY 单号。")
    return text


def normalize(data):
    if not isinstance(data, dict):
        raise LineError("运单格式不正确。")
    result = {"own_no": serial(data.get("own_no")), "open_date": day(data.get("open_date"))}
    for k, n in (("destination", 160), ("payment", 120), ("downstream", 128), ("company", 128)):
        if k in data:
            result[k] = safe_text(data[k], n)
    if any(p in (result.get("company") or "") for p in PLATFORMS):
        raise LineError("融辉、韵达、百世运单请通过平台处理。")
    for k in ("revenue", "cost"):
        if k in data:
            result[k] = amount(data[k])
    if "pieces" in data:
        value = str(data["pieces"] or "").strip()
        if value and (not re.fullmatch(r"[0-9]{1,8}", value) or int(value) < 1):
            raise LineError("件数必须为正整数。")
        result["pieces"] = int(value) if value else None
    if "arrival" in data:
        result["arrival"] = day(data["arrival"]) if data["arrival"] else None
    return result


def plain(row):
    result = json.loads(json.dumps(row, default=str, ensure_ascii=False))
    if result and isinstance(result.get("contact_snapshot"), str):
        result["contact_snapshot"] = json.loads(result["contact_snapshot"])
    return result


def log(cur, line_id, actor, action):
    cur.execute("SELECT * FROM line_waybills WHERE id=%s", (line_id,))
    cur.execute(
        "INSERT INTO line_waybill_events (line_id,actor,action,snapshot) VALUES (%s,%s,%s,%s)",
        (line_id, actor, action, json.dumps(plain(cur.fetchone()), ensure_ascii=False)),
    )


def find_electronic(cur, number):
    cur.execute(
        "SELECT id,waybill_no,open_date,destination_site destination,quantity_lines,freight_fee,payment_method payment,"
        "linked_platform,status FROM boyi_waybills WHERE source='manual' AND waybill_no=%s FOR UPDATE",
        (serial(number),),
    )
    rows = cur.fetchall()
    if len(rows) != 1 or rows[0]["status"] == "cancelled" or rows[0]["linked_platform"]:
        raise LineError("博益单不存在、重号、已作废或已走平台，请核对。")
    item = plain(rows[0])
    quantities = str(item.pop("quantity_lines") or "").splitlines()
    if quantities and all(q.strip().isdigit() for q in quantities):
        item["pieces"] = sum(int(q) for q in quantities)
    return item


def save(cur, data, actor, *, merge=False, scan=False):
    fields = normalize(data)
    number = fields.pop("own_no")
    electronic = data.get("boyi_no") or (number if number.startswith("BY") else "")
    if number.startswith("BY") and serial(electronic) != number:
        raise LineError("博益单号与所选原单不一致。")
    if electronic:
        origin = find_electronic(cur, electronic)
        if day(origin["open_date"]) != fields["open_date"]:
            raise LineError("博益开单日与原单不同，请先核对开单日期。")
        fields["boyi_id"] = origin["id"]
    cur.execute(BASE + " WHERE l.own_no=%s FOR UPDATE", (number,))
    old = plain(cur.fetchone())
    if old and (old["linked_platform"] or old["boyi_status"] == "cancelled"):
        raise LineError("该票已走平台或已作废。")
    if old and not merge:
        if str(data.get("id")) != str(old["id"]) or str(data.get("revision")) != str(old["revision"]):
            raise LineError("已有同号记录或已被修改，请查询该票，核对后再补充。")
    if not old and data.get("id"):
        raise LineError("单号与所选记录不一致。")
    if old and old["boyi_id"] and fields["open_date"] != old["open_date"] and not electronic:
        raise LineError("请核对已关联博益单的开单日期。")
    if old and old["boyi_id"] and fields.get("boyi_id", old["boyi_id"]) != old["boyi_id"]:
        raise LineError("该单已关联其他博益单，请核实。")
    if old and scan:
        if fields["open_date"] != old["open_date"]:
            raise LineError("扫描日期与原单开单日期不同，请重新选择该票。")
        if old["archive"] != "未存档":
            raise LineError("该单已有原图或正在存档，请先查看已有记录。")
        return old["id"]
    if "contact_id" in data:
        cid = int(data["contact_id"] or 0)
        if cid and old and cid == old["contact_id"]:
            fields.pop("company", None)
        elif cid:
            cur.execute(f"SELECT {CONTACT} FROM line_haul_contacts WHERE id=%s AND is_active=1 FOR SHARE", (cid,))
            contact = cur.fetchone()
            if not contact or any(p in contact["company_name"] for p in PLATFORMS):
                raise LineError("请选择有效的长沙专线网点。")
            fields.update(contact_id=cid, company=contact["company_name"], contact_snapshot=contact)
        else:
            fields.update(contact_id=None, company=None, contact_snapshot=None)
    elif fields.get("company"):
        cur.execute(
            f"SELECT {CONTACT} FROM line_haul_contacts WHERE company_name=%s AND is_active=1 LIMIT 2 FOR SHARE",
            (fields["company"],),
        )
        contacts = cur.fetchall()
        if len(contacts) == 1:
            fields.update(contact_id=contacts[0]["id"], contact_snapshot=contacts[0])
    if merge and old:
        for k in list(fields):
            if (
                fields[k] is None
                or fields[k] == old[k]
                or (k == "contact_snapshot" and old["contact_id"] == fields["contact_id"])
            ):
                del fields[k]
            elif old[k] is not None:
                raise LineError(f"运单 {number} 与现有资料不一致，请在列表中人工核对。")
        if not fields:
            return old["id"]
    # Filling in a downstream number or arrival date must not undo a financial review.
    confirmed = bool(old and old["confirmed"]) if merge else data.get("confirmed") is True
    if confirmed and any(fields.get(key, old.get(key) if old else None) is None for key in ("cost", "revenue")):
        raise LineError("确认收支前请填齐收入和中转成本，实际为零请填写 0。")
    fields["confirmed"] = int(confirmed)
    if old and old["voucher_id"]:
        cur.execute("SELECT status FROM finance_vouchers WHERE id=%s FOR UPDATE", (old["voucher_id"],))
        prior = cur.fetchone()
        if prior and prior["status"] != "deleted":
            if any(
                k in fields and fields[k] != old[k]
                for k in ("open_date", "boyi_id", "cost", "revenue", "payment", "confirmed")
            ):
                raise LineError("该票已有凭证，请先在账簿处理原凭证后再修改收支。")
    if "contact_snapshot" in fields and fields["contact_snapshot"] is not None:
        fields["contact_snapshot"] = json.dumps(fields["contact_snapshot"], ensure_ascii=False)
    try:
        if old:
            if fields.get("boyi_id") and old["boyi_id"] is None:
                cur.execute(
                    "SELECT id FROM line_waybills WHERE own_no=%s AND id<>%s FOR UPDATE", (electronic, old["id"])
                )
                if cur.fetchone():
                    raise LineError("该博益单已在专线清单中，请核对。")
            line_id = old["id"]
            cur.execute(
                "UPDATE line_waybills SET " + ",".join(k + "=%s" for k in fields) + ", revision=revision+1 WHERE id=%s",
                (*fields.values(), line_id),
            )
        else:
            cur.execute(
                "INSERT INTO line_waybills (own_no," + ",".join(fields) + ") VALUES (%s" + ",%s" * len(fields) + ")",
                (number, *fields.values()),
            )
            line_id = cur.lastrowid
    except IntegrityError as exc:
        raise LineError("自有运单号或博益单已被使用，请重新查询。") from exc
    log(cur, line_id, actor, "导入" if merge else "补充资料" if old else "新增")
    return line_id


def preview(cur, rows):
    counts = Counter(str(row["own_no"]).upper() for row in rows)
    cur.execute(BASE + " WHERE l.own_no IN (" + ",".join(["%s"] * len(counts)) + ")", tuple(counts))
    existing = {r["own_no"]: plain(r) for r in cur.fetchall()}
    for row in rows:
        try:
            normalized = normalize(row)
            key = normalized["own_no"]
            if counts[key] > 1:
                raise LineError("表内重号，请核对")
            old = existing.get(key)
            if old:
                if old["linked_platform"] or old["boyi_status"] == "cancelled":
                    raise LineError("已走平台或作废")
                if any(old[k] is not None and v is not None and old[k] != v for k, v in normalized.items()):
                    raise LineError("与已有资料冲突，请人工核对")
                row["hint"] = "仅补空缺"
            else:
                row["hint"] = "新增"
        except LineError as exc:
            row["blocked"] = str(exc)
    return rows


def listing(cur, params):
    where = [VISIBLE]
    args = []
    for key, op in (("start", ">="), ("end", "<=")):
        if params.get(key):
            where.append(f"l.open_date{op}%s")
            args.append(day(params[key]))
    if len(args) == 2 and args[0] > args[1]:
        raise LineError("起始日期不能晚于截止日期。")
    if params.get("q"):
        where.append(
            "CONCAT_WS(' ',l.own_no,b.waybill_no,l.destination,l.company,l.downstream) COLLATE utf8mb4_unicode_ci LIKE %s"
        )
        args.append("%" + params["q"][:128] + "%")
    flag = params.get("filter", "")
    if flag not in FILTERS:
        raise LineError("筛选条件无效。")
    where.append(FILTERS[flag])
    page = max(1, min(100000, int(params.get("page", "1"))))
    sql = BASE + " WHERE " + " AND ".join(where)
    cur.execute("SELECT COUNT(*) total FROM " + sql.partition(" FROM ")[2], args)
    total = cur.fetchone()["total"]
    cur.execute(sql + " ORDER BY l.open_date DESC,l.id DESC LIMIT 50 OFFSET %s", (*args, (page - 1) * 50))
    return {"rows": [plain(r) for r in cur.fetchall()], "total": total, "page": page}


def daily(cur, value):
    date = day(value)
    cur.execute(BASE + " WHERE " + VISIBLE + " AND l.open_date=%s ORDER BY l.id", (date,))
    rows = [plain(r) for r in cur.fetchall()]
    confirmed = [r for r in rows if r["confirmed"] and r["cost"] is not None and r["revenue"] is not None]
    totals = {
        k: str(sum((Decimal(r[k]) for r in confirmed), Decimal("0.00"))) if confirmed else None
        for k in ("revenue", "cost")
    }
    return {"date": date, "rows": rows, "confirmed": len(confirmed), "pending": len(rows) - len(confirmed), **totals}


def digest(content):
    return hashlib.sha256(content).hexdigest()


def nas_store(env):
    folder = env.get("LINE_WAYBILL_NAS_FOLDER") or "/团队文件-物流共享资料/专线运单"
    if not folder.startswith("/") or ".." in folder.split("/") or not folder.rstrip("/"):
        raise LineError("请检查专线存储目录。")
    return ReceiptNasStore(
        str(env.get("RECEIPT_NAS_URL") or "").rstrip("/") + quote(folder.rstrip("/"), safe="/"),
        env.get("RECEIPT_NAS_RW_USER"),
        env.get("RECEIPT_NAS_RW_PASS"),
        timeout=12,
    )


def enqueue(cur, data, original, scan, actor):
    if not str(data.get("own_no", "")).isdigit():
        raise LineError("扫描存档请填写原单预印数字号。")
    line_id = save(cur, data, actor, scan=True)
    folder = day(data["open_date"]).replace("-", "/") + f"/{serial(data['own_no'])}_{line_id}"
    try:
        cur.execute(
            "INSERT INTO line_waybill_archives (line_id,folder,original_hash,scan_hash,original_data,scan_data,actor)"
            " VALUES (%s,%s,%s,%s,%s,%s,%s)",
            (line_id, folder, digest(original), digest(scan), original, scan, actor),
        )
    except IntegrityError as exc:
        raise LineError("原图或单号已存档，请检查已有记录。") from exc
    log(cur, line_id, actor, "待存档")
    return line_id


def flush(repository, line_id, actor, make_store):
    with repository.connect() as con, con.cursor() as cur:
        cur.execute("SELECT * FROM line_waybill_archives WHERE line_id=%s", (line_id,))
        row = cur.fetchone()
        if not row:
            raise LineError("未找到待存档图片。")
        if row["archived_at"]:
            return True
    try:
        nas = make_store()
        for key in ("original", "scan"):
            path = row["folder"] + "/" + key + ".jpg"
            nas.put_if_absent(path, row[key + "_data"])
            if digest(nas.read(path)) != row[key + "_hash"]:
                raise LineError("NAS 同名文件内容冲突，保留待存档图片，请检查目录。")
    except (NasStoreError, OSError):
        return False
    with repository.connect() as con, con.cursor() as cur:
        cur.execute(
            "UPDATE line_waybill_archives SET original_data=NULL,scan_data=NULL,archived_at=NOW(6)"
            " WHERE line_id=%s AND archived_at IS NULL",
            (line_id,),
        )
        if cur.rowcount:
            log(cur, line_id, actor, "已存档")
    return True


def retrieve(repository, line_id, key, make_store):
    if key not in ("original", "scan"):
        raise LineError("请选择原图或扫描图。")
    with repository.connect() as con, con.cursor() as cur:
        cur.execute(
            f"SELECT folder,{key}_hash checksum,{key}_data content FROM line_waybill_archives WHERE line_id=%s",
            (line_id,),
        )
        row = cur.fetchone()
    if not row:
        raise LineError("未找到照片。")
    image = row["content"] or make_store().read(row["folder"] + "/" + key + ".jpg")
    if digest(image) != row["checksum"]:
        raise LineError("图片校验失败，请检查存档。")
    return image
