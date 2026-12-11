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
            if not self.can_read_analytics:
                return self.fail(403, 10000, "Authentication error")
            return httpx.Response(200, json={"data": {"viewer": {"zones": [{
                "httpRequests1dGroups": [{"dimensions": {"date": "2026-12-09"},
                                          "sum": {"requests": 100, "cachedRequests": 10,
                                                  "bytes": 5000, "threats": 1,
                                                  "pageViews": 40},
                                          "uniq": {"uniques": 7}}]}]}}, "errors": None})
        if req.method != "GET":
            self.writes.append((req.method, path, body))
        if path == "/zones":
            return self.ok(self.zones, {"page": 1, "total_pages": 1})
        if path == f"/zones/{ZONE_ID}/settings":
            if not self.can_read_settings:
                return self.fail(403, 9109, "Unauthorized to access requested resource")
            return self.ok([{"id": "ssl", "value": "strict"}, {"id": "min_tls_version",
                                                               "value": "1.2"}])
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
