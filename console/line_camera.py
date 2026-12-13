"""Single-use camera pairing. No video, audio or business data passes through this broker."""

from __future__ import annotations

import base64
from dataclasses import dataclass
from io import BytesIO
from secrets import token_urlsafe, randbelow
from threading import Lock
from time import monotonic

import segno


class CameraError(ValueError):
    pass


@dataclass
class Pair:
    owner: str
    invite: str
    deadline: float
    pin: str
    phone: str = ""
    approved: bool = False
    offer: str = ""
    answer: str = ""
    generation: int = 0


class CameraBroker:
    def __init__(self, clock=monotonic):
        self.pairs: dict[str, Pair] = {}
        self.lock = Lock()
        self.clock = clock

    def signal(self, body, *, owner=""):
        now = self.clock()
        op = body.get("op")
        if not isinstance(op, str):
            raise CameraError("无效的配对操作。")
        code = str(body.get("pair", ""))
        with self.lock:
            self.pairs = {k: p for k, p in self.pairs.items() if p.deadline > now}
            if owner and op == "create":
                if len(self.pairs) >= 64:
                    raise CameraError("连接较多，请稍后配对。")
                code = token_urlsafe(18)
                p = Pair(owner, token_urlsafe(24), now + 120, f"{randbelow(10000):04d}")
                self.pairs[code] = p
                return {"pair": code, "invite": p.invite, "expires": 120}
            p = self.pairs.get(code)
            if not p or (owner and p.owner != owner):
                raise CameraError("连接已失效，请重新扫码。")
            if not owner:
                if op == "claim" and p.invite and body.get("invite") == p.invite:
                    p.invite = ""
                    p.phone = token_urlsafe(32)
                    return {"phone": p.phone, "pin": p.pin}
                if not p.phone or p.phone != body.get("phone"):
                    raise CameraError("配对码无效或已使用。")
            if op == "end":
                del self.pairs[code]
                return {}
            if owner and op == "approve" and p.phone and not p.approved:
                p.approved = True
                p.deadline = now + 4 * 3600
            elif op in ("offer", "answer") and p.approved and (op == "answer") == bool(owner):
                sdp = body.get("sdp")
                if not isinstance(sdp, str) or not sdp.startswith("v=0") or len(sdp) > 48000 or "m=audio" in sdp:
                    raise CameraError("相机连接格式无效。")
                if owner:
                    if body.get("generation") != p.generation or not p.offer:
                        raise CameraError("连接已更新。")
                    p.answer = sdp
                else:
                    p.generation += 1
                    p.offer, p.answer = sdp, ""
            elif op != "state":
                raise CameraError("请先在电脑上确认连接。")
            return {
                "approved": p.approved,
                "pin": p.pin if p.phone else "",
                "generation": p.generation,
                "sdp": p.offer if owner else p.answer,
            }


broker = CameraBroker()


def camera_request(app, handler, owner=""):
    if not app._require_same_origin_write(handler):
        return
    try:
        size = int(handler.headers.get("Content-Length", "0"))
        if (
            not 0 < size <= 65536
            or not handler.headers.get("Origin")
            or handler.headers.get("Content-Type", "").partition(";")[0] != "application/json"
        ):
            raise CameraError("配对请求无效。")
        body = app._parse_json_body(handler)
        result = broker.signal(body, owner=owner)
        if "invite" in result:
            origin = handler.headers["Origin"]
            url = f"{origin}/line-camera#{result['pair']}.{result.pop('invite')}"
            buf = BytesIO()
            segno.make_qr(url).save(buf, kind="png", scale=5)
            result["qr"] = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()
        app._send_json(handler, 200, {"ok": True, **result})
    except (CameraError, ValueError) as exc:
        app._send_json(
            handler, 400, {"ok": False, "message": str(exc) if isinstance(exc, CameraError) else "请求格式无效。"}
        )
