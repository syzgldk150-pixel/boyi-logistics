"""Run synchronous work without abandoning its thread on cancellation."""
import asyncio


async def drain_thread(function, *args, **kwargs):
    return await drain_future(asyncio.create_task(asyncio.to_thread(function, *args, **kwargs)))


async def drain_future(work: asyncio.Future, *, preserve_result: bool = False):
    """Shield every wait, including the wait after a repeated cancellation.

    Normally report caller cancellation after draining. For verification and
    commits that have already started, the actual outcome takes precedence.
    """
    cancelled = False
    while not work.done():
        try:
            await asyncio.shield(work)
        except asyncio.CancelledError:
            cancelled = True
        except BaseException:
            if not cancelled:
                raise
            break
    if cancelled and not preserve_result:
        # Retrieve an exception from the finished worker before propagating
        # cancellation, so no detached task or unobserved failure remains.
        if not work.cancelled():
            work.exception()
        raise asyncio.CancelledError
    return work.result()
