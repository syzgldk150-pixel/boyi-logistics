"""Host pressure signals for local workers. Never stop an in-progress job."""

from __future__ import annotations

import time
from pathlib import Path

_MEMINFO = Path("/proc/meminfo")
_last_sample = (0.0, None)


def available_mib() -> int | None:
    global _last_sample
    now = time.monotonic()
    previous, value = _last_sample
    if now < previous + 1.0:
        return value
    try:
        with _MEMINFO.open("rb") as stream:
            line = next(line for line in stream if line.startswith(b"MemAvailable:"))
        value = int(line.split()[1]) // 1024
    except (OSError, ValueError, StopIteration, IndexError):
        value = None
    _last_sample = (now, value)
    return value


def parallel_limit(configured: int, available: int | None) -> int:
    # At least one worker continues draining. The deployment coordinator
    # independently enforces its own startup and runtime memory thresholds.
    if available is None or available >= 1024:
        return configured
    return min(configured, 1 if available < 350 else 2)
