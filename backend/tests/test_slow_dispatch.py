"""#559: a slow session-dispatch must not tie up the worker threads.

The lab replay: session-dispatch answers /api/state in 5 s, and 30 requests arrive at once
(the 3D agents layer, the status pill, the connector's control_issues). They go through the
real ASGI app (httpx.ASGITransport), so the sync routes run in anyio's default 40-thread pool
exactly as in the pod. With a warm cache every one must answer in under 1 s, at most one
/api/state call may be in flight per source, and what they return must say it is stale.
"""

import asyncio
import threading
import time

import anyio
import httpx
from conftest import make_dashboard
from test_agents3d import NOW, ROWS, state
from test_issues import dispatch_state_handler

from app.agents3d import Activity
from app.main import create_app
from app.sessions_api import SessionsClient

SLOW_S = 5.0


class SlowDispatch:
    """session-dispatch's /api/state: fast until `slow`, then each call takes up to 5 s."""

    def __init__(self) -> None:
        self.slow = False
        self.down = False
        self.release = threading.Event()
        self.lock = threading.Lock()
        self.in_flight = 0
        self.max_in_flight = 0
        self.calls = 0

    def handler(self, request: httpx.Request) -> httpx.Response:
        with self.lock:
            self.calls += 1
            self.in_flight += 1
            self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            if self.slow:
                self.release.wait(SLOW_S)
            if self.down:
                raise httpx.ConnectError("refused")
            # The issue board's fixture (permission check failing) plus the drones' rows.
            body = dispatch_state_handler(request).json()
            body.setdefault("cache", {})["bus_sessions"] = state(ROWS)["cache"]["bus_sessions"]
            return httpx.Response(200, json=body)
        finally:
            with self.lock:
                self.in_flight -= 1


def _app(fake: SlowDispatch, clock):
    app = create_app(make_dashboard(), mcp=False)
    app.state.sessions_client = SessionsClient(
        "http://dispatch.test", httpx.Client(transport=httpx.MockTransport(fake.handler))
    )
    a = app.state.agents3d
    a.clock = clock
    a.cache.clock = clock
    a.activity = Activity(lambda: app.state.sessions_client, clock=clock, submit=lambda fn: None)
    app.state.issues.clock = clock
    if hasattr(app.state.issues, "cache"):
        app.state.issues.cache.clock = clock
    return app


async def _burst(app, n: int = 30) -> list[tuple[str, float, object]]:
    """n requests at once: a third each of /api/agents3d, /api/issues and control_issues."""
    issues = app.state.issues
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="https://server.test") as c:

        async def one(i: int):
            t0 = time.monotonic()
            if i % 3 == 0:
                out = (await c.get("/api/agents3d")).json()
                kind = "agents3d"
            elif i % 3 == 1:
                out = (await c.get("/api/issues")).json()
                kind = "issues"
            else:  # as the connector's control_issues calls it (mcp_server.py)
                out = await anyio.to_thread.run_sync(issues.everything, False)
                kind = "control_issues"
            return kind, time.monotonic() - t0, out

        return await asyncio.gather(*(one(i) for i in range(n)))


def _warm_then_slow(fake: SlowDispatch, t: list[float]):
    app = _app(fake, lambda: t[0])
    app.state.agents3d.agents3d()
    app.state.issues.session_state()
    fake.calls = fake.max_in_flight = 0
    t[0] += 60  # both caches expired: the next request refreshes
    fake.slow = True
    return app


def test_warm_cache_answers_at_once_with_one_upstream_call_marked_stale():
    fake = SlowDispatch()
    t = [NOW.timestamp()]
    app = _warm_then_slow(fake, t)
    try:
        t0 = time.monotonic()
        results = asyncio.run(_burst(app))
        wall = time.monotonic() - t0
    finally:
        fake.release.set()
    slowest = max(d for _, d, _ in results)
    assert slowest < 1.0, f"slowest request took {slowest:.2f} s (wall {wall:.2f} s)"
    # One refresh per source (agents3d's cache and the issue board's), never one per request.
    assert fake.max_in_flight <= 2 and fake.calls <= 2, (fake.max_in_flight, fake.calls)
    for kind, _, out in results:
        if kind == "agents3d":
            # The last good drones, said to be stale (never as fresh).
            assert out["available"] is True and out["stale"] is True and out["agents"]
        elif kind == "control_issues":
            src = out["sessions_source"]
            assert src["available"] is True and src["stale"] is True
            keys = {i["key"] for i in out["issues"]}
            assert "permissions" in keys  # the last known banner stays
            assert "sessions_source" in keys  # and the page says the data is old
        else:
            assert "level" in out


def test_one_refresh_at_a_time_per_source():
    """A thread-level check of the same rule: 30 callers, one /api/state call per source."""
    fake = SlowDispatch()
    t = [NOW.timestamp()]
    app = _warm_then_slow(fake, t)
    a, issues = app.state.agents3d, app.state.issues
    out: list[float] = []

    def call(i: int) -> None:
        t0 = time.monotonic()
        (a.agents3d if i % 2 else issues.session_state)()
        out.append(time.monotonic() - t0)

    threads = [threading.Thread(target=call, args=(i,)) for i in range(30)]
    try:
        for th in threads:
            th.start()
        for th in threads:
            th.join(3)
    finally:
        fake.release.set()
    assert len(out) == 30 and max(out) < 1.0
    assert fake.max_in_flight <= 2


def test_cold_start_is_unavailable_not_healthy_and_does_not_wait():
    fake = SlowDispatch()
    fake.slow = True
    t = [NOW.timestamp()]
    app = _app(fake, lambda: t[0])
    try:
        results = asyncio.run(_burst(app))
    finally:
        fake.release.set()
    assert max(d for _, d, _ in results) < 1.0
    assert fake.max_in_flight <= 2
    for kind, _, out in results:
        if kind == "agents3d":
            assert out["available"] is False and out["agents"] == []
        elif kind == "control_issues":
            assert out["sessions_source"]["available"] is False
            assert "sessions_source" in {i["key"] for i in out["issues"]}


def test_after_a_failure_it_backs_off_instead_of_calling_on_every_request():
    fake = SlowDispatch()
    t = [NOW.timestamp()]
    app = _app(fake, lambda: t[0])
    a, issues = app.state.agents3d, app.state.issues
    a.agents3d()
    issues.session_state()
    fake.down = True
    t[0] += 60
    warm = a.agents3d()
    assert warm["stale"] is True
    # as_of is when the shown data was read, not when the call failed.
    assert warm["as_of"] == NOW.isoformat(timespec="seconds")
    s = issues.session_state()
    assert s["stale"] is True and s["as_of"] == NOW.isoformat().replace("+00:00", "Z")
    calls = fake.calls
    for _ in range(20):
        t[0] += 1  # 20 s of requests, one a second
        assert a.agents3d()["stale"] is True
        s = issues.session_state()
        assert s["stale"] is True and "unavailable" in s["error"]
    assert fake.calls == calls  # no new call inside the ~30 s back-off
    fake.down = False
    t[0] += 15
    assert a.agents3d().get("stale") is False
    assert issues.session_state().get("stale") is False


def test_source_cache_default_still_waits_and_wait_mode_does_not():
    from app.cache import REFRESHING, SourceCache

    gate = threading.Event()

    def slow():
        gate.wait(SLOW_S)
        return "new"

    # Default (every other panel): the caller waits for the one refresh, as before.
    plain = SourceCache(20)
    threading.Timer(0.2, gate.set).start()
    assert plain.get("k", slow).data == "new"

    # wait=0.05: a cold start is unavailable at once; a warm one gives the last value, stale.
    gate.clear()
    t = [0.0]
    quick = SourceCache(20, clock=lambda: t[0], wait=0.05)
    r = quick.get("k", slow)
    assert r.ok is False and r.data is None and r.error == REFRESHING
    gate.set()
    while quick.get("k", slow).data != "new":
        time.sleep(0.01)
    gate.clear()
    t[0] = 30
    r = quick.get("k", slow)
    assert r.ok is False and r.stale and r.data == "new" and r.meta()["available"] is True
    gate.set()
