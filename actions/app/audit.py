"""Append-only audit log and replay guard in SQLite (on the service's PVC).

Rows are inserted once per request and later updated only to record the
outcome of the health gate (result/detail/finished_at); nothing is deleted.
Alert triage (status + note per incident, set from the control page or its
MCP connector) is kept here too: each change writes its audit row ("alert-triage"),
the current record and a history row in one transaction.
The nonce table remembers every signed request's nonce so a captured request
cannot be replayed, even across a restart.

One connection, one lock: the alert dispatcher keeps its tables in the same file and
reaches them through `AuditLog.db`, so no two connections in this process ever wait
on SQLite's file lock (its busy wait polls and can starve one connection while the
other commits back to back; that was the "database is locked" on requests).
"""

import json
import logging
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
CREATE TABLE IF NOT EXISTS triage (
    incident_id TEXT PRIMARY KEY,
    status      TEXT NOT NULL,
    note        TEXT NOT NULL DEFAULT '',
    set_by      TEXT NOT NULL,
    via         TEXT NOT NULL DEFAULT '',
    set_at      TEXT NOT NULL,
    audit_id    INTEGER NOT NULL,
    title       TEXT NOT NULL DEFAULT '',
    source      TEXT NOT NULL DEFAULT '',
    alert_ids   TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS triage_history (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    incident_id TEXT NOT NULL,
    status      TEXT NOT NULL,
    from_status TEXT NOT NULL,
    note        TEXT NOT NULL DEFAULT '',
    set_by      TEXT NOT NULL,
    via         TEXT NOT NULL DEFAULT '',
    set_at      TEXT NOT NULL,
    audit_id    INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS triage_history_incident ON triage_history (incident_id, id);
"""

TRIAGE_STATUSES = ("open", "investigating", "resolved", "ignored")

# Nonces older than this can't be replayed anyway (signatures are valid for 60 s).
NONCE_KEEP_S = 600
# Old nonces are cleared at most this often, not on every request.
NONCE_PRUNE_EVERY_S = 60
# Only another process (an operator's sqlite3 shell, a copy) can hold the file lock.
BUSY_TIMEOUT_S = 30.0

PARAMS_MAX = 2000
PARAM_VALUE_MAX = 200

log = logging.getLogger("actions.audit")


def _params_json(params: dict) -> str:
    """`params` as JSON of at most PARAMS_MAX characters that still parses: long values are
    cut one by one (a cut through the middle of the text would leave a row no reader can load)."""
    text = json.dumps(params, sort_keys=True, default=str)
    if len(text) <= PARAMS_MAX:
        return text
    short = {}
    for key, value in params.items():
        as_text = value if isinstance(value, str) else json.dumps(value, default=str)
        short[str(key)[:60]] = value if len(as_text) <= PARAM_VALUE_MAX else (
            as_text[:PARAM_VALUE_MAX] + "…")
    text = json.dumps(short, sort_keys=True, default=str)
    return text if len(text) <= PARAMS_MAX else json.dumps({"truncated": True})


def _iso(ts: float | None = None) -> str:
    return datetime.fromtimestamp(time.time() if ts is None else ts, UTC).isoformat(
        timespec="seconds"
    ).replace("+00:00", "Z")


class Rows:
    """A statement's result, read in full while the lock was held."""

    def __init__(self, rows: list[sqlite3.Row], lastrowid: int | None) -> None:
        self._rows = rows
        self.lastrowid = lastrowid

    def fetchone(self) -> sqlite3.Row | None:
        return self._rows[0] if self._rows else None

    def fetchall(self) -> list[sqlite3.Row]:
        return self._rows


class SharedDB:
    """The audit log's connection for other users of the same file (the dispatcher):
    each statement runs, and its rows are read, under the audit log's lock."""

    def __init__(self, conn: sqlite3.Connection, lock: threading.RLock) -> None:
        self._conn = conn
        self._lock = lock

    def execute(self, sql: str, params: tuple | list = ()) -> Rows:
        with self._lock:
            cur = self._conn.execute(sql, params)
            return Rows(cur.fetchall(), cur.lastrowid)

    def executescript(self, script: str) -> None:
        with self._lock:
            self._conn.executescript(script)


class AuditLog:
    def __init__(self, path: Path | str) -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.path, timeout=BUSY_TIMEOUT_S, check_same_thread=False,
                                   isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        self.db = SharedDB(self._db, self._lock)
        self._nonce_pruned = 0.0
        with self._lock:
            if self.path != ":memory:":
                self._db.execute("PRAGMA journal_mode=WAL")
            self._db.executescript(SCHEMA)
            cols = {r[1] for r in self._db.execute("PRAGMA table_info(audit)").fetchall()}
            if "agent" not in cols:
                # Which agent the backend says made the call (alert-responder); '' for others.
                self._db.execute("ALTER TABLE audit ADD COLUMN agent TEXT NOT NULL DEFAULT ''")

    def use_nonce(self, nonce: str, ts: float | None = None) -> bool:
        """Record a nonce; False if it was seen before (a replay)."""
        now = int(time.time() if ts is None else ts)
        with self._lock:
            if now - self._nonce_pruned >= NONCE_PRUNE_EVERY_S:
                self._nonce_pruned = now
                try:
                    self._db.execute("DELETE FROM nonces WHERE ts < ?", (now - NONCE_KEEP_S,))
                except sqlite3.OperationalError as exc:
                    # Housekeeping only: the INSERT below is the replay check.
                    log.warning("nonce cleanup skipped: %s", exc)
            try:
                self._db.execute("INSERT INTO nonces (nonce, ts) VALUES (?, ?)", (nonce, now))
            except sqlite3.IntegrityError:
                return False
        return True

    def record(self, user: str, app: str, action: str, params: dict, reason: str,
               result: str, detail: str = "", agent: str = "") -> int:
        with self._lock:
            cur = self._db.execute(
                "INSERT INTO audit (at, user, app, action, params, reason, result, detail,"
                " finished_at, agent) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    _iso(), user[:200], app[:100], action[:50],
                    _params_json(params), reason[:500], result,
                    detail[:2000], None if result == "pending" else _iso(), agent[:50],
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

    def count_since(self, app: str, action: str, since: float, results: tuple[str, ...]) -> int:
        """Rows for app/action at or after `since` (unix time) with one of `results`."""
        with self._lock:
            row = self._db.execute(
                f"SELECT COUNT(*) FROM audit WHERE app = ? AND action = ? AND at >= ?"
                f" AND result IN ({','.join('?' * len(results))})",
                (app, action, _iso(since), *results),
            ).fetchone()
        return int(row[0])

    def agent_actions(self, agent: str, since: float, app: str | None = None,
                      actions: tuple[str, ...] = ("restart", "sync")) -> list[dict]:
        """`agent`'s actions at or after `since` that went out (pending, ok or error; not refused),
        newest first; one app's only when `app` is given."""
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM audit WHERE agent = ? AND at >= ? AND result != 'refused'"
                " AND (? IS NULL OR app = ?) ORDER BY id DESC LIMIT 500",
                (agent, _iso(since), app, app),
            ).fetchall()
        rows = [r for r in rows if r["action"] in actions]
        return [_row(r) for r in rows]

    def recent(self, limit: int = 50) -> list[dict]:
        limit = max(1, min(int(limit), 500))
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM audit ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [_row(r) for r in rows]

    # ---- alert triage --------------------------------------------------
    # One transaction writes the audit row, the current record and its history row,
    # so no triage change exists without its audit entry.

    def triage_set(self, user: str, incident_id: str, status: str, note: str, via: str,
                   reason: str, title: str, source: str, alert_ids: list[str]) -> dict:
        at = _iso()
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                row = self._db.execute(
                    "SELECT status FROM triage WHERE incident_id = ?", (incident_id,)
                ).fetchone()
                before = row["status"] if row else "open"
                params = {"incident_id": incident_id, "status": status, "from_status": before,
                          "title": title[:120], "source": source}
                detail = f"{before} → {status}: {title}"
                cur = self._db.execute(
                    "INSERT INTO audit (at, user, app, action, params, reason, result, detail,"
                    " finished_at) VALUES (?, ?, 'alerts', 'alert-triage', ?, ?, 'ok', ?, ?)",
                    (at, user[:200], _params_json(params), reason[:500],
                     detail[:2000], at),
                )
                aid = int(cur.lastrowid)
                self._db.execute(
                    "INSERT INTO triage (incident_id, status, note, set_by, via, set_at, audit_id,"
                    " title, source, alert_ids) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
                    " ON CONFLICT (incident_id) DO UPDATE SET status = excluded.status,"
                    " note = excluded.note, set_by = excluded.set_by, via = excluded.via,"
                    " set_at = excluded.set_at, audit_id = excluded.audit_id,"
                    " title = excluded.title, source = excluded.source,"
                    " alert_ids = excluded.alert_ids",
                    (incident_id, status, note, user[:200], via[:80], at, aid, title[:200],
                     source[:40], json.dumps(alert_ids[:200])),
                )
                self._db.execute(
                    "INSERT INTO triage_history (incident_id, status, from_status, note, set_by,"
                    " via, set_at, audit_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (incident_id, status, before, note, user[:200], via[:80], at, aid),
                )
                self._db.execute("COMMIT")
            except Exception:
                self._db.execute("ROLLBACK")
                raise
        return self.triage_get(incident_id) or {}

    def triage_get(self, incident_id: str) -> dict | None:
        with self._lock:
            row = self._db.execute(
                "SELECT * FROM triage WHERE incident_id = ?", (incident_id,)
            ).fetchone()
            if row is None:
                return None
            hist = self._db.execute(
                "SELECT * FROM triage_history WHERE incident_id = ? ORDER BY id DESC",
                (incident_id,),
            ).fetchall()
        return _triage(row, hist)

    def triage_list(self, since: str | None = None, limit: int = 2000) -> list[dict]:
        limit = max(1, min(int(limit), 5000))
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM triage WHERE set_at >= ? ORDER BY set_at DESC LIMIT ?",
                (since or "", limit),
            ).fetchall()
            ids = [r["incident_id"] for r in rows]
            hist: dict[str, list] = {i: [] for i in ids}
            for i in range(0, len(ids), 500):
                chunk = ids[i:i + 500]
                for h in self._db.execute(
                    f"SELECT * FROM triage_history WHERE incident_id IN"
                    f" ({','.join('?' * len(chunk))}) ORDER BY id DESC",
                    chunk,
                ).fetchall():
                    hist[h["incident_id"]].append(h)
        return [_triage(r, hist[r["incident_id"]]) for r in rows]


def _triage(row: sqlite3.Row, hist: list[sqlite3.Row]) -> dict:
    return {
        "incident_id": row["incident_id"],
        "status": row["status"],
        "note": row["note"],
        "set_by": row["set_by"],
        "via": row["via"],
        "set_at": row["set_at"],
        "audit_id": row["audit_id"],
        "title": row["title"],
        "source": row["source"],
        "alert_ids": json.loads(row["alert_ids"] or "[]"),
        "history": [
            {"status": h["status"], "from_status": h["from_status"], "note": h["note"],
             "set_by": h["set_by"], "via": h["via"], "set_at": h["set_at"],
             "audit_id": h["audit_id"]}
            for h in hist
        ],
    }


def _row(row: sqlite3.Row) -> dict:
    try:
        params = json.loads(row["params"] or "{}")
    except ValueError:
        # A row written before params were cut value by value: one bad row never hides the log.
        params = {"unreadable": (row["params"] or "")[:PARAM_VALUE_MAX]}
    if not isinstance(params, dict):
        params = {"value": params}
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
        "agent": row["agent"] if "agent" in row.keys() else "",
    }
