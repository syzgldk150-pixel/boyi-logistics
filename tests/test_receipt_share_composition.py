"""Wiring of the share refresh: settings file, NAS address, daily schedule and image sources."""
import asyncio
import base64
from datetime import datetime
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest

import business_composition
from agent.tms_runtime import receipt_share_photos, receipts_query, waybill_photos
from agent.tms_runtime.direct_business import DirectBusinessError
from shared.mcp_execution import ToolRejected, active_tools

import receipt_share_composition as composition

CHINA = ZoneInfo("Asia/Shanghai")


def test_settings_file_is_optional_and_parsed_without_shell_rules(tmp_path, monkeypatch):
    monkeypatch.setenv(composition.SETTINGS_FILE_ENV, str(tmp_path / "missing.env"))
    assert composition.load_share_settings() is None
    path = tmp_path / "nas.env"
    path.write_text("RECEIPT_NAS_URL=http://100.72.135.6:5005\n# note\nRECEIPT_NAS_RW_USER=rw\nRECEIPT_NAS_RW_PASS=p=a$s #x\n\n",
                    encoding="utf-8")
    settings = composition.load_share_settings(str(path))
    assert settings == {"RECEIPT_NAS_URL": "http://100.72.135.6:5005", "RECEIPT_NAS_RW_USER": "rw",
                        "RECEIPT_NAS_RW_PASS": "p=a$s #x"}  # the password is taken literally


def test_nas_store_addresses_the_archive_folder_only():
    store = composition.nas_store_from_settings(
        {"RECEIPT_NAS_URL": "http://nas:5005/", "RECEIPT_NAS_RO_USER": "ro", "RECEIPT_NAS_RO_PASS": "x"}, role="RO")
    url = store._url("ronghui/2026-11/R1/sign_aaaaaaaaaaaaaaaa.jpg")
    assert url.startswith("http://nas:5005/%E5%9B%A2%E9%98%9F%E6%96%87%E4%BB%B6-") and "%E5%9B%9E%E5%8D%95%E5%BD%92%E6%A1%A3/ronghui/" in url


def test_next_daily_run_is_noon_evening_and_night_china_time():
    def at(hour, minute):
        return composition.next_daily_run(datetime(2026, 11, 13, hour, minute, tzinfo=CHINA))
    assert (at(9, 0).hour, at(12, 0).hour, at(18, 30).hour) == (12, 18, 23)
    late = at(23, 30)
    assert (late.day, late.hour) == (14, 12)


class _Reads:
    def __init__(self):
        self.calls = []

    async def call_read(self, *, operation, handler, account_ids=()):
        self.calls.append((active_tools(), operation, account_ids))
        return await handler()


def _business(reads):
    return business_composition.build_business_service(catalog=None, plugin_catalog=None, invocations=reads)


def test_share_uses_existing_business_mcp_and_binds_each_image_to_its_own_listing(monkeypatch):
    reads = _Reads()
    service = _business(reads)
    sign = "https://kyscan.yunda56.com:28087/ws/fixture.jpg"
    receipt = "https://kyinms.yunda56.com/example.jpg"
    content = b"\xff\xd8fixture"
    fetched = []

    def account(*args, **kwargs):
        return {"account_id": "fixture", "session_profile": "fixture"}

    def attachment(params, **kwargs):
        fetched.append((active_tools(), params["source_url"]))
        return {"content_base64": base64.b64encode(content).decode(), "size": len(content), "mime_type": "image/jpeg"}

    def public(url, timeout):
        fetched.append((active_tools(), url))
        return b"public", "image/jpeg"

    monkeypatch.setattr(waybill_photos, "resolve_account_params", account)
    monkeypatch.setattr(receipts_query, "resolve_account_params", account)
    monkeypatch.setattr(waybill_photos, "_yunda_photos", lambda *a, **kw: {
        "sign_photos": [sign], "receipt_photos": [receipt]})
    monkeypatch.setattr(receipts_query, "fetch_yunda_receipt_image", attachment)
    monkeypatch.setattr(receipt_share_photos, "fetch_public_receipt_image", public)

    async def scenario():
        read = receipt_share_photos.bind_share_photos(service, asyncio.get_running_loop())
        photos = await asyncio.to_thread(read, "yunda", "DEMO1234")
        assert not fetched  # nothing fetched before the per-source deduplication
        assert photos.sign[0].url == sign and photos.receipt[0].url == receipt
        with pytest.raises(TypeError):
            photos.sign[0].fetch(source_url="https://unlisted.invalid/")
        assert await asyncio.to_thread(photos.sign[0].fetch) == b"public"
        assert await asyncio.to_thread(photos.receipt[0].fetch) == content
        # The normal HTTP-facing entry still requires a Console principal, even for a photo.
        with pytest.raises(DirectBusinessError) as denied:
            await service.invoke("waybill-photos", {"platform": "yunda", "waybill_no": "DEMO1234"},
                                 principal={"actor_id": "task:receipt-share", "source": "receipt_share"},
                                 request_id=str(uuid4()))
        assert denied.value.code == "TRUSTED_CONSOLE_ACTOR_REQUIRED"
        assert "business.receipt-public-image" not in {t.name for t in service.tools.list_tools(lambda _: True).tools}

    asyncio.run(scenario())
    assert reads.calls == [
        (("business.waybill-photos",), "waybill-photos", ()),
        (("business.waybill-photos",), "waybill-photos.yunda", ("fixture",)),
        (("business.receipt-public-image",), "receipt-public-image", ()),
        (("business.receipt-attachment-image",), "receipt-attachment-image", ()),
        (("business.receipt-attachment-image",), "receipt-attachment-image.yunda", ("fixture",)),
    ]
    assert fetched == [(("business.receipt-public-image",), sign), (("business.receipt-attachment-image",), receipt)]


@pytest.mark.parametrize("change", [
    {"platform": "ronghui"}, {"waybill_no": "OTHER"}, {"receipt_photos": None}, {"sign_photos": [""]},
    {"sign_photos": "invalid"}, {"receipt_error": 1}, {"ok": False, "error_code": "BLOCKED_LOGIN"},
])
def test_mismatched_incomplete_and_failed_photo_results_never_become_empty_success(monkeypatch, change):
    async def photos(params, *args, **kwargs):
        return {**params, "sign_photos": [], "receipt_photos": [], **change}

    monkeypatch.setattr(business_composition, "query_waybill_photos_async", photos)

    async def run():
        read = receipt_share_photos.bind_share_photos(_business(_Reads()), asyncio.get_running_loop())
        with pytest.raises(DirectBusinessError) as error:
            await asyncio.to_thread(read, "yunda", "DEMO1234")
        assert error.value.code == change.get("error_code", "INVALID_BUSINESS_RESPONSE")

    asyncio.run(run())


def test_unavailable_read_fails_closed_instead_of_falling_back_to_a_platform_module():
    from agent.tms_runtime.direct_business import DirectBusinessService

    async def run():
        incomplete = DirectBusinessService(registry=None, invocation_service=_Reads())
        with pytest.raises(ToolRejected, match="MCP_READ_TOOL_REQUIRED"):
            receipt_share_photos.bind_share_photos(incomplete, asyncio.get_running_loop())

    asyncio.run(run())


def test_release_freeze_and_cancellation_drain_the_real_refresh_worker(monkeypatch, caplog):
    from threading import Event

    async def run():
        started, finish = Event(), Event()

        def worker(*, share_id):
            started.set()
            assert finish.wait(5)
            return []

        monkeypatch.setattr(composition, "nas_store_from_settings", lambda *a, **kw: object())
        runtime = composition.ReceiptShareRuntime(connect=lambda: None, business=_business(_Reads()), settings={},
                                                  loop=asyncio.get_running_loop())
        monkeypatch.setattr(runtime._refresher, "refresh", worker)
        with caplog.at_level("INFO", logger="agent.receipt_share"):
            runtime.start()
        assert "Receipt share refresh started transport=mcp" in caplog.messages
        runtime.release_frozen = True
        with pytest.raises(RuntimeError, match="paused for handover"):
            await runtime.refresh()
        assert not started.is_set()
        runtime.release_frozen = False
        job = asyncio.create_task(runtime.refresh())
        try:
            assert await asyncio.to_thread(started.wait, 2)
            job.cancel()
            await asyncio.sleep(0)
            assert runtime.release_busy() and not job.done()
        finally:
            finish.set()
        with pytest.raises(asyncio.CancelledError):
            await job
        assert not runtime.release_busy()
        await runtime.stop()

    asyncio.run(run())


@pytest.mark.parametrize("bad", [{"content_base64": "%%%"}, {"size": 100}, {"mime_type": "image/png"}])
def test_invalid_private_attachment_never_retried_through_public_transport(monkeypatch, bad):
    fetched = []

    async def photos(params, *args, **kwargs):
        return {**params, "sign_photos": [], "receipt_photos": ["https://kyinms.yunda56.com/fixture.jpg"]}

    async def attachment(*args, **kwargs):
        fetched.append(active_tools())
        return {"content_base64": base64.b64encode(b"\xff\xd8fixture").decode(), "size": 9,
                "mime_type": "image/jpeg", **bad}

    monkeypatch.setattr(business_composition, "query_waybill_photos_async", photos)
    monkeypatch.setattr(business_composition, "fetch_receipt_image_async", attachment)
    monkeypatch.setattr(receipt_share_photos, "fetch_public_receipt_image", lambda *a, **kw: pytest.fail("unexpected"))

    async def run():
        read = receipt_share_photos.bind_share_photos(_business(_Reads()), asyncio.get_running_loop())
        listing = await asyncio.to_thread(read, "yunda", "DEMO1234")
        with pytest.raises(DirectBusinessError, match="无法核实"):
            await asyncio.to_thread(listing.receipt[0].fetch)
        assert fetched == [("business.receipt-attachment-image",)]

    asyncio.run(run())


def test_bad_or_failed_public_sources_do_not_send_a_request_with_platform_login(monkeypatch):
    from shared import receipt_image_sources

    opened = []
    public = "https://kyscan.yunda56.com:28087/ws/missing.jpg"

    def fail_public(request, **kwargs):
        opened.append((active_tools(), request.full_url))
        raise TimeoutError

    async def photos(params, *args, **kwargs):
        return {**params, "sign_photos": ["https://untrusted.invalid/file.jpg"],
                "receipt_photos": [public], "receipt_error": "部分图片未能读取"}

    monkeypatch.setattr(business_composition, "query_waybill_photos_async", photos)
    monkeypatch.setattr(receipt_image_sources, "_default_opener", fail_public)
    monkeypatch.setattr(business_composition, "fetch_receipt_image_async", lambda *a, **kw: pytest.fail("unexpected"))

    async def run():
        read = receipt_share_photos.bind_share_photos(_business(_Reads()), asyncio.get_running_loop())
        listing = await asyncio.to_thread(read, "yunda", "DEMO1234")
        assert listing.receipt_error == "部分图片未能读取"
        assert await asyncio.to_thread(listing.sign[0].fetch) == b""
        assert await asyncio.to_thread(listing.receipt[0].fetch) == b""

    asyncio.run(run())
    assert opened == [(("business.receipt-public-image",), public)]
