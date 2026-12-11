import httpx
from conftest import POD_UID, FakeKube, application, make_dashboard, pod
from fastapi.testclient import TestClient

from app.main import create_app
from app.views import parse_quantity


def tiles(body):
    return {t["name"]: t for ns in body["namespaces"] for t in ns["pods"]}


def test_map_one_tile_per_pod(client):
    body = client.get("/api/map").json()
    assert body["sources"]["pods"]["available"] is True
    assert [ns["name"] for ns in body["namespaces"]] == ["ntfy", "tasks"]
    assert body["totals"]["pods"] == 2
    assert body["metrics_available"] is True and body["network_available"] is True


def test_map_tile_fields(client):
    t = tiles(client.get("/api/map").json())["ntfy-6d5f7c9b8-x2x2x"]
    assert t["uid"] == POD_UID
    assert t["app"] == "ntfy" and t["app_source"] == "argocd"
    assert t["argocd_url"] == "https://argocd.ops.markcheli.com/applications/argocd/ntfy"
    assert t["argocd"]["last_deployed"] == "2026-12-07T18:00:05Z"
    assert t["health"] == "ok" and t["ready"] == "1/1" and t["restarts"] == 0
    assert t["node"] == "83rr-poweredge"
    assert t["images"] == ["binwiederhier/ntfy:v2"]
    assert t["containers"][0]["name"] == "ntfy" and t["containers"][0]["state"] == "running"
    # NOW is 20:00; the pod was created 14:00 and its ReplicaSet 13:55.
    assert t["age_seconds"] == 6 * 3600
    assert t["deployed_at"] == "2026-12-07T13:55:00Z"
    assert t["deploy_source"] == "replicaset" and t["revision"] == "7"
    assert t["deploy_age_seconds"] == 6 * 3600 + 300
    assert t["memory_bytes"] == 52428800 and t["cpu_cores"] == 0.25
    assert t["net_rx_bytes_per_s"] == 2048 and t["net_tx_bytes_per_s"] == 4096
    assert t["host_network"] is False


def test_map_unhealthy_pod_and_pod_age_fallback(client):
    t = tiles(client.get("/api/map").json())["tasks-1"]
    assert t["health"] == "bad" and t["status"] == "CrashLoopBackOff"
    # No ReplicaSet for this one in the fixture, so the pod's own age is used.
    assert t["deploy_source"] == "pod" and t["deploy_age_seconds"] == 6 * 3600
    assert t["memory_bytes"] is None and t["net_rx_bytes_per_s"] is None


def test_map_host_network_and_limits():
    p = pod("plex-1", "plex", uid="u-plex")
    p["spec"]["hostNetwork"] = True
    p["spec"]["containers"][0]["resources"] = {"limits": {"memory": "2Gi", "cpu": "500m"}}
    p["metadata"]["labels"]["app.kubernetes.io/name"] = "plex"
    client = TestClient(create_app(make_dashboard(kube=FakeKube(pods=[p], apps=[]))))
    t = tiles(client.get("/api/map").json())["plex-1"]
    assert t["host_network"] is True
    assert t["memory_limit_bytes"] == 2 * 1024**3 and t["cpu_limit_cores"] == 0.5
    assert t["app"] == "plex" and t["app_source"] == "label" and t["argocd_url"] is None


def test_map_app_by_workload_when_namespace_is_shared():
    a = application("monitoring-a", namespace="monitoring")
    b = application("monitoring-b", namespace="monitoring")
    for app, workload in ((a, "grafana"), (b, "loki")):
        app["status"]["resources"] = [
            {"kind": "Deployment", "namespace": "monitoring", "name": workload}
        ]
    p = pod("grafana-6d5f7c9b8-aaaaa", "monitoring", uid="u-g")
    p["metadata"]["ownerReferences"] = [{"kind": "ReplicaSet", "name": "grafana-6d5f7c9b8"}]
    q = pod("other-xyz", "monitoring", uid="u-o")
    q["metadata"]["ownerReferences"] = []
    q["metadata"]["labels"] = {}
    client = TestClient(create_app(make_dashboard(kube=FakeKube(pods=[p, q], apps=[a, b]))))
    t = tiles(client.get("/api/map").json())
    assert t["grafana-6d5f7c9b8-aaaaa"]["app"] == "monitoring-a"
    # Two apps share the namespace and nothing names this pod: fall back to the namespace.
    assert t["other-xyz"]["app"] == "monitoring" and t["other-xyz"]["app_source"] == "namespace"


def test_map_completed_pod_is_done():
    p = pod("job-1", "batch", uid="u-j")
    p["status"]["phase"] = "Succeeded"
    p["status"]["containerStatuses"][0]["ready"] = False
    client = TestClient(create_app(make_dashboard(kube=FakeKube(pods=[p]))))
    assert tiles(client.get("/api/map").json())["job-1"]["health"] == "done"


def _failed_job_pod(name, namespace, labels):
    p = pod(name, namespace, uid=f"u-{name}")
    p["metadata"]["labels"] = labels
    p["metadata"]["ownerReferences"] = [{"kind": "Job", "name": name.rsplit("-", 1)[0]}]
    p["status"]["phase"] = "Failed"
    p["status"]["containerStatuses"][0]["ready"] = False
    p["status"]["containerStatuses"][0]["state"] = {"terminated": {"exitCode": 1}}
    return p


def test_failed_agent_run_is_a_finished_run_not_a_failing_pod():
    run = _failed_job_pod("agent-x-1-abcde", "agents", {"app.kubernetes.io/name": "agent-runner"})
    backup = _failed_job_pod("backup-1-abcde", "batch", {"app": "backup"})
    client = TestClient(create_app(make_dashboard(kube=FakeKube(pods=[run, backup], apps=[]))))
    t = tiles(client.get("/api/map").json())
    a = t["agent-x-1-abcde"]
    assert a["health"] == "done" and a["status"] == "Finished" and a["phase"] == "Failed"
    assert a["is_ready"] is True
    # Any other failed Job still shows as failed.
    assert t["backup-1-abcde"]["health"] == "bad"
    pods = client.get("/api/summary").json()["pods"]
    assert pods["not_ready"] == 1 and pods["restarting"] == 0  # only the backup pod


def test_map_degrades_without_prometheus():
    def down(request):
        raise httpx.ConnectError("connection refused")

    client = TestClient(create_app(make_dashboard(prom=down)))
    body = client.get("/api/map").json()
    assert body["sources"]["metrics"]["available"] is False
    assert body["metrics_available"] is False
    t = tiles(body)["ntfy-6d5f7c9b8-x2x2x"]
    assert t["memory_bytes"] is None and t["health"] == "ok"


def test_map_degrades_without_kube():
    kube = FakeKube(fail={"applications", "pods", "replicasets"})
    client = TestClient(create_app(make_dashboard(kube=kube)))
    resp = client.get("/api/map")
    assert resp.status_code == 200
    body = resp.json()
    assert body["sources"]["pods"]["available"] is False
    assert "forbidden" in body["sources"]["pods"]["error"]
    assert body["namespaces"] == []


def test_map_replicasets_forbidden_falls_back_to_pod_age():
    client = TestClient(create_app(make_dashboard(kube=FakeKube(fail={"replicasets"}))))
    body = client.get("/api/map").json()
    assert body["sources"]["replicasets"]["available"] is False
    assert tiles(body)["ntfy-6d5f7c9b8-x2x2x"]["deploy_source"] == "pod"


def test_map_cached():
    kube = FakeKube()
    dash = make_dashboard(kube=kube)
    dash.map()
    dash.map()
    assert kube.calls["pods"] == 1 and kube.calls["replicasets"] == 1


def test_parse_quantity():
    assert parse_quantity("512Mi") == 512 * 1024**2
    assert parse_quantity("250m") == 0.25
    assert parse_quantity("2") == 2
    assert parse_quantity("1G") == 1e9
    assert parse_quantity(None) is None
    assert parse_quantity("bogus") is None
