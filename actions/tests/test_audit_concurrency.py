"""Regression: "database is locked" on signed requests (Dec 17 2026).

The dispatcher used to open its own connection to audit.db. While its writes
held SQLite's file lock (offer updates committed back to back, slowed by CPU
throttling at the pod's limit), the audit log's nonce cleanup waited in SQLite's
polling busy wait until the 5 s default timeout ran out.
Both now share one connection under one lock, so a request's nonce check waits
for the statement in progress instead of failing.
"""

import sqlite3
import threading
import time
import uuid

from app.audit import AuditLog
from app.dispatch import Dispatcher, DispatchSettings


def test_a_slow_dispatcher_write_does_not_fail_a_request(tmp_path):
    """The dispatcher's write holds the database longer than SQLite's old 5 s default
    (what CPU throttling at the pod's limit did); the request's nonce check waits for
    it and succeeds instead of raising "database is locked"."""
    audit = AuditLog(tmp_path / "audit.db")
    disp = Dispatcher(audit, DispatchSettings())
    started = threading.Event()

    def slow(v):
        started.set()
        time.sleep(5.5)
        return v

    # Before the fix the dispatcher had a connection of its own; now it is the audit log's.
    conn = disp._db if isinstance(disp._db, sqlite3.Connection) else audit._db
    conn.create_function("slow", 1, slow)
    writer = threading.Thread(target=lambda: disp._db.execute(
        "INSERT INTO dispatch_state (key, value) VALUES ('k', slow('1'))"))
    writer.start()
    assert started.wait(5)
    try:
        assert audit.use_nonce(uuid.uuid4().hex)
    finally:
        writer.join()


def test_dispatcher_shares_the_audit_connection(tmp_path):
    audit = AuditLog(tmp_path / "audit.db")
    disp = Dispatcher(audit, DispatchSettings())
    assert disp._db is audit.db


def test_replay_is_still_rejected_and_old_nonces_are_pruned(tmp_path):
    audit = AuditLog(tmp_path / "audit.db")
    t0 = 1_800_000_000
    assert audit.use_nonce("n1", ts=t0)
    assert not audit.use_nonce("n1", ts=t0 + 1)  # a replay
    assert audit.use_nonce("n2", ts=t0 + 30)
    # Within a minute of the last cleanup nothing is deleted; a replay is still refused.
    assert not audit.use_nonce("n1", ts=t0 + 50)
    # Past the keep window and the cleanup interval, old nonces go (they can't be
    # replayed then anyway: signatures are valid for 60 s).
    assert audit.use_nonce("n3", ts=t0 + 700)
    left = [r[0] for r in audit.db.execute("SELECT nonce FROM nonces").fetchall()]
    assert left == ["n3"]


def test_a_failed_cleanup_does_not_fail_the_request(tmp_path):
    audit = AuditLog(tmp_path / "audit.db")
    real = audit._db

    class LockedOnDelete:
        def execute(self, sql, params=()):
            if sql.startswith("DELETE FROM nonces"):
                raise sqlite3.OperationalError("database is locked")
            return real.execute(sql, params)

    audit._db = LockedOnDelete()
    assert audit.use_nonce("n1", ts=1_800_000_000)
    assert not audit.use_nonce("n1", ts=1_800_000_100)  # still a replay
