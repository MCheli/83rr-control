"""/api/network and /api/cloudflare: signed as the page itself, cached, degrade cleanly."""

import json

import httpx
from conftest import make_dashboard
from fastapi.testclient import TestClient

from app import signing
from app.actions_api import ActionsClient
from app.main import create_app

SIGNING = b"actions-signing-secret"


def client_with(handler):
    app = create_app(make_dashboard(), mcp=False)
    app.state.actions_client = ActionsClient(
        "http://actions", SIGNING, httpx.Client(transport=httpx.MockTransport(handler)))
    return TestClient(app)


def test_network_panel_reads_the_summary_as_the_page():
    seen = []

    def handler(request):
        user, _ = signing.verify(SIGNING, request.method, request.url.path, request.headers,
                                 request.content)
        seen.append((request.method, request.url.path, user))
        return httpx.Response(200, json={"version": "11.1.61", "devices": {"total": 9}})

    client = client_with(handler)
    out = client.get("/api/network").json()
    assert out["version"] == "11.1.61" and out["source"]["available"] is True
    assert seen == [("GET", "/v1/net/unifi/read/summary", "control-page")]
    client.get("/api/network")
    assert len(seen) == 1  # cached
    client.get("/api/cloudflare")
    assert seen[-1] == ("GET", "/v1/net/cloudflare/read/summary", "control-page")


def test_not_configured_is_not_connected():
    def handler(request):
        return httpx.Response(503, json={"detail": "Cloudflare is not configured"})

    out = client_with(handler).get("/api/cloudflare").json()
    assert out["available"] is False and "not configured" in out["error"]


def test_upstream_failure_is_unavailable_not_500():
    def handler(request):
        raise httpx.ConnectError("down")

    r = client_with(handler).get("/api/network")
    assert r.status_code == 200
    assert r.json()["source"]["available"] is False


def test_no_write_route_on_the_page():
    def handler(request):
        return httpx.Response(200, json=json.loads("{}"))

    client = client_with(handler)
    assert client.post("/api/network", json={}).status_code in (404, 405)


def test_front_door_reads_its_own_view_as_the_page_and_caches_longer():
    seen = []

    def handler(request):
        user, _ = signing.verify(SIGNING, request.method, request.url.path, request.headers,
                                 request.content)
        seen.append((request.url.path, user))
        return httpx.Response(200, json={"zone": "markcheli.com", "available": False,
                                         "needs": "Analytics Read"})

    client = client_with(handler)
    out = client.get("/api/cloudflare/front-door").json()
    assert out["available"] is False and out["needs"] == "Analytics Read"
    assert seen == [("/v1/net/cloudflare/read/front_door", "control-page")]
    client.get("/api/cloudflare/front-door")
    client.get("/api/cloudflare")
    assert seen[1:] == [("/v1/net/cloudflare/read/summary", "control-page")]
    assert client.app.state.net.slow_cache.ttl == 300.0
