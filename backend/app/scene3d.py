"""Data for the 3D map's host and network layers (frontend utils/map3dHost.ts, map3dNetwork.ts).

/api/host3d  the R630 itself: per-core CPU busy, the memory split (apps / cache+buffers / free),
             host NIC rx/tx, disk I/O per device, the three filesystems, RAID md0, the UPS and ECC
             (EDAC) errors. node-exporter and cAdvisor through Prometheus; cached ~10 s.
/api/net3d   who may talk to whom, and how much traffic the edge proxies:
             - routes: every vhost the edge nginx serves and the namespace (or LAN device) behind
               it, as configured in homelab-k8s apps/edge/conf.d, with MEASURED requests per minute
               from the edge's access log in OpenSearch (the last 10 minutes). The log line carries
               host="..."; the ingest pipeline doesn't parse it into a field for k8s pods, so each
               vhost is a phrase match on the raw line.
             - links: the egress rules of the cluster's NetworkPolicies, resolved to the pods they
               select: an app to its own database, one namespace to another, a pod to a LAN device.
               These are ALLOWED routes, not measured traffic: there is no pod-to-pod flow data on
               this cluster (no Hubble, no conntrack exporter). Read live when the ServiceAccount
               may list NetworkPolicies, else from the snapshot in netpol_snapshot.json.
             Cached ~60 s.
/api/logs3d  how much each pod logged in the last 15 minutes, for the antennas on the 3D map's
             buildings: per pod (namespace + name) the line count and how many of those lines were
             warnings or errors. Counts only, never a log line. One OpenSearch terms aggregation
             on k8s_namespace / k8s_pod (keyword fields since the Dec 2026 indices), cached ~60 s.
All read only (Prometheus queries, OpenSearch _search, Kubernetes list).
"""

import ipaddress
import json
import re
from pathlib import Path
from typing import Any

from .cache import SourceCache
from .dashboard import MOUNTS, Dashboard
from .data import ERROR_LEVELS, WARN_LEVELS

# The edge nginx's vhosts and what each proxies to: a namespace on the map, or a LAN device. From
# homelab-k8s apps/edge/conf.d (production.conf, server-site.conf, public-mcp-connectors.conf) on
# 2026-12-09; redirect-only names (markcheli.com, the :80 servers) are left out.
EDGE_NAMESPACE = "edge"
ROUTES: list[tuple[str, str]] = [
    ("www.markcheli.com", "personal-website"),
    ("flask.markcheli.com", "flask-api"),
    ("cookbook.markcheli.com", "cookbook"),
    ("cookbook-demo.markcheli.com", "cookbook-demo"),
    ("home.markcheli.com", "lan:home-assistant"),
    ("videos.markcheli.com", "plex"),
    ("money.markcheli.com", "tallied"),
    ("money-demo.markcheli.com", "tallied-demo"),
    ("status.markcheli.com", "uptime-kuma"),
    ("ntfy.markcheli.com", "ntfy"),
    ("tasks.markcheli.com", "tasks"),
    ("tasks-demo.markcheli.com", "tasks-demo"),
    ("knowledge.markcheli.com", "knowledge"),
    ("knowledge-demo.markcheli.com", "knowledge-demo"),
    ("files.markcheli.com", "seafile"),
    ("mcp.markcheli.com", "mcp-directory"),
    ("server.markcheli.com", "server-site"),
    ("control.markcheli.com", "control-page"),
    ("imessage.markcheli.com", "imessage-mcp"),
    ("dispatch.markcheli.com", "session-dispatch"),
    ("logs.ops.markcheli.com", "opensearch-dashboards"),
    ("opensearch.ops.markcheli.com", "opensearch"),
    ("dashboard.ops.markcheli.com", "grafana"),
    ("prometheus.ops.markcheli.com", "prometheus"),
    ("openclaw.ops.markcheli.com", "openclaw"),
    ("report.ops.markcheli.com", "daily-report"),
    ("energy.ops.markcheli.com", "energy-monitor"),
    ("server.ops.markcheli.com", "control-page"),
    ("argocd.ops.markcheli.com", "argocd"),
    ("deptrack.ops.markcheli.com", "deptrack"),
    ("memory.ops.markcheli.com", "basic-memory"),
]
RATE_WINDOW_MIN = 10
# The building antennas (/api/logs3d): lines per pod over this window, Kubernetes pods' logs only.
LOG_WINDOW_MIN = 15
LOG_INDEX = "logs-homelab-*"
LOG_BUCKETS = 300

# LAN devices that NetworkPolicies (or a route) name by address. The node itself (kubelet,
# NodePorts), the service and pod networks and DNS are plumbing, not drawn.
LAN_DEVICES: dict[str, tuple[str, str]] = {
    "192.168.1.161/32": ("mac-mini", "Mac mini"),
    "192.168.1.108/32": ("gateway", "UniFi gateway"),
    "192.168.1.121/32": ("home-assistant", "Home Assistant"),
    "192.168.1.147/32": ("printer", "Thermal printer"),
    "192.168.1.0/24": ("lan", "Home network"),
}
NODE_IP = "192.168.1.179"
LAN_NET = ipaddress.ip_network("192.168.1.0/24")
SNAPSHOT = Path(__file__).with_name("netpol_snapshot.json")
# Filesystem device -> the block device node-exporter counts I/O for; / is the one LVM volume.
PARTITION = re.compile(r"^(sd[a-z]+|nvme\d+n\d+)p?\d+$")


def _f(r: dict) -> float | None:
    try:
        return float(r["value"][1])
    except (KeyError, IndexError, TypeError, ValueError):
        return None


def io_device(fs_device: str | None) -> str | None:
    if not fs_device:
        return None
    if fs_device.startswith("/dev/mapper/"):
        return "dm-0"
    name = fs_device.removeprefix("/dev/")
    m = PARTITION.match(name)
    return m.group(1) if m else name


# ------------------------------------------------------------------ NetworkPolicy -> links


def selects(selector: dict | None, labels: dict) -> bool:
    """A Kubernetes label selector against a pod's labels ({} selects everything)."""
    selector = selector or {}
    for k, v in (selector.get("matchLabels") or {}).items():
        if labels.get(k) != v:
            return False
    for e in selector.get("matchExpressions") or []:
        key, op, values = e.get("key"), e.get("operator"), e.get("values") or []
        has = key in labels
        if op == "In" and labels.get(key) not in values:
            return False
        if op == "NotIn" and has and labels.get(key) in values:
            return False
        if op == "Exists" and not has:
            return False
        if op == "DoesNotExist" and has:
            return False
    return True


def _ns_names(selector: dict | None, namespaces: list[str]) -> list[str]:
    """Namespaces a namespaceSelector picks, by the kubernetes.io/metadata.name label."""
    return [ns for ns in namespaces if selects(selector, {"kubernetes.io/metadata.name": ns})]


def lan_target(cidr: str) -> tuple[str, str] | None:
    """A LAN device (id, name) for an ipBlock; None for the node, the internet, cluster networks."""
    if cidr in LAN_DEVICES:
        return LAN_DEVICES[cidr]
    try:
        net = ipaddress.ip_network(cidr, strict=False)
    except ValueError:
        return None
    if net.version != 4 or not net.subnet_of(LAN_NET):
        return None
    if net.prefixlen == 32 and ipaddress.ip_address(NODE_IP) in net:
        return None
    return (f"lan-{net.network_address}", str(net))


def policy_links(policies: list[dict], pods: list[dict]) -> tuple[list[dict], dict[str, dict]]:
    """Egress rules as links between pods (by UID), namespaces and LAN devices.

    Returns (links, lan devices by id). A link is {kind, from: {namespace, uids}, to: {namespace,
    uids, whole} or {lan}, ports, policies}; kind is "app" inside one namespace, "ns" across
    namespaces, "lan" to a device. `internet: true` on a source when a rule allows 0.0.0.0/0. DNS
    (kube-system) and the node are skipped.
    """
    live = [
        p
        for p in pods
        if (p.get("status") or {}).get("phase") in ("Running", "Pending")
        and p.get("metadata", {}).get("uid")
    ]
    by_ns: dict[str, list[dict]] = {}
    for p in live:
        by_ns.setdefault(p["metadata"]["namespace"], []).append(p)
    namespaces = sorted(by_ns)

    def uids(ns: str, selector: dict | None) -> list[str]:
        return sorted(
            p["metadata"]["uid"]
            for p in by_ns.get(ns, [])
            if selects(selector, p["metadata"].get("labels") or {})
        )

    links: dict[tuple, dict] = {}
    lan: dict[str, dict] = {}
    internet: set[str] = set()
    for pol in policies:
        meta, spec = pol.get("metadata") or {}, pol.get("spec") or {}
        ns = meta.get("namespace")
        src = uids(ns, spec.get("podSelector"))
        if not src:
            continue
        for rule in spec.get("egress") or []:
            ports = sorted(
                {str(p.get("port")) for p in rule.get("ports") or [] if p.get("port") is not None}
            )
            for peer in rule.get("to") or []:
                targets: list[tuple[str, dict]] = []
                if "ipBlock" in peer:
                    cidr = peer["ipBlock"].get("cidr", "")
                    if cidr in ("0.0.0.0/0", "::/0"):
                        internet.add(ns)
                        continue
                    dev = lan_target(cidr)
                    if dev:
                        lan[dev[0]] = {"id": dev[0], "name": dev[1], "cidr": cidr}
                        targets.append(("lan", {"lan": dev[0]}))
                else:
                    if "namespaceSelector" in peer:
                        to_ns = _ns_names(peer["namespaceSelector"], namespaces)
                    else:
                        to_ns = [ns]
                    for t in to_ns:
                        if t == "kube-system":
                            continue
                        dst = uids(t, peer.get("podSelector"))
                        if not dst:
                            continue
                        if t == ns and set(dst) == set(src):
                            continue
                        # A whole namespace is drawn to its centre; a podSelector to those pods.
                        whole = "podSelector" not in peer
                        targets.append(
                            (
                                "app" if t == ns else "ns",
                                {"namespace": t, "uids": dst, "whole": whole},
                            )
                        )
                for kind, to in targets:
                    key = (
                        ns,
                        tuple(src),
                        kind,
                        to.get("lan") or (to["namespace"], tuple(to["uids"])),
                    )
                    link = links.setdefault(
                        key,
                        {
                            "kind": kind,
                            "from": {"namespace": ns, "uids": src},
                            "to": to,
                            "ports": [],
                            "policies": [],
                        },
                    )
                    link["ports"] = sorted(set(link["ports"]) | set(ports))
                    name = f"{ns}/{meta.get('name')}"
                    if name not in link["policies"]:
                        link["policies"].append(name)
    out = sorted(
        links.values(), key=lambda link: (link["kind"], link["from"]["namespace"], str(link["to"]))
    )
    for link in out:
        link["from"]["internet"] = link["from"]["namespace"] in internet
    return out, lan


# ------------------------------------------------------------------ the board


class Scene3D:
    def __init__(
        self,
        dashboard: Dashboard,
        opensearch: Any,
        host_ttl: float | None = None,
        net_ttl: float = 60,
        log_ttl: float = 60,
    ) -> None:
        self.dash = dashboard
        self.prom = dashboard.prom
        self.os = opensearch
        self.host_cache = SourceCache(
            host_ttl if host_ttl is not None else dashboard.settings.map_cache_ttl
        )
        self.net_cache = SourceCache(net_ttl)
        self.log_cache = SourceCache(log_ttl)

    # ------------------------------------------------------------ host

    def _query_live(self) -> dict:
        p = self.prom
        cores = []
        for r in p.query('1 - rate(node_cpu_seconds_total{mode="idle"}[1m])'):
            cpu = r["metric"].get("cpu", "")
            v = _f(r)
            if cpu.isdigit() and v is not None:
                cores.append((int(cpu), max(0.0, min(1.0, v))))
        cores.sort()
        names = "MemTotal|MemFree|MemAvailable|Buffers|Cached|SReclaimable"
        mem = {}
        for r in p.query(f'{{__name__=~"node_memory_({names})_bytes"}}'):
            name = r["metric"].get("__name__", "")
            mem[name.removeprefix("node_memory_").removesuffix("_bytes")] = _f(r)
        total, free = mem.get("MemTotal"), mem.get("MemFree")
        cache = sum(mem.get(k) or 0 for k in ("Buffers", "Cached", "SReclaimable"))
        memory = None
        if total and free is not None:
            memory = {
                "total_bytes": total,
                "apps_bytes": max(0.0, total - free - cache),
                "cache_bytes": cache,
                "free_bytes": free,
                "available_bytes": mem.get("MemAvailable"),
            }
        # node-exporter runs in the pod network, so the host NIC is cAdvisor's root cgroup
        # (eno* = the LAN ports; eno1 is the one in use).
        nic = {
            "interface": "eno*",
            "rx_bytes_per_s": p.scalar(
                'sum(rate(container_network_receive_bytes_total{id="/",interface=~"eno.*"}[2m]))'
            ),
            "tx_bytes_per_s": p.scalar(
                'sum(rate(container_network_transmit_bytes_total{id="/",interface=~"eno.*"}[2m]))'
            ),
        }
        io: dict[str, dict] = {}
        for key, metric in (
            ("read_bytes_per_s", "read_bytes"),
            ("write_bytes_per_s", "written_bytes"),
        ):
            for r in p.query(f"sum by (device) (rate(node_disk_{metric}_total[1m]))"):
                io.setdefault(r["metric"].get("device", ""), {})[key] = _f(r)
        devices = {
            r["metric"].get("mountpoint"): r["metric"].get("device")
            for r in p.query('node_filesystem_size_bytes{fstype!~"tmpfs|vfat|cifs"}')
        }
        temp = p.scalar('max(node_thermal_zone_temp{type="x86_pkg_temp"})')
        return {
            "cores": [v for _, v in cores],
            "cpu_busy": sum(v for _, v in cores) / len(cores) if cores else None,
            "memory": memory,
            "nic": nic,
            "disk_io": io,
            "fs_devices": devices,
            "cpu_temp_c": temp,
        }

    def host3d(self) -> dict:
        live = self.host_cache.get("scene.host", self._query_live)
        slow = self.dash._host_raw()
        d, h = live.data or {}, slow.data or {}
        io, devs = d.get("disk_io") or {}, d.get("fs_devices") or {}
        disks = []
        for fs in h.get("filesystems") or [{"mount": m} for m in MOUNTS]:
            dev = io_device(devs.get(fs.get("mount")))
            rates = io.get(dev or "", {})
            disks.append(
                {
                    **fs,
                    "device": dev,
                    "read_bytes_per_s": rates.get("read_bytes_per_s"),
                    "write_bytes_per_s": rates.get("write_bytes_per_s"),
                }
            )
        raid = (h.get("raid") or [None])[0]
        return {
            "sources": {"live": live.meta(), "host": slow.meta()},
            "cpu": {
                "count": len(d.get("cores") or []) or h.get("cpu_count"),
                "cores": d.get("cores") or [],
                "busy": d.get("cpu_busy"),
                "temp_c": d.get("cpu_temp_c"),
                "load1": h.get("load1"),
            },
            "memory": d.get("memory"),
            "nic": d.get("nic"),
            "disks": disks,
            "raid": raid,
            "ups": h.get("ups"),
            "edac": h.get("edac"),
            "uptime_seconds": h.get("uptime_seconds"),
        }

    # ------------------------------------------------------------ network

    def _policies(self) -> dict:
        kube = self.dash.kube
        try:
            items = kube.networkpolicies()
            return {"items": items, "from": "live"}
        except Exception as exc:  # noqa: BLE001 - forbidden (no RBAC yet) or no API: the snapshot
            snap = json.loads(SNAPSHOT.read_text())
            first = str(exc).splitlines()[0][:160] if str(exc) else ""
            return {
                "items": snap["items"],
                "from": "snapshot",
                "snapshot_date": snap.get("_generated"),
                "live_error": f"{type(exc).__name__}: {first}",
            }

    def _query_route_rates(self) -> dict[str, float]:
        filters = {host: {"match_phrase": {"log": f'host="{host}"'}} for host, _ in ROUTES}
        body = {
            "size": 0,
            "query": {
                "bool": {
                    "filter": [
                        {"range": {"@timestamp": {"gte": f"now-{RATE_WINDOW_MIN}m"}}},
                        {"term": {"k8s_namespace": EDGE_NAMESPACE}},
                    ]
                }
            },
            "aggs": {"vhost": {"filters": {"filters": filters}}},
        }
        out = self.os.search(body)
        buckets = ((out.get("aggregations") or {}).get("vhost") or {}).get("buckets") or {}
        return {host: (b.get("doc_count") or 0) / RATE_WINDOW_MIN for host, b in buckets.items()}

    def net3d(self) -> dict:
        pol = self.net_cache.get("scene.policies", self._policies)
        rates = self.net_cache.get("scene.routes", self._query_route_rates)
        pods = self.dash._map_pods_raw()
        links, lan = policy_links((pol.data or {}).get("items") or [], pods.data or [])
        measured = rates.data is not None
        routes = []
        for host, target in ROUTES:
            is_lan = target.startswith("lan:")
            if is_lan:
                dev = target[4:]
                name = next((n for i, n in LAN_DEVICES.values() if i == dev), dev)
                lan.setdefault(dev, {"id": dev, "name": name, "cidr": None})
            routes.append(
                {
                    "host": host,
                    "namespace": None if is_lan else target,
                    "lan": target[4:] if is_lan else None,
                    "requests_per_min": (rates.data or {}).get(host) if measured else None,
                }
            )
        meta = pol.meta()
        if pol.data:
            meta["from"] = pol.data["from"]
            if pol.data.get("snapshot_date"):
                meta["snapshot_date"] = pol.data["snapshot_date"]
        return {
            "sources": {"policies": meta, "route_rates": rates.meta(), "pods": pods.meta()},
            "edge_namespace": EDGE_NAMESPACE,
            "rate_window_minutes": RATE_WINDOW_MIN,
            "routes_measured": measured,
            "routes": routes,
            "links": links,
            "lan": sorted(lan.values(), key=lambda d: d["id"]),
            "pod_to_pod_flows": False,
        }

    # ------------------------------------------------------------ logs per pod

    def _query_pod_logs(self) -> list[dict]:
        level = {
            "warnings": {"filter": {"terms": {"level": WARN_LEVELS}}},
            "errors": {"filter": {"terms": {"level": ERROR_LEVELS}}},
        }
        body = {
            "size": 0,
            "track_total_hits": False,
            "query": {
                "bool": {
                    "filter": [
                        {"range": {"@timestamp": {"gte": f"now-{LOG_WINDOW_MIN}m"}}},
                        {"exists": {"field": "k8s_pod"}},
                    ]
                }
            },
            "aggs": {
                "ns": {
                    "terms": {"field": "k8s_namespace", "size": LOG_BUCKETS},
                    "aggs": {
                        "pod": {
                            "terms": {"field": "k8s_pod", "size": LOG_BUCKETS},
                            "aggs": level,
                        }
                    },
                }
            },
        }
        out = self.os.search(body, index=LOG_INDEX)
        rows = []
        for ns in ((out.get("aggregations") or {}).get("ns") or {}).get("buckets") or []:
            for p in (ns.get("pod") or {}).get("buckets") or []:
                rows.append(
                    {
                        "namespace": ns.get("key"),
                        "pod": p.get("key"),
                        "lines": p.get("doc_count") or 0,
                        "warnings": (p.get("warnings") or {}).get("doc_count") or 0,
                        "errors": (p.get("errors") or {}).get("doc_count") or 0,
                    }
                )
        return rows

    def logs3d(self) -> dict:
        res = self.log_cache.get("scene.pod_logs", self._query_pod_logs)
        rows = res.data or []
        # Public: say the source failed, not the exception text (that stays in the log).
        meta = res.meta()
        if meta["error"]:
            meta["error"] = "OpenSearch did not answer"
        return {
            "source": meta,
            "window_minutes": LOG_WINDOW_MIN,
            "measured": res.data is not None,
            "pods": [
                {**r, "lines_per_min": round(r["lines"] / LOG_WINDOW_MIN, 2)}
                for r in sorted(rows, key=lambda r: (r["namespace"], r["pod"]))
            ],
        }
