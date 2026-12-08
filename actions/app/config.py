"""Settings and the app allowlist, from the environment.

The allowlist is explicit: an Argo CD Application can be acted on only when its
name is in CONTROL_ACTIONS_ALLOWLIST and not in CONTROL_ACTIONS_PROTECTED. The
protected list always contains the apps this service must never touch, even if
someone adds them to the allowlist by mistake.
"""

import os
from dataclasses import dataclass, field
from pathlib import Path

# Mark's own apps (ghcr.io/mcheli/* images, plus homelab-mcp) and the public demos.
DEFAULT_ALLOWLIST = (
    "cookbook",
    "cookbook-demo",
    "daily-report",
    "energy-monitor",
    "flask-api",
    "homelab-mcp",
    "house-transcriber",
    "knowledge",
    "personal-website",
    "server-site",
    "tallied",
    "tallied-demo",
    "tasks",
    "tasks-demo",
)

# Never acted on, whatever the allowlist says: Argo CD and the cluster's own
# plumbing, the edge, monitoring/alerting, and this console itself.
ALWAYS_PROTECTED = (
    "root",
    "argocd",
    "kube-system",
    "cloudnative-pg",
    "cert-manager",
    "edge",
    "registry",
    "prometheus",
    "grafana",
    "node-exporter",
    "kube-state-metrics",
    "fluent-bit",
    "opensearch",
    "opensearch-dashboards",
    "uptime-kuma",
    "ntfy",
    "control-page",
    "control-actions",
)

ACTIONS = ("sync", "restart", "rollback", "resume_autosync")


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _list(name: str, default: tuple[str, ...]) -> tuple[str, ...]:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return tuple(x.strip() for x in raw.replace("\n", ",").split(",") if x.strip())


@dataclass(frozen=True)
class Settings:
    signing_secret: bytes = field(
        default_factory=lambda: _env("CONTROL_ACTIONS_SIGNING_SECRET").encode()
    )
    allowed_emails: tuple[str, ...] = field(
        default_factory=lambda: tuple(
            e.lower() for e in _list("CONTROL_ACTIONS_ALLOWED_EMAILS", ())
        )
    )
    allowlist: tuple[str, ...] = field(
        default_factory=lambda: _list("CONTROL_ACTIONS_ALLOWLIST", DEFAULT_ALLOWLIST)
    )
    protected: tuple[str, ...] = field(
        default_factory=lambda: tuple(
            dict.fromkeys(ALWAYS_PROTECTED + _list("CONTROL_ACTIONS_PROTECTED", ()))
        )
    )
    argocd_namespace: str = field(
        default_factory=lambda: _env("CONTROL_ACTIONS_ARGOCD_NS", "argocd")
    )
    db_path: Path = field(
        default_factory=lambda: Path(_env("CONTROL_ACTIONS_DB", "/data/audit.db"))
    )
    health_timeout: float = field(
        default_factory=lambda: float(_env("CONTROL_ACTIONS_HEALTH_TIMEOUT", "300"))
    )
    poll_interval: float = field(
        default_factory=lambda: float(_env("CONTROL_ACTIONS_POLL_INTERVAL", "5"))
    )

    def allowed(self, app: str) -> bool:
        return app in self.allowlist and app not in self.protected

    def email_allowed(self, email: str) -> bool:
        return bool(email) and email.lower() in self.allowed_emails


settings = Settings()
