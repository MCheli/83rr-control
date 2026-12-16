"""Helpers for the network tests: a ChangeManager-like wrapper and a fake Cloudflare API."""

from __future__ import annotations

import copy
import json
import re
import uuid

import httpx

from app.net.gate import ChangeError

MARK = "mark@example.com"
ZONE_ID = "a" * 32
ZONE = "markcheli.com"


class Changes:
    """preview(user, resource, operation, id, body, allow_wifi_disconnect) / apply(user, token)
    for UniFi, over NetService; apply raises ChangeError when it didn't apply."""

    def __init__(self, net, provider="unifi"):
        self.net, self.provider = net, provider

    def preview(self, user, resource, operation, id=None, body=None,
                allow_wifi_disconnect=False):
        return self.net.preview(user, "unifi", {
            "resource": resource, "operation": operation, "id": id, "body": body,
            "allow_wifi_disconnect": allow_wifi_disconnect})

    def apply(self, user, token):
        out = self.net.apply(user, self.provider, token)
        if not out["ok"]:
            raise ChangeError(out["error"])
        return out


def preview_ok(changes, *args, caller=MARK, **kw) -> dict:
    out = changes.preview(caller, *args, **kw)
    assert out["ok"], out.get("refused")
    return out


def preview_refused(changes, *args, caller=MARK, **kw) -> list[str]:
    out = changes.preview(caller, *args, **kw)
    assert not out["ok"], out
    assert "confirm_token" not in out
    return out["refused"]


def rid(n: int) -> str:
    return f"{n:032x}"


def record(n, rtype, name, content, proxied=False, **extra):
    return {"id": rid(n), "type": rtype, "name": name, "content": content, "proxied": proxied,
            "ttl": 1, "proxiable": rtype in ("A", "AAAA", "CNAME"), "zone_id": ZONE_ID,
            "zone_name": ZONE, "modified_on": "2026-12-08T10:00:00Z", **extra}


class FakeCloudflare:
    """Cloudflare API v4 as httpx.MockTransport: one zone, a few records, a token that can
    read and edit DNS and gets 403 on settings and analytics unless allowed."""

    def __init__(self):
        self.calls: list[tuple[str, str, dict | None]] = []
        self.writes: list[tuple[str, str, dict | None]] = []
        self.can_read_settings = False
        self.can_read_analytics = False
        # GraphQL analytics: 403 unless allowed; gql_error makes it answer 200 + errors
        self.gql_error: dict | None = None
        self.gql_queries: list[str] = []
        self.gql_limits = {d: {"enabled": True, "maxDuration": 86400, "notOlderThan": 2678400,
                               "maxPageSize": 10000}
                           for d in ("firewallEventsAdaptiveGroups", "firewallEventsAdaptive",
                                     "httpRequestsAdaptiveGroups")}
        self.fw_groups = {
            "by_action": [{"count": 30, "dimensions": {"action": "block"}},
                          {"count": 12, "dimensions": {"action": "managed_challenge"}},
                          {"count": 5, "dimensions": {"action": "skip"}},
                          {"count": 3, "dimensions": {"action": "log"}}],
            "by_source": [{"count": 25, "dimensions": {"source": "firewallManaged"}},
                          {"count": 15, "dimensions": {"source": "firewallCustom"}},
                          {"count": 6, "dimensions": {"source": "botFight"}},
                          {"count": 4, "dimensions": {"source": "ip"}}],
            "by_country": [{"count": 20, "dimensions": {"clientCountryName": "CN"}},
                           {"count": 10, "dimensions": {"clientCountryName": "US"}}],
            "by_path": [{"count": 18, "dimensions": {"clientRequestPath": "/wp-login.php"}},
                        {"count": 9, "dimensions": {"clientRequestPath": "/.env"}}],
            "by_asn": [{"count": 14, "dimensions": {"clientAsn": "4134",
                                                    "clientASNDescription": "CHINANET"}}],
            "by_host": [{"count": 40, "dimensions": {"clientRequestHTTPHost": "markcheli.com"}}],
        }
        self.fw_events = [{
            "datetime": f"2026-12-11T10:{59 - i:02d}:00Z", "action": "block",
            "source": "firewallCustom", "ruleId": "r" * 32, "description": "Block wp probes",
            "rayName": f"ray{i}", "clientIP": "198.51.100.23",
            "clientRequestHTTPHost": "markcheli.com", "clientRequestHTTPMethodName": "GET",
            "clientRequestPath": "/wp-login.php", "clientRequestQuery": "?x=" + "a" * 300,
            "clientCountryName": "CN", "clientAsn": "4134", "clientASNDescription": "CHINANET",
            "userAgent": "Mozilla/5.0 " + "b" * 300, "edgeResponseStatus": 403}
            for i in range(30)]
        self.http_day = {"sum": {
            "requests": 100, "cachedRequests": 10, "bytes": 5000, "cachedBytes": 1000,
            "threats": 1, "pageViews": 40,
            "countryMap": [{"clientCountryName": "US", "requests": 70, "threats": 0,
                            "bytes": 3500},
                           {"clientCountryName": "DE", "requests": 20, "threats": 0,
                            "bytes": 1000},
                           {"clientCountryName": "CN", "requests": 10, "threats": 1,
                            "bytes": 500}],
            "responseStatusMap": [{"edgeResponseStatus": 200, "requests": 80},
                                  {"edgeResponseStatus": 403, "requests": 15},
                                  {"edgeResponseStatus": 502, "requests": 5}]},
            "uniq": {"uniques": 7}}
        self.http_groups = {"by_host": [
            {"count": 60, "sum": {"edgeResponseBytes": 3000},
             "dimensions": {"clientRequestHTTPHost": "markcheli.com"}},
            {"count": 40, "sum": {"edgeResponseBytes": 2000},
             "dimensions": {"clientRequestHTTPHost": "control.markcheli.com"}}]}
        # rulesets / IP access rules / bot management: 403 unless allowed
        self.can_read_waf = False
        self.can_read_firewall = False
        self.can_read_bots = False
        self.entrypoints = {
            "http_request_firewall_custom": {"id": "c" * 32, "rules": [
                {"id": "1" * 32, "description": "Block wp probes", "action": "block",
                 "enabled": True, "expression": '(http.request.uri.path contains "/wp-")'},
                {"id": "2" * 32, "description": "Let the agent in", "action": "skip",
                 "enabled": True, "action_parameters": {"products": ["bic"]},
                 "expression": '(http.request.headers["x-agent"][0] eq "s3cr3t-value")'}]},
            "http_request_firewall_managed": {"id": "d" * 32, "rules": [
                {"id": "3" * 32, "action": "execute", "enabled": True,
                 "expression": "true", "action_parameters": {
                     "id": "e" * 32, "overrides": {"sensitivity_level": "medium",
                                                   "categories": [{"category": "wordpress",
                                                                   "enabled": False}]}}}]},
        }
        self.rulesets = [{"id": "e" * 32, "name": "Cloudflare Managed Ruleset",
                          "kind": "managed", "phase": "http_request_firewall_managed"}]
        self.access_rules = [{"id": "f" * 32, "mode": "block", "notes": "scanner",
                              "configuration": {"target": "country", "value": "T1"},
                              "scope": {"type": "zone"}, "created_on": "2026-12-01T00:00:00Z"}]
        self.zones = [{"id": ZONE_ID, "name": ZONE, "status": "active", "paused": False,
                       "type": "full", "name_servers": ["a.ns.cloudflare.com"],
                       "plan": {"name": "Free Website"}}]
        self.records = {r["id"]: r for r in [
            record(1, "A", "markcheli.com", "203.0.113.7", True),
            record(2, "A", "control.markcheli.com", "203.0.113.7", True),
            record(3, "A", "tasks.markcheli.com", "203.0.113.7", True),
            record(4, "MX", "markcheli.com", "mx1.mail.example", priority=10),
            record(5, "TXT", "markcheli.com", '"v=spf1 include:_spf.example ~all"'),
            record(6, "TXT", "_dmarc.markcheli.com", "v=DMARC1; p=quarantine"),
            record(7, "CNAME", "s1._domainkey.markcheli.com", "dkim.example", False),
            record(8, "A", "cookbook.markcheli.com", "203.0.113.7", True),
            record(9, "A", "lab.ops.markcheli.com", "192.168.1.179", False),
            record(10, "A", "knowledge.markcheli.com", "203.0.113.7", True),
            record(11, "A", "imessage.markcheli.com", "203.0.113.7", True),
            record(12, "A", "dispatch.markcheli.com", "203.0.113.7", True),
            record(13, "A", "mcp.markcheli.com", "203.0.113.7", True),
        ]}

    def transport(self):
        return httpx.MockTransport(self.handle)

    @staticmethod
    def ok(result, info=None):
        body = {"success": True, "errors": [], "messages": [], "result": result}
        if info:
            body["result_info"] = info
        return httpx.Response(200, json=body)

    @classmethod
    def too_many_per_page(cls):
        # what Cloudflare answers on /zones and /zones/{id}/rulesets above 50
        return cls.fail(400, 10021, "query parameter error: per_page cannot be greater than 50")

    @staticmethod
    def fail(status, code, message):
        return httpx.Response(status, json={"success": False, "errors": [
            {"code": code, "message": message}], "result": None})

    def handle(self, req: httpx.Request) -> httpx.Response:
        assert req.headers.get("Authorization") == "Bearer cf-test-token"
        path = req.url.path.removeprefix("/client/v4")
        body = json.loads(req.content) if req.content else None
        self.calls.append((req.method, path, body))
        if path == "/graphql":
            return self.graphql(body["query"])
        if req.method == "GET" and path.startswith(f"/zones/{ZONE_ID}/") and (
                "/rulesets" in path or "/firewall/" in path or path.endswith("/bot_management")):
            return self.security_rest(path, req.url.params)
        if req.method != "GET":
            self.writes.append((req.method, path, body))
        if path == "/zones":
            if int(req.url.params.get("per_page", 20)) > 50:
                return self.too_many_per_page()
            return self.ok(self.zones, {"page": 1, "total_pages": 1})
        if path == f"/zones/{ZONE_ID}/settings":
            if not self.can_read_settings:
                return self.fail(403, 9109, "Unauthorized to access requested resource")
            return self.ok([{"id": "ssl", "value": "strict"}, {"id": "min_tls_version",
                                                               "value": "1.2"},
                            {"id": "security_level", "value": "medium"},
                            {"id": "browser_check", "value": "on"},
                            {"id": "challenge_ttl", "value": 1800},
                            {"id": "privacy_pass", "value": "on"}])
        m = re.match(rf"^/zones/{ZONE_ID}/dns_records(?:/([0-9a-f]{{32}}))?$", path)
        if not m:
            return self.fail(404, 7003, "no route")
        rec_id = m.group(1)
        if rec_id is None:
            if req.method == "GET":
                rows = list(self.records.values())
                name = req.url.params.get("name")
                rtype = req.url.params.get("type")
                if name:
                    rows = [r for r in rows if r["name"] == name]
                if rtype:
                    rows = [r for r in rows if r["type"] == rtype]
                return self.ok([copy.deepcopy(r) for r in rows],
                               {"page": 1, "total_pages": 1, "count": len(rows)})
            if req.method == "POST":
                new = {**record(0, body["type"], body["name"], body.get("content")),
                       **body, "id": uuid.uuid4().hex}
                self.records[new["id"]] = new
                return self.ok(copy.deepcopy(new))
            return self.fail(405, 0, "method")
        if rec_id not in self.records:
            return self.fail(404, 81044, "Record does not exist.")
        if req.method == "GET":
            return self.ok(copy.deepcopy(self.records[rec_id]))
        if req.method == "PUT":
            self.records[rec_id] = {**self.records[rec_id], **body}
            return self.ok(copy.deepcopy(self.records[rec_id]))
        if req.method == "DELETE":
            del self.records[rec_id]
            return self.ok({"id": rec_id})
        return self.fail(405, 0, "method")

    # ---- GraphQL analytics ------------------------------------------------

    def graphql(self, query: str) -> httpx.Response:
        self.gql_queries.append(query)
        if not self.can_read_analytics:
            return self.fail(403, 10000, "Authentication error")
        if self.gql_error:
            return httpx.Response(200, json={"data": None, "errors": [self.gql_error]})
        zone: dict = {}
        if "settings {" in query:
            zone["settings"] = {d: v for d, v in self.gql_limits.items() if d in query}
        for alias, dataset, limit in re.findall(r"(?:(\w+):\s*)?(\w+)\(limit: (\d+)", query):
            key = alias or dataset
            if dataset == "firewallEventsAdaptiveGroups":
                zone[key] = copy.deepcopy(self.fw_groups.get(alias, []))
            elif dataset == "firewallEventsAdaptive":
                lo = self.events_served
                zone[key] = copy.deepcopy(self.fw_events[lo:lo + int(limit)])
                self.events_served += len(zone[key])
            elif dataset == "httpRequestsAdaptiveGroups":
                zone[key] = copy.deepcopy(self.http_groups.get(alias, []))
            elif dataset == "httpRequests1hGroups":
                zone[key] = [{"dimensions": {"datetime": "2026-12-11T10:00:00Z"},
                              **copy.deepcopy(self.http_day)}]
            elif dataset == "httpRequests1dGroups":
                zone[key] = [{"dimensions": {"date": "2026-12-09"},
                              **copy.deepcopy(self.http_day)}]
        return httpx.Response(200, json={"data": {"viewer": {"zones": [zone]}}, "errors": None})

    events_served = 0

    # ---- rulesets, IP access rules, bot management --------------------------

    def security_rest(self, path: str, params) -> httpx.Response:
        sub = path.removeprefix(f"/zones/{ZONE_ID}")
        if sub == "/rulesets" or sub.startswith("/rulesets/"):
            if not self.can_read_waf:
                return self.fail(403, 10000, "request is not authorized")
            if sub == "/rulesets":
                # cursor paging: per_page 1-50, next page in result_info.cursors.after
                per_page = int(params.get("per_page", 50))
                if per_page > 50:
                    return self.too_many_per_page()
                start = int(params.get("cursor", "0"))
                rows = self.rulesets[start:start + per_page]
                info = ({"cursors": {"after": str(start + per_page)}}
                        if start + per_page < len(self.rulesets) else {})
                return self.ok(copy.deepcopy(rows), info)
            phase = sub.split("/")[3]
            if phase not in self.entrypoints:
                return self.fail(404, 10003, "could not find entrypoint ruleset")
            return self.ok(copy.deepcopy(self.entrypoints[phase]))
        if sub == "/firewall/access_rules/rules":
            if not self.can_read_firewall:
                return self.fail(403, 10000, "Authentication error")
            # page paging; result_info has total_count but no total_pages
            page, per_page = int(params.get("page", 1)), int(params.get("per_page", 20))
            rows = self.access_rules[(page - 1) * per_page:page * per_page]
            return self.ok(copy.deepcopy(rows), {"page": page, "per_page": per_page,
                                                 "count": len(rows),
                                                 "total_count": len(self.access_rules)})
        if sub == "/bot_management":
            if not self.can_read_bots:
                return self.fail(403, 10000, "Authentication error")
            return self.ok({"fight_mode": True, "enable_js": True, "using_latest_model": True})
        return self.fail(404, 7003, "no route")
