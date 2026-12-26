"""Closed keyword-only queries over SDK, registered read adapter and isolated original-page protocols."""
import asyncio
from dataclasses import replace
import json
import secrets
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from agent.boyi_mcp import after_sales, site_lookup as sites
from agent.boyi_mcp.http import ReadOnlyBusiness, parse_grants
from agent.tms_runtime.direct_business import DirectBusinessService
from agent.tms_runtime.scripts import original_page_processing as original
from agent.tool_registry import ToolRegistry
from tests.test_boyi_mcp_after_sales import VIEWER
from tests.test_boyi_mcp_batch import _session
from tests.test_boyi_mcp_server import _app, _grant, PERSON

OWNER = replace(VIEWER, console={"customer_service": "operate"}, person_id=PERSON)


@pytest.fixture(scope="module")
def registry():
    return ToolRegistry()


def _binding(key):
    return {**_grant(key), "tools": [sites.NAME], "platforms": list(sites.PLATFORMS)}


@pytest.mark.parametrize("platform", sites.PLATFORMS)
@pytest.mark.parametrize("case", ["found", "overlap", "ambiguous", "empty", "unknown_total", "partial", "malformed",
                                  "mismatch", "aborted", "invalid_row", "clipped", "scope", "expiry"])
def test_actual_mcp_and_registered_search(monkeypatch, registry, platform, case):
    key = secrets.token_urlsafe(32)
    accounts = ["office-1", "office-2"] if case in ("overlap", "ambiguous", "aborted", "expiry") else ["office-1"]
    monkeypatch.setattr(after_sales, "_accounts", lambda *_: accounts)
    app = _app(key, binding=_binding(key), connection_factory=Mock())
    app.state.access = replace(VIEWER, person_id=PERSON) if case == "scope" else OWNER
    reads = []
    monkeypatch.setattr(original.base, "_resolve_ronghui_page_context", lambda *_: {})
    monkeypatch.setattr(original, "_save", Mock(side_effect=AssertionError("lookup cannot save")))

    async def read(*, operation, account_ids, handler):
        assert operation == sites.OPERATION and account_ids == (accounts[len(reads)],)
        reads.append(account_ids[0])
        return await handler()

    async def target(name, request, **kwargs):
        params = request.params
        assert name == "customer_service_problem" and params["action"] == "lookup" and params["platform"] == platform
        assert params["kind"] == "site" and params["operation"] == "search"
        assert params["payload"] == {"key": "隆回"} and params["item"] == {"external_id": "隆回"}
        if case == "aborted" and len(reads) == 2:
            raise TimeoutError
        if case == "expiry":
            app.state.access = replace(OWNER, agent={})
        name = "隆回转运站" if case == "ambiguous" and len(reads) == 2 else "隆回网点"
        row = {"SITE_CODE": "SY01", "SITE_NAME": name} if platform == "ronghui" else {"org_id": "SY01", "org_name": name}
        row["phone"] = "private-raw-data"
        rows = [row] if case != "empty" else []
        if case == "partial":
            rows = [{**row, "SITE_CODE": str(i), "org_id": str(i)} for i in range(20)]
        source = {"rows": rows, "total": len(rows)}
        if case == "unknown_total":
            source.pop("total")
        if case == "malformed":
            source.pop("rows")
        if case == "invalid_row":
            source["rows"] = [None]
        if case in ("clipped", "partial"):
            source["total"] = 21
        if platform == "ronghui":
            def find(_, __, call, inputs, *, paged, include_total):
                assert call == "FIND_SITE_ALL_COMBOBOX" and paged and include_total and inputs["key"] == "隆回"
                return source
            monkeypatch.setattr(original, "_find", find)
        else:
            def fetch(_, url, data):
                assert url == original.YUNDA_SITE_URL and data == {"keyword": "隆回", "page": 1, "rows": 20}
                return source
            monkeypatch.setattr(original, "_inms", fetch)
        found = original.run(platform, "lookup", object(), params)
        requested = "wrong" if case == "mismatch" else params["account_id"]
        return 200, {"ok": True, "data": {**found, "action": "lookup", "platform": platform, "account_id": requested}}

    service = DirectBusinessService(registry=registry, invocation_service=SimpleNamespace(call_read=read),
                                    target_executor=target)
    app.state.boyi_mcp = replace(app.state.boyi_mcp, business=ReadOnlyBusiness(service))

    async def run():
        async with _session(app, key) as client:
            target = {"platform": platform, "keyword": "隆回"}
            if case == "scope":
                assert not (await client.list_tools()).tools
                return
            tools = (await client.list_tools()).tools
            assert len(tools) == 1 and tools[0].name == sites.NAME and tools[0].annotations.readOnlyHint
            for patch in ({"operation": "reply"}, {"account_id": "other"}, {"platform": "best"},
                          {"keyword": "13800000000"}, {"keyword": "x\n"}, {"keyword": "..."}, {"payload": {}}):
                assert (await client.call_tool(sites.NAME, {**target, **patch})).isError
            assert not reads
            reply = await client.call_tool(sites.NAME, target)
            assert "private-raw-data" not in reply.content[0].text and "office-1" not in reply.content[0].text
            if case in {"mismatch", "aborted", "malformed", "invalid_row", "clipped", "expiry"}:
                assert reply.isError
                return
            assert not reply.isError, reply
            found = reply.structuredContent
            assert found["selected"] is None and not found["executed"]
            status = {"empty": "no_data", "unknown_total": "incomplete", "partial": "incomplete",
                      "ambiguous": "ambiguous"}.get(case, "read")
            assert found["status"] == status and found["complete"] is (status != "incomplete")
            assert found["returned"] == {"ambiguous": 2, "empty": 0, "partial": 20}.get(case, 1)
    asyncio.run(run())
    original._save.assert_not_called()
    assert reads == ([] if case == "scope" else accounts[:1] if case == "expiry" else accounts)


def test_final_adapter_does_not_offer_generic_lookups():
    business = SimpleNamespace(invoke=AsyncMock())
    final = ReadOnlyBusiness(business, service_queries=True)
    params = {"platform": "ronghui", "kind": "site", "operation": "search", "account_id": "office",
              "item": {"external_id": "隆回"}, "payload": {"key": "隆回"}}
    for patch in ({"operation": "contact"}, {"kind": "problem"}, {"kind": "complaint_form"},
                  {"item": {"external_id": "other"}}, {"payload": {"key": "隆回", "action": "process"}}):
        with pytest.raises(PermissionError):
            asyncio.run(final.invoke(sites.OPERATION, {**params, **patch}))
    business.invoke.assert_not_awaited()
    with pytest.raises(ValueError):
        parse_grants(json.dumps([{**_binding(secrets.token_urlsafe(32)), "platforms": ["best"]}]))
