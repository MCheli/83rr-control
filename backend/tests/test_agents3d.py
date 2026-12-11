"""The 3D map's agents layer (app/agents3d.py): public, minimal, filtered.

All data here is synthetic (the shape of session-dispatch's status API, made-up values).
"""

from datetime import UTC, datetime, timedelta

import httpx
import pytest
from conftest import make_dashboard
from fastapi.testclient import TestClient

from app.agents3d import (
    CAP,
    Agents3D,
    agents_from_state,
    app_for,
    model_family,
    phase,
    place_of,
    repo_name,
    tokens_total,
)
from app.main import create_app
from app.sessions_api import SessionsClient

NOW = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)
GH = "ghp_" + "Q" * 36


def iso(minutes_ago: float) -> str:
    return (NOW - timedelta(minutes=minutes_ago)).isoformat()


def state(rows):
    return {
        "at": NOW.isoformat(),
        "cache": {"bus_sessions": {"ok": True, "result": {"session_bus": rows}}},
        "calls": [{"tool": "bus_sessions", "error": "secret log line"}],
    }


ROWS = [
    {
        "name": "drones-a",
        "state": "working",
        "workdir": "/Users/demo/repos/83rr-control/.claude/worktrees/drones",
        "at": iso(30),
        "model": "claude-opus-5-5",
        "permission_mode": "dontAsk",
        "task_id": "20261211-0828-6237",
        "prompt": "do the thing",
        "report": "done",
        "branch": "session-bus/x",
        "parent": "claude.ai",
        "last_at": iso(0.2),
        "tool_calls": 42,
        "recent_tools": ["Bash", "Edit", "Read"],
        "tokens": {"input": 1000, "output": 500, "cache_read": 2000},
        "denied": 1,
        "errors": 0,
        "place": "mac-mini",
    },
    {
        "name": "cook",
        "state": "blocked",
        "workdir": "/Users/demo/repos/cookbook",
        "at": iso(90),
        "model": "sonnet",
    },
    {
        "name": "infra",
        "state": "done",
        "workdir": "/Users/demo/repos/83rr-poweredge",
        "at": iso(10),
        "model": "haiku",
    },
    {"name": "old", "state": "done", "workdir": "/Users/demo/repos/tasks", "at": iso(60)},
    {
        "name": "old-but-active",
        "state": "stopped",
        "workdir": "/Users/demo/repos/tasks",
        "at": iso(60),
        "last_at": iso(5),
    },
    {
        "name": "gone-long-ago",
        "state": "gone",
        "workdir": "/Users/demo/repos/tasks",
        "at": iso(400),
    },
    {"name": "perm-check-123", "state": "working", "workdir": "/Users/demo/repos/x", "at": iso(1)},
    {
        "name": "local-one",
        "state": "running",
        "workdir": "/Users/demo/repos/minecraft",
        "at": iso(2),
        "model": "ollama/qwen3:32b",
        "tokens": 12345,
    },
]


def test_shape_and_privacy():
    out = agents_from_state(state(ROWS), {"minecraft"}, NOW.timestamp())
    names = [a["name"] for a in out]
    assert names == ["drones-a", "local-one", "cook", "old-but-active", "infra"]
    a = next(x for x in out if x["name"] == "drones-a")
    assert a == {
        "name": "drones-a",
        "phase": "running",
        "place": "mac-mini",
        "repo": "83rr-control",
        "app": "control-page",
        "model": "opus",
        "started_at": iso(30),
        "last_at": iso(0.2),
        "tool_calls": 42,
        "denied": 1,
        "errors": 0,
        "recent_tools": ["Bash", "Edit", "Read"],
        "tokens": 3500,
    }
    allowed = {
        "name",
        "phase",
        "place",
        "repo",
        "app",
        "model",
        "started_at",
        "last_at",
        "tool_calls",
        "recent_tools",
        "tokens",
        "denied",
        "errors",
    }
    for x in out:
        assert set(x) <= allowed
        assert not any(
            "/" in str(v) for v in x.values() if isinstance(v, str) and v != x.get("started_at")
        )
    local = out[1]
    assert local["place"] == "local" and local["model"] == "local" and local["app"] == "minecraft"
    assert local["tokens"] == 12345
    infra = next(x for x in out if x["name"] == "infra")
    assert infra["app"] is None and infra["phase"] == "finished" and "tokens" not in infra
    assert next(x for x in out if x["name"] == "cook")["phase"] == "waiting"


def test_only_name_state_workdir_model_at_is_enough():
    out = agents_from_state(
        state(
            [
                {
                    "name": "bare",
                    "state": "working",
                    "workdir": "/r/repos/tasks",
                    "model": "opus",
                    "at": iso(1),
                }
            ]
        ),
        set(),
        NOW.timestamp(),
    )
    assert out == [
        {
            "name": "bare",
            "phase": "running",
            "place": "mac-mini",
            "repo": "tasks",
            "app": "tasks",
            "model": "opus",
            "started_at": iso(1),
        }
    ]


def test_cap_live_first():
    rows = [{"name": f"done-{i}", "state": "done", "at": iso(1)} for i in range(30)]
    rows += [{"name": f"live-{i}", "state": "working", "at": iso(300)} for i in range(30)]
    out = agents_from_state(state(rows), set(), NOW.timestamp())
    assert len(out) == CAP
    assert all(a["phase"] == "running" for a in out[:30])


def test_bad_input_is_empty():
    for s in (
        None,
        {},
        {"cache": {}},
        {"cache": {"bus_sessions": {"result": None}}},
        {"cache": {"bus_sessions": {"result": {"session_bus": "x"}}}},
    ):
        assert agents_from_state(s, set(), NOW.timestamp()) == []


def test_helpers():
    assert phase("working") == "running" and phase("gone") == "ended" and phase("") == "unknown"
    assert repo_name("/Users/x/repos/PersonalWebsite") == "PersonalWebsite"
    assert repo_name("/Users/x/repos/cookbook/.claude/worktrees/abc") == "cookbook"
    assert repo_name("/srv/app/") == "app" and repo_name(None) is None
    assert app_for("PersonalWebsite", set()) == "personal-website"
    assert app_for("Tallied", set()) == "tallied"
    assert app_for("83rr-control-shots", set()) == "control-page"
    assert app_for("homelab-k8s-ui", set()) is None
    assert app_for("ambient-display", {"ambient-display"}) is None
    assert app_for("grafana", {"grafana"}) == "grafana"
    assert app_for("unknown-thing", {"grafana"}) is None
    assert model_family("claude-sonnet-5-5") == "sonnet" and model_family("llama3") == "local"
    assert model_family(None) == "other"
    assert place_of({"place": "k3s"}) == "k3s" and place_of({"place": "mars"}) == "mac-mini"
    # session-dispatch's own fields: where=k3s for a server Job, backend=local for a local model.
    assert place_of({"where": "k3s", "backend": "local"}) == "k3s"
    assert place_of({"where": "mac-mini", "backend": "local"}) == "local"
    k3s = agents_from_state(
        state(
            [{"name": "j", "state": "working", "where": "k3s", "backend": "local", "at": iso(1)}]
        ),
        set(),
        NOW.timestamp(),
    )[0]
    assert k3s["place"] == "k3s" and k3s["model"] == "local"
    assert "backend" not in k3s and "where" not in k3s
    assert tokens_total({"input": 1, "output": 2, "x": "no"}) == 3 and tokens_total(True) is None


class Fake:
    def __init__(self, rows):
        self.rows = rows
        self.calls = []
        self.down = False

    def handler(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("refused")
        self.calls.append((request.url.path, dict(request.url.params)))
        return httpx.Response(200, json=state(self.rows))


@pytest.fixture
def setup():
    fake = Fake(
        [*ROWS, {"name": "leaky", "state": "working", "workdir": f"/r/repos/{GH}", "at": iso(1)}]
    )
    app = create_app(make_dashboard(), mcp=False)
    app.state.sessions_client = SessionsClient(
        "http://dispatch.test", httpx.Client(transport=httpx.MockTransport(fake.handler))
    )
    app.state.agents3d.clock = lambda: NOW.timestamp()
    app.state.agents3d.cache.clock = lambda: NOW.timestamp()
    return TestClient(app, base_url="https://server.test"), fake


def test_endpoint_is_public_cached_and_masked(setup):
    client, fake = setup
    r = client.get("/api/agents3d")
    assert r.status_code == 200
    d = r.json()
    assert d["available"] is True
    assert {a["name"] for a in d["agents"]} >= {"drones-a", "cook", "leaky"}
    for word in (
        "do the thing",
        "20261211-0828-6237",
        "session-bus/x",
        "/Users/",
        "dontAsk",
        "secret log line",
        GH,
    ):
        assert word not in r.text
    assert "[masked]" in r.text
    # Not view=1: the drones don't make session-dispatch poll the Mac mini faster.
    assert fake.calls == [("/api/state", {})]
    client.get("/api/agents3d")
    assert len(fake.calls) == 1, "cached"


def test_dispatch_down_is_empty_200():
    fake = Fake([])
    fake.down = True
    app = create_app(make_dashboard(), mcp=False)
    app.state.sessions_client = SessionsClient(
        "http://dispatch.test", httpx.Client(transport=httpx.MockTransport(fake.handler))
    )
    r = TestClient(app).get("/api/agents3d")
    assert r.status_code == 200 and r.json() == {"available": False, "agents": []}


def test_ttl():
    t = [1000.0]
    fake = Fake(ROWS)
    client = SessionsClient("http://d", httpx.Client(transport=httpx.MockTransport(fake.handler)))
    a = Agents3D(lambda: client, clock=lambda: t[0])
    a.agents3d()
    a.agents3d()
    t[0] += 6
    a.agents3d()
    assert len(fake.calls) == 2
