"""Cloudflare security and traffic: what the edge stops, what is switched on, who visits.

Read-only. Nothing here writes to Cloudflare. Views (served like the other
Cloudflare views, through NetService.read):

- security_overview(window): security events (GraphQL firewallEventsAdaptiveGroups)
  by action, source, country, path, ASN and host, against all requests in the
  window, so it can say what share Cloudflare stopped;
- security_events(window, action, source, host, country, path, limit): the most
  recent events one by one (firewallEventsAdaptive);
- security_rules(): what is active: the zone's custom, managed and rate-limit
  rulesets, IP access rules, Bot Fight Mode / Super Bot Fight Mode, and the
  security settings (security level, Under Attack, browser integrity check,
  challenge passage);
- traffic(window): requests, cached share, bandwidth, unique visitors per day,
  status codes, top countries (httpRequests1hGroups / 1dGroups) and top hosts
  (httpRequestsAdaptiveGroups);
- front_door(): the small 24-hour view the control page shows (no IPs, paths or
  user agents).

Every part the token may not read comes back as available=false with `needs`:
the permission exactly as Cloudflare's API token page names it ("Analytics
Read", "Zone WAF Read", "Firewall Services Read", "Bot Management Read", "Zone
Settings Read"), so the tool works as soon as that permission is added.

GraphQL limits: the zone's own `settings` node says, per dataset, how long one
query may span (maxDuration) and how far back data goes (notOlderThan). Windows
are split into spans no longer than maxDuration and cut at notOlderThan (never
more than 31 days back); the answer says when it had to shorten the window.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from .cloudflare import CloudflareClient, CloudflareError, CloudflareViews

# Permission names as the Cloudflare dashboard's API token page shows them.
NEEDS = {
    "analytics": "Analytics Read",
    "waf": "Zone WAF Read",
    "firewall": "Firewall Services Read",
    "bots": "Bot Management Read",
    "settings": "Zone Settings Read",
}
WINDOWS = {"24h": 86400, "7d": 7 * 86400, "30d": 30 * 86400}
MAX_BACK = 31 * 86400  # GraphQL never serves more than 31 days back
MAX_SPANS = 31
DEFAULT_LIMITS = {"maxDuration": 86400, "notOlderThan": MAX_BACK, "maxPageSize": 1000}

# What Cloudflare did with the request; these never reached the origin.
STOPPED_ACTIONS = {"block", "challenge", "jschallenge", "js_challenge", "managedChallenge",
                   "managed_challenge", "connectionClose", "connection_close", "drop"}
SOURCE_LABELS = {
    "firewallManaged": "Managed rules (WAF)",
    "firewallCustom": "Custom rules",
    "firewallRules": "Firewall rules (legacy)",
    "waf": "WAF (legacy)",
    "rateLimit": "Rate limiting",
    "ratelimit": "Rate limiting",
    "botFight": "Bot Fight Mode",
    "botManagement": "Bot management",
    "bic": "Browser integrity check",
    "securityLevel": "Security level",
    "securitylevel": "Security level",
    "ip": "IP access rules",
    "ipRange": "IP access rules",
    "asn": "IP access rules",
    "country": "IP access rules",
    "zoneLockdown": "Zone lockdown",
    "uaBlock": "User-agent blocking",
    "hot": "Hotlink protection",
    "l7ddos": "HTTP DDoS protection",
    "validation": "Request validation",
    "apiShield": "API Shield",
    "dlp": "Data loss prevention",
}
PHASES = {
    "custom": "http_request_firewall_custom",
    "managed": "http_request_firewall_managed",
    "rate_limit": "http_ratelimit",
}

_DENIED = re.compile(r"not authori[sz]ed|unauthori[sz]ed|analytics\.read|permission|"
                     r"authentication error|does not have access", re.IGNORECASE)
_LIMIT = re.compile(r"older than|too (large|wide|long|far)|exceed|maxDuration|notOlderThan|"
                    r"time range|quota|limit exceeded", re.IGNORECASE)


class Denied(Exception):
    def __init__(self, needs: str, error: str):
        super().__init__(error)
        self.needs = needs


class PlanLimit(Exception):
    pass


def denied(needs: str, error: str, **extra) -> dict:
    return {"available": False, "needs": needs, "error": error[:400], **extra}


def window_seconds(window: Any) -> tuple[str, int]:
    w = str(window or "24h").strip().lower()
    if w not in WINDOWS:
        raise CloudflareError(f"window must be one of {', '.join(WINDOWS)}", 400)
    return w, WINDOWS[w]


def _iso(t: datetime) -> str:
    return t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def gql_literal(value: Any) -> str:
    """A Python value as a GraphQL input literal (object keys bare, strings JSON-quoted)."""
    if isinstance(value, dict):
        return "{" + ", ".join(f"{k}: {gql_literal(v)}" for k, v in value.items()) + "}"
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(gql_literal(v) for v in value) + "]"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    return json.dumps(str(value))


def spans(seconds: int, limits: dict, now: datetime) -> tuple[list[tuple[datetime, datetime]],
                                                               str | None]:
    """[start, end) spans covering the last `seconds`, newest first, each no longer than
    maxDuration and none older than notOlderThan; plus a note when the window was cut."""
    max_dur = max(60, int(limits.get("maxDuration") or DEFAULT_LIMITS["maxDuration"]))
    back = min(int(limits.get("notOlderThan") or MAX_BACK), MAX_BACK)
    covered = min(seconds, back)
    note = None
    if covered < seconds:
        note = (f"Cloudflare keeps this data for {back // 86400 or 1} day(s) on this plan; "
                f"showing the last {_human(covered)} instead of {_human(seconds)}.")
    n = -(-covered // max_dur)
    if n > MAX_SPANS:
        n = MAX_SPANS
        covered = MAX_SPANS * max_dur
        note = f"showing the last {_human(covered)} (query limit)."
    out = []
    end = now
    oldest = now - timedelta(seconds=covered)
    while end > oldest and len(out) < n:
        start = max(oldest, end - timedelta(seconds=max_dur))
        out.append((start, end))
        end = start
    return out, note


def _human(seconds: int) -> str:
    if seconds % 86400 == 0:
        return f"{seconds // 86400} day(s)"
    if seconds % 3600 == 0:
        return f"{seconds // 3600} hour(s)"
    return f"{seconds // 60} minute(s)"


def source_label(source: str | None) -> str:
    return SOURCE_LABELS.get(source or "", source or "unknown")


_COMPARED_LITERAL = re.compile(  # gitleaks:allow (a pattern for rule expressions, no secret)
    r'((?:http\.request\.(?:headers|cookies)|http\.cookie|http\.request\.uri\.args)'
    r'(?:[^"]|"[^"]*"){0,80}?(?:\beq\b|==|\bcontains\b|\bmatches\b|~|\bin\b)\s*\{?\s*)"[^"]*"')


def mask_expression(expr: Any) -> Any:
    """Rule expressions can compare a header, cookie or query argument against a shared
    secret; those literals are replaced with "[redacted]"."""
    if not isinstance(expr, str):
        return expr
    return _COMPARED_LITERAL.sub(r'\1"[redacted]"', expr)


def _trunc(value: Any, n: int) -> Any:
    if isinstance(value, str) and len(value) > n:
        return value[: n - 1] + "…"
    return value


class CloudflareSecurity:
    def __init__(self, api: CloudflareClient, views: CloudflareViews,
                 now: Callable[[], datetime] = lambda: datetime.now(UTC)):
        self.api, self.views, self.now = api, views, now

    # ---- GraphQL plumbing ---------------------------------------------------

    def gql(self, query: str) -> dict:
        try:
            body = self.api.request("POST", "/graphql", json={"query": query},
                                    scope="analytics")
        except CloudflareError as e:
            if e.status in (401, 403):
                raise Denied(NEEDS["analytics"], str(e)) from e
            raise
        errors = (body or {}).get("errors") if isinstance(body, dict) else None
        if errors:
            msg = "; ".join(str(e.get("message")) for e in errors if isinstance(e, dict))[:400]
            codes = {str((e.get("extensions") or {}).get("code") or "").lower()
                     for e in errors if isinstance(e, dict)}
            if codes & {"authz", "unauthorized", "forbidden"} or _DENIED.search(msg):
                raise Denied(NEEDS["analytics"], msg or "not authorized")
            if _LIMIT.search(msg):
                raise PlanLimit(msg)
            raise CloudflareError(f"Cloudflare GraphQL: {msg}", 502)
        zones = ((body.get("data") or {}).get("viewer") or {}).get("zones") or []
        return zones[0] if zones else {}

    def limits(self, zid: str, datasets: tuple[str, ...]) -> dict[str, dict]:
        """maxDuration / notOlderThan (seconds) / maxPageSize / enabled per dataset."""
        fields = " ".join(f"{d} {{ enabled maxDuration notOlderThan maxPageSize }}"
                          for d in datasets)
        try:
            zone = self.gql(f'{{ viewer {{ zones(filter: {{zoneTag: {json.dumps(zid)}}}) '
                            f'{{ settings {{ {fields} }} }} }} }}')
        except (PlanLimit, CloudflareError):
            # The settings node itself failed (not a permission problem): assume the
            # tightest common limits (1-day spans, 31 days back) and let the data say.
            zone = {}
        settings = zone.get("settings") or {}
        out = {}
        for d in datasets:
            got = settings.get(d)
            out[d] = {**DEFAULT_LIMITS, **{k: v for k, v in (got or {}).items()
                                           if v is not None}}
            if got is None:
                out[d]["enabled"] = True
        return out

    def grouped(self, zid: str, dataset: str, limits: dict, seconds: int,
                aliases: dict[str, tuple[list[str], int]], base_filter: dict | None = None,
                sums: tuple[str, ...] = ()) -> tuple[dict[str, list[dict]], str | None, dict]:
        """Run aliased group queries over every span and merge them.
        aliases: alias -> (dimension fields, top-N). Returns rows per alias (count desc),
        the window note and the period actually covered."""
        if limits.get("enabled") is False:
            raise PlanLimit(f"{dataset} is not available on this zone's plan")
        parts, note = spans(seconds, limits, self.now())
        page = min(int(limits.get("maxPageSize") or 1000), 1000)
        merged: dict[str, dict[tuple, dict]] = {a: {} for a in aliases}
        sum_sel = f" sum {{ {' '.join(sums)} }}" if sums else ""
        for start, end in parts:
            flt = {**(base_filter or {}), "datetime_geq": _iso(start), "datetime_lt": _iso(end)}
            body = " ".join(
                f"{alias}: {dataset}(limit: {page}, filter: {gql_literal(flt)}, "
                f"orderBy: [count_DESC]) {{ count{sum_sel} dimensions {{ {' '.join(dims)} }} }}"
                for alias, (dims, _) in aliases.items())
            zone = self.gql(f'{{ viewer {{ zones(filter: {{zoneTag: {json.dumps(zid)}}}) '
                            f'{{ {body} }} }} }}')
            for alias, (dims, _) in aliases.items():
                for row in zone.get(alias) or []:
                    d = row.get("dimensions") or {}
                    key = tuple(d.get(x) for x in dims)
                    acc = merged[alias].setdefault(key, {**{x: d.get(x) for x in dims},
                                                         "count": 0,
                                                         **{s: 0 for s in sums}})
                    acc["count"] += int(row.get("count") or 0)
                    for s in sums:
                        acc[s] += int((row.get("sum") or {}).get(s) or 0)
        out = {}
        for alias, (_, top) in aliases.items():
            rows = sorted(merged[alias].values(), key=lambda r: -r["count"])
            out[alias] = rows[:top] if top else rows
        period = {"from": _iso(parts[-1][0]), "to": _iso(parts[0][1])} if parts else {}
        return out, note, period

    def totals(self, zid: str, seconds: int) -> dict:
        """All requests in the window from the hourly (24h) or daily rollups, which keep
        longer history than the adaptive datasets. Countries and status codes included."""
        now = self.now()
        sel = ("sum { requests cachedRequests bytes cachedBytes threats pageViews "
               "countryMap { clientCountryName requests threats bytes } "
               "responseStatusMap { edgeResponseStatus requests } } uniq { uniques }")
        if seconds <= 86400:
            start = (now - timedelta(seconds=seconds)).replace(minute=0, second=0,
                                                               microsecond=0)
            q = (f'httpRequests1hGroups(limit: 50, filter: '
                 f'{gql_literal({"datetime_geq": _iso(start), "datetime_lt": _iso(now)})}, '
                 f'orderBy: [datetime_ASC]) {{ dimensions {{ datetime }} {sel} }}')
            key = "httpRequests1hGroups"
            days_q = (f'days: httpRequests1dGroups(limit: 3, filter: '
                      f'{gql_literal({"date_geq": (now - timedelta(days=1)).date().isoformat()})}'
                      f', orderBy: [date_ASC]) {{ dimensions {{ date }} uniq {{ uniques }} }}')
        else:
            since = (now - timedelta(seconds=seconds)).date().isoformat()
            q = (f'httpRequests1dGroups(limit: 40, filter: {gql_literal({"date_geq": since})}, '
                 f'orderBy: [date_ASC]) {{ dimensions {{ date }} {sel} }}')
            key = "httpRequests1dGroups"
            days_q = ""
        zone = self.gql(f'{{ viewer {{ zones(filter: {{zoneTag: {json.dumps(zid)}}}) '
                        f'{{ {q} {days_q} }} }} }}')
        groups = zone.get(key) or []
        tot = {k: 0 for k in ("requests", "cachedRequests", "bytes", "cachedBytes", "threats",
                              "pageViews")}
        countries: dict[str, dict] = {}
        statuses: dict[int, int] = {}
        for g in groups:
            s = g.get("sum") or {}
            for k in tot:
                tot[k] += int(s.get(k) or 0)
            for c in s.get("countryMap") or []:
                code = c.get("clientCountryName") or "XX"
                acc = countries.setdefault(code, {"country": code, "requests": 0,
                                                  "threats": 0, "bytes": 0})
                for f in ("requests", "threats", "bytes"):
                    acc[f] += int(c.get(f) or 0)
            for st in s.get("responseStatusMap") or []:
                code = int(st.get("edgeResponseStatus") or 0)
                statuses[code] = statuses.get(code, 0) + int(st.get("requests") or 0)
        day_rows = zone.get("days") if days_q else groups
        uniques = [{"date": (g.get("dimensions") or {}).get("date"),
                    "uniques": (g.get("uniq") or {}).get("uniques")} for g in day_rows or []]
        return {"totals": tot, "countries": sorted(countries.values(),
                                                   key=lambda c: -c["requests"]),
                "statuses": statuses, "uniques_by_day": uniques,
                "granularity": "hour" if key.endswith("1hGroups") else "day"}

    # ---- views ----------------------------------------------------------------

    def _analytics(self, zone, fn) -> dict:
        zid, zname = self.views.zone_id(zone)
        try:
            return {"zone": zname, **fn(zid)}
        except Denied as e:
            return {"zone": zname, **denied(e.needs, str(e))}
        except PlanLimit as e:
            return {"zone": zname, "available": False, "limit": True,
                    "error": f"plan limit: {e}"[:400]}

    def security_overview(self, zone=None, window="24h", **_) -> dict:
        w, seconds = window_seconds(window)

        def run(zid: str) -> dict:
            lim = self.limits(zid, ("firewallEventsAdaptiveGroups",))
            dims = {
                "by_action": (["action"], 0),
                "by_source": (["source"], 0),
                "by_country": (["clientCountryName"], 15),
                "by_path": (["clientRequestPath"], 15),
                "by_asn": (["clientAsn", "clientASNDescription"], 15),
                "by_host": (["clientRequestHTTPHost"], 15),
            }
            rows, note, period = self.grouped(zid, "firewallEventsAdaptiveGroups",
                                              lim["firewallEventsAdaptiveGroups"], seconds, dims)
            total = sum(r["count"] for r in rows["by_action"])
            stopped = sum(r["count"] for r in rows["by_action"]
                          if r["action"] in STOPPED_ACTIONS)
            try:
                tot = self.totals(zid, seconds)["totals"]
                requests = tot["requests"]
            except (Denied, PlanLimit, CloudflareError):
                requests = None
            out = {
                "available": True, "window": w, "period": period,
                "events": total, "stopped": stopped,
                "requests": requests,
                "stopped_share": round(stopped / requests, 4) if requests else None,
                "by_action": [{"action": r["action"], "count": r["count"],
                               "stopped": r["action"] in STOPPED_ACTIONS}
                              for r in rows["by_action"]],
                "by_source": [{"source": r["source"], "label": source_label(r["source"]),
                               "count": r["count"]} for r in rows["by_source"]],
                "top_countries": [{"country": r["clientCountryName"], "count": r["count"]}
                                  for r in rows["by_country"]],
                "top_paths": [{"path": _trunc(r["clientRequestPath"], 200), "count": r["count"]}
                              for r in rows["by_path"]],
                "top_asns": [{"asn": r["clientAsn"], "name": r["clientASNDescription"],
                              "count": r["count"]} for r in rows["by_asn"]],
                "top_hosts": [{"host": r["clientRequestHTTPHost"], "count": r["count"]}
                              for r in rows["by_host"]],
                "stopped_means": "blocked, challenged (managed / JS / interactive) or "
                                 "connection closed by Cloudflare before reaching the origin",
            }
            if note:
                out["window_note"] = note
            return out

        return self._analytics(zone, run)

    def security_events(self, zone=None, window="24h", action=None, source=None, host=None,
                        country=None, path=None, limit="25", **_) -> dict:
        w, seconds = window_seconds(window)
        try:
            n = max(1, min(int(limit), 100))
        except (TypeError, ValueError):
            n = 25
        flt: dict[str, Any] = {}
        if action:
            flt["action"] = str(action)
        if source:
            flt["source"] = str(source)
        if host:
            flt["clientRequestHTTPHost"] = str(host).lower()
        if country:
            flt["clientCountryName"] = str(country).upper()
        if path:
            flt["clientRequestPath_like"] = f"%{path}%"
        fields = ("datetime action source ruleId description rayName clientIP "
                  "clientRequestHTTPHost clientRequestHTTPMethodName clientRequestPath "
                  "clientRequestQuery clientCountryName clientAsn clientASNDescription "
                  "userAgent edgeResponseStatus")

        def run(zid: str) -> dict:
            lim = self.limits(zid, ("firewallEventsAdaptive",))["firewallEventsAdaptive"]
            if lim.get("enabled") is False:
                raise PlanLimit("firewallEventsAdaptive is not available on this zone's plan")
            parts, note = spans(seconds, lim, self.now())
            events: list[dict] = []
            for start, end in parts:  # newest span first; stop once we have enough
                f = {**flt, "datetime_geq": _iso(start), "datetime_lt": _iso(end)}
                zone_ = self.gql(
                    f'{{ viewer {{ zones(filter: {{zoneTag: {json.dumps(zid)}}}) '
                    f'{{ events: firewallEventsAdaptive(limit: {n - len(events)}, '
                    f'filter: {gql_literal(f)}, orderBy: [datetime_DESC]) {{ {fields} }} }} }} }}')
                events.extend(zone_.get("events") or [])
                if len(events) >= n:
                    break
            out = {"available": True, "window": w, "filters": {k: v for k, v in {
                "action": action, "source": source, "host": host, "country": country,
                "path": path}.items() if v}, "count": len(events), "events": [{
                    "datetime": e.get("datetime"), "action": e.get("action"),
                    "source": e.get("source"), "source_label": source_label(e.get("source")),
                    "rule_id": e.get("ruleId") or None,
                    "description": e.get("description") or None,
                    "ray": e.get("rayName"), "method": e.get("clientRequestHTTPMethodName"),
                    "host": e.get("clientRequestHTTPHost"),
                    "path": _trunc(e.get("clientRequestPath"), 200),
                    "query": _trunc(e.get("clientRequestQuery"), 120) or None,
                    "status": e.get("edgeResponseStatus"),
                    "country": e.get("clientCountryName"), "asn": e.get("clientAsn"),
                    "asn_name": e.get("clientASNDescription"),
                    "user_agent": _trunc(e.get("userAgent"), 160),
                    "client_ip": e.get("clientIP")} for e in events[:n]]}
            if note:
                out["window_note"] = note
            return out

        return self._analytics(zone, run)

    def traffic(self, zone=None, window="24h", **_) -> dict:
        w, seconds = window_seconds(window)

        def run(zid: str) -> dict:
            t = self.totals(zid, seconds)
            tot = t["totals"]
            req = tot["requests"]
            status_classes: dict[str, int] = {}
            for code, count in t["statuses"].items():
                cls = f"{code // 100}xx" if code else "other"
                status_classes[cls] = status_classes.get(cls, 0) + count
            out = {
                "available": True, "window": w, "granularity": t["granularity"],
                "requests": req, "cached_requests": tot["cachedRequests"],
                "cached_share": round(tot["cachedRequests"] / req, 4) if req else None,
                "bytes": tot["bytes"], "cached_bytes": tot["cachedBytes"],
                "threats": tot["threats"], "page_views": tot["pageViews"],
                "unique_visitors_by_day": t["uniques_by_day"],
                "uniques_note": "Cloudflare counts unique client IPs per day; days don't add up",
                "status_classes": dict(sorted(status_classes.items())),
                "top_statuses": [{"status": c, "requests": n} for c, n in sorted(
                    t["statuses"].items(), key=lambda kv: -kv[1])[:10]],
                "countries": len(t["countries"]),
                "top_countries": t["countries"][:20],
            }
            try:
                lim = self.limits(zid, ("httpRequestsAdaptiveGroups",))
                rows, note, period = self.grouped(
                    zid, "httpRequestsAdaptiveGroups", lim["httpRequestsAdaptiveGroups"],
                    seconds, {"by_host": (["clientRequestHTTPHost"], 15)},
                    {"requestSource": "eyeball"}, sums=("edgeResponseBytes",))
                out["top_hosts"] = [{"host": r["clientRequestHTTPHost"], "requests": r["count"],
                                     "bytes": r["edgeResponseBytes"]} for r in rows["by_host"]]
                out["hosts_period"] = period
                if note:
                    out["hosts_note"] = note
            except PlanLimit as e:
                out["top_hosts_error"] = f"plan limit: {e}"[:300]
            return out

        return self._analytics(zone, run)

    def security_rules(self, zone=None, **_) -> dict:
        zid, zname = self.views.zone_id(zone)
        out: dict[str, Any] = {"zone": zname}
        managed_names: dict[str, str] = {}
        try:
            for r in self.api.cursor_paged(f"/zones/{zid}/rulesets", scope="waf"):
                managed_names[r.get("id")] = r.get("name")
        except CloudflareError as e:
            if e.status not in (401, 403):
                raise
        for key, phase in PHASES.items():
            out[key] = self._phase(zid, phase, managed_names)
        out["ip_access_rules"] = self._access_rules(zid)
        out["bots"] = self._bots(zid)
        out["settings"] = self._security_settings(zone)
        missing = sorted({v["needs"] for v in out.values()
                          if isinstance(v, dict) and v.get("available") is False
                          and v.get("needs")})
        if missing:
            out["missing_permissions"] = missing
        return out

    def _phase(self, zid: str, phase: str, names: dict[str, str]) -> dict:
        try:
            rs = self.api.result("GET", f"/zones/{zid}/rulesets/phases/{phase}/entrypoint",
                                 scope="waf", allow_404=True)
        except CloudflareError as e:
            if e.status in (401, 403):
                return denied(NEEDS["waf"], str(e), phase=phase)
            raise
        if rs is None:
            return {"available": True, "phase": phase, "configured": False, "rules": []}
        rules = []
        for r in rs.get("rules") or []:
            ap = r.get("action_parameters") or {}
            row = {"id": r.get("id"), "description": r.get("description"),
                   "action": r.get("action"), "enabled": r.get("enabled", True),
                   "expression": _trunc(mask_expression(r.get("expression")), 300),
                   "last_updated": r.get("last_updated")}
            if r.get("action") == "execute":
                ov = ap.get("overrides") or {}
                row["managed_ruleset"] = {
                    "id": ap.get("id"), "name": names.get(ap.get("id")),
                    "enabled": ov.get("enabled", True), "action_override": ov.get("action"),
                    "sensitivity": ov.get("sensitivity_level"),
                    "category_overrides": len(ov.get("categories") or []),
                    "rule_overrides": len(ov.get("rules") or []),
                    "paranoia_level": next((o.get("score_threshold") for o in
                                            ov.get("rules") or [] if "score_threshold" in o),
                                           None)}
            elif r.get("action") == "skip":
                row["skips"] = {k: v for k, v in ap.items()
                                if k in ("ruleset", "phases", "products", "rules")}
            if r.get("ratelimit"):
                rl = r["ratelimit"]
                row["rate_limit"] = {k: rl.get(k) for k in (
                    "characteristics", "period", "requests_per_period", "mitigation_timeout")
                    if rl.get(k) is not None}
                if rl.get("counting_expression"):
                    row["rate_limit"]["counting_expression"] = _trunc(
                        mask_expression(rl["counting_expression"]), 300)
            rules.append(row)
        return {"available": True, "phase": phase, "configured": True,
                "ruleset_id": rs.get("id"), "rules": rules,
                "enabled_rules": sum(1 for r in rules if r["enabled"])}

    def _access_rules(self, zid: str) -> dict:
        try:
            rows = self.api.paged(f"/zones/{zid}/firewall/access_rules/rules", scope="firewall",
                                  max_items=500)
        except CloudflareError as e:
            if e.status in (401, 403):
                return denied(NEEDS["firewall"], str(e))
            raise
        rules = [{"mode": r.get("mode"),
                  "target": (r.get("configuration") or {}).get("target"),
                  "value": (r.get("configuration") or {}).get("value"),
                  "notes": r.get("notes") or None,
                  "scope": (r.get("scope") or {}).get("type"),
                  "created_on": r.get("created_on")} for r in rows]
        by_mode: dict[str, int] = {}
        for r in rules:
            by_mode[r["mode"]] = by_mode.get(r["mode"], 0) + 1
        return {"available": True, "total": len(rules), "by_mode": by_mode, "rules": rules}

    def _bots(self, zid: str) -> dict:
        try:
            cfg = self.api.result("GET", f"/zones/{zid}/bot_management", scope="bots") or {}
        except CloudflareError as e:
            if e.status in (401, 403):
                return denied(NEEDS["bots"], str(e))
            raise
        keys = ("fight_mode", "enable_js", "sbfm_definitely_automated", "sbfm_likely_automated",
                "sbfm_verified_bots", "sbfm_static_resource_protection", "optimize_wordpress",
                "ai_bots_protection", "crawler_protection", "is_robots_txt_managed",
                "suppress_session_score", "using_latest_model")
        view = {k: cfg.get(k) for k in keys if k in cfg}
        super_bfm = any(k.startswith("sbfm_") for k in view)
        return {"available": True, "bot_fight_mode": bool(cfg.get("fight_mode")),
                "super_bot_fight_mode": super_bfm, "config": view}

    def _security_settings(self, zone) -> dict:
        try:
            s = self.views.settings(zone)
        except CloudflareError as e:
            if e.status in (401, 403):
                return denied(NEEDS["settings"], str(e))
            raise
        if not s.get("available"):
            return denied(NEEDS["settings"], s.get("error") or "not permitted")
        v = s.get("settings") or {}
        return {"available": True, "security_level": v.get("security_level"),
                "under_attack_mode": v.get("security_level") == "under_attack",
                "browser_integrity_check": v.get("browser_check"),
                "challenge_passage_seconds": v.get("challenge_ttl"),
                # not "privacy_pass": the redactor treats names ending in "pass" as secrets
                "privacy_pass_support": v.get("privacy_pass"),
                "legacy_waf": v.get("waf"), "advanced_ddos": v.get("advanced_ddos"),
                "ssl": v.get("ssl"), "min_tls_version": v.get("min_tls_version"),
                "always_use_https": v.get("always_use_https"),
                "hsts": ((v.get("security_header") or {}).get("strict_transport_security")
                         or {}).get("enabled")}

    def front_door(self, **_) -> dict:
        """For the control page: last 24 hours, aggregates only (no IPs, paths, agents)."""
        zid, zname = self.views.zone_id(None)
        out: dict[str, Any] = {"zone": zname, "window": "24h"}
        try:
            lim = self.limits(zid, ("firewallEventsAdaptiveGroups",))
            rows, note, _ = self.grouped(zid, "firewallEventsAdaptiveGroups",
                                         lim["firewallEventsAdaptiveGroups"], 86400, {
                                             "by_action": (["action"], 0),
                                             "by_source": (["source"], 0)})
            t = self.totals(zid, 86400)
        except Denied as e:
            return {**out, **denied(e.needs, str(e))}
        except PlanLimit as e:
            return {**out, "available": False, "limit": True, "error": f"plan limit: {e}"[:300]}
        stopped = sum(r["count"] for r in rows["by_action"] if r["action"] in STOPPED_ACTIONS)
        reasons: dict[str, int] = {}
        for r in rows["by_source"]:
            lbl = source_label(r["source"])
            reasons[lbl] = reasons.get(lbl, 0) + r["count"]
        req = t["totals"]["requests"]
        return {**out, "available": True, "requests": req,
                "cached_share": round(t["totals"]["cachedRequests"] / req, 4) if req else None,
                "events": sum(r["count"] for r in rows["by_action"]), "stopped": stopped,
                "stopped_share": round(stopped / req, 4) if req else None,
                "actions": [{"action": r["action"], "count": r["count"]}
                            for r in rows["by_action"]],
                "reasons": [{"label": k, "count": v} for k, v in
                            sorted(reasons.items(), key=lambda kv: -kv[1])[:6]],
                "countries": [{"country": c["country"], "requests": c["requests"],
                               "threats": c["threats"]} for c in t["countries"][:12]],
                "country_count": len(t["countries"]),
                **({"window_note": note} if note else {})}


VIEWS = ("security_overview", "security_events", "security_rules", "traffic", "front_door")
