import json
import time

import httpx
import pytest
from conftest import make_dashboard
from fastapi.testclient import TestClient

from app import signing
from app.actions_api import ActionsClient
from app.auth import SESSION_COOKIE, AuthSettings, seal
from app.data import DataBoard
from app.incidents import QUIET_AFTER_S, alert_record, apply_triage, classify, group
from app.main import create_app
from app.sources_v2.history import Collector, EventStore, alert_rows

EMAIL = "mark@example.com"
SECRET = b"s" * 40
SIGNING = b"actions-signing-secret"
NOW = time.time()


def msg(mid, ago_min, title, priority=4, tags=None, message="details", **extra):
    return {"id": mid, "time": int(NOW - ago_min * 60), "event": "message", "topic": "homelab",
            "title": title, "message": message, "priority": priority, "tags": tags or [], **extra}


def alerts(*msgs):
    return [alert_record(m) for m in msgs]


# ---- grouping and recovery linking --------------------------------------------


def test_cron_failure_and_recovery_are_one_incident():
    out = group(alerts(
        msg("f1", 60, "cron job failed: kuma-push-ark", tags=["warning", "cron"]),
        msg("r1", 50, "cron job recovered: kuma-push-ark", 2, ["white_check_mark", "cron"]),
        msg("f2", 10, "cron job failed: kuma-push-ark", tags=["warning", "cron"]),
    ), NOW)
    assert len(out) == 2
    newer, older = out
    assert older["id"] == "f1" and older["recovered"] and older["recovery_id"] == "r1"
    assert older["state"] == "recovered" and older["source"] == "cron"
    assert [a["id"] for a in older["alerts"]] == ["r1", "f1"]
    # A failure after the recovery is a new incident.
    assert newer["id"] == "f2" and not newer["recovered"] and newer["state"] == "firing"


def test_kuma_down_up_linked_by_monitor():
    out = group(alerts(
        msg("d", 30, "ARK Server Down [Uptime-Kuma]", 5, ["red_circle"]),
        msg("x", 25, "cAdvisor Down [Uptime-Kuma]", 5),
        msg("u", 20, "ARK Server Up [Uptime-Kuma]", 4, ["green_circle"]),
    ), NOW)
    ark = next(i for i in out if i["id"] == "d")
    assert ark["recovered"] and ark["recovery_id"] == "u" and ark["title"].startswith("ARK")
    assert ark["source"] == "uptime-kuma" and ark["max_priority"] == 5
    cad = next(i for i in out if i["id"] == "x")
    assert not cad["recovered"]


def test_grafana_resolved_joins_firing_with_narrower_labels():
    out = group(alerts(
        msg("g1", 40, "🚨 [FIRING:1] k3s pod restarting repeatedly Homelab alerts "
                      "(knowledge-demo knowledge-demo knowledge-demo-5c8b485465-mksjj critical)",
            tags=["rotating_light", "grafana"]),
        msg("g2", 35, "🚨 [FIRING:2] k3s pod restarting repeatedly Homelab alerts "
                      "(knowledge-demo knowledge-demo critical)", tags=["grafana"]),
        msg("g3", 20, "✅ [RESOLVED] k3s pod restarting repeatedly Homelab alerts "
                      "(knowledge-demo knowledge-demo critical)", tags=["grafana"]),
        msg("n1", 15, "🚨 [FIRING:1] k3s pod not Ready Homelab alerts (p3-alert-test x critical)",
            tags=["grafana"]),
    ), NOW)
    restart = next(i for i in out if i["id"] == "g1")
    assert restart["count"] == 3 and restart["recovered"] and restart["recovery_id"] == "g3"
    assert restart["source"] == "grafana"
    assert "knowledge-demo-5c8b485465-mksjj" in restart["labels"]
    not_ready = next(i for i in out if i["id"] == "n1")
    assert not not_ready["recovered"]


def test_ups_pairs_and_generic_repeats():
    out = group(alerts(
        msg("u1", 90, "UPS connection lost", 4, ["warning"]),
        msg("u2", 80, "UPS connected", 2, ["electric_plug"]),
        msg("e1", 70, "502s from files.markcheli.com - 7 in 5 min", 5),
        msg("e2", 60, "502s from files.markcheli.com - 12 in 5 min", 5),
        msg("w", 50, "Watchtower updates on 83rr-poweredge", 2, ["whale"]),
    ), NOW)
    ups = next(i for i in out if i["id"] == "u1")
    assert ups["recovered"] and ups["recovery_id"] == "u2" and ups["source"] == "ups"
    burst = next(i for i in out if i["id"] == "e1")
    assert burst["count"] == 2 and not burst["recovered"]
    assert next(i for i in out if i["id"] == "w")["source"] == "watchtower"


def test_quiet_gap_starts_new_incident_and_recovery_only():
    day = QUIET_AFTER_S / 60
    out = group(alerts(
        msg("a", 3 * day, "Errors in grafana - 9 in 5 min"),
        msg("b", day - 5, "Errors in grafana - 4 in 5 min"),
        msg("r", 10, "cron job recovered: sbom-scan", 2),
    ), NOW)
    assert {i["id"] for i in out} == {"a", "b", "r"}
    assert next(i for i in out if i["id"] == "a")["state"] == "quiet"
    rec = next(i for i in out if i["id"] == "r")
    assert rec["recovery_only"] and rec["recovered"]


def test_classify_keys():
    assert classify({"title": "cron job failed: backup"}).key == "cron:backup"
    assert classify({"title": "cron job recovered: backup"}).role == "recover"
    assert classify({"title": "homelab Down [Uptime-Kuma]"}).key == "kuma:homelab"
    k = classify({"title": "✅ [RESOLVED] Disk almost full Homelab alerts (/data critical)"})
    assert k.family == "grafana" and k.role == "recover" and k.labels == {"/data", "critical"}


def test_apply_triage_matches_any_alert_and_flags():
    incs = group(alerts(
        msg("f1", 60, "cron job failed: x"), msg("r1", 50, "cron job recovered: x", 2),
        msg("k1", 40, "cAdvisor Down [Uptime-Kuma]", 5),
        msg("k2", 30, "Errors in fluent-bit - 3 in 5 min"),
    ), NOW)
    set_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(NOW - 35 * 60))
    apply_triage(incs, [
        {"incident_id": "zzz", "alert_ids": ["r1"], "status": "resolved", "note": "n",
         "set_at": set_at},
        {"incident_id": "k1", "alert_ids": ["k1"], "status": "investigating", "note": "",
         "set_at": set_at},
    ])
    cron = next(i for i in incs if i["id"] == "f1")
    assert cron["status"] == "resolved" and cron["reviewed"] and not cron["attention"]
    kuma = next(i for i in incs if i["id"] == "k1")
    assert kuma["status"] == "investigating" and kuma["attention"] and not kuma["reviewed"]
    errs = next(i for i in incs if i["id"] == "k2")
    assert errs["status"] == "open" and errs["triage"] is None and not errs["needs_review"]


def test_resolved_incident_that_fires_again_needs_attention():
    incs = group(alerts(msg("e1", 60, "Errors in x - 3 in 5 min"),
                        msg("e2", 5, "Errors in x - 8 in 5 min")), NOW)
    set_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(NOW - 30 * 60))
    apply_triage(incs, [{"incident_id": "e1", "status": "resolved", "note": "n",
                         "set_at": set_at, "alert_ids": ["e1"]}])
    assert incs[0]["refired_after_review"] and incs[0]["attention"] and not incs[0]["reviewed"]


# ---- the store: ingestion and backfill --------------------------------------------


def test_store_backfills_and_refreshes_alert_rows(tmp_path):
    store = EventStore(str(tmp_path / "history.db"))
    old = {"id": "a1", "time": int(NOW - 3600), "title": "Disk", "message": "x" * 2000,
           "priority": 4, "tags": ["grafana"]}
    # A row stored by an older version (short message, no source) ...
    store.add("deploy", [])
    store._conn.execute(
        "INSERT INTO events (kind, key, ts, app, data) VALUES ('alert', 'a1', ?, NULL, ?)",
        (old["time"], json.dumps({"id": "a1", "epoch": old["time"], "message": "x" * 600})))
    store._conn.commit()
    feed = [old, {"id": "a2", "time": int(NOW - 70 * 3600), "title": "Old", "priority": 3}]
    collector = Collector(store, {"alert": lambda: alert_rows(feed)}, 90, 60)
    collector.run_once()
    rows = {r["id"]: r for r in store.query("alert", NOW - 72 * 3600)}
    assert set(rows) == {"a1", "a2"}  # the whole 72 h window, a1 not duplicated
    assert len(rows["a1"]["message"]) == 2000 and rows["a1"]["source"] == "grafana"
    assert collector.status["alert"]["ok"]
    collector.run_once()  # polling again is a no-op
    assert store.count("alert", 0) == 2


# ---- API + action service --------------------------------------------------------


class FakeTriage:
    """The action service's /v1/triage, in memory, with its audit rows."""

    def __init__(self):
        self.records: dict[str, dict] = {}
        self.audit: list[dict] = []
        self.calls = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        user, _ = signing.verify(SIGNING, request.method, request.url.path, request.headers,
                                 request.content)
        self.calls.append((request.method, request.url.path, user))
        if request.method == "GET" and request.url.path == "/v1/triage":
            return httpx.Response(200, json={"records": list(self.records.values())})
        if request.method == "POST" and request.url.path.startswith("/v1/triage/"):
            assert user != "control-page"
            iid = request.url.path.rsplit("/", 1)[1]
            body = json.loads(request.content)
            before = self.records.get(iid, {}).get("status", "open")
            self.audit.append({"id": len(self.audit) + 1, "user": user, "app": "alerts",
                               "action": "alert-triage", "reason": body["reason"],
                               "params": {"incident_id": iid, "status": body["status"],
                                          "from_status": before}})
            rec = {"incident_id": iid, "status": body["status"], "note": body["note"],
                   "set_by": user, "via": body["via"],
                   "set_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                   "audit_id": len(self.audit), "alert_ids": body["alert_ids"],
                   "history": [{"status": body["status"], "from_status": before}]}
            self.records[iid] = rec
            return httpx.Response(200, json={"audit_id": rec["audit_id"], "status": "ok",
                                             "detail": f"{before} → {body['status']}",
                                             "record": rec})
        return httpx.Response(404, json={"detail": "not found"})


NTFY = [
    msg("f1", 60, "cron job failed: kuma-push-ark", tags=["warning", "cron"]),
    msg("r1", 50, "cron job recovered: kuma-push-ark", 2, ["white_check_mark", "cron"]),
    msg("k1", 30, "cAdvisor Down [Uptime-Kuma]", 5, ["red_circle"]),
    msg("t1", 20, "🚨 [FIRING:1] k3s pod not Ready Homelab alerts (p3-alert-test critical)",
        4, ["rotating_light", "grafana"]),
]


def ntfy_handler(request):
    return httpx.Response(200, text="\n".join(json.dumps(m) for m in NTFY) + "\n")


@pytest.fixture
def env(tmp_path):
    dash = make_dashboard(ntfy=ntfy_handler)
    store = EventStore(str(tmp_path / "history.db"))
    data = DataBoard(dash, store=store)
    data.collector.run_once()
    app = create_app(dash, data=data, mcp=False)
    app.state.auth_settings = AuthSettings(
        client_id="cid", client_secret="cs", allowed_emails=(EMAIL,), session_secret=SECRET,
        redirect_uri="https://server.test/auth/callback", cookie_secure=False)
    fake = FakeTriage()
    app.state.actions_client = ActionsClient(
        "http://actions", SIGNING, httpx.Client(transport=httpx.MockTransport(fake.handler)))
    client = TestClient(app, base_url="https://server.test")
    return client, fake, store


def sign_in(client):
    now = time.time()
    client.cookies.set(SESSION_COOKIE, seal(SECRET, "session", {
        "e": EMAIL, "c": "csrf-1", "i": int(now), "r": int(now), "x": now + 3600}))
    return {"X-CSRF-Token": "csrf-1"}


def test_incident_list_is_public_and_groups(env):
    client, fake, store = env
    assert store.count("alert", 0) == 4
    out = client.get("/api/alerts/incidents?days=7").json()
    ids = [i["id"] for i in out["incidents"]]
    assert set(ids) == {"f1", "k1", "t1"}
    cron = next(i for i in out["incidents"] if i["id"] == "f1")
    assert cron["recovered"] and cron["needs_review"]
    assert cron["review_label"] == "recovered, not reviewed"
    assert out["counts"]["open"] == 3 and out["counts"]["attention"] == 3
    assert out["triage_source"]["available"] is True
    # The page reads triage as itself.
    assert ("GET", "/v1/triage", "control-page") in fake.calls


def test_argo_incidents_list_and_triage_from_the_dispatchers_record(env):
    # The dispatcher wrote "investigating" when it sent the Argo incident (no ntfy push exists).
    client, fake, _ = env
    iid = "argo_dispatch-test-1212_hbcf875e048"
    at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 120))
    fake.records[iid] = {
        "incident_id": iid, "status": "investigating", "note": "Sent to Claude",
        "set_by": "alert-dispatcher", "via": "alert-dispatcher", "set_at": at, "audit_id": 1,
        "title": "[dispatch-test] Argo CD app dispatch-test-1212 is Missing", "source": "argocd",
        "alert_ids": [iid], "history": [{"status": "investigating", "from_status": "open",
                                         "set_at": at}]}
    fake.records["not-argo_x"] = {"incident_id": "not-argo_x", "status": "open", "set_at": at,
                                  "alert_ids": ["not-argo_x"], "history": []}
    out = client.get("/api/alerts/incidents?days=7&source=argocd").json()
    assert [i["id"] for i in out["incidents"]] == [iid]
    argo = out["incidents"][0]
    assert argo["status"] == "investigating" and argo["title"].startswith("[dispatch-test]")
    assert argo["source"] == "argocd" and argo["alerts"][0]["id"] == iid
    headers = sign_in(client)
    r = client.post(f"/api/alerts/incidents/{iid}/triage", headers=headers,
                    json={"status": "ignored", "note": "Dispatcher end-to-end test"})
    assert r.status_code == 200, r.text
    assert fake.records[iid]["status"] == "ignored"
    # An unknown argo-looking id is still refused.
    r = client.post("/api/alerts/incidents/argo_nope_h0000000000/triage", headers=headers,
                    json={"status": "ignored", "note": "unknown episode"})
    assert r.status_code == 404


def test_triage_write_needs_session_and_csrf(env):
    client, fake, _ = env
    r = client.post("/api/alerts/incidents/k1/triage", json={"status": "investigating"})
    assert r.status_code == 401
    sign_in(client)
    r = client.post("/api/alerts/incidents/k1/triage", json={"status": "investigating"})
    assert r.status_code == 403
    assert not [c for c in fake.calls if c[0] == "POST"]


def test_triage_set_through_action_service(env):
    client, fake, _ = env
    headers = sign_in(client)
    # Any alert id of the incident works: r1 is the recovery of incident f1.
    r = client.post("/api/alerts/incidents/r1/triage", headers=headers,
                    json={"status": "resolved", "note": "ARK pod restarted; next run fine"})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["incident_id"] == "f1" and out["record"]["status"] == "resolved"
    assert [c for c in fake.calls if c[0] == "POST"] == [("POST", "/v1/triage/f1", EMAIL)]
    assert fake.calls[-1] == ("GET", "/v1/triage", "control-page")  # cache refreshed
    assert fake.audit[-1]["reason"] == "ARK pod restarted; next run fine"
    assert set(fake.records["f1"]["alert_ids"]) == {"f1", "r1"}
    listing = client.get("/api/alerts/incidents?days=7").json()
    cron = next(i for i in listing["incidents"] if i["id"] == "f1")
    assert cron["status"] == "resolved" and cron["reviewed"] and not cron["needs_review"]
    assert cron["triage"]["set_by"] == EMAIL
    assert listing["incidents"][-1]["id"] == "f1"  # reviewed incidents sort last
    assert listing["counts"]["attention"] == 2 and listing["counts"]["reviewed"] == 1
    only_open = client.get("/api/alerts/incidents?days=7&include_reviewed=false").json()
    assert "f1" not in [i["id"] for i in only_open["incidents"]]


def test_triage_input_refused_before_service(env):
    client, fake, _ = env
    headers = sign_in(client)
    r = client.post("/api/alerts/incidents/k1/triage", headers=headers, json={"status": "done"})
    assert r.status_code == 400
    r = client.post("/api/alerts/incidents/k1/triage", headers=headers,
                    json={"status": "ignored", "note": ""})
    assert r.status_code == 400 and "needs a note" in r.json()["detail"]
    r = client.post("/api/alerts/incidents/nope404/triage", headers=headers,
                    json={"status": "investigating"})
    assert r.status_code == 404
    assert client.get("/api/alerts/incidents?status=bogus").status_code == 400
    assert not [c for c in fake.calls if c[0] == "POST"]


def test_triage_unavailable_still_lists(env):
    client, _, _ = env

    def down(request):
        raise httpx.ConnectError("down")

    client.app.state.actions_client = ActionsClient(
        "http://actions", SIGNING, httpx.Client(transport=httpx.MockTransport(down)))
    client.app.state.incidents._triage = None
    out = client.get("/api/alerts/incidents").json()
    assert out["triage_source"]["available"] is False
    assert len(out["incidents"]) == 3
