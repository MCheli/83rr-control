import base64
import hashlib
import json
import re
import secrets
import time
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

import httpx
import pytest
import sqlalchemy as sa
from conftest import make_dashboard, ntfy_handler
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from test_issues import dispatch_state_handler

from app import mcp_server, signing
from app.actions_api import ActionsClient
from app.alerts import NtfyReader
from app.auth import SESSION_COOKIE, AuthSettings, seal
from app.main import create_app
from app.sessions_api import SessionsClient

BASE = "https://control.markcheli.com"
CLAUDE = "https://claude.ai/api/mcp/auth_callback"
EMAIL = "mark@example.com"
SIGNING = b"actions-signing-secret"
AGENT_KEY = "ctl_agent_" + "k" * 40
POD_KEY = "ctl_pod_" + "p" * 40
HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}

READ_TOOLS = {
    "control_summary", "control_apps", "control_deploys", "control_workloads", "control_host",
    "control_alerts", "control_links", "control_map", "control_uptime", "control_certs",
    "control_backups", "control_security", "control_logs", "control_metrics", "control_history",
    "control_logs_search", "control_logs_tail", "control_logs_sources",
    "control_actions_catalog", "control_audit", "control_audit_entry", "alerts_recent",
    "control_issues", "control_permission_checks",
    "alerts_triage_list",
    # UniFi and Cloudflare (mcp_net.py); a preview changes nothing.
    "unifi_overview", "unifi_devices", "unifi_device", "unifi_pending_devices", "unifi_clients",
    "unifi_client", "unifi_networks", "unifi_wifi", "unifi_firewall_zones",
    "unifi_firewall_policies", "unifi_acl_rules", "unifi_dns_policies", "unifi_traffic_lists",
    "unifi_wans", "unifi_vpn", "unifi_change_preview",
    "cloudflare_zones", "cloudflare_dns_records", "cloudflare_zone_settings",
    "cloudflare_analytics", "cloudflare_dns_preview", "cloudflare_security_overview",
    "cloudflare_security_events", "cloudflare_security_rules", "cloudflare_traffic",
}
WRITE_TOOLS = {"control_sync", "control_restart", "control_rollback", "control_resume_autosync",
               "alerts_triage_set", "unifi_change_apply", "cloudflare_dns_apply"}


class FakeActions:
    def __init__(self):
        self.calls = []
        self.params = []
        self.triage = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        user, _ = signing.verify(SIGNING, request.method, request.url.path, request.headers,
                                 request.content)
        body = json.loads(request.content or b"{}")
        self.calls.append((request.method, request.url.path, user, body))
        self.params.append(dict(request.url.params))
        if request.url.path.startswith("/v1/net/") and "/read/" in request.url.path:
            if request.url.path.endswith("/read/missing"):
                return httpx.Response(404, json={"detail": "unknown view"})
            return httpx.Response(200, json={"view": request.url.path.rsplit("/", 1)[1],
                                             "user": user})
        if request.url.path.endswith("/preview"):
            return httpx.Response(200, json={"ok": True, "confirm_token": "uc_tok",
                                             "summary": "restart device 'AP'", "diff": [],
                                             "audit_id": 11})
        if request.url.path.endswith("/apply"):
            return httpx.Response(200, json={"ok": True, "audit_id": 12, "result": {}})
        if request.url.path == "/v1/catalog":
            return httpx.Response(200, json={"apps": {"tasks-demo": {"actions": ["sync"]}},
                                             "protected": ["edge"]})
        if request.url.path == "/v1/audit":
            return httpx.Response(200, json=[{"id": 1, "user": user}])
        if request.url.path == "/v1/audit/7":
            return httpx.Response(200, json={"id": 7, "result": "ok"})
        if request.url.path == "/v1/triage":
            return httpx.Response(200, json={"records": self.triage})
        if request.url.path.startswith("/v1/triage/"):
            iid = request.url.path.rsplit("/", 1)[1]
            rec = {"incident_id": iid, "status": body["status"], "note": body["note"],
                   "set_by": user, "via": body["via"], "set_at": "2099-01-01T00:00:00Z",
                   "audit_id": 9, "alert_ids": body["alert_ids"], "history": []}
            self.triage = [rec]
            return httpx.Response(200, json={"audit_id": 9, "status": "ok",
                                             "detail": f"open → {body['status']}", "record": rec})
        if request.url.path.startswith("/v1/actions/edge/"):
            return httpx.Response(403, json={"audit_id": 8, "status": "error",
                                             "detail": "edge is protected"})
        return httpx.Response(202, json={"audit_id": 7, "status": "pending", "detail": "started"})


async def fake_google(code, _config):
    return {"g-mark": {"sub": "1", "email": EMAIL, "email_verified": True},
            "g-other": {"sub": "2", "email": "x@example.com", "email_verified": True}}[code]


def _env(pod_key: str | None):
    cfg = AuthSettings(client_id="cid", client_secret="cs", allowed_emails=(EMAIL,),
                       session_secret=b"s" * 40, redirect_uri="https://server.test/auth/callback",
                       cookie_secure=False)
    actions = FakeActions()
    app = create_app(make_dashboard(), mcp=False)
    app.state.auth_settings = cfg
    app.state.sessions_client = SessionsClient("http://dispatch.test", httpx.Client(
        transport=httpx.MockTransport(dispatch_state_handler)))
    app.state.actions_client = ActionsClient(
        "http://actions", SIGNING, httpx.Client(transport=httpx.MockTransport(actions.handler)))
    engine = sa.create_engine("sqlite://", poolclass=StaticPool,
                              connect_args={"check_same_thread": False})
    ntfy = NtfyReader(base_url="http://ntfy", topic="homelab", token="tk_test",
                      transport=httpx.MockTransport(ntfy_handler))
    mount = mcp_server.mount(
        app, app.state.dashboard, app.state.data, cfg, app.state.actions_client,
        engine=engine, identity_fetcher=fake_google, ntfy=ntfy,
        agent_key_sha256=hashlib.sha256(AGENT_KEY.encode()).hexdigest(), agent_email=EMAIL,
        incidents=app.state.incidents,
        pod_key_sha256=hashlib.sha256(pod_key.encode()).hexdigest() if pod_key else "",
        responder_key_sha256=hashlib.sha256(RESPONDER_KEY.encode()).hexdigest(),
        issues=app.state.issues,
    )
    assert mount is not None
    with TestClient(app, base_url=BASE, follow_redirects=False) as client:
        yield client, actions


@pytest.fixture
def env():
    yield from _env(POD_KEY)


@pytest.fixture
def env_no_pod():
    yield from _env(None)


def rpc(client, method, params=None, token=AGENT_KEY):
    headers = {**HEADERS, "Authorization": f"Bearer {token}"}
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                       "clientInfo": {"name": "pytest", "version": "1"}}}
    r = client.post("/mcp", json=init, headers=headers)
    if r.status_code != 200:
        return r
    headers["mcp-protocol-version"] = r.json()["result"]["protocolVersion"]
    return client.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": method,
                                     "params": params or {}}, headers=headers)


def call(client, name, token=AGENT_KEY, **arguments):
    r = rpc(client, "tools/call", {"name": name, "arguments": arguments}, token=token)
    assert r.status_code == 200, r.text
    return r.json()["result"]


def payload(result):
    assert not result.get("isError"), result
    return result.get("structuredContent") or json.loads(result["content"][0]["text"])


def test_tool_list_reads_and_writes(env):
    client, _ = env
    r = rpc(client, "tools/list")
    tools = {t["name"]: t for t in r.json()["result"]["tools"]}
    assert set(tools) == READ_TOOLS | WRITE_TOOLS
    for name in READ_TOOLS:
        assert tools[name]["annotations"]["readOnlyHint"] is True, name
        assert tools[name]["description"], name
    for name in WRITE_TOOLS:
        assert tools[name]["annotations"]["readOnlyHint"] is False, name
        assert "audit log" in tools[name]["description"], name
    assert tools["control_rollback"]["annotations"]["destructiveHint"] is True
    assert tools["alerts_recent"]["description"].startswith("Recent homelab alerts")
    for name in ("unifi_change_preview", "unifi_change_apply", "cloudflare_dns_preview",
                 "cloudflare_dns_apply"):
        assert "explicit" in tools[name]["description"] and "yes" in tools[name]["description"]
    assert "show Mark the summary and diff" in tools["unifi_change_preview"]["description"]
    assert tools["unifi_change_apply"]["annotations"]["destructiveHint"] is True


def test_unifi_and_cloudflare_reads_go_signed_as_caller(env):
    client, actions = env
    out = payload(call(client, "unifi_clients", kind="wireless", limit=5))
    assert out == {"view": "clients", "user": EMAIL}
    assert actions.calls[-1][:3] == ("GET", "/v1/net/unifi/read/clients", EMAIL)
    assert actions.params[-1] == {"kind": "wireless", "limit": "5", "offset": "0"}
    payload(call(client, "unifi_networks", include_references=True))
    assert actions.params[-1] == {"include_references": "true"}
    r = rpc(client, "tools/call", {"name": "cloudflare_dns_records",
                                   "arguments": {"name": "cookbook"}})
    payload(r.json()["result"])
    assert actions.calls[-1][1] == "/v1/net/cloudflare/read/dns_records"
    assert actions.params[-1] == {"name": "cookbook"}


def test_cloudflare_security_tools_are_read_only_and_forward_their_filters(env):
    client, actions = env
    payload(call(client, "cloudflare_security_overview", window="7d"))
    assert actions.calls[-1][:3] == ("GET", "/v1/net/cloudflare/read/security_overview", EMAIL)
    assert actions.params[-1] == {"window": "7d"}
    payload(call(client, "cloudflare_security_events", action="block", country="CN",
                 path="wp-", limit=10))
    assert actions.calls[-1][1] == "/v1/net/cloudflare/read/security_events"
    assert actions.params[-1] == {"window": "24h", "action": "block", "country": "CN",
                                  "path": "wp-", "limit": "10"}
    payload(call(client, "cloudflare_security_rules"))
    assert actions.calls[-1][1] == "/v1/net/cloudflare/read/security_rules"
    payload(call(client, "cloudflare_traffic", window="30d"))
    assert actions.calls[-1][1] == "/v1/net/cloudflare/read/traffic"
    assert all(c[0] == "GET" for c in actions.calls)


def test_net_preview_and_apply_forward_with_reason(env):
    client, actions = env
    out = payload(call(client, "unifi_change_preview", resource="device", operation="restart",
                       id="ap-1", reason="AP stuck"))
    assert out["confirm_token"] == "uc_tok" and out["http_status"] == 200
    method, path, user, body = actions.calls[-1]
    assert (method, path, user) == ("POST", "/v1/net/unifi/preview", EMAIL)
    assert body["resource"] == "device" and body["reason"] == "[MCP agent key] AP stuck"
    payload(call(client, "unifi_change_apply", confirm_token="uc_tok"))
    assert actions.calls[-1][1] == "/v1/net/unifi/apply"
    assert actions.calls[-1][3]["confirm_token"] == "uc_tok"
    payload(call(client, "cloudflare_dns_preview", operation="delete", id="a" * 32,
                 allow_protected=False))
    assert actions.calls[-1][1] == "/v1/net/cloudflare/preview"
    assert actions.calls[-1][3]["allow_protected"] is False


def test_agent_key_reads_summary(env):
    client, _ = env
    out = payload(call(client, "control_summary"))
    assert {"apps", "pods", "host", "alerts"} <= set(out)


def test_wrong_key_refused(env):
    client, _ = env
    r = rpc(client, "tools/list", token="nope")
    assert r.status_code == 401


def test_pod_key_reads_and_writes_audited_as_agent_pod(env):
    client, actions = env
    out = payload(call(client, "control_summary", token=POD_KEY))
    assert {"apps", "pods", "host", "alerts"} <= set(out)
    payload(call(client, "control_sync", app="tasks-demo", reason="pod test", token=POD_KEY))
    method, path, user, body = actions.calls[-1]
    assert (method, path, user) == ("POST", "/v1/actions/tasks-demo/sync", EMAIL)
    assert body == {"reason": "[agent-pod] pod test"}
    payload(call(client, "alerts_triage_set", token=POD_KEY, incident_id="a1",
                 status="investigating", note="checking from a pod"))
    body = [c for c in actions.calls if c[0] == "POST"][-1][3]
    assert body["via"] == "agent-pod" and body["reason"].startswith("[agent-pod] ")
    payload(call(client, "unifi_change_preview", token=POD_KEY, resource="device",
                 operation="restart", id="ap-1", reason="AP stuck"))
    assert actions.calls[-1][3]["reason"] == "[agent-pod] AP stuck"
    # The agent key still says so.
    payload(call(client, "control_sync", app="tasks-demo", reason="t"))
    assert actions.calls[-1][3] == {"reason": "[MCP agent key] t"}


RESPONDER_KEY = "responder-key-" + "r" * 30


def test_responder_key_restart_sync_marked_and_nothing_else(env):
    client, actions = env
    out = payload(call(client, "control_summary", token=RESPONDER_KEY))
    assert {"apps", "pods"} <= set(out)
    payload(call(client, "control_restart", app="server-site", reason="crash loop",
                 token=RESPONDER_KEY))
    method, path, user, body = actions.calls[-1]
    assert (method, path, user) == ("POST", "/v1/actions/server-site/restart", EMAIL)
    assert body == {"reason": "[alert-responder] crash loop", "agent": "alert-responder"}
    payload(call(client, "control_sync", app="tasks-demo", reason="stuck", token=RESPONDER_KEY))
    assert actions.calls[-1][3]["agent"] == "alert-responder"
    n = len(actions.calls)
    for tool, args in (("control_rollback", {"app": "tasks-demo", "revision_id": 1}),
                       ("control_resume_autosync", {"app": "tasks-demo"}),
                       ("unifi_change_preview", {"resource": "device", "operation": "restart",
                                                 "id": "ap-1"})):
        r = call(client, tool, token=RESPONDER_KEY, reason="x", **args)
        text = json.dumps(r)
        assert r.get("isError") and "Alert responder may only" in text, (tool, text)
    assert len(actions.calls) == n  # nothing reached the action service
    payload(call(client, "alerts_triage_set", token=RESPONDER_KEY, incident_id="a1",
                 status="resolved", note="FIX: restart server-site, audit 1, reason: x, "
                 "result: healthy"))
    body = [c for c in actions.calls if c[0] == "POST"][-1][3]
    assert body["via"] == "alert-responder"
    # The pod key's calls stay unmarked.
    payload(call(client, "control_restart", app="server-site", reason="p", token=POD_KEY))
    assert actions.calls[-1][3] == {"reason": "[agent-pod] p"}


def test_wrong_pod_key_refused(env):
    client, _ = env
    assert rpc(client, "tools/list", token=POD_KEY + "x").status_code == 401
    assert rpc(client, "tools/list", token=POD_KEY[:-1]).status_code == 401


def test_pod_key_off_when_unset(env_no_pod):
    client, _ = env_no_pod
    assert rpc(client, "tools/list", token=POD_KEY).status_code == 401
    assert rpc(client, "tools/list").status_code == 200


def test_metadata_points_at_public_host(env):
    client, _ = env
    meta = client.get("/.well-known/oauth-protected-resource").json()
    assert meta["resource"] == f"{BASE}/mcp"


def test_apps_filter(env):
    client, _ = env
    everything = payload(call(client, "control_apps"))
    name = everything["apps"][0]["name"]
    one = payload(call(client, "control_apps", app=name))
    assert [a["name"] for a in one["apps"]] == [name]


def test_metrics_bad_input_is_tool_error(env):
    client, _ = env
    res = call(client, "control_metrics", metric="nope")
    assert res["isError"] is True
    assert "metric must be one of" in res["content"][0]["text"]


def test_history_kind_checked(env):
    client, _ = env
    assert call(client, "control_history", kind="bogus")["isError"] is True


def test_alerts_recent(env):
    client, _ = env
    out = payload(call(client, "alerts_recent", since="72h"))
    assert out["summary"]["matching"] == 2
    assert out["alerts"][0]["title"] == "Disk"
    out = payload(call(client, "alerts_recent", since="24h", min_priority=4))
    assert [a["id"] for a in out["alerts"]] == ["a1"]


def test_alerts_recent_unchanged_shape(env):
    client, _ = env
    out = payload(call(client, "alerts_recent", since="72h"))
    assert set(out) == {"summary", "alerts"}
    assert set(out["alerts"][0]) == {"time", "priority", "title", "message", "tags", "source", "id"}


def test_alerts_triage_list(env):
    client, actions = env
    out = payload(call(client, "alerts_triage_list", since="72h"))
    assert [i["id"] for i in out["incidents"]] == ["a1", "a2"]
    first = out["incidents"][0]
    assert first["status"] == "open" and first["triage"] is None
    assert first["review_label"] == "not reviewed" and first["alerts"][0]["id"] == "a1"
    assert out["counts"]["attention"] == 2 and out["returned"] == 2
    assert ("GET", "/v1/triage", "control-page", {}) in actions.calls
    assert call(client, "alerts_triage_list", status="done")["isError"] is True
    assert call(client, "alerts_triage_list", since="soon")["isError"] is True


def test_alerts_triage_set_is_audited_as_caller(env):
    client, actions = env
    out = payload(call(client, "alerts_triage_set", incident_id="a1", status="ignored",
                       note="test alert from the suite; nothing to fix"))
    assert out["record"]["status"] == "ignored" and out["audit_id"] == 9
    method, path, user, body = [c for c in actions.calls if c[0] == "POST"][-1]
    assert (method, path, user) == ("POST", "/v1/triage/a1", EMAIL)
    assert body["reason"] == "[MCP agent key] test alert from the suite; nothing to fix"
    assert body["via"] == "MCP agent key" and body["alert_ids"] == ["a1"]
    # The listing now shows it reviewed, and leaves it out by default.
    out = payload(call(client, "alerts_triage_list", since="72h"))
    assert [i["id"] for i in out["incidents"]] == ["a2"]
    out = payload(call(client, "alerts_triage_list", since="72h", include_reviewed=True))
    assert out["incidents"][-1]["triage"]["note"].startswith("test alert")


def test_alerts_triage_set_refuses_bad_input(env):
    client, actions = env
    assert call(client, "alerts_triage_set", incident_id="a1", status="resolved")["isError"]
    assert call(client, "alerts_triage_set", incident_id="nope", status="open")["isError"]
    assert call(client, "alerts_triage_set", incident_id="../x", status="open")["isError"]
    assert not [c for c in actions.calls if c[0] == "POST"]


def test_sync_goes_through_action_service_as_caller(env):
    client, actions = env
    out = payload(call(client, "control_sync", app="tasks-demo", reason="test"))
    assert out == {"audit_id": 7, "status": "pending", "detail": "started", "http_status": 202}
    method, path, user, body = actions.calls[-1]
    assert (method, path, user) == ("POST", "/v1/actions/tasks-demo/sync", EMAIL)
    assert body == {"reason": "[MCP agent key] test"}


def test_rollback_sends_revision(env):
    client, actions = env
    payload(call(client, "control_rollback", app="tasks-demo", revision_id=3))
    assert actions.calls[-1][3] == {"reason": "[MCP agent key]", "revision_id": 3}


def test_restart_and_resume(env):
    client, actions = env
    payload(call(client, "control_restart", app="tasks-demo"))
    payload(call(client, "control_resume_autosync", app="tasks-demo"))
    assert [c[1] for c in actions.calls[-2:]] == [
        "/v1/actions/tasks-demo/restart", "/v1/actions/tasks-demo/resume_autosync"]


def test_refusal_is_returned_not_hidden(env):
    client, _ = env
    out = payload(call(client, "control_restart", app="edge"))
    assert out["http_status"] == 403 and out["detail"] == "edge is protected"


def test_bad_app_name_never_reaches_service(env):
    client, actions = env
    res = call(client, "control_sync", app="../etc")
    assert res["isError"] is True
    assert actions.calls == []


def test_catalog_and_audit(env):
    client, actions = env
    assert "tasks-demo" in payload(call(client, "control_actions_catalog"))["apps"]
    assert payload(call(client, "control_audit", limit=5))["entries"][0]["user"] == EMAIL
    assert payload(call(client, "control_audit_entry", audit_id=7))["result"] == "ok"


def _pkce():
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode()).digest()
    return verifier, base64.urlsafe_b64encode(digest).decode().rstrip("=")


def _sign_in(client, google_code):
    reg = client.post("/register", json={
        "redirect_uris": [CLAUDE], "client_name": "Claude",
        "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"],
        "token_endpoint_auth_method": "client_secret_post"}).json()
    verifier, challenge = _pkce()
    r = client.get("/authorize", params={
        "client_id": reg["client_id"], "redirect_uri": CLAUDE, "response_type": "code",
        "code_challenge": challenge, "code_challenge_method": "S256", "state": "st"})
    assert r.status_code == 302, r.text
    page = client.get(r.headers["location"])
    form = dict(re.findall(r'name=(\w+) value="([^"]*)"', page.text))
    r = client.post("/consent", data={"request": form["request"], "csrf": form["csrf"],
                                      "action": "approve"})
    assert r.status_code == 303, r.text
    google = r.headers["location"]
    assert parse_qs(urlsplit(google).query)["redirect_uri"] == [f"{BASE}/auth/callback"]
    state = parse_qs(urlsplit(google).query)["state"][0]
    # Google returns to the page's own /auth/callback, which hands it to mcp_oauth.
    r = client.get("/auth/callback", params={"state": state, "code": google_code})
    return reg, verifier, r


def test_oauth_sign_in_through_page_callback(env):
    client, actions = env
    reg, verifier, r = _sign_in(client, "g-mark")
    assert r.status_code == 302 and r.headers["location"].startswith(CLAUDE)
    code = parse_qs(urlsplit(r.headers["location"]).query)["code"][0]
    tok = client.post("/token", data={
        "grant_type": "authorization_code", "code": code, "redirect_uri": CLAUDE,
        "client_id": reg["client_id"], "client_secret": reg["client_secret"],
        "code_verifier": verifier}).json()
    assert tok["access_token"].startswith("ctla_")
    payload(call(client, "control_sync", app="tasks-demo", token=tok["access_token"]))
    assert actions.calls[-1][2] == EMAIL
    assert actions.calls[-1][3]["reason"].startswith("[MCP (Claude)]")


def test_oauth_sign_in_refuses_other_accounts(env):
    client, _ = env
    _, _, r = _sign_in(client, "g-other")
    assert r.status_code == 302 and "error=access_denied" in r.headers["location"]


def test_mcp_callback_leaves_page_session_alone(env):
    client, _ = env
    now = time.time()
    client.cookies.set(SESSION_COOKIE, seal(b"s" * 40, "session", {
        "e": EMAIL, "c": "csrf-1", "i": int(now), "r": int(now), "x": now + 3600}))
    _, _, r = _sign_in(client, "g-mark")
    assert r.status_code == 302 and r.headers["location"].startswith(CLAUDE)
    assert not any(c.startswith((SESSION_COOKIE + "=", "cp_oauth="))
                   for c in r.headers.get_list("set-cookie"))
    me = client.get("/api/me").json()
    assert me["signed_in"] and me["csrf_token"] == "csrf-1"


def test_page_login_still_falls_through(env):
    client, _ = env
    r = client.get("/auth/callback", params={"state": "page-state", "code": "c"})
    assert r.status_code == 400
    assert "Sign-in expired" in r.text


def test_not_mounted_without_sign_in():
    app = create_app(make_dashboard())
    with TestClient(app) as client:
        assert client.post("/mcp", json={}).status_code in (404, 405)
        assert client.get("/.well-known/oauth-protected-resource").status_code == 404


def test_agent_key_verifier():
    verify = mcp_server.agent_key_verifier(hashlib.sha256(b"abc").hexdigest(), EMAIL)
    assert verify("abc") == EMAIL
    assert verify("abd") is None
    assert mcp_server.agent_key_verifier("", EMAIL)("abc") is None
    both = mcp_server.agent_key_verifier(hashlib.sha256(b"abc").hexdigest(), EMAIL,
                                         hashlib.sha256(b"pod").hexdigest())
    assert both("abc") == EMAIL and both("pod") == EMAIL and both("pox") is None
    pod_only = mcp_server.agent_key_verifier("", EMAIL, hashlib.sha256(b"pod").hexdigest())
    assert pod_only("pod") == EMAIL and pod_only("abc") is None and pod_only("") is None


def test_ntfy_since_formats():
    from app.alerts import AlertsError, ntfy_since
    tz = ZoneInfo("America/New_York")
    assert ntfy_since("1700000000", tz) == "1700000000"
    assert ntfy_since("abcdefABCDEF", tz) == "abcdefABCDEF"
    assert ntfy_since("2026-12-05T06:00", tz).isdigit()
    with pytest.raises(AlertsError):
        ntfy_since("yesterday-ish", tz)


def test_control_issues_and_permission_checks(env):
    client, _ = env
    out = payload(call(client, "control_issues"))
    perm = next(i for i in out["issues"] if i["key"] == "permissions")
    assert perm["title"] == "Broken: Permission check" and perm["severity"] == "bad"
    assert perm["link"].endswith("/sessions/checks")
    assert out["count"] == len(out["issues"]) and "panel_warnings" in out
    pc = payload(call(client, "control_permission_checks"))
    assert pc["available"] is True and pc["failing"] == ["write"]
    assert pc["checks"][0]["outcome"] == "refused"
    assert "ghp_" not in json.dumps(pc) and "[masked]" in pc["checks"][0]["error"]
    s = payload(call(client, "control_summary"))
    assert s["issues"]["count"] == out["count"]
    assert "Broken: Permission check" in s["issues"]["titles"]
    # The Alert responder may read them too.
    payload(call(client, "control_issues", token=RESPONDER_KEY, include_panels=False))
