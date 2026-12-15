"""One station's local dispatch list. No credentials or write access to the TMS."""

import base64
import io
import json
import re
import secrets
import sqlite3
import threading
from decimal import Decimal, InvalidOperation
from pathlib import Path

from PIL import Image
from openpyxl import load_workbook

STATION = "邵阳大祥S站"


class Refused(Exception):
    """Message safe to display to a paired driver."""


def text(value):
    return "" if value is None else str(value).strip()


def read_sheet(path):
    book = load_workbook(path, read_only=True, data_only=True)
    try:
        sheet = book.active
        rows = sheet.iter_rows(values_only=True)
        header = [re.sub(r"^\d{1,2}\.\d{1,2}(?=运单编号)", "", text(v)) for v in next(rows, ())]
        fields = [x for x in header if x]
        if len(set(fields)) != len(fields):
            raise Refused("表头重复，请检查当前工作表")
        required = {"运单编号", "件数", "累计到货件数", "收件地址", "目的站点", "派送方式"}
        if not required.issubset(header):
            raise Refused("当前工作表缺少 " + "、".join(sorted(required.difference(header))))
        result, skipped = {}, 0
        for i, cells in enumerate(rows, 2):
            values = {key: text(v) for key, v in zip(header, cells) if key}
            if not any(values.values()):
                continue
            if values["目的站点"] != STATION or "自提" in values["派送方式"] or values.get("签收状态") == "已签收":
                skipped += 1
                continue
            no = values["运单编号"].upper()
            if (
                not re.fullmatch(r"[A-Z0-9-]{5,40}", no)
                or no.startswith("H")
                or no in result
                or re.fullmatch(r"(?:R\d{11}|RC\d{10}|200\d{7})\d{4}", no)
            ):
                raise Refused(f"第 {i} 行主单号无效或重复，请按文本格式导出主单")
            if not values["收件地址"] or not values["派送方式"] or len(values["收件地址"]) > 400:
                raise Refused(f"第 {i} 行收件地址或派送方式有误")
            flag = values.get("需要回单", "")
            has_number = bool(values.get("回单号"))
            if flag not in ("", "是", "否") or (flag == "否" and has_number):
                raise Refused(f"第 {i} 行回单要求冲突，请核实")
            try:
                total = int(values["件数"])
                count = values["累计到货件数"]
                arrived = int(count) if count and count != "无数据" else None
                if total < 1 or (arrived is not None and not 0 <= arrived <= total):
                    raise ValueError
                lng = lat = None
                if values.get("经度") or values.get("纬度"):
                    lng, lat = float(values["经度"]), float(values["纬度"])
                    if not (73 < lng < 136 and 3 < lat < 54):
                        raise ValueError
                pay = values.get("到付款", "")
                if pay and (not Decimal(pay).is_finite() or Decimal(pay) < 0):
                    raise ValueError
            except (InvalidOperation, ValueError, KeyError) as exc:
                raise Refused(f"第 {i} 行件数、到付或高德坐标有误") from exc
            result[no] = dict(
                no=no,
                address=values["收件地址"],
                goods=values.get("货物名称", ""),
                phone=values.get("收件电话", ""),
                total=total,
                arrived=arrived,
                receipt=True if has_number or flag == "是" else False if flag == "否" else None,
                pay=pay,
                lng=lng,
                lat=lat,
            )
        if not result or len(result) > 3000:
            raise Refused("请核对工作表，单次可导入 1 至 3000 票大祥S站派送货物")
        return result, skipped
    finally:
        book.close()


def picture(value):
    if not isinstance(value, str) or not value.startswith("data:image/jpeg;base64,"):
        raise Refused("照片格式不符")
    raw = base64.b64decode(value.split(",", 1)[1], validate=True)
    with Image.open(io.BytesIO(raw)) as im:
        if im.format != "JPEG" or max(im.size) > 2400 or min(im.size) < 120:
            raise Refused("请核对照片尺寸")
        im.load()
    return raw


class Board:
    def __init__(self, root, printer):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.printer = printer
        self.lock = threading.RLock()
        self.db = sqlite3.connect(self.root / "dispatch.sqlite", check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS drivers (name TEXT PRIMARY KEY, profile TEXT UNIQUE NOT NULL);
            CREATE TABLE IF NOT EXISTS jobs (
                no TEXT PRIMARY KEY, data TEXT, version INTEGER DEFAULT 1, owner TEXT DEFAULT '',
                printed TEXT DEFAULT '', proof TEXT UNIQUE, active INTEGER DEFAULT 1, form BLOB);
        """)

    def profile(self, name):
        with self.lock, self.db:
            self.db.execute("INSERT OR IGNORE INTO drivers VALUES(?,?)", (name, secrets.token_hex(16)))
            return self.db.execute("SELECT profile FROM drivers WHERE name=?", (name,)).fetchone()[0]

    def load(self, rows):
        with self.lock, self.db:
            self.db.execute("UPDATE jobs SET active=0 WHERE owner=''")
            for no, row in rows.items():
                data = json.dumps(row, sort_keys=True, ensure_ascii=False)
                saved = self.db.execute("SELECT * FROM jobs WHERE no=?", (no,)).fetchone()
                if not saved:
                    self.db.execute("INSERT INTO jobs(no,data) VALUES(?,?)", (no, data))
                elif not saved["proof"]:
                    if saved["data"] != data:
                        before = json.loads(saved["data"])
                        if dict(before, arrived=row["arrived"]) == row:
                            self.db.execute("UPDATE jobs SET data=?, version=version+1 WHERE no=?", (data, no))
                        else:
                            self.db.execute(
                                "UPDATE jobs SET data=?, version=version+1,form=NULL,printed='' WHERE no=?", (data, no)
                            )
                    self.db.execute("UPDATE jobs SET active=1 WHERE no=?", (no,))

    def rows(self, name):
        with self.lock:
            result = []
            for job in self.db.execute("SELECT no,data,version,owner,printed,proof FROM jobs WHERE active=1"):
                if job["owner"] and job["owner"] != name:
                    result.append(dict(no=job["no"], owner="other"))
                    continue
                row = json.loads(job["data"])
                if not job["owner"]:
                    row["phone"] = ""
                result.append(
                    dict(
                        row,
                        owner="me" if job["owner"] else "",
                        version=job["version"],
                        print=job["printed"],
                        proof=bool(job["proof"]),
                    )
                )
            return {"name": name, "profile": self.profile(name), "rows": result}

    def set_forms(self, images):
        with self.lock, self.db:
            for no, image in images.items():
                cursor = self.db.execute(
                    "UPDATE jobs SET form=? WHERE no=? AND active=1 AND proof IS NULL", (image, no)
                )
                if not cursor.rowcount:
                    raise Refused("存在不属于当前待送清单的签收联，整批未导入")

    def _checked(self, order):
        job = self.db.execute("SELECT * FROM jobs WHERE no=? AND active=1", (order["no"],)).fetchone()
        if not job or job["version"] != order["version"]:
            raise Refused("运单有变化，请同步清单后重试")
        return job

    def proof(self, name, body):
        with self.lock:
            job = self._checked(body)
            key = body["id"]
            if job["owner"] != name or body["profile"] != self.profile(name) or not re.fullmatch("[a-f0-9]{32}", key):
                raise Refused("请核对照片归属")
            if job["proof"] == key:
                return {"id": key}
            data = json.loads(job["data"])
            if job["proof"] or data["total"] != data["arrived"]:
                raise Refused("货物未齐或已收图，请办公室核实")
            photos = {"签收单": picture(body["sign"])}
            if body.get("receipt"):
                photos["回单"] = picture(body["receipt"])
                if photos["回单"] == photos["签收单"]:
                    raise Refused("回单和签收单照片相同，请核实")
            elif data["receipt"] is True:
                raise Refused("还需要回单照片")
            folder = self.root / "照片" / job["no"] / key
            folder.mkdir(parents=True, exist_ok=True)
            for kind, raw in photos.items():
                path = folder / (kind + ".jpg")
                if path.exists() and path.read_bytes() != raw:
                    raise Refused("同一次提交的照片已变化")
                if not path.exists():
                    tmp = path.with_suffix(".part")
                    tmp.write_bytes(raw)
                    tmp.replace(path)
                if path.read_bytes() != raw:
                    raise Refused("办公室照片未存好")
            with self.db:
                self.db.execute("UPDATE jobs SET proof=? WHERE no=?", (key, job["no"]))
            return {"id": key}

    def operate(self, name, action, body):
        if action == "list":
            return self.rows(name)
        if action == "proof":
            return self.proof(name, body)
        with self.lock:
            orders = body["orders"]
            if not 1 <= len(orders) <= 50 or len({r["no"] for r in orders}) != len(orders):
                raise Refused("请检查所选运单")
            jobs = [self._checked(o) for o in orders]
            if any(j["proof"] for j in jobs):
                raise Refused("已经收图的运单请交办公室核实")
            if action == "claim" and len(jobs) == 1:
                if jobs[0]["owner"]:
                    raise Refused("此单已被领取，请同步清单")
                with self.db:
                    self.db.execute("UPDATE jobs SET owner=?,version=version+1 WHERE no=?", (name, jobs[0]["no"]))
            elif any(j["owner"] != name for j in jobs):
                raise Refused("只能处理自己领取的运单")
            elif action == "release" and len(jobs) == 1:
                with self.db:
                    self.db.execute("UPDATE jobs SET owner='',version=version+1 WHERE no=?", (jobs[0]["no"],))
            elif action == "print":
                if not self.printer:
                    raise Refused("尚未选择打印机，领取已保留")
                reprint = body.get("reprint") is True
                if any(bool(j["printed"]) != reprint for j in jobs) or (reprint and len(jobs) != 1):
                    raise Refused("打印记录有变化，请核对是否需要补打")
                missing = [j["no"][-4:] for j in jobs if not j["form"]]
                if missing:
                    raise Refused("缺少平台原版签收联，整批未打印。尾号 " + "、".join(missing))
                with self.db:
                    self.db.executemany(
                        "UPDATE jobs SET printed='unknown',version=version+1 WHERE no=?", [(j["no"],) for j in jobs]
                    )
                try:
                    self.printer([j["form"] for j in jobs])
                except Exception:
                    return dict(self.rows(name), message="打印结果待核，请检查打印机，勿重复提交")
                with self.db:
                    self.db.executemany("UPDATE jobs SET printed='queued' WHERE no=?", [(j["no"],) for j in jobs])
            else:
                raise Refused("操作无效")
            return self.rows(name)
