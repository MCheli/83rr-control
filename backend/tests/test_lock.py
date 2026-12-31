"""lock.ops: host routing, the sign-in handoff and the signed proxy to the timelock service."""

import hashlib
import hmac
import json
import time
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from conftest import make_dashboard
from fastapi.testclient import TestClient
from test_auth import CLIENT_ID, EMAIL, KEY, SECRET, Google, sign_in

from app import lock
from app.auth import AuthSettings, GoogleOIDC, seal
from app.main import create_app

LOCK = "lock.test"
SERVER = "server.test"
TL_SECRET = b"t" * 32


class FakeTimelock:
    def __init__(self):
        self.calls = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        h = request.headers
        expected = hmac.new(TL_SECRET, lock.canonical(
            h["X-Timelock-Timestamp"], h["X-Timelock-Nonce"], request.method,
            request.url.path, h["X-Timelock-User"], request.content), hashlib.sha256).hexdigest()
        assert hmac.compare_digest(expected, h["X-Timelock-Signature"])
        self.calls.append((request.method, request.url.path, h["X-Timelock-User"],
                           request.content))
        if request.url.path == "/v1/status":
            return httpx.Response(200, json={"phase": "locked"})
        if request.url.path == "/v1/session/start":
            return httpx.Response(409, json={"error": "Still locked: too early"})
        return httpx.Response(200, json={"ok": True})


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("CONTROL_LOCK_HOST", LOCK)
    monkeypatch.setenv("CONTROL_SERVER_HOST", SERVER)
    cfg = AuthSettings(client_id=CLIENT_ID, client_secret="x", allowed_emails=(EMAIL,),
                       session_secret=SECRET, redirect_uri=f"https://{SERVER}/auth/callback",
                       cookie_secure=False)
    google = Google()
    tl = FakeTimelock()
    app = create_app(make_dashboard())
    app.state.auth_settings = cfg
    app.state.oidc = GoogleOIDC(cfg, httpx.Client(transport=httpx.MockTransport(google.handler)),
                                key_for=lambda token: KEY.public_key())
    app.state.timelock_client = lock.TimelockClient(
        "http://timelock", TL_SECRET, httpx.Client(transport=httpx.MockTransport(tl.handler)))
    server = TestClient(app, base_url=f"https://{SERVER}")
    lockc = TestClient(app, base_url=f"https://{LOCK}")
    return server, lockc, google, tl, cfg


def handoff(server, lockc, google):
    sign_in(server, google)
    r = server.get("/handoff/lock", follow_redirects=False)
    assert r.status_code == 302
    loc = urlparse(r.headers["location"])
    assert loc.netloc == LOCK and loc.path == "/auth/lock/handoff"
    token = parse_qs(loc.query)["t"][0]
    return token, lockc.get("/auth/lock/handoff", params={"t": token}, follow_redirects=False)


def test_canonical_matches_go_vector():
    # same vector as timelock/timelock_test.go TestCanonicalVector
    body = b'{"confirm":true}'
    c = lock.canonical("1700000000", "0123456789abcdef", "post", "/v1/session/start",
                       "me@example.com", body)
    mac = hmac.new(b"k" * 32, c, hashlib.sha256).hexdigest()
    assert mac == "ff6e25b7656f9c47a3870ed737ae2f43f957fe8971823463bc9dfc28c5b7cf7b"


def test_lock_host_serves_only_the_lock_page(env):
    _, lockc, *_ = env
    for path in ("/", "/apps", "/api/summary", "/auth/login", "/mobile", "/handoff/lock"):
        r = lockc.get(path, follow_redirects=False)
        assert r.status_code == 302 and r.headers["location"] == "/lock", path
    assert lockc.post("/api/actions/x/sync").status_code == 404
    r = lockc.get("/api/lock/me")
    assert r.status_code == 200 and r.json()["signed_in"] is False
    assert r.json()["sign_in_url"] == f"https://{SERVER}/handoff/lock"
    assert r.headers["x-frame-options"] == "DENY"


def test_lock_api_not_on_server_host(env):
    server, *_ = env
    assert server.get("/api/lock/me").status_code == 404
    r = server.get("/lock", follow_redirects=False)
    assert r.headers["location"] == f"https://{LOCK}/lock"


def test_handoff_signed_out_goes_through_google_first(env):
    server, *_ = env
    r = server.get("/handoff/lock", follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "/auth/login?next=/handoff/lock"


def test_handoff_sets_host_only_cookie_and_is_single_use(env):
    server, lockc, google, _, _ = env
    token, r = handoff(server, lockc, google)
    assert r.status_code == 302 and r.headers["location"] == "/lock"
    cookie = r.headers["set-cookie"]
    assert cookie.startswith("lk_session=") and "HttpOnly" in cookie
    assert "domain" not in cookie.lower()
    me = lockc.get("/api/lock/me").json()
    assert me["signed_in"] and me["email"] == EMAIL and me["csrf_token"]
    # the same token again: refused
    lockc.cookies.clear()
    again = lockc.get("/auth/lock/handoff", params={"t": token}, follow_redirects=False)
    assert again.status_code == 400 and "already used" in again.text


def test_handoff_rejects_wrong_audience_expired_and_foreign(env):
    _, lockc, _, _, cfg = env
    now = time.time()
    s = cfg.session_secret
    bad = [
        seal(s, "lock-handoff", {"e": EMAIL, "a": "other.test", "j": "1", "x": now + 60}),
        seal(s, "lock-handoff", {"e": EMAIL, "a": LOCK, "j": "2", "x": now - 1}),
        seal(s, "session", {"e": EMAIL, "a": LOCK, "j": "3", "x": now + 60}),
        seal(b"x" * 40, "lock-handoff", {"e": EMAIL, "a": LOCK, "j": "4", "x": now + 60}),
    ]
    for t in bad:
        r = lockc.get("/auth/lock/handoff", params={"t": t}, follow_redirects=False)
        assert r.status_code == 400, t
    other = seal(s, "lock-handoff",
                 {"e": "else@example.com", "a": LOCK, "j": "5", "x": now + 60})
    assert lockc.get("/auth/lock/handoff", params={"t": other}).status_code == 403
    assert not lockc.get("/api/lock/me").json()["signed_in"]


def test_server_cookie_does_not_work_on_lock_host(env):
    server, lockc, google, _, _ = env
    sign_in(server, google)
    lockc.cookies.set("cp_session", server.cookies.get("cp_session"))
    lockc.cookies.set("lk_session", server.cookies.get("cp_session"))
    assert lockc.get("/api/lock/status").status_code == 401


def test_proxy_signed_and_csrf(env):
    server, lockc, google, tl, _ = env
    handoff(server, lockc, google)
    assert lockc.get("/api/lock/status").json() == {"phase": "locked"}
    assert tl.calls[-1][:3] == ("GET", "/v1/status", EMAIL)
    # POSTs need the CSRF token
    assert lockc.post("/api/lock/start", json={"confirm": True}).status_code == 403
    csrf = lockc.get("/api/lock/me").json()["csrf_token"]
    hdr = {"X-CSRF-Token": csrf}
    assert lockc.post("/api/lock/start", json={}, headers=hdr).status_code == 400
    r = lockc.post("/api/lock/start", json={"confirm": True}, headers=hdr)
    assert r.status_code == 409 and "too early" in r.json()["error"]
    assert tl.calls[-1][1] == "/v1/session/start"
    assert json.loads(tl.calls[-1][3]) == {"confirm": True}
    r = lockc.post("/api/lock/settings", json={"period_s": 86400, "session_s": 3600},
                   headers=hdr)
    assert r.status_code == 200 and tl.calls[-1][:2] == ("PUT", "/v1/settings")
    assert lockc.post("/api/lock/settings", json={"period_s": "x"}, headers=hdr).status_code == 400
    assert lockc.post("/api/lock/end", headers=hdr).status_code == 200


def test_signed_out_lock_api_401(env):
    _, lockc, *_ = env
    assert lockc.get("/api/lock/status").status_code == 401
    assert lockc.post("/api/lock/end").status_code == 401


def test_lock_service_down_is_502(env):
    server, lockc, google, _, _ = env
    handoff(server, lockc, google)

    def down(request):
        raise httpx.ConnectError("refused")

    lockc.app.state.timelock_client = lock.TimelockClient(
        "http://timelock", TL_SECRET, httpx.Client(transport=httpx.MockTransport(down)))
    r = lockc.get("/api/lock/status")
    assert r.status_code == 502 and "unavailable" in r.json()["error"]


def test_migration_pause_resume_need_csrf(env):
    server, lockc, google, tl, _ = env
    handoff(server, lockc, google)
    assert lockc.post("/api/lock/migration/pause").status_code == 403
    assert lockc.post("/api/lock/migration/resume").status_code == 403
    csrf = lockc.get("/api/lock/me").json()["csrf_token"]
    r = lockc.post("/api/lock/migration/pause", headers={"X-CSRF-Token": csrf})
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    assert tl.calls[-1][:3] == ("POST", "/v1/migration/pause", EMAIL)
    lockc.post("/api/lock/migration/resume", headers={"X-CSRF-Token": csrf})
    assert tl.calls[-1][:2] == ("POST", "/v1/migration/resume")
