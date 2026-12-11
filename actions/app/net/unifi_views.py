"""UniFi reads, one function per view, every answer redacted.

GET /v1/net/unifi/<view>?<params> in main.py. "summary" is the small view the
control page shows to anyone on the LAN (counts, WAN, gateway load, access
points); the rest need an allowed, signed-in caller.
"""

from __future__ import annotations

import ipaddress
from typing import Any

from .redact import redact
from .unifi import UniFiClient, UniFiError
from .unifi_guards import Context, network_subnets

DEFAULT_LIMIT, MAX_LIMIT = 50, 200


def clamp(value: Any, lo: int, hi: int, default: int) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        return default
    return max(lo, min(n, hi))


def page_out(rows: list, offset: int, limit: int) -> dict:
    total = len(rows)
    window = rows[offset : offset + limit]
    out = {"total": total, "offset": offset, "count": len(window), "items": redact(window)}
    if offset + len(window) < total:
        out["next_offset"] = offset + len(window)
    return out


def _in(ip: str, nets: list) -> bool:
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return any(addr in n for n in nets)


def _features(d: dict) -> list[str]:
    return [str(f).lower() for f in d.get("features") or []]


def _is_ap(d: dict) -> bool:
    return "accesspoint" in _features(d) or "radios" in [
        str(i).lower() for i in d.get("interfaces") or []
    ]


def _gateway(devices: list[dict]) -> dict | None:
    found = Context(devices=devices).gateway_devices()
    return found[0] if found else None


class UniFiViews:
    def __init__(self, api: UniFiClient):
        self.api = api

    def sp(self, suffix: str = "") -> str:
        return self.api.site_path(suffix)

    def listing(
        self, suffix: str, offset: int = 0, limit: int = DEFAULT_LIMIT, sort_key: str | None = None
    ) -> dict:
        rows = self.api.list_all(self.sp(suffix))
        if sort_key:
            rows.sort(key=lambda r: (r.get(sort_key) is None, str(r.get(sort_key))))
        return page_out(rows, clamp(offset, 0, 10**6, 0), clamp(limit, 1, MAX_LIMIT, DEFAULT_LIMIT))

    # ---- views -----------------------------------------------------------

    def overview(self, **_) -> dict:
        info = self.api.get("/v1/info")
        site_id = self.api.site_id()
        sites = self.api.list_all("/v1/sites")
        devices = self.api.list_all(self.sp("/devices"))
        clients = self.api.list_all(self.sp("/clients"))
        out: dict[str, Any] = {
            "info": info,
            "site": next((s for s in sites if s.get("id") == site_id), {"id": site_id}),
            "devices": {"total": len(devices)},
            "clients": {"total": len(clients)},
        }
        for d in devices:
            st = str(d.get("state", "UNKNOWN"))
            out["devices"][st] = out["devices"].get(st, 0) + 1
        for c in clients:
            t = str(c.get("type", "OTHER")).lower()
            out["clients"][t] = out["clients"].get(t, 0) + 1
        for key, suffix in (
            ("networks", "/networks"),
            ("wifi_broadcasts", "/wifi/broadcasts"),
            ("firewall_zones", "/firewall/zones"),
            ("firewall_policies", "/firewall/policies"),
        ):
            out[key] = self.api.page(self.sp(suffix), 0, 1).get("totalCount")
        out["wans"] = self.api.list_all(self.sp("/wans"))
        gw = _gateway(devices)
        if gw:
            stats = self.api.get(self.sp(f"/devices/{gw['id']}/statistics/latest"), allow_404=True)
            out["gateway"] = {
                **{
                    k: gw.get(k)
                    for k in ("id", "name", "model", "ipAddress", "state", "firmwareVersion")
                },
                "latest": stats,
            }
        return redact(out)

    def summary(self, **_) -> dict:
        """For the control page: small, no client names or addresses."""
        info = self.api.get("/v1/info") or {}
        devices = self.api.list_all(self.sp("/devices"))
        clients = self.api.list_all(self.sp("/clients"))
        wans = self.api.list_all(self.sp("/wans"))
        by_state: dict[str, int] = {}
        for d in devices:
            st = str(d.get("state", "UNKNOWN"))
            by_state[st] = by_state.get(st, 0) + 1
        kinds: dict[str, int] = {}
        for c in clients:
            t = str(c.get("type", "OTHER")).lower()
            kinds[t] = kinds.get(t, 0) + 1
        aps = []
        for d in devices:
            if _is_ap(d):
                aps.append(
                    {
                        "name": d.get("name"),
                        "model": d.get("model"),
                        "state": d.get("state"),
                        "clients": sum(
                            1
                            for c in clients
                            if c.get("uplinkDeviceId") == d.get("id")
                            and c.get("type") == "WIRELESS"
                        ),
                    }
                )
        aps.sort(key=lambda a: -a["clients"])
        gw = _gateway(devices)
        gateway = None
        if gw:
            stats = (
                self.api.get(self.sp(f"/devices/{gw['id']}/statistics/latest"), allow_404=True)
                or {}
            )
            gateway = {
                "name": gw.get("name"),
                "model": gw.get("model"),
                "state": gw.get("state"),
                "firmware": gw.get("firmwareVersion"),
                "uptime_seconds": stats.get("uptimeSec"),
                "cpu_percent": stats.get("cpuUtilizationPct"),
                "memory_percent": stats.get("memoryUtilizationPct"),
                "uplink": stats.get("uplink"),
            }
        return redact(
            {
                "version": info.get("applicationVersion"),
                "devices": {"total": len(devices), "by_state": by_state},
                "clients": {"total": len(clients), **kinds},
                "access_points": aps,
                "wans": [{"name": w.get("name"), "id": w.get("id")} for w in wans],
                "gateway": gateway,
            }
        )

    def devices(self, offset=0, limit=DEFAULT_LIMIT, **_) -> dict:
        return self.listing("/devices", offset, limit, "name")

    def device(self, id: str = "", **_) -> dict:
        if not id:
            raise UniFiError("id is required")
        dev = self.api.get(self.sp(f"/devices/{id}"), allow_404=True)
        if dev is None:
            raise UniFiError(f"device {id} not found", 404)
        stats = self.api.get(self.sp(f"/devices/{id}/statistics/latest"), allow_404=True)
        return redact({"device": dev, "latest_statistics": stats})

    def pending_devices(self, offset=0, limit=DEFAULT_LIMIT, **_) -> dict:
        rows = self.api.list_all("/v1/pending-devices")
        return page_out(rows, clamp(offset, 0, 10**6, 0), clamp(limit, 1, MAX_LIMIT, DEFAULT_LIMIT))

    def clients(
        self,
        name=None,
        mac=None,
        ip=None,
        network=None,
        kind=None,
        offset=0,
        limit=DEFAULT_LIMIT,
        **_,
    ) -> dict:
        rows = self.api.list_all(self.sp("/clients"))
        if name:
            rows = [r for r in rows if name.lower() in str(r.get("name", "")).lower()]
        if mac:
            want = mac.lower().replace("-", "").replace(":", "")
            rows = [
                r for r in rows if want in str(r.get("macAddress", "")).lower().replace(":", "")
            ]
        if ip:
            try:
                net = ipaddress.ip_network(ip.strip(), strict=False)
            except ValueError as e:
                raise UniFiError(f"ip: {ip!r} is not an address or CIDR", 400) from e
            rows = [r for r in rows if r.get("ipAddress") and _in(r["ipAddress"], [net])]
        if network:
            nets = self.api.list_all(self.sp("/networks"))
            hit = next((n for n in nets if network in {n.get("id"), n.get("name")}), None) or next(
                (n for n in nets if str(n.get("name", "")).lower() == network.lower()), None
            )
            if hit is None:
                raise UniFiError(f"no network named {network!r}; see unifi_networks", 400)
            subnets = network_subnets(self.api.get(self.sp(f"/networks/{hit['id']}")) or {})
            rows = [r for r in rows if r.get("ipAddress") and _in(r["ipAddress"], subnets)]
        if kind:
            k = kind.strip().upper()
            if k not in {"WIRED", "WIRELESS", "VPN", "TELEPORT"}:
                raise UniFiError('kind: "wired" or "wireless" (or "vpn", "teleport")', 400)
            rows = [r for r in rows if r.get("type") == k]
        rows.sort(key=lambda r: str(r.get("name", "")).lower())
        return page_out(rows, clamp(offset, 0, 10**6, 0), clamp(limit, 1, MAX_LIMIT, DEFAULT_LIMIT))

    def client(self, id: str = "", **_) -> dict:
        if not id:
            raise UniFiError("id is required", 400)
        c = self.api.get(self.sp(f"/clients/{id}"), allow_404=True)
        if c is None:
            raise UniFiError(f"client {id} not found", 404)
        return redact(c)

    def networks(self, include_references=False, **_) -> dict:
        refs = str(include_references).lower() in {"1", "true", "yes"}
        out = []
        for n in self.api.list_all(self.sp("/networks")):
            d = self.api.get(self.sp(f"/networks/{n['id']}"), allow_404=True) or n
            if refs:
                d = {
                    **d,
                    "references": self.api.get(
                        self.sp(f"/networks/{n['id']}/references"), allow_404=True
                    ),
                }
            out.append(d)
        return page_out(out, 0, MAX_LIMIT)

    def wifi(self, **_) -> dict:
        rows = self.api.list_all(self.sp("/wifi/broadcasts"))
        out = [
            self.api.get(self.sp(f"/wifi/broadcasts/{w['id']}"), allow_404=True) or w for w in rows
        ]
        return page_out(out, 0, MAX_LIMIT)

    def firewall_zones(self, **_) -> dict:
        return self.listing("/firewall/zones", 0, MAX_LIMIT, "name")

    def firewall_policies(
        self, source_zone=None, destination_zone=None, offset=0, limit=100, **_
    ) -> dict:
        zones = self.api.list_all(self.sp("/firewall/zones"))
        names = {z["id"]: z.get("name") for z in zones}

        def zone_id(v):
            if not v:
                return None
            for z in zones:
                if v in {z.get("id"), z.get("name")} or str(z.get("name", "")).lower() == v.lower():
                    return z["id"]
            raise UniFiError(f"no firewall zone {v!r}; see unifi_firewall_zones", 400)

        src, dst = zone_id(source_zone), zone_id(destination_zone)
        rows = self.api.list_all(self.sp("/firewall/policies"))
        if src:
            rows = [p for p in rows if (p.get("source") or {}).get("zoneId") == src]
        if dst:
            rows = [p for p in rows if (p.get("destination") or {}).get("zoneId") == dst]
        for p in rows:
            p["sourceZone"] = names.get((p.get("source") or {}).get("zoneId"))
            p["destinationZone"] = names.get((p.get("destination") or {}).get("zoneId"))
        rows.sort(key=lambda p: (p.get("index") is None, p.get("index") or 0))
        out = page_out(rows, clamp(offset, 0, 10**6, 0), clamp(limit, 1, MAX_LIMIT, 100))
        if src and dst:
            out["ordering"] = self.api.get(
                self.sp("/firewall/policies/ordering"),
                {"sourceFirewallZoneId": src, "destinationFirewallZoneId": dst},
            )
        return out

    def acl_rules(self, **_) -> dict:
        out = self.listing("/acl-rules", 0, MAX_LIMIT, "index")
        out["ordering"] = self.api.get(self.sp("/acl-rules/ordering"))
        return out

    def dns_policies(self, **_) -> dict:
        return self.listing("/dns/policies", 0, MAX_LIMIT)

    def traffic_lists(self, **_) -> dict:
        rows = self.api.list_all(self.sp("/traffic-matching-lists"))
        out = [
            self.api.get(self.sp(f"/traffic-matching-lists/{t['id']}"), allow_404=True) or t
            for t in rows
        ]
        return page_out(out, 0, MAX_LIMIT)

    def wans(self, **_) -> dict:
        return self.listing("/wans", 0, MAX_LIMIT)

    def vpn(self, **_) -> dict:
        return redact(
            {
                "servers": self.api.list_all(self.sp("/vpn/servers")),
                "site_to_site_tunnels": self.api.list_all(self.sp("/vpn/site-to-site-tunnels")),
            }
        )


VIEWS = (
    "summary",
    "overview",
    "devices",
    "device",
    "pending_devices",
    "clients",
    "client",
    "networks",
    "wifi",
    "firewall_zones",
    "firewall_policies",
    "acl_rules",
    "dns_policies",
    "traffic_lists",
    "wans",
    "vpn",
)
