"""Small MySQL transactions. No network calls inside a database transaction."""

import json
import uuid
from collections import defaultdict
from contextlib import contextmanager
from datetime import timedelta

from .policy import Knowledge, Settings, day_start, masked, utc


def uid():
    return uuid.uuid4().hex


def encode(value):
    return json.dumps(value, ensure_ascii=False)


def decode(value):
    return json.loads(value) if isinstance(value, (str, bytes)) else value


class Tx:
    def __init__(self, cur):
        self.cur = cur

    def run(self, sql, *params):
        self.cur.execute(sql, params)
        return self.cur.rowcount

    def all(self, sql, *params):
        self.run(sql, *params)
        cols = [c[0] for c in self.cur.description]
        return [dict(row) if isinstance(row, dict) else dict(zip(cols, row)) for row in self.cur.fetchall()]

    def one(self, sql, *params):
        rows = self.all(sql, *params)
        if len(rows) != 1:
            raise ValueError("记录不存在或不唯一，请刷新后重试")
        return rows[0]

    def audit(self, actor, action, subject, request_id=None):
        self.run("INSERT INTO voice_audit VALUES (%s,%s,%s,%s,%s)", request_id or uid(), utc(), actor, action, subject)

    def config(self, lock=False):
        row = self.one("SELECT * FROM voice_settings WHERE id=1" + (" FOR UPDATE" if lock else ""))
        cfg = Settings.model_validate(decode(row["settings"]))
        book = Knowledge()
        if row["published"]:
            book = Knowledge.model_validate(
                decode(self.one("SELECT body FROM voice_versions WHERE id=%s", row["published"])["body"])
            )
        return cfg, book, row["revision"], row["published"]

    def task(self, call, reason, state="TODO"):
        self.run(
            """INSERT INTO voice_followups(call_id,reason,state,created) VALUES (%s,%s,%s,%s)
            ON DUPLICATE KEY UPDATE state=VALUES(state),reason=VALUES(reason)""",
            call,
            reason,
            state,
            utc(),
        )

    def links(self, call, pairs):
        for provider, code in pairs:
            self.run("INSERT IGNORE INTO voice_links VALUES(%s,%s,%s)", call, provider, code)

    def blocked(self, phone):
        return bool(self.all("SELECT phone FROM voice_blocklist WHERE phone=%s", phone))

    def follow_item(self, call, actor):
        return self.one(
            """SELECT i.* FROM voice_calls c JOIN voice_items i ON i.id=c.item_id
                JOIN voice_followups f ON f.call_id=c.id
                WHERE c.id=%s AND c.state='MISSED' AND c.ended IS NOT NULL AND i.state='MISSED'
                  AND f.state IN ('TODO','CLAIMED') AND (f.owner_id IS NULL OR f.owner_id=%s)
                  AND NOT EXISTS (SELECT 1 FROM voice_calls c2 WHERE c2.item_id=c.item_id AND c2.started>c.started)
                FOR UPDATE""",
            call,
            actor,
        )

    def contact_limit(self, phone, limit):
        totals = self.one(
            """SELECT COUNT(DISTINCT phone) AS total, SUM(phone=%s) AS attempts
              FROM voice_calls WHERE direction='OUT' AND started>=%s""",
            phone,
            day_start(),
        )
        count = totals["attempts"] or 0
        if count >= 2 or (not count and totals["total"] >= limit):
            raise ValueError("已到当日号码或联系频次上限")
        if self.blocked(phone):
            raise ValueError("号码已屏蔽")


class Store:
    def __init__(self, factory):
        self.factory = factory

    @contextmanager
    def tx(self):
        with self.factory() as db:
            db.begin()
            try:
                with db.cursor() as cur:
                    yield Tx(cur)
                db.commit()
            except BaseException:
                db.rollback()
                raise

    def run(self, sql, *params):
        with self.tx() as tx:
            return tx.run(sql, *params)

    def config(self):
        with self.tx() as tx:
            return tx.config()

    def recover(self):
        with self.tx() as tx:
            tx.run("UPDATE voice_devices SET connected=0")
            tx.run("UPDATE voice_batches SET state='PAUSED',reason='服务重启，需重新核对' WHERE state='RUNNING'")
            tx.run("UPDATE voice_items SET state='UNKNOWN',reason='拨号结果待核对' WHERE state='CALLING'")
            for row in tx.all("SELECT call_id FROM voice_sms WHERE state='PENDING' FOR UPDATE"):
                tx.task(row["call_id"], "短信发送结果不明，请核对手机")
            tx.run("UPDATE voice_sms SET state='UNKNOWN' WHERE state='PENDING'")
            for row in tx.all("SELECT id FROM voice_calls WHERE ended IS NULL FOR UPDATE"):
                tx.task(row["id"], "线路中断，请核对通话结果")
            tx.run(
                "UPDATE voice_calls SET state='UNKNOWN',ended=%s,media_state='INTERRUPTED' WHERE ended IS NULL", utc()
            )

    def details(self, codes):
        details = defaultdict(list)
        if codes:
            with self.tx() as tx:
                for offset in range(0, len(codes), 500):
                    group = codes[offset : offset + 500]
                    marks = ",".join(["%s"] * len(group))
                    for row in tx.all(
                        f"""SELECT tracking_number,recipient_name,recipient_phone,destination_station
                                   FROM waybill_data WHERE tracking_number IN ({marks})""",
                        *group,
                    ):
                        details[row["tracking_number"]].append(row)
        return details

    def exclusions(self, *, include_history=True):
        with self.tx() as tx:
            history = {}
            if include_history:
                # Only approved notification scopes prevent new automatic calls.
                # A manual recheck still needs the current blocklist below.
                for row in tx.all("""SELECT i.bills,c.notified FROM voice_items i JOIN voice_calls c ON i.id=c.item_id
                       WHERE c.direction='OUT' ORDER BY c.started"""):
                    for code in decode(row["bills"]):
                        history[code] = "已通知" if row["notified"] else "已联系，转待跟进"
            blocked = {r["phone"] for r in tx.all("SELECT phone FROM voice_blocklist")}
            return history, blocked

    def preview(self, items, actor, revision):
        batch = uid()
        with self.tx() as tx:
            if tx.config(True)[2] != revision:
                raise ValueError("配置已更新，请重新生成名单")
            tx.run("UPDATE voice_batches SET state='EXPIRED' WHERE state='DRAFT'")
            tx.run(
                "INSERT INTO voice_batches(id,created,creator,state,revision) VALUES (%s,%s,%s,'DRAFT',%s)",
                batch,
                utc(),
                actor,
                revision,
            )
            for row in items:
                tx.run(
                    "INSERT INTO voice_items VALUES (%s,%s,%s,%s,%s,%s,%s)",
                    uid(),
                    batch,
                    encode(row["bills"]),
                    row["phone"] if len(row["phone"]) <= 16 else "",
                    row["recipient_hash"],
                    "BLOCKED" if row["reason"] else "READY",
                    row["reason"],
                )
            tx.audit(actor, "preview", batch)
        return batch

    def start(self, batch, ids, actor, req):
        with self.tx() as tx:
            cfg, _, rev, _ = tx.config(True)
            info = tx.one("SELECT * FROM voice_batches WHERE id=%s FOR UPDATE", batch)
            if info["state"] != "DRAFT" or info["created"] < day_start() or info["revision"] != rev:
                raise ValueError("名单已确认、跨日或配置变更，请重新生成")
            if tx.all("SELECT id FROM voice_batches WHERE state IN ('RUNNING','PAUSED')"):
                raise ValueError("请先完成或停止上一批")
            if not ids or len(ids) > cfg.limit or len(set(ids)) != len(ids):
                raise ValueError("勾选数量无效")
            nums = set()
            for item in ids:
                row = tx.one("SELECT * FROM voice_items WHERE id=%s AND batch_id=%s AND state='READY'", item, batch)
                if row["phone"] in nums:
                    raise ValueError("同一号码关联不同收件人，请人工核对")
                nums.add(row["phone"])
                tx.contact_limit(row["phone"], cfg.limit)
                tx.run("UPDATE voice_items SET state='APPROVED' WHERE id=%s", item)
            tx.run("UPDATE voice_batches SET state='RUNNING',approved_by=%s WHERE id=%s", actor, batch)
            tx.audit(actor, "confirm", batch, req)

    def next_item(self, batch):
        with self.tx() as tx:
            rows = tx.all(
                """SELECT i.* FROM voice_items i JOIN voice_batches b ON b.id=i.batch_id
                  WHERE b.id=%s AND b.state='RUNNING' AND i.state='APPROVED' ORDER BY i.id LIMIT 1""",
                batch,
            )
            if not rows:
                tx.run("UPDATE voice_batches SET state='DONE' WHERE id=%s AND state='RUNNING'", batch)
                return None
            return rows[0]

    def status(self, query=""):
        with self.tx() as tx:
            cfg, book, rev, published = tx.config()
            counts = tx.one(
                """SELECT COUNT(CASE WHEN direction='IN' AND (answered IS NOT NULL OR handover IS NOT NULL) THEN 1 END) AS incoming,
                COUNT(CASE WHEN direction='OUT' THEN 1 END) AS outgoing,
                COUNT(CASE WHEN state='MISSED' THEN 1 END) AS missed FROM voice_calls WHERE direction<>'TRIAL' AND started>=%s""",
                day_start(),
            )
            counts.update(
                tx.one(
                    "SELECT COUNT(*) AS sms FROM voice_sms WHERE created>=%s AND state IN ('SENT','DELIVERED')",
                    day_start(),
                )
            )
            counts.update(
                tx.one(
                    """SELECT COUNT(*) AS todo FROM voice_followups f JOIN voice_calls c ON c.id=f.call_id
                    WHERE f.state<>'DONE' AND c.direction<>'TRIAL'"""
                )
            )
            batches = tx.all(
                "SELECT * FROM voice_batches WHERE state IN ('DRAFT','RUNNING','PAUSED') ORDER BY created DESC"
            )
            for b in batches:
                b["items"] = tx.all(
                    "SELECT id,bills,phone,state,reason FROM voice_items WHERE batch_id=%s ORDER BY state DESC,id",
                    b["id"],
                )
                for r in b["items"]:
                    r.update(bills=decode(r["bills"]), phone=masked(r["phone"]))
            calls = tx.all(
                """SELECT c.*,f.state AS todo,f.reason,f.alert_state,f.result_text,f.owner_id,
                   s.state AS sms_state,s.content,s.created AS sms_time FROM voice_calls c
                   LEFT JOIN voice_followups f ON f.call_id=c.id LEFT JOIN voice_sms s ON s.call_id=c.id """
                + ("WHERE EXISTS(SELECT 1 FROM voice_links l WHERE l.call_id=c.id AND l.waybill=%s) " if query else "")
                + "ORDER BY c.started DESC "
                + ("" if query else "LIMIT 150"),
                *([query] if query else []),
            )
            if not query:
                ids = {c["id"] for c in calls}
                for c in tx.all("""SELECT c.*,f.state AS todo,f.reason,f.alert_state,f.result_text,f.owner_id,s.state AS sms_state,
                    s.content,s.created AS sms_time FROM voice_calls c JOIN voice_followups f ON f.call_id=c.id
                    LEFT JOIN voice_sms s ON s.call_id=c.id WHERE f.state<>'DONE' ORDER BY c.started DESC"""):
                    if c["id"] not in ids:
                        calls.append(c)
            by_id = {c["id"]: c for c in calls}
            for c in calls:
                c.update(phone=masked(c["phone"]), transcript=decode(c["transcript"]), links=[], media=[])
                if c["ended"] and c["answered"]:
                    c["seconds"] = int((c["ended"] - c["answered"]).total_seconds())
            if calls:
                ph = ",".join(["%s"] * len(by_id))
                for row in tx.all(f"SELECT * FROM voice_links WHERE call_id IN ({ph})", *by_id):
                    by_id[row["call_id"]]["links"].append(row["waybill"])
                for row in tx.all(
                    f"SELECT * FROM voice_recordings WHERE deleted IS NULL AND call_id IN ({ph})", *by_id
                ):
                    by_id[row["call_id"]]["media"].append(row)
            versions = tx.all(
                "SELECT id,author,created,reviewer,reviewed FROM voice_versions ORDER BY created DESC LIMIT 100"
            )
            return dict(
                counts=counts,
                config=cfg.model_dump(),
                knowledge=book.model_dump(),
                revision=rev,
                published=published,
                batches=batches,
                calls=calls,
                versions=versions,
                blocked=[
                    dict(phone=masked(b["phone"]), created=b["created"], reason=b["reason"])
                    for b in tx.all("SELECT * FROM voice_blocklist ORDER BY created DESC")
                ],
            )
