"""v2 read-only data endpoints (session cp2-data): metrics series, uptime,
certificates, backups, security, log summary and event history.

Same rules as dashboard.py: every source goes through a TTL cache, and a
failing source becomes `available: false` in its `source`/`sources` block
instead of an error page.
"""

import logging
import re
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

import httpx

from . import logs, views
from .cache import SourceCache
from .dashboard import Dashboard
from .sources import PrometheusSource
from .sources_v2.history import (
    Collector,
    EventStore,
    alert_rows,
    deploy_rows,
    restart_rows,
)
from .sources_v2.readers import CertSource, DeptrackSource, KumaSource, OpenSearchSource
from .sources_v2.settings import DataSettings

log = logging.getLogger(__name__)

# range -> (seconds, step seconds): ~120-170 points per series, so 7d stays light.
RANGES = {
    "1h": (3600, 30),
    "6h": (6 * 3600, 180),
    "24h": (24 * 3600, 600),
    "7d": (7 * 86400, 3600),
}
METRICS = ("cpu", "memory", "disk_io", "net", "load", "pod_cpu", "pod_memory")
APP_RE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")
TOP_NAMESPACES = 10

DISKS = 'device=~"sd[a-z]+|nvme[0-9]+n[0-9]+"'
# node-exporter runs in the pod network, so host NIC counters come from the
# kubelet's cAdvisor root cgroup (id="/"), physical ports only.
NICS = 'id="/",interface=~"eno[0-9]+|enp.*|eth[0-9]+"'
CONTAINERS = 'container!="",container!="POD"'

ERROR_LEVELS = ["ERROR", "FATAL", "CRITICAL", "ALERT", "EMERG", "error", "fatal", "critical"]
WARN_LEVELS = ["WARNING", "WARN", "warning", "warn"]

# An app's error logs "spike" when the last hour has at least SPIKE_MIN_ERRORS errors and at
# least SPIKE_FACTOR times its own hourly average over the 23 hours before.
SPIKE_MIN_ERRORS = 3
SPIKE_FACTOR = 3.0

# Backup-like cron jobs (83rr-poweredge cron-notify.sh textfile metrics).
BACKUP_CRON_JOBS = {
    "backup": ("NAS backup (nightly)", "nas", 26),
    "offsite-backup": ("Off-site backup to R2 (restic)", "offsite", 26),
    "seafile-backup-push": ("AI Context → Seafile backup", "sync", 1),
    "ai-context-autocommit": ("AI Context git autocommit", "sync", 1),
}


class BadRequest(ValueError):
    """A query parameter the API refuses (answered as HTTP 400).

    `public` is the message written for the caller; routes return it rather than
    str(exc), so an exception's text never becomes a response body by accident.
    """

    def __init__(self, public: str):
        super().__init__(public)
        self.public = public


def _now() -> float:
    return time.time()


def _iso(ts: float | None) -> str | None:
    return views.iso(datetime.fromtimestamp(ts, tz=UTC)) if ts else None


def _float(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


class DataBoard:
    def __init__(
        self,
        dashboard: Dashboard,
        settings: DataSettings | None = None,
        http: httpx.Client | None = None,
        kuma: KumaSource | None = None,
        certs: CertSource | None = None,
        opensearch: OpenSearchSource | None = None,
        deptrack: DeptrackSource | None = None,
        store: EventStore | None = None,
        cache: SourceCache | None = None,
        slow_cache: SourceCache | None = None,
        clock: Callable[[], float] = _now,
        start_collector: bool = False,
    ) -> None:
        self.settings = settings or DataSettings()
        s = self.settings
        timeout = dashboard.settings.http_timeout
        http = http or httpx.Client(timeout=timeout)
        self.dashboard = dashboard
        self.prom: PrometheusSource = dashboard.prom
        self.kuma = kuma or KumaSource(s, http)
        self.certs_src = certs or CertSource(s, timeout=min(timeout, 4))
        self.os = opensearch or OpenSearchSource(s, http)
        self.dt = deptrack or DeptrackSource(s, http)
        self.cache = cache or SourceCache(dashboard.settings.cache_ttl)
        self.slow = slow_cache or SourceCache(s.slow_cache_ttl)
        self.clock = clock

        self.store = store
        self.store_error: str | None = None
        if self.store is None and start_collector:
            try:
                self.store = EventStore.open(s.history_db)
                if self.store is None:
                    self.store_error = "history store not configured (no data volume)"
            except Exception as exc:  # noqa: BLE001 - history off, the rest still works
                log.warning("history store unavailable: %s", exc)
                self.store_error = f"{type(exc).__name__}: {exc}"[:300]
        self.collector: Collector | None = None
        if self.store is not None:
            kube, ntfy = dashboard.kube, dashboard.ntfy
            feeds: dict[str, Callable[[], list[tuple]]] = {
                "deploy": lambda: deploy_rows(kube.applications()),
                "restart": lambda: restart_rows(kube.pods()),
            }
            if ntfy.configured:
                feeds["alert"] = lambda: alert_rows(ntfy.messages())
            self.collector = Collector(self.store, feeds, s.history_days, s.history_interval)
            if start_collector:
                self.collector.start()

    # ------------------------------------------------------------ Prometheus

    def _query_range(self, promql: str, seconds: int, step: int) -> list[dict]:
        end = self.clock()
        resp = self.prom.client.get(
            f"{self.prom.url}/api/v1/query_range",
            params={"query": promql, "start": end - seconds, "end": end, "step": step},
        )
        resp.raise_for_status()
        body = resp.json()
        if body.get("status") != "success":
            raise RuntimeError(body.get("error", "query failed"))
        return body["data"]["result"]

    @staticmethod
    def _points(values: list) -> list[list[float]]:
        out = []
        for ts, v in values:
            f = _float(v)
            if f is not None and f == f:  # drop NaN
                out.append([int(float(ts)), round(f, 6)])
        return out

    def _series_queries(self, metric: str, window: str, app: str | None):
        """[(promql, name or label to name by)], unit."""
        if metric == "cpu":
            q = f'100 * (1 - avg(rate(node_cpu_seconds_total{{mode="idle"}}[{window}])))'
            return [(q, "cpu")], "percent"
        if metric == "memory":
            q = "100 * (1 - node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes)"
            return [(q, "memory")], "percent"
        if metric == "disk_io":
            return [
                (f"sum(rate(node_disk_read_bytes_total{{{DISKS}}}[{window}]))", "read"),
                (f"sum(rate(node_disk_written_bytes_total{{{DISKS}}}[{window}]))", "write"),
            ], "bytes_per_second"
        if metric == "net":
            return [
                (f"sum(rate(container_network_receive_bytes_total{{{NICS}}}[{window}]))", "rx"),
                (f"sum(rate(container_network_transmit_bytes_total{{{NICS}}}[{window}]))", "tx"),
            ], "bytes_per_second"
        if metric == "load":
            return [("node_load1", "load1"), ("node_load5", "load5"), ("node_load15", "load15")], ""
        sel = CONTAINERS + (f',namespace="{app}"' if app else "")
        by = "pod" if app else "namespace"
        if metric == "pod_cpu":
            q = f"sum by ({by}) (rate(container_cpu_usage_seconds_total{{{sel}}}[{window}]))"
            return [(q, f"@{by}")], "cores"
        q = f"sum by ({by}) (container_memory_working_set_bytes{{{sel}}})"
        return [(q, f"@{by}")], "bytes"

    def _fetch_series(self, metric: str, rng: str, app: str | None) -> dict:
        seconds, step = RANGES[rng]
        window = f"{max(step * 2, 120)}s"
        queries, unit = self._series_queries(metric, window, app)
        series = []
        for promql, name in queries:
            for r in self._query_range(promql, seconds, step):
                label = r["metric"].get(name[1:]) if name.startswith("@") else name
                series.append({"name": label or "total", "points": self._points(r["values"])})
        if metric in ("pod_cpu", "pod_memory") and not app:
            # Top namespaces by average, so the chart stays readable.
            def avg(s: dict) -> float:
                pts = s["points"]
                return sum(p[1] for p in pts) / len(pts) if pts else 0.0

            series.sort(key=avg, reverse=True)
            series = series[:TOP_NAMESPACES]
        return {"series": series, "unit": unit, "step": step}

    def metrics_series(self, metric: str, rng: str = "1h", app: str | None = None) -> dict:
        if metric not in METRICS:
            raise BadRequest(f"metric must be one of {', '.join(METRICS)}")
        if rng not in RANGES:
            raise BadRequest(f"range must be one of {', '.join(RANGES)}")
        if app is not None and not APP_RE.match(app):
            raise BadRequest("app must be a Kubernetes namespace name")
        if app and metric not in ("pod_cpu", "pod_memory"):
            app = None
        raw = self.cache.get(
            f"prom.series.{metric}.{rng}.{app or ''}",
            lambda: self._fetch_series(metric, rng, app),
        )
        data = raw.data or {}
        return {
            "source": raw.meta(),
            "metric": metric,
            "range": rng,
            "app": app,
            "step": data.get("step", RANGES[rng][1]),
            "unit": data.get("unit"),
            "series": data.get("series", []),
        }

    # ------------------------------------------------------------ Uptime Kuma

    def _fetch_kuma(self) -> dict:
        page = self.kuma.status_page()
        beats = self.kuma.heartbeats()
        return {"page": page, "beats": beats}

    def uptime(self) -> dict:
        raw = self.cache.get("kuma.status", self._fetch_kuma)
        monitors: list[dict] = []
        ids: list[int] = []
        if raw.data:
            page, beats = raw.data["page"], raw.data["beats"]
            uptime24 = beats.get("uptimeList") or {}
            hb = beats.get("heartbeatList") or {}
            for group in page.get("publicGroupList") or []:
                for m in group.get("monitorList") or []:
                    mid = m.get("id")
                    ids.append(mid)
                    monitors.append(_monitor_view(m, group.get("name"), hb, uptime24))
        long = self.slow.get("kuma.uptime30", lambda: self.kuma.uptime_30d(ids)) if ids else None
        by_id = (long.data or {}) if long else {}
        for m in monitors:
            m["uptime_30d"] = by_id.get(m["id"]) if by_id else None
        order = {"down": 0, "pending": 1, "maintenance": 2, "paused": 3, "up": 4}
        monitors.sort(key=lambda m: (order.get(m["status"], 5), m["group"] or "", m["name"] or ""))
        return {
            "sources": {
                "kuma": raw.meta(),
                "uptime_30d": long.meta() if long else raw.meta(),
            },
            "status_page": f"{self.settings.kuma_url}/status/{self.settings.kuma_slug}",
            "summary": {
                "total": len(monitors),
                "up": sum(1 for m in monitors if m["status"] == "up"),
                "down": sum(1 for m in monitors if m["status"] == "down"),
            },
            "monitors": monitors,
        }

    # ------------------------------------------------------------ certificates

    def certs(self) -> dict:
        raw = self.slow.get("tls.certs", self.certs_src.all)
        now = self.clock()
        rows = []
        for r in raw.data or []:
            if "error" in r:
                rows.append({**r, "issuer": None, "not_after": None, "days_left": None})
                continue
            na: datetime = r["not_after"]
            rows.append(
                {
                    "host": r["host"],
                    "issuer": r["issuer"],
                    "subject": r["subject"],
                    "not_after": views.iso(na),
                    "days_left": int((na.timestamp() - now) // 86400),
                    "covers_host": r["covers_host"],
                    "error": None,
                }
            )
        rows.sort(key=lambda r: (r["days_left"] is None, r["days_left"] or 0, r["host"]))
        return {
            "source": raw.meta(),
            "method": "TLS handshake with SNI to the edge nginx "
            f"({self.settings.cert_connect_host}:{self.settings.cert_port})",
            "certs": rows,
        }

    # ------------------------------------------------------------ backups

    def _fetch_backup_metrics(self) -> dict:
        p = self.prom
        out: dict[str, Any] = {"cron": {}, "cronjobs": {}}
        for metric, key in (
            ("homelab_cron_last_run_timestamp_seconds", "last_run"),
            ("homelab_cron_last_success_timestamp_seconds", "last_success"),
            ("homelab_cron_last_exit_code", "exit_code"),
        ):
            for r in p.query(metric):
                job = r["metric"].get("exported_job") or r["metric"].get("job")
                if job in BACKUP_CRON_JOBS:
                    out["cron"].setdefault(job, {})[key] = _float(r["value"][1])
        for r in p.query("kube_cronjob_status_last_successful_time"):
            name = r["metric"].get("cronjob", "")
            ns = r["metric"].get("namespace", "")
            out["cronjobs"][f"{ns}/{name}"] = {"last_success": _float(r["value"][1])}
        for r in p.query("kube_cronjob_info"):
            key = f"{r['metric'].get('namespace', '')}/{r['metric'].get('cronjob', '')}"
            out["cronjobs"].setdefault(key, {})["schedule"] = r["metric"].get("schedule")
        return out

    def _fetch_backup_heartbeats(self) -> dict:
        body = {
            "size": 0,
            "query": {
                "bool": {
                    "filter": [
                        {"terms": {"event_type": ["backup_completed", "offsite_backup_completed"]}},
                        {"range": {"@timestamp": {"gte": "now-30d"}}},
                    ]
                }
            },
            "aggs": {
                "by_type": {
                    "terms": {"field": "event_type", "size": 5},
                    "aggs": {
                        "latest": {
                            "top_hits": {
                                "size": 1,
                                "sort": [{"@timestamp": "desc"}],
                                "_source": ["@timestamp", "backup_size"],
                            }
                        }
                    },
                }
            },
        }
        aggs = self.os.search(body).get("aggregations", {})
        out = {}
        for b in aggs.get("by_type", {}).get("buckets", []):
            hit = b["latest"]["hits"]["hits"][0]["_source"]
            out[b["key"]] = {
                "time": hit.get("@timestamp"),
                "size": _float(hit.get("backup_size")),
                "count_30d": b["doc_count"],
            }
        return out

    def backups(self) -> dict:
        metrics = self.cache.get("prom.backups", self._fetch_backup_metrics)
        beats = self.cache.get("opensearch.backups", self._fetch_backup_heartbeats)
        now = self.clock()
        cron = (metrics.data or {}).get("cron", {})
        hb = beats.data or {}
        rows = []
        for job, (label, kind, max_age_h) in BACKUP_CRON_JOBS.items():
            m = cron.get(job)
            beat = hb.get(
                {"nas": "backup_completed", "offsite": "offsite_backup_completed"}.get(kind, "")
            )
            if not m and not beat:
                if job == "offsite-backup":
                    rows.append(_backup_row(job, label, kind, None, "not run yet", now, None))
                continue
            last_run = (m or {}).get("last_run")
            beat_ts = views.parse_time(beat["time"]).timestamp() if beat else None
            last_run = last_run or beat_ts
            exit_code = (m or {}).get("exit_code")
            if exit_code is not None and exit_code != 0:
                result = "failed"
            elif last_run and now - last_run > max_age_h * 3600:
                result = "stale"
            elif last_run:
                result = "ok"
            else:
                result = "unknown"
            row = _backup_row(job, label, kind, last_run, result, now, beat)
            if exit_code is not None:
                row["exit_code"] = int(exit_code)
            row["last_success"] = _iso((m or {}).get("last_success") or beat_ts)
            rows.append(row)
        for key, cj in sorted(((metrics.data or {}).get("cronjobs") or {}).items()):
            ns, name = key.split("/", 1)
            if not name.endswith("-dump"):
                continue
            last = cj.get("last_success")
            result = "never ran" if not last else ("stale" if now - last > 26 * 3600 else "ok")
            row = _backup_row(key, f"{ns} database dump", "db-dump", last, result, now, None)
            row["schedule"] = cj.get("schedule")
            rows.append(row)
        return {
            "sources": {"prometheus": metrics.meta(), "opensearch": beats.meta()},
            "backups": rows,
            "notes": "Off-site snapshot count, repository size and the weekly restore "
            "test are not exported yet (restic is never run from here).",
        }

    # ------------------------------------------------------------ security

    def _fetch_security_logs(self) -> dict:
        body = {
            "size": 0,
            "query": {
                "bool": {
                    "filter": [
                        {"range": {"@timestamp": {"gte": "now-30d"}}},
                        {
                            "terms": {
                                "event_type": [
                                    "fail2ban_ban",
                                    "fail2ban_unban",
                                    "fail2ban_found",
                                    "pg_auth_failure",
                                ]
                            }
                        },
                    ]
                }
            },
            "aggs": {
                "d1": {
                    "filter": {"range": {"@timestamp": {"gte": "now-24h"}}},
                    "aggs": {
                        "type": {"terms": {"field": "event_type", "size": 10}},
                        "jail": {
                            "filter": {"term": {"event_type": "fail2ban_ban"}},
                            "aggs": {"j": {"terms": {"field": "f2b_jail", "size": 20}}},
                        },
                        "pg_ns": {
                            "filter": {"term": {"event_type": "pg_auth_failure"}},
                            "aggs": {
                                "ns": {"terms": {"field": "k8s_namespace", "size": 20}},
                                "ip": {"terms": {"field": "client_ip", "size": 10}},
                            },
                        },
                    },
                },
                "d7": {
                    "filter": {"range": {"@timestamp": {"gte": "now-7d"}}},
                    "aggs": {"type": {"terms": {"field": "event_type", "size": 10}}},
                },
                "bans": {
                    "filter": {"terms": {"event_type": ["fail2ban_ban", "fail2ban_unban"]}},
                    "aggs": {
                        "recent": {
                            "top_hits": {
                                # index.max_inner_result_window is 100.
                                "size": 100,
                                "sort": [{"@timestamp": "desc"}],
                                "_source": ["@timestamp", "event_type", "f2b_jail", "client_ip"],
                            }
                        }
                    },
                },
            },
        }
        return self.os.search(body).get("aggregations", {})

    def _fetch_deptrack_portfolio(self) -> dict:
        out = {}
        for r in self.prom.query("deptrack_portfolio_findings"):
            out[r["metric"].get("severity", "?")] = _float(r["value"][1])
        extra = {}
        for name in (
            "deptrack_portfolio_projects",
            "deptrack_portfolio_vulnerable_projects",
            "deptrack_portfolio_kev",
            "deptrack_portfolio_suppressed",
            "deptrack_portfolio_policy_violations",
            "deptrack_portfolio_last_update_timestamp_seconds",
        ):
            extra[name.removeprefix("deptrack_portfolio_")] = self.prom.scalar(name)
        if not out and all(v is None for v in extra.values()):
            raise RuntimeError("no deptrack_portfolio_* metrics in Prometheus")
        return {"findings": out, **extra}

    def security(self) -> dict:
        logs = self.cache.get("opensearch.security", self._fetch_security_logs)
        portfolio = self.cache.get("prom.deptrack", self._fetch_deptrack_portfolio)
        if self.dt.configured:
            projects = self.slow.get("deptrack.projects", self.dt.projects)
            projects_meta = projects.meta()
        else:
            projects = None
            projects_meta = {
                "available": False,
                "stale": False,
                "error": "not connected: no Dependency-Track API key configured",
                "fetched_at": None,
            }
        aggs = logs.data or {}

        def counts(bucket: dict) -> dict:
            return {b["key"]: b["doc_count"] for b in bucket.get("type", {}).get("buckets", [])}

        c24, c7 = counts(aggs.get("d1", {})), counts(aggs.get("d7", {}))
        events = [
            h["_source"]
            for h in aggs.get("bans", {}).get("recent", {}).get("hits", {}).get("hits", [])
        ]
        current: dict[tuple, dict] = {}
        for e in reversed(events):  # oldest first, so the last word wins
            key = (e.get("f2b_jail"), e.get("client_ip"))
            if e.get("event_type") == "fail2ban_ban":
                current[key] = {"jail": key[0], "ip": key[1], "since": e.get("@timestamp")}
            else:
                current.pop(key, None)
        d1 = aggs.get("d1", {})
        pg = d1.get("pg_ns", {})
        p = portfolio.data or {}
        project_rows = []
        for proj in (projects.data if projects else None) or []:
            m = proj.get("metrics") or {}
            project_rows.append(
                {
                    "name": proj.get("name"),
                    "version": proj.get("version"),
                    "uuid": proj.get("uuid"),
                    "critical": int(m.get("critical") or 0),
                    "high": int(m.get("high") or 0),
                    "medium": int(m.get("medium") or 0),
                    "low": int(m.get("low") or 0),
                    "unassigned": int(m.get("unassigned") or 0),
                    "risk_score": m.get("inheritedRiskScore"),
                    "last_bom_import": _iso((proj.get("lastBomImport") or 0) / 1000 or None),
                }
            )
        project_rows.sort(key=lambda r: (-r["critical"], -r["high"], -r["medium"], r["name"] or ""))
        return {
            "sources": {
                "opensearch": logs.meta(),
                "deptrack_portfolio": portfolio.meta(),
                "deptrack_projects": projects_meta,
            },
            "fail2ban": {
                "bans_24h": c24.get("fail2ban_ban", 0),
                "bans_7d": c7.get("fail2ban_ban", 0),
                "found_24h": c24.get("fail2ban_found", 0),
                "found_7d": c7.get("fail2ban_found", 0),
                "bans_24h_by_jail": {
                    b["key"]: b["doc_count"]
                    for b in d1.get("jail", {}).get("j", {}).get("buckets", [])
                },
                "currently_banned": sorted(
                    current.values(), key=lambda b: b["since"] or "", reverse=True
                ),
                "recent": events[:20],
            },
            "auth_failures": {
                "postgres_24h": c24.get("pg_auth_failure", 0),
                "postgres_7d": c7.get("pg_auth_failure", 0),
                "by_namespace_24h": {
                    b["key"]: b["doc_count"] for b in pg.get("ns", {}).get("buckets", [])
                },
                "top_sources_24h": [
                    {"ip": b["key"], "count": b["doc_count"]}
                    for b in pg.get("ip", {}).get("buckets", [])
                ],
            },
            "dependency_track": {
                "url": "https://deptrack.ops.markcheli.com",
                "portfolio": {
                    "critical": p.get("findings", {}).get("critical"),
                    "high": p.get("findings", {}).get("high"),
                    "medium": p.get("findings", {}).get("medium"),
                    "low": p.get("findings", {}).get("low"),
                    "unassigned": p.get("findings", {}).get("unassigned"),
                    "projects": p.get("projects"),
                    "vulnerable_projects": p.get("vulnerable_projects"),
                    "kev": p.get("kev"),
                    "suppressed": p.get("suppressed"),
                    "policy_violations": p.get("policy_violations"),
                    "updated_at": _iso(p.get("last_update_timestamp_seconds")),
                }
                if p
                else None,
                "projects": project_rows,
            },
        }

    # ------------------------------------------------------------ logs

    def _fetch_log_counts(self) -> dict:
        def window(levels: list[str], since: str) -> dict:
            return {
                "filter": {
                    "bool": {
                        "filter": [
                            {"terms": {"level": levels}},
                            {"range": {"@timestamp": {"gte": since}}},
                        ]
                    }
                },
                "aggs": {"app": {"terms": {"field": "container_name", "size": 200}}},
            }

        body = {
            "size": 0,
            "query": {"range": {"@timestamp": {"gte": "now-24h"}}},
            "aggs": {
                "error_1h": window(ERROR_LEVELS, "now-1h"),
                "warn_1h": window(WARN_LEVELS, "now-1h"),
                "error_24h": window(ERROR_LEVELS, "now-24h"),
                "warn_24h": window(WARN_LEVELS, "now-24h"),
                "all_24h": {"terms": {"field": "container_name", "size": 200}},
            },
        }
        out = self.os.search(body)
        return {"aggs": out.get("aggregations", {}), "total": out.get("hits", {}).get("total")}

    def _discover_link(self, app: str | None, levels: list[str], since: str) -> str:
        parts = []
        if app:
            parts.append(f'container_name:"{app}"')
        parts.append("level:(" + " or ".join(levels) + ")")
        kql = " and ".join(parts).replace("!", "!!").replace("'", "!'")
        frag = f"/?_g=(time:(from:{since},to:now))&_a=(query:(language:kuery,query:'{kql}'))"
        return f"{self.settings.dashboards_url}/app/discover#{quote(frag, safe='/?&=():,')}"

    def logs_summary(self) -> dict:
        raw = self.cache.get("opensearch.logs", self._fetch_log_counts)
        aggs = (raw.data or {}).get("aggs", {})
        apps: dict[str, dict] = {}

        def fill(key: str, buckets: list[dict]) -> None:
            for b in buckets:
                row = apps.setdefault(
                    b["key"],
                    {
                        "app": b["key"],
                        "error_1h": 0,
                        "warn_1h": 0,
                        "error_24h": 0,
                        "warn_24h": 0,
                        "lines_24h": 0,
                    },
                )
                row[key] = b["doc_count"]

        for key in ("error_1h", "warn_1h", "error_24h", "warn_24h"):
            fill(key, aggs.get(key, {}).get("app", {}).get("buckets", []))
        fill("lines_24h", aggs.get("all_24h", {}).get("buckets", []))
        rows = sorted(
            apps.values(),
            key=lambda r: (
                -r["error_1h"],
                -r["error_24h"],
                -r["warn_1h"],
                -r["warn_24h"],
                r["app"],
            ),
        )
        for r in rows:
            r["errors_link"] = self._discover_link(r["app"], ERROR_LEVELS[:5], "now-24h")
            r["warnings_link"] = self._discover_link(r["app"], WARN_LEVELS[:2], "now-24h")
        return {
            "source": raw.meta(),
            "totals": {
                k: sum(r[k] for r in rows) for k in ("error_1h", "warn_1h", "error_24h", "warn_24h")
            },
            "apps": rows,
            "links": {
                "errors_24h": self._discover_link(None, ERROR_LEVELS[:5], "now-24h"),
                "dashboards": self.settings.dashboards_url,
            },
        }

    # ---- log lines (control_logs_search / _tail / _sources) -----------------

    def _log_query(self, body: dict) -> dict:
        try:
            return self.os.search(body, index=logs.INDEX)
        except httpx.HTTPStatusError as exc:
            # A malformed query string is OpenSearch's 400: the caller's to fix.
            if exc.response.status_code == 400:
                raise BadRequest("OpenSearch refused the query (check its syntax)") from exc
            raise

    def logs_search(self, query: str | None, source: str | None, level: str | None,
                    since: str, limit: int) -> dict:
        try:
            body = logs.search_body(query, source, level, since, limit)
        except logs.LogQueryError as exc:
            raise BadRequest(str(exc)) from exc
        out = self._log_query(body)
        rows, capped = logs.lines_from(out, oldest_first=False)
        return {"total": logs.total_of(out), "returned": len(rows), "order": "newest first",
                "capped": capped, "lines": rows}

    def logs_tail(self, source: str, lines: int, since: str) -> dict:
        try:
            body = logs.tail_body(source, lines, since)
        except logs.LogQueryError as exc:
            raise BadRequest(str(exc)) from exc
        out = self._log_query(body)
        rows, capped = logs.lines_from(out, oldest_first=True)
        return {"source": source, "returned": len(rows), "order": "oldest first",
                "capped": capped, "lines": rows}

    def logs_sources(self, since: str) -> dict:
        try:
            body = logs.sources_body(since)
        except logs.LogQueryError as exc:
            raise BadRequest(str(exc)) from exc
        out = self._log_query(body)
        return {"since": since, "sources": logs.sources_from(out)}

    def log_spikes(self) -> dict:
        """Apps whose error count in the last hour is well above their own baseline.

        Same cached OpenSearch aggregation as logs_summary (no extra query): the baseline
        is the hourly average of the 23 hours before the last one.
        """
        summary = self.logs_summary()
        spikes = []
        for r in summary["apps"]:
            last_hour = r["error_1h"]
            baseline = max(r["error_24h"] - last_hour, 0) / 23
            if last_hour < max(SPIKE_MIN_ERRORS, SPIKE_FACTOR * baseline):
                continue
            spikes.append(
                {
                    "app": r["app"],
                    "error_1h": last_hour,
                    "error_24h": r["error_24h"],
                    "baseline_per_hour": round(baseline, 2),
                    # None: no errors at all in the 23 hours before (a new error source).
                    "ratio": round(last_hour / baseline, 1) if baseline else None,
                    "errors_link": self._discover_link(r["app"], ERROR_LEVELS[:5], "now-1h"),
                }
            )
        spikes.sort(key=lambda s: (s["ratio"] is not None, -(s["ratio"] or 0), -s["error_1h"]))
        return {
            "source": summary["source"],
            "rule": {"min_errors": SPIKE_MIN_ERRORS, "factor": SPIKE_FACTOR, "baseline_hours": 23},
            "spikes": spikes,
        }

    # ------------------------------------------------------------ history

    def history(self, kind: str, days: int) -> dict:
        if not 1 <= days <= self.settings.history_days:
            raise BadRequest(f"days must be between 1 and {self.settings.history_days}")
        key = {"alerts": "alert", "deploys": "deploy", "restarts": "restart"}[kind]
        if self.store is None:
            return {
                "source": {
                    "available": False,
                    "stale": False,
                    "error": self.store_error or "history store not configured",
                    "fetched_at": None,
                },
                "days": days,
                "total": 0,
                "per_day": [],
                kind: [],
            }
        since = self.clock() - days * 86400
        st = self.collector.status.get(key) if self.collector else None
        if st is None:
            error = "not connected: no ntfy read token configured" if key == "alert" else None
        else:
            error = st["error"]
        rows = self.store.query(key, since)
        collected = st is not None and st["last_success"] is not None
        return {
            "source": {
                # Stored rows stay readable while a feed is failing.
                "available": collected or bool(rows),
                "stale": bool(st and st["ok"] is False),
                "error": error,
                "fetched_at": st["last_success"] if st else None,
            },
            "days": days,
            "total": self.store.count(key, since),
            "per_day": self.store.per_day(key, since),
            "retention_days": self.settings.history_days,
            kind: rows,
        }


def _monitor_view(m: dict, group: str | None, hb: dict, uptime24: dict) -> dict:
    mid = m.get("id")
    beats = hb.get(str(mid)) or []
    last = beats[-1] if beats else None
    status = {0: "down", 1: "up", 2: "pending", 3: "maintenance"}.get(
        (last or {}).get("status"), "paused" if not beats else "pending"
    )
    pings = [b.get("ping") for b in beats if b.get("ping") is not None]
    latency = []
    for b in beats:
        t = (
            views.parse_time((b.get("time") or "").replace(" ", "T") + "Z")
            if b.get("time")
            else None
        )
        if t and b.get("ping") is not None:
            latency.append([int(t.timestamp()), b["ping"]])
    u24 = uptime24.get(f"{mid}_24")
    return {
        "id": mid,
        "name": m.get("name"),
        "group": group,
        "type": m.get("type"),
        "url": m.get("url"),
        "status": status,
        "message": ((last or {}).get("msg") or "")[:300] or None,
        "last_check": views.iso(views.parse_time((last.get("time") or "").replace(" ", "T") + "Z"))
        if last and last.get("time")
        else None,
        "uptime_24h": round(u24 * 100, 3) if isinstance(u24, int | float) else None,
        "uptime_30d": None,
        "latency_ms": (last or {}).get("ping"),
        "latency_avg_ms": round(sum(pings) / len(pings), 1) if pings else None,
        "latency": latency,
    }


def _backup_row(
    name: str,
    label: str,
    kind: str,
    last_run: float | None,
    result: str,
    now: float,
    beat: dict | None,
) -> dict:
    return {
        "name": name,
        "label": label,
        "kind": kind,
        "last_run": _iso(last_run),
        "result": result,
        "age_hours": round((now - last_run) / 3600, 1) if last_run else None,
        "size": beat.get("size") if beat else None,
        "snapshots": None,
        "last_restore_test": None,
        "runs_30d": beat.get("count_30d") if beat else None,
    }
