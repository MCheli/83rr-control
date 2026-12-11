"""The 3D map's agents layer (app/agents3d.py): public, minimal, filtered.

All data here is synthetic (the shape of session-dispatch's status API, made-up values).
"""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest
from conftest import make_dashboard
from fastapi.testclient import TestClient

from app.agents3d import (
    ABOUT_MAX,
    CAP,
    LANDED_CAP,
    Activity,
    Agents3D,
    about_from_detail,
    about_line,
    agents_from_state,
    app_for,
    local_midnight,
    model_family,
    phase,
    place_of,
    repo_name,
    tokens_total,
    transcript_numbers,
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
        "name": "gone-yesterday",
        "state": "gone",
        "workdir": "/Users/demo/repos/tasks",
        "at": iso(800),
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
    # Live first, then what finished today (NOW is 07:00 in New York), newest first.
    assert names == ["drones-a", "local-one", "cook", "old-but-active", "infra", "old"]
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
    # A blocked session needs attention (shown however old); resolved once its follow-up is done.
    assert next(x for x in out if x["name"] == "cook")["phase"] == "blocked"
    assert phase("blocked", {"item": 3, "status": "done"}) == "resolved"
    assert phase("blocked", {"item": 3, "status": "open"}) == "blocked"
    assert phase("paused") == "waiting"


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


def test_finished_today_stays_until_local_midnight():
    ny = ZoneInfo("America/New_York")
    # 23:50 in New York (04:50 UTC the next day): everything since 00:00 New York time is today.
    now = datetime(2026, 12, 12, 4, 50, tzinfo=UTC).timestamp()
    rows = [
        {"name": "early", "state": "done", "at": "2026-12-11T05:01:00+00:00"},
        {"name": "late", "state": "stopped", "at": "2026-12-12T04:40:00+00:00"},
        {"name": "yesterday", "state": "done", "at": "2026-12-11T04:59:00+00:00"},
        {"name": "no-time", "state": "done"},
        {"name": "live-old", "state": "working", "at": "2026-12-01T00:00:00+00:00"},
    ]
    names = [a["name"] for a in agents_from_state(state(rows), set(), now, tz=ny)]
    assert names == ["live-old", "late", "early"]
    # Ten minutes later it is tomorrow: the pad is empty, the live one stays.
    names = [a["name"] for a in agents_from_state(state(rows), set(), now + 600, tz=ny)]
    assert names == ["live-old"]
    # Midnight is the zone's, across a DST change too (2026-11-01 01:30 EST is after 00:00 EDT).
    nov1 = datetime(2026, 11, 1, 6, 30, tzinfo=UTC).timestamp()
    assert local_midnight(nov1, ny) == datetime(2026, 11, 1, 4, 0, tzinfo=UTC).timestamp()


def test_cap_landed_after_live():
    rows = [{"name": f"done-{i}", "state": "done", "at": iso(i + 1)} for i in range(40)]
    rows += [{"name": f"live-{i}", "state": "working", "at": iso(300)} for i in range(10)]
    out = agents_from_state(state(rows), set(), NOW.timestamp())
    assert [a["phase"] for a in out[:10]] == ["running"] * 10
    landed = [a["name"] for a in out[10:]]
    assert landed == [f"done-{i}" for i in range(LANDED_CAP)], "the newest finished, at most 24"
    # Many live ones leave less room: never over CAP in all.
    rows += [{"name": f"more-{i}", "state": "waiting", "at": iso(2)} for i in range(30)]
    out = agents_from_state(state(rows), set(), NOW.timestamp())
    assert len(out) == CAP and sum(a["phase"] == "finished" for a in out) == CAP - 40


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


BRIEF = """# session-bus task 20261211-0828-6237

- Your session name: x
- Working directory: /Users/someone/repos/83rr-control

## Task

Task: fix the drones   in ~/repos/83rr-control/frontend
so they hover. The PRIVATE second sentence must not show.

Repo: ~/repos/83rr-control. More PRIVATE details.

## How to report

Write the PRIVATE report to /Users/someone/.session-bus-remote/tasks/x.result.md
"""


def detail(tool_counts, last_at=None, tokens=None):
    """session-dispatch's GET /api/session/{name}, with private text the answer must drop."""
    return {
        "status": {"name": "x", "state": "working"},
        "detail": {
            "brief": {"text": BRIEF},
            "transcript": {
                "first_at": iso(30),
                "last_at": last_at or iso(0.5),
                "tool_counts": tool_counts,
                "tokens": tokens or {"input": 1200, "output": 300, "cache_read": 999999},
                "denied": 1,
                "errors": 2,
                "model": "claude-opus-5-5",
                "events": [{"kind": "tool", "tool": "Bash", "input": "cat SECRET_FILE"}],
            },
            "git": [{"branch": "session-bus/private-branch"}],
        },
        "logs": {"lines": [{"text": "PRIVATE LOG LINE"}]},
    }


class Fake:
    def __init__(self, rows):
        self.rows = rows
        self.calls = []
        self.down = False
        self.details = {}
        self.detail_fails = set()

    def handler(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("refused")
        path = request.url.path
        self.calls.append((path, dict(request.url.params)))
        if path.startswith("/api/session/"):
            name = path.rsplit("/", 1)[-1]
            if name in self.detail_fails:
                return httpx.Response(502, json={"detail": "ssh failed"})
            return httpx.Response(200, json=self.details.get(name, detail({"Bash": 1})))
        return httpx.Response(200, json=state(self.rows))

    def state_calls(self):
        return [c for c in self.calls if c[0] == "/api/state"]

    def detail_calls(self):
        return [c[0].rsplit("/", 1)[-1] for c in self.calls if c[0].startswith("/api/session/")]


def sync_activity(app_state_client, clock):
    """An Activity that runs each fetch at once (no threads), for deterministic tests."""
    return Activity(app_state_client, clock=clock, submit=lambda fn: fn())


@pytest.fixture
def setup():
    fake = Fake(
        [*ROWS, {"name": "leaky", "state": "working", "workdir": f"/r/repos/{GH}", "at": iso(1)}]
    )
    fake.details["drones-a"] = detail({"Bash": 5, "Edit": 3})
    app = create_app(make_dashboard(), mcp=False)
    app.state.sessions_client = SessionsClient(
        "http://dispatch.test", httpx.Client(transport=httpx.MockTransport(fake.handler))
    )
    clock = lambda: NOW.timestamp()  # noqa: E731
    app.state.agents3d.clock = clock
    app.state.agents3d.cache.clock = clock
    app.state.agents3d.activity = sync_activity(lambda: app.state.sessions_client, clock)
    return TestClient(app, base_url="https://server.test"), fake


def test_endpoint_is_public_cached_and_masked(setup):
    client, fake = setup
    r = client.get("/api/agents3d")
    assert r.status_code == 200
    d = r.json()
    assert d["available"] is True
    assert {a["name"] for a in d["agents"]} >= {"drones-a", "cook", "leaky"}
    for word in (
        "20261211-0828-6237",
        "session-bus/x",
        "session-bus/private-branch",
        "/Users/",
        "dontAsk",
        "secret log line",
        "PRIVATE",
        "SECRET_FILE",
        GH,
    ):
        assert word not in r.text
    assert "[masked]" in r.text
    # Not view=1: the drones don't make session-dispatch poll the Mac mini faster.
    assert fake.state_calls() == [("/api/state", {})]
    client.get("/api/agents3d")
    assert len(fake.state_calls()) == 1, "cached"


def test_the_row_s_own_numbers_win_over_the_transcript(setup):
    client, fake = setup
    a = next(x for x in client.get("/api/agents3d").json()["agents"] if x["name"] == "drones-a")
    # The row carries tool_calls 42 and tokens 3500 itself; denied/errors too.
    assert (
        a["tool_calls"] == 42
        and a["tokens"] == 3500
        and a["recent_tools"] == ["Bash", "Edit", "Read"]
    )


def test_transcript_numbers():
    n = transcript_numbers(detail({"Bash": 5, "Edit": 3, "odd": "x"}, last_at=iso(2)))
    assert n == {"last_at": iso(2), "tool_calls": 8, "tokens": 1500, "denied": 1, "errors": 2}
    assert transcript_numbers({"detail": {"transcript": None}}) is None
    assert transcript_numbers(None) is None and transcript_numbers({"detail": "x"}) is None
    assert transcript_numbers({"detail": {"transcript": {"last_at": "not a time"}}}) == {}


class Clock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


def activity_with(fake, clock, submit=None, **kw):
    client = SessionsClient("http://d", httpx.Client(transport=httpx.MockTransport(fake.handler)))
    return Activity(lambda: client, clock=clock, submit=submit or (lambda fn: fn()), **kw)


def test_activity_rate_limit_per_session_and_recent_tools():
    fake = Fake([])
    clock = Clock()
    act = activity_with(fake, clock)
    fake.details["a"] = detail({"Bash": 10})
    act.schedule(["a"], {"a"})
    assert fake.detail_calls() == ["a"]
    assert act.snapshot()["a"]["tool_calls"] == 10 and "recent_tools" not in act.snapshot()["a"]
    clock.t += 10
    act.schedule(["a"], {"a"})
    assert fake.detail_calls() == ["a"], "not again within 30 s"
    clock.t += 20
    fake.details["a"] = detail({"Bash": 25})
    act.schedule(["a"], {"a"})
    assert fake.detail_calls() == ["a", "a"]
    # 15 more tool calls over 30 s = 30 a minute.
    assert act.snapshot()["a"]["recent_tools"] == 30


def test_activity_concurrency_cap_and_names():
    fake = Fake([])
    clock = Clock()
    held = []
    act = activity_with(fake, clock, submit=held.append)
    act.schedule(["a", "BAD_NAME", "b", "c", "d"], {"a", "b", "c", "d", "BAD_NAME"})
    assert len(held) == 2, "at most 2 in flight"
    act.schedule(["a", "b", "c", "d"], {"a", "b", "c", "d"})
    assert len(held) == 2, "still 2 in flight: nothing more starts"
    held.pop(0)()
    act.schedule(["a", "b", "c", "d"], {"a", "b", "c", "d"})
    assert len(held) == 2, "one finished, one more started"
    for fn in held:
        fn()
    # a ran first; then b (in flight all along) and c (started once a finished).
    assert fake.detail_calls() == ["a", "b", "c"]
    assert "BAD_NAME" not in str(fake.calls)


def test_activity_backoff_after_an_error_and_never_raises():
    fake = Fake([])
    fake.detail_fails.add("a")
    clock = Clock()
    act = activity_with(fake, clock)
    act.schedule(["a"], {"a"})
    assert act.snapshot() == {}
    clock.t += 60
    act.schedule(["a"], {"a"})
    assert fake.detail_calls() == ["a"], "backs off 120 s after an error"
    clock.t += 61
    fake.detail_fails.clear()
    act.schedule(["a"], {"a"})
    assert fake.detail_calls() == ["a", "a"] and act.snapshot()["a"]["tool_calls"] == 1
    # The Mac mini unreachable: an error like any other, the request carries on.
    fake.down = True
    clock.t += 31
    act.schedule(["a"], {"a"})
    assert act.snapshot()["a"]["tool_calls"] == 1, "keeps its last numbers"


def test_activity_keeps_numbers_after_finish_and_drops_gone_sessions():
    fake = Fake([])
    clock = Clock()
    act = activity_with(fake, clock)
    act.schedule(["a", "b"], {"a", "b"})
    assert set(act.snapshot()) == {"a", "b"}
    clock.t += 60
    # a finished (no longer active, still listed); b is gone from the list.
    act.schedule([], {"a"})
    assert set(act.snapshot()) == {"a"}
    assert fake.detail_calls() == ["a", "b"], "a finished session isn't fetched again"


def test_a_request_never_waits_for_the_worker():
    import threading

    gate = threading.Event()
    fake = Fake([{"name": "slow", "state": "working", "workdir": "/r/repos/tasks", "at": iso(1)}])
    orig = fake.handler

    def slow(request):
        if request.url.path.startswith("/api/session/"):
            gate.wait(5)
        return orig(request)

    client = SessionsClient("http://d", httpx.Client(transport=httpx.MockTransport(slow)))
    a = Agents3D(lambda: client, clock=lambda: NOW.timestamp())
    a.cache.clock = lambda: NOW.timestamp()
    t0 = __import__("time").monotonic()
    out = a.agents3d()
    assert __import__("time").monotonic() - t0 < 1, "served at once"
    assert out["agents"][0]["name"] == "slow" and "tool_calls" not in out["agents"][0]
    gate.set()
    a.activity._pool.shutdown(wait=True)
    assert a.agents3d()["agents"][0]["tool_calls"] == 1, "the next request has the numbers"


def test_enrichment_in_the_answer():
    fake = Fake([{"name": "busy", "state": "working", "workdir": "/r/repos/tasks", "at": iso(5)}])
    fake.details["busy"] = detail({"Bash": 7}, last_at=iso(0.2))
    client = SessionsClient("http://d", httpx.Client(transport=httpx.MockTransport(fake.handler)))
    clock = lambda: NOW.timestamp()  # noqa: E731
    a = Agents3D(lambda: client, clock=clock, activity=sync_activity(lambda: client, clock))
    row = a.agents3d()["agents"][0]
    assert row == {
        "name": "busy",
        "phase": "running",
        "place": "mac-mini",
        "repo": "tasks",
        "app": "tasks",
        "model": "other",
        "started_at": iso(5),
        "last_at": iso(0.2),
        "tool_calls": 7,
        "tokens": 1500,
        "denied": 1,
        "errors": 2,
        "about": "Fix the drones in so they hover.",
    }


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
    a = Agents3D(
        lambda: client,
        clock=lambda: t[0],
        activity=Activity(lambda: client, submit=lambda fn: None),
    )
    a.agents3d()
    a.agents3d()
    t[0] += 6
    a.agents3d()
    assert len(fake.state_calls()) == 2


# ---- about ------------------------------------------------------------------------------------


def test_about_from_the_brief_first_sentence_no_paths():
    assert about_from_detail(detail({"Bash": 1})) == "Fix the drones in so they hover."
    assert about_line("Task:   Make   the\n  tour visit sessions. Then more.") == (
        "Make the tour visit sessions."
    )
    assert about_line("Goal: look at /Users/me/x.txt and ~/notes/y.md now") == "Look at and now"
    # URLs are not paths; and/or is not a path.
    assert about_line("check https://server.ops.example.com/x and/or retry.") == (
        "Check https://server.ops.example.com/x and/or retry."
    )


def test_about_truncates_on_a_word_boundary():
    out = about_line("Task: " + " ".join(["word"] * 80))
    assert len(out) <= ABOUT_MAX and out.endswith("…") and not out.endswith(" …")
    assert out[:-1].split(" ")[-1] == "word", "cut between words"


def test_about_is_masked():
    out = about_line(f"Use token {GH} to push.")
    assert GH not in out and "[masked]" in out


def test_about_prefers_a_title_and_missing_detail_gives_none():
    d = {"detail": {"title": "Ship the tour", "brief": {"text": "x"}}}
    assert about_from_detail(d) == "Ship the tour"
    for d in (
        None,
        {},
        {"detail": None},
        {"detail": {"brief": None}},
        {"detail": {"brief": {"error": "x"}}},
    ):
        assert about_from_detail(d) is None
    assert about_line("## Task\n\n") is None and about_line("   ") is None


def test_about_in_the_answer_and_blocked_sessions_read_once():
    fake = Fake(
        [
            {"name": "busy", "state": "working", "workdir": "/r/repos/tasks", "at": iso(5)},
            {"name": "stuck", "state": "blocked", "workdir": "/r/repos/tasks", "at": iso(50)},
        ]
    )
    client = SessionsClient("http://d", httpx.Client(transport=httpx.MockTransport(fake.handler)))
    clock = Clock(NOW.timestamp())
    a = Agents3D(lambda: client, clock=clock, activity=sync_activity(lambda: client, clock))
    a.cache.clock = clock
    rows = {r["name"]: r for r in a.agents3d()["agents"]}
    assert rows["busy"]["about"] == "Fix the drones in so they hover."
    assert rows["stuck"]["about"] == "Fix the drones in so they hover."
    for _ in range(3):
        clock.t += 31
        a.agents3d()
    calls = fake.detail_calls()
    assert calls.count("stuck") == 1, "a blocked session is read once"
    assert calls.count("busy") >= 3
