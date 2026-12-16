"""The /v1/net endpoints: signatures, who may read what, preview/apply over HTTP, audit."""

from __future__ import annotations

import json

import pytest
from fake_unifi import D_AP, D_GW
from fastapi.testclient import TestClient
from net_helpers import rid
from test_actions import SECRET, USER, FakeKube

from app import signing
from app.config import Settings
from app.engine import Engine  # noqa: I001
from app.main import create_app
from app.net.unifi import UniFiError


@pytest.fixture
def http(net, audit, fake, fake_cf):
    settings = Settings(signing_secret=SECRET, allowed_emails=(USER,), db_path=":memory:")
    engine = Engine(settings, FakeKube(), audit, sleep=lambda s: None, spawn=lambda fn: fn())
    return TestClient(create_app(settings, engine, audit, net))


def call(client, method, path, body=None, user=USER, params=None):
    raw = json.dumps(body).encode() if body is not None else b""
    headers = signing.sign(SECRET, method, path, user, raw)
    if raw:
        headers["Content-Type"] = "application/json"
    return client.request(method, path, content=raw or None, headers=headers, params=params)


def test_unsigned_reads_and_writes_are_refused(http, audit, fake):
    assert http.get("/v1/net/unifi/read/overview").status_code == 401
    assert http.post("/v1/net/unifi/preview", json={}).status_code == 401
    assert http.post("/v1/net/cloudflare/apply", json={"confirm_token": "x"}).status_code == 401
    assert [r["result"] for r in audit.recent(3)] == ["refused"] * 3
    assert fake.calls == []


def test_page_reader_gets_only_the_summaries(http, fake):
    r = call(http, "GET", "/v1/net/unifi/read/summary", user="control-page")
    assert r.status_code == 200 and r.json()["devices"]["total"] == 5
    assert call(http, "GET", "/v1/net/cloudflare/read/summary", user="control-page"
                ).status_code == 200
    assert call(http, "GET", "/v1/net/status", user="control-page").json()["unifi"] == "configured"
    for path in ("/v1/net/unifi/read/clients", "/v1/net/unifi/read/wifi",
                 "/v1/net/cloudflare/read/dns_records"):
        assert call(http, "GET", path, user="control-page").status_code == 401
    assert call(http, "POST", "/v1/net/unifi/preview", {"resource": "device"},
                user="control-page").status_code == 401


def test_signed_reads_with_params(http):
    r = call(http, "GET", "/v1/net/unifi/read/clients", params={"kind": "wireless"})
    assert r.status_code == 200 and r.json()["total"] == 3
    assert call(http, "GET", "/v1/net/unifi/read/nope").status_code == 404
    r = call(http, "GET", "/v1/net/unifi/read/device", params={"id": "missing"})
    assert r.status_code == 404
    r = call(http, "GET", "/v1/net/cloudflare/read/dns_records", params={"name": "cookbook"})
    assert r.json()["records"][0]["proxied"] is True


def test_preview_apply_over_http(http, audit, fake):
    r = call(http, "POST", "/v1/net/unifi/preview",
             {"resource": "device", "operation": "restart", "id": D_AP, "reason": "AP stuck"})
    out = r.json()
    assert r.status_code == 200 and out["ok"] and out["confirm_token"]
    r = call(http, "POST", "/v1/net/unifi/apply", {"confirm_token": out["confirm_token"],
                                                    "reason": "Mark said yes"})
    assert r.status_code == 200 and r.json()["ok"]
    rows = audit.recent(2)
    assert rows[0]["action"] == "unifi-apply" and rows[0]["params"]["reason"] == "Mark said yes"
    assert rows[1]["params"]["reason"] == "AP stuck"
    # replaying the apply body with a fresh signature: the token is spent
    r = call(http, "POST", "/v1/net/unifi/apply", {"confirm_token": out["confirm_token"]})
    assert r.status_code == 409 and "already used" in r.json()["error"]


def test_guarded_preview_over_http(http, fake, fake_cf):
    out = call(http, "POST", "/v1/net/unifi/preview",
               {"resource": "device", "operation": "restart", "id": D_GW}).json()
    assert not out["ok"] and "the gateway" in out["refused"][0]
    out = call(http, "POST", "/v1/net/cloudflare/preview",
               {"operation": "delete", "id": rid(2)}).json()
    assert not out["ok"] and "83rr control" in out["refused"][0]
    assert fake.writes == [] and fake_cf.writes == []


def test_token_of_another_user_is_refused(http):
    settings_user = "other@example.com"
    out = call(http, "POST", "/v1/net/unifi/preview",
               {"resource": "device", "operation": "restart", "id": D_AP}).json()
    r = call(http, "POST", "/v1/net/unifi/apply", {"confirm_token": out["confirm_token"]},
             user=settings_user)
    assert r.status_code == 401  # not an allowed email at all


def test_read_error_returns_the_public_message_only(http, net, monkeypatch):
    def boom(*a, **kw):
        raise UniFiError("gateway unreachable", detail="ConnectError('internal detail')")

    monkeypatch.setattr(net, "read", boom)
    r = call(http, "GET", "/v1/net/unifi/read/clients")
    assert r.status_code == 502 and r.json() == {"detail": "gateway unreachable"}


def test_bad_body(http):
    raw = b"[1,2]"
    headers = signing.sign(SECRET, "POST", "/v1/net/unifi/preview", USER, raw)
    r = http.post("/v1/net/unifi/preview", content=raw, headers=headers)
    assert r.status_code == 400
