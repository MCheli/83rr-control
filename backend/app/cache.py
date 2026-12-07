"""Per-source TTL cache that never raises.

Every data source goes through `SourceCache.get(key, fetch)`. A fetch that
raises is reported as unavailable (with the last good value, marked stale, if
there is one) so one broken source never takes the page down.
"""

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

log = logging.getLogger(__name__)


@dataclass
class Result:
    ok: bool
    data: Any = None
    error: str | None = None
    fetched_at: float | None = None
    stale: bool = False

    def meta(self) -> dict:
        return {
            "available": self.ok or self.stale,
            "stale": self.stale,
            "error": self.error,
            "fetched_at": self.fetched_at,
        }


class SourceCache:
    def __init__(self, ttl: float, clock: Callable[[], float] = time.time):
        self.ttl = ttl
        self.clock = clock
        self._entries: dict[str, Result] = {}
        self._good: dict[str, Result] = {}
        self._locks: dict[str, threading.Lock] = {}
        self._guard = threading.Lock()

    def _lock(self, key: str) -> threading.Lock:
        with self._guard:
            return self._locks.setdefault(key, threading.Lock())

    def get(self, key: str, fetch: Callable[[], Any]) -> Result:
        with self._lock(key):
            now = self.clock()
            cached = self._entries.get(key)
            if cached and cached.fetched_at is not None and now - cached.fetched_at < self.ttl:
                return cached
            try:
                result = Result(ok=True, data=fetch(), fetched_at=now)
                self._good[key] = result
            except Exception as exc:  # noqa: BLE001 - any source failure degrades, never crashes
                log.warning("source %s failed: %s", key, exc)
                good = self._good.get(key)
                result = Result(
                    ok=False,
                    data=good.data if good else None,
                    error=_describe(exc),
                    fetched_at=now,
                    stale=good is not None,
                )
            self._entries[key] = result
            return result

    def clear(self) -> None:
        with self._guard:
            self._entries.clear()
            self._good.clear()


def _describe(exc: Exception) -> str:
    text = str(exc).strip().splitlines()[0] if str(exc).strip() else ""
    name = type(exc).__name__
    return f"{name}: {text}"[:300] if text else name
