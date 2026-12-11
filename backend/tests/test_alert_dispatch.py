"""Alert dispatcher intake (alert_dispatch.py): candidate filter, offers, the live
ntfy stream, the status endpoint, the Alerts tab marks and the MCP tool."""

import json
import time

import httpx
import pytest
from conftest import make_dashboard
from fastapi.testclient import TestClient

from app import signing
from app.actions_api import ActionsClient
from app.alert_dispatch import AlertDispatch, is_candidate, offers
from app.data import DataBoard
from app.incidents import alert_record, group
from app.main import create_app
from app.sources_v2.history import EventStore

SIGNING = b"actions-signing-secret"
NOW = time.time()


def msg(mid, ago_s, title, priority=4, tags=None, message="details"):
    return {"id": mid, "time": int(NOW - ago_s), "event": "message", "topic": "homelab",
            "title": title, "message": message, "priority": priority, "tags": tags or []}


def rec(*a, **kw):
    return alert_record(msg(*a, **kw))


# ---- the candidate filter --------------------------------------------------------

@pytest.mark.parametrize("alert,want", [
    (rec("a", 10, "502s from files.markcheli.com - 7 in 5 min", 5, ["rotating_light"]), True),
    (rec("a", 10, "cron job failed: backup", 4, ["warning", "cron"]), True),
    (rec("a", 10, "ARK Server Down [Uptime-Kuma]", 5, ["red_circle"]), True),
    # priority below 4
    (rec("a", 10, "Home Assistant: 1 update(s) installed", 2), False),
    (rec("a", 10, "Something odd", 3), False),
    # deploy noise (what alerts_recent include_noise=false drops)
    (rec("a", 10, "[deploy noise] 502s from tasks", 4, ["deploy-noise"]), False),
    # the weekly Saturday route tests
    (rec("a", 10, "OpenSearch alert test", 4, ["rotating_light"]), False),
    (rec("a", 10, "homelab [Uptime-Kuma]", 4, message="Uptime Kuma alert test"), False),
    # recoveries never wake Claude by themselves
    (rec("a", 10, "ARK Server Up [Uptime-Kuma]", 4), False),
    (rec("a", 10, "cron job recovered: backup", 4), False),
    # the dispatcher's own notices
    (rec("a", 10, "Alert dispatch held: cap reached", 4, ["alert-dispatch"]), False),
    (rec("a", 10, "Alert dispatch failing: HTTP 401", 5), False),
    # the end-to-end test marker always counts
    (rec("a", 10, "[dispatch-test] Alert dispatcher dry run", 4), True),
    (rec("a", 10, "[dispatch-test] low priority", 2, ["deploy-noise"]), True),
    (rec("a", 10, "[dispatch-test-fix] Alert responder fix path", 4), True),
])
def test_candidate_filter(alert, want):
    assert is_candidate(alert) is want


def test_offers_group_by_incident_and_carry_the_fields():
    alerts = [
        rec("d1", 300, "ARK Server Down [Uptime-Kuma]", 5, ["red_circle"], "No heartbeat"),
        rec("d2", 200, "Errors in fluent-bit - 9 in 5 min", 4, ["rotating_light"],
            "namespace=logging app=fluent-bit"),
        rec("u1", 100, "ARK Server Up [Uptime-Kuma]", 4, ["green_circle"], "OK"),
        rec("n1", 50, "Home Assistant: 1 update(s) installed", 2),
        rec("x1", 40, "[deploy noise] 502s", 4, ["deploy-noise"]),
    ]
    out = offers(group(alerts, NOW), NOW - 3600)
    by_id = {o["id"]: o for o in out}
    assert set(by_id) == {"d1", "d2"}
    ark = by_id["d1"]
    assert ark["recovered"] is True and ark["recovered_epoch"] == int(NOW - 100)
    assert ark["alert_ids"] == ["u1", "d1"] and ark["max_priority"] == 5
    assert ark["count"] == 2 and ark["source"] == "uptime-kuma"
    fb = by_id["d2"]
    assert fb["namespace"] == "logging" and fb["app"] == "fluent-bit"
    assert fb["last_candidate_epoch"] == int(NOW - 200)
    # Outside the window: nothing.
    assert offers(group(alerts, NOW), NOW - 10) == []


def test_repeats_join_one_incident():
    alerts = [rec("t1", 40, "[dispatch-test] Alert dispatcher dry run"),
              rec("t2", 20, "[dispatch-test] Alert dispatcher dry run")]
    out = offers(group(alerts, NOW), NOW - 3600)
    assert len(out) == 1 and out[0]["id"] == "t1" and out[0]["count"] == 2
    assert out[0]["title"] == "[dispatch-test] Alert dispatcher dry run"


# ---- intake and offers through a fake action service -------------------------------

class FakeActions:
    def __init__(self, status: dict | None = None) -> None:
        self.calls: list[tuple[str, str, str, dict | None]] = []
        self.status = status or {"enabled": True, "dry_run": True, "handled": {}}

    def handler(self, request: httpx.Request) -> httpx.Response:
        user, _ = signing.verify(SIGNING, request.method, request.url.path, request.headers,
                                 request.content)
        body = json.loads(request.content) if request.content else None
        self.calls.append((request.method, request.url.path, user, body))
        if request.url.path == "/v1/alert-dispatch/offer":
            return httpx.Response(200, json={"enabled": True, "dry_run": True,
                                             "accepted": len(body["incidents"])})
        if request.url.path == "/v1/alert-dispatch/status":
            return httpx.Response(200, json=self.status)
        if request.url.path == "/v1/triage":
            return httpx.Response(200, json={"records": []})
        return httpx.Response(404, json={"detail": "not found"})


def no_ntfy(request):
    return httpx.Response(200, text="")


@pytest.fixture
def setup(tmp_path):
    dash = make_dashboard(ntfy=no_ntfy)
    store = EventStore(str(tmp_path / "history.db"))
    data = DataBoard(dash, store=store)
    fake = FakeActions()
    client = ActionsClient("http://actions", SIGNING,
                           httpx.Client(transport=httpx.MockTransport(fake.handler)))
    return dash, store, data, fake, client


def test_streamed_push_is_stored_and_offered(setup):
    dash, store, data, fake, client = setup
    d = AlertDispatch(data, lambda: client)
    assert d.offer_once() is None and not fake.calls  # nothing to offer, nothing sent
    d.ingest(msg("s1", 5, "[dispatch-test] Alert dispatcher dry run"))
    d.ingest({"event": "keepalive", "id": "k"})
    assert store.count("alert", 0) == 1
    assert d._cursor == "s1"
    out = d.offer_once()
    assert out["accepted"] == 1
    method, path, user, body = fake.calls[-1]
    assert (method, path, user) == ("POST", "/v1/alert-dispatch/offer", "alert-dispatcher")
    assert body["incidents"][0]["id"] == "s1"
    assert d.last_offer["count"] == 1 and d.last_offer["error"] is None


def test_stream_reads_ntfy_json_lines_and_resumes(setup):
    dash, store, data, fake, client = setup
    seen = []

    def ntfy(request: httpx.Request):
        seen.append(dict(request.url.params))
        lines = [{"event": "open", "id": "o"},
                 msg("m1", 3, "Errors in tallied - 40 in 5 min", 4, ["rotating_light"]),
                 {"event": "keepalive", "id": "k"},
                 msg("m2", 2, "cron job failed: backup", 5, ["cron"])]
        return httpx.Response(200, text="\n".join(json.dumps(x) for x in lines) + "\n")

    d = AlertDispatch(data, lambda: client,
                      stream_client=httpx.Client(transport=httpx.MockTransport(ntfy)))
    d.stream_once()
    assert seen[0]["since"] == "15m" and "poll" not in seen[0]
    assert store.count("alert", 0) == 2 and d._cursor == "m2"
    d.stream_once()
    assert seen[1]["since"] == "m2"


def test_stream_error_status_raises(setup):
    dash, store, data, fake, client = setup
    d = AlertDispatch(data, lambda: client, stream_client=httpx.Client(
        transport=httpx.MockTransport(lambda r: httpx.Response(403))))
    with pytest.raises(RuntimeError):
        d.stream_once()


def test_offer_survives_an_unreachable_action_service(setup):
    dash, store, data, fake, client = setup

    def down(request):
        raise httpx.ConnectError("refused")

    broken = ActionsClient("http://actions", SIGNING,
                           httpx.Client(transport=httpx.MockTransport(down)))
    d = AlertDispatch(data, lambda: broken)
    d.ingest(msg("s1", 5, "cron job failed: backup", 5))
    assert d.offer_once() is None
    assert "unavailable" in d.last_offer["error"]
    assert d.status()["available"] is False


# ---- the page: status endpoint, marks, MCP tool -----------------------------------------

def test_status_endpoint_and_alerts_tab_marks(setup):
    dash, store, data, fake, client = setup
    store.add("alert", [("s1", NOW - 60, None,
                         rec("s1", 60, "[dispatch-test] Alert dispatcher dry run"))])
    fake.status = {"enabled": True, "dry_run": True, "mode": "dry",
                   "handled": {"s1": {"state": "would_send", "mode": "dry", "at": "x"}},
                   "recent_decisions": [{"decision": "would fire", "incident_id": "s1"}]}
    app = create_app(dash, data=data, mcp=False)
    app.state.actions_client = client
    web = TestClient(app)
    st = web.get("/api/alerts/dispatch").json()
    assert st["available"] is True and st["dry_run"] is True
    assert st["intake"]["running"] is False  # threads start only in the real app
    assert ("GET", "/v1/alert-dispatch/status", "control-page", None) in fake.calls
    out = web.get("/api/alerts/incidents?days=1").json()
    inc = next(i for i in out["incidents"] if i["id"] == "s1")
    assert inc["dispatch"]["state"] == "would_send"


def test_mcp_tool_lists_and_reads(setup):
    import anyio

    from app.mcp_server import build_server

    dash, store, data, fake, client = setup
    fake.status = {"enabled": True, "dry_run": True, "handled": {},
                   "recent_decisions": [{"decision": "pending"}] * 80}
    d = AlertDispatch(data, lambda: client)
    from zoneinfo import ZoneInfo
    server = build_server(dash, data, client, None, ZoneInfo("America/New_York"), dispatch=d)

    async def run():
        tools = await server.list_tools()
        assert "alerts_dispatch_status" in [t.name for t in tools]
        return await server.call_tool("alerts_dispatch_status", {"decisions": 5})

    result = anyio.run(run)
    text = json.dumps(result, default=str)
    assert "dry_run" in text
