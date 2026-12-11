"""Confirm tokens, rate limits, the audit trail, ntfy, diffs, redaction and spec checks."""

from __future__ import annotations

import json

import httpx
import pytest
from fake_unifi import D_AP, D_SPARE, N_IOT, W_IOT, Z_EXT, Z_IOT
from net_helpers import MARK, Changes, preview_ok, preview_refused

from app.net.gate import ChangeError, diff_lines
from app.net.redact import REDACTED, redact
from app.net.unifi_changes import RESOURCES


def block_iot(name="Block IoT to internet"):
    return {
        "name": name, "enabled": True, "action": {"type": "BLOCK"}, "source": {"zoneId": Z_IOT},
        "destination": {"zoneId": Z_EXT}, "ipProtocolScope": {"ipVersion": "IPV4_AND_IPV6"},
        "loggingEnabled": False,
    }


def test_preview_then_apply_creates_audits_and_notifies(changes, fake, ntfy, audit):
    out = preview_ok(changes, "firewall_policy", "create", body=block_iot())
    assert fake.writes == []  # a preview never writes
    assert out["diff"][0].startswith("+ ")
    assert "explicit yes" in out["next"]
    res = changes.apply(MARK, out["confirm_token"])
    assert res["ok"] and res["result"]["name"] == "Block IoT to internet"
    assert [w[0] for w in fake.writes] == ["POST"]
    rows = audit.recent(10)
    assert [(r["action"], r["result"]) for r in rows] == [
        ("unifi-apply", "ok"), ("unifi-preview", "ok")]
    assert all(r["user"] == MARK and r["app"] == "unifi" for r in rows)
    assert "Block IoT to internet" in rows[0]["detail"]
    assert json.loads(rows[1]["detail"])["diff"]
    assert res["audit_id"] == rows[0]["id"]
    assert len(ntfy.posts) == 1
    post = ntfy.posts[0]
    assert post.headers["Authorization"] == "Bearer tk_publish"
    assert str(post.url) == "http://ntfy.test/homelab"
    assert b"Block IoT to internet" in post.content and MARK.encode() in post.content
    assert f"audit #{res['audit_id']}".encode() in post.content


def test_tokens_are_single_use(changes):
    out = preview_ok(changes, "firewall_policy", "create", body=block_iot())
    changes.apply(MARK, out["confirm_token"])
    with pytest.raises(ChangeError, match="already used"):
        changes.apply(MARK, out["confirm_token"])


def test_unknown_token_is_refused_and_audited(changes, audit):
    with pytest.raises(ChangeError, match="unknown"):
        changes.apply(MARK, "uc_nope")
    assert audit.recent(1)[0]["result"] == "refused"


def test_token_of_one_provider_does_not_work_for_the_other(net):
    out = preview_ok(Changes(net), "firewall_policy", "create", body=block_iot())
    with pytest.raises(ChangeError, match="unknown"):
        Changes(net, "cloudflare").apply(MARK, out["confirm_token"])


def test_token_expires(make_net, fake):
    now = [1000.0]
    mgr = Changes(make_net(clock=lambda: now[0]))
    out = preview_ok(mgr, "firewall_policy", "create", body=block_iot())
    now[0] += 601
    with pytest.raises(ChangeError, match="expired"):
        mgr.apply(MARK, out["confirm_token"])
    assert fake.writes == []


def test_token_is_bound_to_the_caller(changes, fake):
    out = preview_ok(changes, "firewall_policy", "create", body=block_iot())
    with pytest.raises(ChangeError, match="someone else"):
        changes.apply("other@example.com", out["confirm_token"])
    assert fake.writes == []
    with pytest.raises(ChangeError, match="already used"):  # and it is spent
        changes.apply(MARK, out["confirm_token"])


def test_object_changed_since_preview(changes, fake, audit):
    body = {k: v for k, v in fake.data["networks"][N_IOT].items()
            if k not in {"id", "metadata", "default"}}
    body["name"] = "Things"
    out = preview_ok(changes, "network", "update", N_IOT, body)
    fake.data["networks"][N_IOT]["vlanId"] = 21  # someone edited it in the UniFi app meanwhile
    with pytest.raises(ChangeError, match="changed since the preview"):
        changes.apply(MARK, out["confirm_token"])
    assert fake.writes == []
    assert audit.recent(1)[0]["result"] == "refused"


def test_create_is_bound_to_the_collection(changes, fake):
    out = preview_ok(changes, "firewall_policy", "create", body=block_iot())
    fake.data["firewall/policies"]["00000000-0000-4000-8000-000000000999"] = {
        "id": "x", "name": "new"}
    with pytest.raises(ChangeError, match="changed since the preview"):
        changes.apply(MARK, out["confirm_token"])


def test_write_rate_limit_counts_the_audit_log(make_net, audit):
    mgr = Changes(make_net(writes_per_hour=2))
    for _i in range(2):
        out = preview_ok(mgr, "device", "restart", D_AP)
        mgr.apply(MARK, out["confirm_token"])
    out = preview_ok(mgr, "device", "restart", D_AP)
    with pytest.raises(ChangeError, match="rate limit"):
        mgr.apply(MARK, out["confirm_token"])
    # a new service on the same audit log (a restart) still counts them
    again = Changes(make_net(writes_per_hour=2))
    out = preview_ok(again, "device", "restart", D_AP)
    with pytest.raises(ChangeError, match="rate limit"):
        again.apply(MARK, out["confirm_token"])


def test_preview_rate_limit(make_net):
    mgr = Changes(make_net(previews_per_hour=1))
    preview_ok(mgr, "device", "restart", D_AP)
    assert "rate limit" in preview_refused(mgr, "device", "restart", D_AP)[0]


def test_ntfy_failure_does_not_fail_the_apply(make_net):
    net = make_net()

    def boom(req):
        raise httpx.ConnectError("down")

    net.ntfy_transport = httpx.MockTransport(boom)
    mgr = Changes(net)
    out = preview_ok(mgr, "port", "power_cycle", f"{D_SPARE}:3")
    assert mgr.apply(MARK, out["confirm_token"])["ok"]


def test_failed_send_is_finished_as_error(changes, fake, audit):
    out = preview_ok(changes, "device", "restart", D_AP)
    handle = fake.handle

    def broken(req):
        if req.method == "POST":
            return httpx.Response(500, json={"message": "controller busy"})
        return handle(req)

    changes.net.unifi._client = None
    changes.net.unifi._transport = httpx.MockTransport(broken)
    with pytest.raises(ChangeError, match="controller busy"):
        changes.apply(MARK, out["confirm_token"])
    row = audit.recent(1)[0]
    assert row["action"] == "unifi-apply" and row["result"] == "error"


def test_unconfigured_unifi_refuses(make_net, audit):
    net = make_net(unifi_api_key="")
    net.unifi._key = ""
    out = net.preview(MARK, "unifi", {"resource": "device", "operation": "restart", "id": D_AP})
    assert not out["ok"] and "not configured" in out["refused"][0]


def test_body_is_validated_against_the_spec(changes, fake):
    bad = block_iot()
    bad["action"] = {"type": "DROP"}
    bad["colour"] = "red"
    msg = preview_refused(changes, "firewall_policy", "create", body=bad)[0]
    assert "body.action.type: 'DROP' is not one of ALLOW, BLOCK, REJECT" in msg
    assert "body.colour: not a field" in msg
    missing = block_iot()
    del missing["source"]
    assert "body.source: required" in preview_refused(
        changes, "firewall_policy", "create", body=missing)[0]
    assert "must be a UUID" in preview_refused(
        changes, "firewall_zone", "create", body={"name": "x", "networkIds": ["nope"]})[0]
    assert fake.writes == []


@pytest.mark.parametrize(
    "args, words",
    [
        (("bogus", "create"), "unknown resource"),
        (("network", "reboot"), "network supports"),
        (("network", "delete"), "needs an id"),
        (("network", "create"), "needs a body"),
        (("port", "power_cycle", "abc"), "<deviceId>:<portIdx>"),
        (("network", "delete", "../../devices"), "bad id"),
        (("firewall_policy", "reorder", None, {"orderedFirewallPolicyIds": {}}),
         "sourceFirewallZoneId"),
    ],
)
def test_bad_requests(changes, args, words):
    assert words in preview_refused(changes, *args)[0]


def test_every_operation_is_in_the_spec(spec):
    for resource, ops in RESOURCES.items():
        for name, op in ops.items():
            assert spec.operation(op.method, op.template), f"{resource} {name}"


def test_spec_has_no_port_forwarding_static_routes_or_wan_writes(spec):
    paths = spec.doc["paths"]
    assert not [p for p in paths if "port-forward" in p or "route" in p]
    for p, methods in paths.items():
        if "/wans" in p:
            assert set(methods) <= {"get", "parameters"}


# ---- redaction and diffs -------------------------------------------------


def test_redaction():
    raw = {
        "name": "Home",
        "securityConfiguration": {"type": "WPA2", "passphrase": "p",
                                  "presharedKeys": [{"passphrase": "x"}]},
        "radius": {"sharedSecret": "s", "authPort": 1812},
        "vpn": {"privateKey": "k", "publicKey": "pub", "psk": "psk", "preSharedKey": "x",
                "keepalive": 25},
        "apiKey": "a", "token": "t", "password": "pw",
        "cert": "-----BEGIN CERTIFICATE-----\nAAA",
        "bypassEnabled": True, "empty": None, "list": [],
    }
    out = redact(raw)
    assert out["securityConfiguration"] == {"type": "WPA2", "passphrase": REDACTED,
                                            "presharedKeys": REDACTED}
    assert out["radius"] == {"sharedSecret": REDACTED, "authPort": 1812}
    assert out["vpn"] == {"privateKey": REDACTED, "publicKey": REDACTED, "psk": REDACTED,
                          "preSharedKey": REDACTED, "keepalive": 25}
    assert out["apiKey"] == out["token"] == out["password"] == out["cert"] == REDACTED
    assert out["bypassEnabled"] is True
    assert "empty" not in out and "list" not in out


def test_diff_hides_secrets():
    lines = diff_lines(
        {"name": "a", "securityConfiguration": {"passphrase": "old"}, "id": "1"},
        {"name": "b", "securityConfiguration": {"passphrase": "new"}},
    )
    assert lines == ['~ name: "a" -> "b"',
                     "~ securityConfiguration.passphrase: [redacted] -> [redacted] (changed)"]


def test_wifi_preview_and_audit_never_hold_the_passphrase(changes, fake, audit):
    body = {k: v for k, v in fake.data["wifi/broadcasts"][W_IOT].items()
            if k not in {"id", "metadata"}}
    body["securityConfiguration"] = {**body["securityConfiguration"],
                                     "passphrase": "brand-new-pass"}
    out = preview_ok(changes, "wifi", "update", W_IOT, body)
    assert "brand-new-pass" not in repr(out) and "iot-pass" not in repr(out)
    assert ("~ securityConfiguration.passphrase: [redacted] -> [redacted] (changed)"
            in out["diff"])
    changes.apply(MARK, out["confirm_token"])
    dump = repr(audit.recent(10))
    assert "brand-new-pass" not in dump and "iot-pass" not in dump


def test_reads_are_redacted(net):
    wifi = net.read("unifi", "wifi", {})
    assert "hunter2-secret" not in repr(wifi) and "iot-pass" not in repr(wifi)
    vpn = net.read("unifi", "vpn", {})
    assert "wg-private-key" not in repr(vpn)
    assert vpn["servers"][0]["privateKey"] == REDACTED


def test_summary_view_has_counts_and_no_client_names(net):
    s = net.read("unifi", "summary", {})
    assert s["version"] == "11.0.104"
    assert s["clients"]["total"] == 7 and s["clients"]["wireless"] == 3
    assert s["devices"]["total"] == 5
    assert s["access_points"] == [{"name": "Living room AP", "model": "U7 Pro",
                                   "state": "ONLINE", "clients": 3}]
    assert "Mark's iPhone" not in repr(s) and "192.168.1.50" not in repr(s)


def test_client_filters(net):
    assert [c["name"] for c in net.read("unifi", "clients", {"kind": "wired"})["items"]] == [
        "83rr-poweredge", "ha-yellow", "mac-mini", "nas"]
    assert net.read("unifi", "clients", {"network": "IoT"})["items"][0]["name"] == "Plug"
    assert net.read("unifi", "clients", {"ip": "192.168.1.179"})["total"] == 1
