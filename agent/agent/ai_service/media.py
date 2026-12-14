"""AES-GCM authenticated private media. Only confirmed HF samples are archived."""

import base64
import io
import os
import re
import wave
from array import array
from datetime import timedelta
from pathlib import Path

from Crypto.Cipher import AES
from .policy import utc
from .store import uid

MAX_MEDIA = 20 * 1024 * 1024


class Tape:
    def __init__(self, rate):
        self.rate = rate
        self.buf = bytearray()

    def append(self, rx, tx):
        if len(rx) != len(tx) or len(rx) % 2 or len(self.buf) + 2 * len(rx) > MAX_MEDIA - 64:
            raise ValueError("录音超出上限或音频长度错误")
        left = array("h", rx)
        out = array("h", [0]) * (len(left) * 2)
        out[::2] = left
        out[1::2] = array("h", tx)
        self.buf.extend(out.tobytes())

    def wav(self):
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setparams((2, 2, self.rate, 0, "NONE", "not compressed"))
            w.writeframes(self.buf)
        return buf.getvalue()


class Vault:
    def __init__(self, root, key):
        self.root = Path(root) if root else None
        try:
            self.key = base64.b64decode(key, validate=True)
        except ValueError:
            self.key = b""

    @property
    def ready(self):
        return bool(self.root and self.root.is_absolute() and len(self.key) == 32)

    def path(self, rid):
        if not self.ready or not re.fullmatch("[0-9a-f]{32}", rid):
            raise ValueError("录音目录或密钥不可用")
        return self.root / (rid + ".gcm")

    def put(self, store, call, data, days, kind="AI", actor="device"):
        if len(data) > MAX_MEDIA:
            raise ValueError("录音文件太大")
        if data.startswith(b"RIFF") and data[8:12] == b"WAVE":
            mime = "audio/wav"
        elif data[4:8] == b"ftyp":
            mime = "audio/mp4"
        elif data.startswith((b"ID3", b"\xff\xfb", b"\xff\xf3")):
            mime = "audio/mpeg"
        else:
            raise ValueError("请补传 WAV、M4A 或 MP3")
        rid = uid()
        path = self.path(rid)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        cipher = AES.new(self.key, AES.MODE_GCM)
        cipher.update((rid + call).encode())
        body, tag = cipher.encrypt_and_digest(data)
        try:
            with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as f:
                f.write(cipher.nonce + tag + body)
            with store.tx() as tx:
                row = tx.one("SELECT media_state,handover,ended FROM voice_calls WHERE id=%s FOR UPDATE", call)
                if row["media_state"] == "REFUSED" or (kind == "MANUAL" and not (row["handover"] and row["ended"])):
                    raise ValueError("该通话不接受补传")
                tx.run(
                    "INSERT INTO voice_recordings(id,call_id,kind,mime,created,expires) VALUES(%s,%s,%s,%s,%s,%s)",
                    rid,
                    call,
                    kind,
                    mime,
                    utc(),
                    utc() + timedelta(days=days),
                )
                tx.audit(actor, "record." + kind, rid)
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        return rid

    def get(self, store, rid, actor):
        with store.tx() as tx:
            row = tx.one(
                "SELECT * FROM voice_recordings WHERE id=%s AND deleted IS NULL AND (hold=1 OR expires>%s)", rid, utc()
            )
            tx.audit(actor, "play", rid)
        raw = self.path(rid).read_bytes()
        cipher = AES.new(self.key, AES.MODE_GCM, nonce=raw[:16])
        cipher.update((rid + row["call_id"]).encode())
        data = cipher.decrypt_and_verify(raw[32:], raw[16:32])
        return {"mime": row["mime"], "audio": base64.b64encode(data).decode()}

    def expire(self, store):
        with store.tx() as tx:
            rows = tx.all(
                "SELECT id FROM voice_recordings WHERE hold=0 AND deleted IS NULL AND expires<=%s LIMIT 200 FOR UPDATE",
                utc(),
            )
            for row in rows:
                self.path(row["id"]).unlink(missing_ok=True)
                tx.run("UPDATE voice_recordings SET deleted=%s WHERE id=%s", utc(), row["id"])
                tx.audit("scheduler", "expire", row["id"])
