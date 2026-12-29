"""Opt-in desktop stdio entry. Optional operator-selected browser MCP, no background tasks."""
from __future__ import annotations

import argparse
import asyncio
from contextlib import asynccontextmanager
import ipaddress
import logging
import os
from pathlib import Path
import re
import sys

import httpx
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client

_NET = ipaddress.ip_network("100.64.0.0/10")
_HOST = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+ts\.net")


def _target(host):
    name, colon, port = host.partition(":")
    if not name or len(name) > 253 or (colon and (not re.fullmatch(r"[1-9][0-9]{0,4}", port) or int(port) > 65535)):
        raise ValueError
    if not _HOST.fullmatch(name):
        address = ipaddress.IPv4Address(name)
        if address not in _NET or name != str(address):
            raise ValueError
    if port == "443":
        raise ValueError  # The SDK normalizes default ports. Match the server's exact Host.
    return "https://" + host + "/mcp"


@asynccontextmanager
async def private_session(host, credential, *, transport=None, tls_name=""):
    url = _target(host)
    if tls_name and (host, tls_name) != ("100.107.181.3:19443", "boyi.homes"):
        raise ValueError
    if not re.fullmatch(r"[A-Za-z0-9._~-]{43,256}", credential):
        raise ValueError

    async def authorize(request):
        if (str(request.url) != url or request.method != "POST" or request.headers.get("host") != host
                or "origin" in request.headers):
            raise ValueError
        if tls_name:
            # Dial the fixed Tailscale IP only. Check the current certificate chain
            # and name with the system trust store. No DNS fallback or redirects.
            request.extensions["sni_hostname"] = tls_name
        request.headers["Authorization"] = "Bearer " + credential

    revoked = False

    async def observe(response):
        nonlocal revoked
        if response.status_code in (401, 403):
            revoked = True

    try:
        async with httpx.AsyncClient(
            transport=transport, trust_env=False, follow_redirects=False, timeout=httpx.Timeout(380, connect=10),
            event_hooks={"request": [authorize], "response": [observe]},
        ) as http:
            async with streamable_http_client(url, http_client=http, terminate_on_close=False) as (reader, writer, _):
                async with ClientSession(reader, writer) as client:
                    info = await asyncio.wait_for(client.initialize(), 20)
                    if info.serverInfo.name != "boyi-logistics":
                        raise ValueError
                    yield client
    except Exception:
        # Streamable HTTP closes its task group on a denied request. Do not
        # reconnect behind the operator's back or expose transport diagnostics.
        if revoked:
            raise PermissionError("客户端授权已失效。已断开连接，请核对原执行记录。") from None
        raise


@asynccontextmanager
async def browser_session(program):
    """One trusted local launcher chosen at startup. No shell, caller flags, bearer or browser logs."""
    if program is None:
        yield None
        return
    path = Path(program)
    if not path.is_absolute() or path.drive.startswith("\\\\") or not path.is_file():
        raise ValueError
    path = path.resolve(strict=True)
    if (not os.access(path, os.X_OK) or path.drive.startswith("\\\\")
            or (os.name == "nt" and path.suffix.lower() != ".exe")):
        raise ValueError
    spec = StdioServerParameters(command=str(path), args=[], env={}, cwd=str(path.parent))
    with open(os.devnull, "w", encoding="utf-8") as quiet:
        async with stdio_client(spec, errlog=quiet) as streams, ClientSession(*streams) as browser:
            await asyncio.wait_for(browser.initialize(), 20)
            manifest = await asyncio.wait_for(browser.list_tools(), 10)
            matches = [tool for tool in manifest.tools if tool.name == "evaluate_script"]
            if manifest.nextCursor or len(matches) != 1:
                raise ValueError
            schema = matches[0].inputSchema
            fields = {"function", "pageId", "waitForStableDom", "dialogAction"}
            if (schema.get("type") != "object" or not fields <= schema.get("properties", {}).keys()
                    or not set(schema.get("required", [])) <= fields):
                raise ValueError
            yield browser


async def main(browser_program=None):
    from scripts.boyi_mcp_assistant import serve

    # The launcher injects both values. Never load project files or pass credentials in arguments.
    host = os.getenv("BOYI_MCP_WORKSTATION_HOST", "")
    credential = os.getenv("BOYI_MCP_WORKSTATION_KEY", "")
    async with private_session(host, credential) as private, browser_session(browser_program) as browser:
        await serve(private, chrome=browser)


if __name__ == "__main__":
    for name in ("mcp", "httpx", "httpcore"):
        logging.getLogger(name).addHandler(logging.NullHandler())
        logging.getLogger(name).propagate = False
    parser = argparse.ArgumentParser(description="博益物流运输工作站。只使用启动器提供的私网授权。")
    parser.add_argument("--browser-program", help="可选的本地浏览器 MCP 启动程序绝对路径，不传则不访问浏览器。")
    options = parser.parse_args()
    try:
        asyncio.run(main(options.browser_program))
    except KeyboardInterrupt:
        pass
    except PermissionError:
        sys.exit("客户端授权已失效。已断开连接，请核对原执行记录。")
    except Exception:
        sys.exit("无法启动博益工作站。请检查私网连接、客户端授权、证书和可选的本地浏览器连接。")
