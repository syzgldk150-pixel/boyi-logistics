"""An Agent slot may handle channel events only after activation."""
import asyncio
from contextlib import closing
import logging
import time

from pymysql.cursors import DictCursor

from agent.channel_history import FailureTracker
from agent.channel_inbox import GatewayUnavailable
from agent.release_activity import activity, admission, delivery_scope
from shared.async_work import drain_future, drain_thread

logger = logging.getLogger("agent.channels")


class ChannelReader:
    """No claim during prewarm, after freeze, or without the live Agent lease."""

    def __init__(self, inbox, pool, lease, *, name, observe, deliver, connected):
        self.inbox, self.pool, self.lease = inbox, pool, lease
        self.name, self.observe, self.deliver = name, observe, deliver
        self.connected = connected
        self.paused = False
        self.task = None
        self.stopping = False
        self.faults = FailureTracker(inbox)

    def check(self):
        with closing(self.pool()) as conn, conn.cursor(DictCursor) as cursor:
            try:
                return self.observe(cursor, self.inbox)
            finally:
                conn.rollback()

    def _claim(self):
        self.lease.check()
        self.check()
        return self.inbox.claim()

    async def deliver_one(self):
        label = self.name + "_gateway_event"
        if self.paused or self.stopping or not admission.enter(label):
            return False
        try:
            event = await drain_thread(self._claim)
            if event is None:
                return False
            key, kind, fields = event
            confirmed = False
            try:
                with delivery_scope() as delivery:
                    await drain_future(asyncio.create_task(self.deliver(kind, fields)))
                    confirmed = delivery.confirmed()
            finally:
                await drain_thread(self.inbox.settle, key, confirmed=confirmed)
            return True
        finally:
            admission.leave(label)

    def _observe_failure(self):
        self.lease.check()
        state = self.check()
        return self.faults.observe(state.owner)

    async def _run(self):
        failing = False
        review_after = 0.0
        while not self.stopping:
            try:
                state = await drain_thread(self.inbox.snapshot)
                self.connected(not (state.waiting or state.unfinished))
                if (state.failed and state.unfinished == 1 and not state.waiting
                        and not self.paused and not self.stopping):
                    if time.monotonic() >= review_after:
                        review_after = time.monotonic() + 1
                        with activity(self.name + "_fault_review") as admitted:
                            if admitted and await drain_thread(self._observe_failure):
                                logger.info("%s 接收器已恢复，异常已归档，历史交付结果未变", self.name)
                            elif not admitted:
                                self.faults.reset()
                else:
                    self.faults.reset()
                if state.waiting and await self.deliver_one():
                    continue
                failing = False
            except Exception:
                self.faults.reset()
                self.connected(False)
                if not failing:
                    logger.error("%s 收件状态或处理结果未核实，禁止发布交接", self.name)
                failing = True
            await asyncio.sleep(1 if failing else 0.2)

    def start(self):
        if self.task is not None or self.stopping:
            raise GatewayUnavailable("Channel reader already started or stopped")
        self.task = asyncio.create_task(self._run(), name=self.name + "-gateway-reader")

    async def stop(self):
        self.stopping = True
        if self.task is not None:
            await drain_future(self.task)
        self.connected(False)
