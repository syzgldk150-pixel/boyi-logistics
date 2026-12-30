"""One local preview, served to a single top-level browser navigation in this WSL session."""
from __future__ import annotations

import html
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import secrets
import subprocess
import threading
import time

from shared.problem_registration import checked, settings

_STATIC = Path(__file__).resolve().parents[2] / "console" / "static"
_POWERSHELL = "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"
_LOCK = threading.Lock()


def _attr(values):
    return html.escape(json.dumps(values, ensure_ascii=False, allow_nan=False), quote=True)


def _page(draft, nonce):
    style = (_STATIC / "problem_review.css").read_text(encoding="utf-8")
    script = (_STATIC / "problem_review.js").read_text(encoding="utf-8")
    return (
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<title>问题件核对 · 博益物流</title>'
        f'<style nonce="{nonce}">{style}</style></head><body class="problem-workstation">'
        f'<main data-problem-review data-local="1" data-config="{_attr(settings())}" data-draft="{_attr(draft)}"></main>'
        f'<script nonce="{nonce}">{script}</script></body></html>'
    ).encode()


def _launch(url):
    # Use ShellExecute for an explicitly requested interactive window only. Nothing from the draft
    # is part of a filename, command, URL or query string. Do not pass the WSL process environment.
    subprocess.run(
        [_POWERSHELL, "-NoProfile", "-NonInteractive", "-Command",
         "$ErrorActionPreference = 'Stop'; Start-Process -FilePath ([Console]::ReadLine())"],
        input=(url + "\n").encode("ascii"), check=True, timeout=8, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, env={"PATH": "/usr/bin:/bin", **{k: os.environ[k] for k in ("WSL_INTEROP", "WSL_DISTRO_NAME") if k in os.environ}},
    )


def open_window(args, *, launch=_launch, lifetime=24):
    draft = checked(args)
    if not _LOCK.acquire(blocking=False):
        raise RuntimeError("已有窗口正在打开。")
    try:
        _serve(draft, launch, lifetime)
    finally:
        _LOCK.release()


def _serve(draft, launch, lifetime):
    # Only this unguessable path can consume the document. No assets, directories, POSTs, or CORS.
    route = "/" + secrets.token_hex(24)
    nonce = secrets.token_hex(20)
    body = _page(draft, nonce)
    delivered = False

    class Window(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(2)
            super().setup()

        def log_message(self, *args):
            pass

        def do_GET(self):
            nonlocal delivered
            if (self.path != route or self.headers.get_all("Host") != [authority]
                    or self.headers.get("Sec-Fetch-Mode") != "navigate"
                    or self.headers.get("Sec-Fetch-Dest") != "document"
                    or self.headers.get("Sec-Fetch-Site") != "none"
                    or self.headers.get("Origin") or self.headers.get("Referer")
                    or self.headers.get("Purpose") or self.headers.get("Sec-Purpose")
                    or self.client_address[0] != "127.0.0.1" or delivered):
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Cache-Control", "no-store, private")
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy",
                             f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; "
                             "connect-src 'none'; img-src blob:; object-src 'none'; frame-ancestors 'none'; "
                             "form-action 'none'; base-uri 'none'")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            delivered = True

    class Loopback(HTTPServer):
        def handle_error(self, request, client_address):
            pass

    with Loopback(("127.0.0.1", 0), Window) as server:
        authority = f"127.0.0.1:{server.server_port}"
        server.timeout = 0.25
        launch("http://" + authority + route)
        deadline = time.monotonic() + lifetime
        while not delivered and time.monotonic() < deadline:
            server.handle_request()
    if not delivered:
        raise TimeoutError
