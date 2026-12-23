"""Every problem the control page shows, computed once on the server.

Three kinds, each with the page's own wording:

- health: the top bar's status pill and the Overview hero ("2 apps degraded", "UPS on
  battery"...). GET /api/issues serves these and the page's useHealth only draws them.
- sessions: the Sessions page's "Broken" / "Needs a look" banners (session_checks.py; the page
  gets them in /api/sessions). Signed-in only on the page, as session data is private.
- panel: the warnings other tabs colour red or amber (an Uptime Kuma monitor down, a backup
  failing or late, a certificate close to expiry, error-log spikes, firing alerts, critical
  findings, a source not connected), with the thresholds those tabs use.

The MCP connector's control_issues, control_permission_checks and control_summary's `issues`
read from here, from the same Dashboard/DataBoard caches and session-dispatch state as the page.
"""

import logging
import os
import time
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

import httpx

from . import session_checks
from .cache import REFRESHING, WAIT_S, SourceCache

log = logging.getLogger(__name__)

SITE = os.environ.get("CONTROL_SITE_URL", "https://server.ops.markcheli.com").rstrip("/")
SESSIONS_TIMEOUT = 6.0
SESSIONS_TTL = 20.0
# After a failed /api/state call, wait this long before calling session-dispatch again (#559).
SESSIONS_RETRY = 30.0


class SessionsUnavailable(Exception):
    """session-dispatch didn't give a usable /api/state; str() is the page's wording."""


def pct(n: float) -> str:
    """JavaScript's n.toFixed(0) + '%' (half away from zero on the exact binary value)."""
    return f"{Decimal(n).quantize(Decimal(1), rounding=ROUND_HALF_UP)}%"


def _n(count: int, word: str) -> str:
    return f"{count} {word}{'s' if count > 1 else ''}"


def _upper(s: str) -> str:
    return s[:1].upper() + s[1:]


def _issue(key: str, tone: str, text: str, to: str | None = None, *, detail: str | None = None,
           since: str | None = None) -> dict:
    return {"key": key, "tone": tone, "text": text, "to": to, "detail": detail, "since": since}


def _iso(epoch: float | None) -> str | None:
    return datetime.fromtimestamp(epoch, UTC).isoformat().replace("+00:00", "Z") if epoch else None


def _names(items: list[str], limit: int = 12) -> str:
    more = len(items) - limit
    return ", ".join(items[:limit]) + (f" (+{more} more)" if more > 0 else "")


# ---- the top bar and Overview -----------------------------------------------------------


def recent_high(incidents: list[dict], now: float) -> list[dict]:
    """Incidents still firing, not reviewed, priority >= 4, last message under an hour old."""
    return [i for i in incidents if i.get("attention") and not i.get("recovered")
            and (i.get("max_priority") or 0) >= 4 and now - (i.get("last_epoch") or 0) < 3600]


def health_issues(summary: dict, host: dict | None, incidents: list[dict], now: float,
                  apps: list[dict] | None = None, pods: list[dict] | None = None) -> list[dict]:
    """The status pill's issues, bad first (the order the page shows them). apps / pods (the
    Dashboard's lists) only add names to `detail`."""
    out: list[dict] = []
    apps = apps or []
    pods = [p for p in pods or [] if p.get("phase") != "Succeeded"]
    a = summary.get("apps") or {}
    if a.get("available"):
        for key, n, tone, word, to, match in (
            ("apps_degraded", a.get("degraded"), "bad", "degraded", "/apps?health=Degraded",
             lambda x: x.get("health") in ("Degraded", "Missing", "Unknown")),
            ("apps_out_of_sync", a.get("out_of_sync"), "warn", "out of sync",
             "/apps?sync=OutOfSync", lambda x: x.get("sync") == "OutOfSync"),
            ("apps_progressing", a.get("progressing"), "warn", "progressing",
             "/apps?health=Progressing", lambda x: x.get("health") == "Progressing"),
        ):
            if n:
                names = [f"{x['name']} ({x.get('health')}, {x.get('sync')})" for x in apps
                         if match(x)]
                out.append(_issue(key, tone, f"{_n(n, 'app')} {word}", to,
                                  detail=_names(names) or None))
    else:
        out.append(_issue("argocd_unavailable", "warn", "Argo CD status unavailable"))
    p = summary.get("pods") or {}
    if p.get("available"):
        if p.get("restarting"):
            names = [f"{x['namespace']}/{x['name']}" for x in pods if x.get("restarting")]
            out.append(_issue("pods_restarting", "bad", f"{_n(p['restarting'], 'pod')} restarting",
                              "/infrastructure", detail=_names(names) or None))
        if p.get("not_ready"):
            names = [f"{x['namespace']}/{x['name']}" for x in pods if not x.get("is_ready")]
            out.append(_issue("pods_not_ready", "warn", f"{_n(p['not_ready'], 'pod')} not ready",
                              "/infrastructure", detail=_names(names) or None))
    h = summary.get("host") or {}
    if h.get("available"):
        disk = h.get("disk_max_percent")
        if disk is not None and disk >= 85:
            out.append(_issue("disk_full", "bad" if disk >= 90 else "warn",
                              f"{h.get('disk_max_mount')} is {pct(disk)} full", "/infrastructure"))
        if (h.get("memory_percent") or 0) >= 95:
            out.append(_issue("memory_high", "bad", f"Memory at {pct(h['memory_percent'])}",
                              "/infrastructure"))
        if (h.get("cpu_percent") or 0) >= 90:
            out.append(_issue("cpu_high", "warn", f"CPU at {pct(h['cpu_percent'])}",
                              "/infrastructure"))
    hd = (host or {}).get("host") or {}
    ups = hd.get("ups")
    if ups and (not ups.get("up") or ups.get("on_battery")):
        out.append(_issue("ups", "bad", "UPS on battery" if ups.get("up") else "UPS not reporting",
                          "/infrastructure"))
    for r in hd.get("raid") or []:
        if r.get("disks_failed"):
            out.append(_issue(f"raid_{r.get('device')}", "bad",
                              f"RAID {r.get('device')}: {r['disks_failed']} disk failed",
                              "/infrastructure"))
    if (hd.get("edac") or {}).get("uncorrectable"):
        out.append(_issue("ecc", "bad", "Uncorrectable ECC memory errors", "/infrastructure"))
    hot = recent_high(incidents, now)
    if hot:
        n = len(hot)
        out.append(_issue("alerts_high", "warn",
                          f"{n} high-priority alert{'s' if n > 1 else ''} in the last hour",
                          "/alerts", detail=_names([str(i.get("title")) for i in hot]),
                          since=_iso(min(i.get("first_epoch") or 0 for i in hot) or None)))
    return sorted(out, key=lambda i: 0 if i["tone"] == "bad" else 1)


def verdict(issues: list[dict]) -> dict:
    """The pill: level ok / warn / bad and its headline."""
    if not issues:
        return {"level": "ok", "headline": "All systems healthy"}
    level = "bad" if any(i["tone"] == "bad" for i in issues) else "warn"
    first = _upper(issues[0]["text"])
    more = f" · +{len(issues) - 1} more" if len(issues) > 1 else ""
    return {"level": level, "headline": first + more}


# ---- other tabs' warnings ---------------------------------------------------------------


def _list(data: Any, *keys: str) -> list:
    """The frontend's listOf: the data itself if it's a list, else its first list-valued key."""
    if isinstance(data, list):
        return data
    for k in keys:
        v = (data or {}).get(k) if isinstance(data, dict) else None
        if isinstance(v, list):
            return v
    return []


def uptime_warnings(data: dict) -> list[dict]:
    out = []
    for m in _list(data, "monitors"):
        st = m.get("status")
        if st in ("down", "pending"):
            out.append(_issue(f"uptime_{m.get('id')}", "bad" if st == "down" else "warn",
                              f"Uptime Kuma: {m.get('name')} is {st}", "/uptime",
                              detail=m.get("message"), since=m.get("last_check")))
    return out


def backup_warnings(data: dict, now: float) -> list[dict]:
    out = []
    for j in _list(data, "jobs", "backups"):
        age = j.get("age_hours")
        if age is None and j.get("last_run"):
            age = (now - session_checks._t(j["last_run"])) / 3600
        res = str(j.get("result") or j.get("status") or "").lower()
        if "fail" in res or "error" in res:
            tone = "bad"
        elif res in ("stale", "never ran"):
            tone = "warn"
        elif res == "unknown" or age is None:
            tone = "muted"
        elif age > 48:
            tone = "bad"
        elif age > 26:
            tone = "warn"
        else:
            tone = "ok"
        if tone in ("bad", "warn"):
            label = j.get("label") or j.get("name")
            age_txt = f", last run {age:.0f} h ago" if age is not None else ""
            out.append(_issue(f"backup_{j.get('name')}", tone,
                              f"Backup {label}: {res or 'late'}{age_txt}", "/backups",
                              since=j.get("last_success")))
    return out


def cert_warnings(data: dict, now: float) -> list[dict]:
    out = []
    for c in _list(data, "certs", "certificates", "hosts"):
        days = c.get("days_left")
        if days is None and c.get("not_after"):
            days = int((session_checks._t(c["not_after"]) - now) // 86400)
        err = c.get("error")
        if err:
            tone = "bad"
        elif days is None:
            continue
        else:
            tone = "bad" if days < 7 else "warn" if days < 21 else None
        if tone:
            text = (f"Certificate {c.get('host')}: {err}" if err
                    else f"Certificate {c.get('host')} expires in {days} days")
            out.append(_issue(f"cert_{c.get('host')}", tone, text, "/security"))
    return out


def security_warnings(data: dict) -> list[dict]:
    out = []
    dt = data.get("dependency_track") or None
    projects = _list(dt, "projects")
    if projects:
        crit = sum(p.get("critical") or 0 for p in projects)
        high = sum(p.get("high") or 0 for p in projects)
    elif dt and dt.get("portfolio"):
        crit, high = dt["portfolio"].get("critical") or 0, dt["portfolio"].get("high") or 0
    else:
        crit = high = 0
    if crit or high:
        worst = [f"{p.get('name')} ({p.get('critical') or 0}/{p.get('high') or 0})"
                 for p in sorted(projects, key=lambda p: (-(p.get("critical") or 0),
                                                          -(p.get("high") or 0)))
                 if p.get("critical") or p.get("high")]
        out.append(_issue("deptrack", "bad" if crit else "warn",
                          f"Dependency-Track: {crit} critical / {high} high findings", "/security",
                          detail=("critical/high by project: " + _names(worst, 8)) if worst
                          else None))
    auth = data.get("auth_failures")
    n = auth if isinstance(auth, (int, float)) else (
        (auth or {}).get("postgres_24h") if isinstance(auth, dict) else None)
    if n:
        out.append(_issue("postgres_auth", "warn",
                          f"{int(n)} Postgres auth failure{'s' if n != 1 else ''} in 24 h",
                          "/security"))
    return out


def spike_warnings(data: dict) -> list[dict]:
    return [_issue(f"spike_{s.get('app')}", "warn",
                   f"Error spike: {s.get('app')} logged {s.get('error_1h')} errors in the last "
                   f"hour ({s.get('ratio')}x its usual rate)", "/logs")
            for s in _list(data, "spikes")]


def alert_warnings(incidents: list[dict]) -> list[dict]:
    """The Overview's Active alerts panel: firing, not reviewed, priority >= 3."""
    return [_issue(f"alert_{i.get('id')}", "bad" if (i.get("max_priority") or 0) >= 4 else "warn",
                   f"Active alert: {i.get('title')}", "/alerts",
                   detail=((i.get("triage") or {}).get("note") or None),
                   since=_iso(i.get("first_epoch")))
            for i in incidents
            if i.get("attention") and i.get("state") == "firing"
            and (i.get("max_priority") or 0) >= 3]


def source_warnings(name: str, data: dict) -> list[dict]:
    """A panel showing "not connected" / "unavailable"."""
    srcs = dict(data.get("sources") or {})
    if isinstance(data.get("source"), dict):
        srcs["source"] = data["source"]
    return [_issue(f"source_{name}_{k}", "warn", f"{name}: {k if k != 'source' else 'source'} "
                   "not connected", detail=(s.get("error") or None))
            for k, s in srcs.items() if isinstance(s, dict) and s.get("available") is False]


# ---- the board --------------------------------------------------------------------------


class IssueBoard:
    def __init__(self, dashboard, data, incidents, sessions_client: Callable[[], Any] | None,
                 clock: Callable[[], float] = time.time) -> None:
        self.dashboard = dashboard
        self.data = data
        self.incidents = incidents
        self.sessions_client = sessions_client
        self.clock = clock
        # One /api/state call at a time; while it runs (or after a failure) callers get the
        # last good state marked stale instead of waiting (cache.py, #559).
        self.cache = SourceCache(SESSIONS_TTL, clock=lambda: self.clock(),
                                 retry_after=SESSIONS_RETRY, wait=WAIT_S)

    def _incidents(self) -> list[dict]:
        if self.incidents is None:
            return []
        return self.incidents.listing(self.clock() - 86400, limit=2000).get("incidents") or []

    def health(self) -> dict:
        """What GET /api/issues returns: the pill's level, headline and issues."""
        summary = self.dashboard.summary()
        try:
            host = self.dashboard.host()
        except Exception as exc:  # noqa: BLE001 - the UPS/RAID/ECC rows are optional
            log.warning("issues: host unavailable: %s", exc)
            host = None
        try:
            incidents = self._incidents()
        except Exception as exc:  # noqa: BLE001
            log.warning("issues: incidents unavailable: %s", exc)
            incidents = []
        apps = (self.dashboard.apps() or {}).get("apps") or []
        try:
            pods, _ = self.dashboard._pods()
        except Exception:  # noqa: BLE001 - names only
            pods = None
        issues = health_issues(summary, host, incidents, self.clock(), apps, pods)
        return {"generated_at": summary.get("generated_at"), **verdict(issues), "issues": issues}

    def _fetch_state(self, client) -> dict:
        from .sessions_api import mask  # sessions_api imports session_checks, not this module

        try:
            status, data = client.call("GET", "/api/state", timeout=SESSIONS_TIMEOUT)
        except httpx.HTTPError as exc:
            raise SessionsUnavailable(
                f"session-dispatch unavailable: {type(exc).__name__}") from exc
        if status != 200 or not isinstance(data, dict):
            raise SessionsUnavailable(f"session-dispatch answered HTTP {status}")
        return mask(data)

    def session_state(self) -> dict:
        """session-dispatch's state (masked, cached ~20 s): {available, stale, state|error}.

        stale: the last good state, because session-dispatch is slow or failing right now
        (error says which, as_of when that state was read). Never waits for a slow call.
        """
        client = self.sessions_client() if self.sessions_client else None
        if client is None:
            return {"available": False, "error": "session-dispatch not configured"}
        res = self.cache.get("sessions.state", lambda: self._fetch_state(client))
        if res.ok:
            return {"available": True, "stale": False, "state": res.data}
        prefix = f"{SessionsUnavailable.__name__}: "
        error = res.error or "session-dispatch unavailable"
        if error == REFRESHING:
            error = "session-dispatch is slow to answer (a call is still running)"
        elif error.startswith(prefix):
            error = error[len(prefix):]
        else:
            error = f"session-dispatch unavailable: {error}"
        if res.data is None:
            return {"available": False, "error": error}
        return {"available": True, "stale": True, "error": error,
                "as_of": _iso(res.data_at), "state": res.data}

    def sessions(self) -> dict:
        s = self.session_state()
        if not s["available"]:
            return {"available": False, "stale": False, "error": s["error"], "problems": []}
        state = s["state"]
        probs = session_checks.problems(state)
        for p in probs:
            if p["key"] == "permissions":
                p["since"] = session_checks.failing_since(state)
        return {"available": True, "stale": s["stale"], "error": s.get("error"),
                "as_of": s.get("as_of"), "problems": probs}

    def panels(self) -> tuple[list[dict], dict]:
        now = self.clock()
        out: list[dict] = []
        errors: dict[str, str] = {}
        jobs = (
            ("Uptime", self.data.uptime, uptime_warnings),
            ("Backups", self.data.backups, lambda d: backup_warnings(d, now)),
            ("Certificates", self.data.certs, lambda d: cert_warnings(d, now)),
            ("Security", self.data.security, security_warnings),
            ("Error spikes", self.data.log_spikes, spike_warnings),
        )
        for name, fetch, rule in jobs:
            try:
                d = fetch()
                out += rule(d) + source_warnings(name, d)
            except Exception as exc:  # noqa: BLE001 - one panel never hides the others
                errors[name] = type(exc).__name__
        try:
            out += alert_warnings(self._incidents())
        except Exception as exc:  # noqa: BLE001
            errors["Alerts"] = type(exc).__name__
        return sorted(out, key=lambda i: 0 if i["tone"] == "bad" else 1), errors

    def everything(self, include_panels: bool = True) -> dict:
        """control_issues: every banner (health + sessions) and, optionally, the tabs' warnings."""
        health = self.health()
        sess = self.sessions()
        items = [_mcp(i, "health", "status pill and Overview") for i in health["issues"]]
        items += [_mcp({"key": p["key"], "tone": "bad" if p["level"] == "fail" else "warn",
                        "text": f"{p['banner']}: {p['name']}",
                        "detail": f"{p['text']} {p['fix']}".strip(), "to": p["to"],
                        "since": p.get("since")}, "sessions", "Sessions page banner")
                  for p in sess["problems"]]
        if sess["stale"] or not sess["available"]:
            # Old or missing session data is never shown as all clear.
            items.append(_mcp({
                "key": "sessions_source", "tone": "warn",
                "text": ("Session data is stale" if sess["stale"]
                         else "Session data unavailable"),
                "detail": (f"{sess['error']}. The session banners are from the last answer "
                           f"({sess['as_of']})." if sess["stale"]
                           else f"{sess['error']}. The session banners can't be checked."),
                "to": "/sessions", "since": sess.get("as_of"),
            }, "sessions", "Sessions page"))
        items.sort(key=lambda i: 0 if i["severity"] == "bad" else 1)
        out = {
            "count": len(items),
            "bad": sum(1 for i in items if i["severity"] == "bad"),
            "warn": sum(1 for i in items if i["severity"] == "warn"),
            "pill": {"level": health["level"], "headline": health["headline"]},
            "issues": items,
            "sessions_source": {"available": sess["available"], "stale": sess["stale"],
                                "error": sess.get("error"), "as_of": sess.get("as_of")},
        }
        if include_panels:
            panels, errors = self.panels()
            out["panel_warnings"] = [_mcp(i, "panel", "tab warning") for i in panels]
            out["panel_errors"] = errors
        return out

    def counts(self) -> dict:
        """control_summary's `issues`: the banners only (no tab warnings)."""
        e = self.everything(include_panels=False)
        return {"count": e["count"], "bad": e["bad"], "warn": e["warn"],
                "headline": e["pill"]["headline"],
                "titles": [i["title"] for i in e["issues"]],
                "sessions_available": e["sessions_source"]["available"],
                "sessions_stale": e["sessions_source"]["stale"]}


def _mcp(i: dict, area: str, shown_on: str) -> dict:
    return {
        "area": area,
        "key": i["key"],
        "severity": i["tone"],
        "title": _upper(i["text"]),
        "detail": i.get("detail"),
        "since": i.get("since"),
        "link": f"{SITE}{i['to']}" if i.get("to") else None,
        "shown_on": shown_on,
    }
