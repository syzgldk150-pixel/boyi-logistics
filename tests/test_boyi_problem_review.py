"""Only synthetic drafts. No Windows launch or external source."""
import asyncio
from contextlib import asynccontextmanager
from concurrent.futures import ThreadPoolExecutor
import http.client
from contextlib import closing
from queue import Queue
from urllib.parse import urlsplit

import pytest
from mcp.shared.memory import create_connected_server_and_client_session as connected

from scripts import boyi_mcp_unified as unified, boyi_problem_review as window
from shared import problem_registration as problem

DRAFT = {"platform": "ronghui", "account_id": "price_default", "waybill_no": "R12345678901",
         "content": "原始情况</script><script>window.bad = true</script>"}


@pytest.mark.parametrize("bad", [
    {"account_id": "yunda_default"}, {"account_id": "other"}, {"content": " "},
    {"waybill_no": "R123"}, {"waybill_no": "82012345678"},
    {"notify_site_codes": ["10", "10"]}, {"notify_site_codes": ["../"]}, {"confirmed": True},
    {"image_path": "any"}, {"url": "https://example.invalid"}, {"image_base64": "xx"}, {"account_id": []},
    {"owner_type": "非法\n内容"}, {"content": "\u202e反向"}, {"content": "\ud800"},
    {"content": "😀" * 251}, {"category": 101}, {"notify_site_codes": [1]},
])
def test_untrusted_fields_never_select_a_target_or_authorize_a_write(bad):
    with pytest.raises(ValueError):
        problem.summary({**DRAFT, **bad})


def test_available_sites_and_original_constraints():
    assert len(problem.account_options()) == 6
    yd = {**DRAFT, "platform": "yunda", "account_id": "yunda_default", "waybill_no": "123456789"}
    assert problem.summary(yd)["missing"] == ["category", "notify_site_codes"]
    assert "专用" in problem.summary({**yd, "category": "572"})["message"]
    for change in ({"notify_site_codes": ["ab"]}, {"owner_type": "类型"}, {"category": "类型"},
                   {"waybill_no": "12345678901"}, {"waybill_no": "000123456"}):
        with pytest.raises(ValueError):
            problem.summary({**yd, **change})
    best = {**DRAFT, "platform": "best", "account_id": "best_default", "waybill_no": "82000000001"}
    assert problem.summary(best)["write_enabled"] is False
    assert "本人" in problem.summary(best)["message"]
    with pytest.raises(ValueError):
        problem.summary({**best, "notify_site_codes": ["12"]})


def test_closed_mcp_schema_redacts_original_and_never_connects(monkeypatch):
    opened, connected_to_server = [], []
    monkeypatch.setattr(window, "open_window", opened.append)

    @asynccontextmanager
    async def forbidden():
        connected_to_server.append(True)
        raise AssertionError
        yield

    async def run():
        async with unified.unified(forbidden) as app, connected(app) as session:
            # MCP discovery verifies the read-only connection independently of all tool arguments.
            await session.list_tools()
            connected_to_server.clear()
            for name in (problem.PREPARE, problem.REVIEW):
                for change in ({"confirmed": True}, {"filename": "x"}, {"account_id": "best_default"}):
                    reply = await session.call_tool(name, {**DRAFT, **change})
                    assert reply.isError and not reply.structuredContent["executed"]
                reply = await session.call_tool(name, DRAFT)
                result = reply.structuredContent
                assert not reply.isError and result["executed"] is result["source_verified"] is False
                assert "原始情况" not in str(reply) and DRAFT["waybill_no"] not in str(reply)
                assert result["status"] == ("preview" if name == problem.PREPARE else "review_page_delivered")

    asyncio.run(run())
    assert opened == [DRAFT] and not connected_to_server


def test_single_browser_navigation_only():
    launches = Queue()
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(window.open_window, DRAFT, launch=launches.put, lifetime=3)
        url = urlsplit(launches.get(timeout=2))
        assert url.hostname == "127.0.0.1" and not url.query and DRAFT["waybill_no"] not in url.path
        headers = {"Sec-Fetch-Site": "none", "Sec-Fetch-Dest": "document", "Sec-Fetch-Mode": "navigate"}

        def send(path, **extra):
            with closing(http.client.HTTPConnection(url.hostname, url.port, timeout=2)) as conn:
                conn.request("GET", path, headers={**headers, **extra})
                r = conn.getresponse()
                return r.status, dict(r.headers), r.read().decode()

        for path, extra in [("/", {}), (url.path, {"Host": "other"}), (url.path, {"Origin": "null"}),
                            (url.path, {"Sec-Fetch-Site": "cross-site"}), (url.path, {"Purpose": "prefetch"}),
                            (url.path, {"Sec-Fetch-Dest": "iframe"})]:
            status, _, body = send(path, **extra)
            assert status == 404 and DRAFT["waybill_no"] not in body
        status, response, body = send(url.path)
        assert status == 200 and 'no-store' in response["Cache-Control"]
        assert "connect-src 'none'" in response["Content-Security-Policy"]
        assert DRAFT["content"] not in body and "&lt;/script&gt;" in body
        future.result(timeout=2)
        with pytest.raises(OSError):
            send(url.path)
