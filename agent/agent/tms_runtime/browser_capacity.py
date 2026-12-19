"""Cap concurrent interactive authentication and tracking browser lifetimes."""

from contextlib import contextmanager
import threading
import time

from shared import read_performance as metrics
from shared.worker_capacity import available_mib

_condition = threading.Condition()
_active = 0


class BrowserBusy(TimeoutError):
    pass


@contextmanager
def browser_slot(*, timeout=5):
    """One process, one permit per owned session, no nested provider work."""
    global _active
    deadline = time.monotonic() + timeout
    with _condition:
        while True:
            free = available_mib()
            if _active < (1 if free is not None and free < 1024 else 2):
                _active += 1
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                metrics.count("browser_busy")
                raise BrowserBusy("浏览器资源忙，请稍后重试。")
            _condition.wait(min(remaining, 1.0))
    try:
        metrics.count("browser_started")
        yield
    finally:
        with _condition:
            _active -= 1
            _condition.notify_all()
