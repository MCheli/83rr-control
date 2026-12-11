"""Safety guards for every change, run at preview and again at apply.

What they protect (the addresses are the constants below):
- the LAN network (192.168.1.0/24, the gateway's LAN address): never deleted,
  disabled, re-subnetted, moved to another zone or isolated; no other network
  may overlap it. WAN is never changed (the official API has no WAN writes, and
  the connector offers none).
- reachability: no firewall policy or switch ACL rule may block LAN -> gateway
  on 443/22, or traffic between the LAN and the R630 / Mac mini, whether by a
  new or edited block rule, by deleting / disabling / narrowing an allow rule
  that carries that traffic, or by reordering a block rule above such an allow
  rule (shadowing). System-defined and derived policies, ACL rules and zones
  are never deleted or disabled, nor are the zones that hold the LAN or that
  system policies use.
- devices: never restart the gateway, the core switch (USW Pro 24) or any
  switch a protected host is wired to; never power-cycle a port a protected host
  (R630, Mac mini, NAS, HA Yellow) may be plugged into.
- Wi-Fi: deleting or disabling a broadcast needs allow_wifi_disconnect=true,
  and the preview names the clients it would disconnect.

Matching is conservative: whenever a rule *could* match protected traffic
(unknown filter types, traffic matching lists that can't be read, MAC filters,
schedules), it counts as matching. When the LAN network or its zone can't be
identified, every change that depends on them is refused.
"""

from __future__ import annotations

import contextlib
import ipaddress
from dataclasses import dataclass, field
from typing import Any

ANY = None  # "any port" / "any protocol"
SYSTEM_ORIGINS = {"SYSTEM_DEFINED", "DERIVED"}

# The house network as it is (checked 2026-12-10). Built in: the environment can only
# add to these (UNIFI_EXTRA_PROTECTED_*), never take one away.
LAN_CIDR = ipaddress.IPv4Network("192.168.1.0/24")
GATEWAY_IP = ipaddress.IPv4Address("192.168.1.108")  # UniFi Dream Machine SE
# Firewall/ACL guard: these must keep talking to the LAN, and the LAN to them.
FIREWALL_PROTECTED_HOSTS = {
    ipaddress.IPv4Address("192.168.1.179"): "R630 (83rr-poweredge)",
    ipaddress.IPv4Address("192.168.1.161"): "Mac mini",
    ipaddress.IPv4Address("192.168.1.162"): "Mac mini",
}
# LAN -> gateway ports that must stay open (UniFi console and SSH).
GATEWAY_PROTECTED_PORTS = (443, 22)
# Port power-cycle guard: never cut the port these are plugged into.
POWER_PROTECTED_HOSTS = {
    **FIREWALL_PROTECTED_HOSTS,
    ipaddress.IPv4Address("192.168.1.201"): "NAS",
    ipaddress.IPv4Address("192.168.1.121"): "Home Assistant Yellow",
}


# ── context: what the guards know about the network ──────────────────────


@dataclass
class Flow:
    """Traffic that must keep flowing (IPv4)."""

    label: str
    src: ipaddress.IPv4Network
    dst: ipaddress.IPv4Network
    port: int | None  # destination port; None = any
    tcp_only: bool
    src_zones: frozenset[str] | None  # None = every zone (couldn't tell)
    dst_zones: frozenset[str] | None


@dataclass
class Context:
    networks: list[dict] = field(default_factory=list)  # network details
    zones: list[dict] = field(default_factory=list)
    devices: list[dict] = field(default_factory=list)
    clients: list[dict] = field(default_factory=list)
    traffic_lists: dict[str, dict] = field(default_factory=dict)
    firewall_policies: list[dict] = field(default_factory=list)
    acl_rules: list[dict] = field(default_factory=list)
    firewall_hosts: dict = field(default_factory=lambda: dict(FIREWALL_PROTECTED_HOSTS))
    power_hosts: dict = field(default_factory=lambda: dict(POWER_PROTECTED_HOSTS))
    extra_protected_devices: frozenset[str] = frozenset()
    port_map: dict[str, frozenset[int]] = field(default_factory=dict)

    # LAN network / zones

    @property
    def lan_networks(self) -> list[dict]:
        return [n for n in self.networks if network_overlaps_lan(n)]

    @property
    def lan_network_ids(self) -> set[str]:
        return {n["id"] for n in self.lan_networks if n.get("id")}

    @property
    def lan_zone_ids(self) -> set[str]:
        ids = {z["id"] for z in self.zones if set(z.get("networkIds") or []) & self.lan_network_ids}
        ids |= {n["zoneId"] for n in self.lan_networks if n.get("zoneId")}
        return ids

    @property
    def gateway_zone_ids(self) -> set[str]:
        return {z["id"] for z in self.zones if str(z.get("name", "")).strip().lower() == "gateway"}

    def flows(self) -> list[Flow]:
        lan_z = frozenset(self.lan_zone_ids) or None
        gw_z = (
            frozenset(self.gateway_zone_ids | self.lan_zone_ids)
            if (self.gateway_zone_ids and lan_z)
            else None
        )
        gw = ipaddress.IPv4Network(f"{GATEWAY_IP}/32")
        out = [
            Flow(f"LAN -> gateway {GATEWAY_IP} tcp/{p}", LAN_CIDR, gw, p, True, lan_z, gw_z)
            for p in GATEWAY_PROTECTED_PORTS
        ]
        for ip, name in self.firewall_hosts.items():
            host = ipaddress.IPv4Network(f"{ip}/32")
            out.append(Flow(f"LAN -> {name} ({ip})", LAN_CIDR, host, ANY, False, lan_z, lan_z))
            out.append(Flow(f"{name} ({ip}) -> LAN", host, LAN_CIDR, ANY, False, lan_z, lan_z))
        return out

    # devices / clients

    def client_by_ip(self, ip) -> dict | None:
        for c in self.clients:
            if c.get("ipAddress") == str(ip):
                return c
        return None

    def protected_macs(self) -> set[str] | None:
        """MACs of the gateway and the firewall-protected hosts; None if any can't be found."""
        macs = set()
        gw = self.gateway_devices()
        if not gw:
            return None
        macs |= {str(d.get("macAddress", "")).lower() for d in gw if d.get("macAddress")}
        for ip in self.firewall_hosts:
            c = self.client_by_ip(ip)
            if not c or not c.get("macAddress"):
                return None
            macs.add(str(c["macAddress"]).lower())
        return macs

    def gateway_devices(self) -> list[dict]:
        # The real UDM SE (Network 11.1.61) reports model "UniFi Dream Machine PRO SE",
        # features ["switching"] only, and its WAN address as ipAddress, so the model
        # and name count as much as the feature or the LAN address.
        def is_gateway(d: dict) -> bool:
            model = str(d.get("model", "")).upper()
            name = str(d.get("name", "")).upper()
            return (
                "gateway" in [str(f).lower() for f in (d.get("features") or [])]
                or d.get("ipAddress") == str(GATEWAY_IP)
                or model.startswith(("UDM", "UXG", "UCG"))
                or "DREAM MACHINE" in model
                or "GATEWAY" in model
                or name.startswith("UDM")
            )

        return [d for d in self.devices if is_gateway(d)]

    def protected_devices(self) -> dict[str, str]:
        """id -> why, for every device that must never be restarted."""
        out: dict[str, str] = {}
        for d in self.gateway_devices():
            out[d["id"]] = f"the gateway ({d.get('name') or d.get('model')})"
        for d in self.devices:
            label = f"{d.get('name', '')} {d.get('model', '')}".lower().replace("-", " ")
            if "pro 24" in label or "pro24" in label.replace(" ", ""):
                out.setdefault(d["id"], f"the core switch ({d.get('name') or d.get('model')})")
            if str(d.get("id", "")).lower() in self.extra_protected_devices or (
                str(d.get("macAddress", "")).lower() in self.extra_protected_devices
            ):
                out.setdefault(
                    d["id"], f"listed in UNIFI_EXTRA_PROTECTED_DEVICES ({d.get('name')})"
                )
        for ip, name in self.power_hosts.items():
            c = self.client_by_ip(ip)
            if c and c.get("type") == "WIRED" and c.get("uplinkDeviceId"):
                dev = next((d for d in self.devices if d.get("id") == c["uplinkDeviceId"]), None)
                out.setdefault(
                    c["uplinkDeviceId"],
                    f"the switch {name} is wired to ({(dev or {}).get('name', '?')})",
                )
        return out


def network_subnets(n: dict) -> list[ipaddress.IPv4Network]:
    v4 = n.get("ipv4Configuration") or {}
    out = []
    host, prefix = v4.get("hostIpAddress"), v4.get("prefixLength")
    if host and prefix is not None:
        with contextlib.suppress(ValueError):
            out.append(ipaddress.IPv4Network(f"{host}/{prefix}", strict=False))
    for extra in v4.get("additionalHostIpSubnets") or []:
        with contextlib.suppress(ValueError):
            out.append(ipaddress.IPv4Network(extra, strict=False))
    return out


def network_overlaps_lan(n: dict) -> bool:
    return any(s.overlaps(LAN_CIDR) or GATEWAY_IP in s for s in network_subnets(n))


# ── matching helpers ─────────────────────────────────────────────────────


def _ip_items_to_nets(items: list[dict] | None) -> list[ipaddress.IPv4Network] | None:
    """Firewall/TML IP items -> IPv4 networks (IPv6 items dropped). None if an item can't be read."""
    nets: list[ipaddress.IPv4Network] = []
    for it in items or []:
        try:
            t = str(it.get("type", "")).upper()
            if t == "IP_ADDRESS":
                addr = ipaddress.ip_address(it["value"])
                if addr.version == 4:
                    nets.append(ipaddress.IPv4Network(f"{addr}/32"))
            elif t == "SUBNET":
                net = ipaddress.ip_network(it["value"], strict=False)
                if net.version == 4:
                    nets.append(net)
            elif t == "IP_ADDRESS_RANGE":
                start, stop = ipaddress.ip_address(it["start"]), ipaddress.ip_address(it["stop"])
                if start.version == 4 and stop.version == 4:
                    nets.extend(ipaddress.summarize_address_range(start, stop))
            else:
                return None
        except (KeyError, ValueError, TypeError):
            return None
    return nets


def _strings_to_nets(values: list[str] | None) -> list[ipaddress.IPv4Network] | None:
    nets = []
    for v in values or []:
        try:
            net = ipaddress.ip_network(str(v).strip(), strict=False)
        except ValueError:
            return None
        if net.version == 4:
            nets.append(net)
    return nets


def _set_could_match(
    nets: list[ipaddress.IPv4Network] | None, target: ipaddress.IPv4Network, opposite: bool
) -> bool:
    """Could an address of `target` match the set (or its complement when `opposite`)?"""
    if nets is None:
        return True
    if not opposite:
        return any(n.overlaps(target) for n in nets)
    covered = list(ipaddress.collapse_addresses(nets))
    return not any(target.subnet_of(c) for c in covered if c.prefixlen <= target.prefixlen)


def _port_items(items: list[dict] | None) -> list[tuple[int, int]] | None:
    out = []
    for it in items or []:
        t = str(it.get("type", "")).upper()
        try:
            if t == "PORT_NUMBER":
                out.append((int(it["value"]), int(it["value"])))
            elif t == "PORT_NUMBER_RANGE":
                out.append((int(it["start"]), int(it["stop"])))
            else:
                return None
        except (KeyError, ValueError, TypeError):
            return None
    return out


def _ports_could_match(
    ranges: list[tuple[int, int]] | None, port: int | None, opposite: bool
) -> bool:
    if ranges is None or port is None:
        return True
    inside = any(a <= port <= b for a, b in ranges)
    return inside != opposite


# ── firewall policies ────────────────────────────────────────────────────


def _tml(ctx: Context, list_id: str | None) -> dict | None:
    return ctx.traffic_lists.get(list_id or "")


def _fw_ip_filter(ctx: Context, flt: dict | None, target: ipaddress.IPv4Network) -> bool:
    if not flt:
        return True
    opposite = bool(flt.get("matchOpposite"))
    t = str(flt.get("type", "")).upper()
    if t == "IP_ADDRESSES":
        return _set_could_match(_ip_items_to_nets(flt.get("items")), target, opposite)
    if t == "TRAFFIC_MATCHING_LIST":
        tml = _tml(ctx, flt.get("trafficMatchingListId"))
        if not tml:
            return True
        if str(tml.get("type", "")).upper() == "IPV6_ADDRESSES":
            return opposite  # an IPv6-only list never matches IPv4 traffic
        return _set_could_match(_ip_items_to_nets(tml.get("items")), target, opposite)
    return True


def _fw_port_filter(ctx: Context, flt: dict | None, port: int | None) -> bool:
    if not flt:
        return True
    opposite = bool(flt.get("matchOpposite"))
    t = str(flt.get("type", "")).upper()
    if t == "PORTS":
        return _ports_could_match(_port_items(flt.get("items")), port, opposite)
    if t == "TRAFFIC_MATCHING_LIST":
        tml = _tml(ctx, flt.get("trafficMatchingListId"))
        if not tml:
            return True
        return _ports_could_match(_port_items(tml.get("items")), port, opposite)
    return True


def _fw_network_filter(ctx: Context, flt: dict | None, target: ipaddress.IPv4Network) -> bool:
    if not flt:
        return True
    ids = set(flt.get("networkIds") or [])
    hit_ids = {n["id"] for n in ctx.networks if any(s.overlaps(target) for s in network_subnets(n))}
    if not hit_ids:
        return True  # can't place the address in a network: assume it could match
    inside = bool(ids & hit_ids)
    return inside != bool(flt.get("matchOpposite"))


def _fw_protocol(policy: dict, tcp_only: bool) -> bool:
    scope = policy.get("ipProtocolScope") or {}
    if str(scope.get("ipVersion", "")).upper() == "IPV6":
        return False
    pf = scope.get("protocolFilter")
    if not pf or not tcp_only:
        return True
    t = str(pf.get("type", "")).upper()
    opposite = bool(pf.get("matchOpposite"))
    if t == "NAMED_PROTOCOL":
        name = str((pf.get("protocol") or {}).get("name", "")).lower()
        return (name in {"tcp", "tcp_udp", "ip"}) != opposite
    if t == "PROTOCOL_NUMBER":
        return (pf.get("protocolNumber") in (6, 0)) != opposite
    return True  # PRESET (TCP_UDP) or unknown


def policy_could_match(ctx: Context, policy: dict, flow: Flow) -> bool:
    src, dst = policy.get("source") or {}, policy.get("destination") or {}
    if flow.src_zones is not None and src.get("zoneId") not in flow.src_zones:
        return False
    if flow.dst_zones is not None and dst.get("zoneId") not in flow.dst_zones:
        return False
    if not _fw_protocol(policy, flow.tcp_only):
        return False
    sf = src.get("trafficFilter")
    if sf:
        t = str(sf.get("type", "")).upper()
        if t == "IP_ADDRESS" and not _fw_ip_filter(ctx, sf.get("ipAddressFilter"), flow.src):
            return False
        if t == "NETWORK" and not _fw_network_filter(ctx, sf.get("networkFilter"), flow.src):
            return False
        # source ports are ephemeral; MAC, region, VPN and other filters: could match
    df = dst.get("trafficFilter")
    if df:
        t = str(df.get("type", "")).upper()
        if t == "IP_ADDRESS":
            if not _fw_ip_filter(ctx, df.get("ipAddressFilter"), flow.dst):
                return False
            if not _fw_port_filter(ctx, df.get("portFilter"), flow.port):
                return False
        elif t == "NETWORK":
            if not _fw_network_filter(ctx, df.get("networkFilter"), flow.dst):
                return False
            if not _fw_port_filter(ctx, df.get("portFilter"), flow.port):
                return False
        elif t == "PORT" and not _fw_port_filter(ctx, df.get("portFilter"), flow.port):
            return False
        # domain / application / region / VPN filters: could match
    return True


def _action(rule: dict) -> str:
    a = rule.get("action")
    return str(a.get("type") if isinstance(a, dict) else a or "").upper()


def _blocks(rule: dict) -> bool:
    return bool(rule.get("enabled")) and _action(rule) in {"BLOCK", "REJECT"}


def _allows(rule: dict) -> bool:
    return bool(rule.get("enabled")) and _action(rule) == "ALLOW"


def policy_flows(ctx: Context, policy: dict | None) -> list[str]:
    if not policy:
        return []
    return [f.label for f in ctx.flows() if policy_could_match(ctx, policy, f)]


def _origin(obj: dict | None) -> str:
    return str(((obj or {}).get("metadata") or {}).get("origin", "")).upper()


def _need_lan(ctx: Context, what: str) -> list[str]:
    if not ctx.lan_network_ids:
        return [
            f"can't find the network that holds {LAN_CIDR}, so {what} can't be checked; refused"
        ]
    if not ctx.lan_zone_ids:
        return [
            f"can't find the firewall zone of the {LAN_CIDR} network, so {what} can't be checked; refused"
        ]
    return []


def check_firewall_policy(
    ctx: Context, op: str, current: dict | None, proposed: dict | None
) -> list[str]:
    refusals = _need_lan(ctx, "firewall changes")
    if refusals:
        return refusals
    name = (current or proposed or {}).get("name", "?")
    if op in {"delete", "update"} and _origin(current) in SYSTEM_ORIGINS:
        return [
            f"firewall policy {name!r} is {_origin(current).lower().replace('_', '-')}; it is never deleted or edited"
        ]
    if op == "patch":
        return []  # only logging / flow reporting can be patched
    if proposed is not None and _blocks(proposed):
        hit = policy_flows(ctx, proposed)
        if hit:
            refusals.append(
                f"firewall policy {name!r} would block protected traffic: {'; '.join(hit)}"
            )
    if current is not None and _allows(current):
        before = set(policy_flows(ctx, current))
        after = (
            set(policy_flows(ctx, proposed))
            if (proposed is not None and _allows(proposed))
            else set()
        )
        lost = sorted(before - after)
        if lost:
            verb = "deleting" if op == "delete" else "this change to"
            refusals.append(
                f"{verb} allow policy {name!r} would stop allowing protected traffic: {'; '.join(lost)}"
            )
    return refusals


def _shadowing(
    ctx: Context, old_order: list[str], new_order: list[str], rules: dict[str, dict], could
) -> list[str]:
    """Refuse a reorder that moves a protected-traffic block rule above an allow rule it overlaps."""
    if sorted(old_order) != sorted(new_order):
        return [
            "the new order must list exactly the same rules as the current order (none added or dropped)"
        ]
    old_pos = {rid: i for i, rid in enumerate(old_order)}
    new_pos = {rid: i for i, rid in enumerate(new_order)}
    out = []
    for b_id in new_order:
        b = rules.get(b_id)
        if b is None or not _blocks(b):
            continue
        b_flows = set(could(b))
        if not b_flows:
            continue
        for a_id in new_order:
            a = rules.get(a_id)
            if a is None or not _allows(a):
                continue
            shared = b_flows & set(could(a))
            if shared and old_pos[a_id] < old_pos[b_id] and new_pos[b_id] < new_pos[a_id]:
                out.append(
                    f"moving {b.get('name')!r} above {a.get('name')!r} would block protected traffic: "
                    f"{'; '.join(sorted(shared))}"
                )
    unknown = [rid for rid in new_order if rid not in rules]
    if unknown:
        out.append(f"unknown rule id(s) in the new order: {', '.join(unknown)}")
    return out


def check_firewall_reorder(ctx: Context, current: dict, body: dict) -> list[str]:
    refusals = _need_lan(ctx, "firewall reordering")
    if refusals:
        return refusals
    cur = (current or {}).get("orderedFirewallPolicyIds") or {}
    new = (body or {}).get("orderedFirewallPolicyIds") or {}
    old_order = (
        list(cur.get("beforeSystemDefined") or [])
        + ["<system>"]
        + list(cur.get("afterSystemDefined") or [])
    )
    new_order = (
        list(new.get("beforeSystemDefined") or [])
        + ["<system>"]
        + list(new.get("afterSystemDefined") or [])
    )
    rules = {p["id"]: p for p in ctx.firewall_policies if p.get("id")}
    # The system-defined block sits between the two lists; count it as an allow rule for every
    # protected flow, so a block rule can't be moved from after it to before it.
    system = {"name": "the system-defined policies", "enabled": True, "action": {"type": "ALLOW"}}
    all_flows = [f.label for f in ctx.flows()]
    return _shadowing(
        ctx,
        old_order,
        new_order,
        {**rules, "<system>": system},
        lambda r: all_flows if r is system else policy_flows(ctx, r),
    )


# ── switch ACL rules ─────────────────────────────────────────────────────


def _acl_endpoint(
    ctx: Context, ep: dict | None, target: ipaddress.IPv4Network, port: int | None, is_dst: bool
) -> bool:
    if not ep:
        return True
    t = str(ep.get("type", "")).upper()
    ports = ep.get("portFilter")
    port_ok = True
    if is_dst and ports:
        port_ok = port is None or port in {int(p) for p in ports}
    if t == "NETWORKS":
        ids = set(ep.get("networkIds") or [])
        hit_ids = {
            n["id"] for n in ctx.networks if any(s.overlaps(target) for s in network_subnets(n))
        }
        return (not hit_ids or bool(ids & hit_ids)) and port_ok
    if t == "IP_ADDRESSES_OR_SUBNETS":
        return (
            _set_could_match(_strings_to_nets(ep.get("ipAddressesOrSubnets")), target, False)
            and port_ok
        )
    if t == "PORTS":
        return port_ok
    return True


def acl_flows(ctx: Context, rule: dict | None) -> list[str]:
    if not rule:
        return []
    t = str(rule.get("type", "")).upper()
    flows = ctx.flows()
    if t == "MAC":
        if rule.get("networkIdFilter") not in ctx.lan_network_ids:
            return []
        macs = ctx.protected_macs()

        def touches(ep):
            if not ep or macs is None:
                return True
            listed = [str(m).lower() for m in ep.get("macAddresses") or []]
            plen = ep.get("prefixLength")
            if plen:
                hexlen = int(plen) // 4
                strip = lambda m: m.replace(":", "").replace("-", "")[:hexlen]  # noqa: E731
                return any(strip(m) == strip(p) for m in listed for p in macs)
            return bool(set(listed) & macs)

        if touches(rule.get("sourceFilter")) or touches(rule.get("destinationFilter")):
            return [f.label for f in flows]
        return []
    protocols = {str(p).upper() for p in rule.get("protocolFilter") or []}
    out = []
    for f in flows:
        if f.tcp_only and protocols and "TCP" not in protocols:
            continue
        if not _acl_endpoint(ctx, rule.get("sourceFilter"), f.src, None, False):
            continue
        if not _acl_endpoint(ctx, rule.get("destinationFilter"), f.dst, f.port, True):
            continue
        out.append(f.label)
    return out


def check_acl_rule(ctx: Context, op: str, current: dict | None, proposed: dict | None) -> list[str]:
    refusals = []
    if not ctx.lan_network_ids:
        return [
            f"can't find the network that holds {LAN_CIDR}, so ACL changes can't be checked; refused"
        ]
    name = (current or proposed or {}).get("name", "?")
    if op in {"delete", "update"} and _origin(current) in SYSTEM_ORIGINS:
        return [
            f"ACL rule {name!r} is {_origin(current).lower().replace('_', '-')}; it is never deleted or edited"
        ]
    if proposed is not None and _blocks(proposed):
        hit = acl_flows(ctx, proposed)
        if hit:
            refusals.append(f"ACL rule {name!r} would block protected traffic: {'; '.join(hit)}")
    if current is not None and _allows(current):
        before = set(acl_flows(ctx, current))
        after = (
            set(acl_flows(ctx, proposed)) if (proposed is not None and _allows(proposed)) else set()
        )
        lost = sorted(before - after)
        if lost:
            refusals.append(
                f"removing or narrowing allow rule {name!r} would stop protected traffic: {'; '.join(lost)}"
            )
    return refusals


def check_acl_reorder(ctx: Context, current: dict, body: dict) -> list[str]:
    old_order = list((current or {}).get("orderedAclRuleIds") or [])
    new_order = list((body or {}).get("orderedAclRuleIds") or [])
    rules = {r["id"]: r for r in ctx.acl_rules if r.get("id")}
    return _shadowing(ctx, old_order, new_order, rules, lambda r: acl_flows(ctx, r))


# ── networks and zones ───────────────────────────────────────────────────


def check_network(ctx: Context, op: str, current: dict | None, proposed: dict | None) -> list[str]:
    out = []
    if not ctx.lan_network_ids:
        return [f"can't find the network that holds {LAN_CIDR}; network changes refused"]
    is_lan = bool(current and current.get("id") in ctx.lan_network_ids)
    name = (current or proposed or {}).get("name", "?")
    if is_lan:
        if op == "delete":
            return [f"{name!r} is the LAN ({LAN_CIDR}); it is never deleted"]
        p = proposed or {}
        c4, p4 = current.get("ipv4Configuration") or {}, p.get("ipv4Configuration") or {}
        if p.get("enabled") is False:
            out.append(f"{name!r} is the LAN; it is never disabled")
        for key in ("management", "vlanId"):
            if key in p and p.get(key) != current.get(key):
                out.append(f"{name!r} is the LAN; its {key} stays {current.get(key)!r}")
        if p.get("zoneId") and current.get("zoneId") and p["zoneId"] != current["zoneId"]:
            out.append(f"{name!r} is the LAN; it stays in its firewall zone")
        for key in ("hostIpAddress", "prefixLength"):
            if p4.get(key) != c4.get(key):
                out.append(
                    f"{name!r} is the LAN; ipv4Configuration.{key} stays {c4.get(key)!r} (no re-subnetting)"
                )
        if p4.get("autoScaleEnabled") and not c4.get("autoScaleEnabled"):
            out.append(f"{name!r} is the LAN; auto-scaling its subnet would re-subnet it")
        if p4.get("natOutboundIpAddressConfiguration") != c4.get(
            "natOutboundIpAddressConfiguration"
        ) and (
            "natOutboundIpAddressConfiguration" in p4 or "natOutboundIpAddressConfiguration" in c4
        ):
            out.append(f"{name!r} is the LAN; its outbound NAT (WAN side) isn't changed here")
        if (
            p.get("internetAccessEnabled") is False
            and current.get("internetAccessEnabled") is not False
        ):
            out.append(
                f"{name!r} is the LAN; cutting its internet access would take the homelab offline"
            )
        if p.get("isolationEnabled") and not current.get("isolationEnabled"):
            out.append(f"{name!r} is the LAN; it is never isolated")
        return out
    if proposed is not None and network_overlaps_lan(proposed):
        out.append(f"network {name!r} would overlap the LAN {LAN_CIDR} / the gateway {GATEWAY_IP}")
    return out


def check_zone(ctx: Context, op: str, current: dict | None, proposed: dict | None) -> list[str]:
    out = _need_lan(ctx, "zone changes")
    if out:
        return out
    lan_ids = ctx.lan_network_ids
    name = (current or proposed or {}).get("name", "?")
    if op == "delete":
        if _origin(current) in SYSTEM_ORIGINS:
            out.append(f"zone {name!r} is system-defined; never deleted")
        if current and current.get("id") in ctx.lan_zone_ids | ctx.gateway_zone_ids:
            out.append(f"zone {name!r} holds the LAN or the gateway; never deleted")
        used = [
            p.get("name")
            for p in ctx.firewall_policies
            if _origin(p) in SYSTEM_ORIGINS
            and current
            and current.get("id")
            in {(p.get("source") or {}).get("zoneId"), (p.get("destination") or {}).get("zoneId")}
        ]
        if used:
            out.append(
                f"zone {name!r} holds system policies ({', '.join(map(str, used[:5]))}); never deleted"
            )
        return out
    had = set((current or {}).get("networkIds") or []) & lan_ids
    has = set((proposed or {}).get("networkIds") or []) & lan_ids
    if had and had - has:
        out.append(f"zone {name!r} holds the LAN; the LAN network stays in it")
    if has and not had:
        out.append(f"the LAN network stays in its own zone; it can't be moved into {name!r}")
    return out


# ── Wi-Fi ────────────────────────────────────────────────────────────────


def wifi_affected_clients(ctx: Context, broadcast: dict) -> list[dict]:
    """Wireless clients likely on this SSID: on an AP that broadcasts it and inside its network."""
    flt = broadcast.get("broadcastingDeviceFilter") or {}
    ap_ids = set(flt.get("deviceIds") or [])
    if not ap_ids:
        ap_ids = {
            d["id"]
            for d in ctx.devices
            if "accesspoint" in [str(f).lower() for f in d.get("features") or []]
            or "radios" in [str(i).lower() for i in (d.get("interfaces") or [])]
        }
    net_ref = broadcast.get("network") or {}
    nets: list[ipaddress.IPv4Network] = []
    if str(net_ref.get("type", "")).upper() == "SPECIFIC":
        net = next((n for n in ctx.networks if n.get("id") == net_ref.get("networkId")), None)
        nets = network_subnets(net) if net else []
    elif str(net_ref.get("type", "")).upper() == "NATIVE":
        net = next((n for n in ctx.networks if n.get("default")), None)
        nets = network_subnets(net) if net else []
    out = []
    for c in ctx.clients:
        if c.get("type") != "WIRELESS":
            continue
        if ap_ids and c.get("uplinkDeviceId") not in ap_ids:
            continue
        if nets and c.get("ipAddress"):
            try:
                if not any(ipaddress.ip_address(c["ipAddress"]) in n for n in nets):
                    continue
            except ValueError:
                pass
        out.append({"name": c.get("name"), "ip": c.get("ipAddress"), "mac": c.get("macAddress")})
    return out


def check_wifi(
    ctx: Context, op: str, current: dict | None, proposed: dict | None, allow_disconnect: bool
) -> list[str]:
    disrupts = op == "delete" or (
        current is not None
        and current.get("enabled")
        and proposed is not None
        and proposed.get("enabled") is False
    )
    if disrupts and not allow_disconnect:
        what = "Deleting" if op == "delete" else "Disabling"
        return [
            f"{what} Wi-Fi {(current or {}).get('name')!r} disconnects its clients; preview again with "
            "allow_wifi_disconnect=true once Mark has seen who would drop off"
        ]
    return []


# ── device, port and client actions ──────────────────────────────────────


def check_device_action(ctx: Context, action: str, device: dict | None) -> list[str]:
    if device is None:
        return ["device not found"]
    if str(action).upper() == "RESTART":
        why = ctx.protected_devices().get(device.get("id"))
        if why:
            return [f"{device.get('name')!r} is {why}; it is never restarted from here"]
    return []


def check_port_action(ctx: Context, device: dict | None, port_idx: int) -> list[str]:
    if device is None:
        return ["device not found"]
    dev_id = device.get("id")
    keys = {str(dev_id).lower(), str(device.get("macAddress", "")).lower()}
    mapped = next((ctx.port_map[k] for k in keys if k in ctx.port_map), None)
    if (
        mapped is not None
    ):  # Mark named this switch's protected ports; the list is taken as complete
        if port_idx in mapped:
            return [
                f"port {port_idx} on {device.get('name')!r} is a protected host's port (UNIFI_PORT_MAP)"
            ]
        return []
    if dev_id in {d.get("id") for d in ctx.gateway_devices()}:
        return [f"{device.get('name')!r} is the gateway; its ports are never power-cycled"]
    out = []
    # One host may have several addresses (the Mac mini: .161 wired, .162 Wi-Fi). It is
    # placed when any of them is a known client; only a host none of whose addresses can
    # be found fails closed.
    hosts: dict[str, list] = {}
    for ip, name in ctx.power_hosts.items():
        hosts.setdefault(name, []).append(ip)
    for name, ips in hosts.items():
        found = [(ip, c) for ip in ips if (c := ctx.client_by_ip(ip)) is not None]
        if not found:
            shown = ", ".join(map(str, ips))
            out.append(
                f"can't find {name} ({shown}) among the clients, so it can't be ruled out that it is on this port; "
                "refused (UNIFI_PORT_MAP can name this switch's protected ports)"
            )
            continue
        for ip, c in found:
            if c.get("type") != "WIRELESS" and c.get("uplinkDeviceId") == dev_id:
                out.append(
                    f"{name} ({ip}) is wired to {device.get('name')!r} and the API doesn't say which port; "
                    "no port on it is power-cycled (UNIFI_PORT_MAP can name the protected ports)"
                )
    return out


def check_client_action(ctx: Context, action: str, client: dict | None) -> list[str]:
    if client is None:
        return ["client not found"]
    ip = client.get("ipAddress")
    if ip and any(str(h) == ip for h in ctx.power_hosts):
        return [
            f"{client.get('name')!r} ({ip}) is a protected host; guest actions aren't used on it"
        ]
    return []


# ── traffic matching lists ───────────────────────────────────────────────


def check_traffic_list(
    ctx: Context, op: str, current: dict | None, proposed: dict | None
) -> list[str]:
    """Re-check every enabled firewall policy that uses this list, with the list as it would be."""
    if current is None:
        return []
    list_id = current.get("id")
    users = [p for p in ctx.firewall_policies if list_id and list_id in _json_ids(p)]
    if not users:
        return []
    if op == "delete":
        return [
            f"traffic list {current.get('name')!r} is used by firewall policies: "
            f"{', '.join(str(p.get('name')) for p in users[:5])}; remove it from them first"
        ]
    refusals = _need_lan(ctx, "traffic list changes")
    if refusals:
        return refusals
    after = Context(
        **{
            **ctx.__dict__,
            "traffic_lists": {**ctx.traffic_lists, list_id: {**current, **(proposed or {})}},
        }
    )
    for p in users:
        refusals += [
            r.replace("firewall policy", "with the new list, firewall policy", 1)
            for r in check_firewall_policy(after, "update", None, p)
        ]
        if _allows(p):
            lost = sorted(set(policy_flows(ctx, p)) - set(policy_flows(after, p)))
            if lost:
                refusals.append(
                    f"with the new list, allow policy {p.get('name')!r} would stop allowing: {'; '.join(lost)}"
                )
    return refusals


def _json_ids(obj: Any) -> set[str]:
    out: set[str] = set()
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == "trafficMatchingListId" and isinstance(v, str):
                out.add(v)
            else:
                out |= _json_ids(v)
    elif isinstance(obj, list):
        for v in obj:
            out |= _json_ids(v)
    return out
