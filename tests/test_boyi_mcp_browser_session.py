"""A local stdio surrogate verifies the launcher contract, with no user browser or private network."""
import asyncio
import os
from pathlib import Path
import sys

import pytest

from scripts import boyi_mcp_workstation as pc


def test_browser_disabled_by_default_and_no_implicit_command_resolution(tmp_path):
    async def run():
        async with pc.browser_session(None) as browser:
            assert browser is None
        for program in ("relative", str(tmp_path), str(tmp_path / "missing"), str(sys.executable) + " --version"):
            with pytest.raises(ValueError):
                async with pc.browser_session(program):
                    pytest.fail("invalid program path")
    asyncio.run(run())


@pytest.mark.skipif(os.name == "nt", reason="uses a Unix test executable")
@pytest.mark.parametrize("valid", [True, False])
def test_explicit_local_bridge_never_inherits_workstation_bearer(tmp_path, monkeypatch, valid):
    program = tmp_path / "test adapter"
    stub = """
import os
import sys
assert len(sys.argv) == 1
assert not any(k.startswith("BOYI_MCP_WORKSTATION_") for k in os.environ)
from mcp.server.fastmcp import FastMCP

mcp = FastMCP("fixture-browser")
@mcp.tool()
def evaluate_script(pageId: int, function: str, dialogAction: str, waitForStableDom: bool):
    assert function == "fixture" and dialogAction == "dismiss" and not waitForStableDom
    return str(pageId)
mcp.run(transport="stdio")
"""
    if not valid:
        stub = stub.replace("pageId: int", "unscoped: str")
    program.write_text("#!" + sys.executable + "\n" + stub, encoding="utf-8")
    program.chmod(0o700)
    monkeypatch.setenv("BOYI_MCP_WORKSTATION_HOST", "example.invalid")
    monkeypatch.setenv("BOYI_MCP_WORKSTATION_KEY", "not-a-real-credential")
    reached = []

    async def run():
        async with pc.browser_session(Path(program)) as browser:
            reached.append(True)
            result = await browser.call_tool("evaluate_script", {"pageId": 19, "function": "fixture",
                                             "dialogAction": "dismiss", "waitForStableDom": False})
            assert not result.isError and result.content[0].text == "19"

    if valid:
        asyncio.run(run())
        assert reached
    else:
        with pytest.raises(Exception):
            asyncio.run(run())
        assert not reached
