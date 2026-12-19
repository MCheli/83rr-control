import copy
import json
import time

import pytest
from fastapi.testclient import TestClient

from app import signing
from app.audit import AuditLog
from app.config import ALWAYS_PROTECTED, Settings
from app.engine import Engine, autosync_enabled, revisions, rollout_done
from app.main import create_app

SECRET = b"test-secret-0123456789"
USER = "mark@example.com"


def application(name="tasks-demo", automated=True, enabled=None):
    auto = {"prune": True, "selfHeal": True}
    if enabled is not None:
        auto["enabled"] = enabled
    return {
        "metadata": {"name": name, "namespace": "argocd"},
        "spec": {
            "project": "homelab",
            "source": {"repoURL": "git@github.com:MCheli/homelab-k8s.git", "path": f"apps/{name}",
                       "targetRevision": "main",
                       "kustomize": {"images": ["ghcr.io/mcheli/tasks=ghcr.io/mcheli/tasks:latest@sha256:new"]}},
            "destination": {"namespace": name},
            "syncPolicy": {"automated": auto} if automated else {},
        },
        "status": {
            "sync": {"status": "Synced"},
            "health": {"status": "Healthy"},
            "resources": [
                {"group": "apps", "kind": "Deployment", "namespace": name, "name": name},
                {"kind": "Service", "namespace": name, "name": name},
            ],
            "operationState": {"phase": "Succeeded", "startedAt": "2026-12-07T10:00:00Z"},
            "history": [
                {"id": 0, "revision": "aaaaaaa111", "deployedAt": "2026-12-07T09:00:00Z",
                 "source": {"path": f"apps/{name}", "repoURL": "git@github.com:MCheli/homelab-k8s.git",
                            "targetRevision": "main"}},
                {"id": 1, "revision": "bbbbbbb222", "deployedAt": "2026-12-07T10:00:00Z",
                 "source": {"path": f"apps/{name}", "repoURL": "git@github.com:MCheli/homelab-k8s.git",
                            "targetRevision": "main",
                            "kustomize": {"images": ["ghcr.io/mcheli/tasks@sha256:old"]}}},
                {"id": 2, "revision": "bbbbbbb222", "deployedAt": "2026-12-07T11:00:00Z",
                 "source": {"path": f"apps/{name}", "repoURL": "git@github.com:MCheli/homelab-k8s.git",
                            "targetRevision": "main",
                            "kustomize": {"images": ["ghcr.io/mcheli/tasks=ghcr.io/mcheli/tasks:latest@sha256:new"]}}},
            ],
        },
    }


def deployment(gen=2, observed=2, updated=1, available=1, replicas=1):
    return {"metadata": {"generation": gen}, "spec": {"replicas": 1},
            "status": {"observedGeneration": observed, "updatedReplicas": updated,
                       "availableReplicas": available, "replicas": replicas}}


class FakeKube:
    """Mimics the API: patches are recorded; a patched operation 'completes' on the next get."""

    def __init__(self, apps=None, clock=time.time):
        self.apps = {a["metadata"]["name"]: a for a in (apps or [application()])}
        self.patches = []
        self.workload_patches = []
        self.clock = clock
        self.fail_patch = False

    def get_app(self, name):
        if name not in self.apps:
            exc = RuntimeError("not found")
            exc.status, exc.reason = 404, "Not Found"
            raise exc
        app = self.apps[name]
        if app.get("operation"):
            app.pop("operation")
            app["status"]["operationState"] = {
                "phase": "Succeeded",
                "startedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.clock())),
            }
        return copy.deepcopy(app)

    def patch_app(self, name, body):
        if self.fail_patch:
            exc = RuntimeError("forbidden")
            exc.status, exc.reason = 403, "Forbidden"
            raise exc
        self.patches.append(copy.deepcopy(body))
        app = self.apps[name]
        if "operation" in body:
            app["operation"] = body["operation"]
        auto = body.get("spec", {}).get("syncPolicy", {}).get("automated")
        if auto is not None:
            target = app["spec"]["syncPolicy"]["automated"]
            for k, v in auto.items():
                if v is None:
                    target.pop(k, None)
                else:
                    target[k] = v

    def get_workload(self, kind, ns, name):
        return deployment()

    def patch_workload(self, kind, ns, name, body):
        self.workload_patches.append((kind, ns, name, body))


def make(apps=None, **cfg):
    settings = Settings(signing_secret=SECRET, allowed_emails=(USER,), db_path=":memory:",
                        health_timeout=1, poll_interval=0, **cfg)
    kube = FakeKube(apps)
    audit = AuditLog(":memory:")
    engine = Engine(settings, kube, audit, sleep=lambda s: None, spawn=lambda fn: fn())
    return settings, kube, audit, engine


@pytest.fixture
def env():
    settings, kube, audit, engine = make()
    client = TestClient(create_app(settings, engine, audit))
    return settings, kube, audit, engine, client


def signed(method, path, body=b"", user=USER, secret=SECRET, **kw):
    return signing.sign(secret, method, path, user, body, **kw)


# ---- signing ------------------------------------------------------------

def test_sign_verify_roundtrip():
    h = signed("POST", "/v1/actions/a/sync", b"{}")
    assert signing.verify(SECRET, "POST", "/v1/actions/a/sync", h, b"{}")[0] == USER


@pytest.mark.parametrize("change", ["path", "body", "user", "method", "secret"])
def test_signature_binds_everything(change):
    h = signed("POST", "/v1/actions/a/sync", b'{"x":1}')
    path, body, method, secret = "/v1/actions/a/sync", b'{"x":1}', "POST", SECRET
    if change == "path":
        path = "/v1/actions/a/restart"
    elif change == "body":
        body = b'{"x":2}'
    elif change == "user":
        h = {**h, signing.H_USER: "evil@example.com"}
    elif change == "method":
        method = "GET"
    else:
        secret = b"other"
    with pytest.raises(signing.SignatureError):
        signing.verify(secret, method, path, h, body)


def test_signature_expires():
    h = signed("GET", "/v1/catalog", now=time.time() - 61)
    with pytest.raises(signing.SignatureError, match="window"):
        signing.verify(SECRET, "GET", "/v1/catalog", h)
    h = signed("GET", "/v1/catalog", now=time.time() + 61)
    with pytest.raises(signing.SignatureError):
        signing.verify(SECRET, "GET", "/v1/catalog", h)


def test_empty_secret_refuses():
    with pytest.raises(signing.SignatureError):
        signing.verify(b"", "GET", "/v1/catalog", signed("GET", "/v1/catalog"))


# ---- allowlist ----------------------------------------------------------

def test_protected_wins_over_allowlist():
    s = Settings(allowlist=("tasks-demo", "argocd", "control-page", "edge"), protected=ALWAYS_PROTECTED)
    assert s.allowed("tasks-demo")
    for name in ("argocd", "control-page", "edge", "control-actions", "root"):
        assert not s.allowed(name)
    assert not s.allowed("plex")


def test_default_allowlist_has_no_protected_app():
    s = Settings()
    assert not set(s.allowlist) & set(s.protected)


def test_env_protected_extends_never_replaces(monkeypatch):
    monkeypatch.setenv("CONTROL_ACTIONS_PROTECTED", "tasks")
    s = Settings()
    assert "tasks" in s.protected and "argocd" in s.protected and not s.allowed("tasks")


# ---- helpers ------------------------------------------------------------

def test_revisions_newest_first_with_images():
    revs = revisions(application())
    assert [r["id"] for r in revs] == [2, 1, 0]
    assert revs[1]["image"] == "ghcr.io/mcheli/tasks@sha256:old"
    assert revs[2]["image"] is None


def test_autosync_flag():
    assert autosync_enabled(application())
    assert not autosync_enabled(application(enabled=False))
    assert not autosync_enabled(application(automated=False))


def test_rollout_done():
    assert rollout_done("Deployment", deployment())
    assert not rollout_done("Deployment", deployment(observed=1))
    assert not rollout_done("Deployment", deployment(replicas=2))


# ---- engine -------------------------------------------------------------

def test_sync_sets_operation_and_gates():
    _, kube, audit, engine = make()
    r = engine.run(USER, "tasks-demo", "sync", {"reason": "test"})
    assert r.http == 202 and r.status == "pending"
    op = kube.patches[0]["operation"]
    assert op["initiatedBy"]["username"] == f"83rr-control:{USER}"
    assert op["info"] == [{"name": "Reason", "value": "test"}]
    assert "sync" in op and "source" not in op["sync"]
    row = audit.get(r.audit_id)
    assert row["result"] == "ok" and "Healthy" in row["detail"]


def test_rollback_pauses_then_syncs_history_source_with_old_image():
    _, kube, audit, engine = make()
    r = engine.run(USER, "tasks-demo", "rollback", {"revision_id": 1})
    assert r.http == 202
    assert kube.patches[0] == {"spec": {"syncPolicy": {"automated": {"enabled": False}}}}
    sync = kube.patches[1]["operation"]["sync"]
    assert sync["revision"] == "bbbbbbb222"
    assert sync["source"]["kustomize"]["images"] == ["ghcr.io/mcheli/tasks@sha256:old"]
    assert "pinned" in r.detail
    assert not autosync_enabled(kube.apps["tasks-demo"])
    assert audit.get(r.audit_id)["result"] == "ok"


def test_rollback_to_entry_without_override_uses_git_pin():
    _, kube, _, engine = make()
    engine.run(USER, "tasks-demo", "rollback", {"revision_id": 0})
    assert "kustomize" not in kube.patches[1]["operation"]["sync"]["source"]


def test_rollback_needs_valid_revision():
    _, kube, audit, engine = make()
    for params in ({}, {"revision_id": "x"}, {"revision_id": 99}):
        r = engine.run(USER, "tasks-demo", "rollback", params)
        assert r.http == 400 and r.status == "error"
    assert kube.patches == []


def test_resume_autosync_removes_enabled():
    _, kube, audit, engine = make([application(enabled=False)])
    r = engine.run(USER, "tasks-demo", "resume_autosync", {})
    assert r.http == 202
    assert kube.patches == [{"spec": {"syncPolicy": {"automated": {"enabled": None}}}}]
    assert autosync_enabled(kube.apps["tasks-demo"])
    r = engine.run(USER, "tasks-demo", "resume_autosync", {})
    assert r.http == 400


def test_restart_patches_only_workloads():
    _, kube, audit, engine = make()
    r = engine.run(USER, "tasks-demo", "restart", {})
    assert r.http == 202
    assert len(kube.workload_patches) == 1
    kind, ns, name, body = kube.workload_patches[0]
    assert (kind, ns, name) == ("Deployment", "tasks-demo", "tasks-demo")
    assert "kubectl.kubernetes.io/restartedAt" in body["spec"]["template"]["metadata"]["annotations"]
    assert audit.get(r.audit_id)["result"] == "ok"


def test_protected_and_unlisted_apps_refused():
    _, kube, audit, engine = make([application("control-page"), application("plex")],
                                  allowlist=("control-page", "tasks-demo"))
    r = engine.run(USER, "control-page", "restart", {})
    assert r.http == 403 and "protected" in r.detail
    r = engine.run(USER, "plex", "restart", {})
    assert r.http == 403 and "allowlist" in r.detail
    assert kube.patches == [] and kube.workload_patches == []
    assert [row["result"] for row in audit.recent()] == ["refused", "refused"]


def test_unknown_action_refused():
    _, kube, _, engine = make()
    assert engine.run(USER, "tasks-demo", "delete", {}).http == 400


def test_running_operation_refused():
    app = application()
    app["status"]["operationState"]["phase"] = "Running"
    _, kube, _, engine = make([app])
    assert engine.run(USER, "tasks-demo", "sync", {}).http == 409
    assert kube.patches == []


def test_health_timeout_recorded():
    app = application()
    app["status"]["health"]["status"] = "Degraded"
    _, kube, audit, engine = make([app])
    r = engine.run(USER, "tasks-demo", "sync", {})
    row = audit.get(r.audit_id)
    assert row["result"] == "error" and "timed out" in row["detail"]


def test_long_params_stay_readable():
    audit = AuditLog(":memory:")
    aid = audit.record(USER, "unifi", "unifi-preview", {"id": "x" * 5000, "operation": "update"},
                       "", "refused", "too long")
    row = audit.get(aid)
    assert row["params"]["operation"] == "update" and len(row["params"]["id"]) < 300
    # A row cut mid-JSON by an older version is still listed.
    audit.db.execute("UPDATE audit SET params = ? WHERE id = ?", ('{"id": "xxxx', aid))
    assert audit.recent(5)[0]["params"] == {"unreadable": '{"id": "xxxx'}


def test_api_error_recorded():
    _, kube, audit, engine = make()
    kube.fail_patch = True
    r = engine.run(USER, "tasks-demo", "sync", {})
    assert r.http == 502 and "403" in r.detail
    assert audit.get(r.audit_id)["result"] == "error"


def test_error_text_stays_out_of_the_response():
    # The client's exception text goes to the audit row and the log, never the caller.
    _, kube, audit, engine = make([application(enabled=False)])  # already paused: one patch
    kube.fail_patch = True
    r = engine.run(USER, "tasks-demo", "rollback", {"revision_id": 1})
    assert r.http == 502 and "forbidden" not in r.detail
    assert "rollback sync failed (Kubernetes API answered HTTP 403)" in r.detail
    assert "resume_autosync" in r.detail and f"audit {r.audit_id}" in r.detail
    assert "Forbidden" in audit.get(r.audit_id)["detail"]

    r = engine.run(USER, "tasks-demo", "rollback", {"revision_id": "x"})
    assert r.http == 400 and r.detail == "revision_id must be an integer"


def test_unknown_app_answers_without_exception_text():
    _, kube, audit, engine = make(allowlist=("tasks-demo", "gone-demo"))
    r = engine.run(USER, "gone-demo", "sync", {})
    assert r.http == 404 and r.detail == "no Argo CD application gone-demo"
    assert "Not Found" in audit.get(r.audit_id)["detail"]


def test_catalog_lists_only_allowed():
    _, kube, _, engine = make([application(), application("cookbook-demo", enabled=False)],
                              allowlist=("tasks-demo", "cookbook-demo", "control-page"))
    cat = engine.catalog()
    assert set(cat["apps"]) == {"tasks-demo", "cookbook-demo"}
    assert cat["apps"]["cookbook-demo"]["autosync"] is False
    assert cat["apps"]["cookbook-demo"]["pinned"] is True
    assert "control-page" in cat["protected"]


# ---- HTTP: signatures, replay, audit ------------------------------------

def test_http_signed_action(env):
    _, kube, audit, _, client = env
    body = json.dumps({"reason": "why"}).encode()
    path = "/v1/actions/tasks-demo/sync"
    r = client.post(path, content=body, headers=signed("POST", path, body))
    assert r.status_code == 202, r.text
    assert r.json()["status"] == "pending"
    assert audit.recent()[0]["user"] == USER


def test_http_unsigned_refused_and_audited(env):
    _, kube, audit, _, client = env
    r = client.post("/v1/actions/tasks-demo/sync", content=b"{}")
    assert r.status_code == 401
    assert kube.patches == []
    row = audit.recent()[0]
    assert row["result"] == "refused" and row["user"] == "unverified"


def test_http_replay_refused(env):
    _, kube, audit, _, client = env
    path = "/v1/actions/tasks-demo/restart"
    h = signed("POST", path, b"{}")
    assert client.post(path, content=b"{}", headers=h).status_code == 202
    r = client.post(path, content=b"{}", headers=h)
    # The caller learns only "unauthorized"; the reason is in the audit row.
    assert r.status_code == 401 and r.json()["detail"] == "unauthorized"
    assert "replayed" in audit.get(r.json()["audit_id"])["detail"]
    assert len(kube.workload_patches) == 1


def test_http_stale_refused(env):
    _, kube, _, _, client = env
    path = "/v1/actions/tasks-demo/sync"
    r = client.post(path, content=b"{}", headers=signed("POST", path, b"{}", now=time.time() - 120))
    assert r.status_code == 401 and kube.patches == []


def test_http_user_not_allowed(env):
    _, kube, _, _, client = env
    path = "/v1/actions/tasks-demo/sync"
    r = client.post(path, content=b"{}", headers=signed("POST", path, b"{}", user="x@example.com"))
    assert r.status_code == 401 and kube.patches == []


def test_http_signature_for_other_app_refused(env):
    _, kube, _, _, client = env
    h = signed("POST", "/v1/actions/tasks-demo/sync", b"{}")
    r = client.post("/v1/actions/cookbook-demo/sync", content=b"{}", headers=h)
    assert r.status_code == 401 and kube.patches == []


def test_http_catalog_and_audit_need_signature(env):
    _, _, _, _, client = env
    assert client.get("/v1/catalog").status_code == 401
    assert client.get("/v1/audit").status_code == 401
    assert client.get("/v1/catalog", headers=signed("GET", "/v1/catalog")).status_code == 200
    r = client.get("/v1/audit", params={"limit": 5}, headers=signed("GET", "/v1/audit"))
    assert r.status_code == 200 and isinstance(r.json(), list)


def test_http_healthz_open(env):
    assert env[4].get("/healthz").json() == {"status": "ok"}


# ---- alert triage --------------------------------------------------------

def post_triage(client, incident_id, body, user=USER):
    raw = json.dumps(body).encode()
    path = f"/v1/triage/{incident_id}"
    return client.post(path, content=raw, headers=signed("POST", path, raw, user=user))


def get_signed(client, path, user=USER):
    return client.get(path, headers=signed("GET", path, user=user))


def test_triage_set_writes_record_history_and_audit(env):
    _, kube, audit, _, client = env
    r = post_triage(client, "abcDEF123456", {
        "status": "investigating", "note": "looking", "via": "web", "reason": "looking",
        "title": "cron job failed: backup", "source": "cron",
        "alert_ids": ["abcDEF123456", "zzz111"]})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["status"] == "ok" and out["detail"] == "open → investigating"
    rec = out["record"]
    assert rec["status"] == "investigating" and rec["set_by"] == USER and rec["via"] == "web"
    assert rec["alert_ids"] == ["abcDEF123456", "zzz111"]
    r = post_triage(client, "abcDEF123456", {
        "status": "resolved", "note": "disk filled; cleaned, re-ran OK",
        "via": "MCP agent key", "reason": "[MCP agent key] disk filled; cleaned, re-ran OK",
        "title": "cron job failed: backup"})
    rec = r.json()["record"]
    assert [h["status"] for h in rec["history"]] == ["resolved", "investigating"]
    assert rec["history"][0]["from_status"] == "investigating"
    row = audit.get(rec["audit_id"])
    assert row["action"] == "alert-triage" and row["app"] == "alerts"
    assert row["result"] == "ok" and row["user"] == USER
    assert row["params"]["reason"].startswith("[MCP agent key]")
    assert row["params"]["from_status"] == "investigating"
    assert row["detail"] == "investigating → resolved: cron job failed: backup"
    # Audit-only: the cluster is never touched.
    assert kube.patches == [] and kube.workload_patches == []


def test_triage_refusals_are_audited(env):
    _, _, audit, _, client = env
    r = post_triage(client, "abc123", {"status": "done"})
    assert r.status_code == 400 and "status must be one of" in r.json()["detail"]
    r = post_triage(client, "abc123", {"status": "resolved", "note": ""})
    assert r.status_code == 400 and "needs a note" in r.json()["detail"]
    r = post_triage(client, "abc123", {"status": "open", "note": "x" * 1001})
    assert r.status_code == 400
    rows = audit.recent(10)
    assert [x["result"] for x in rows[:3]] == ["refused"] * 3
    assert all(x["action"] == "alert-triage" for x in rows[:3])
    assert audit.triage_get("abc123") is None


def test_triage_needs_allowed_signed_user(env):
    _, _, audit, _, client = env
    r = post_triage(client, "abc123", {"status": "open"}, user="control-page")
    assert r.status_code == 401
    r = client.post("/v1/triage/abc123", content=b'{"status":"open"}')
    assert r.status_code == 401
    assert audit.triage_get("abc123") is None


def test_triage_read_allowed_to_page_reader(env):
    _, _, _, _, client = env
    post_triage(client, "abc123", {"status": "ignored", "note": "test alert"})
    r = get_signed(client, "/v1/triage", user="control-page")
    assert r.status_code == 200
    assert [x["incident_id"] for x in r.json()["records"]] == ["abc123"]
    assert get_signed(client, "/v1/triage/abc123", user="control-page").json()["note"] == "test alert"
    assert get_signed(client, "/v1/triage/nope", user=USER).status_code == 404
    assert get_signed(client, "/v1/triage", user="someone@example.com").status_code == 401
    # The page reader can't read the audit log or act.
    assert get_signed(client, "/v1/audit", user="control-page").status_code == 401
