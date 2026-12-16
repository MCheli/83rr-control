import json
import time

import httpx
from conftest import FakeKube, make_dashboard, pod, prom_handler
from fastapi.testclient import TestClient

from app.data import DataBoard
from app.main import create_app
from app.scene3d import ROUTES, SNAPSHOT, Scene3D, io_device, lan_target, policy_links, selects
from app.sources_v2.readers import OpenSearchSource
from app.sources_v2.settings import DataSettings


def vec(*items):
    return httpx.Response(
        200, json={"status": "success", "data": {"resultType": "vector", "result": list(items)}}
    )


def sample(value, **labels):
    return {"metric": labels, "value": [time.time(), str(value)]}


def host_prom(request: httpx.Request) -> httpx.Response:
    q = request.url.params.get("query", "")
    if q.startswith("1 - rate(node_cpu_seconds_total"):
        # Out of order and one label that isn't a core number: sorted, and the odd one left out.
        return vec(
            sample(0.5, cpu="1"), sample(0.1, cpu="0"), sample(1.4, cpu="2"), sample(0.3, cpu="x")
        )
    if q.startswith('{__name__=~"node_memory_'):
        return vec(
            *(
                sample(v, __name__=f"node_memory_{k}_bytes")
                for k, v in {
                    "MemTotal": 1000,
                    "MemFree": 400,
                    "Buffers": 50,
                    "Cached": 200,
                    "SReclaimable": 50,
                    "MemAvailable": 700,
                }.items()
            )
        )
    if "container_network_receive_bytes_total" in q and 'id="/"' in q:
        return vec(sample(170_000))
    if "container_network_transmit_bytes_total" in q and 'id="/"' in q:
        return vec(sample(50_000))
    if "node_disk_read_bytes_total" in q:
        return vec(sample(10, device="dm-0"), sample(20, device="sdh"), sample(0, device="md0"))
    if "node_disk_written_bytes_total" in q:
        return vec(sample(100, device="dm-0"), sample(2000, device="sdh"), sample(5, device="md0"))
    if "node_filesystem_size_bytes" in q:
        return vec(
            sample(100, mountpoint="/", device="/dev/mapper/ubuntu--vg-ubuntu--lv"),
            sample(1000, mountpoint="/data", device="/dev/sdh1"),
            sample(4000, mountpoint="/storage", device="/dev/md0"),
        )
    if "x86_pkg_temp" in q:
        return vec(sample(58))
    return prom_handler(request)


def labelled(name, namespace, uid, **labels):
    p = pod(name, namespace, uid=uid)
    p["metadata"]["labels"] = labels
    return p


PODS = [
    labelled("cookbook-1", "cookbook", "u-cb", **{"app.kubernetes.io/name": "cookbook"}),
    labelled("cookbook-db-1", "cookbook", "u-cbdb", **{"cnpg.io/cluster": "cookbook-db"}),
    labelled("prometheus-1", "prometheus", "u-prom", **{"app.kubernetes.io/name": "prometheus"}),
    labelled("grafana-1", "grafana", "u-graf", **{"app.kubernetes.io/name": "grafana"}),
    labelled("imessage-1", "imessage-mcp", "u-im", **{"app.kubernetes.io/name": "imessage-mcp"}),
    labelled("nginx-1", "edge", "u-edge", **{"app.kubernetes.io/name": "nginx"}),
]


def policy(namespace, name, selector, *egress):
    return {
        "metadata": {"namespace": namespace, "name": name},
        "spec": {"podSelector": selector, "policyTypes": ["Egress"], "egress": list(egress)},
    }


DNS = {
    "to": [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "kube-system"}}}],
    "ports": [{"port": 53, "protocol": "UDP"}],
}
POLICIES = [
    policy(
        "cookbook",
        "cookbook-app",
        {"matchLabels": {"app.kubernetes.io/name": "cookbook"}},
        DNS,
        {
            "to": [{"podSelector": {"matchLabels": {"cnpg.io/cluster": "cookbook-db"}}}],
            "ports": [{"port": 5432}],
        },
        {"to": [{"ipBlock": {"cidr": "0.0.0.0/0", "except": ["10.0.0.0/8"]}}]},
    ),
    policy(
        "grafana",
        "grafana",
        {"matchLabels": {"app.kubernetes.io/name": "grafana"}},
        {
            "to": [
                {
                    "namespaceSelector": {
                        "matchLabels": {"kubernetes.io/metadata.name": "prometheus"}
                    }
                }
            ],
            "ports": [{"port": 9090}],
        },
    ),
    policy(
        "imessage-mcp",
        "imessage-mcp",
        {"matchLabels": {"app.kubernetes.io/name": "imessage-mcp"}},
        {"to": [{"ipBlock": {"cidr": "192.168.1.161/32"}}], "ports": [{"port": 22}]},
        {"to": [{"ipBlock": {"cidr": "192.168.1.179/32"}}], "ports": [{"port": 6443}]},
    ),
    # Selects no running pod: no links.
    policy(
        "prometheus",
        "nothing",
        {"matchLabels": {"app.kubernetes.io/name": "gone"}},
        {"to": [{"namespaceSelector": {}}]},
    ),
]


class NetKube(FakeKube):
    def __init__(self, policies=None, forbid=False, pods=None):
        super().__init__(pods=pods if pods is not None else PODS)
        self.policies, self.forbid = policies, forbid

    def networkpolicies(self):
        if self.forbid:
            raise RuntimeError("(403) Forbidden: networkpolicies.networking.k8s.io is forbidden")
        return self.policies


def os_handler(calls):
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        assert request.url.path.endswith("/_search")
        body = json.loads(request.content)
        filters = body["aggs"]["vhost"]["filters"]["filters"]
        counts = {"tasks.markcheli.com": 133, "server.ops.markcheli.com": 230}
        return httpx.Response(
            200,
            json={
                "_shards": {"failed": 0},
                "aggregations": {
                    "vhost": {"buckets": {h: {"doc_count": counts.get(h, 0)} for h in filters}}
                },
            },
        )

    return handler


def scene(kube=None, os_=None, calls=None):
    dash = make_dashboard(kube=kube or NetKube(POLICIES), prom=host_prom)
    s = DataSettings(history_db="")
    handler = os_ or os_handler(calls if calls is not None else [])
    return Scene3D(dash, OpenSearchSource(s, httpx.Client(transport=httpx.MockTransport(handler))))


# ------------------------------------------------------------------ pure parts


def test_selects_labels_and_expressions():
    labels = {"app": "a", "tier": "db"}
    assert selects({}, labels) and selects(None, labels)
    assert selects({"matchLabels": {"app": "a"}}, labels)
    assert not selects({"matchLabels": {"app": "b"}}, labels)
    assert selects(
        {"matchExpressions": [{"key": "app", "operator": "In", "values": ["a", "b"]}]}, labels
    )
    assert not selects(
        {"matchExpressions": [{"key": "tier", "operator": "NotIn", "values": ["db"]}]}, labels
    )
    assert selects({"matchExpressions": [{"key": "tier", "operator": "Exists"}]}, labels)
    assert not selects({"matchExpressions": [{"key": "x", "operator": "Exists"}]}, labels)
    assert selects({"matchExpressions": [{"key": "x", "operator": "DoesNotExist"}]}, labels)


def test_lan_targets_skip_the_node_and_the_internet():
    assert lan_target("192.168.1.161/32") == ("mac-mini", "Mac mini")
    assert lan_target("192.168.1.0/24") == ("lan", "Home network")
    assert lan_target("192.168.1.50/32") == ("lan-192.168.1.50", "192.168.1.50/32")
    assert lan_target("192.168.1.179/32") is None
    assert lan_target("10.43.0.1/32") is None
    assert lan_target("172.16.0.0/12") is None
    assert lan_target("nonsense") is None


def test_io_device_for_filesystems():
    assert io_device("/dev/mapper/ubuntu--vg-ubuntu--lv") == "dm-0"
    assert io_device("/dev/sdh1") == "sdh"
    assert io_device("/dev/md0") == "md0"
    assert io_device("/dev/nvme0n1p2") == "nvme0n1"
    assert io_device(None) is None


def test_policy_links_resolve_pods():
    links, lan = policy_links(POLICIES, PODS)
    got = {
        (x["kind"], x["from"]["namespace"], x["to"].get("lan") or x["to"]["namespace"]): x
        for x in links
    }
    assert set(got) == {
        ("app", "cookbook", "cookbook"),
        ("ns", "grafana", "prometheus"),
        ("lan", "imessage-mcp", "mac-mini"),
    }
    db = got[("app", "cookbook", "cookbook")]
    assert (
        db["from"]["uids"] == ["u-cb"]
        and db["to"]["uids"] == ["u-cbdb"]
        and db["ports"] == ["5432"]
    )
    assert db["from"]["internet"] is True and db["policies"] == ["cookbook/cookbook-app"]
    ns = got[("ns", "grafana", "prometheus")]
    assert (
        ns["to"]["whole"] is True
        and ns["to"]["uids"] == ["u-prom"]
        and ns["from"]["internet"] is False
    )
    assert lan == {"mac-mini": {"id": "mac-mini", "name": "Mac mini", "cidr": "192.168.1.161/32"}}


def test_policy_links_leave_out_finished_pods():
    done = labelled("cookbook-db-1", "cookbook", "u-cbdb", **{"cnpg.io/cluster": "cookbook-db"})
    done["status"]["phase"] = "Succeeded"
    links, _ = policy_links(POLICIES, [PODS[0], done])
    assert links == []


def test_snapshot_is_policies_only():
    snap = json.loads(SNAPSHOT.read_text())
    assert snap["_source"] and snap["items"]
    for item in snap["items"]:
        assert set(item) == {"metadata", "spec"}
        assert set(item["metadata"]) == {"namespace", "name"}
        assert set(item["spec"]) <= {"podSelector", "policyTypes", "egress"}


# ------------------------------------------------------------------ /api/host3d


def test_host3d_payload():
    body = scene().host3d()
    assert body["sources"]["live"]["available"] is True
    cpu = body["cpu"]
    assert cpu["cores"] == [0.1, 0.5, 1.0] and cpu["count"] == 3
    assert abs(cpu["busy"] - 1.6 / 3) < 1e-9 and cpu["temp_c"] == 58
    assert body["memory"] == {
        "total_bytes": 1000,
        "apps_bytes": 300,
        "cache_bytes": 300,
        "free_bytes": 400,
        "available_bytes": 700,
    }
    assert body["nic"]["rx_bytes_per_s"] == 170_000 and body["nic"]["tx_bytes_per_s"] == 50_000
    disks = {d["mount"]: d for d in body["disks"]}
    assert disks["/"]["device"] == "dm-0" and disks["/"]["write_bytes_per_s"] == 100
    assert disks["/data"]["device"] == "sdh" and disks["/data"]["read_bytes_per_s"] == 20
    assert disks["/storage"]["device"] == "md0" and disks["/storage"]["used_percent"] == 50
    assert body["raid"]["device"] == "md0" and body["raid"]["disks_active"] == 2
    assert body["ups"]["charge_percent"] == 100 and body["edac"] == {
        "correctable": 0,
        "uncorrectable": 0,
    }


def test_host3d_without_prometheus_degrades():
    def down(request):
        return httpx.Response(503)

    dash = make_dashboard(kube=NetKube(POLICIES), prom=down)
    body = Scene3D(dash, None).host3d()
    assert body["sources"]["live"]["available"] is False
    assert body["cpu"]["cores"] == [] and body["memory"] is None
    assert [d["mount"] for d in body["disks"]] == ["/", "/data", "/storage"]


def test_host3d_route():
    dash = make_dashboard(kube=NetKube(POLICIES), prom=host_prom)
    client = TestClient(create_app(dash))
    body = client.get("/api/host3d").json()
    assert len(body["cpu"]["cores"]) == 3


# ------------------------------------------------------------------ /api/net3d


def test_net3d_live_policies_and_measured_routes():
    calls = []
    body = scene(calls=calls).net3d()
    assert body["sources"]["policies"]["from"] == "live"
    assert body["routes_measured"] is True and body["pod_to_pod_flows"] is False
    routes = {r["host"]: r for r in body["routes"]}
    assert len(routes) == len(ROUTES)
    assert routes["tasks.markcheli.com"]["requests_per_min"] == 13.3
    assert routes["tasks.markcheli.com"]["namespace"] == "tasks"
    assert (
        routes["home.markcheli.com"]["lan"] == "home-assistant"
        and routes["home.markcheli.com"]["namespace"] is None
    )
    assert {d["id"] for d in body["lan"]} == {"mac-mini", "home-assistant"}
    assert len(body["links"]) == 3
    # One read-only _search per refresh; the phrase match is on the access log's host="..." field.
    assert len(calls) == 1
    q = json.loads(calls[0].content)
    assert q["aggs"]["vhost"]["filters"]["filters"]["tasks.markcheli.com"] == {
        "match_phrase": {"log": 'host="tasks.markcheli.com"'}
    }


def test_net3d_snapshot_when_rbac_forbids():
    body = scene(kube=NetKube(forbid=True, pods=PODS)).net3d()
    src = body["sources"]["policies"]
    assert src["from"] == "snapshot" and src["snapshot_date"] and src["available"] is True


def test_net3d_routes_configured_only_without_opensearch():
    def down(request):
        return httpx.Response(500)

    body = scene(os_=down).net3d()
    assert body["routes_measured"] is False
    assert body["sources"]["route_rates"]["available"] is False
    assert all(r["requests_per_min"] is None for r in body["routes"])
    assert len(body["links"]) == 3


def test_net3d_route():
    dash = make_dashboard(kube=NetKube(POLICIES), prom=host_prom)
    s = DataSettings(history_db="")
    os_ = OpenSearchSource(s, httpx.Client(transport=httpx.MockTransport(os_handler([]))))
    client = TestClient(create_app(dash, DataBoard(dash, settings=s, opensearch=os_)))
    body = client.get("/api/net3d").json()
    assert (
        body["edge_namespace"] == "edge"
        and body["routes_measured"] is True
        and len(body["links"]) == 3
    )


# ------------------------------------------------------------------ /api/logs3d


def logs_os(calls):
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(
            200,
            json={
                "_shards": {"failed": 0},
                "aggregations": {
                    "ns": {
                        "buckets": [
                            {
                                "key": "tasks",
                                "pod": {
                                    "buckets": [
                                        {
                                            "key": "tasks-api-7d9-abc",
                                            "doc_count": 300,
                                            "warnings": {"doc_count": 4},
                                            "errors": {"doc_count": 1},
                                        },
                                        {
                                            "key": "tasks-db-0",
                                            "doc_count": 15,
                                            "warnings": {"doc_count": 0},
                                            "errors": {"doc_count": 0},
                                        },
                                    ]
                                },
                            },
                            {
                                "key": "edge",
                                "pod": {"buckets": [{"key": "edge-1", "doc_count": 3}]},
                            },
                        ]
                    }
                },
            },
        )

    return handler


def test_logs3d_counts_per_pod_without_log_lines():
    calls = []
    body = scene(os_=logs_os(calls)).logs3d()
    assert body["measured"] is True and body["window_minutes"] == 15
    pods = {(p["namespace"], p["pod"]): p for p in body["pods"]}
    api = pods[("tasks", "tasks-api-7d9-abc")]
    assert (api["lines"], api["warnings"], api["errors"], api["lines_per_min"]) == (300, 4, 1, 20)
    # A bucket without the level sub-aggregations counts as none of either.
    assert pods[("edge", "edge-1")]["warnings"] == 0 and pods[("edge", "edge-1")]["errors"] == 0
    # Sorted by namespace then pod; counts only, never a log line.
    assert [p["namespace"] for p in body["pods"]] == ["edge", "tasks", "tasks"]
    assert set(api) == {"namespace", "pod", "lines", "warnings", "errors", "lines_per_min"}
    # One size-0 search on the pods' index: k8s_namespace -> k8s_pod terms, the last 15 minutes.
    assert len(calls) == 1 and calls[0].url.path.startswith("/logs-homelab-*")
    q = json.loads(calls[0].content)
    assert q["size"] == 0
    assert q["aggs"]["ns"]["terms"]["field"] == "k8s_namespace"
    assert q["aggs"]["ns"]["aggs"]["pod"]["terms"]["field"] == "k8s_pod"
    assert {"range": {"@timestamp": {"gte": "now-15m"}}} in q["query"]["bool"]["filter"]


def test_logs3d_is_cached():
    calls = []
    s = scene(os_=logs_os(calls))
    s.logs3d()
    s.logs3d()
    assert len(calls) == 1


def test_logs3d_without_opensearch_hides_the_exception():
    def down(request):
        return httpx.Response(500, text="secret internals")

    body = scene(os_=down).logs3d()
    assert body["measured"] is False and body["pods"] == []
    assert body["source"]["available"] is False
    assert body["source"]["error"] == "OpenSearch did not answer"


def test_logs3d_route_is_public():
    dash = make_dashboard(kube=NetKube(POLICIES), prom=host_prom)
    s = DataSettings(history_db="")
    os_ = OpenSearchSource(s, httpx.Client(transport=httpx.MockTransport(logs_os([]))))
    client = TestClient(create_app(dash, DataBoard(dash, settings=s, opensearch=os_)))
    r = client.get("/api/logs3d")
    assert r.status_code == 200 and len(r.json()["pods"]) == 3
