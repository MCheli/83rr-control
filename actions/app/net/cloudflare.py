"""Cloudflare (official API v4): reads, and DNS record changes behind guards.

Reads: zones, DNS records (filter by name/type), the zone settings the token can
read, and HTTP analytics (GraphQL) when the token has Analytics:Read. A 403
answers "the token can't read this" with the scope it would need, instead of
failing the whole view.

Writes: DNS record create / update (full overwrite, PUT) / delete, through the
same preview -> confirm -> apply path as UniFi. Guards (check_record):
- records for the names that carry Mark's connectors and apps (control,
  knowledge, imessage, dispatch, mcp, tasks .markcheli.com), the zone apex, and
  mail records (MX, SPF, DKIM, DMARC) are refused unless allow_protected=true,
  and the preview says what would break;
- NS records (delegations) are treated the same way;
- a change between proxied and DNS-only is always spelled out at the top of the
  preview (what becomes public, what stops working).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

import httpx

from .gate import ChangeError, binding, diff_lines

API = "https://api.cloudflare.com/client/v4"
NOT_CONFIGURED = (
    "Cloudflare is not configured: the action service has no CLOUDFLARE_API_TOKEN (Secret "
    "control-actions-cloudflare)."
)

# Names whose records keep something of Mark's running, and what breaks without them.
PROTECTED_NAMES = {
    "control.markcheli.com": "the 83rr control connector in claude.ai (MCP + Google sign-in)",
    "knowledge.markcheli.com": "the Knowledge notes app and its claude.ai connector",
    "imessage.markcheli.com": "the iMessage connector in claude.ai",
    "dispatch.markcheli.com": "the Session dispatch connector in claude.ai (Mac mini sessions)",
    "mcp.markcheli.com": "the MCP connector directory",
    "tasks.markcheli.com": "the Tasks app and its claude.ai connector",
}
APEX_BREAKS = "the zone apex (the main website at the bare domain and anything that follows it)"
RECORD_TYPES = ("A", "AAAA", "CNAME", "TXT", "MX", "SRV", "CAA", "NS")
PROXIABLE = {"A", "AAAA", "CNAME"}
FIELDS = {"type", "name", "content", "ttl", "proxied", "priority", "comment", "tags", "data"}

# Permission names as the Cloudflare dashboard's API token page shows them.
SCOPE_FOR = {
    "zones": "Zone Read",
    "dns": "DNS Read",
    "dns_write": "DNS Edit",
    "settings": "Zone Settings Read",
    "analytics": "Analytics Read",
    "waf": "Zone WAF Read",
    "firewall": "Firewall Services Read",
    "bots": "Bot Management Read",
}


class CloudflareError(Exception):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class CloudflareClient:
    def __init__(self, token: str = "", base_url: str = API, timeout: float = 15.0,
                 transport: httpx.BaseTransport | None = None):
        self._token = token
        self.base_url = base_url.rstrip("/")
        self._timeout = timeout
        self._transport = transport
        self._client: httpx.Client | None = None

    @property
    def configured(self) -> bool:
        return bool(self._token)

    def _http(self) -> httpx.Client:
        if not self.configured:
            raise CloudflareError(NOT_CONFIGURED)
        if self._client is None:
            kwargs: dict[str, Any] = {
                "base_url": self.base_url, "timeout": self._timeout, "follow_redirects": False,
                "headers": {"Authorization": f"Bearer {self._token}",
                            "Accept": "application/json"},
            }
            if self._transport is not None:
                kwargs["transport"] = self._transport
            self._client = httpx.Client(**kwargs)
        return self._client

    def request(self, method: str, path: str, *, params: dict | None = None, json: Any = None,
                scope: str = "", allow_404: bool = False) -> Any:
        try:
            resp = self._http().request(method, path, params=params, json=json)
        except httpx.TransportError as e:
            raise CloudflareError(f"Cloudflare API unreachable: {type(e).__name__}") from e
        if resp.status_code == 404 and allow_404:
            return None
        try:
            body = resp.json()
        except ValueError:
            body = {}
        if resp.status_code >= 400 or (isinstance(body, dict) and body.get("success") is False):
            errs = body.get("errors") if isinstance(body, dict) else None
            msg = "; ".join(f"{e.get('code')}: {e.get('message')}" for e in errs or []
                            if isinstance(e, dict)) or resp.reason_phrase
            hint = ""
            if resp.status_code in (401, 403):
                hint = (f" (the token lacks {SCOPE_FOR[scope]})" if scope in SCOPE_FOR
                        else " (the token lacks the permission)")
            raise CloudflareError(f"Cloudflare {method} {path}: HTTP {resp.status_code}{hint}: "
                                  f"{msg}"[:600], resp.status_code)
        return body

    def result(self, method: str, path: str, **kw) -> Any:
        body = self.request(method, path, **kw)
        return None if body is None else body.get("result")

    # Every list endpoint this module calls accepts per_page=50: /zones allows 5-50,
    # /zones/{id}/rulesets 1-50, DNS records and IP access rules far more. A larger
    # value is refused with HTTP 400 ("per_page cannot be greater than 50").
    PER_PAGE = 50

    def paged(self, path: str, params: dict | None = None, scope: str = "",
              max_items: int = 2000) -> list[dict]:
        """Page-numbered lists (page/per_page). Stops at total_pages when the
        endpoint reports it, else at total_count, else at a short page."""
        out: list[dict] = []
        page = 1
        while len(out) < max_items:
            body = self.request("GET", path, params={**(params or {}), "page": page,
                                                     "per_page": self.PER_PAGE}, scope=scope)
            rows = body.get("result") or []
            out.extend(rows)
            info = body.get("result_info") or {}
            if not rows:
                break
            if info.get("total_pages") is not None:
                if page >= int(info["total_pages"]):
                    break
            elif info.get("total_count") is not None:
                if page * self.PER_PAGE >= int(info["total_count"]):
                    break
            elif len(rows) < self.PER_PAGE:
                break
            page += 1
        return out[:max_items]

    def cursor_paged(self, path: str, params: dict | None = None, scope: str = "",
                     max_items: int = 2000) -> list[dict]:
        """Cursor lists (per_page + cursor, next one in result_info.cursors.after),
        e.g. GET /zones/{id}/rulesets."""
        out: list[dict] = []
        cursor: str | None = None
        seen: set[str] = set()
        while len(out) < max_items:
            q = {**(params or {}), "per_page": self.PER_PAGE}
            if cursor:
                q["cursor"] = cursor
            body = self.request("GET", path, params=q, scope=scope)
            rows = body.get("result") or []
            out.extend(rows)
            cursor = ((body.get("result_info") or {}).get("cursors") or {}).get("after")
            if not rows or not cursor or cursor in seen:
                break
            seen.add(cursor)
        return out[:max_items]


def _zone_view(z: dict) -> dict:
    return {k: z.get(k) for k in ("id", "name", "status", "paused", "type", "name_servers",
                                  "plan")} | {"plan": (z.get("plan") or {}).get("name")}


def _record_view(r: dict) -> dict:
    return {k: r.get(k) for k in ("id", "type", "name", "content", "proxied", "ttl", "priority",
                                  "comment", "tags", "data", "modified_on") if r.get(k) is not None}


class CloudflareViews:
    def __init__(self, api: CloudflareClient):
        self.api = api

    def zones(self, **_) -> dict:
        rows = self.api.paged("/zones", scope="zones")
        return {"zones": [_zone_view(z) for z in rows], "total": len(rows)}

    def zone_id(self, zone: str | None) -> tuple[str, str]:
        rows = self.api.paged("/zones", scope="zones")
        if not rows:
            raise CloudflareError("the token sees no zones", 404)
        if not zone:
            if len(rows) == 1:
                return rows[0]["id"], rows[0]["name"]
            raise CloudflareError("several zones; name one: "
                                  + ", ".join(z["name"] for z in rows), 400)
        for z in rows:
            if zone in (z.get("id"), z.get("name")):
                return z["id"], z["name"]
        raise CloudflareError(f"no zone {zone!r}; see cloudflare_zones", 404)

    def dns_records(self, zone=None, name=None, type=None, **_) -> dict:
        zid, zname = self.zone_id(zone)
        params: dict = {}
        if name:
            params["name"] = fqdn(name, zname)
        if type:
            params["type"] = str(type).upper()
        rows = self.api.paged(f"/zones/{zid}/dns_records", params, scope="dns")
        rows.sort(key=lambda r: (r.get("name", ""), r.get("type", "")))
        return {"zone": zname, "zone_id": zid, "total": len(rows),
                "records": [_record_view(r) | {"protected": protection(r, zname)} for r in rows]}

    def settings(self, zone=None, **_) -> dict:
        zid, zname = self.zone_id(zone)
        try:
            rows = self.api.result("GET", f"/zones/{zid}/settings", scope="settings") or []
        except CloudflareError as e:
            if e.status in (401, 403):
                return {"zone": zname, "available": False, "error": str(e),
                        "needs": SCOPE_FOR["settings"]}
            raise
        return {"zone": zname, "available": True,
                "settings": {s.get("id"): s.get("value") for s in rows}}

    def analytics(self, zone=None, days=7, **_) -> dict:
        zid, zname = self.zone_id(zone)
        try:
            days = max(1, min(int(days), 30))
        except (TypeError, ValueError):
            days = 7
        query = """query($zone: String!, $since: Date!) { viewer { zones(filter: {zoneTag: $zone}) {
          httpRequests1dGroups(limit: 31, filter: {date_geq: $since}, orderBy: [date_ASC]) {
            dimensions { date }
            sum { requests cachedRequests bytes threats pageViews }
            uniq { uniques } } } } }"""
        from datetime import UTC, datetime, timedelta
        since = (datetime.now(UTC) - timedelta(days=days)).date().isoformat()
        try:
            body = self.api.request("POST", "/graphql", json={
                "query": query, "variables": {"zone": zid, "since": since}}, scope="analytics")
        except CloudflareError as e:
            if e.status in (401, 403):
                return {"zone": zname, "available": False, "error": str(e),
                        "needs": SCOPE_FOR["analytics"]}
            raise
        errors = body.get("errors") if isinstance(body, dict) else None
        if errors:
            return {"zone": zname, "available": False,
                    "error": "; ".join(str(e.get("message")) for e in errors)[:400],
                    "needs": SCOPE_FOR["analytics"]}
        zones = ((body.get("data") or {}).get("viewer") or {}).get("zones") or []
        groups = (zones[0] if zones else {}).get("httpRequests1dGroups") or []
        return {"zone": zname, "available": True, "days": [
            {"date": g["dimensions"]["date"], **g.get("sum", {}),
             "uniques": (g.get("uniq") or {}).get("uniques")} for g in groups]}

    def summary(self, **_) -> dict:
        """For the control page: every zone's records and their proxied state."""
        zones = self.api.paged("/zones", scope="zones")
        out = []
        for z in zones:
            rows = self.api.paged(f"/zones/{z['id']}/dns_records", scope="dns")
            rows.sort(key=lambda r: (r.get("name", ""), r.get("type", "")))
            out.append({"name": z["name"], "status": z.get("status"),
                        "records": [{"name": r.get("name"), "type": r.get("type"),
                                     "content": r.get("content"), "proxied": r.get("proxied"),
                                     "protected": bool(protection(r, z["name"]))}
                                    for r in rows]})
        return {"zones": out}


VIEWS = ("summary", "zones", "dns_records", "settings", "analytics")


# ---- guards ---------------------------------------------------------------


def fqdn(name: str, zone: str) -> str:
    n = str(name or "").strip().lower().rstrip(".")
    zone = zone.lower().rstrip(".")
    if n in ("", "@"):
        return zone
    if n == zone or n.endswith("." + zone):
        return n
    return f"{n}.{zone}"


def _txt(content: Any) -> str:
    return str(content or "").strip().strip('"').strip().lower()


def protection(record: dict | None, zone: str) -> list[str]:
    """What this record keeps working, if it is protected; [] otherwise."""
    if not record:
        return []
    name = fqdn(record.get("name", ""), zone)
    rtype = str(record.get("type", "")).upper()
    out = []
    if name in PROTECTED_NAMES:
        out.append(f"{name}: {PROTECTED_NAMES[name]}")
    if name == zone.lower():
        out.append(f"{name}: {APEX_BREAKS}")
    if rtype == "MX":
        out.append(f"{name} MX: mail delivery for {name}")
    if rtype == "TXT" and _txt(record.get("content")).startswith("v=spf1"):
        out.append(f"{name} SPF: which servers may send mail as {name} (mail would bounce or "
                   "land in spam)")
    if "._domainkey." in f".{name}" or (rtype == "TXT"
                                        and _txt(record.get("content")).startswith("v=dkim1")):
        out.append(f"{name} DKIM: signatures on outgoing mail (mail would fail checks)")
    if name.startswith("_dmarc."):
        out.append(f"{name} DMARC: the mail policy receivers apply")
    if rtype == "NS":
        out.append(f"{name} NS: delegation of {name} to other name servers")
    return list(dict.fromkeys(out))


def proxy_change(current: dict | None, proposed: dict | None) -> str | None:
    """A plain sentence when the proxied state changes, else None."""
    before = bool((current or {}).get("proxied")) if current else None
    after = bool((proposed or {}).get("proxied")) if proposed else None
    name = (proposed or current or {}).get("name", "?")
    target = (proposed or current or {}).get("content", "?")
    if before is True and after is False:
        return (f"PROXY CHANGE: {name} goes from proxied (orange cloud) to DNS-only. Its real "
                f"address {target} becomes public in DNS, and Cloudflare's WAF, bot checks, cache "
                "and DDoS protection stop applying to it.")
    if before is False and after is True:
        return (f"PROXY CHANGE: {name} goes from DNS-only to proxied (orange cloud). Traffic will "
                "pass through Cloudflare: only HTTP/HTTPS ports keep working (SSH or other ports "
                "on this name stop), the visitor address arrives as a Cloudflare IP, and "
                "Cloudflare's WAF and bot checks apply.")
    if before is None and after is True:
        return (f"PROXIED: the new record {name} is created proxied (orange cloud): HTTP/HTTPS "
                "only, through Cloudflare's WAF.")
    if before is True and after is None:
        return f"PROXY CHANGE: deleting the proxied record {name} takes it off Cloudflare."
    return None


@dataclass
class DnsRequest:
    zone_id: str
    zone: str
    operation: str
    record_id: str | None
    body: dict | None
    allow_protected: bool
    method: str
    path: str

    def binding(self, state: str) -> str:
        return binding(self.method, self.path, self.body, self.allow_protected, self.operation,
                       state)

    def echo(self) -> dict:
        return {"resource": "dns_record", "operation": self.operation, "zone": self.zone,
                "id": self.record_id, "method": self.method, "path": self.path}


class CloudflareChanges:
    def __init__(self, api: CloudflareClient, views: CloudflareViews):
        self.api, self.views = api, views

    def build(self, zone: str | None, operation: str, record_id: str | None, body: Any,
              allow_protected: bool = False) -> DnsRequest:
        op = (operation or "").strip().lower()
        if op not in ("create", "update", "delete"):
            raise ChangeError("dns_record supports: create, update, delete")
        if op in ("update", "delete") and not record_id:
            raise ChangeError(f"dns_record {op} needs the record id (cloudflare_dns_records)")
        if record_id and not re.fullmatch(r"[0-9a-f]{32}", str(record_id)):
            raise ChangeError("record id must be Cloudflare's 32-character hex id")
        zid, zname = self.views.zone_id(zone)
        if op == "delete":
            if body:
                raise ChangeError("delete takes no body")
            body = None
        else:
            if not isinstance(body, dict):
                raise ChangeError("body must be a JSON object: {type, name, content, ttl, "
                                  "proxied, comment?, priority?}")
            unknown = sorted(set(body) - FIELDS)
            if unknown:
                raise ChangeError(f"not DNS record fields: {', '.join(unknown)}")
            body = dict(body)
            rtype = str(body.get("type", "")).upper()
            if rtype not in RECORD_TYPES:
                raise ChangeError(f"type must be one of {', '.join(RECORD_TYPES)}")
            body["type"] = rtype
            if not body.get("name"):
                raise ChangeError("name is required")
            body["name"] = fqdn(body["name"], zname)
            if rtype not in ("SRV", "CAA") and not body.get("content"):
                raise ChangeError("content is required")
            if "proxied" in body and not isinstance(body["proxied"], bool):
                raise ChangeError("proxied must be true or false")
            if body.get("proxied") and rtype not in PROXIABLE:
                raise ChangeError(f"{rtype} records can't be proxied")
            if rtype in PROXIABLE and "proxied" not in body:
                raise ChangeError("say proxied: true or false explicitly")
            ttl = body.setdefault("ttl", 1)
            if not isinstance(ttl, int) or isinstance(ttl, bool) or not (
                    ttl == 1 or 60 <= ttl <= 86400):
                raise ChangeError("ttl must be 1 (automatic) or 60-86400 seconds")
        path = f"/zones/{zid}/dns_records" + (f"/{record_id}" if record_id else "")
        method = {"create": "POST", "update": "PUT", "delete": "DELETE"}[op]
        return DnsRequest(zid, zname, op, record_id, body, bool(allow_protected), method, path)

    def read_current(self, req: DnsRequest) -> Any:
        if req.operation == "create":
            # Bound to every record at that name, so a record added there meanwhile
            # (or a removed one) voids the token.
            rows = self.api.paged(f"/zones/{req.zone_id}/dns_records",
                                  {"name": req.body["name"]}, scope="dns")
            return sorted(([r.get("id"), r.get("type"), r.get("content"), r.get("proxied")]
                           for r in rows), key=str)
        rec = self.api.result("GET", req.path, scope="dns", allow_404=True)
        if rec is None:
            raise ChangeError(f"DNS record {req.record_id} not found in {req.zone}")
        return _record_view(rec)

    def run_guards(self, req: DnsRequest, current: Any) -> tuple[list[str], dict]:
        cur = current if isinstance(current, dict) else None
        proposed = req.body
        breaks = list(dict.fromkeys(protection(cur, req.zone) + protection(proposed, req.zone)))
        refusals = []
        if breaks and not req.allow_protected:
            refusals.append("protected record; changing it could break: " + "; ".join(breaks)
                            + ". Preview again with allow_protected=true only once Mark has seen "
                            "this and said yes")
        if req.operation == "create" and isinstance(current, list):
            if any(t == "CNAME" for _, t, _, _ in current) or (
                    proposed and proposed["type"] == "CNAME" and current):
                refusals.append(f"{proposed['name']} already has records; a CNAME can't share a "
                                "name with other records")
        extra: dict = {}
        if breaks:
            extra["would_break"] = breaks
        note = proxy_change(cur, proposed) if req.operation != "create" else proxy_change(
            None, proposed)
        if note:
            extra["proxy_change"] = note
        return refusals, extra

    def describe(self, req: DnsRequest, current: Any) -> tuple[str, list[str]]:
        cur = current if isinstance(current, dict) else None
        name = (req.body or cur or {}).get("name", "?")
        rtype = (req.body or cur or {}).get("type", "?")
        lines = diff_lines(cur if req.operation != "create" else None, req.body)
        return f"{req.operation} DNS {rtype} {name} in {req.zone}", lines

    def send(self, req: DnsRequest) -> Any:
        return self.api.result(req.method, req.path, json=req.body, scope="dns_write")

    def read_back(self, req: DnsRequest, result: Any) -> Any:
        if req.operation == "delete":
            gone = self.api.result("GET", req.path, scope="dns", allow_404=True)
            return {"deleted": gone is None}
        rid = (result or {}).get("id") or req.record_id
        rec = self.api.result("GET", f"/zones/{req.zone_id}/dns_records/{rid}", scope="dns",
                              allow_404=True)
        return _record_view(rec or result or {})
