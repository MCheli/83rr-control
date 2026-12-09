import json
import time
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from conftest import FakeKube, application, make_dashboard, pod
from fastapi.testclient import TestClient

from app.cache import SourceCache
from app.data import DataBoard
from app.main import create_app
from app.sources_v2.history import (
    Collector,
    EventStore,
    alert_rows,
    deploy_rows,
    restart_rows,
)
from app.sources_v2.readers import (
    CertSource,
    DeptrackSource,
    KumaSource,
    OpenSearchSource,
    _matches,
)
from app.sources_v2.settings import DataSettings

NOW = time.time()


# ------------------------------------------------------------------ fakes


def prom_handler(request: httpx.Request) -> httpx.Response:
    q = request.url.params.get("query", "")

    def ok(result_type, items):
        return httpx.Response(
            200, json={"status": "success", "data": {"resultType": result_type, "result": items}}
        )

    if request.url.path.endswith("/query_range"):
        start = float(request.url.params["start"])
        step = float(request.url.params["step"])
        values = [[start + i * step, str(10 + i)] for i in range(5)] + [[start + 5 * step, "NaN"]]
        if "by (namespace)" in q:
            return ok(
                "matrix",
                [
                    {"metric": {"namespace": f"ns{i}"}, "values": [[start, str(i)]]}
                    for i in range(12)
                ],
            )
        if "by (pod)" in q:
            return ok("matrix", [{"metric": {"pod": "tasks-1"}, "values": values}])
        return ok("matrix", [{"metric": {}, "values": values}])

    def sample(value, **labels):
        return {"metric": labels, "value": [NOW, str(value)]}

    if q == "homelab_cron_last_run_timestamp_seconds":
        return ok(
            "vector",
            [
                sample(NOW - 3 * 3600, exported_job="backup", job="node-exporter"),
                sample(NOW - 600, exported_job="seafile-backup-push", job="node-exporter"),
                sample(NOW - 600, exported_job="kuma-push-ark", job="node-exporter"),
            ],
        )
    if q == "homelab_cron_last_success_timestamp_seconds":
        return ok(
            "vector",
            [
                sample(NOW - 3 * 3600, exported_job="backup"),
                sample(NOW - 2 * 86400, exported_job="seafile-backup-push"),
            ],
        )
    if q == "homelab_cron_last_exit_code":
        return ok(
            "vector",
            [sample(0, exported_job="backup"), sample(1, exported_job="seafile-backup-push")],
        )
    if q == "kube_cronjob_status_last_successful_time":
        return ok("vector", [sample(NOW - 5 * 3600, namespace="tasks", cronjob="tasks-db-dump")])
    if q == "kube_cronjob_info":
        return ok(
            "vector",
            [
                sample(1, namespace="tasks", cronjob="tasks-db-dump", schedule="30 1 * * *"),
                sample(1, namespace="cookbook", cronjob="cookbook-db-dump", schedule="30 1 * * *"),
            ],
        )
    if q == "deptrack_portfolio_findings":
        return ok("vector", [sample(89, severity="critical"), sample(777, severity="high")])
    if q.startswith("deptrack_portfolio_"):
        return ok("vector", [sample(47)])
    return ok("vector", [])


def kuma_handler(request: httpx.Request) -> httpx.Response:
    path = request.url.path
    if path == "/api/status-page/homelab":
        return httpx.Response(
            200,
            json={
                "config": {"slug": "homelab"},
                "publicGroupList": [
                    {
                        "name": "Public services",
                        "monitorList": [
                            {"id": 1, "name": "Personal website", "type": "http"},
                            {"id": 2, "name": "Cookbook", "type": "http"},
                        ],
                    },
                    {
                        "name": "LAN-only services",
                        "monitorList": [{"id": 11, "name": "Grafana", "type": "http"}],
                    },
                ],
            },
        )
    if path == "/api/status-page/heartbeat/homelab":
        return httpx.Response(
            200,
            json={
                "heartbeatList": {
                    "1": [
                        {"status": 1, "time": "2026-12-07 22:31:34.201", "msg": "", "ping": 80},
                        {"status": 1, "time": "2026-12-07 22:32:34.201", "msg": "", "ping": 120},
                    ],
                    "2": [
                        {
                            "status": 0,
                            "time": "2026-12-07 22:32:34.201",
                            "msg": "timeout",
                            "ping": None,
                        }
                    ],
                    "11": [],
                },
                "uptimeList": {"1_24": 1, "2_24": 0.99},
            },
        )
    if path.startswith("/api/badge/"):
        mid = path.split("/")[3]
        pct = {"1": "99.92", "2": "97.5"}.get(mid)
        if pct is None:
            return httpx.Response(404)
        return httpx.Response(
            200,
            text=f"<svg><title>Uptime (720h): {pct}%</title></svg>",
        )
    return httpx.Response(404)


def os_handler(request: httpx.Request) -> httpx.Response:
    assert request.url.path.endswith("/_search"), "OpenSearch client may only search"
    body = json.loads(request.content)
    aggs = body.get("aggs", {})
    if "by_type" in aggs:
        return httpx.Response(
            200,
            json={
                "aggregations": {
                    "by_type": {
                        "buckets": [
                            {
                                "key": "backup_completed",
                                "doc_count": 30,
                                "latest": {
                                    "hits": {
                                        "hits": [
                                            {
                                                "_source": {
                                                    "@timestamp": "2026-12-07T22:03:46.000Z",
                                                    "backup_size": "568625756626",
                                                }
                                            }
                                        ]
                                    }
                                },
                            },
                            {
                                "key": "offsite_backup_completed",
                                "doc_count": 2,
                                "latest": {
                                    "hits": {
                                        "hits": [
                                            {"_source": {"@timestamp": "2026-12-07T14:12:51.000Z"}}
                                        ]
                                    }
                                },
                            },
                        ]
                    }
                }
            },
        )
    if "bans" in aggs:
        return httpx.Response(
            200,
            json={
                "aggregations": {
                    "d1": {
                        "type": {
                            "buckets": [
                                {"key": "fail2ban_found", "doc_count": 9},
                                {"key": "fail2ban_ban", "doc_count": 2},
                                {"key": "pg_auth_failure", "doc_count": 7},
                            ]
                        },
                        "jail": {"j": {"buckets": [{"key": "postgresql-tallied", "doc_count": 2}]}},
                        "pg_ns": {
                            "ns": {"buckets": [{"key": "tallied", "doc_count": 7}]},
                            "ip": {"buckets": [{"key": "203.0.113.5", "doc_count": 7}]},
                        },
                    },
                    "d7": {
                        "type": {
                            "buckets": [
                                {"key": "fail2ban_ban", "doc_count": 3},
                                {"key": "pg_auth_failure", "doc_count": 55},
                            ]
                        }
                    },
                    "bans": {
                        "recent": {
                            "hits": {
                                "hits": [
                                    {
                                        "_source": {
                                            "@timestamp": "2026-12-07T19:00:14Z",
                                            "event_type": "fail2ban_ban",
                                            "f2b_jail": "postgresql-tallied",
                                            "client_ip": "198.51.100.1",
                                        }
                                    },
                                    {
                                        "_source": {
                                            "@timestamp": "2026-12-07T18:00:00Z",
                                            "event_type": "fail2ban_unban",
                                            "f2b_jail": "sshd",
                                            "client_ip": "198.51.100.2",
                                        }
                                    },
                                    {
                                        "_source": {
                                            "@timestamp": "2026-12-07T08:00:00Z",
                                            "event_type": "fail2ban_ban",
                                            "f2b_jail": "sshd",
                                            "client_ip": "198.51.100.2",
                                        }
                                    },
                                ]
                            }
                        }
                    },
                }
            },
        )
    if "all_24h" in aggs:

        def b(*pairs):
            return {"app": {"buckets": [{"key": k, "doc_count": n} for k, n in pairs]}}

        return httpx.Response(
            200,
            json={
                "hits": {"total": {"value": 100}},
                "aggregations": {
                    "error_1h": b(("tasks", 3)),
                    "warn_1h": b(("grafana", 5)),
                    "error_24h": b(("tasks", 10), ("seafile", 1)),
                    "warn_24h": b(("grafana", 50), ("tasks", 2)),
                    "all_24h": {
                        "buckets": [
                            {"key": "grafana", "doc_count": 4000},
                            {"key": "tasks", "doc_count": 500},
                            {"key": "seafile", "doc_count": 900},
                            {"key": "quiet", "doc_count": 3},
                        ]
                    },
                },
            },
        )
    return httpx.Response(400, json={"error": "unexpected query"})


def dt_handler(request: httpx.Request) -> httpx.Response:
    if request.headers.get("X-Api-Key") != "odt_test":
        return httpx.Response(401)
    projects = [
        {
            "name": "ghcr.io/mcheli/tasks",
            "version": "latest",
            "uuid": "u1",
            "lastBomImport": 1796600000000,
            "metrics": {
                "critical": 0,
                "high": 2,
                "medium": 5,
                "low": 1,
                "unassigned": 0,
                "inheritedRiskScore": 25,
            },
        },
        {
            "name": "seafileltd/seafile-mc",
            "version": "13",
            "uuid": "u2",
            "metrics": {"critical": 3, "high": 20, "medium": 40, "low": 2, "unassigned": 1},
        },
    ]
    return httpx.Response(200, json=projects, headers={"X-Total-Count": "2"})


class FakeCerts:
    def __init__(self, fail=False):
        self.fail = fail
        self.calls = 0

    def all(self):
        self.calls += 1
        if self.fail:
            raise RuntimeError("no TLS handshake succeeded")
        return [
            {
                "host": "tasks.markcheli.com",
                "issuer": "CN=CloudFlare Origin Certificate, O=CloudFlare, Inc.",
                "subject": "CN=CloudFlare Origin Certificate",
                "not_after": datetime(2040, 12, 1, tzinfo=UTC),
                "names": ["*.markcheli.com", "markcheli.com"],
                "covers_host": True,
            },
            {
                "host": "server.ops.markcheli.com",
                "issuer": "CN=R12, O=Let's Encrypt",
                "subject": "CN=*.ops.markcheli.com",
                "not_after": datetime.fromtimestamp(NOW, tz=UTC) + timedelta(days=20, hours=1),
                "names": ["*.ops.markcheli.com"],
                "covers_host": True,
            },
            {"host": "broken.markcheli.com", "error": "TimeoutError: timed out"},
        ]


def mock(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def make_board(
    tmp_path=None,
    dt_key="odt_test",
    kuma=kuma_handler,
    os_=os_handler,
    certs=None,
    kube=None,
    store=True,
):
    dash = make_dashboard(kube=kube, prom=prom_handler)
    s = DataSettings(deptrack_api_key=dt_key, history_db="")
    st = EventStore(str(tmp_path / "history.db")) if (store and tmp_path) else None
    return DataBoard(
        dash,
        settings=s,
        kuma=KumaSource(s, mock(kuma)),
        certs=certs or FakeCerts(),
        opensearch=OpenSearchSource(s, mock(os_)),
        deptrack=DeptrackSource(s, mock(dt_handler)),
        store=st,
        cache=SourceCache(20),
        slow_cache=SourceCache(600),
    )


@pytest.fixture
def board(tmp_path):
    return make_board(tmp_path)


@pytest.fixture
def client(board):
    return TestClient(create_app(board.dashboard, board))


# ------------------------------------------------------------------ metrics


def test_metrics_series_cpu(client):
    body = client.get("/api/metrics/series?metric=cpu&range=6h").json()
    assert body["source"]["available"] is True
    assert body["unit"] == "percent" and body["step"] == 180
    (series,) = body["series"]
    assert series["name"] == "cpu"
    assert len(series["points"]) == 5  # NaN dropped
    assert series["points"][1][1] == 11


def test_metrics_series_two_lines(client):
    body = client.get("/api/metrics/series?metric=net&range=7d").json()
    assert [s["name"] for s in body["series"]] == ["rx", "tx"]
    assert body["unit"] == "bytes_per_second" and body["step"] == 3600


def test_metrics_series_pod_top_namespaces(client):
    body = client.get("/api/metrics/series?metric=pod_memory&range=1h").json()
    names = [s["name"] for s in body["series"]]
    assert len(names) == 10 and names[0] == "ns11"


def test_metrics_series_one_app(client):
    body = client.get("/api/metrics/series?metric=pod_cpu&range=24h&app=tasks").json()
    assert body["app"] == "tasks"
    assert body["series"][0]["name"] == "tasks-1"


@pytest.mark.parametrize(
    "query",
    [
        "metric=nope",
        "metric=cpu&range=2y",
        'metric=pod_cpu&app=x"}or',
        "range=1h",
    ],
)
def test_metrics_series_rejects_bad_params(client, query):
    assert client.get(f"/api/metrics/series?{query}").status_code in (400, 422)


def test_metrics_series_prometheus_down(tmp_path):
    board = make_board(tmp_path)
    board.prom.client = mock(lambda r: httpx.Response(503))
    body = (
        TestClient(create_app(board.dashboard, board)).get("/api/metrics/series?metric=load").json()
    )
    assert body["source"]["available"] is False and body["series"] == []


# ------------------------------------------------------------------ uptime


def test_uptime(client):
    body = client.get("/api/uptime").json()
    assert body["sources"]["kuma"]["available"] is True
    mons = {m["name"]: m for m in body["monitors"]}
    assert body["monitors"][0]["name"] == "Cookbook"  # down first
    assert mons["Cookbook"]["status"] == "down" and mons["Cookbook"]["message"] == "timeout"
    site = mons["Personal website"]
    assert site["status"] == "up"
    assert site["uptime_24h"] == 100 and site["uptime_30d"] == 99.92
    assert site["latency_ms"] == 120 and site["latency_avg_ms"] == 100
    assert site["latency"][0][1] == 80
    assert mons["Grafana"]["status"] == "paused" and mons["Grafana"]["uptime_30d"] is None
    assert body["summary"] == {"total": 3, "up": 1, "down": 1}


def test_uptime_kuma_down(tmp_path):
    board = make_board(tmp_path, kuma=lambda r: httpx.Response(502))
    body = TestClient(create_app(board.dashboard, board)).get("/api/uptime").json()
    assert body["sources"]["kuma"]["available"] is False
    assert body["monitors"] == []


# ------------------------------------------------------------------ certs


def test_certs(client):
    body = client.get("/api/certs").json()
    assert body["source"]["available"] is True
    rows = body["certs"]
    assert rows[0]["host"] == "server.ops.markcheli.com" and rows[0]["days_left"] == 20
    assert rows[1]["issuer"].startswith("CN=CloudFlare Origin")
    assert rows[-1]["host"] == "broken.markcheli.com" and rows[-1]["error"]


def test_certs_unavailable(tmp_path):
    board = make_board(tmp_path, certs=FakeCerts(fail=True))
    body = TestClient(create_app(board.dashboard, board)).get("/api/certs").json()
    assert body["source"]["available"] is False and body["certs"] == []


def test_wildcard_match():
    assert _matches("tasks.markcheli.com", "*.markcheli.com")
    assert not _matches("server.ops.markcheli.com", "*.markcheli.com")
    assert _matches("markcheli.com", "markcheli.com")


def test_cert_source_probe_real_handshake_fails_cleanly():
    # Nothing listens on this port: every row is an error, so the source raises.
    s = DataSettings(cert_connect_host="127.0.0.1", cert_port=1, cert_hosts=("a.example",))
    with pytest.raises(RuntimeError):
        CertSource(s, timeout=0.5).all()


# ------------------------------------------------------------------ backups


def test_backups(client):
    body = client.get("/api/backups").json()
    assert body["sources"]["prometheus"]["available"] is True
    rows = {r["name"]: r for r in body["backups"]}
    nas = rows["backup"]
    assert nas["result"] == "ok" and nas["kind"] == "nas"
    assert nas["size"] == 568625756626 and nas["age_hours"] == 3.0
    assert rows["seafile-backup-push"]["result"] == "failed"
    off = rows["offsite-backup"]  # only the OpenSearch heartbeat so far
    assert off["kind"] == "offsite" and off["last_run"] == "2026-12-07T14:12:51Z"
    assert rows["tasks/tasks-db-dump"]["result"] == "ok"
    assert rows["tasks/tasks-db-dump"]["schedule"] == "30 1 * * *"
    assert rows["cookbook/cookbook-db-dump"]["result"] == "never ran"
    assert "kuma-push-ark" not in rows


def test_backups_opensearch_down(tmp_path):
    board = make_board(tmp_path, os_=lambda r: httpx.Response(503))
    body = TestClient(create_app(board.dashboard, board)).get("/api/backups").json()
    assert body["sources"]["opensearch"]["available"] is False
    assert body["sources"]["prometheus"]["available"] is True
    assert {r["name"] for r in body["backups"]} >= {"backup", "tasks/tasks-db-dump"}


# ------------------------------------------------------------------ security


def test_security(client):
    body = client.get("/api/security").json()
    f2b = body["fail2ban"]
    assert f2b["bans_24h"] == 2 and f2b["bans_7d"] == 3 and f2b["found_24h"] == 9
    assert f2b["currently_banned"] == [
        {"jail": "postgresql-tallied", "ip": "198.51.100.1", "since": "2026-12-07T19:00:14Z"}
    ]
    auth = body["auth_failures"]
    assert auth["postgres_24h"] == 7 and auth["postgres_7d"] == 55
    assert auth["by_namespace_24h"] == {"tallied": 7}
    dt = body["dependency_track"]
    assert dt["portfolio"]["critical"] == 89 and dt["portfolio"]["projects"] == 47
    assert [p["name"] for p in dt["projects"]] == ["seafileltd/seafile-mc", "ghcr.io/mcheli/tasks"]
    assert dt["projects"][0]["critical"] == 3
    assert body["sources"]["deptrack_projects"]["available"] is True


def test_security_without_deptrack_key(tmp_path):
    board = make_board(tmp_path, dt_key="")
    body = TestClient(create_app(board.dashboard, board)).get("/api/security").json()
    assert body["sources"]["deptrack_projects"]["available"] is False
    assert "not connected" in body["sources"]["deptrack_projects"]["error"]
    assert body["dependency_track"]["portfolio"]["high"] == 777


def test_opensearch_shard_failure_is_unavailable_not_zero(tmp_path):
    failed = {
        "_shards": {
            "total": 3,
            "failed": 2,
            "failures": [{"reason": {"reason": "window too large"}}],
        },
        "aggregations": {},
    }
    board = make_board(tmp_path, os_=lambda r: httpx.Response(200, json=failed))
    body = TestClient(create_app(board.dashboard, board)).get("/api/security").json()
    assert body["sources"]["opensearch"]["available"] is False
    assert "window too large" in body["sources"]["opensearch"]["error"]


def test_deptrack_refused_key(tmp_path):
    board = make_board(tmp_path, dt_key="wrong")
    body = TestClient(create_app(board.dashboard, board)).get("/api/security").json()
    assert body["sources"]["deptrack_projects"]["available"] is False
    assert "refused" in body["sources"]["deptrack_projects"]["error"]


# ------------------------------------------------------------------ logs


def test_logs_summary(client):
    body = client.get("/api/logs/summary").json()
    assert body["source"]["available"] is True
    apps = body["apps"]
    assert apps[0]["app"] == "tasks" and apps[0]["error_1h"] == 3 and apps[0]["error_24h"] == 10
    assert body["totals"] == {"error_1h": 3, "warn_1h": 5, "error_24h": 11, "warn_24h": 52}
    grafana = next(a for a in apps if a["app"] == "grafana")
    assert grafana["lines_24h"] == 4000 and grafana["warn_24h"] == 50
    assert grafana["errors_link"].startswith("https://logs.ops.markcheli.com/app/discover#")
    assert "grafana" in grafana["errors_link"]


def test_logs_summary_unavailable(tmp_path):
    board = make_board(tmp_path, os_=lambda r: httpx.Response(500))
    body = TestClient(create_app(board.dashboard, board)).get("/api/logs/summary").json()
    assert body["source"]["available"] is False and body["apps"] == []


def test_logs_spikes(client):
    body = client.get("/api/logs/spikes").json()
    assert body["source"]["available"] is True
    assert body["rule"] == {"min_errors": 3, "factor": 3.0, "baseline_hours": 23}
    # tasks: 3 errors in the last hour against 7 in the 23 hours before; seafile's 1 is no spike.
    (spike,) = body["spikes"]
    assert spike["app"] == "tasks" and spike["error_1h"] == 3 and spike["error_24h"] == 10
    assert spike["baseline_per_hour"] == 0.3 and spike["ratio"] == 9.9
    assert "now-1h" in spike["errors_link"]


def test_logs_spikes_against_own_baseline(tmp_path):
    def handler(request):
        def b(*pairs):
            return {"app": {"buckets": [{"key": k, "doc_count": n} for k, n in pairs]}}

        return httpx.Response(
            200,
            json={
                "aggregations": {
                    # steady: 10/h all day; new: errors only in the last hour; few: under the floor;
                    # jump: 40 against a 2/h baseline.
                    "error_1h": b(("steady", 10), ("new", 5), ("few", 2), ("jump", 40)),
                    "warn_1h": b(),
                    "error_24h": b(("steady", 240), ("new", 5), ("few", 2), ("jump", 86)),
                    "warn_24h": b(),
                    "all_24h": {"buckets": []},
                }
            },
        )

    board = make_board(tmp_path, os_=handler)
    body = TestClient(create_app(board.dashboard, board)).get("/api/logs/spikes").json()
    assert [s["app"] for s in body["spikes"]] == ["new", "jump"]
    assert body["spikes"][0]["ratio"] is None and body["spikes"][0]["baseline_per_hour"] == 0
    assert body["spikes"][1]["ratio"] == 20.0


def test_logs_spikes_unavailable(tmp_path):
    board = make_board(tmp_path, os_=lambda r: httpx.Response(500))
    body = TestClient(create_app(board.dashboard, board)).get("/api/logs/spikes").json()
    assert body["source"]["available"] is False and body["spikes"] == []


# ------------------------------------------------------------------ history


def test_history_rows():
    now = int(time.time())
    msgs = [{"id": "a1", "time": now, "event": "message", "title": "x", "priority": 4}]
    assert alert_rows(msgs)[0][0] == "a1"
    apps = [application()]
    apps[0]["status"]["operationState"] = {
        "phase": "Failed",
        "message": "boom",
        "startedAt": "2026-12-07T19:00:00Z",
        "finishedAt": "2026-12-07T19:00:09Z",
        "operation": {"initiatedBy": {"username": "admin"}},
    }
    rows = deploy_rows(apps)
    assert len(rows) == 3
    failed = [r for r in rows if r[3]["result"] == "Failed"][0][3]
    assert failed["initiated_by"] == "admin" and failed["message"] == "boom"
    p = pod(restarts=2, last_restart="2026-12-07T19:30:00Z")
    p["status"]["containerStatuses"][0]["name"] = "ntfy"
    (row,) = restart_rows([p, pod()])
    assert row[3]["restart_count"] == 2 and row[2] == "ntfy"


def test_history_collect_and_query(tmp_path):
    p = pod(restarts=1, last_restart=(datetime.now(UTC) - timedelta(hours=1)).isoformat())
    kube = FakeKube(pods=[p])
    board = make_board(tmp_path, kube=kube)
    # The fixture apps' history is dated 2026-12-07; keep the window wide enough.
    board.collector.run_once()
    board.collector.run_once()  # idempotent
    client = TestClient(create_app(board.dashboard, board))

    alerts = client.get("/api/history/alerts?days=90").json()
    assert alerts["source"]["available"] is True
    assert {a["id"] for a in alerts["alerts"]} == {"a1", "a2"}
    assert alerts["total"] == 2 and sum(d["count"] for d in alerts["per_day"]) == 2

    restarts = client.get("/api/history/restarts?days=1").json()
    assert restarts["total"] == 1 and restarts["restarts"][0]["namespace"] == "ntfy"

    deploys = client.get("/api/history/deploys?days=90").json()
    assert deploys["source"]["available"] is True


def test_history_keeps_rows_past_source_and_prunes(tmp_path):
    store = EventStore(str(tmp_path / "h.db"))
    old = time.time() - 100 * 86400
    store.add(
        "alert", [("old", old, None, {"id": "old"}), ("new", time.time(), None, {"id": "new"})]
    )
    c = Collector(store, {"alert": lambda: []}, keep_days=90, interval=60)
    c.run_once()
    assert [r["id"] for r in store.query("alert", 0)] == ["new"]


def test_history_feed_failure_is_reported(tmp_path):
    board = make_board(tmp_path, kube=FakeKube(fail={"applications"}))
    board.collector.run_once()
    client = TestClient(create_app(board.dashboard, board))
    body = client.get("/api/history/deploys?days=7").json()
    assert body["source"]["available"] is False
    assert "forbidden" in body["source"]["error"]
    # Alerts still collected.
    assert client.get("/api/history/alerts?days=90").json()["total"] == 2


def test_history_without_store():
    board = make_board(None, store=False)
    client = TestClient(create_app(board.dashboard, board))
    body = client.get("/api/history/alerts?days=7").json()
    assert body["source"]["available"] is False and body["alerts"] == []


@pytest.mark.parametrize("days", [0, 91, -1])
def test_history_days_bounds(client, days):
    assert client.get(f"/api/history/deploys?days={days}").status_code == 400


def test_history_store_off_when_directory_missing(tmp_path):
    assert EventStore.open(str(tmp_path / "missing" / "h.db")) is None
    assert EventStore.open("") is None
    assert EventStore.open(str(tmp_path / "h.db")) is not None


def test_default_app_starts_without_cluster():
    # As in the CI smoke test: no cluster, no volume; the new routes answer.
    client = TestClient(create_app(make_dashboard()))
    assert client.get("/api/history/alerts").json()["source"]["available"] is False
