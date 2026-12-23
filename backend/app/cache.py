"""Per-source TTL cache that never raises.

Every data source goes through `SourceCache.get(key, fetch)`. A fetch that
raises is reported as unavailable (with the last good value, marked stale, if
there is one) so one broken source never takes the page down.

One refresh at a time per key, run in its own thread. By default callers wait for it, as before.
With `wait` set (session-dispatch's sources, #559) they wait at most that long, so a normal, quick
refresh still gives them the new value; past that they get the last good value marked stale, or
"unavailable" on a cold start, and a slow upstream never holds the request worker threads.
A failure is kept for `retry_after` seconds (default: the TTL) before the source is called again.
"""

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

log = logging.getLogger(__name__)

# For caches with a slow upstream: how long a caller waits for the refresh before it takes the
# last value (stale) instead.
WAIT_S = 0.3
# The error a caller sees when it got the last value because a refresh is still running.
REFRESHING = "refresh still running"


@dataclass
class Result:
    ok: bool
    data: Any = None
    error: str | None = None
    fetched_at: float | None = None
    stale: bool = False
    # When `data` itself was read (for a stale result: the last good fetch, not the failure).
    data_at: float | None = None

    def meta(self) -> dict:
        return {
            "available": self.ok or self.stale,
            "stale": self.stale,
            "error": self.error,
            "fetched_at": self.fetched_at,
        }


class SourceCache:
    def __init__(self, ttl: float, clock: Callable[[], float] = time.time,
                 retry_after: float | None = None, wait: float | None = None):
        self.ttl = ttl
        self.retry_after = ttl if retry_after is None else retry_after
        self.wait = wait
        self.clock = clock
        self._entries: dict[str, Result] = {}
        self._good: dict[str, Result] = {}
        self._inflight: dict[str, threading.Event] = {}
        self._guard = threading.Lock()

    def _current(self, key: str) -> Result | None:
        """The cached result if still within its TTL (a failure: within retry_after)."""
        cached = self._entries.get(key)
        if cached is None or cached.fetched_at is None:
            return None
        keep = self.ttl if cached.ok else self.retry_after
        return cached if self.clock() - cached.fetched_at < keep else None

    def _meanwhile(self, key: str) -> Result:
        """Another thread is refreshing: the last good value, stale, or unavailable if none."""
        last = self._entries.get(key)
        error = last.error if last is not None and not last.ok else REFRESHING
        good = self._good.get(key)
        if good is None:
            return Result(ok=False, error=error)
        return Result(ok=False, data=good.data, error=error, fetched_at=good.fetched_at,
                      stale=True, data_at=good.fetched_at)

    def get(self, key: str, fetch: Callable[[], Any]) -> Result:
        current = self._current(key)
        if current is not None:
            return current
        with self._guard:
            done = self._inflight.get(key)
            if done is None:
                done = self._inflight[key] = threading.Event()
                threading.Thread(target=self._refresh, args=(key, fetch, done), daemon=True,
                                 name=f"cache-{key}").start()
        if done.wait(self.wait):
            result = self._entries.get(key)
            if result is not None:
                return result
        return self._meanwhile(key)

    def _refresh(self, key: str, fetch: Callable[[], Any], done: threading.Event) -> None:
        """The one fetch for `key`, in its own thread so no caller holds a worker for it."""
        try:
            now = self.clock()
            try:
                result = Result(ok=True, data=fetch(), fetched_at=now, data_at=now)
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
                    data_at=good.fetched_at if good else None,
                )
            self._entries[key] = result
        finally:
            with self._guard:
                self._inflight.pop(key, None)
            done.set()

    def clear(self) -> None:
        with self._guard:
            self._entries.clear()
            self._good.clear()


def _describe(exc: Exception) -> str:
    text = str(exc).strip().splitlines()[0] if str(exc).strip() else ""
    name = type(exc).__name__
    return f"{name}: {text}"[:300] if text else name
