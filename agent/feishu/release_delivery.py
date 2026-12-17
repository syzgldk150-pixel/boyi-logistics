"""Count work before scheduling it, including events submitted by the SDK thread."""
import logging
import time

from agent.release_activity import admission

logger = logging.getLogger("agent.feishu")


def submit(schedule, coro):
    if not admission.enter("feishu_events"):
        coro.close()
        raise RuntimeError("Feishu admission paused")

    def done(future):
        failed = future.cancelled() or future.exception() is not None
        admission.leave("feishu_events", uncertain=failed)
        if failed:
            logger.error("飞书事件未确认完成，禁止发布交接")

    try:
        future = schedule(coro)
    except BaseException:
        coro.close()
        admission.leave("feishu_events", uncertain=True)
        raise
    future.add_done_callback(done)


def send_tracked(send, *args):
    # Count the actual worker thread. Cancelling its waiter cannot cancel a network write.
    if not admission.enter("feishu_send"):
        raise RuntimeError("Feishu admission paused")
    confirmed = False
    try:
        result = send(*args)
        confirmed = result is True
        return result
    finally:
        admission.leave("feishu_send", uncertain=not confirmed)


def blockers():
    from feishu import bot, message_handler

    now = time.monotonic()
    return {
        "feishu_delivery_unverified": int(bot.websocket_delivery_unverified()),
        "feishu_confirmation": sum(item["expires_at"] >= now
                                   for item in message_handler._WRITE_CONFIRMATIONS.values()),
    }
