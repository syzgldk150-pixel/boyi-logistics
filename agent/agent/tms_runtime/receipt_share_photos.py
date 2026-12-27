"""Private, read-only MCP bindings for customer share refreshes."""
from __future__ import annotations

import asyncio
import base64
from collections.abc import Callable
from functools import partial
from uuid import uuid4

from agent.receipt_share_refresh import SharePhoto, SharePhotos
from agent.tms_runtime.direct_business import DirectBusinessError, DirectBusinessService
from agent.tms_runtime.direct_execution import call_blocking
from agent.tms_runtime.mcp_contracts import inputs_for
from shared.mcp_business import business_name
from shared.mcp_execution import call_request
from shared.receipt_image_sources import (
    RECEIPT_ATTACHMENT_MAX_BYTES, fetch_public_receipt_image, image_mime_type, is_public_receipt_image,
)

READ_TIMEOUT = 60
_PHOTOS = business_name("waybill-photos")
_ATTACHMENT = business_name("receipt-attachment-image")
_PUBLIC = business_name("receipt-public-image")


def _invalid_response() -> DirectBusinessError:
    return DirectBusinessError("INVALID_BUSINESS_RESPONSE", "补图工具返回的运单或图片数据无法核实。")


def _data(result):
    if (not isinstance(result, dict) or result.get("ok") is not True or result.get("error") is not None
            or not isinstance(result.get("data"), dict)):
        raise _invalid_response()
    return result["data"]


def bind_share_photos(
    business: DirectBusinessService, loop: asyncio.AbstractEventLoop,
) -> Callable[[str, str], SharePhotos]:
    """Only the matched-waybill reader escapes this scope, never an arbitrary tool or URL caller."""
    tools = business.tools.read_only_subset(_PHOTOS, _ATTACHMENT)
    lifecycle = business.invocation_service

    async def public_image(context, arguments):
        # Native bytes stay in the host. The shared fetcher validates every redirect.
        timeout = context["timeout_sec"]
        fetch = partial(fetch_public_receipt_image, arguments["source_url"], timeout=timeout)
        fetched = await lifecycle.call_read(
            operation="receipt-public-image", handler=lambda: call_blocking(fetch, timeout_sec=timeout))
        return fetched[0] if fetched is not None else b""  # rejected by normalize_image

    tools.register(_PUBLIC, public_image, read_only=True, schema=inputs_for(None, "receipt-attachment-image"),
                   description="仅供客户共享读取已匹配运单的免登录图片。")

    def call(name, **params):
        # A local task has no Console session or administrator role. Neither this
        # identity nor the tool name is accepted from a refresh request.
        context = {"principal": {"source": "receipt_share", "actor_id": "task:receipt-share", "roles": ()},
                   "request_id": str(uuid4()), "timeout_sec": READ_TIMEOUT}
        request = call_request(name, params)
        pending = asyncio.wait_for(tools.acall(request, context=context), timeout=READ_TIMEOUT + 30)
        return asyncio.run_coroutine_threadsafe(pending, loop).result()

    def authenticated_image(url: str) -> bytes:
        data = _data(call(_ATTACHMENT, source_url=url))
        size = data.get("size")
        if (type(size) is not int or not 0 < size <= RECEIPT_ATTACHMENT_MAX_BYTES
                or not isinstance(data.get("content_base64"), str)):
            raise _invalid_response()
        try:
            payload = base64.b64decode(data["content_base64"], validate=True)
        except ValueError:
            raise _invalid_response() from None
        mime = image_mime_type(payload)
        if len(payload) != size or not mime or data.get("mime_type") != mime:
            raise _invalid_response()
        return payload

    def read(platform: str, waybill_no: str) -> SharePhotos:
        data = _data(call(_PHOTOS, platform=platform, waybill_no=waybill_no))
        if (data.get("platform") != platform or data.get("waybill_no") != waybill_no
                or not isinstance(data.get("receipt_error", ""), str)):
            raise _invalid_response()

        def bind(kind: str, url: str) -> SharePhoto:
            def fetch() -> bytes:
                if platform == "yunda" and kind == "receipt" and not is_public_receipt_image(url):
                    return authenticated_image(url)  # INMS host checked by the existing tool
                return call(_PUBLIC, source_url=url)

            return SharePhoto(url, fetch)

        def sources(kind: str) -> tuple[SharePhoto, ...]:
            urls = data.get(kind + "_photos")
            if not isinstance(urls, list) or any(not isinstance(url, str) or not url.strip() for url in urls):
                raise _invalid_response()
            return tuple(bind(kind, url) for url in urls)

        return SharePhotos(sources("sign"), sources("receipt"), data.get("receipt_error", ""))

    return read
