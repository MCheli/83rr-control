"""Settings from the environment. Defaults match the k3s cluster on the R630."""

import os
from dataclasses import dataclass, field
from pathlib import Path


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default).strip()


@dataclass(frozen=True)
class Settings:
    prometheus_url: str = field(
        default_factory=lambda: _env(
            "CONTROL_PROMETHEUS_URL", "http://prometheus.prometheus.svc.cluster.local:9090"
        )
    )
    ntfy_url: str = field(
        default_factory=lambda: _env("CONTROL_NTFY_URL", "http://ntfy.ntfy.svc.cluster.local")
    )
    ntfy_topic: str = field(default_factory=lambda: _env("CONTROL_NTFY_TOPIC", "homelab"))
    # Read-only ntfy user (claude-reader); empty means alerts are "not connected".
    ntfy_token: str = field(default_factory=lambda: _env("CONTROL_NTFY_TOKEN", ""))
    ntfy_since: str = field(default_factory=lambda: _env("CONTROL_NTFY_SINCE", "72h"))
    cache_ttl: float = field(default_factory=lambda: float(_env("CONTROL_CACHE_TTL", "20")))
    # The map refreshes faster than the overview, so its sources have their own cache.
    map_cache_ttl: float = field(
        default_factory=lambda: float(_env("CONTROL_MAP_CACHE_TTL", "10"))
    )
    http_timeout: float = field(default_factory=lambda: float(_env("CONTROL_HTTP_TIMEOUT", "5")))
    static_dir: Path = field(
        default_factory=lambda: Path(
            _env("CONTROL_STATIC_DIR", str(Path(__file__).resolve().parent.parent / "static"))
        )
    )


settings = Settings()
