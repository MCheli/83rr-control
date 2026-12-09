import httpx
from conftest import POD_UID, FakeKube, application, make_dashboard
from fastapi.testclient import TestClient

from app.cache import SourceCache
from app.main import create_app
from app.views import pod_uid_from_cgroup, short_image


def test_healthz(client):
    assert client.get("/healthz").json() == {"status": "ok"}


def test_unknown_api_path_is_404(client):
    assert client.get("/api/nope").status_code == 404


def test_spa_serves_home_screen_files(tmp_path):
    (tmp_path / "_nuxt").mkdir()
    (tmp_path / "index.html").write_text("<html>app</html>")
    (tmp_path / "manifest.webmanifest").write_text('{"name": "83rr control"}')
    (tmp_path / "icon-192.png").write_bytes(b"\x89PNG")
    c = TestClient(create_app(make_dashboard(), mcp=False, static_dir=tmp_path))
    # Client routes (the phone summary included) get index.html, re-checked on every launch.
    for path in ("/", "/mobile", "/apps/tasks"):
        r = c.get(path)
        assert r.text == "<html>app</html>" and r.headers["cache-control"] == "no-cache"
    m = c.get("/manifest.webmanifest")
    assert m.headers["content-type"].startswith("application/manifest+json")
    assert m.headers["cache-control"] == "no-cache"
    assert "cache-control" not in c.get("/icon-192.png").headers


def test_nuxt_assets_cache_forever_but_the_build_manifest_revalidates(tmp_path):
    (tmp_path / "_nuxt" / "builds" / "meta").mkdir(parents=True)
    (tmp_path / "index.html").write_text("<html>app</html>")
    (tmp_path / "_nuxt" / "DNhNkKuX.js").write_text("export{}")
    (tmp_path / "_nuxt" / "entry.DDgnKwLk.css").write_text("body{}")
    (tmp_path / "_nuxt" / "builds" / "latest.json").write_text('{"id":"b1"}')
    (tmp_path / "_nuxt" / "builds" / "meta" / "b1.json").write_text('{"id":"b1"}')
    c = TestClient(create_app(make_dashboard(), mcp=False, static_dir=tmp_path))
    for path in ("/_nuxt/DNhNkKuX.js", "/_nuxt/entry.DDgnKwLk.css"):
        r = c.get(path)
        assert r.status_code == 200
        assert r.headers["cache-control"] == "public, max-age=31536000, immutable"
        again = c.get(path, headers={"If-None-Match": r.headers["etag"]})
        assert again.status_code == 304 and again.headers["cache-control"].endswith("immutable")
    for path in ("/_nuxt/builds/latest.json", "/_nuxt/builds/meta/b1.json"):
        r = c.get(path)
        assert r.status_code == 200 and r.headers["cache-control"] == "no-cache"
    missing = c.get("/_nuxt/gone.js")
    assert missing.status_code == 404 and "cache-control" not in missing.headers


def test_apps(client):
    body = client.get("/api/apps").json()
    assert body["source"]["available"] is True
    apps = {a["name"]: a for a in body["apps"]}
    ntfy = apps["ntfy"]
    assert ntfy["sync"] == "Synced"
    assert ntfy["health"] == "Healthy"
    assert ntfy["revision_short"] == "abcdef1"
    assert ntfy["image_tags"] == ["@0123456"]
    assert ntfy["last_deployed"] == "2026-12-07T18:00:05Z"
    assert ntfy["history"][0]["revision_short"] == "abcdef1"
    assert ntfy["history"][0]["initiated_by"] == "automated"
    assert ntfy["pod_count"] == 1 and ntfy["pods_ready"] == 1
    assert ntfy["pods"][0]["owner"] == "Deployment/ntfy"
    assert ntfy["pods"][0]["memory_bytes"] == 52428800
    assert apps["tasks"]["restarts"] == 4


def test_deploys_newest_first(client):
    deploys = client.get("/api/deploys").json()["deploys"]
    assert len(deploys) == 4
    times = [d["deployed_at"] for d in deploys]
    assert times == sorted(times, reverse=True)
    assert deploys[0]["images"] == ["ghcr.io/mcheli/ntfy@sha256:0123"] or deploys[0]["images"] == [
        "ghcr.io/mcheli/tasks@sha256:0123"
    ]


def test_workloads(client):
    body = client.get("/api/workloads").json()
    assert [ns["name"] for ns in body["namespaces"]] == ["ntfy", "tasks"]
    tasks_pod = body["namespaces"][1]["pods"][0]
    assert tasks_pod["status"] == "CrashLoopBackOff"
    assert tasks_pod["restarting"] is True
    assert body["nodes"][0]["ready"] is True
    assert body["nodes"][0]["problems"] == []
    assert body["events"][0]["reason"] == "BackOff"
    assert body["pod_metrics_available"] is True


def test_host(client):
    body = client.get("/api/host").json()
    h = body["host"]
    assert h["cpu_count"] == 56
    assert h["memory_percent"] == 75
    mounts = {f["mount"]: f["used_percent"] for f in h["filesystems"]}
    assert mounts == {"/": 50, "/data": 90, "/storage": 50}
    assert h["ups"]["charge_percent"] == 100 and h["ups"]["on_battery"] is False
    assert h["raid"][0]["device"] == "md0" and h["raid"][0]["state"] == "active"
    assert h["edac"] == {"correctable": 0, "uncorrectable": 0}
    assert body["top_pods"][0]["name"] == "ntfy-6d5f7c9b8-x2x2x"


def test_alerts(client):
    body = client.get("/api/alerts").json()
    assert body["source"]["available"] is True
    assert [a["id"] for a in body["alerts"]] == ["a1", "a2"]


def test_alerts_not_connected_without_token():
    client = TestClient(create_app(make_dashboard(token="")))
    body = client.get("/api/alerts").json()
    assert body["source"]["available"] is False
    assert "not connected" in body["source"]["error"]
    assert client.get("/api/summary").json()["alerts"]["available"] is False


def test_alerts_bad_token_degrades():
    client = TestClient(create_app(make_dashboard(token="wrong")))
    body = client.get("/api/alerts").json()
    assert body["source"]["available"] is False
    assert "401" in body["source"]["error"]


def test_summary(client):
    s = client.get("/api/summary").json()
    assert s["apps"] == {
        "available": True,
        "total": 2,
        "synced": 1,
        "out_of_sync": 1,
        "healthy": 1,
        "progressing": 0,
        "degraded": 1,
        "suspended": 0,
    }
    assert s["alerts"]["last_24h"] == 1 and s["alerts"]["high_24h"] == 1
    assert s["pods"]["total"] == 2 and s["pods"]["restarting"] == 1
    assert s["host"]["disk_max_mount"] == "/data"


def test_links(client):
    links = client.get("/api/links").json()["links"]
    assert {link["name"] for link in links} >= {"Argo CD", "Grafana", "Prometheus", "ntfy"}


def test_kube_failure_degrades_everywhere():
    kube = FakeKube(fail={"applications", "pods", "nodes", "warning_events"})
    client = TestClient(create_app(make_dashboard(kube=kube)))
    for path in ["/api/summary", "/api/apps", "/api/deploys", "/api/workloads", "/api/host"]:
        assert client.get(path).status_code == 200, path
    apps = client.get("/api/apps").json()
    assert apps["source"]["available"] is False
    assert "forbidden" in apps["source"]["error"]
    assert client.get("/api/summary").json()["pods"]["available"] is False


def test_prometheus_down_degrades():
    def down(request):
        raise httpx.ConnectError("connection refused")

    client = TestClient(create_app(make_dashboard(prom=down)))
    host = client.get("/api/host").json()
    assert host["source"]["available"] is False and host["host"] is None
    assert client.get("/api/workloads").json()["pod_metrics_available"] is False
    assert client.get("/api/summary").json()["host"]["available"] is False


def test_no_pod_metrics_is_fine():
    def no_cadvisor(request):
        from conftest import prom_handler

        if "container_" in request.url.params.get("query", ""):
            return httpx.Response(200, json={"status": "success", "data": {"result": []}})
        return prom_handler(request)

    client = TestClient(create_app(make_dashboard(prom=no_cadvisor)))
    assert client.get("/api/host").json()["top_pods"] == []
    pod = client.get("/api/apps").json()["apps"][0]["pods"][0]
    assert pod["cpu_cores"] is None


def test_cache_reuses_within_ttl():
    kube = FakeKube()
    dash = make_dashboard(kube=kube)
    dash.apps()
    dash.apps()
    dash.summary()
    assert kube.calls["applications"] == 1


def test_cache_serves_stale_on_failure():
    clock = [0.0]
    cache = SourceCache(20, clock=lambda: clock[0])
    calls = {"n": 0}

    def flaky():
        calls["n"] += 1
        if calls["n"] > 1:
            raise RuntimeError("boom")
        return [1]

    assert cache.get("x", flaky).data == [1]
    clock[0] = 30
    r = cache.get("x", flaky)
    assert r.ok is False and r.stale is True and r.data == [1]
    assert r.meta()["available"] is True and "boom" in r.meta()["error"]


def test_root_app_has_no_pods():
    root = application("root", namespace="argocd")
    root["status"]["resources"] = [{"kind": "Application", "namespace": "argocd", "name": "ntfy"}]
    client = TestClient(create_app(make_dashboard(kube=FakeKube(apps=[root]))))
    assert client.get("/api/apps").json()["apps"][0]["pods"] == []


def test_helpers():
    assert short_image("ghcr.io/mcheli/app:latest@sha256:abcdef0123") == "latest@abcdef0"
    assert short_image("quay.io/x/y:v1.2") == "v1.2"
    assert short_image("nginx") == "latest"
    cg = f"/kubepods.slice/kubepods-pod{POD_UID.replace('-', '_')}.slice"
    assert pod_uid_from_cgroup(cg) == POD_UID
    assert pod_uid_from_cgroup("/system.slice/docker.service") is None
