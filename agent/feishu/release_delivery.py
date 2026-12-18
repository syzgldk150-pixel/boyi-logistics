"""Count work before scheduling it, including events submitted by the SDK thread."""
import logging
import threading
import time

from agent.release_activity import admission, current_delivery

logger = logging.getLogger("agent.feishu")


def submit(schedule, coro):
    if not admission.enter("feishu_events"):
        coro.close()
        raise RuntimeError("Feishu admission paused")

    # run_coroutine_threadsafe returns a proxy. Its cancellation callback
    # can run before the real coroutine finishes its async cleanup.
    owner = threading.Lock()

    async def run():
        if not owner.acquire(blocking=False):
            return
        try:
            return await coro
        finally:
            admission.leave("feishu_events")

    def finish_unstarted():
        if owner.acquire(blocking=False):
            coro.close()
            admission.leave("feishu_events")

    def done(future):
        finish_unstarted()
        if future.cancelled() or future.exception() is not None:
            logger.error("飞书事件处理失败或已取消，未自动重试")

    wrapped = run()
    try:
        future = schedule(wrapped)
    except BaseException:
        wrapped.close()
        finish_unstarted()
        raise
    future.add_done_callback(done)


def send_tracked(send, *args):
    # Count the actual worker thread. Cancelling its waiter cannot cancel a network write.
    delivery = current_delivery.get()
    if delivery is not None:
        delivery.begin()
    entered = admission.enter("feishu_send")
    confirmed = False
    try:
        if not entered:
            raise RuntimeError("Feishu admission paused")
        result = send(*args)
        confirmed = result is True
        return result
    finally:
        if delivery is not None:
            delivery.finish(confirmed)
        if entered:
            admission.leave("feishu_send")
        if not confirmed:
            logger.warning("飞书发送未确认，未自动重试")


def blockers():
    from feishu import bot, message_handler

    now = time.monotonic()
    return {
        "feishu_delivery_unverified": int(bot.websocket_delivery_unverified()),
        "feishu_confirmation": sum(item["expires_at"] >= now
                                   for item in message_handler._WRITE_CONFIRMATIONS.values()),
    }
