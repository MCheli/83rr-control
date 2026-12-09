"""Event history: alerts, deploys and pod restarts kept for 90 days.

ntfy keeps 72 hours and Argo CD keeps an app's last 10 syncs, so a
background thread copies them, once a minute, into one SQLite table on a
small PVC (single replica; a rolling update briefly has two pods on the
same node, which SQLite's WAL locking handles). Rows are keyed so polling
the same data again is a no-op.

The collector only reads its sources (ntfy JSON poll, Application CRDs and
pods through the read-only ServiceAccount); the SQLite file is the only thing
this app writes.
"""

import json
import logging
import sqlite3
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .. import views
from ..incidents import alert_record

log = logging.getLogger(__name__)

KINDS = ("alert", "deploy", "restart")
# Kinds whose stored copy is refreshed while the source still has the row (ntfy's
# 72 h), so rows stored before a field was added (alert source, full message) fill in.
REFRESH_KINDS = ("alert",)

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    kind TEXT NOT NULL,
    key  TEXT NOT NULL,
    ts   REAL NOT NULL,
    app  TEXT,
    data TEXT NOT NULL,
    PRIMARY KEY (kind, key)
);
CREATE INDEX IF NOT EXISTS events_kind_ts ON events (kind, ts);
"""


class EventStore:
    def __init__(self, path: str) -> None:
        self.path = path
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(path, timeout=10, check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA busy_timeout=10000")
        self._conn.executescript(SCHEMA)
        self._conn.commit()

    @classmethod
    def open(cls, path: str) -> "EventStore | None":
        """None when history is off (no path, or its directory doesn't exist)."""
        if not path or not Path(path).parent.is_dir():
            return None
        return cls(path)

    def add(self, kind: str, rows: list[tuple[str, float, str | None, dict]]) -> int:
        """Insert (key, ts, app, data) rows and return how many are new; existing keys are
        left alone, except REFRESH_KINDS, whose data is brought up to date."""
        if not rows:
            return 0
        values = [(kind, k, ts, app, json.dumps(d, default=str)) for k, ts, app, d in rows]
        with self._lock:
            before = self.count_all(kind)
            if kind in REFRESH_KINDS:
                self._conn.executemany(
                    "INSERT INTO events (kind, key, ts, app, data) VALUES (?, ?, ?, ?, ?) "
                    "ON CONFLICT (kind, key) DO UPDATE SET data = excluded.data "
                    "WHERE events.data != excluded.data",
                    values,
                )
            else:
                self._conn.executemany(
                    "INSERT OR IGNORE INTO events (kind, key, ts, app, data) "
                    "VALUES (?, ?, ?, ?, ?)",
                    values,
                )
            self._conn.commit()
            return self.count_all(kind) - before

    def count_all(self, kind: str) -> int:
        cur = self._conn.execute("SELECT count(*) FROM events WHERE kind = ?", (kind,))
        return int(cur.fetchone()[0])

    def query(self, kind: str, since: float, limit: int = 2000) -> list[dict]:
        with self._lock:
            cur = self._conn.execute(
                "SELECT data FROM events WHERE kind = ? AND ts >= ? ORDER BY ts DESC LIMIT ?",
                (kind, since, limit),
            )
            return [json.loads(r[0]) for r in cur.fetchall()]

    def per_day(self, kind: str, since: float) -> list[dict]:
        with self._lock:
            cur = self._conn.execute(
                "SELECT date(ts, 'unixepoch') AS d, count(*) FROM events "
                "WHERE kind = ? AND ts >= ? GROUP BY d ORDER BY d",
                (kind, since),
            )
            return [{"date": d, "count": n} for d, n in cur.fetchall()]

    def count(self, kind: str, since: float) -> int:
        with self._lock:
            cur = self._conn.execute(
                "SELECT count(*) FROM events WHERE kind = ? AND ts >= ?", (kind, since)
            )
            return int(cur.fetchone()[0])

    def prune(self, before: float) -> int:
        with self._lock:
            cur = self._conn.execute("DELETE FROM events WHERE ts < ?", (before,))
            self._conn.commit()
            return cur.rowcount


def _epoch(value: str | None) -> float | None:
    t = views.parse_time(value)
    return t.timestamp() if t else None


def alert_rows(messages: list[dict]) -> list[tuple]:
    rows = []
    for msg in messages:
        a = alert_record(msg)
        if a["id"] and a["epoch"]:
            rows.append((a["id"], float(a["epoch"]), None, a))
    return rows


def deploy_rows(apps: list[dict]) -> list[tuple]:
    rows = []
    for d in views.deploys_view(apps, limit=100_000):
        ts = _epoch(d["deployed_at"])
        if ts is None:
            continue
        d = {**d, "result": "Succeeded"}
        rows.append((f"{d['app']}|{d['deployed_at']}|{d['revision']}", ts, d["app"], d))
    # Failed syncs never reach status.history: keep them from operationState.
    for app in apps:
        name = (app.get("metadata") or {}).get("name")
        op = (app.get("status") or {}).get("operationState") or {}
        if op.get("phase") not in ("Failed", "Error"):
            continue
        ts = _epoch(op.get("finishedAt")) or _epoch(op.get("startedAt"))
        if ts is None:
            continue
        sync = (op.get("syncResult") or {}).get("revision")
        row = {
            "app": name,
            "id": None,
            "revision": sync,
            "revision_short": (sync or "")[:7] or None,
            "deployed_at": op.get("finishedAt") or op.get("startedAt"),
            "started_at": op.get("startedAt"),
            "images": [],
            "initiated_by": "automated"
            if (op.get("operation") or {}).get("initiatedBy", {}).get("automated")
            else (op.get("operation") or {}).get("initiatedBy", {}).get("username"),
            "result": op.get("phase"),
            "message": (op.get("message") or "")[:500] or None,
        }
        rows.append((f"{name}|op|{op.get('startedAt')}", ts, name, row))
    return rows


def restart_rows(pods: list[dict]) -> list[tuple]:
    """One row per container restart Kubernetes still remembers (the last one)."""
    rows = []
    for pod in pods:
        meta = pod.get("metadata") or {}
        for c in (pod.get("status") or {}).get("containerStatuses") or []:
            count = int(c.get("restartCount") or 0)
            term = (c.get("lastState") or {}).get("terminated") or {}
            ts = _epoch(term.get("finishedAt"))
            if count == 0 or ts is None:
                continue
            row = {
                "namespace": meta.get("namespace"),
                "pod": meta.get("name"),
                "container": c.get("name"),
                "restart_count": count,
                "time": term.get("finishedAt"),
                "reason": term.get("reason"),
                "exit_code": term.get("exitCode"),
            }
            key = f"{meta.get('uid')}|{c.get('name')}|{count}"
            rows.append((key, ts, meta.get("namespace"), row))
    return rows


class Collector:
    """Copies the three feeds into the store; one failing feed doesn't stop the others."""

    def __init__(
        self,
        store: EventStore,
        feeds: dict[str, Callable[[], list[tuple]]],
        keep_days: int,
        interval: float,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.store = store
        self.feeds = feeds
        self.keep_days = keep_days
        self.interval = interval
        self.clock = clock
        self.status: dict[str, dict[str, Any]] = {
            k: {"ok": None, "error": None, "last_success": None} for k in feeds
        }
        self._last_prune = 0.0
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

    def run_once(self) -> None:
        now = self.clock()
        for kind, feed in self.feeds.items():
            st = self.status[kind]
            try:
                added = self.store.add(kind, feed())
                st.update(ok=True, error=None, last_success=now)
                if added:
                    log.info("history: %d new %s rows", added, kind)
            except Exception as exc:  # noqa: BLE001 - a feed failure is reported, not raised
                log.warning("history feed %s failed: %s", kind, exc)
                st.update(ok=False, error=f"{type(exc).__name__}: {exc}"[:300])
        if now - self._last_prune > 3600:
            removed = self.store.prune(now - self.keep_days * 86400)
            self._last_prune = now
            if removed:
                log.info("history: pruned %d rows older than %d days", removed, self.keep_days)

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.run_once()
            except Exception:  # noqa: BLE001 - keep the thread alive
                log.exception("history collector pass failed")
            self._stop.wait(self.interval)

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, name="history", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()


def day_start(days: int, now: float) -> float:
    """Unix time `days` days before now (the window the history endpoints use)."""
    return now - days * 86400
