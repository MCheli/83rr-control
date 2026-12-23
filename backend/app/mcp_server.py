"""The Control plane MCP connector: https://control.markcheli.com/mcp.

Read tools return what the page's read-only API returns (same Dashboard and
DataBoard, same caches). Write tools never touch the cluster themselves: like
the page's own actions API they sign a request with the caller's email and send
it to the action service (ActionsClient), which alone has write rights and keeps
its own allowlist, admission policies and audit log.

Sign-in is the shared mcp_oauth module (app/vendor/mcp_oauth, MCheli/mcp-oauth
v0.1.1): Google, the same allowlist as the page (CONTROL_ALLOWED_EMAILS), tokens
in SQLite on the history volume. The page's own /auth/callback hands MCP
sign-ins to it first (auth.py). One agent key (CONTROL_MCP_AGENT_KEY_SHA256, the
key itself is in 1Password) lets scripts call /mcp as CONTROL_MCP_AGENT_EMAIL. A
second key (CONTROL_MCP_POD_KEY_SHA256) is for the Claude Code pods on the home
k3s cluster: same email and tools, but the audit trail names the caller
"agent-pod" instead of "MCP agent key". A third (CONTROL_MCP_RESPONDER_KEY_SHA256) is
the Alert responder's (alert-* pod sessions the alert dispatcher starts): same email, but
named "alert-responder", allowed only reads, triage and restart/sync, and its restarts and
syncs carry "agent": "alert-responder" so the action service applies the responder's limits.
Any hash unset = that key is off.

Configuration: CONTROL_MCP_PUBLIC_URL (https://control.markcheli.com),
CONTROL_MCP_GOOGLE_REDIRECT_URI (<public>/auth/callback), CONTROL_MCP_DB
(/var/lib/control/mcp_oauth.db), CONTROL_MCP_AGENT_KEY_SHA256,
CONTROL_MCP_POD_KEY_SHA256 (SHA-256 hex of the pod key), CONTROL_MCP_AGENT_EMAIL,
CONTROL_TZ (America/New_York). /mcp is mounted only when Google sign-in
is configured (auth.py AuthSettings.configured).
"""

import hashlib
import hmac
import json
import logging
import os
import re
from typing import Any
from zoneinfo import ZoneInfo

import anyio
import httpx
from fastapi import FastAPI
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from sqlalchemy import create_engine

from . import mcp_net, session_checks, signing
from .actions_api import ACTIONS, NAME, ActionsClient
from .alerts import ALERTS_DESCRIPTION, AlertsError, NtfyReader, alerts_recent, ntfy_since
from .auth import AuthSettings
from .dashboard import Dashboard
from .data import METRICS, RANGES, BadRequest, DataBoard
from .incidents import STATUS_HELP, STATUSES, IncidentBoard, TriageError
from .issues import SITE as ISSUES_SITE
from .vendor.mcp_oauth import OAuthConfig, OAuthStore, current_email, current_token, mount_mcp

log = logging.getLogger(__name__)

READ = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True,
                       open_world_hint=False)
WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=False,
                        open_world_hint=False)
DESTRUCTIVE = ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=False,
                              open_world_hint=False)

INSTRUCTIONS = """\
83rr control: Mark's homelab control plane (the R630, k3s + Argo CD). control_summary \
is the place to start (its issues count is what the control page flags right now; \
control_issues lists each problem and control_permission_checks the permission check's \
steps); the other control_* read tools give one area each (apps, deploys, \
workloads, host, uptime, certificates, backups, security, logs, metrics, history); \
control_logs_search, control_logs_tail and control_logs_sources read the log lines \
themselves (apps and the R630's own script and cron logs such as the backup log, redacted), \
and alerts_recent reads the alerts that reach Mark's phone (ntfy, last 72 hours). The write \
tools (control_sync, control_restart, control_rollback, control_resume_autosync) go through \
the control-actions service with the caller's email: only allowlisted apps, every request \
audited (control_audit). Actions start and return at once with status "pending"; \
control_audit_entry(audit_id) shows how they finished. alerts_triage_list shows alert \
incidents (90 days) with their review status and note; alerts_triage_set records what an \
incident was and how it was checked (audited like the other writes); \
alerts_dispatch_status shows what the alert dispatcher sent (or would send) to Claude. \
The unifi_* tools \
read Mark's UniFi network (UDM SE gateway) and cloudflare_* his Cloudflare zones and DNS; \
cloudflare_security_overview / _events / _rules and cloudflare_traffic show what Cloudflare \
blocks or challenges, which protections are on and where visitors come from (read-only; \
available=false with the missing token permission until it is granted). DNS and UniFi \
changes take two steps: a *_preview tool returns a diff and a confirm token, and the \
*_apply tool may be called only after Mark has seen that diff and said yes in the \
conversation. Guards in the action service refuse changes that could cut off the LAN, the \
servers or the connectors' DNS names.\
"""

AUDITED = (
    "Runs through the control-actions service as the signed-in user: only apps on its "
    "allowlist (control_actions_catalog), never Argo CD, the edge, monitoring or this console; "
    "every request, refused or not, is written to its audit log (control_audit). Returns "
    "{audit_id, status, detail}; status is \"pending\" while the health gate runs, so check "
    "control_audit_entry(audit_id) for the outcome."
)
MAX_TRIAGE_BYTES = 60_000


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


POD_VIA = "agent-pod"
RESPONDER_VIA = "alert-responder"
# The only writes the Alert responder's key may make through the action service.
RESPONDER_WRITE = re.compile(r"/v1/actions/[a-z0-9][a-z0-9-]{0,62}/(restart|sync)")


def _sha256_matches(token: str, want: str) -> bool:
    want = (want or "").strip().lower()
    if not want or not token:
        return False
    return hmac.compare_digest(hashlib.sha256(token.encode()).hexdigest(), want)


def agent_key_verifier(key_sha256: str, email: str, pod_key_sha256: str = "",
                       responder_key_sha256: str = ""):
    """api_key_verifier for the agent key and the k3s pod key (SHA-256 hex each) -> email.

    Both keys act as the same email; _via tells them apart in the audit trail. An empty
    hash turns that key off. Both comparisons always run (constant time).
    """

    def verify(token: str) -> str | None:
        if not email or not token:
            return None
        agent = _sha256_matches(token, key_sha256)
        pod = _sha256_matches(token, pod_key_sha256)
        responder = _sha256_matches(token, responder_key_sha256)
        return email if (agent | pod | responder) else None

    return verify


def _via(pod_key_sha256: str = "", responder_key_sha256: str = "") -> str:
    """How the caller is connected, for the audit trail: alert-responder, agent-pod, MCP
    agent key or MCP (<client>)."""
    tok = current_token()
    if tok is None:
        return "MCP"
    if tok.via == "api_key":
        if _sha256_matches(tok.token, responder_key_sha256):
            return RESPONDER_VIA
        return POD_VIA if _sha256_matches(tok.token, pod_key_sha256) else "MCP agent key"
    return f"MCP ({tok.client_name or tok.client_id or 'connector'})"[:80]


def build_server(dashboard: Dashboard, data: DataBoard, actions: ActionsClient,
                 ntfy: NtfyReader | None, tz: ZoneInfo,
                 incidents: IncidentBoard | None = None, pod_key_sha256: str = "",
                 dispatch=None, responder_key_sha256: str = "", issues=None) -> MCPServer:
    server = MCPServer(name="83rr-control", instructions=INSTRUCTIONS)

    def via() -> str:
        return _via(pod_key_sha256, responder_key_sha256)

    async def read(fn, *args) -> dict:
        try:
            return await anyio.to_thread.run_sync(fn, *args)
        except BadRequest as exc:
            raise ToolError(str(exc)) from exc

    def pick(listing: dict, key: str, name: str | None) -> dict:
        if not name:
            return listing
        return {**listing, key: [r for r in listing.get(key) or [] if r.get("name") == name]}

    # ---- read ---------------------------------------------------------------

    @server.tool(annotations=READ)
    async def control_summary() -> dict[str, Any]:
        """Overall homelab health at a glance: Argo CD app counts by sync and health, pods
        (not ready, restarting, total restarts), host CPU/memory and fullest disk, and alert
        counts for the last 24 hours. Restarts within 15 minutes of the node booting don't
        count as restarting once the pod is ready again (boot_restarted counts those pods).
        issues: how many problems the control page shows right now (the status pill's and the
        Sessions page's "Broken" / "Needs a look" banners) with their titles; control_issues has
        the details. Start here. Read-only."""
        out = dict(await read(dashboard.summary))
        if issues is not None:
            try:
                out["issues"] = await anyio.to_thread.run_sync(issues.counts)
            except Exception as exc:  # noqa: BLE001 - the counts never break the summary
                log.warning("control_summary: issues unavailable: %s", exc)
                out["issues"] = {"available": False, "error": type(exc).__name__}
        return out

    @server.tool(annotations=READ)
    async def control_apps(app: str | None = None) -> dict[str, Any]:
        """Every Argo CD Application: sync and health status, revision, image(s), last sync,
        auto-sync state and pods. app: one Application name to return only that one.
        Read-only."""
        return pick(await read(dashboard.apps), "apps", app)

    @server.tool(annotations=READ)
    async def control_deploys() -> dict[str, Any]:
        """Recent deploys: Argo CD sync history across apps (revision, image, when, result),
        newest first. Read-only."""
        return await read(dashboard.deploys)

    @server.tool(annotations=READ)
    async def control_workloads(app: str | None = None) -> dict[str, Any]:
        """Pods by namespace (phase, readiness, restarts, age, CPU and memory use), the k3s
        node and recent Kubernetes events. app: a namespace to return only its pods.
        Read-only."""
        return pick(await read(dashboard.workloads), "namespaces", app)

    @server.tool(annotations=READ)
    async def control_host() -> dict[str, Any]:
        """The R630 host from Prometheus: CPU, memory, load, filesystems, network and uptime,
        plus the 15 pods using the most memory. Read-only."""
        return await read(dashboard.host)

    @server.tool(annotations=READ)
    async def control_alerts() -> dict[str, Any]:
        """The control page's alerts panel: the latest ntfy homelab alerts with counts. For
        filtering by time, priority or text use alerts_recent. Read-only."""
        return await read(dashboard.alerts)

    @server.tool(annotations=READ)
    async def control_links() -> dict[str, Any]:
        """Links to the homelab's other consoles (Argo CD, Grafana, OpenSearch Dashboards,
        Uptime Kuma, ntfy, Dependency-Track...). Read-only."""
        return await read(dashboard.links)

    @server.tool(annotations=READ)
    async def control_map() -> dict[str, Any]:
        """The cluster map: namespaces with their workloads, replica sets and pods and each
        one's CPU/memory use, as the page's Map draws it. Large; prefer control_workloads
        for a list. Read-only."""
        return await read(dashboard.map)

    @server.tool(annotations=READ)
    async def control_uptime() -> dict[str, Any]:
        """Uptime Kuma: up/down counts and every monitor's status, 24-hour and 30-day uptime
        and recent heartbeats, down monitors first. Read-only."""
        return await read(data.uptime)

    @server.tool(annotations=READ)
    async def control_certs() -> dict[str, Any]:
        """TLS certificates served by the edge: host, issuer and days until expiry.
        Read-only."""
        return await read(data.certs)

    @server.tool(annotations=READ)
    async def control_backups() -> dict[str, Any]:
        """Backups: the nightly NAS backup, the off-site restic backup to R2 and the AI
        Context sync jobs, each with last success, age and whether it is overdue. Read-only."""
        return await read(data.backups)

    @server.tool(annotations=READ)
    async def control_security() -> dict[str, Any]:
        """Security: Dependency-Track findings (portfolio and per project, critical first),
        fail2ban bans (24 h / 7 d, currently banned IPs) and Postgres auth failures from
        OpenSearch. Read-only."""
        return await read(data.security)

    @server.tool(annotations=READ)
    async def control_logs() -> dict[str, Any]:
        """Log summary from OpenSearch: error and warning counts for the last hour and 24
        hours, in total and per app (noisiest first), with OpenSearch Discover links.
        Counts only: control_logs_search and control_logs_tail return the lines. Read-only."""
        return await read(data.logs_summary)

    @server.tool(annotations=READ)
    async def control_logs_search(query: str | None = None, source: str | None = None,
                                  level: str | None = None, since: str = "24h",
                                  limit: int = 50) -> dict[str, Any]:
        """Search the log lines themselves (newest first) in OpenSearch: every k3s app,
        the remaining Docker containers, Plex, Seafile, fail2ban and the R630's own script
        and cron log files (container_name host-<file>, e.g. host-backup for
        backup.log, host-backup-steps, host-apply). query: words or a simple query string
        ("rsync AND error", "\"exit 23\""); source: one app (container_name), k8s
        namespace or host file path; level: error, warning (warnings and worse), info or
        debug; since: 30m, 6h, 7d (at most 90d) or an ISO time; limit 1-200. Lines are
        redacted (tokens, passwords, keys) and cut at 2000 characters. Read-only."""
        return await read(data.logs_search, query, source, level, since, limit)

    @server.tool(annotations=READ)
    async def control_logs_tail(source: str, lines: int = 100,
                                since: str = "7d") -> dict[str, Any]:
        """The last lines (oldest first) of one app or log file, as read into
        OpenSearch: source is a container_name (see control_logs_sources; host files are
        host-<file>, e.g. host-backup), a k8s namespace or a host file path such as
        /home/mcheli/83rr-poweredge/logs/backup.log. lines 1-500 (default 100); since
        limits how far back (default 7d, at most 90d). Redacted like control_logs_search.
        Read-only."""
        return await read(data.logs_tail, source, lines, since)

    @server.tool(annotations=READ)
    async def control_logs_sources(since: str = "24h") -> dict[str, Any]:
        """Which apps and host log files have lines in OpenSearch: container_name, line
        count and last line time over since (default 24h, at most 90d), the family
        (homelab = pods and containers, host = the R630's own log files) and, for host
        files, the file path. Use a name here as source in control_logs_search /
        control_logs_tail. Read-only."""
        return await read(data.logs_sources, since)

    @server.tool(annotations=READ, description=(
        f"Time series from Prometheus. metric: one of {', '.join(METRICS)}. range: one of "
        f"{', '.join(RANGES)} (default 1h). app: a namespace, for pod_cpu/pod_memory only "
        "(per pod instead of the top namespaces). Points are [unix time, value]. Read-only."
    ))
    async def control_metrics(metric: str, range: str = "1h", app: str | None = None
                              ) -> dict[str, Any]:
        return await read(data.metrics_series, metric, range, app or None)

    @server.tool(annotations=READ)
    async def control_history(kind: str, days: int = 7) -> dict[str, Any]:
        """Event history kept by the control page (90 days, longer than ntfy's 72 hours or
        Argo CD's last 10 syncs). kind: alerts, deploys or restarts. days: 1-90 (default 7).
        Returns per-day counts and the events. Read-only."""
        if kind not in ("alerts", "deploys", "restarts"):
            raise ToolError("kind must be alerts, deploys or restarts")
        return await read(data.history, kind, days)

    if issues is not None:
        async def control_issues(include_panels: bool = True) -> dict[str, Any]:
            return await anyio.to_thread.run_sync(issues.everything, bool(include_panels))

        async def control_permission_checks() -> dict[str, Any]:
            s = await anyio.to_thread.run_sync(issues.session_state)
            if not s["available"]:
                return {"available": False, "error": s["error"]}
            # stale: session-dispatch is slow or failing, these are the last known steps.
            fresh = {"stale": True, "error": s["error"], "as_of": s["as_of"]} if s.get(
                "stale") else {"stale": False}
            return {"available": True, **fresh, "link": f"{ISSUES_SITE}/sessions/checks",
                    **session_checks.permission_checks(s["state"])}

        server.add_tool(control_issues, annotations=READ, description=(
            "Every problem the control page (server.ops.markcheli.com) shows Mark right now, "
            "computed by the same code that draws the page. issues: the banners, each with area "
            "(health = the top bar's status pill and the Overview hero, e.g. '2 apps degraded'; "
            "sessions = the Sessions page's 'Broken: ...' / 'Needs a look: ...' banners, e.g. "
            "'Broken: Permission check'), key, severity (bad = red, warn = amber), title (the "
            "page's words), detail (e.g. which apps, the verdict and what to do), since (when "
            "known, UTC), link (the page with the details) and shown_on. count / bad / warn count "
            "them; pill is the status pill's level and headline. panel_warnings "
            "(include_panels=true, the default): what the other tabs colour red or amber, with "
            "their thresholds: Uptime Kuma monitors down, backups failing or late, certificates "
            "within 21 days of expiry, Dependency-Track critical/high findings, Postgres auth "
            "failures, error-log spikes, firing unreviewed alerts (priority >= 3) and sources "
            "not connected; panel_errors names a tab that couldn't be read. sessions_source says "
            "whether session-dispatch answered. For the permission check's steps use "
            "control_permission_checks. Read-only."))
        server.add_tool(control_permission_checks, annotations=READ, description=(
            "The control page's Permission checks page (/sessions/checks): the scheduled check "
            "(every_h hours, or by hand) that a Mac mini Claude Code session can do the steps "
            "real sessions need (home network, ssh, kubectl, gh, 1Password, Tasks, signing, "
            "tools, Write/Read in its worktree...). verdict: the Sessions page's level (ok, "
            "warn, fail) and text, e.g. 'Failed: write'. latest: the newest finished run (name, "
            "trigger, started_at, finished_at, outcome, summary, passed / total). checks: each "
            "step (failing first) with id, what, how, outcome (passed, refused = blocked by "
            "permissions, failed, not run), ok, allowed, exit, result, error (the output when it "
            "didn't pass), last_run_at, last_passed_at and failing_since. failing: the ids that "
            "didn't pass. recent_runs: the last 14 runs, newest first. running_now: a run in "
            "progress. stale=true (with error and as_of) when session-dispatch is slow or failing "
            "and these are the last known steps; available=false with error when it doesn't "
            "answer and nothing is cached. "
            "Read-only."))

    if ntfy is not None:
        async def alerts_recent_tool(since: str = "24h", min_priority: int = 1, limit: int = 50,
                                     contains: str | None = None, include_noise: bool = True
                                     ) -> dict[str, Any]:
            try:
                return await alerts_recent(ntfy, tz, since, min_priority, limit, contains,
                                           include_noise)
            except AlertsError as exc:
                raise ToolError(str(exc)) from exc

        server.add_tool(alerts_recent_tool, name="alerts_recent",
                        description=ALERTS_DESCRIPTION.strip(), annotations=READ)

    # ---- alert dispatcher (alert_dispatch.py) -----------------------------------

    if dispatch is not None:
        async def alerts_dispatch_status(decisions: int = 30) -> dict[str, Any]:
            out = dict(await anyio.to_thread.run_sync(dispatch.status))
            n = max(1, min(int(decisions or 30), 200))
            out["recent_decisions"] = (out.get("recent_decisions") or [])[:n]
            return out

        server.add_tool(alerts_dispatch_status, annotations=READ, description=(
            "Status of the alert dispatcher, which sends real homelab alerts (ntfy topic "
            "homelab: priority >= 4, or priority 3 reporting FAILED or drift; not deploy noise, "
            "not the weekly route tests) and Argo CD apps that stay Degraded, Missing or "
            "OutOfSync for 20 minutes (source argocd, once per episode; apps in argo_waiting or "
            "with a 'Waiting on Mark: Tasks #n' triage note are skipped) to Claude's "
            "Alert responder within about two minutes (fire_target \"bus\": a k3s pod session "
            "started through Session dispatch, named in last_fire.session_id; or \"routine\": "
            "the Claude routine fire API). Returns enabled, fire_target, dry_run (true until "
            "the target's Secret exists: decisions are recorded as \"would fire\" and nothing "
            "is called), caps (debounce 90 s after an incident's first alert, each "
            "incident at most once per 6 h, max fires per hour and per day, min seconds between "
            "fires), used (fires in the last hour / 24 h), can_fire_now and not_now_because, "
            "blocked (the target refused with 400/401/403/404), last_error, pending and held "
            "incident ids, last_fire (with its full text), recent_fires, recent_decisions "
            "(newest first: pending, would fire, fired, held, skipped, each with its reason; "
            "decisions: how many, default 30), responder_fixes (the Alert responder's restarts "
            "and syncs in the last 24 h from the audit log: audit_id, app, action, result, "
            "reason; check each against its incident's FIX: note and the app's health) and "
            "handled (incident id -> sent / would_send / held). intake shows the live ntfy "
            "stream and the last offer. Read-only."))

    # ---- alert triage ---------------------------------------------------------

    if incidents is not None:
        max_days = data.settings.history_days

        def since_epoch(value: str | None) -> float:
            raw = (value or "7d").strip()
            try:
                out = ntfy_since(raw, tz)
            except AlertsError as exc:
                raise ToolError("since must be a duration like 12h, 3d or 30d, a unix time, or "
                                "an ISO date/time like 2026-12-05T06:00") from exc
            if not out.isdigit():
                raise ToolError("since must be a duration, a unix time or an ISO date/time")
            return max(float(out), incidents.clock() - max_days * 86400)

        def statuses(value: str | list[str] | None) -> list[str] | None:
            if value is None or value == "":
                return None
            items = value if isinstance(value, list) else str(value).split(",")
            items = [s.strip().lower() for s in items if s and s.strip()]
            bad = [s for s in items if s not in STATUSES]
            if bad:
                raise ToolError(f"status must be among {', '.join(STATUSES)} (got {bad[0]})")
            return items or None

        async def alerts_triage_list(since: str = "7d", status: str | list[str] | None = None,
                                     include_reviewed: bool = False, source: str | None = None,
                                     limit: int = 50) -> dict[str, Any]:
            start = since_epoch(since)
            lim = max(1, min(int(limit or 50), 200))
            out = await anyio.to_thread.run_sync(lambda: incidents.listing(
                start, status=statuses(status), include_reviewed=include_reviewed,
                source=source or None, limit=lim, max_alerts=10))
            while (len(json.dumps(out, ensure_ascii=False, default=str).encode())
                   > MAX_TRIAGE_BYTES and len(out["incidents"]) > 1):
                out["incidents"] = out["incidents"][: len(out["incidents"]) * 3 // 4]
                out["cut_to_fit"] = (f"answer capped at about {MAX_TRIAGE_BYTES // 1000} KB; "
                                     "narrow since/status/source or lower limit")
            out["returned"] = len(out["incidents"])
            return out

        async def alerts_triage_set(incident_id: str, status: str, note: str | None = None
                                    ) -> dict[str, Any]:
            email = current_email()
            via_ = via()
            try:
                return await anyio.to_thread.run_sync(
                    lambda: incidents.set(email, incident_id, status, note, via_, max_days))
            except TriageError as exc:
                raise ToolError(f"{exc.detail} (HTTP {exc.http})") from exc

        server.add_tool(alerts_triage_list, annotations=READ, description=(
            "Alert incidents with their triage state, from the control page's own 90-day alert "
            "store (every ntfy push to topic homelab, so older than ntfy's 72 hours). An "
            "incident groups an alert, its repeats and the recovery that answers it (cron "
            "failed/recovered, Uptime Kuma Down/Up, Grafana FIRING/RESOLVED with the same rule "
            "and labels, UPS lost/connected); its id is the ntfy id of its first alert. "
            "Argo CD incidents the alert dispatcher sent (an app Degraded, Missing or OutOfSync "
            "for 20 min; source argocd, id argo_<app>_<h|s><hash>) are listed too. "
            + STATUS_HELP + " Each incident has status, triage (note, set_by, via, set_at, "
            "audit_id and the history of changes, or null if never triaged), recovered "
            "(a recovery push arrived), recovery_id, needs_review (recovered but still open), "
            "reviewed (resolved or ignored), refired_after_review, review_label, state "
            "(firing, recovered, or quiet = no recovery and nothing for 24 h), max_priority, "
            "source, first_at/last_at (UTC) and its newest alerts (up to 10). "
            "since: a duration (12h, 3d, 30d; default 7d), a unix time or an ISO date/time "
            "(US Eastern unless it has an offset), at most 90 days back. status: one status or "
            "a list/comma list to return only those. include_reviewed: false (default) leaves "
            "out resolved and ignored incidents unless status asks for them. source: opensearch, "
            "uptime-kuma, grafana, cron, dependency-track, watchtower, ups, contact-form, argocd "
            "or other. limit 1-200 (default 50). Needing attention first. Read-only."))
        server.add_tool(alerts_triage_set, annotations=WRITE, description=(
            "Set the triage status and note of one alert incident, so Mark can see what "
            "happened. incident_id: the incident's id or the ntfy id of any alert in it "
            "(from alerts_triage_list or alerts_recent). status: open, investigating, "
            "resolved or ignored. " + STATUS_HELP + " note (up to 1,000 characters; required "
            "for resolved and ignored): say what happened, the cause or why it no longer "
            "matters, and how you checked it (e.g. 'kuma-push-ark failed while the ARK pod "
            "restarted for the image bump at 02:20; recovered on the next run, checked the "
            "cron log and the pod's restart time'). Never mark an incident resolved without "
            "checking. Runs through the control-actions service as the signed-in user and is "
            "written to its audit log (control_audit, action alert-triage) with the reason "
            "prefixed by how you are connected. Returns the stored record with its history "
            "and audit_id."))

    # ---- action service -----------------------------------------------------

    async def call(method: str, path: str, body: dict | None = None,
                   params: dict | None = None) -> tuple[int, Any]:
        email = current_email()
        if method != "GET" and via() == RESPONDER_VIA and not RESPONDER_WRITE.fullmatch(path):
            raise ToolError("the Alert responder may only read, triage, restart or sync")
        raw = json.dumps(body, sort_keys=True).encode() if body is not None else b""
        try:
            return await anyio.to_thread.run_sync(
                lambda: actions.call(method, path, email, raw, params=params)
            )
        except (httpx.HTTPError, signing.SignatureError) as exc:
            raise ToolError(f"action service unavailable: {type(exc).__name__}") from exc

    async def act(app: str, action: str, reason: str | None, revision_id: int | None = None
                  ) -> dict[str, Any]:
        if not NAME.match(app or "") or action not in ACTIONS:
            raise ToolError("unknown app or action")
        who = via()
        if who == RESPONDER_VIA and action not in ("restart", "sync"):
            raise ToolError("the Alert responder may only restart or sync")
        body: dict = {"reason": f"[{who}] {reason or ''}".strip()[:500]}
        if who == RESPONDER_VIA:
            # Signed with the body: control-actions applies the responder's limits to it.
            body["agent"] = RESPONDER_VIA
        if revision_id is not None:
            body["revision_id"] = revision_id
        status, data_ = await call("POST", f"/v1/actions/{app}/{action}", body)
        out = data_ if isinstance(data_, dict) else {"detail": str(data_)[:300]}
        return {**out, "http_status": status}

    # UniFi (unifi_*) and Cloudflare (cloudflare_*): reads, previews and applies, all
    # through the action service, which alone holds their credentials (mcp_net.py).
    mcp_net.register(server, call, via)

    @server.tool(annotations=READ)
    async def control_actions_catalog() -> dict[str, Any]:
        """What the write tools may act on: each allowlisted app with its sync/health,
        auto-sync state (pinned = paused by a rollback), whether an action is running, and its
        rollback revisions (ids for control_rollback); plus the protected apps that can never
        be acted on. Read-only."""
        status, out = await call("GET", "/v1/catalog")
        if status != 200:
            raise ToolError(f"action service answered HTTP {status}: {out}")
        return out

    @server.tool(annotations=READ)
    async def control_audit(limit: int = 50) -> dict[str, Any]:
        """The action service's audit log, newest first: who ran which action on which app,
        when, why, and how it ended (pending, ok, error, refused). limit 1-500 (default 50).
        Read-only."""
        status, out = await call("GET", "/v1/audit", params={"limit": max(1, min(limit, 500))})
        if status != 200:
            raise ToolError(f"action service answered HTTP {status}: {out}")
        return out if isinstance(out, dict) else {"entries": out}

    @server.tool(annotations=READ)
    async def control_audit_entry(audit_id: int) -> dict[str, Any]:
        """One audit log entry by id, e.g. to see how an action you started finished.
        Read-only."""
        status, out = await call("GET", f"/v1/audit/{int(audit_id)}")
        if status != 200:
            raise ToolError(f"action service answered HTTP {status}: {out}")
        return out

    # ---- write --------------------------------------------------------------

    async def control_sync(app: str, reason: str | None = None) -> dict[str, Any]:
        return await act(app, "sync", reason)

    async def control_restart(app: str, reason: str | None = None) -> dict[str, Any]:
        return await act(app, "restart", reason)

    async def control_rollback(app: str, revision_id: int, reason: str | None = None
                               ) -> dict[str, Any]:
        return await act(app, "rollback", reason, revision_id)

    async def control_resume_autosync(app: str, reason: str | None = None) -> dict[str, Any]:
        return await act(app, "resume_autosync", reason)

    server.add_tool(control_sync, annotations=WRITE, description=(
        "Sync an Argo CD Application now (with hooks) to its target revision, then wait for "
        "Synced + Healthy. app: the Application name; reason: why (kept in the audit log). "
        + AUDITED))
    server.add_tool(control_restart, annotations=WRITE, description=(
        "Rollout-restart every Deployment and StatefulSet of an app (new pods, same image), "
        "then wait until the rollout is done. app: the Application name; reason: why. "
        + AUDITED))
    server.add_tool(control_rollback, annotations=DESTRUCTIVE, description=(
        "Roll an app back to an earlier Argo CD revision, as Argo CD's own rollback does: "
        "auto-sync is paused first (so Image Updater won't undo it) and stays paused until "
        "control_resume_autosync. revision_id: an id from control_actions_catalog's revisions. "
        "reason: why. " + AUDITED))
    server.add_tool(control_resume_autosync, annotations=WRITE, description=(
        "Resume auto-sync on an app a rollback paused (pinned), so Argo CD and Image Updater "
        "bring it back to the latest revision; waits for Synced. app: the Application name; "
        "reason: why. " + AUDITED))

    return server


def mount(app: FastAPI, dashboard: Dashboard, data: DataBoard, cfg: AuthSettings,
          actions: ActionsClient, *, engine=None, identity_fetcher=None,
          ntfy: NtfyReader | None = None, agent_key_sha256: str | None = None,
          agent_email: str | None = None, incidents: IncidentBoard | None = None,
          pod_key_sha256: str | None = None, dispatch=None,
          responder_key_sha256: str | None = None, issues=None):
    """Mount /mcp and its authorization server on `app`; None when sign-in isn't configured."""
    if not cfg.configured or _env("CONTROL_MCP_ENABLED", "true").lower() == "false":
        log.info("MCP connector off (Google sign-in not configured)")
        return None
    public = _env("CONTROL_MCP_PUBLIC_URL", "https://control.markcheli.com").rstrip("/")
    tz = ZoneInfo(_env("CONTROL_TZ", "America/New_York"))
    if ntfy is None and dashboard.settings.ntfy_token:
        ntfy = NtfyReader(base_url=dashboard.settings.ntfy_url, topic=dashboard.settings.ntfy_topic,
                          token=dashboard.settings.ntfy_token)
    key_hash = agent_key_sha256 if agent_key_sha256 is not None else _env(
        "CONTROL_MCP_AGENT_KEY_SHA256")
    pod_hash = pod_key_sha256 if pod_key_sha256 is not None else _env(
        "CONTROL_MCP_POD_KEY_SHA256")
    responder_hash = responder_key_sha256 if responder_key_sha256 is not None else _env(
        "CONTROL_MCP_RESPONDER_KEY_SHA256")
    email = (agent_email or _env("CONTROL_MCP_AGENT_EMAIL")
             or (cfg.allowed_emails[0] if cfg.allowed_emails else "")).lower()
    config = OAuthConfig(
        app_name="83rr control",
        public_base_url=public,
        google_client_id=cfg.client_id,
        google_client_secret=cfg.client_secret,
        google_redirect_uri=_env("CONTROL_MCP_GOOGLE_REDIRECT_URI", f"{public}/auth/callback"),
        state_secret=cfg.session_secret.decode(),
        is_allowed=cfg.email_allowed,
        api_key_verifier=(agent_key_verifier(key_hash, email, pod_hash, responder_hash)
                          if key_hash or pod_hash or responder_hash else None),
        scope="control",
        token_prefix="ctl",
        identity_fetcher=identity_fetcher,
    )
    if engine is None:
        db = _env("CONTROL_MCP_DB", "/var/lib/control/mcp_oauth.db")
        engine = create_engine(f"sqlite:///{db}")
    store = OAuthStore(engine, table_prefix="mcp_oauth_")
    server = build_server(dashboard, data, actions, ntfy, tz, incidents, pod_hash,
                          dispatch=dispatch, responder_key_sha256=responder_hash,
                          issues=issues)
    return mount_mcp(app, server, config, store)
