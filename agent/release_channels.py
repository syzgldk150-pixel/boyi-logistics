"""Business drain for a planned Agent handover. Never run startup recovery here."""
from __future__ import annotations

import asyncio

from pymysql.cursors import DictCursor

from agent.pending_actions import release_pending_count
from agent.wechat_bot import gateway as wechat_gateway
from agent.release_activity import activity, admission
from feishu import gateway_reader, release_delivery
from shared.async_work import drain_future

__all__ = ["activity", "channel_blockers", "freeze_channels", "thaw_channels"]

# Deliberately count claimed jobs, not durable work queued for the next worker.
_CHANNEL_QUERIES = {
    "driver_print": "driver_print_jobs WHERE state='sending'",
    "driver_proof": "driver_proofs WHERE state='sending'",
    "voice_takeover": "voice_followups WHERE state='WAITING'",
    "voice_device_busy": "voice_devices WHERE connected=1 AND busy=1",
    "voice_batch": "voice_batches WHERE state='RUNNING'",
    "voice_dial": "voice_items WHERE state='CALLING'",
    "voice_sms": "voice_sms WHERE state='PENDING'",
    "voice_calls": "voice_calls WHERE ended IS NULL",
    "review_confirmation": "agent_review_requests WHERE status='APPROVED' "
                           "OR (status='PENDING' AND expires_at>UTC_TIMESTAMP(6))",
}
_CHANNEL_SQL = "SELECT " + ", ".join(
    f"(SELECT COUNT(*) FROM {source}) AS {key}" for key, source in _CHANNEL_QUERIES.items()
)


def _stored_blockers(connect):
    with connect() as conn, conn.cursor(DictCursor) as cursor:
        cursor.execute(_CHANNEL_SQL)
        counts = cursor.fetchone()
        gateway = {**gateway_reader.blockers(cursor), **wechat_gateway.blockers(cursor)}
    if (not isinstance(counts, dict) or counts.keys() != _CHANNEL_QUERIES.keys()
            or any(type(v) is not int or v < 0 for v in counts.values())):
        raise RuntimeError("incomplete channel snapshot")
    return {**counts, **gateway}


def _voice_blockers(voice):
    if voice is None:
        return {}
    clients = ((voice, voice.socket), (voice.trial, voice.trial.ws))
    return {
        "voice_live": sum(client.call is not None for client, _ in clients),
        "voice_busy": int(voice.busy),
        "voice_locks": sum(client.lock.locked() for client, _ in clients),
        "voice_background": sum(not t.done() for t in voice.pending),
        "voice_worker": int(voice.worker is not None and not voice.worker.done()),
        # A completed receive may be queued on the event loop. Only a healthy,
        # idle reader can be disconnected; event handling and socket cleanup block.
        "voice_device_event": sum(socket is not None and (
            not client.online or client.reader is None or client.reader.done()
        ) for client, socket in clients),
    }


async def channel_blockers(*, voice, wechat, connect) -> dict[str, int]:
    queries = [asyncio.to_thread(_stored_blockers, connect), asyncio.to_thread(release_pending_count)]
    if wechat is not None:
        queries.append(wechat.channel.release_blockers())
    counts, pending, *other = await asyncio.gather(*queries)
    counts["preview_confirmation"] = pending
    if wechat is not None:
        counts.update(other[0])
        counts["wechat_login"] = wechat.service.release_pending_count()
    counts.update(release_delivery.blockers())
    counts.update(_voice_blockers(voice))
    counts.update(admission.counts())
    return {k: v for k, v in counts.items() if v}


async def _close_idle_voice(voice):
    if voice is None:
        return {}
    for client, attr in ((voice, "socket"), (voice.trial, "ws")):
        socket = getattr(client, attr)
        if socket is None:
            continue
        blockers = {k: v for k, v in _voice_blockers(voice).items() if v}
        if blockers:
            return blockers
        try:
            async def disconnect():
                # wait_for() schedules this coroutine on the next loop turn.
                # A frame may have arrived since the check above.
                if any(_voice_blockers(voice).values()):
                    raise RuntimeError("voice reader no longer idle")
                await socket.close(code=1012)
                while getattr(client, attr) is socket:
                    await asyncio.sleep(0.01)

            await asyncio.wait_for(disconnect(), timeout=0.75)
        except Exception:
            return {"voice_disconnect": 1}
    return {}


async def freeze_channels(*, voice, wechat, connect) -> dict[str, int]:
    """Called after HTTP admission closes, before releasing the Agent owner lease."""
    args = dict(voice=voice, wechat=wechat, connect=connect)
    if blockers := await channel_blockers(**args):
        return blockers
    completed = False
    try:
        if wechat is not None:
            if blockers := await wechat.channel.freeze_for_handover():
                return blockers
        # A final long poll may itself create a confirmation, SMS or call.
        if blockers := await channel_blockers(**args):
            return blockers
        if blockers := admission.freeze():
            return blockers
        if blockers := await _close_idle_voice(voice):
            return blockers
        if blockers := await channel_blockers(**args):
            return blockers
        completed = True
        return {}
    finally:
        if not completed:
            await drain_future(asyncio.create_task(thaw_channels(wechat=wechat)))


async def thaw_channels(*, wechat) -> None:
    """Resume only on the process that still owns the Agent execution lease."""
    if wechat is not None:
        await wechat.channel.resume_after_handover()
    admission.thaw()
