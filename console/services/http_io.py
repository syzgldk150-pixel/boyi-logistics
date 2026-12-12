"""HTTP transport shared by Console routes, independent of business services."""
from __future__ import annotations

import cgi
import gzip
import html
import json
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler
from typing import Any
from urllib.parse import parse_qs, quote


def _accepts_content_encoding(header_value: str, encoding: str) -> bool:
    explicit_quality: float | None = None
    wildcard_quality: float | None = None
    for item in header_value.lower().split(","):
        parts = [part.strip() for part in item.split(";") if part.strip()]
        if not parts:
            continue
        quality = 1.0
        for parameter in parts[1:]:
            name, separator, value = parameter.partition("=")
            if name.strip() != "q" or not separator:
                continue
            try:
                quality = float(value.strip())
            except ValueError:
                quality = 0.0
        if parts[0] == encoding:
            explicit_quality = quality
        elif parts[0] == "*":
            wildcard_quality = quality
    selected_quality = explicit_quality if explicit_quality is not None else wildcard_quality
    return selected_quality is not None and selected_quality > 0


class ConsoleHTTPIO:
    def _parse_multipart_form(self, handler: BaseHTTPRequestHandler):
        return cgi.FieldStorage(
            fp=handler.rfile,
            headers=handler.headers,
            environ={
                "REQUEST_METHOD": "POST",
                "CONTENT_TYPE": handler.headers.get("Content-Type", ""),
                "CONTENT_LENGTH": handler.headers.get("Content-Length", "0"),
            },
        )

    def _parse_urlencoded_form(self, handler: BaseHTTPRequestHandler) -> dict[str, str]:
        content_length = int(handler.headers.get("Content-Length", "0"))
        body = handler.rfile.read(content_length).decode("utf-8")
        parsed = parse_qs(body, keep_blank_values=True)
        return {key: values[-1] if values else "" for key, values in parsed.items()}

    def _parse_json_body(self, handler: BaseHTTPRequestHandler) -> dict[str, Any]:
        content_length = int(handler.headers.get("Content-Length", 0))
        raw = handler.rfile.read(content_length) if content_length else b""
        if not raw:
            return {}
        try:
            body = json.loads(raw.decode("utf-8"))
        except Exception:
            return {}
        return body if isinstance(body, dict) else {}

    def _read_request_body(self, handler: BaseHTTPRequestHandler) -> bytes:
        content_length = int(handler.headers.get("Content-Length", 0) or 0)
        return handler.rfile.read(content_length) if content_length else b""

    def _redirect(
        self,
        handler: BaseHTTPRequestHandler,
        location: str,
        headers: list[tuple[str, str]] | None = None,
    ) -> None:
        handler.send_response(HTTPStatus.SEE_OTHER)
        handler.send_header("Location", location)
        for header_name, header_value in headers or []:
            handler.send_header(header_name, header_value)
        handler.end_headers()

    def _redirect_with_message(
        self,
        handler: BaseHTTPRequestHandler,
        location: str,
        message: str,
        kind: str = "info",
    ) -> None:
        separator = "&" if "?" in location else "?"
        encoded_message = quote(message)
        self._redirect(handler, f"{location}{separator}message={encoded_message}&kind={kind}")

    def _send_html(self, handler: BaseHTTPRequestHandler, body: str, status: HTTPStatus = HTTPStatus.OK) -> None:
        self._send_bytes(
            handler,
            status,
            body.encode("utf-8"),
            "text/html; charset=utf-8",
            cache_control="no-store",
        )

    def _send_text(self, handler: BaseHTTPRequestHandler, status: HTTPStatus, text: str) -> None:
        payload = html.escape(text).encode("utf-8")
        self._send_bytes(handler, status, payload, "text/plain; charset=utf-8")

    def _send_json(self, handler: BaseHTTPRequestHandler, status: HTTPStatus, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_bytes(
            handler,
            status,
            body,
            "application/json; charset=utf-8",
            cache_control="no-store",
        )

    def _send_bytes(
        self,
        handler: BaseHTTPRequestHandler,
        status: HTTPStatus,
        payload: bytes,
        content_type: str,
        cache_control: str | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        response_payload = payload
        response_headers = dict(extra_headers or {})
        content_type_base = content_type.partition(";")[0].strip().lower()
        compressible = (
            content_type_base.startswith("text/")
            or content_type_base in {
                "application/javascript",
                "application/json",
                "application/xml",
                "image/svg+xml",
            }
        )
        request_headers = getattr(handler, "headers", {}) or {}
        accept_encoding = str(request_headers.get("Accept-Encoding", "") or "").lower()
        if len(payload) >= 1024 and compressible and _accepts_content_encoding(accept_encoding, "gzip"):
            compressed_payload = gzip.compress(payload, compresslevel=6, mtime=0)
            if len(compressed_payload) < len(payload):
                response_payload = compressed_payload
                response_headers["Content-Encoding"] = "gzip"
                vary_values = {
                    value.strip()
                    for value in response_headers.get("Vary", "").split(",")
                    if value.strip()
                }
                vary_values.add("Accept-Encoding")
                response_headers["Vary"] = ", ".join(sorted(vary_values))
        handler.send_response(status)
        handler.send_header("Content-Type", content_type)
        if "X-Content-Type-Options" not in response_headers:
            handler.send_header("X-Content-Type-Options", "nosniff")
        if cache_control:
            handler.send_header("Cache-Control", cache_control)
        for name, value in response_headers.items():
            handler.send_header(name, value)
        handler.send_header("Content-Length", str(len(response_payload)))
        handler.end_headers()
        from shared.read_performance import stage
        with stage("send_ms"):
            handler.wfile.write(response_payload)
