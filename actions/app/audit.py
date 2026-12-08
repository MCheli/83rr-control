"""Append-only audit log and replay guard in SQLite (on the service's PVC).

Rows are inserted once per request and later updated only to record the
outcome of the health gate (result/detail/finished_at); nothing is deleted.
The nonce table remembers every signed request's nonce so a captured request
cannot be replayed, even across a restart.
"""

import json
import sqlite3
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS audit (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    at          TEXT NOT NULL,
    user        TEXT NOT NULL,
    app         TEXT NOT NULL,
    action      TEXT NOT NULL,
    params      TEXT NOT NULL,
    reason      TEXT NOT NULL DEFAULT '',
    result      TEXT NOT NULL,
    detail      TEXT NOT NULL DEFAULT '',
    finished_at TEXT
);
CREATE TABLE IF NOT EXISTS nonces (
    nonce TEXT PRIMARY KEY,
    ts    INTEGER NOT NULL
);
"""


def _iso(ts: float | None = None) -> str:
    return datetime.fromtimestamp(time.time() if ts is None else ts, UTC).isoformat(
        timespec="seconds"
    ).replace("+00:00", "Z")


class AuditLog:
    def __init__(self, path: Path | str) -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock:
            if self.path != ":memory:":
                self._db.execute("PRAGMA journal_mode=WAL")
            self._db.executescript(SCHEMA)

    def use_nonce(self, nonce: str, ts: float | None = None) -> bool:
        """Record a nonce; False if it was seen before (a replay)."""
        now = int(time.time() if ts is None else ts)
        with self._lock:
            # Nonces older than the replay window can't be replayed anyway.
            self._db.execute("DELETE FROM nonces WHERE ts < ?", (now - 600,))
            try:
                self._db.execute("INSERT INTO nonces (nonce, ts) VALUES (?, ?)", (nonce, now))
            except sqlite3.IntegrityError:
                return False
        return True

    def record(self, user: str, app: str, action: str, params: dict, reason: str,
               result: str, detail: str = "") -> int:
        with self._lock:
            cur = self._db.execute(
                "INSERT INTO audit (at, user, app, action, params, reason, result, detail,"
                " finished_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    _iso(), user[:200], app[:100], action[:50],
                    json.dumps(params, sort_keys=True)[:2000], reason[:500], result,
                    detail[:2000], None if result == "pending" else _iso(),
                ),
            )
            return int(cur.lastrowid)

    def finish(self, audit_id: int, result: str, detail: str) -> None:
        with self._lock:
            self._db.execute(
                "UPDATE audit SET result = ?, detail = ?, finished_at = ? WHERE id = ?",
                (result, detail[:2000], _iso(), audit_id),
            )

    def get(self, audit_id: int) -> dict | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM audit WHERE id = ?", (audit_id,)).fetchone()
        return _row(row) if row else None

    def recent(self, limit: int = 50) -> list[dict]:
        limit = max(1, min(int(limit), 500))
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM audit ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [_row(r) for r in rows]


def _row(row: sqlite3.Row) -> dict:
    params = json.loads(row["params"] or "{}")
    if row["reason"]:
        params = {**params, "reason": row["reason"]}
    return {
        "id": row["id"],
        "at": row["at"],
        "user": row["user"],
        "app": row["app"],
        "action": row["action"],
        "params": params,
        "result": row["result"],
        "detail": row["detail"],
        "finished_at": row["finished_at"],
    }
