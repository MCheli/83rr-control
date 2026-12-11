"""The network service: reads, previews and applies for UniFi and Cloudflare.

Every preview and every apply is an audit row (app "unifi" or "cloudflare",
action "<provider>-preview" / "<provider>-apply"): params carry what was asked
(resource, operation, id, override flags), detail the summary and the diff,
never a secret. An apply is written as "pending" right before the request goes
out and finished as ok or error with the read-back, so an apply that crashed
half-way still shows. Applied changes are limited per provider per hour
(counted from the audit log, so a restart doesn't reset it) and pushed to ntfy.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections import deque
from dataclasses import dataclass, field

import httpx

from ..audit import AuditLog
from .cloudflare import VIEWS as CF_VIEWS
from .cloudflare import CloudflareChanges, CloudflareClient, CloudflareError, CloudflareViews
from .cloudflare_security import VIEWS as CF_SECURITY_VIEWS
from .cloudflare_security import CloudflareSecurity
from .gate import TOKEN_TTL, ChangeError, Pending, TokenStore, state_hash
from .redact import redact
from .spec import Spec
from .unifi import DEFAULT_BASE_URL, DEFAULT_CA_FILE, UniFiClient, UniFiError
from .unifi_changes import UniFiChanges
from .unifi_views import VIEWS as UNIFI_VIEWS
from .unifi_views import UniFiViews

log = logging.getLogger(__name__)

PROVIDERS = ("unifi", "cloudflare")
VIEWS = {"unifi": UNIFI_VIEWS, "cloudflare": CF_VIEWS + CF_SECURITY_VIEWS}
# Views the control page may read without a signed-in user (small, no client names;
# front_door is aggregates only: no IPs, paths or user agents).
PAGE_VIEWS = {"unifi": {"summary"}, "cloudflare": {"summary", "front_door"}}
APPLY_NEXT = ("Show Mark this summary and diff (and any proxy_change / would_break / "
              "would_disconnect) and get his explicit yes in this conversation, then call the "
              "apply tool with confirm_token. Never apply without that yes.")
NetError = (UniFiError, CloudflareError)


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _port_map(raw: str) -> dict[str, frozenset[int]]:
    """UNIFI_PORT_MAP="<switch mac or id>=<port>,<port>;...": the ports protected hosts use."""
    out: dict[str, frozenset[int]] = {}
    for chunk in raw.split(";"):
        if not chunk.strip():
            continue
        dev, _, ports = chunk.partition("=")
        try:
            out[dev.strip().lower()] = frozenset(int(p) for p in ports.split(",") if p.strip())
        except ValueError:
            log.error("UNIFI_PORT_MAP entry %r ignored (not <switch>=<port>,...)", chunk)
    return out


@dataclass
class NetSettings:
    unifi_api_key: str = field(default_factory=lambda: _env("UNIFI_API_KEY"))
    unifi_base_url: str = field(default_factory=lambda: _env("UNIFI_BASE_URL", DEFAULT_BASE_URL))
    unifi_ca_file: str = field(default_factory=lambda: _env("UNIFI_CA_FILE", str(DEFAULT_CA_FILE)))
    unifi_site_id: str = field(default_factory=lambda: _env("UNIFI_SITE_ID"))
    unifi_port_map: dict = field(default_factory=lambda: _port_map(_env("UNIFI_PORT_MAP")))
    cloudflare_token: str = field(default_factory=lambda: _env("CLOUDFLARE_API_TOKEN"))
    writes_per_hour: int = field(default_factory=lambda: int(_env("NET_WRITES_PER_HOUR", "10")))
    previews_per_hour: int = field(
        default_factory=lambda: int(_env("NET_PREVIEWS_PER_HOUR", "60")))
    ntfy_url: str = field(default_factory=lambda: _env(
        "NTFY_URL", "http://ntfy.ntfy.svc.cluster.local").rstrip("/"))
    ntfy_topic: str = field(default_factory=lambda: _env("NTFY_TOPIC", "homelab"))
    ntfy_token: str = field(default_factory=lambda: _env("NTFY_PUBLISH_TOKEN"))


class NetService:
    def __init__(self, audit: AuditLog, cfg: NetSettings | None = None, *,
                 unifi: UniFiClient | None = None, cloudflare: CloudflareClient | None = None,
                 spec: Spec | None = None, ntfy_transport: httpx.BaseTransport | None = None,
                 clock=time.time):
        self.cfg = cfg or NetSettings()
        self.audit = audit
        self.clock = clock
        self.unifi = unifi or UniFiClient(self.cfg.unifi_base_url, self.cfg.unifi_api_key,
                                          self.cfg.unifi_ca_file, site_id=self.cfg.unifi_site_id)
        self.cloudflare = cloudflare or CloudflareClient(self.cfg.cloudflare_token)
        self.unifi_views = UniFiViews(self.unifi)
        self.cf_views = CloudflareViews(self.cloudflare)
        self.cf_security = CloudflareSecurity(self.cloudflare, self.cf_views)
        self._spec = spec
        self.cf_changes = CloudflareChanges(self.cloudflare, self.cf_views)
        self._unifi_changes: UniFiChanges | None = None
        self.tokens = TokenStore(clock)
        self.ntfy_transport = ntfy_transport
        self._previews: dict[str, deque] = {p: deque() for p in PROVIDERS}
        self._lock = threading.Lock()
        # One apply at a time per provider: the re-read, guards and write stay together.
        self._apply_locks = {p: threading.Lock() for p in PROVIDERS}

    @property
    def unifi_changes(self) -> UniFiChanges:
        if self._unifi_changes is None:
            self._unifi_changes = UniFiChanges(self.unifi, self._spec or Spec.load(),
                                               {"port_map": self.cfg.unifi_port_map})
        return self._unifi_changes

    def status(self) -> dict:
        return {"unifi": "configured" if self.unifi.configured else "not configured",
                "cloudflare": "configured" if self.cloudflare.configured else "not configured",
                "ntfy": "configured" if self.cfg.ntfy_token else "not configured",
                "writes_per_hour": self.cfg.writes_per_hour}

    # ---- reads -----------------------------------------------------------

    def read(self, provider: str, view: str, params: dict) -> dict:
        if provider not in PROVIDERS or view not in VIEWS[provider]:
            raise ChangeError(f"unknown view {provider}/{view}")
        if provider == "unifi":
            target = self.unifi_views
        elif view in CF_SECURITY_VIEWS:
            target = self.cf_security
        else:
            target = self.cf_views
        clean = {k: v for k, v in params.items() if isinstance(v, str) and len(v) <= 200}
        out = getattr(target, view)(**clean)
        return redact(out) if target is self.cf_security else out

    # ---- rate limits -----------------------------------------------------

    def _preview_allowed(self, provider: str) -> None:
        now = self.clock()
        with self._lock:
            q = self._previews[provider]
            while q and now - q[0] > 3600:
                q.popleft()
            if len(q) >= self.cfg.previews_per_hour:
                raise ChangeError(f"rate limit: at most {self.cfg.previews_per_hour} {provider} "
                                  "previews an hour")
            q.append(now)

    def _write_allowed(self, provider: str) -> None:
        since = self.clock() - 3600
        n = self.audit.count_since(provider, f"{provider}-apply", since,
                                   ("pending", "ok", "error"))
        if n >= self.cfg.writes_per_hour:
            raise ChangeError(f"rate limit: at most {self.cfg.writes_per_hour} applied {provider} "
                              "changes an hour; try again later")

    # ---- preview / apply -------------------------------------------------

    def _engine(self, provider: str):
        if provider == "unifi":
            if not self.unifi.configured:
                raise UniFiError("UniFi is not configured on the action service")
            return self.unifi_changes
        if not self.cloudflare.configured:
            raise CloudflareError("Cloudflare is not configured on the action service")
        return self.cf_changes

    def _build(self, provider: str, args: dict):
        eng = self._engine(provider)
        if provider == "unifi":
            return eng, eng.build(args.get("resource"), args.get("operation"), args.get("id"),
                                  args.get("body"), bool(args.get("allow_wifi_disconnect")))
        return eng, eng.build(args.get("zone"), args.get("operation"), args.get("id"),
                              args.get("body"), bool(args.get("allow_protected")))

    @staticmethod
    def _guards(provider: str, eng, req, current):
        if provider == "unifi":
            return eng.run_guards(req, eng.context(req), current)
        return eng.run_guards(req, current)

    def _echo_args(self, provider: str, args: dict) -> dict:
        keys = ("resource", "operation", "id", "allow_wifi_disconnect") if provider == "unifi" \
            else ("zone", "operation", "id", "allow_protected")
        return {k: args.get(k) for k in keys if args.get(k) not in (None, "", False)}

    def preview(self, user: str, provider: str, args: dict, reason: str = "") -> dict:
        action = f"{provider}-preview"
        echo = self._echo_args(provider, args)
        try:
            self._preview_allowed(provider)
            eng, req = self._build(provider, args)
            current = eng.read_current(req)
            refusals, extra = self._guards(provider, eng, req, current)
            summary, diff = eng.describe(req, current)
        except (ChangeError, *NetError) as exc:
            aid = self.audit.record(user, provider, action, echo, reason, "refused", str(exc))
            return {"ok": False, "audit_id": aid, "refused": [str(exc)], **echo}
        if extra.get("proxy_change"):
            diff = [f"! {extra['proxy_change']}", *diff]
        detail = json.dumps({"summary": summary, "diff": diff[:60], "refused": refusals},
                            default=str)
        base = {**req.echo(), "summary": summary, "diff": diff}
        if refusals:
            aid = self.audit.record(user, provider, action, echo, reason, "refused", detail)
            return redact({"ok": False, "audit_id": aid, "refused": refusals, **base, **extra})
        state = state_hash(current)
        token = self.tokens.issue(Pending(provider, user, req.binding(state), state,
                                          self.clock() + TOKEN_TTL, summary, req, extra))
        aid = self.audit.record(user, provider, action, echo, reason, "ok", detail)
        out = redact({"ok": True, "audit_id": aid, **base, **extra})
        out["confirm_token"] = token  # after redact(): the name looks like a secret
        out["expires_in_seconds"] = TOKEN_TTL
        out["next"] = APPLY_NEXT
        return out

    def apply(self, user: str, provider: str, token: str, reason: str = "") -> dict:
        action = f"{provider}-apply"
        try:
            pending = self.tokens.take(provider, user, token)
        except ChangeError as exc:
            aid = self.audit.record(user, provider, action, {}, reason, "refused", str(exc))
            return {"ok": False, "audit_id": aid, "error": str(exc)}
        req = pending.request
        echo = {**req.echo(), "summary": pending.summary}
        params = {k: v for k, v in echo.items() if k != "path" and v is not None}
        with self._apply_locks[provider]:
            try:
                self._write_allowed(provider)
                eng = self._engine(provider)
                current = eng.read_current(req)
                state = state_hash(current)
                if state != pending.state or req.binding(state) != pending.binding:
                    raise ChangeError("the object changed since the preview; nothing was "
                                      "applied. Run the preview again.")
                refusals, _ = self._guards(provider, eng, req, current)
                if refusals:
                    raise ChangeError("refused by the safety guards: " + "; ".join(refusals))
            except (ChangeError, *NetError) as exc:
                aid = self.audit.record(user, provider, action, params, reason, "refused",
                                        str(exc))
                return {"ok": False, "audit_id": aid, "error": str(exc), **echo}
            aid = self.audit.record(user, provider, action, params, reason, "pending",
                                    f"sending: {pending.summary}")
            try:
                result = eng.send(req)
                readback = redact(eng.read_back(req, result))
            except (ChangeError, *NetError) as exc:
                self.audit.finish(aid, "error", f"{pending.summary}: {exc}")
                return {"ok": False, "audit_id": aid, "error": str(exc), **echo}
            self.audit.finish(aid, "ok", f"applied: {pending.summary}; read back: "
                              f"{json.dumps(readback, default=str)[:1500]}")
        self.notify(user, provider, pending.summary, aid)
        return {"ok": True, "audit_id": aid, **echo, "result": readback}

    def notify(self, user: str, provider: str, summary: str, audit_id: int) -> None:
        if not (self.cfg.ntfy_url and self.cfg.ntfy_token):
            log.warning("ntfy not configured; applied %s change not pushed", provider)
            return
        label = "UniFi" if provider == "unifi" else "Cloudflare"
        try:
            with httpx.Client(timeout=5, transport=self.ntfy_transport) as c:
                resp = c.post(
                    f"{self.cfg.ntfy_url}/{self.cfg.ntfy_topic}",
                    content=f"{summary} (by {user}, audit #{audit_id})".encode(),
                    headers={"Authorization": f"Bearer {self.cfg.ntfy_token}",
                             "Title": f"83rr control: {label} change applied",
                             "Tags": "satellite,control", "Priority": "3"},
                )
            if resp.status_code >= 400:
                log.warning("ntfy push failed: HTTP %s", resp.status_code)
        except httpx.HTTPError as exc:
            log.warning("ntfy push failed: %s", type(exc).__name__)
