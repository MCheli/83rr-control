"""The Sessions section's proxy (app/sessions_api.py): sign-in, CSRF, masking.

All data here is synthetic (the shape of session-dispatch's status API, made-up values).
"""

import time

import httpx
import pytest
from conftest import make_dashboard
from fastapi.testclient import TestClient

from app.auth import SESSION_COOKIE, AuthSettings, seal
from app.main import create_app
from app.sessions_api import SessionsClient, mask, mask_text

EMAIL = "owner@example.com"
SECRET = b"s" * 40
CSRF = "csrf-token-for-tests"

# Built at run time so no scanner mistakes the fixtures for real credentials.
GH = "ghp_" + "Q" * 36
ANT = "sk-ant-" + "x" * 30
JWT = "eyJ" + "a" * 20 + "." + "b" * 20 + "." + "c" * 20

STATE = {
    "at": "2026-12-11T12:00:00+00:00",
    "polling": {"watched": True, "health_s": 15, "sessions_s": 20, "doctor_s": 900},
    "cache": {
        "bus_sessions": {
            "at": "2026-12-11T12:00:00+00:00",
            "ok": True,
            "ms": 120,
            "result": {
                "session_bus": [
                    {
                        "name": "demo-session",
                        "state": "working",
                        "workdir": "/Users/demo/repos/demo",
                        "at": "2026-12-11T11:55:00+00:00",
                        "model": "opus",
                        "permission_mode": "dontAsk",
                    }
                ]
            },
        },
        "bus_health": {
            "at": "2026-12-11T12:00:00+00:00",
            "ok": True,
            "ms": 80,
            "result": {"gateway": {"pid": 1, "uptime_s": 60}, "note": f"export GH_TOKEN={GH}"},
        },
    },
    "calls": [
        {
            "at": "2026-12-11T12:00:00+00:00",
            "tool": "bus_health",
            "source": "status page",
            "ok": True,
            "ms": 80,
            "error": None,
        }
    ],
    "canary": {"running": False, "runs": [], "every_h": 6, "checks": []},
    "verdicts": {"dispatcher": {"level": "ok", "text": "Reaching the Mac mini over ssh."}},
}
DETAIL = {
    "at": "2026-12-11T12:00:00+00:00",
    "status": {"name": "demo-session", "state": "working"},
    "status_error": None,
    "detail": {
        "brief": {"text": f"Use Authorization: Bearer {JWT} and key {ANT}", "truncated": False},
        "transcript": {
            "events": [
                {
                    "kind": "tool",
                    "tool": "Bash",
                    "input": "password=hunter2hunter2",
                    "outcome": "denied",
                }
            ]
        },
    },
    "detail_error": None,
    "logs": {"lines": [{"kind": "text", "text": "https://user:sup3rs3cret@example.com/x"}]},
    "logs_error": None,
}


class FakeDispatch:
    def __init__(self):
        self.calls = []
        self.down = False

    def handler(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("refused")
        self.calls.append(
            (
                request.method,
                request.url.path,
                dict(request.url.params),
                request.headers.get("x-status-page"),
            )
        )
        if request.url.path == "/api/state":
            return httpx.Response(200, json=STATE)
        if request.url.path == "/api/session/demo-session":
            return httpx.Response(200, json=DETAIL)
        if request.url.path == "/api/canary":
            if request.headers.get("x-status-page") != "1":
                return httpx.Response(403, json={"ok": False, "message": "Refused."})
            return httpx.Response(202, json={"ok": True, "message": "Started perm-check-x."})
        if request.url.path == "/api/refresh":
            return httpx.Response(200, json={"ok": True})
        return httpx.Response(404, json={"detail": "nope"})


@pytest.fixture
def setup():
    cfg = AuthSettings(
        client_id="cid",
        client_secret="x",
        allowed_emails=(EMAIL,),
        session_secret=SECRET,
        cookie_secure=False,
    )
    fake = FakeDispatch()
    app = create_app(make_dashboard(), mcp=False)
    app.state.auth_settings = cfg
    app.state.sessions_client = SessionsClient(
        "http://dispatch.test", httpx.Client(transport=httpx.MockTransport(fake.handler))
    )
    return TestClient(app, base_url="https://server.test"), fake


def sign_in(client, email=EMAIL):
    now = time.time()
    client.cookies.set(
        SESSION_COOKIE,
        seal(
            SECRET,
            "session",
            {"e": email, "c": CSRF, "i": int(now), "r": int(now), "x": now + 3600},
        ),
    )


PATHS = [
    ("GET", "/api/sessions"),
    ("GET", "/api/sessions/demo-session"),
    ("POST", "/api/sessions/checks/run"),
    ("POST", "/api/sessions/refresh"),
]


@pytest.mark.parametrize(("method", "path"), PATHS)
def test_signed_out_is_401_and_fetches_nothing(setup, method, path):
    client, fake = setup
    r = client.request(method, path, headers={"X-CSRF-Token": CSRF})
    assert r.status_code == 401
    assert fake.calls == []


@pytest.mark.parametrize(("method", "path"), PATHS)
def test_an_address_off_the_allowlist_is_401(setup, method, path):
    client, fake = setup
    sign_in(client, "someone-else@example.com")
    assert client.request(method, path, headers={"X-CSRF-Token": CSRF}).status_code == 401
    assert fake.calls == []


def test_overview_signed_in_is_proxied_with_view_and_masked(setup):
    client, fake = setup
    sign_in(client)
    r = client.get("/api/sessions")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    d = r.json()
    assert set(d) == set(STATE) | {"areas", "problems"}
    assert [a["key"] for a in d["areas"]][-1] == "permissions" and d["problems"] == []
    assert d["cache"]["bus_sessions"]["result"]["session_bus"][0]["name"] == "demo-session"
    assert GH not in r.text and "GH_TOKEN=[masked]" in d["cache"]["bus_health"]["result"]["note"]
    assert fake.calls == [("GET", "/api/state", {"view": "1"}, None)]


def test_detail_is_masked(setup):
    client, _ = setup
    sign_in(client)
    r = client.get("/api/sessions/demo-session")
    assert r.status_code == 200
    for secret in (GH, ANT, JWT, "hunter2hunter2", "sup3rs3cret"):
        assert secret not in r.text
    d = r.json()
    assert "Bearer [masked]" in d["detail"]["brief"]["text"]
    assert d["detail"]["transcript"]["events"][0]["input"] == "password=[masked]"
    assert d["logs"]["lines"][0]["text"] == "https://user:[masked]@example.com/x"


def test_detail_checks_the_name(setup):
    client, fake = setup
    sign_in(client)
    assert client.get("/api/sessions/Bad_Name").status_code == 400
    assert client.get("/api/sessions/" + "a" * 70).status_code == 400
    assert fake.calls == []


def test_run_check_needs_the_csrf_token(setup):
    client, fake = setup
    sign_in(client)
    assert client.post("/api/sessions/checks/run").status_code == 403
    assert (
        client.post("/api/sessions/checks/run", headers={"X-CSRF-Token": "wrong"}).status_code
        == 403
    )
    assert fake.calls == []
    r = client.post("/api/sessions/checks/run", headers={"X-CSRF-Token": CSRF})
    assert r.status_code == 202 and r.json()["ok"]
    # session-dispatch's own same-origin header is sent on POSTs.
    assert fake.calls == [("POST", "/api/canary", {}, "1")]


def test_refresh_needs_the_csrf_token(setup):
    client, fake = setup
    sign_in(client)
    assert client.post("/api/sessions/refresh").status_code == 403
    assert client.post("/api/sessions/refresh", headers={"X-CSRF-Token": CSRF}).status_code == 200
    assert fake.calls == [("POST", "/api/refresh", {}, "1")]


def test_dispatch_down_is_a_502(setup):
    client, fake = setup
    sign_in(client)
    fake.down = True
    r = client.get("/api/sessions")
    assert r.status_code == 502 and "unavailable" in r.json()["detail"]


def test_the_rest_of_the_page_stays_open(setup):
    client, _ = setup
    assert client.get("/api/summary").status_code == 200
    assert client.get("/api/me").json()["signed_in"] is False


def test_mask_leaves_ordinary_text_alone():
    plain = "Tests pass (14). Ran `make test` in /Users/demo/repos/tasks; tokens in: 48,211."
    assert mask_text(plain) == plain
    assert mask({"n": 3, "ok": True, "x": None, "l": ["a"]}) == {
        "n": 3,
        "ok": True,
        "x": None,
        "l": ["a"],
    }
    assert mask_text("api_key: abcdefgh12345") == "api_key: [masked]"
    assert (
        mask_text("-----BEGIN OPENSSH PRIVATE KEY-----\nAAAA\n-----END OPENSSH PRIVATE KEY-----")
        == "[masked]"
    )
