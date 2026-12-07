"""Throttle for the automatic deletions (done tasks, old plans) on page loads.

Each cleanup runs at startup and then at most once every CLEANUP_INTERVAL_SECONDS
when the page loads. The time is kept in memory, per process and per cleanup name.
A failed attempt counts too, so an unreachable database is not retried (with its
connect timeout) on every page load.
"""

import threading
import time
from collections.abc import Callable

from app.config import Settings

CLEANUP_INTERVAL_SECONDS = 600

_lock = threading.Lock()
_last_run: dict[str, float] = {}  # cleanup name -> monotonic time of the last attempt


def reset_cleanup_throttle() -> None:
    with _lock:
        _last_run.clear()


def run_throttled(name: str, settings: Settings, cleanup: Callable[[Settings], int | None]) -> int | None:
    """cleanup(settings), unless `name` was attempted less than CLEANUP_INTERVAL_SECONDS
    ago or there is no DATABASE_URL. Returns its result, or None if skipped."""
    if not settings.database_url:
        return None
    now = time.monotonic()
    with _lock:
        last = _last_run.get(name)
        if last is not None and now - last < CLEANUP_INTERVAL_SECONDS:
            return None
        _last_run[name] = now
    return cleanup(settings)
