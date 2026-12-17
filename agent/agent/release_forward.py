"""One-shot transfer of an HTTP request that never entered the old Agent."""
from __future__ import annotations

from contextlib import aclosing
import json

import httpx
from pymysql import MySQLError
from starlette.responses import JSONResponse

from shared.release_slot import SlotIdentity, slot_request

_PORTS = {"A": 9001, "B": 9002}
_FORWARDED = b"x-boyi-slot-forwarded"
_HOP = {b"connection", b"keep-alive", b"proxy-authenticate", b"proxy-authorization",
        b"te", b"trailer", b"transfer-encoding", b"upgrade", b"proxy-connection"}


def _headers(headers):
    excluded = set(_HOP)
    for key, value in headers:
        if key.lower() == b"connection":
            excluded.update(item.strip().lower() for item in value.split(b","))
    return [(k.lower(), v) for k, v in headers if k.lower() not in excluded]


def can_forward(scope):
    client = scope.get("client")
    path = scope.get("raw_path") or b""
    return (scope["type"] == "http" and client and client[0] in ("127.0.0.1", "::1")
            and path.startswith(b"/") and not path.startswith(b"//")
            and not any(k.lower() in (_FORWARDED, b"upgrade") for k, _ in scope.get("headers", ())))


def confirmed_port(identity, lease, pool):
    """Cross-check the release journal, committed route and both live views of GET_LOCK."""
    root = identity.root
    try:
        journal = json.loads((root / "handover.json").read_text(encoding="utf-8"))
        if (journal["phase"] not in {"committed", "draining", "complete"}
                or journal["old"]["agent"] != identity.target()):
            return None
        current = json.loads((root / "current.json").read_text(encoding="utf-8"))
        new = journal["new"]["agent"]
        target = SlotIdentity("agent", new["slot"], new["sha"], "candidate", root, new["epoch"])
        if (new != current["agent"] or target.target() != new or target.slot == identity.slot
                or target.epoch != journal["epoch"] or target.epoch <= identity.epoch):
            return None
        status = slot_request(target, timeout=1.5)
        proof = status["evidence"]
        owner = proof.get("owner_id")
        if (status["state"] != "active" or status["accepting"] is not True
                or type(owner) is not int or owner < 1 or proof["session_id"] != owner
                or not all(proof.get(k) is True for k in ("owns_lock", "business_started", "wechat_ready"))):
            return None
        previous = lease.evidence(pool)
        if previous == {"owner_id": owner, "session_id": None, "owns_lock": False}:
            return _PORTS[target.slot]
    except (OSError, RuntimeError, KeyError, TypeError, ValueError, MySQLError):
        return None
    return None


async def forward_once(port, scope, receive, send):
    if port not in _PORTS.values() or not can_forward(scope):
        raise ValueError("Unverified handover request")
    raw = scope["raw_path"]
    if scope.get("query_string"):
        raw += b"?" + scope["query_string"]
    try:
        url = httpx.URL(scheme="http", host="127.0.0.1", port=port, raw_path=raw)
        if url.raw_path != raw:
            raise ValueError("Path normalization would invalidate the signed request")
    except (httpx.InvalidURL, ValueError):
        return await JSONResponse({"error": "invalid_request_target"}, status_code=400)(scope, receive, send)

    async def body():
        while True:
            message = await receive()
            if message["type"] != "http.request":
                raise RuntimeError("Client disconnected during handover")
            yield message.get("body", b"")
            if not message.get("more_body"):
                break

    started = False
    # No proxy discovery, redirects, transport retries or middleware replay.
    # Stream uploads and downloads; keep the original path, query and signature.
    try:
        request = httpx.Request(
            scope["method"], url,
            headers=[*_headers(scope["headers"]), (_FORWARDED, b"1")],
            content=body(), extensions={"timeout": httpx.Timeout(120.0, connect=1.0).as_dict()},
        )
        async with httpx.AsyncHTTPTransport(retries=0, trust_env=False) as transport:
            async with aclosing(await transport.handle_async_request(request)) as response:
                await send({"type": "http.response.start", "status": response.status_code,
                            "headers": _headers(response.headers.raw)})
                started = True
                async for chunk in response.aiter_raw():
                    await send({"type": "http.response.body", "body": chunk, "more_body": True})
                await send({"type": "http.response.body", "body": b""})
    except httpx.HTTPError:
        if started:
            raise
        await JSONResponse({"error": "handover_delivery_unconfirmed"}, status_code=502)(scope, receive, send)
