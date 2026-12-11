"""The Alert responder's server-side limits (engine.responder_refusal): only for calls the
control-page backend marks "agent": "alert-responder"; everyone else is unaffected."""

import time

from app.config import RESPONDER_AGENT
from tests.test_actions import USER, application, make

R = {"agent": RESPONDER_AGENT, "reason": "[alert-responder] crash loop"}


def apps(*names, statefulset=()):
    out = []
    for n in names:
        a = application(n)
        if n in statefulset:
            a["status"]["resources"].append(
                {"group": "apps", "kind": "StatefulSet", "namespace": n, "name": f"{n}-db"})
        out.append(a)
    return out


def test_responder_restart_and_sync_go_through_and_are_marked():
    _s, kube, audit, engine = make(apps("server-site", "tasks"))
    r = engine.run(USER, "server-site", "restart", dict(R))
    assert r.http == 202 or r.status in ("pending", "ok"), r
    assert audit.get(r.audit_id)["agent"] == RESPONDER_AGENT
    r2 = engine.run(USER, "tasks", "sync", dict(R))
    assert r2.status != "error", r2
    assert len(kube.workload_patches) == 1


def test_responder_only_restart_or_sync():
    _s, kube, audit, engine = make(apps("server-site"))
    for action in ("rollback", "resume_autosync"):
        r = engine.run(USER, "server-site", action, {**R, "revision_id": 1})
        assert r.http == 403 and "may only restart or sync" in r.detail
        assert audit.get(r.audit_id)["agent"] == RESPONDER_AGENT
    assert not kube.patches and not kube.workload_patches


def test_responder_deny_list_and_db_names():
    names = ("plex", "session-dispatch", "tasks-postgres", "my-db")
    _s, kube, _a, engine = make(apps(*names), allowlist=names, protected=())
    for n in names:
        r = engine.run(USER, n, "restart", dict(R))
        assert r.http == 403 and "deny list" in r.detail, (n, r.detail)
    assert not kube.workload_patches


def test_responder_never_restarts_a_statefulset():
    _s, kube, _a, engine = make(apps("tasks", statefulset=("tasks",)))
    r = engine.run(USER, "tasks", "restart", dict(R))
    assert r.http == 403 and "StatefulSet" in r.detail and not kube.workload_patches
    # Mark can.
    assert engine.run(USER, "tasks", "restart", {"reason": "mark"}).status != "error"


def test_responder_same_app_once_an_hour_then_hourly_cap():
    names = ("server-site", "tasks", "tasks-demo", "cookbook", "flask-api")
    _s, kube, _a, engine = make(apps(*names))
    assert engine.run(USER, "server-site", "restart", dict(R)).status != "error"
    r = engine.run(USER, "server-site", "sync", dict(R))
    assert r.http == 429 and "already did restart server-site" in r.detail
    for n in ("tasks", "tasks-demo", "cookbook"):
        assert engine.run(USER, n, "sync", dict(R)).status != "error"
    r = engine.run(USER, "flask-api", "restart", dict(R))
    assert r.http == 429 and "4 fixes in the last hour" in r.detail


def test_refused_attempts_dont_count_and_others_are_unaffected():
    _s, kube, _a, engine = make(apps("server-site", "plex-proxy"))
    engine.run(USER, "plex", "restart", dict(R))  # refused (protected), never counts
    assert engine.run(USER, "server-site", "restart", {"reason": "mark"}).status != "error"
    # Mark's restart doesn't block the responder, and the responder's doesn't block Mark.
    assert engine.run(USER, "server-site", "restart", dict(R)).status != "error"
    assert engine.run(USER, "server-site", "restart", {"reason": "mark"}).status != "error"
    # Any other "agent" value is ignored (no limits, not recorded as the responder).
    r = engine.run(USER, "server-site", "rollback", {"agent": "someone", "revision_id": 1})
    assert "may only" not in (r.detail or "")


def test_window_passes_after_an_hour(monkeypatch):
    _s, kube, audit, engine = make(apps("server-site"))
    assert engine.run(USER, "server-site", "restart", dict(R)).status != "error"
    later = time.time() + 3601
    engine.clock = lambda: later
    assert engine.responder_refusal("server-site", "restart") is None
