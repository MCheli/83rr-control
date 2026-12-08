import json
import time
from urllib.parse import parse_qs, urlparse

import httpx
import jwt
import pytest
from conftest import make_dashboard
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from app import signing
from app.actions_api import ActionsClient
from app.auth import (
    OAUTH_COOKIE,
    SESSION_COOKIE,
    AuthSettings,
    GoogleOIDC,
    pkce_challenge,
    seal,
    unseal,
)
from app.main import create_app

CLIENT_ID = "123-test.apps.googleusercontent.com"
EMAIL = "mark@example.com"
SECRET = b"s" * 40
SIGNING = b"actions-signing-secret"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def id_token(nonce, email=EMAIL, verified=True, aud=CLIENT_ID, iss="https://accounts.google.com",
             exp_in=3600, key=KEY):
    now = int(time.time())
    claims = {"iss": iss, "aud": aud, "sub": "1", "email": email, "email_verified": verified,
              "name": "Mark", "picture": "https://example.com/p.png", "nonce": nonce,
              "iat": now, "exp": now + exp_in}
    return jwt.encode(claims, key, algorithm="RS256")


class Google:
    """Fake token endpoint: returns whatever token `make` builds from the PKCE verifier check."""

    def __init__(self):
        self.make = None
        self.challenge = None
        self.last = None

    def handler(self, request: httpx.Request) -> httpx.Response:
        form = parse_qs(request.content.decode())
        self.last = form
        if pkce_challenge(form["code_verifier"][0]) != self.challenge:
            return httpx.Response(400, json={"error": "invalid_grant"})
        return httpx.Response(200, json={"id_token": self.make()})


class FakeActions:
    def __init__(self):
        self.calls = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        user, _ = signing.verify(SIGNING, request.method, request.url.path, request.headers,
                                 request.content)
        self.calls.append((request.method, request.url.path, user, request.content))
        if request.url.path == "/v1/catalog":
            return httpx.Response(200, json={"apps": {"tasks-demo": {
                "actions": ["sync", "restart", "rollback", "resume_autosync"],
                "revisions": [], "autosync": True, "protected": False}}, "protected": []})
        if request.url.path == "/v1/audit":
            return httpx.Response(200, json=[{"id": 1, "user": user}])
        return httpx.Response(202, json={"audit_id": 7, "status": "pending", "detail": "ok"})


@pytest.fixture
def setup():
    cfg = AuthSettings(client_id=CLIENT_ID, client_secret="x", allowed_emails=(EMAIL,),
                       session_secret=SECRET, redirect_uri="https://server.test/auth/callback",
                       cookie_secure=False)
    google = Google()
    actions = FakeActions()
    app = create_app(make_dashboard())
    app.state.auth_settings = cfg
    app.state.oidc = GoogleOIDC(cfg, httpx.Client(transport=httpx.MockTransport(google.handler)),
                                key_for=lambda token: KEY.public_key())
    app.state.actions_client = ActionsClient(
        "http://actions", SIGNING, httpx.Client(transport=httpx.MockTransport(actions.handler)))
    client = TestClient(app, base_url="https://server.test")
    return client, google, actions, cfg


def sign_in(client, google, **token_kw):
    r = client.get("/auth/login", follow_redirects=False)
    assert r.status_code == 302
    q = parse_qs(urlparse(r.headers["location"]).query)
    google.challenge = q["code_challenge"][0]
    google.make = lambda: id_token(q["nonce"][0], **token_kw)
    return client.get("/auth/callback", params={"code": "c", "state": q["state"][0]},
                      follow_redirects=False), q


def csrf(client):
    return client.get("/api/me").json()["csrf_token"]


# ---- cookies --------------------------------------------------------------

def test_seal_roundtrip_and_tamper():
    tok = seal(SECRET, "session", {"e": EMAIL, "x": time.time() + 60})
    assert unseal(SECRET, "session", tok)["e"] == EMAIL
    assert unseal(SECRET, "oauth", tok) is None
    assert unseal(b"t" * 40, "session", tok) is None
    body, mac = tok.split(".")
    assert unseal(SECRET, "session", body[:-2] + "AA." + mac) is None
    assert unseal(SECRET, "session", seal(SECRET, "session", {"x": time.time() - 1})) is None


# ---- flow ---------------------------------------------------------------

def test_login_redirect_has_pkce_state_nonce(setup):
    client, *_ = setup
    r = client.get("/auth/login", follow_redirects=False)
    loc = urlparse(r.headers["location"])
    q = parse_qs(loc.query)
    assert loc.netloc == "accounts.google.com"
    assert q["code_challenge_method"] == ["S256"] and q["response_type"] == ["code"]
    assert q["redirect_uri"] == ["https://server.test/auth/callback"]
    assert q["state"][0] and q["nonce"][0] and q["login_hint"] == [EMAIL]
    cookie = r.headers["set-cookie"]
    assert OAUTH_COOKIE in cookie and "HttpOnly" in cookie and "samesite=lax" in cookie.lower()


def test_full_sign_in(setup):
    client, google, _, _ = setup
    r, _ = sign_in(client, google)
    assert r.status_code == 302 and r.headers["location"] == "/"
    cookies = r.headers.get_list("set-cookie")
    sess = next(c for c in cookies if c.startswith(SESSION_COOKIE + "="))
    assert "HttpOnly" in sess and "Max-Age=43200" in sess and "samesite=lax" in sess.lower()
    me = client.get("/api/me").json()
    assert me["signed_in"] and me["email"] == EMAIL and me["csrf_token"]
    assert google.last["grant_type"] == ["authorization_code"]


def test_secure_flag_by_default():
    assert AuthSettings().cookie_secure


@pytest.mark.parametrize("kw,needle", [
    ({"email": "someone@example.com"}, "not allowed"),
    ({"verified": False}, "not verified"),
    ({"aud": "other-client"}, "rejected"),
    ({"iss": "https://evil.example.com"}, "rejected"),
    ({"exp_in": -120}, "rejected"),
    ({"key": OTHER_KEY}, "rejected"),
])
def test_bad_id_tokens_refused(setup, kw, needle):
    client, google, _, _ = setup
    r, _ = sign_in(client, google, **kw)
    assert r.status_code in (400, 403) and needle in r.text
    assert client.get("/api/me").json()["signed_in"] is False


def test_wrong_nonce_refused(setup):
    client, google, _, _ = setup
    r = client.get("/auth/login", follow_redirects=False)
    q = parse_qs(urlparse(r.headers["location"]).query)
    google.challenge = q["code_challenge"][0]
    google.make = lambda: id_token("other-nonce")
    r = client.get("/auth/callback", params={"code": "c", "state": q["state"][0]})
    assert r.status_code == 400 and "nonce" in r.text


def test_state_mismatch_refused(setup):
    client, google, _, _ = setup
    client.get("/auth/login", follow_redirects=False)
    r = client.get("/auth/callback", params={"code": "c", "state": "forged"})
    assert r.status_code == 400 and "state" in r.text


def test_callback_without_login_cookie_refused(setup):
    client, *_ = setup
    r = client.get("/auth/callback", params={"code": "c", "state": "s"})
    assert r.status_code == 400


def test_unconfigured_login_is_503():
    client = TestClient(create_app(make_dashboard()))
    client.app.state.auth_settings = AuthSettings(client_id="", client_secret="",
                                                  allowed_emails=(), session_secret=b"")
    assert client.get("/auth/login", follow_redirects=False).status_code == 503
    assert client.get("/api/me").json()["signed_in"] is False
    assert client.get("/api/actions/catalog").status_code == 401


def test_logout_needs_csrf_and_clears(setup):
    client, google, _, _ = setup
    sign_in(client, google)
    assert client.post("/auth/logout").status_code == 403
    r = client.post("/auth/logout", headers={"X-CSRF-Token": csrf(client)})
    assert r.status_code == 200
    assert client.get("/api/me").json()["signed_in"] is False


# ---- actions API ----------------------------------------------------------

def test_actions_need_session(setup):
    client, _, actions, _ = setup
    assert client.get("/api/actions/catalog").status_code == 401
    assert client.post("/api/actions/tasks-demo/sync", json={}).status_code == 401
    assert client.get("/api/audit").status_code == 401
    assert actions.calls == []


def test_read_only_endpoints_stay_open(setup):
    client, *_ = setup
    assert client.get("/api/summary").status_code == 200
    assert client.get("/api/apps").status_code == 200


def test_action_needs_csrf(setup):
    client, google, actions, _ = setup
    sign_in(client, google)
    assert client.post("/api/actions/tasks-demo/sync", json={}).status_code == 403
    r = client.post("/api/actions/tasks-demo/sync", json={},
                    headers={"X-CSRF-Token": "wrong"})
    assert r.status_code == 403
    assert actions.calls == []


def test_action_forwarded_signed(setup):
    client, google, actions, _ = setup
    sign_in(client, google)
    r = client.post("/api/actions/tasks-demo/rollback",
                    json={"revision_id": 3, "reason": "bad deploy", "extra": "dropped"},
                    headers={"X-CSRF-Token": csrf(client)})
    assert r.status_code == 202 and r.json() == {"audit_id": 7, "status": "pending", "detail": "ok"}
    method, path, user, body = actions.calls[-1]
    assert (method, path, user) == ("POST", "/v1/actions/tasks-demo/rollback", EMAIL)
    assert json.loads(body) == {"revision_id": 3, "reason": "bad deploy"}


def test_action_input_validated(setup):
    client, google, actions, _ = setup
    sign_in(client, google)
    h = {"X-CSRF-Token": csrf(client)}
    assert client.post("/api/actions/tasks-demo/delete", json={}, headers=h).status_code == 400
    assert client.post("/api/actions/Bad_Name/sync", json={}, headers=h).status_code == 400
    r = client.post("/api/actions/tasks-demo/rollback", json={"revision_id": "1"}, headers=h)
    assert r.status_code == 400
    assert actions.calls == []


def test_catalog_marks_other_apps_protected(setup):
    client, google, _, _ = setup
    sign_in(client, google)
    cat = client.get("/api/actions/catalog").json()["apps"]
    assert cat["tasks-demo"]["protected"] is False
    assert cat["ntfy"]["protected"] is True and cat["ntfy"]["actions"] == []


def test_audit_forwarded(setup):
    client, google, actions, _ = setup
    sign_in(client, google)
    r = client.get("/api/audit", params={"limit": 5})
    assert r.status_code == 200 and r.json() == [{"id": 1, "user": EMAIL}]


def test_action_service_down_is_502(setup):
    client, google, _, _ = setup
    sign_in(client, google)

    def boom(request):
        raise httpx.ConnectError("refused")

    client.app.state.actions_client = ActionsClient(
        "http://actions", SIGNING, httpx.Client(transport=httpx.MockTransport(boom)))
    r = client.post("/api/actions/tasks-demo/sync", json={}, headers={"X-CSRF-Token": csrf(client)})
    assert r.status_code == 502 and r.json()["status"] == "error"
