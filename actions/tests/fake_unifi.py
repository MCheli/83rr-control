"""A fake UniFi Network Integration API (httpx.MockTransport), shaped like the v11.0.104 spec.

The house as the guards expect it: LAN 192.168.1.0/24 (gateway 192.168.1.108) in
the Internal zone, an IoT VLAN, the UDM SE, the USW Pro 24 core switch, a small
PoE switch, a spare PoE switch, one access point, and the protected hosts.
"""

from __future__ import annotations

import copy
import json
import re
import uuid

import httpx

SITE = "00000000-0000-4000-8000-000000000001"


def uid(n: int) -> str:
    return f"00000000-0000-4000-8000-{n:012d}"


N_LAN, N_IOT = uid(101), uid(102)
Z_INT, Z_GW, Z_EXT, Z_IOT = uid(201), uid(202), uid(203), uid(204)
D_GW, D_CORE, D_SW8, D_SPARE, D_AP = uid(301), uid(302), uid(303), uid(304), uid(305)
C_R630, C_MINI1, C_MINI2, C_NAS, C_HA, C_PHONE, C_LAPTOP = (uid(400 + i) for i in range(1, 8))
W_HOME, W_IOT = uid(501), uid(502)
P_SYS_ALLOW, P_USER_ALLOW, P_USER_BLOCK, P_IOT_BLOCK = uid(601), uid(602), uid(603), uid(604)
T_SERVERS, T_PORTS = uid(701), uid(702)
A_ALLOW, A_IOT_BLOCK = uid(801), uid(802)

SYSTEM = {"origin": "SYSTEM_DEFINED"}
USER = {"origin": "USER_DEFINED"}


def gw_network(nid, name, host, prefix, zone, vlan, default=False):
    return {
        "management": "GATEWAY",
        "id": nid,
        "name": name,
        "enabled": True,
        "vlanId": vlan,
        "default": default,
        "metadata": SYSTEM if default else USER,
        "zoneId": zone,
        "cellularBackupEnabled": False,
        "internetAccessEnabled": True,
        "isolationEnabled": False,
        "mdnsForwardingEnabled": True,
        "ipv4Configuration": {
            "autoScaleEnabled": False,
            "hostIpAddress": host,
            "prefixLength": prefix,
            "dhcpConfiguration": {"mode": "SERVER", "leaseTimeSeconds": 86400, "pingConflictDetectionEnabled": True,
                                  "ipAddressRange": {"start": f"{host.rsplit('.', 1)[0]}.6",
                                                     "stop": f"{host.rsplit('.', 1)[0]}.254"}},
        },
    }


def policy(pid, name, action, src_zone, dst_zone, enabled=True, origin=USER, src_filter=None, dst_filter=None,
           index=1000, scope=None):
    p = {
        "id": pid,
        "name": name,
        "enabled": enabled,
        "action": {"type": action, **({"allowReturnTraffic": True} if action == "ALLOW" else {})},
        "source": {"zoneId": src_zone},
        "destination": {"zoneId": dst_zone},
        "ipProtocolScope": scope or {"ipVersion": "IPV4_AND_IPV6"},
        "loggingEnabled": False,
        "reportFlowEnabled": True,
        "metadata": origin,
        "index": index,
    }
    if src_filter:
        p["source"]["trafficFilter"] = src_filter
    if dst_filter:
        p["destination"]["trafficFilter"] = dst_filter
    return p


def ip_filter(*values, opposite=False, ports=None, kind="IP_ADDRESS"):
    items = []
    for v in values:
        if "-" in v:
            a, b = v.split("-")
            items.append({"type": "IP_ADDRESS_RANGE", "start": a, "stop": b})
        elif "/" in v:
            items.append({"type": "SUBNET", "value": v})
        else:
            items.append({"type": "IP_ADDRESS", "value": v})
    f = {"type": kind, "ipAddressFilter": {"type": "IP_ADDRESSES", "matchOpposite": opposite, "items": items}}
    if ports:
        f["portFilter"] = {"type": "PORTS", "matchOpposite": False,
                           "items": [{"type": "PORT_NUMBER", "value": p} for p in ports]}
    return f


def port_filter(*ports, opposite=False):
    return {"type": "PORT", "portFilter": {"type": "PORTS", "matchOpposite": opposite,
                                           "items": [{"type": "PORT_NUMBER", "value": p} for p in ports]}}


def device(did, name, model, ip, mac, features, interfaces=("ports",)):
    return {
        "id": did, "name": name, "model": model, "ipAddress": ip, "macAddress": mac, "state": "ONLINE",
        "features": list(features), "interfaces": list(interfaces), "firmwareVersion": "7.1.0",
        "firmwareUpdatable": False, "supported": True, "configurationId": "abc",
    }


def client(cid, name, ip, mac, kind, uplink):
    return {"id": cid, "name": name, "ipAddress": ip, "macAddress": mac, "type": kind, "uplinkDeviceId": uplink,
            "access": {"type": "DEFAULT"}, "connectedAt": "2026-12-10T10:00:00Z"}


class FakeUniFi:
    def __init__(self):
        self.calls: list[tuple[str, str, dict | None]] = []
        self.writes: list[tuple[str, str, dict | None]] = []
        self.info = {"applicationVersion": "11.0.104"}
        self.sites = [{"id": SITE, "internalReference": "default", "name": "Default"}]
        self.data = {
            "networks": {
                N_LAN: gw_network(N_LAN, "Default", "192.168.1.108", 24, Z_INT, 1, default=True),
                N_IOT: gw_network(N_IOT, "IoT", "10.0.20.1", 24, Z_IOT, 20),
            },
            "firewall/zones": {
                Z_INT: {"id": Z_INT, "name": "Internal", "networkIds": [N_LAN], "metadata": SYSTEM},
                Z_GW: {"id": Z_GW, "name": "Gateway", "networkIds": [], "metadata": SYSTEM},
                Z_EXT: {"id": Z_EXT, "name": "External", "networkIds": [], "metadata": SYSTEM},
                Z_IOT: {"id": Z_IOT, "name": "IoT", "networkIds": [N_IOT], "metadata": USER},
            },
            "firewall/policies": {
                P_SYS_ALLOW: policy(P_SYS_ALLOW, "Allow Internal to Gateway", "ALLOW", Z_INT, Z_GW, origin=SYSTEM,
                                    index=30000),
                P_USER_ALLOW: policy(P_USER_ALLOW, "Allow LAN to servers", "ALLOW", Z_INT, Z_INT,
                                     dst_filter=ip_filter("192.168.1.179", "192.168.1.161"), index=10000),
                P_USER_BLOCK: policy(P_USER_BLOCK, "Block LAN to old NAS", "BLOCK", Z_INT, Z_INT,
                                     dst_filter=ip_filter("192.168.1.179"), enabled=True, index=10001),
                P_IOT_BLOCK: policy(P_IOT_BLOCK, "Block IoT to LAN", "BLOCK", Z_IOT, Z_INT, index=10002),
            },
            "traffic-matching-lists": {
                T_SERVERS: {"id": T_SERVERS, "name": "Servers", "type": "IPV4_ADDRESSES",
                            "items": [{"type": "IP_ADDRESS", "value": "10.0.20.50"}]},
                T_PORTS: {"id": T_PORTS, "name": "Web ports", "type": "PORTS",
                          "items": [{"type": "PORT_NUMBER", "value": 8080}]},
            },
            "acl-rules": {
                A_ALLOW: {"id": A_ALLOW, "type": "IPV4", "name": "Allow LAN to R630", "action": "ALLOW",
                          "enabled": True, "index": 0, "metadata": USER,
                          "destinationFilter": {"type": "IP_ADDRESSES_OR_SUBNETS",
                                                "ipAddressesOrSubnets": ["192.168.1.179"]}},
                A_IOT_BLOCK: {"id": A_IOT_BLOCK, "type": "IPV4", "name": "Block IoT east-west", "action": "BLOCK",
                              "enabled": True, "index": 1, "metadata": USER,
                              "sourceFilter": {"type": "NETWORKS", "networkIds": [N_IOT]},
                              "destinationFilter": {"type": "NETWORKS", "networkIds": [N_IOT]}},
            },
            "dns/policies": {},
            "hotspot/vouchers": {},
            "wifi/broadcasts": {
                W_HOME: {"id": W_HOME, "type": "STANDARD", "name": "Home", "enabled": True, "metadata": USER,
                         "network": {"type": "NATIVE"},
                         "securityConfiguration": {"type": "WPA2_WPA3_PERSONAL", "passphrase": "hunter2-secret"},
                         "clientIsolationEnabled": False, "hideName": False, "channel2gLockedTo6": False,
                         "dtimPeriod2gLockedTo3": False, "multicastToUnicastConversionEnabled": False,
                         "uapsdEnabled": False},
                W_IOT: {"id": W_IOT, "type": "IOT_OPTIMIZED", "name": "IoT", "enabled": True, "metadata": USER,
                        "network": {"type": "SPECIFIC", "networkId": N_IOT},
                        "securityConfiguration": {"type": "WPA2_PERSONAL", "passphrase": "iot-pass"},
                        "clientIsolationEnabled": False, "hideName": False, "channel2gLockedTo6": False,
                        "dtimPeriod2gLockedTo3": False, "multicastToUnicastConversionEnabled": False,
                        "uapsdEnabled": False},
            },
            "devices": {
                D_GW: device(D_GW, "UDM SE", "UDMSE", "192.168.1.108", "aa:00:00:00:00:01", ["gateway", "switching"]),
                D_CORE: device(D_CORE, "Core switch", "USW Pro 24", "192.168.1.2", "aa:00:00:00:00:02", ["switching"]),
                D_SW8: device(D_SW8, "Office switch", "USW Lite 8 PoE", "192.168.1.3", "aa:00:00:00:00:03",
                              ["switching"]),
                D_SPARE: device(D_SPARE, "Garage switch", "USW Flex Mini", "192.168.1.4", "aa:00:00:00:00:04",
                                ["switching"]),
                D_AP: device(D_AP, "Living room AP", "U7 Pro", "192.168.1.5", "aa:00:00:00:00:05", ["accessPoint"],
                             ("radios",)),
            },
            "clients": {
                C_R630: client(C_R630, "83rr-poweredge", "192.168.1.179", "bb:00:00:00:00:01", "WIRED", D_CORE),
                C_MINI1: client(C_MINI1, "mac-mini", "192.168.1.161", "bb:00:00:00:00:02", "WIRED", D_CORE),
                C_MINI2: client(C_MINI2, "mac-mini wifi", "192.168.1.162", "bb:00:00:00:00:03", "WIRELESS", D_AP),
                C_NAS: client(C_NAS, "nas", "192.168.1.201", "bb:00:00:00:00:04", "WIRED", D_CORE),
                C_HA: client(C_HA, "ha-yellow", "192.168.1.121", "bb:00:00:00:00:05", "WIRED", D_SW8),
                C_PHONE: client(C_PHONE, "Mark's iPhone", "192.168.1.50", "bb:00:00:00:00:06", "WIRELESS", D_AP),
                C_LAPTOP: client(C_LAPTOP, "Plug", "10.0.20.40", "bb:00:00:00:00:07", "WIRELESS", D_AP),
            },
            "vpn/servers": {uid(901): {"id": uid(901), "type": "WIREGUARD", "name": "Home VPN", "enabled": True,
                                       "metadata": USER, "privateKey": "wg-private-key", "presharedKey": "psk"}},
            "vpn/site-to-site-tunnels": {},
            "wans": {uid(951): {"id": uid(951), "name": "Internet 1"}},
            "radius/profiles": {},
        }
        self.orderings = {
            (Z_INT, Z_INT): {"orderedFirewallPolicyIds": {"beforeSystemDefined": [P_USER_ALLOW, P_USER_BLOCK],
                                                          "afterSystemDefined": []}},
            (Z_IOT, Z_INT): {"orderedFirewallPolicyIds": {"beforeSystemDefined": [P_IOT_BLOCK],
                                                          "afterSystemDefined": []}},
        }
        self.acl_order = {"orderedAclRuleIds": [A_ALLOW, A_IOT_BLOCK]}
        self.stats = {"uptimeSec": 100, "cpuUtilizationPct": 3.0}
        self.pending = [{"macAddress": "cc:00:00:00:00:01", "model": "U6 Lite"}]

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def page(self, rows, req):
        offset = int(req.url.params.get("offset", 0))
        limit = int(req.url.params.get("limit", 25))
        window = rows[offset : offset + limit]
        return {"offset": offset, "limit": limit, "count": len(window), "totalCount": len(rows), "data": window}

    def handle(self, req: httpx.Request) -> httpx.Response:
        assert req.headers.get("X-API-KEY") == "test-key"
        path = req.url.path.removeprefix("/proxy/network/integration")
        body = json.loads(req.content) if req.content else None
        self.calls.append((req.method, path, body))
        if req.method != "GET":
            self.writes.append((req.method, path, body))
        if path == "/v1/info":
            return httpx.Response(200, json=self.info)
        if path == "/v1/sites":
            return httpx.Response(200, json=self.page(self.sites, req))
        if path == "/v1/pending-devices" and req.method == "GET":
            return httpx.Response(200, json=self.page(self.pending, req))
        m = re.match(rf"^/v1/sites/{SITE}/(.+)$", path)
        if not m:
            return httpx.Response(404, json={"message": "not found"})
        rest = m.group(1)

        if rest == "firewall/policies/ordering":
            key = (req.url.params["sourceFirewallZoneId"], req.url.params["destinationFirewallZoneId"])
            if req.method == "PUT":
                self.orderings[key] = body
            return httpx.Response(200, json=self.orderings.get(
                key, {"orderedFirewallPolicyIds": {"beforeSystemDefined": [], "afterSystemDefined": []}}))
        if rest == "acl-rules/ordering":
            if req.method == "PUT":
                self.acl_order = body
            return httpx.Response(200, json=self.acl_order)
        if re.match(r"^devices/([^/]+)/statistics/latest$", rest):
            return httpx.Response(200, json=self.stats)
        if re.match(r"^devices/([^/]+)/interfaces/ports/(\d+)/actions$", rest):
            return httpx.Response(200, json={})
        if re.match(r"^(devices|clients)/([^/]+)/actions$", rest):
            return httpx.Response(200, json={"action": body.get("action")})
        if re.match(r"^networks/([^/]+)/references$", rest):
            return httpx.Response(200, json={"referenceResources": []})
        if rest == "devices" and req.method == "POST":
            return httpx.Response(200, json={"macAddress": body.get("macAddress")})

        coll, _, item = rest.rpartition("/")
        if rest in self.data:
            coll, item = rest, ""
        if coll not in self.data:
            return httpx.Response(404, json={"message": f"unknown {rest}"})
        table = self.data[coll]
        if not item:
            if req.method == "GET":
                return httpx.Response(200, json=self.page([copy.deepcopy(v) for v in table.values()], req))
            if req.method == "POST":
                new_id = str(uuid.uuid4())
                table[new_id] = {**copy.deepcopy(body), "id": new_id, "metadata": USER}
                return httpx.Response(201, json=table[new_id])
            return httpx.Response(405)
        if item not in table:
            return httpx.Response(404, json={"message": "not found"})
        if req.method == "GET":
            return httpx.Response(200, json=copy.deepcopy(table[item]))
        if req.method == "PUT":
            table[item] = {**copy.deepcopy(body), "id": item, "metadata": table[item].get("metadata", USER)}
            return httpx.Response(200, json=table[item])
        if req.method == "PATCH":
            table[item].update(body)
            return httpx.Response(200, json=table[item])
        if req.method == "DELETE":
            del table[item]
            return httpx.Response(200, json={})
        return httpx.Response(405)
