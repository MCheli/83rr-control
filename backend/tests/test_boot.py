"""Restarts caused by the node booting don't count as restarting (Dec 9 2026 reboot)."""

from datetime import timedelta

import httpx
from conftest import NOW, FakeKube, make_dashboard, pod, prom_handler
from fastapi.testclient import TestClient

from app.main import create_app
from app.views import pod_view

BOOT = NOW - timedelta(minutes=40)


def at(minutes_after_boot: float) -> str:
    return (BOOT + timedelta(minutes=minutes_after_boot)).isoformat().replace("+00:00", "Z")


def booted(request: httpx.Request) -> httpx.Response:
    if request.url.params.get("query") == "max(node_boot_time_seconds)":
        sample = {"metric": {}, "value": [NOW.timestamp(), str(BOOT.timestamp())]}
        data = {"resultType": "vector", "result": [sample]}
        return httpx.Response(200, json={"status": "success", "data": data})
    return prom_handler(request)


def test_restart_at_boot_is_not_restarting():
    v = pod_view(pod(restarts=1, last_restart=at(0.4)), NOW, BOOT)
    assert v["restarting"] is False and v["boot_restart"] is True and v["restarts"] == 1


def test_back_off_while_dependencies_start_is_not_restarting():
    # tallied backed off twice until its database was up, a minute after boot.
    v = pod_view(pod(restarts=2, last_restart=at(1)), NOW, BOOT)
    assert v["restarting"] is False


def test_container_stopped_by_the_shutdown_is_the_boot():
    v = pod_view(pod(restarts=1, last_restart=at(-2)), NOW, BOOT)
    assert v["restarting"] is False and v["boot_restart"] is True


def test_restart_after_settle_window_is_restarting():
    v = pod_view(pod(restarts=2, last_restart=at(20)), NOW, BOOT)
    assert v["restarting"] is True and v["boot_restart"] is False


def test_crash_loop_after_boot_is_restarting():
    p = pod(restarts=3, last_restart=at(1), waiting="CrashLoopBackOff", ready=False)
    v = pod_view(p, NOW, BOOT)
    assert v["restarting"] is True


def test_not_ready_after_boot_restart_is_restarting():
    v = pod_view(pod(restarts=1, last_restart=at(0.5), ready=False), NOW, BOOT)
    assert v["restarting"] is True and v["is_ready"] is False


def test_unknown_boot_time_counts_every_recent_restart():
    v = pod_view(pod(restarts=1, last_restart=at(0.4)), NOW, None)
    assert v["restarting"] is True and v["boot_restart"] is False


def test_api_after_reboot():
    pods = [
        pod("ntfy-1", restarts=1, last_restart=at(0.3), uid="u-1"),
        pod("tallied-1", "tallied", restarts=2, last_restart=at(1), uid="u-2"),
        pod("flaky-1", "flaky", restarts=3, last_restart=at(30), uid="u-3"),
        pod("crash-1", "crash", restarts=4, last_restart=at(2), waiting="CrashLoopBackOff",
            ready=False, uid="u-4"),
    ]
    client = TestClient(create_app(make_dashboard(kube=FakeKube(pods=pods), prom=booted)))
    s = client.get("/api/summary").json()["pods"]
    assert s["restarting"] == 2 and s["restarts_total"] == 10 and s["boot_restarted"] == 3
    assert s["node_boot_at"] == at(0)
    m = client.get("/api/map").json()
    health = {t["name"]: t["health"] for ns in m["namespaces"] for t in ns["pods"]}
    assert health == {"ntfy-1": "ok", "tallied-1": "ok", "flaky-1": "bad", "crash-1": "bad"}
    assert m["node_boot_at"] == at(0) and m["boot_settle_seconds"] == 900


def test_api_without_boot_time_keeps_old_behaviour():
    pods = [pod("ntfy-1", restarts=1, last_restart=at(0.3), uid="u-1")]
    client = TestClient(create_app(make_dashboard(kube=FakeKube(pods=pods))))
    assert client.get("/api/summary").json()["pods"]["restarting"] == 1
