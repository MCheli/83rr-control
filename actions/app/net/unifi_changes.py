"""UniFi changes: what can be changed, how its current state is read, which guard applies.

Only what the official Network Integration API offers: networks, Wi-Fi
broadcasts, firewall zones, firewall policies (and their ordering), switch ACL
rules (and their ordering), DNS policies, traffic matching lists, device
actions (restart, adopt), PoE port power cycle and client guest actions. It has
no port forwarding, static routes or WAN writes, so neither does this.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any

from . import unifi_guards as guards
from .gate import ChangeError, binding, canonical, diff_lines
from .redact import redact
from .spec import Spec
from .unifi import UniFiClient

SITE = "/v1/sites/{siteId}"


@dataclass(frozen=True)
class Op:
    method: str
    template: str  # the spec's path template
    reads: str  # how to read the current state: item, collection, ordering, device, client, pending


def _crud(collection: str, item_param: str, patch: bool = False) -> dict[str, Op]:
    coll = f"{SITE}{collection}"
    item = f"{coll}/{{{item_param}}}"
    ops = {
        "create": Op("POST", coll, "collection"),
        "update": Op("PUT", item, "item"),
        "delete": Op("DELETE", item, "item"),
    }
    if patch:
        ops["patch"] = Op("PATCH", item, "item")
    return ops


RESOURCES: dict[str, dict[str, Op]] = {
    "network": _crud("/networks", "networkId"),
    "wifi": _crud("/wifi/broadcasts", "wifiBroadcastId"),
    "firewall_zone": _crud("/firewall/zones", "firewallZoneId"),
    "firewall_policy": {
        **_crud("/firewall/policies", "firewallPolicyId", patch=True),
        "reorder": Op("PUT", f"{SITE}/firewall/policies/ordering", "ordering"),
    },
    "acl_rule": {
        **_crud("/acl-rules", "aclRuleId"),
        "reorder": Op("PUT", f"{SITE}/acl-rules/ordering", "ordering"),
    },
    "dns_policy": _crud("/dns/policies", "dnsPolicyId"),
    "traffic_list": _crud("/traffic-matching-lists", "trafficMatchingListId"),
    "device": {
        "restart": Op("POST", f"{SITE}/devices/{{deviceId}}/actions", "device"),
        "adopt": Op("POST", f"{SITE}/devices", "pending"),
    },
    "port": {
        "power_cycle": Op(
            "POST", f"{SITE}/devices/{{deviceId}}/interfaces/ports/{{portIdx}}/actions", "device"
        ),
    },
    "client": {
        "authorize_guest": Op("POST", f"{SITE}/clients/{{clientId}}/actions", "client"),
        "unauthorize_guest": Op("POST", f"{SITE}/clients/{{clientId}}/actions", "client"),
    },
}
ACTION_BODIES = {
    ("device", "restart"): {"action": "RESTART"},
    ("port", "power_cycle"): {"action": "POWER_CYCLE"},
    ("client", "authorize_guest"): {"action": "AUTHORIZE_GUEST_ACCESS"},
    ("client", "unauthorize_guest"): {"action": "UNAUTHORIZE_GUEST_ACCESS"},
}
NO_BODY = {"delete"}
NEEDS_ID = {"update", "delete", "patch", "restart", "power_cycle", "authorize_guest",
            "unauthorize_guest"}


def resource_help() -> str:
    return "; ".join(f"{r}: {', '.join(sorted(ops))}" for r, ops in sorted(RESOURCES.items()))


@dataclass
class Request:
    resource: str
    operation: str
    target_id: str | None
    body: Any
    allow_wifi_disconnect: bool = False
    method: str = ""
    path: str = ""
    params: dict = field(default_factory=dict)
    template: str = ""

    def binding(self, state: str) -> str:
        return binding(self.method, self.path, self.params, self.body,
                       self.allow_wifi_disconnect, self.resource, self.operation, state)

    def echo(self) -> dict:
        return {"resource": self.resource, "operation": self.operation, "id": self.target_id,
                "method": self.method, "path": self.path, "params": self.params or None}


class UniFiChanges:
    def __init__(self, api: UniFiClient, spec: Spec, ctx_options: dict | None = None):
        self.api = api
        self.spec = spec
        self.ctx_options = ctx_options or {}

    # ---- building a request -------------------------------------------

    def build(self, resource: str, operation: str, target_id: str | None, body: Any,
              allow_wifi_disconnect: bool = False) -> Request:
        resource = (resource or "").strip().lower()
        operation = (operation or "").strip().lower()
        if resource in {"wan", "wans"}:
            raise ChangeError("WAN settings are never changed from here")
        if resource in {"port_forward", "port_forwarding", "static_route", "route"}:
            raise ChangeError(f"the official UniFi API has no {resource} endpoints")
        if resource not in RESOURCES:
            raise ChangeError(f"unknown resource {resource!r}; one of: "
                              f"{', '.join(sorted(RESOURCES))}")
        ops = RESOURCES[resource]
        if operation not in ops:
            raise ChangeError(f"{resource} supports: {', '.join(sorted(ops))}")
        op = ops[operation]
        if operation in NEEDS_ID and not target_id:
            raise ChangeError(f"{resource} {operation} needs an id")
        if body is not None and not isinstance(body, dict):
            raise ChangeError("body must be a JSON object")
        body = copy.deepcopy(body) if body is not None else None
        params: dict = {}
        path = op.template.replace("{siteId}", self.api.site_id())

        if resource == "port":
            dev, _, idx = str(target_id).partition(":")
            if not dev or not idx.isdigit():
                raise ChangeError("port id is '<deviceId>:<portIdx>', e.g. '7b1c...:12'")
            path = path.replace("{deviceId}", dev).replace("{portIdx}", idx)
        elif target_id:
            if "/" in str(target_id) or "?" in str(target_id):
                raise ChangeError("bad id")
            start = path.find("{")
            if start != -1:
                path = path[:start] + str(target_id) + path[path.index("}", start) + 1:]
        if "{" in path:
            raise ChangeError(f"{resource} {operation}: missing id")

        if (resource, operation) in ACTION_BODIES:
            body = {**(body or {}), **ACTION_BODIES[(resource, operation)]}
        if operation == "reorder":
            body = body or {}
            if resource == "firewall_policy":
                src = body.pop("sourceFirewallZoneId", None)
                dst = body.pop("destinationFirewallZoneId", None)
                if not src or not dst:
                    raise ChangeError(
                        "firewall_policy reorder body: {sourceFirewallZoneId, "
                        "destinationFirewallZoneId, orderedFirewallPolicyIds: "
                        "{beforeSystemDefined: [...], afterSystemDefined: [...]}}"
                    )
                params = {"sourceFirewallZoneId": src, "destinationFirewallZoneId": dst}
        if operation in NO_BODY:
            if body:
                raise ChangeError(f"{operation} takes no body")
            body = None
        elif body is None:
            raise ChangeError(f"{resource} {operation} needs a body (see the UniFi API spec "
                              f"v{self.spec.version})")

        if body is not None:
            schema = self.spec.request_schema(op.method, op.template)
            if schema is None:
                raise ChangeError(f"the spec has no request body for {op.method} {op.template}")
            errors = self.spec.validate(schema, body)
            if errors:
                raise ChangeError("the body doesn't match the UniFi API spec:\n- "
                                  + "\n- ".join(errors))
        return Request(resource, operation, target_id, body, bool(allow_wifi_disconnect),
                       op.method, path, params, op.template)

    # ---- reading state --------------------------------------------------

    def read_current(self, req: Request) -> Any:
        reads = RESOURCES[req.resource][req.operation].reads
        sp = self.api.site_path()
        if reads == "item":
            obj = self.api.get(req.path, allow_404=True)
            if obj is None:
                raise ChangeError(f"{req.resource} {req.target_id} not found")
            return obj
        if reads == "collection":
            return sorted((r.get("id", "") for r in self.api.list_all(req.path)), key=str)
        if reads == "ordering":
            return self.api.get(req.path, req.params)
        if reads == "device":
            dev_id = str(req.target_id).partition(":")[0]
            obj = self.api.get(f"{sp}/devices/{dev_id}", allow_404=True)
            if obj is None:
                raise ChangeError(f"device {dev_id} not found")
            return obj
        if reads == "client":
            obj = self.api.get(f"{sp}/clients/{req.target_id}", allow_404=True)
            if obj is None:
                raise ChangeError(f"client {req.target_id} not found")
            return obj
        if reads == "pending":
            return self.api.list_all("/v1/pending-devices")
        raise ChangeError("internal: unknown read kind")

    def context(self, req: Request) -> guards.Context:
        sp = self.api.site_path()
        ctx = guards.Context(**self.ctx_options)
        nets = self.api.list_all(f"{sp}/networks")
        ctx.networks = [self.api.get(f"{sp}/networks/{n['id']}", allow_404=True) or n
                        for n in nets]
        ctx.zones = self.api.list_all(f"{sp}/firewall/zones")
        ctx.devices = self.api.list_all(f"{sp}/devices")
        if req.resource in {"device", "port", "client", "wifi", "acl_rule"}:
            ctx.clients = self.api.list_all(f"{sp}/clients")
        if req.resource in {"firewall_policy", "firewall_zone", "traffic_list"}:
            ctx.firewall_policies = self.api.list_all(f"{sp}/firewall/policies")
            ctx.traffic_lists = {t["id"]: t
                                 for t in self.api.list_all(f"{sp}/traffic-matching-lists")}
        if req.resource == "acl_rule":
            ctx.acl_rules = self.api.list_all(f"{sp}/acl-rules")
        return ctx

    # ---- guards and description ----------------------------------------

    @staticmethod
    def proposed(req: Request, current: Any) -> Any:
        if req.operation == "patch":
            return {**(current or {}), **(req.body or {})}
        if req.operation in {"update", "create"}:
            return req.body
        return None

    def run_guards(self, req: Request, ctx: guards.Context, current: Any
                   ) -> tuple[list[str], dict]:
        proposed = self.proposed(req, current)
        cur = current if isinstance(current, dict) else None
        extra: dict = {}
        r, op = req.resource, req.operation
        if r == "network":
            refusals = guards.check_network(ctx, op, cur, proposed)
        elif r == "firewall_zone":
            refusals = guards.check_zone(ctx, op, cur, proposed)
        elif r == "firewall_policy":
            if op == "reorder":
                refusals = guards.check_firewall_reorder(ctx, cur or {}, req.body or {})
            else:
                refusals = guards.check_firewall_policy(ctx, op, cur, proposed)
        elif r == "acl_rule":
            if op == "reorder":
                refusals = guards.check_acl_reorder(ctx, cur or {}, req.body or {})
            else:
                refusals = guards.check_acl_rule(ctx, op, cur, proposed)
        elif r == "traffic_list":
            refusals = guards.check_traffic_list(ctx, op, cur, proposed)
        elif r == "wifi":
            refusals = guards.check_wifi(ctx, op, cur, proposed, req.allow_wifi_disconnect)
            disrupts = op == "delete" or bool(
                cur and cur.get("enabled") and (proposed or {}).get("enabled") is False)
            moved = op == "update" and cur and proposed and (
                proposed.get("network") != cur.get("network")
                or (proposed.get("securityConfiguration") or {}).get("type")
                != (cur.get("securityConfiguration") or {}).get("type"))
            if disrupts or moved:
                extra["would_disconnect"] = guards.wifi_affected_clients(ctx, cur or {})
                extra["disconnect_note"] = (
                    "wireless clients on the access points that broadcast this SSID and inside "
                    "its network; the API doesn't say which SSID a client uses, so this may "
                    "include a few on other SSIDs")
        elif r == "device":
            refusals = guards.check_device_action(ctx, "RESTART", cur) if op == "restart" else []
        elif r == "port":
            idx = int(str(req.target_id).partition(":")[2])
            refusals = guards.check_port_action(ctx, cur, idx)
        elif r == "client":
            refusals = guards.check_client_action(ctx, op, cur)
        else:
            refusals = []
        return refusals, extra

    def describe(self, req: Request, current: Any) -> tuple[str, list[str]]:
        r, op = req.resource, req.operation
        cur = current if isinstance(current, dict) else {}
        name = cur.get("name") or (req.body or {}).get("name") or req.target_id or ""
        if op in {"create", "update", "patch", "delete"}:
            before = cur if op != "create" else None
            return f"{op} {r} {name!r}".strip(), diff_lines(before, self.proposed(req, current))
        if op == "reorder":
            return f"reorder {r}s", diff_lines(current, {**(current or {}), **(req.body or {})})
        if r == "device" and op == "restart":
            return (f"restart device {name!r}",
                    [f"RESTART {name} ({cur.get('model')}, {cur.get('ipAddress')})"])
        if r == "device" and op == "adopt":
            mac = (req.body or {}).get("macAddress")
            return f"adopt device {mac}", [f"ADOPT {canonical(req.body)}"]
        if r == "port":
            idx = str(req.target_id).partition(":")[2]
            return (f"power-cycle port {idx} on {name!r}",
                    [f"POWER_CYCLE PoE port {idx} on {name} ({cur.get('model')})"])
        if r == "client":
            return (f"{op} client {name!r}",
                    [f"{op.upper()} {name} ({cur.get('ipAddress')}): "
                     f"{canonical(redact(req.body))}"])
        return f"{op} {r}", [canonical(redact(req.body))]

    # ---- sending ---------------------------------------------------------

    def send(self, req: Request) -> Any:
        return self.api.request(req.method, req.path, params=req.params or None, json=req.body)

    def read_back(self, req: Request, result: Any) -> Any:
        if req.operation == "delete":
            gone = self.api.get(req.path, allow_404=True)
            return {"deleted": gone is None, "still_present": gone}
        if req.operation in {"update", "patch"}:
            return self.api.get(req.path, allow_404=True)
        if req.operation == "create" and isinstance(result, dict) and result.get("id") \
                and req.resource != "device":
            return self.api.get(f"{req.path}/{result['id']}", allow_404=True) or result
        if req.operation == "reorder":
            return self.api.get(req.path, req.params)
        if req.resource in {"device", "port"} and req.operation != "adopt":
            dev = self.read_current(req)
            return {"response": result,
                    "device": {k: dev.get(k) for k in ("id", "name", "state", "model")}}
        return result
