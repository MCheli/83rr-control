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

# The Alert responder (k3s pod sessions started by the alert dispatcher, MCheli/session-dispatch
# app/responder.py). The control-page backend marks its calls with "agent": "alert-responder" in
# the signed body (they come with the responder's own MCP key). For those calls only: restart or
# sync, never an app on RESPONDER_DENY or one whose name looks like a database, never a restart
# that would touch a StatefulSet, never the same app twice in RESPONDER_APP_GAP_S, at most
# RESPONDER_PER_HOUR fixes an hour. Mark's and every other caller's actions are unaffected.
RESPONDER_AGENT = "alert-responder"
RESPONDER_ACTIONS = ("restart", "sync")
RESPONDER_DENY = (
    # databases and stateful stores
    "cloudnative-pg", "basic-memory", "seafile", "opensearch",
    # Plex, ARK and the other game server
    "plex", "asa", "ark", "minecraft",
    # core: Argo CD, ingress/edge, DNS, the control plane, this console, session dispatch
    "root", "argocd", "argo-cd", "edge", "ingress", "ingress-nginx", "traefik", "coredns",
    "kube-dns",
    "kube-system", "cert-manager", "registry", "control-page", "control-actions",
    "session-dispatch", "agents",
    # monitoring and alerting (the responder's own eyes)
    "prometheus", "grafana", "node-exporter", "kube-state-metrics", "fluent-bit",
    "opensearch-dashboards", "uptime-kuma", "ntfy", "deptrack", "openclaw",
)
RESPONDER_DB_PATTERN = (r"(postgres|mysql|mariadb|redis|valkey|mongo|database"
                        r"|(^|-)db($|-)|(^|-)pg($|-))")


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
    responder_deny: tuple[str, ...] = field(
        default_factory=lambda: RESPONDER_DENY + _list("CONTROL_ACTIONS_RESPONDER_DENY", ())
    )
    responder_per_hour: int = field(
        default_factory=lambda: int(_env("CONTROL_ACTIONS_RESPONDER_PER_HOUR") or 4)
    )
    responder_app_gap_s: float = field(
        default_factory=lambda: float(_env("CONTROL_ACTIONS_RESPONDER_APP_GAP_S") or 3600)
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
