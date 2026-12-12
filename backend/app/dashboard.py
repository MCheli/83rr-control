"""Combines the sources (through the cache) into the API payloads."""

import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from . import views
from .cache import Result, SourceCache
from .config import Settings
from .sources import KubeSource, NtfySource, PrometheusSource

MOUNTS = ["/", "/data", "/storage"]
POD_SLICE = 'id=~".*kubepods.*-pod[0-9a-f_]+\\\\.slice"'
NET_FILTER = 'pod!="",interface!~"lo|veth.*|cni.*|flannel.*"'

# Read-only links out. LAN-only tools go through the edge nginx's *.ops names,
# which the LAN can reach (their NodePorts refuse LAN devices); Argo CD has no
# ops name, so its NodePort is used directly.
LINKS = [
    {
        "name": "Argo CD",
        "url": "https://192.168.1.179:30443",
        "what": "GitOps sync for every app",
    },
    {
        "name": "Grafana",
        "url": "https://dashboard.ops.markcheli.com",
        "what": "Metrics dashboards and alert rules",
    },
    {
        "name": "Prometheus",
        "url": "https://prometheus.ops.markcheli.com",
        "what": "Raw metrics and queries",
    },
    {
        "name": "OpenSearch Dashboards",
        "url": "https://logs.ops.markcheli.com",
        "what": "Logs from every container and pod",
    },
    {
        "name": "Uptime Kuma",
        "url": "https://status.markcheli.com",
        "what": "Public status page and probes",
    },
    {
        "name": "Dependency-Track",
        "url": "https://deptrack.ops.markcheli.com",
        "what": "CVE findings for running images",
    },
    {
        "name": "ntfy",
        "url": "https://ntfy.markcheli.com",
        "what": "Alert push notifications (topic homelab)",
    },
]


def _now() -> datetime:
    return datetime.now(UTC)


class Dashboard:
    def __init__(
        self,
        settings: Settings,
        kube: KubeSource | None = None,
        prom: PrometheusSource | None = None,
        ntfy: NtfySource | None = None,
        cache: SourceCache | None = None,
        now: Callable[[], datetime] = _now,
        map_cache: SourceCache | None = None,
    ) -> None:
        self.settings = settings
        self.kube = kube or KubeSource()
        self.prom = prom or PrometheusSource(settings)
        self.ntfy = ntfy or NtfySource(settings)
        self.cache = cache or SourceCache(settings.cache_ttl)
        self.map_cache = map_cache or SourceCache(settings.map_cache_ttl)
        self.now = now

    # ------------------------------------------------------------ raw, cached

    def _apps_raw(self) -> Result:
        return self.cache.get("k8s.applications", self.kube.applications)

    def _pods_raw(self) -> Result:
        return self.cache.get("k8s.pods", self.kube.pods)

    def _nodes_raw(self) -> Result:
        return self.cache.get("k8s.nodes", self.kube.nodes)

    def _events_raw(self) -> Result:
        return self.cache.get("k8s.events", self.kube.warning_events)

    def _host_raw(self) -> Result:
        return self.cache.get("prometheus.host", self._query_host)

    def _pod_usage_raw(self) -> Result:
        return self.cache.get("prometheus.pods", self._query_pod_usage)

    def _alerts_raw(self) -> Result:
        return self.cache.get("ntfy.alerts", self.ntfy.messages)

    def _map_pods_raw(self) -> Result:
        return self.map_cache.get("map.pods", self.kube.pods)

    def _map_replicasets_raw(self) -> Result:
        return self.map_cache.get("map.replicasets", self.kube.replicasets)

    def _map_usage_raw(self) -> Result:
        return self.map_cache.get("map.usage", self._query_map_usage)

    def _boot_raw(self) -> Result:
        return self.cache.get("prometheus.boot", self._query_boot)

    def _boot_at(self) -> datetime | None:
        """When the node last booted, or None without Prometheus (restarts then count as before)."""
        return self._boot_raw().data

    # ------------------------------------------------------------ Prometheus

    def _query_host(self) -> dict:
        p = self.prom
        # The first query proves Prometheus answers at all; it raises if not.
        cpu_count = p.scalar('count(node_cpu_seconds_total{mode="idle"})')
        out: dict[str, Any] = {
            "cpu_count": int(cpu_count) if cpu_count else None,
            "cpu_percent": p.scalar(
                '100 * (1 - avg(rate(node_cpu_seconds_total{mode="idle"}[5m])))'
            ),
            "load1": p.scalar("node_load1"),
            "load5": p.scalar("node_load5"),
            "load15": p.scalar("node_load15"),
            "memory_total_bytes": p.scalar("node_memory_MemTotal_bytes"),
            "memory_available_bytes": p.scalar("node_memory_MemAvailable_bytes"),
            "uptime_seconds": p.scalar("time() - node_boot_time_seconds"),
        }
        total, avail = out["memory_total_bytes"], out["memory_available_bytes"]
        out["memory_percent"] = 100 * (1 - avail / total) if total and avail is not None else None

        sizes = {
            r["metric"].get("mountpoint"): float(r["value"][1])
            for r in p.query('node_filesystem_size_bytes{fstype!~"tmpfs|vfat|cifs"}')
        }
        avails = {
            r["metric"].get("mountpoint"): float(r["value"][1])
            for r in p.query('node_filesystem_avail_bytes{fstype!~"tmpfs|vfat|cifs"}')
        }
        out["filesystems"] = [
            {
                "mount": m,
                "size_bytes": sizes.get(m),
                "avail_bytes": avails.get(m),
                "used_percent": 100 * (1 - avails[m] / sizes[m])
                if sizes.get(m) and m in avails
                else None,
            }
            for m in MOUNTS
        ]

        ups_up = p.scalar("homelab_ups_up")
        out["ups"] = (
            {
                "up": ups_up == 1,
                "on_battery": p.scalar("homelab_ups_on_battery") == 1,
                "low_battery": p.scalar("homelab_ups_low_battery") == 1,
                "charge_percent": p.scalar("homelab_ups_battery_charge_percent"),
                "runtime_seconds": p.scalar("homelab_ups_battery_runtime_seconds"),
                "load_percent": p.scalar("homelab_ups_load_percent"),
            }
            if ups_up is not None
            else None
        )

        raid = []
        for r in p.query("node_md_disks_required"):
            dev = r["metric"].get("device")
            raid.append(
                {
                    "device": dev,
                    "disks_required": float(r["value"][1]),
                    "disks_active": p.scalar(f'node_md_disks{{device="{dev}",state="active"}}'),
                    "disks_failed": p.scalar(f'node_md_disks{{device="{dev}",state="failed"}}'),
                    "state": next(
                        (
                            s["metric"].get("state")
                            for s in p.query(f'node_md_state{{device="{dev}"}} == 1')
                        ),
                        None,
                    ),
                }
            )
        out["raid"] = raid or None

        ce = p.scalar("sum(node_edac_correctable_errors_total)")
        ue = p.scalar("sum(node_edac_uncorrectable_errors_total)")
        out["edac"] = (
            {"correctable": ce, "uncorrectable": ue} if ce is not None or ue is not None else None
        )
        return out

    def _query_boot(self) -> datetime | None:
        # The node's Ready condition doesn't change on a quick reboot (the Dec 9 one kept its
        # Dec 7 lastTransitionTime), so the kernel's boot time from node-exporter is used. One
        # node: the latest boot of any node-exporter series.
        ts = self.prom.scalar("max(node_boot_time_seconds)")
        return datetime.fromtimestamp(ts, tz=UTC) if ts else None

    def _query_pod_usage(self) -> dict[str, dict]:
        """Per-pod CPU (cores) and working-set memory by pod UID, from cAdvisor."""
        cpu = self.prom.query(f"rate(container_cpu_usage_seconds_total{{{POD_SLICE}}}[5m])")
        mem = self.prom.query(f"container_memory_working_set_bytes{{{POD_SLICE}}}")
        usage: dict[str, dict] = {}
        for series, key in ((cpu, "cpu_cores"), (mem, "memory_bytes")):
            for r in series:
                uid = views.pod_uid_from_cgroup(r["metric"].get("id", ""))
                if uid:
                    usage.setdefault(uid, {})[key] = float(r["value"][1])
        return usage

    def _query_map_usage(self) -> dict:
        """Map metrics: CPU and memory by pod UID, network by (namespace, pod).

        Rates are over 2m so the map follows changes within a refresh or two.
        Network counters sit on the pod's sandbox container, so they are summed
        per pod label; loopback and the node's bridge/veth ends are left out.
        """
        cpu = self.prom.query(f"rate(container_cpu_usage_seconds_total{{{POD_SLICE}}}[2m])")
        mem = self.prom.query(f"container_memory_working_set_bytes{{{POD_SLICE}}}")
        by_uid: dict[str, dict] = {}
        for series, key in ((cpu, "cpu_cores"), (mem, "memory_bytes")):
            for r in series:
                uid = views.pod_uid_from_cgroup(r["metric"].get("id", ""))
                if uid:
                    by_uid.setdefault(uid, {})[key] = float(r["value"][1])
        network: dict[tuple[str, str], dict] = {}
        for direction in ("receive", "transmit"):
            series = self.prom.query(
                f"sum by (namespace, pod) (rate(container_network_{direction}_bytes_total"
                f"{{{NET_FILTER}}}[2m]))"
            )
            for r in series:
                m = r["metric"]
                key = (m.get("namespace", ""), m.get("pod", ""))
                network.setdefault(key, {})["rx" if direction == "receive" else "tx"] = float(
                    r["value"][1]
                )
        return {"by_uid": by_uid, "network": network}

    # ------------------------------------------------------------ views

    def _pods(self) -> tuple[list[dict] | None, Result]:
        raw = self._pods_raw()
        if raw.data is None:
            return None, raw
        now = self.now()
        boot_at = self._boot_at()
        pods = [views.pod_view(p, now, boot_at) for p in raw.data]
        usage = self._pod_usage_raw()
        if usage.data:
            for pod in pods:
                u = usage.data.get(pod["uid"])
                if u:
                    pod["cpu_cores"] = u.get("cpu_cores")
                    pod["memory_bytes"] = u.get("memory_bytes")
        return pods, raw

    def apps(self) -> dict:
        raw = self._apps_raw()
        pods, _ = self._pods()
        apps = [views.app_view(a, pods) for a in raw.data or []]
        apps.sort(key=lambda a: a["name"] or "")
        return {"source": raw.meta(), "apps": apps}

    def applications(self) -> list[dict] | None:
        """The raw Argo CD Application objects (cached), or None when the API can't be read."""
        return self._apps_raw().data

    def deploys(self) -> dict:
        raw = self._apps_raw()
        return {"source": raw.meta(), "deploys": views.deploys_view(raw.data or [])}

    def workloads(self) -> dict:
        pods, pods_raw = self._pods()
        nodes_raw = self._nodes_raw()
        events_raw = self._events_raw()
        usage = self._pod_usage_raw()
        namespaces: dict[str, list[dict]] = {}
        for pod in pods or []:
            namespaces.setdefault(pod["namespace"], []).append(pod)
        return {
            "sources": {
                "pods": pods_raw.meta(),
                "nodes": nodes_raw.meta(),
                "events": events_raw.meta(),
                "pod_metrics": usage.meta(),
            },
            "pod_metrics_available": bool(usage.data),
            "namespaces": [
                {"name": ns, "pods": sorted(ps, key=lambda p: p["name"])}
                for ns, ps in sorted(namespaces.items())
            ],
            "nodes": [views.node_view(n) for n in nodes_raw.data or []],
            "events": views.events_view(events_raw.data or []),
        }

    def host(self) -> dict:
        raw = self._host_raw()
        pods, _ = self._pods()
        top = []
        if pods:
            measured = [p for p in pods if p["memory_bytes"] is not None]
            measured.sort(key=lambda p: p["memory_bytes"], reverse=True)
            top = [
                {
                    "namespace": p["namespace"],
                    "name": p["name"],
                    "cpu_cores": p["cpu_cores"],
                    "memory_bytes": p["memory_bytes"],
                }
                for p in measured[:15]
            ]
        return {"source": raw.meta(), "host": raw.data, "top_pods": top}

    def alerts(self) -> dict:
        if not self.ntfy.configured:
            return {
                "source": {
                    "available": False,
                    "stale": False,
                    "error": "not connected: no ntfy read token configured",
                    "fetched_at": None,
                },
                "alerts": [],
                "window": self.settings.ntfy_since,
            }
        raw = self._alerts_raw()
        alerts = [views.alert_view(m) for m in raw.data or []]
        alerts.sort(key=lambda a: a["epoch"] or 0, reverse=True)
        return {"source": raw.meta(), "alerts": alerts, "window": self.settings.ntfy_since}

    def links(self) -> dict:
        return {"links": LINKS}

    def map(self) -> dict:
        """One entry per pod, grouped by namespace, for the honeycomb map."""
        pods_raw = self._map_pods_raw()
        rs_raw = self._map_replicasets_raw()
        apps_raw = self._apps_raw()
        usage_raw = self._map_usage_raw()
        now = self.now()
        boot_at = self._boot_at()
        index = views.AppIndex(apps_raw.data or [])
        rs = views.replicaset_index(rs_raw.data or [])
        usage = usage_raw.data or {}
        by_uid, network = usage.get("by_uid") or {}, usage.get("network") or {}

        namespaces: dict[str, list[dict]] = {}
        for pod in pods_raw.data or []:
            tile = views.map_pod_view(pod, now, index, rs, by_uid, network, boot_at)
            namespaces.setdefault(tile["namespace"], []).append(tile)

        def total(key: str) -> float:
            return sum(t[key] or 0 for ts in namespaces.values() for t in ts)

        return {
            "generated_at": views.iso(now),
            "sources": {
                "pods": pods_raw.meta(),
                "replicasets": rs_raw.meta(),
                "applications": apps_raw.meta(),
                "metrics": usage_raw.meta(),
            },
            "metrics_available": bool(by_uid),
            "network_available": bool(network),
            "node_boot_at": views.iso(boot_at),
            "boot_settle_seconds": views.BOOT_SETTLE_SECONDS,
            "argocd_base": views.ARGOCD_APP_URL.format(""),
            "grafana_url": "https://dashboard.ops.markcheli.com",
            "totals": {
                "pods": sum(len(ts) for ts in namespaces.values()),
                "memory_bytes": total("memory_bytes"),
                "cpu_cores": total("cpu_cores"),
            },
            "namespaces": [
                {
                    "name": ns,
                    "apps": sorted({t["app"] for t in ts}),
                    "memory_bytes": sum(t["memory_bytes"] or 0 for t in ts),
                    "cpu_cores": sum(t["cpu_cores"] or 0 for t in ts),
                    "pods": sorted(ts, key=lambda t: (t["app"], t["name"])),
                }
                for ns, ts in sorted(namespaces.items())
            ],
        }

    def summary(self) -> dict:
        apps = self.apps()
        alerts = self.alerts()
        host = self.host()
        pods, pods_raw = self._pods()

        app_list = apps["apps"]
        cutoff = time.time() - 24 * 3600
        recent = [a for a in alerts["alerts"] if (a["epoch"] or 0) >= cutoff]
        h = host["host"] or {}
        disks = [f for f in h.get("filesystems") or [] if f.get("used_percent") is not None]
        live_pods = [p for p in pods or [] if p["phase"] != "Succeeded"]
        return {
            "generated_at": views.iso(self.now()),
            "apps": {
                "available": apps["source"]["available"],
                "total": len(app_list),
                "synced": sum(1 for a in app_list if a["sync"] == "Synced"),
                "out_of_sync": sum(1 for a in app_list if a["sync"] == "OutOfSync"),
                "healthy": sum(1 for a in app_list if a["health"] == "Healthy"),
                "progressing": sum(1 for a in app_list if a["health"] == "Progressing"),
                "degraded": sum(
                    1 for a in app_list if a["health"] in ("Degraded", "Missing", "Unknown")
                ),
                "suspended": sum(1 for a in app_list if a["health"] == "Suspended"),
            },
            "alerts": {
                "available": alerts["source"]["available"],
                "error": alerts["source"]["error"],
                "last_24h": len(recent),
                "high_24h": sum(1 for a in recent if (a["priority"] or 3) >= 4),
                "window_total": len(alerts["alerts"]),
            },
            "pods": {
                "available": pods is not None,
                "total": len(live_pods),
                "not_ready": sum(1 for p in live_pods if not p["is_ready"]),
                "restarting": sum(1 for p in live_pods if p["restarting"]),
                "restarts_total": sum(p["restarts"] for p in live_pods),
                # Pods whose last restart was the node booting (not counted as restarting).
                "boot_restarted": sum(1 for p in live_pods if p["boot_restart"]),
                "node_boot_at": views.iso(self._boot_at()),
            },
            "host": {
                "available": host["source"]["available"],
                "cpu_percent": h.get("cpu_percent"),
                "memory_percent": h.get("memory_percent"),
                "disk_max_percent": max((f["used_percent"] for f in disks), default=None),
                "disk_max_mount": max(disks, key=lambda f: f["used_percent"])["mount"]
                if disks
                else None,
            },
        }
