"""The connector's UniFi (unifi_*) and Cloudflare (cloudflare_*) tools.

The backend holds neither the UniFi API key nor the Cloudflare token: every tool
signs a request with the caller's email and sends it to the action service
(actions/app/net), which reads, redacts, runs the guards, keeps the one-time
confirm tokens and writes the audit log. Changes are two calls: *_preview
returns a before/after diff and a confirm token; *_apply takes the token, only
after Mark has seen that diff and said yes.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

READ = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True,
                       open_world_hint=False)
PREVIEW = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=False,
                          open_world_hint=False)
APPLY = ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=False,
                        open_world_hint=False)

Call = Callable[[str, str, dict | None, dict | None], Awaitable[tuple[int, Any]]]

UNIFI_RESOURCES = (
    "network: create, update, delete; wifi: create, update, delete; firewall_zone: create, "
    "update, delete; firewall_policy: create, update, patch (logging only), delete, reorder; "
    "acl_rule: create, update, delete, reorder; dns_policy: create, update, delete; "
    "traffic_list: create, update, delete; device: restart, adopt; port: power_cycle (id "
    "'<deviceId>:<portIdx>'); client: authorize_guest, unauthorize_guest"
)
UNIFI_GUARDS = (
    "Safety guards in the action service refuse: deleting, disabling, re-subnetting, isolating "
    "or re-zoning the 192.168.1.0/24 LAN or overlapping it; any WAN change (and the API has no "
    "port forwarding or static routes); a firewall policy or ACL rule (new, edited, deleted, "
    "disabled or reordered) that could block or shadow LAN -> gateway 443/22 or LAN <-> the "
    "R630 (.179) and Mac mini (.161/.162); deleting or editing system-defined policies and "
    "their zones; restarting the UDM SE, the USW Pro 24 or a switch a protected host is wired "
    "to; power-cycling a port that the R630, Mac mini, NAS (.201) or HA Yellow (.121) may be "
    "on. Deleting or disabling a Wi-Fi broadcast needs allow_wifi_disconnect=true and the "
    "preview lists who would drop off. At most 10 applied changes an hour; every preview and "
    "apply is in the audit log (control_audit) and every applied change is pushed to Mark's "
    "phone."
)
CF_GUARDS = (
    "Guards in the action service: records for control, knowledge, imessage, dispatch, mcp "
    "and tasks .markcheli.com, the zone apex, MX, SPF, DKIM, DMARC and NS records are refused "
    "unless allow_protected=true, and the preview's would_break says what stops working; a "
    "switch between proxied and DNS-only is spelled out in proxy_change (and as the first "
    "diff line). At most 10 applied changes an hour; every preview and apply is in the audit "
    "log (control_audit) and pushed to Mark's phone."
)
CONFIRM = (
    "IMPORTANT: show Mark the summary and diff (and proxy_change / would_break / "
    "would_disconnect when present) and get his explicit yes in this conversation before "
    "calling the apply tool. Never apply on your own."
)


def register(server: MCPServer, call: Call, via: Callable[[], str]) -> list[str]:
    async def read(provider: str, view: str, **params) -> dict:
        clean = {k: str(v).lower() if isinstance(v, bool) else str(v)
                 for k, v in params.items() if v is not None and v != ""}
        status, out = await call("GET", f"/v1/net/{provider}/read/{view}", None, clean)
        if status != 200:
            detail = out.get("detail") if isinstance(out, dict) else out
            raise ToolError(f"{provider} {view}: HTTP {status}: {detail}")
        return out

    async def write(provider: str, kind: str, body: dict) -> dict:
        reason = str(body.pop("reason", "") or "")
        body["reason"] = f"[{via()}] {reason}".strip()[:500]
        status, out = await call("POST", f"/v1/net/{provider}/{kind}", body, None)
        if not isinstance(out, dict):
            raise ToolError(f"action service answered HTTP {status}")
        if status in (401, 403):
            raise ToolError(f"action service refused: {out.get('detail')}")
        return {**out, "http_status": status}

    names: list[str] = []

    def tool(fn, annotations=READ, description: str | None = None):
        server.add_tool(fn, annotations=annotations, description=description)
        names.append(fn.__name__)

    # ---- UniFi reads ------------------------------------------------------

    async def unifi_overview() -> dict[str, Any]:
        """Mark's UniFi network at a glance (UDM SE gateway, Network app): controller version,
        site, device counts by state, client counts (wired / wireless), how many networks,
        Wi-Fi broadcasts, firewall zones and policies there are, the WANs, and the gateway's
        latest statistics (uptime, CPU, memory, uplink). Start here. Secrets redacted.
        Read-only."""
        return await read("unifi", "overview")

    async def unifi_devices(offset: int = 0, limit: int = 50) -> dict[str, Any]:
        """Adopted UniFi devices (gateway, switches, access points): id, name, model, IP, MAC,
        state, firmware, features. offset, limit 1-200. Read-only."""
        return await read("unifi", "devices", offset=offset, limit=limit)

    async def unifi_device(device_id: str) -> dict[str, Any]:
        """One device in full (ports with PoE state, radios, uplink, firmware) plus its latest
        statistics (uptime, CPU, memory, load, uplink rates). device_id from unifi_devices.
        Read-only."""
        return await read("unifi", "device", id=device_id)

    async def unifi_pending_devices(offset: int = 0, limit: int = 50) -> dict[str, Any]:
        """Devices waiting to be adopted. Adopting is a change (unifi_change_preview resource
        device, operation adopt, body {macAddress, ignoreDeviceLimit}). Read-only."""
        return await read("unifi", "pending_devices", offset=offset, limit=limit)

    async def unifi_clients(name: str | None = None, mac: str | None = None,
                            ip: str | None = None, network: str | None = None,
                            kind: str | None = None, offset: int = 0, limit: int = 50
                            ) -> dict[str, Any]:
        """Connected clients: id, name, type (WIRED / WIRELESS / VPN / TELEPORT), IP, MAC,
        uplink device, connected since, access. Filters (optional, combined): name
        (substring), mac (substring), ip (address or CIDR), network (network name or id),
        kind ("wired" or "wireless"). offset, limit 1-200. Read-only."""
        return await read("unifi", "clients", name=name, mac=mac, ip=ip, network=network,
                          kind=kind, offset=offset, limit=limit)

    async def unifi_client(client_id: str) -> dict[str, Any]:
        """One client in full: type, IP, MAC, uplink device, access / guest authorization.
        client_id from unifi_clients. Read-only."""
        return await read("unifi", "client", id=client_id)

    async def unifi_networks(include_references: bool = False) -> dict[str, Any]:
        """Networks (VLANs) in full: name, VLAN, subnet and gateway address, DHCP, zone,
        isolation, internet access. include_references=true adds what uses each network.
        Read-only."""
        return await read("unifi", "networks", include_references=include_references)

    async def unifi_wifi() -> dict[str, Any]:
        """Wi-Fi broadcasts (SSIDs) in full: network, security type, bands, broadcasting
        devices, client isolation, schedules. Passphrases and RADIUS secrets are redacted.
        Read-only."""
        return await read("unifi", "wifi")

    async def unifi_firewall_zones() -> dict[str, Any]:
        """Firewall zones and the networks in each. Read-only."""
        return await read("unifi", "firewall_zones")

    async def unifi_firewall_policies(source_zone: str | None = None,
                                      destination_zone: str | None = None, offset: int = 0,
                                      limit: int = 100) -> dict[str, Any]:
        """Firewall policies by index, with zone names. source_zone / destination_zone (name or
        id) narrow to that pair; give both to also get the pair's user-defined ordering
        (beforeSystemDefined / afterSystemDefined, as a reorder takes it). Read-only."""
        return await read("unifi", "firewall_policies", source_zone=source_zone,
                          destination_zone=destination_zone, offset=offset, limit=limit)

    async def unifi_acl_rules() -> dict[str, Any]:
        """Switch ACL rules in priority order, plus the current ordering. Read-only."""
        return await read("unifi", "acl_rules")

    async def unifi_dns_policies() -> dict[str, Any]:
        """DNS policies on the gateway (local A/AAAA/CNAME/MX/SRV/TXT records, forward
        domains). Read-only."""
        return await read("unifi", "dns_policies")

    async def unifi_traffic_lists() -> dict[str, Any]:
        """Traffic matching lists (named IP / port lists firewall policies use). Read-only."""
        return await read("unifi", "traffic_lists")

    async def unifi_wans() -> dict[str, Any]:
        """WAN interfaces. WAN settings are never changed from here. Read-only."""
        return await read("unifi", "wans")

    async def unifi_vpn() -> dict[str, Any]:
        """VPN servers and site-to-site tunnels; keys and pre-shared keys are redacted.
        Read-only."""
        return await read("unifi", "vpn")

    for fn in (unifi_overview, unifi_devices, unifi_device, unifi_pending_devices,
               unifi_clients, unifi_client, unifi_networks, unifi_wifi, unifi_firewall_zones,
               unifi_firewall_policies, unifi_acl_rules, unifi_dns_policies,
               unifi_traffic_lists, unifi_wans, unifi_vpn):
        tool(fn)

    # ---- UniFi changes ----------------------------------------------------

    async def unifi_change_preview(resource: str, operation: str, id: str | None = None,
                                   body: dict | None = None,
                                   allow_wifi_disconnect: bool = False,
                                   reason: str | None = None) -> dict[str, Any]:
        return await write("unifi", "preview", {
            "resource": resource, "operation": operation, "id": id, "body": body,
            "allow_wifi_disconnect": allow_wifi_disconnect, "reason": reason})

    async def unifi_change_apply(confirm_token: str, reason: str | None = None
                                 ) -> dict[str, Any]:
        return await write("unifi", "apply", {"confirm_token": confirm_token,
                                              "reason": reason})

    tool(unifi_change_preview, PREVIEW, (
        "Step 1 of 2 for any UniFi change: preview it; nothing is changed. " + CONFIRM + " "
        "Reads the current object, checks the body against the official UniFi Network API "
        "spec, runs the safety guards and returns {ok, summary, diff (before/after, secrets "
        "redacted), would_disconnect?, confirm_token (10 minutes, single use, bound to this "
        "exact request, the caller and the object as it is now), audit_id}; a refused change "
        "returns ok=false with the reasons and no token. resource / operation: "
        + UNIFI_RESOURCES + ". id: the object's id (update, patch, delete, actions). body: "
        "the JSON the API takes (update is a full replacement: start from what a read tool "
        "returns, without id/metadata); firewall_policy reorder body {sourceFirewallZoneId, "
        "destinationFirewallZoneId, orderedFirewallPolicyIds: {beforeSystemDefined, "
        "afterSystemDefined}}; acl_rule reorder body {orderedAclRuleIds}. "
        "allow_wifi_disconnect: only after Mark has seen who would drop off. reason: why "
        "(audit log). " + UNIFI_GUARDS))
    tool(unifi_change_apply, APPLY, (
        "Step 2 of 2: apply a previewed UniFi change, only after Mark explicitly said yes to "
        "its diff in this conversation. confirm_token from unifi_change_preview (single use, "
        "10 minutes, only for the same caller). Re-reads the object and refuses if it changed "
        "since the preview, runs the guards again, applies through the action service, reads "
        "the result back and returns it with its audit_id; written to the audit log "
        "(control_audit) and pushed to Mark's phone. At most 10 applied changes an hour."))

    # ---- Cloudflare -------------------------------------------------------

    async def cloudflare_zones() -> dict[str, Any]:
        """Mark's Cloudflare zones the token can see: id, name, status, plan, name servers.
        Read-only."""
        return await read("cloudflare", "zones")

    async def cloudflare_dns_records(name: str | None = None, type: str | None = None,
                                     zone: str | None = None) -> dict[str, Any]:
        """DNS records of a zone (default: the only zone, markcheli.com): id, type, name,
        content, proxied, ttl, comment, and protected (what it keeps running, if it is one
        of the guarded records). name: a full name or the part before the zone ("cookbook");
        type: A, AAAA, CNAME, TXT, MX... Read-only."""
        return await read("cloudflare", "dns_records", name=name, type=type, zone=zone)

    async def cloudflare_zone_settings(zone: str | None = None) -> dict[str, Any]:
        """The zone's settings (SSL mode, minimum TLS, HTTPS rewrites...), when the token may
        read them; otherwise available=false and the scope it lacks. Read-only."""
        return await read("cloudflare", "settings", zone=zone)

    async def cloudflare_analytics(days: int = 7, zone: str | None = None) -> dict[str, Any]:
        """HTTP traffic per day for the last 1-30 days (requests, cached, bytes, threats,
        page views, unique visitors), when the token has Analytics Read; otherwise
        available=false and why. Read-only."""
        return await read("cloudflare", "analytics", days=days, zone=zone)

    async def cloudflare_security_overview(window: str = "24h", zone: str | None = None
                                           ) -> dict[str, Any]:
        """What Cloudflare stopped before it reached Mark's servers, for window 24h, 7d or
        30d: security events in total and split by action (block, managed_challenge,
        js_challenge, challenge, skip, log...) and by source (managed rules, custom rules,
        rate limiting, Bot Fight Mode, browser integrity check, security level, IP access
        rules...), top countries, paths, ASNs and hosts, against all requests in the window
        (stopped_share = blocked or challenged / all requests). Long windows are split to
        fit the zone's GraphQL limits; window_note says when Cloudflare's retention cut it
        short. Without the token permission: available=false and needs="Analytics Read".
        Read-only."""
        return await read("cloudflare", "security_overview", window=window, zone=zone)

    async def cloudflare_security_events(window: str = "24h", action: str | None = None,
                                         source: str | None = None, host: str | None = None,
                                         country: str | None = None, path: str | None = None,
                                         limit: int = 25, zone: str | None = None
                                         ) -> dict[str, Any]:
        """Recent Cloudflare security events one by one, newest first: time, action, source,
        rule id and description, host, method, path, query and user agent (truncated),
        country, ASN and its name, client IP, ray id. Filters (optional, combined): action
        (block, managed_challenge, js_challenge, challenge, skip, log...), source
        (firewallManaged, firewallCustom, rateLimit, botFight, bic, securityLevel, ip...),
        host, country (two-letter code), path (substring). limit 1-100; window 24h, 7d or
        30d. Without the token permission: available=false and needs="Analytics Read".
        Read-only."""
        return await read("cloudflare", "security_events", window=window, action=action,
                          source=source, host=host, country=country, path=path, limit=limit,
                          zone=zone)

    async def cloudflare_security_rules(zone: str | None = None) -> dict[str, Any]:
        """What protection is switched on at Cloudflare: the zone's custom rules, managed
        rulesets (which ones, sensitivity, overrides) and rate-limit rules, IP access rules,
        Bot Fight Mode / Super Bot Fight Mode, and the security settings (security level,
        Under Attack mode, browser integrity check, challenge passage, SSL / TLS, HSTS).
        Each part the token can't read is available=false with needs (the permission name
        on Cloudflare's token page: "Zone WAF Read", "Firewall Services Read", "Bot
        Management Read", "Zone Settings Read"); missing_permissions lists them all. Literal
        values compared against headers or cookies in rule expressions are redacted.
        Read-only."""
        return await read("cloudflare", "security_rules", zone=zone)

    async def cloudflare_traffic(window: str = "24h", zone: str | None = None
                                 ) -> dict[str, Any]:
        """Traffic through Cloudflare for window 24h, 7d or 30d: requests, cached share,
        bandwidth, threats, page views, unique visitors per day, status-code classes and top
        codes, where visitors come from (top countries by requests, two-letter codes) and the
        busiest hosts. Without the token permission: available=false and needs="Analytics
        Read". Read-only."""
        return await read("cloudflare", "traffic", window=window, zone=zone)

    for fn in (cloudflare_zones, cloudflare_dns_records, cloudflare_zone_settings,
               cloudflare_analytics, cloudflare_security_overview, cloudflare_security_events,
               cloudflare_security_rules, cloudflare_traffic):
        tool(fn)

    async def cloudflare_dns_preview(operation: str, id: str | None = None,
                                     body: dict | None = None, zone: str | None = None,
                                     allow_protected: bool = False,
                                     reason: str | None = None) -> dict[str, Any]:
        return await write("cloudflare", "preview", {
            "operation": operation, "id": id, "body": body, "zone": zone,
            "allow_protected": allow_protected, "reason": reason})

    async def cloudflare_dns_apply(confirm_token: str, reason: str | None = None
                                   ) -> dict[str, Any]:
        return await write("cloudflare", "apply", {"confirm_token": confirm_token,
                                                   "reason": reason})

    tool(cloudflare_dns_preview, PREVIEW, (
        "Step 1 of 2 for a Cloudflare DNS change: preview it; nothing is changed. " + CONFIRM
        + " operation: create, update (full overwrite of the record) or delete. id: the record "
        "id from cloudflare_dns_records (update, delete). body (create, update): {type, name, "
        "content, proxied (required for A/AAAA/CNAME), ttl (1 = auto, or 60-86400), comment?, "
        "priority? (MX)}. zone: default the only zone. allow_protected: only after Mark has "
        "seen would_break and said yes. Returns {ok, summary, diff, proxy_change?, "
        "would_break?, confirm_token (10 minutes, single use, bound to this request, the "
        "caller and the record as it is now), audit_id}. " + CF_GUARDS))
    tool(cloudflare_dns_apply, APPLY, (
        "Step 2 of 2: apply a previewed Cloudflare DNS change, only after Mark explicitly said "
        "yes to its diff (and any proxy_change / would_break) in this conversation. "
        "confirm_token from cloudflare_dns_preview. Re-reads the record (or every record at "
        "that name for a create) and refuses if anything changed, runs the guards again, "
        "applies, reads back; written to the audit log (control_audit) and pushed to Mark's "
        "phone. At most 10 applied changes an hour."))

    return names
