"""Settings for the v2 data sources, from the environment.

Kept apart from app/config.py so the three v2 sessions don't edit one file.
Defaults match the k3s cluster on the R630.
"""

import os
from dataclasses import dataclass, field

# Every name the edge nginx serves (homelab-k8s apps/edge/conf.d), public
# and *.ops. Overridable with CONTROL_CERT_HOSTS (comma separated).
DEFAULT_CERT_HOSTS = (
    "markcheli.com",
    "www.markcheli.com",
    "flask.markcheli.com",
    "cookbook.markcheli.com",
    "cookbook-demo.markcheli.com",
    "home.markcheli.com",
    "videos.markcheli.com",
    "money.markcheli.com",
    "money-demo.markcheli.com",
    "status.markcheli.com",
    "ntfy.markcheli.com",
    "tasks.markcheli.com",
    "tasks-demo.markcheli.com",
    "knowledge.markcheli.com",
    "files.markcheli.com",
    "mcp.markcheli.com",
    "server.ops.markcheli.com",
    "dashboard.ops.markcheli.com",
    "prometheus.ops.markcheli.com",
    "logs.ops.markcheli.com",
    "opensearch.ops.markcheli.com",
    "deptrack.ops.markcheli.com",
    "energy.ops.markcheli.com",
    "report.ops.markcheli.com",
    "openclaw.ops.markcheli.com",
    "memory.ops.markcheli.com",
)


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default).strip()


def _list(name: str, default: tuple[str, ...]) -> tuple[str, ...]:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return tuple(h.strip() for h in raw.split(",") if h.strip())


@dataclass(frozen=True)
class DataSettings:
    # Uptime Kuma: the public status page JSON and badges (no login, no key).
    kuma_url: str = field(
        default_factory=lambda: _env(
            "CONTROL_KUMA_URL", "http://uptime-kuma.uptime-kuma.svc.cluster.local:3001"
        )
    )
    kuma_slug: str = field(default_factory=lambda: _env("CONTROL_KUMA_SLUG", "homelab"))
    # Certificates: TLS handshake with SNI to the edge nginx (hostPort 443).
    cert_connect_host: str = field(
        default_factory=lambda: _env("CONTROL_CERT_CONNECT_HOST", "192.168.1.179")
    )
    cert_port: int = field(default_factory=lambda: int(_env("CONTROL_CERT_PORT", "443")))
    cert_hosts: tuple[str, ...] = field(
        default_factory=lambda: _list("CONTROL_CERT_HOSTS", DEFAULT_CERT_HOSTS)
    )
    # OpenSearch (security plugin off in this cluster: the client only sends
    # _search/_count). Logs, backups heartbeats, fail2ban and auth failures.
    opensearch_url: str = field(
        default_factory=lambda: _env(
            "CONTROL_OPENSEARCH_URL", "http://opensearch.opensearch.svc.cluster.local:9200"
        )
    )
    opensearch_index: str = field(
        default_factory=lambda: _env("CONTROL_OPENSEARCH_INDEX", "logs-homelab-*")
    )
    dashboards_url: str = field(
        default_factory=lambda: _env("CONTROL_DASHBOARDS_URL", "https://logs.ops.markcheli.com")
    )
    # Dependency-Track REST API, key of a team with VIEW_PORTFOLIO only.
    deptrack_url: str = field(
        default_factory=lambda: _env(
            "CONTROL_DEPTRACK_URL", "http://deptrack-apiserver.deptrack.svc.cluster.local:8080"
        )
    )
    deptrack_api_key: str = field(default_factory=lambda: _env("CONTROL_DEPTRACK_API_KEY", ""))
    # History: SQLite file on a small PVC. Empty, or a directory that doesn't
    # exist, turns history off (tests, CI smoke test, local runs).
    history_db: str = field(
        default_factory=lambda: _env("CONTROL_HISTORY_DB", "/var/lib/control/history.db")
    )
    history_days: int = field(default_factory=lambda: int(_env("CONTROL_HISTORY_DAYS", "90")))
    history_interval: float = field(
        default_factory=lambda: float(_env("CONTROL_HISTORY_INTERVAL", "60"))
    )
    # Slow sources (30-day uptime badges, certificates) are cached longer.
    slow_cache_ttl: float = field(
        default_factory=lambda: float(_env("CONTROL_SLOW_CACHE_TTL", "600"))
    )
