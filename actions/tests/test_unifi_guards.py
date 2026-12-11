"""UniFi safety guards, end to end through NetService.preview / apply against the fake API.

Every refusal test also checks that nothing was written to the (fake) gateway.
"""

from __future__ import annotations

import copy

import pytest
from fake_unifi import (
    A_ALLOW,
    A_IOT_BLOCK,
    C_HA,
    C_R630,
    D_AP,
    D_CORE,
    D_GW,
    D_SPARE,
    D_SW8,
    N_IOT,
    N_LAN,
    P_IOT_BLOCK,
    P_SYS_ALLOW,
    P_USER_ALLOW,
    P_USER_BLOCK,
    T_PORTS,
    T_SERVERS,
    W_HOME,
    W_IOT,
    Z_EXT,
    Z_GW,
    Z_INT,
    Z_IOT,
    ip_filter,
    port_filter,
)
from net_helpers import MARK, preview_ok, preview_refused

from app.net.gate import ChangeError


def fw(name, action, src, dst, src_filter=None, dst_filter=None, enabled=True, scope=None):
    body = {
        "name": name,
        "enabled": enabled,
        "action": {"type": action, **({"allowReturnTraffic": True} if action == "ALLOW" else {})},
        "source": {"zoneId": src},
        "destination": {"zoneId": dst},
        "ipProtocolScope": scope or {"ipVersion": "IPV4_AND_IPV6"},
        "loggingEnabled": False,
    }
    if src_filter:
        body["source"]["trafficFilter"] = src_filter
    if dst_filter:
        body["destination"]["trafficFilter"] = dst_filter
    return body


def editable(obj):
    out = copy.deepcopy(obj)
    for k in ("id", "metadata", "index", "default"):
        out.pop(k, None)
    return out


# ── firewall policies ────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "body",
    [
        fw("block console", "BLOCK", Z_INT, Z_GW, dst_filter=port_filter(443)),
        fw("block ssh to gw", "REJECT", Z_INT, Z_GW, dst_filter=ip_filter("192.168.1.108", ports=[22])),
        fw("block all to gw", "BLOCK", Z_INT, Z_GW),
        fw("block r630", "BLOCK", Z_INT, Z_INT, dst_filter=ip_filter("192.168.1.179")),
        fw("block lower half", "BLOCK", Z_INT, Z_INT, dst_filter=ip_filter("192.168.1.0/25")),
        fw("block range", "BLOCK", Z_INT, Z_INT, dst_filter=ip_filter("192.168.1.150-192.168.1.170")),
        fw("block mini out", "BLOCK", Z_INT, Z_INT, src_filter=ip_filter("192.168.1.161")),
        fw("block all but phone", "BLOCK", Z_INT, Z_INT, dst_filter=ip_filter("192.168.1.50", opposite=True)),
        fw("block lan net", "BLOCK", Z_INT, Z_INT,
           dst_filter={"type": "NETWORK", "networkFilter": {"networkIds": [N_LAN], "matchOpposite": False}}),
        fw("block not-iot", "BLOCK", Z_INT, Z_INT,
           dst_filter={"type": "NETWORK", "networkFilter": {"networkIds": [N_IOT], "matchOpposite": True}}),
        fw("block domain", "BLOCK", Z_INT, Z_GW, dst_filter={"type": "DOMAIN",
                                                                    "domainFilter": {"type": "DOMAINS", "domains": ["x.example"]}}),
        fw("block ports but 80", "BLOCK", Z_INT, Z_GW, dst_filter=port_filter(80, opposite=True)),
    ],
    ids=lambda b: b["name"],
)
def test_blocking_protected_traffic_is_refused(changes, fake, body):
    refused = preview_refused(changes, "firewall_policy", "create", body=body)
    assert any("would block protected traffic" in r for r in refused)
    assert fake.writes == []


@pytest.mark.parametrize(
    "body",
    [
        fw("block 8443 to gw", "BLOCK", Z_INT, Z_GW, dst_filter=port_filter(8443)),
        fw("block iot to lan", "BLOCK", Z_IOT, Z_INT),
        fw("block lan to internet ssh", "BLOCK", Z_INT, Z_EXT, dst_filter=port_filter(22)),
        fw("block phone to tv", "BLOCK", Z_INT, Z_INT, src_filter=ip_filter("192.168.1.50"),
           dst_filter=ip_filter("192.168.1.60")),
        fw("block ipv6 only", "BLOCK", Z_INT, Z_GW, scope={"ipVersion": "IPV6"}),
        fw("disabled block", "BLOCK", Z_INT, Z_GW, enabled=False),
        fw("allow anything", "ALLOW", Z_INT, Z_GW),
        fw("block iot net", "BLOCK", Z_INT, Z_INT,
           dst_filter={"type": "NETWORK", "networkFilter": {"networkIds": [N_IOT], "matchOpposite": False}}),
        fw("block udp only to gw", "BLOCK", Z_INT, Z_GW, scope={
            "ipVersion": "IPV4", "protocolFilter": {"type": "NAMED_PROTOCOL", "matchOpposite": False,
                                                    "protocol": {"name": "udp"}}}),
    ],
    ids=lambda b: b["name"],
)
def test_harmless_policies_pass(changes, body):
    out = preview_ok(changes, "firewall_policy", "create", body=body)
    assert out["confirm_token"].startswith("uc_")


def test_traffic_list_contents_are_followed(changes, fake):
    # T_SERVERS holds 10.0.20.50 only: harmless; then the list starts holding the R630.
    body = fw("block servers", "BLOCK", Z_INT, Z_INT, dst_filter={
        "type": "IP_ADDRESS",
        "ipAddressFilter": {"type": "TRAFFIC_MATCHING_LIST", "matchOpposite": False, "trafficMatchingListId": T_SERVERS},
    })
    preview_ok(changes, "firewall_policy", "create", body=body)
    fake.data["traffic-matching-lists"][T_SERVERS]["items"].append({"type": "SUBNET", "value": "192.168.1.176/29"})
    refused = preview_refused(changes, "firewall_policy", "create", body=body)
    assert "R630" in refused[0]


def test_port_list_filter(changes):
    body = fw("block web ports to gw", "BLOCK", Z_INT, Z_GW, dst_filter={
        "type": "PORT",
        "portFilter": {"type": "TRAFFIC_MATCHING_LIST", "matchOpposite": False, "trafficMatchingListId": T_PORTS},
    })
    preview_ok(changes, "firewall_policy", "create", body=body)  # 8080 only


def test_enabling_a_dangerous_disabled_policy_is_refused(changes, fake):
    fake.data["firewall/policies"][P_USER_BLOCK]["enabled"] = False
    body = editable(fake.data["firewall/policies"][P_USER_BLOCK])
    body["enabled"] = True
    refused = preview_refused(changes, "firewall_policy", "update", P_USER_BLOCK, body)
    assert "would block protected traffic" in refused[0]


def test_system_policies_are_never_deleted_or_edited(changes, fake):
    refused = preview_refused(changes, "firewall_policy", "delete", P_SYS_ALLOW)
    assert "system-defined" in refused[0]
    body = editable(fake.data["firewall/policies"][P_SYS_ALLOW])
    body["enabled"] = False
    refused = preview_refused(changes, "firewall_policy", "update", P_SYS_ALLOW, body)
    assert "never deleted or edited" in refused[0]
    # logging can still be patched
    preview_ok(changes, "firewall_policy", "patch", P_SYS_ALLOW, {"loggingEnabled": True})


def test_removing_or_narrowing_a_protective_allow_is_refused(changes, fake):
    refused = preview_refused(changes, "firewall_policy", "delete", P_USER_ALLOW)
    assert "stop allowing protected traffic" in refused[0]
    body = editable(fake.data["firewall/policies"][P_USER_ALLOW])
    body["enabled"] = False
    preview_refused(changes, "firewall_policy", "update", P_USER_ALLOW, body)
    body = editable(fake.data["firewall/policies"][P_USER_ALLOW])
    body["destination"]["trafficFilter"] = ip_filter("192.168.1.179")  # drops .161
    refused = preview_refused(changes, "firewall_policy", "update", P_USER_ALLOW, body)
    assert "192.168.1.161" in refused[0]
    # widening it is fine
    body["destination"]["trafficFilter"] = ip_filter("192.168.1.0/24")
    preview_ok(changes, "firewall_policy", "update", P_USER_ALLOW, body)


def test_unrelated_policies_can_be_deleted(changes, fake):
    out = preview_ok(changes, "firewall_policy", "delete", P_IOT_BLOCK)
    res = changes.apply(MARK, out["confirm_token"])
    assert res["result"]["deleted"] is True
    assert ("DELETE", f"/v1/sites/{'00000000-0000-4000-8000-000000000001'}/firewall/policies/{P_IOT_BLOCK}", None) in fake.writes


def reorder(before, after=()):
    return {"sourceFirewallZoneId": Z_INT, "destinationFirewallZoneId": Z_INT,
            "orderedFirewallPolicyIds": {"beforeSystemDefined": list(before), "afterSystemDefined": list(after)}}


def test_reorder_that_shadows_an_allow_is_refused(changes, fake):
    refused = preview_refused(changes, "firewall_policy", "reorder", body=reorder([P_USER_BLOCK, P_USER_ALLOW]))
    assert "moving 'Block LAN to old NAS' above 'Allow LAN to servers'" in refused[0]
    assert fake.writes == []


def test_reorder_across_the_system_block_is_refused(changes, fake):
    fake.orderings[(Z_INT, Z_INT)]["orderedFirewallPolicyIds"] = {
        "beforeSystemDefined": [P_USER_ALLOW], "afterSystemDefined": [P_USER_BLOCK]}
    refused = preview_refused(changes, "firewall_policy", "reorder", body=reorder([P_USER_ALLOW, P_USER_BLOCK]))
    assert "system-defined" in refused[0]


def test_reorder_must_be_a_permutation(changes):
    refused = preview_refused(changes, "firewall_policy", "reorder", body=reorder([P_USER_ALLOW]))
    assert "exactly the same rules" in refused[0]


def test_harmless_reorder_applies(changes, fake):
    out = preview_ok(changes, "firewall_policy", "reorder", body=reorder([P_USER_ALLOW, P_USER_BLOCK]))
    changes.apply(MARK, out["confirm_token"])
    assert fake.writes[-1][0] == "PUT" and fake.writes[-1][1].endswith("/firewall/policies/ordering")


def test_firewall_changes_fail_closed_without_the_lan(changes, fake):
    fake.data["networks"][N_LAN]["ipv4Configuration"]["hostIpAddress"] = "172.16.0.1"
    refused = preview_refused(changes, "firewall_policy", "create", body=fw("x", "ALLOW", Z_IOT, Z_EXT))
    assert "can't find the network" in refused[0]


# ── ACL rules ────────────────────────────────────────────────────────────


def acl(name, action, src=None, dst=None, protocols=None, kind="IPV4", **extra):
    body = {"type": kind, "name": name, "action": action, "enabled": True, **extra}
    if src:
        body["sourceFilter"] = src
    if dst:
        body["destinationFilter"] = dst
    if protocols:
        body["protocolFilter"] = protocols
    return body


@pytest.mark.parametrize(
    "body",
    [
        acl("block to r630", "BLOCK", dst={"type": "IP_ADDRESSES_OR_SUBNETS", "ipAddressesOrSubnets": ["192.168.1.179"]}),
        acl("block lan ssh", "BLOCK", src={"type": "NETWORKS", "networkIds": [N_LAN]},
            dst={"type": "PORTS", "portFilter": [22]}),
        acl("block everything", "BLOCK"),
        acl("block lan to lan", "BLOCK", src={"type": "NETWORKS", "networkIds": [N_LAN]},
            dst={"type": "NETWORKS", "networkIds": [N_LAN]}),
        acl("mac block lan", "BLOCK", kind="MAC", networkIdFilter=N_LAN),
        acl("mac block r630", "BLOCK", kind="MAC", networkIdFilter=N_LAN,
            src={"type": "MAC_ADDRESSES", "macAddresses": ["bb:00:00:00:00:06"]},
            dst={"type": "MAC_ADDRESSES", "macAddresses": ["bb:00:00:00:00:01"]}),
    ],
    ids=lambda b: b["name"],
)
def test_acl_blocks_of_protected_traffic_are_refused(changes, fake, body):
    refused = preview_refused(changes, "acl_rule", "create", body=body)
    assert "would block protected traffic" in refused[0]
    assert fake.writes == []


@pytest.mark.parametrize(
    "body",
    [
        acl("block iot", "BLOCK", src={"type": "NETWORKS", "networkIds": [N_IOT]},
            dst={"type": "NETWORKS", "networkIds": [N_IOT]}),
        acl("block phone udp 22 to gw", "BLOCK",
            src={"type": "IP_ADDRESSES_OR_SUBNETS", "ipAddressesOrSubnets": ["192.168.1.50"]},
            dst={"type": "IP_ADDRESSES_OR_SUBNETS", "ipAddressesOrSubnets": ["192.168.1.108"], "portFilter": [22]},
            protocols=["UDP"]),
        acl("block phone to tv 8080", "BLOCK",
            src={"type": "IP_ADDRESSES_OR_SUBNETS", "ipAddressesOrSubnets": ["192.168.1.50/32"]},
            dst={"type": "IP_ADDRESSES_OR_SUBNETS", "ipAddressesOrSubnets": ["192.168.1.60"], "portFilter": [8080]}),
        acl("mac block two laptops", "BLOCK", kind="MAC", networkIdFilter=N_LAN,
            src={"type": "MAC_ADDRESSES", "macAddresses": ["bb:00:00:00:00:06"]},
            dst={"type": "MAC_ADDRESSES", "macAddresses": ["bb:00:00:00:00:07"]}),
        acl("mac block on iot", "BLOCK", kind="MAC", networkIdFilter=N_IOT),
    ],
    ids=lambda b: b["name"],
)
def test_harmless_acl_rules_pass(changes, body):
    preview_ok(changes, "acl_rule", "create", body=body)


def test_acl_protective_allow_and_reorder(changes, fake):
    refused = preview_refused(changes, "acl_rule", "delete", A_ALLOW)
    assert "stop protected traffic" in refused[0]
    preview_ok(changes, "acl_rule", "delete", A_IOT_BLOCK)
    # a dangerous block below the allow can't be moved above it
    fake.data["acl-rules"][A_IOT_BLOCK]["sourceFilter"] = None
    fake.data["acl-rules"][A_IOT_BLOCK]["destinationFilter"] = None
    refused = preview_refused(changes, "acl_rule", "reorder", body={"orderedAclRuleIds": [A_IOT_BLOCK, A_ALLOW]})
    assert "above 'Allow LAN to R630'" in refused[0]


def test_system_acl_rules_are_untouchable(changes, fake):
    fake.data["acl-rules"][A_IOT_BLOCK]["metadata"] = {"origin": "DERIVED"}
    refused = preview_refused(changes, "acl_rule", "delete", A_IOT_BLOCK)
    assert "derived" in refused[0]


# ── networks and zones ───────────────────────────────────────────────────


def lan_body(fake):
    return editable(fake.data["networks"][N_LAN])


def test_lan_is_never_deleted(changes, fake):
    refused = preview_refused(changes, "network", "delete", N_LAN)
    assert "never deleted" in refused[0]


@pytest.mark.parametrize(
    "edit, words",
    [
        (lambda b: b.update(enabled=False), "never disabled"),
        (lambda b: b["ipv4Configuration"].update(prefixLength=23), "no re-subnetting"),
        (lambda b: b["ipv4Configuration"].update(hostIpAddress="192.168.1.1"), "no re-subnetting"),
        (lambda b: b["ipv4Configuration"].update(autoScaleEnabled=True), "re-subnet"),
        (lambda b: b.update(vlanId=5), "vlanId"),
        (lambda b: b.update(zoneId=Z_IOT), "firewall zone"),
        (lambda b: b.update(isolationEnabled=True), "isolated"),
        (lambda b: b.update(internetAccessEnabled=False), "internet access"),
    ],
)
def test_lan_edits_that_would_cut_it_off(changes, fake, edit, words):
    body = lan_body(fake)
    edit(body)
    refused = preview_refused(changes, "network", "update", N_LAN, body)
    assert any(words in r for r in refused), refused


def test_lan_dhcp_edit_is_allowed(changes, fake):
    body = lan_body(fake)
    body["ipv4Configuration"]["dhcpConfiguration"]["ipAddressRange"]["start"] = "192.168.1.20"
    out = preview_ok(changes, "network", "update", N_LAN, body)
    assert any("dhcpConfiguration.ipAddressRange.start" in line for line in out["diff"])


def test_no_network_may_overlap_the_lan(changes, fake):
    body = editable(fake.data["networks"][N_IOT])
    body.update(name="Guest", vlanId=30)
    body["ipv4Configuration"].update(hostIpAddress="192.168.1.129", prefixLength=25)
    refused = preview_refused(changes, "network", "create", body=body)
    assert "overlap the LAN" in refused[0]
    body["ipv4Configuration"].update(hostIpAddress="10.0.30.1", prefixLength=24)
    preview_ok(changes, "network", "create", body=body)


def test_iot_network_can_be_deleted(changes):
    preview_ok(changes, "network", "delete", N_IOT)


def test_zone_guards(changes, fake):
    assert "never deleted" in (preview_refused(changes, "firewall_zone", "delete", Z_INT))[0]
    assert "never deleted" in (preview_refused(changes, "firewall_zone", "delete", Z_GW))[0]
    body = {"name": "Internal", "networkIds": []}
    assert "stays in it" in (preview_refused(changes, "firewall_zone", "update", Z_INT, body))[0]
    body = {"name": "IoT", "networkIds": [N_IOT, N_LAN]}
    assert "can't be moved" in (preview_refused(changes, "firewall_zone", "update", Z_IOT, body))[0]
    preview_ok(changes, "firewall_zone", "update", Z_IOT, {"name": "Things", "networkIds": [N_IOT]})


def test_zone_with_system_policies_is_kept(changes, fake):
    fake.data["firewall/policies"][P_SYS_ALLOW]["source"]["zoneId"] = Z_IOT
    refused = preview_refused(changes, "firewall_zone", "delete", Z_IOT)
    assert "holds system policies" in refused[0]


# ── traffic lists ────────────────────────────────────────────────────────


def test_traffic_list_change_rechecks_its_policies(changes, fake):
    fake.data["firewall/policies"][P_IOT_BLOCK].update(
        source={"zoneId": Z_INT}, destination={"zoneId": Z_INT, "trafficFilter": {
            "type": "IP_ADDRESS",
            "ipAddressFilter": {"type": "TRAFFIC_MATCHING_LIST", "matchOpposite": False,
                                "trafficMatchingListId": T_SERVERS}}})
    body = {"type": "IPV4_ADDRESSES", "name": "Servers", "items": [{"type": "IP_ADDRESS", "value": "192.168.1.162"}]}
    refused = preview_refused(changes, "traffic_list", "update", T_SERVERS, body)
    assert "Mac mini" in refused[0]
    body["items"] = [{"type": "IP_ADDRESS", "value": "10.0.20.51"}]
    preview_ok(changes, "traffic_list", "update", T_SERVERS, body)
    assert "used by firewall policies" in (preview_refused(changes, "traffic_list", "delete", T_SERVERS))[0]


# ── Wi-Fi ────────────────────────────────────────────────────────────────


def test_wifi_delete_needs_the_override_and_names_who_drops(changes, fake):
    refused = preview_refused(changes, "wifi", "delete", W_HOME)
    assert "allow_wifi_disconnect=true" in refused[0]
    out = preview_ok(changes, "wifi", "delete", W_HOME, allow_wifi_disconnect=True)
    names = {c["name"] for c in out["would_disconnect"]}
    assert names == {"mac-mini wifi", "Mark's iPhone"}  # not the IoT plug (other subnet)
    changes.apply(MARK, out["confirm_token"])
    assert W_HOME not in fake.data["wifi/broadcasts"]


def test_wifi_disable_needs_the_override(changes, fake):
    body = editable(fake.data["wifi/broadcasts"][W_IOT])
    body["enabled"] = False
    preview_refused(changes, "wifi", "update", W_IOT, body)
    out = preview_ok(changes, "wifi", "update", W_IOT, body, allow_wifi_disconnect=True)
    assert [c["name"] for c in out["would_disconnect"]] == ["Plug"]


def test_wifi_rename_needs_no_override(changes, fake):
    body = editable(fake.data["wifi/broadcasts"][W_IOT])
    body["name"] = "IoT 2"
    out = preview_ok(changes, "wifi", "update", W_IOT, body)
    assert "~ name: \"IoT\" -> \"IoT 2\"" in out["diff"]
    assert all("iot-pass" not in line for line in out["diff"])


# ── devices, ports, clients ──────────────────────────────────────────────


@pytest.mark.parametrize("dev, why", [(D_GW, "the gateway"), (D_CORE, "the core switch"), (D_SW8, "is wired to")])
def test_protected_devices_are_never_restarted(changes, fake, dev, why):
    refused = preview_refused(changes, "device", "restart", dev)
    assert why in refused[0]
    assert fake.writes == []


def test_access_point_restart_applies(changes, fake):
    out = preview_ok(changes, "device", "restart", D_AP)
    assert out["diff"] == ["RESTART Living room AP (U7 Pro, 192.168.1.5)"]
    res = changes.apply(MARK, out["confirm_token"])
    assert res["ok"]
    assert fake.writes[-1] == ("POST", f"/v1/sites/00000000-0000-4000-8000-000000000001/devices/{D_AP}/actions",
                               {"action": "RESTART"})


def test_port_power_cycle_guard(changes, fake):
    # core switch: the R630, the mini and the NAS are wired to it, port unknown -> every port refused
    refused = preview_refused(changes, "port", "power_cycle", f"{D_CORE}:7")
    assert any("83rr-poweredge" in r or "R630" in r for r in refused)
    # office switch: HA Yellow
    assert "Home Assistant Yellow" in (preview_refused(changes, "port", "power_cycle", f"{D_SW8}:2"))[0]
    # garage switch: nothing protected
    preview_ok(changes, "port", "power_cycle", f"{D_SPARE}:3")


def test_port_map_narrows_the_refusal(make_changes, fake):
    mgr = make_changes(unifi_port_map={D_CORE.lower(): frozenset({1, 2, 3})})
    preview_ok(mgr, "port", "power_cycle", f"{D_CORE}:7")
    preview_refused(mgr, "port", "power_cycle", f"{D_CORE}:2")


def test_missing_protected_host_fails_closed(changes, fake):
    del fake.data["clients"][C_HA]
    refused = preview_refused(changes, "port", "power_cycle", f"{D_SPARE}:3")
    assert "can't find Home Assistant Yellow" in refused[0]


def test_guest_actions_skip_protected_hosts(changes):
    refused = preview_refused(changes, "client", "unauthorize_guest", C_R630)
    assert "protected host" in refused[0]


def test_wan_is_never_changed(changes):
    assert "WAN" in preview_refused(changes, "wan", "update", "x", {})[0]
    assert "no port_forward" in preview_refused(changes, "port_forward", "create", None, {})[0]
    assert "no static_route" in preview_refused(changes, "static_route", "create", None, {})[0]


def test_guards_run_again_at_apply(changes, fake):
    out = preview_ok(changes, "port", "power_cycle", f"{D_SPARE}:3")
    fake.data["clients"][C_HA]["uplinkDeviceId"] = D_SPARE  # HA Yellow got moved to that switch
    with pytest.raises(ChangeError, match="safety guards"):
        changes.apply(MARK, out["confirm_token"])
    assert not any(w[1].endswith("/actions") for w in fake.writes)


# ── the real gateway's shape (Network 11.1.61, checked 2026-12-10) ───────


def real_udm(fake):
    """The UDM SE as the live API lists it: no "gateway" feature, its WAN address as IP."""
    gw = fake.data["devices"][D_GW]
    gw.update(model="UniFi Dream Machine PRO SE", name="UDM SE", ipAddress="203.0.113.66",
              features=["switching"])
    return gw


def test_real_udm_is_still_the_gateway(changes, fake):
    real_udm(fake)
    refused = preview_refused(changes, "device", "restart", D_GW)
    assert "the gateway" in refused[0]
    # renamed in the UniFi app: still recognised by its model
    fake.data["devices"][D_GW]["name"] = "Router"
    assert "the gateway" in preview_refused(changes, "device", "restart", D_GW)[0]
    assert fake.writes == []


def test_gateway_ports_are_never_power_cycled(changes, fake):
    real_udm(fake)
    assert "the gateway" in preview_refused(changes, "port", "power_cycle", f"{D_GW}:5")[0]


def test_real_core_switch_name(changes, fake):
    fake.data["devices"][D_CORE].update(model="USW Pro 24", name="USW Pro 24")
    assert "core switch" in preview_refused(changes, "device", "restart", D_CORE)[0]


def test_mac_mini_wifi_offline_does_not_block_every_power_cycle(changes, fake):
    from fake_unifi import C_MINI2

    del fake.data["clients"][C_MINI2]  # .162 (Wi-Fi) not connected; .161 is wired and known
    preview_ok(changes, "port", "power_cycle", f"{D_SPARE}:3")
    # ...but the switch the wired Mac mini hangs off stays refused
    assert any("Mac mini" in r for r in preview_refused(changes, "port", "power_cycle",
                                                         f"{D_CORE}:9"))


def test_summary_finds_the_real_gateway(net, fake):
    real_udm(fake)
    s = net.read("unifi", "summary", {})
    assert s["gateway"]["model"] == "UniFi Dream Machine PRO SE"
    assert "203.0.113.66" not in repr(s)  # the WAN address stays off the page
