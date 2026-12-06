"""Tiny thread-safe in-memory TTL cache: a dict of key -> (expires_at, value).

One instance per provider. Only successful results are stored, so a failing
provider is retried on the next page load. Tests call `clear_all()` (see
tests/conftest.py), set `enabled = False` to bypass caching, or replace `clock`.
"""

import threading
import time
from collections.abc import Hashable
from typing import Any

_registry: list["TTLCache"] = []


class TTLCache:
    def __init__(self) -> None:
        self.clock = time.monotonic
        self.enabled = True
        self._data: dict[Hashable, tuple[float, Any]] = {}
        self._lock = threading.Lock()
        _registry.append(self)

    def get(self, key: Hashable) -> Any:
        """The cached value, or None if missing, expired or disabled."""
        if not self.enabled:
            return None
        with self._lock:
            entry = self._data.get(key)
            if entry is None:
                return None
            expires_at, value = entry
            if self.clock() >= expires_at:
                del self._data[key]
                return None
            return value

    def set(self, key: Hashable, value: Any, ttl: float) -> None:
        if not self.enabled or ttl <= 0:
            return
        with self._lock:
            self._data[key] = (self.clock() + ttl, value)

    def clear(self) -> None:
        with self._lock:
            self._data.clear()


def clear_all() -> None:
    for cache in _registry:
        cache.clear()
