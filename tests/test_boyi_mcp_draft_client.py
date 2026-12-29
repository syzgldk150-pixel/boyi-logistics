"""The local client never accepts open-ended tools, destinations or retries."""
import asyncio
from contextlib import asynccontextmanager
import secrets
from types import SimpleNamespace
from uuid import uuid4

from mcp import types
from mcp.shared.memory import create_connected_server_and_client_session as connect
import pytest

from agent.boyi_mcp.draft_protocol import CREATE, STATUS, TOOLS
from scripts import boyi_mcp_draft_client as client
from scripts.boyi_mcp_workstation import private_session


@pytest.mark.parametrize("host,cert", [
    ("100.100.0.2:19443", client.CERTIFICATE), (client.HOST, "another.example"),
    ("public.invalid", client.CERTIFICATE), (client.HOST, "boyi.homes:443"),
])
def test_cannot_override_private_ip_or_tls_name(host, cert):
    async def run():
        with pytest.raises(ValueError):
            async with private_session(host, secrets.token_urlsafe(32), tls_name=cert):
                pytest.fail("unexpected connection")
    asyncio.run(run())


@pytest.mark.parametrize("problem", [
    "connect", "timeout", "mismatch", "url", "status", "grant", "unexpected_request",
    "free_text", "bad_label", "duplicate", "missing_receiver", "malformed",
])
def test_client_failure_is_private_and_never_retries(problem):
    calls = []
    transfer = str(uuid4())
    args = {"transfer_id": transfer, "message": "不应回显的虚构资料"}

    class Private:
        async def list_tools(self):
            tools = [types.Tool(**item, annotations=types.ToolAnnotations(readOnlyHint=item["name"] == STATUS))
                     for item in TOOLS]
            if problem == "grant":
                tools[0].inputSchema = {"type": "object"}
            return types.ListToolsResult(tools=tools)

        async def call_tool(self, name, params):
            calls.append(name)
            if problem == "timeout":
                raise TimeoutError(args["message"])
            data = {"status": "draft_verified", "transfer_id": transfer, "order_id": "a5e5d364-b784-5567-aeed-a65bf10d404e",
                    "retry_allowed": False, "issued_by_agent": False, "price_accepted": False, "submitted": False}
            data["review_path"] = "/ocr/boyi/frame#draft=" + data["order_id"]
            data["missing"] = []
            if problem == "free_text":
                return SimpleNamespace(structuredContent={"code": "CHECK_FAILED", "message": args["message"]}, isError=True)
            if problem == "bad_label":
                data["missing"] = [args["message"]]
            if problem == "duplicate":
                data["missing"] = ["发货人", "发货人"]
            if problem == "missing_receiver":
                data["missing"] = ["收货人"]
            if problem == "malformed":
                data["missing"] = {}
            if problem == "mismatch":
                data["transfer_id"] = str(uuid4())
            if problem == "url":
                data["review_path"] = "https://another.example/"
            if problem == "status":
                data["submitted"] = True
            return SimpleNamespace(structuredContent=data, isError=False)

    @asynccontextmanager
    async def remote():
        if problem == "connect":
            raise OSError(args["message"])
        yield Private()

    async def run():
        async with connect(client.build_client(remote)) as session:
            if problem == "unexpected_request":
                args["confirm"] = True
            reply = await session.call_tool(CREATE, args)
            assert reply.isError and args["message"] not in str(reply)
            assert not reply.structuredContent["retry_allowed"]
            if problem in {"connect", "grant", "unexpected_request"}:
                assert not calls
            elif problem == "free_text":
                assert calls == [CREATE] and reply.structuredContent["status"] == "blocked"
            else:
                assert calls == [CREATE] and reply.structuredContent["status"] == "unknown"
                assert reply.structuredContent["transfer_id"] == transfer
    asyncio.run(run())
