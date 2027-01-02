"""Bounded incremental read output. Only a trusted host consumer can opt in."""
from __future__ import annotations

from contextvars import ContextVar
import json

from agent.automation_plugins.errors import PluginExecutionError

# Context follows the admitted invocation through asyncio.to_thread and the
# execution loop. It is not a subscriber list shared by unrelated requests.
consumer = ContextVar("plugin_read_progress", default=None)


async def read_frames(reader, limit, publish):
    # The final single JSON document is still verified by the normal pipeline.
    # All progress frames count towards the same stdout budget.
    pending = bytearray()
    count = size = 0
    while chunk := await reader.read(65536):
        size += len(chunk)
        if size > limit:
            raise PluginExecutionError("plugin process output exceeded the allowed limit")
        pending.extend(chunk)
        while (end := pending.find(b"\n")) >= 0:
            count += 1
            if count > 3 or end > 256 * 1024:
                raise PluginExecutionError("invalid plugin progress frame")
            try:
                item = json.loads(pending[:end])
            except (ValueError, RecursionError):
                raise PluginExecutionError("invalid plugin progress JSON") from None
            if not isinstance(item, dict) or set(item) != {"progress"} or not isinstance(item["progress"], dict):
                raise PluginExecutionError("invalid plugin progress object")
            del pending[:end + 1]
            await publish(item["progress"])
    return bytes(pending)
