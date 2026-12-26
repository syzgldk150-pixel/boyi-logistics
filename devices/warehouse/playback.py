"""Optional ASGI response adapter for an existing, authorized warehouse playback service.

Importing this module never starts the recorder or reads its configuration. The original service
remains the sole owner of authentication, cookies, playback sessions and all camera operations.
"""

from __future__ import annotations

from urllib.parse import parse_qsl


def _query(raw: bytes) -> list[tuple[str, str]] | None:
    try:
        return parse_qsl(raw.decode("ascii"), keep_blank_values=True, max_num_fields=32, errors="strict")
    except (ValueError, UnicodeError):
        return None


def _channel(scope: dict) -> bytes | None:
    if scope.get("type") != "http" or scope.get("path") != "/open" or scope.get("method") != "GET":
        return None
    fields = _query(scope.get("query_string", b""))
    if not fields:
        return None
    values = [value for key, value in fields if key == "channel"]
    if len(values) != 1 or len(values[0]) != 1 or values[0] not in "1234567":
        return None
    return values[0].encode("ascii")


def _preserve_channel(message: dict, channel: bytes) -> dict:
    if message.get("type") != "http.response.start" or message.get("status") != 303:
        return message
    headers = message.get("headers", [])
    locations = [(i, value) for i, (name, value) in enumerate(headers) if name.lower() == b"location"]
    if len(locations) != 1:
        return message
    index, location = locations[0]
    path, _, query = location.partition(b"?")
    if path != b"/play" or not query or b"#" in query or b"\r" in query or b"\n" in query:
        return message
    fields = _query(query)
    if not fields or any(not value for _, value in fields):
        return message
    keys = [key for key, _ in fields]
    if len(keys) != len(set(keys)) or set(keys) not in ({"date"}, {"date", "time"}, {"code", "scan"}):
        return message
    result = list(headers)
    result[index] = (headers[index][0], location + b"&channel=" + channel)
    return {**message, "headers": result}


class PlaybackChannel:
    def __init__(self, service):
        self.service = service

    async def __call__(self, scope, receive, send):
        channel = _channel(scope)
        if channel is None:
            return await self.service(scope, receive, send)

        async def forward(message):
            await send(_preserve_channel(message, channel))

        return await self.service(scope, receive, forward)


def create_app():
    """Uvicorn factory for the same trusted environment in which warehouse_vision is installed."""
    from warehouse_vision.video_service import CHANNEL_IDS, app

    if set(CHANNEL_IDS) != set(range(1, 8)):
        raise RuntimeError("录像机通道配置发生变化，请复核兼容入口")
    return PlaybackChannel(app)
