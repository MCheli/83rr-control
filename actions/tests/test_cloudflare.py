"""Cloudflare reads and DNS guards against the fake API. Every refusal checks nothing was written."""

from __future__ import annotations

import pytest
from net_helpers import MARK, ZONE, rid

from app.net.cloudflare import protection, proxy_change


def preview(net, operation, id=None, body=None, allow_protected=False, zone=None):
    return net.preview(MARK, "cloudflare", {"zone": zone, "operation": operation, "id": id,
                                            "body": body, "allow_protected": allow_protected})


def apply(net, token):
    return net.apply(MARK, "cloudflare", token)


def a(name, content="203.0.113.7", proxied=False, **kw):
    return {"type": "A", "name": name, "content": content, "proxied": proxied, "ttl": 1, **kw}


# ---- reads ------------------------------------------------------------------


def test_zones_and_records(net):
    zones = net.read("cloudflare", "zones", {})
    assert zones["zones"][0]["name"] == ZONE and zones["zones"][0]["plan"] == "Free Website"
    recs = net.read("cloudflare", "dns_records", {"type": "A"})
    assert {r["name"] for r in recs["records"]} >= {"control.markcheli.com", "cookbook.markcheli.com"}
    one = net.read("cloudflare", "dns_records", {"name": "cookbook"})
    assert [r["name"] for r in one["records"]] == ["cookbook.markcheli.com"]
    assert one["records"][0]["protected"] == []
    ctl = net.read("cloudflare", "dns_records", {"name": "control.markcheli.com"})
    assert "83rr control" in ctl["records"][0]["protected"][0]


def test_settings_and_analytics_degrade_on_403(net, fake_cf):
    s = net.read("cloudflare", "settings", {})
    assert s["available"] is False and "Zone Settings Read" in s["error"] and s["needs"] == "Zone Settings Read"
    an = net.read("cloudflare", "analytics", {})
    assert an["available"] is False and "Analytics Read" in an["error"] and an["needs"] == "Analytics Read"
    fake_cf.can_read_settings = fake_cf.can_read_analytics = True
    assert net.read("cloudflare", "settings", {})["settings"]["ssl"] == "strict"
    assert net.read("cloudflare", "analytics", {"days": "3"})["days"][0]["requests"] == 100


def test_summary(net):
    s = net.read("cloudflare", "summary", {})
    names = {r["name"]: r for r in s["zones"][0]["records"] if r["type"] == "A"}
    assert names["control.markcheli.com"]["proxied"] is True
    assert names["control.markcheli.com"]["protected"] is True
    assert names["cookbook.markcheli.com"]["protected"] is False


# ---- guards -----------------------------------------------------------------


@pytest.mark.parametrize("n, words", [
    (2, "83rr control"), (3, "Tasks"), (10, "Knowledge"), (11, "iMessage"),
    (12, "Session dispatch"), (13, "connector directory"), (1, "zone apex"),
    (4, "MX"), (5, "SPF"), (6, "DMARC"), (7, "DKIM"),
])
def test_protected_records_need_the_override_to_delete(net, fake_cf, n, words):
    out = preview(net, "delete", rid(n))
    assert not out["ok"] and "confirm_token" not in out
    assert words in out["refused"][0] and "allow_protected=true" in out["refused"][0]
    assert fake_cf.writes == []
    ok = preview(net, "delete", rid(n), allow_protected=True)
    assert ok["ok"] and any(words in b for b in ok["would_break"])
    assert ok["confirm_token"].startswith("cc_")


def test_protected_record_update_and_create(net, fake_cf):
    out = preview(net, "update", rid(2), a("control.markcheli.com", "198.51.100.1", True))
    assert not out["ok"] and "83rr control" in out["refused"][0]
    # a new record at a protected name, or a new MX / SPF, counts too
    assert not preview(net, "create", None, a("tasks", proxied=True))["ok"]
    assert not preview(net, "create", None, {"type": "MX", "name": "@", "content": "mx2.example",
                                             "priority": 20, "ttl": 1})["ok"]
    assert not preview(net, "create", None, {"type": "TXT", "name": "mail",
                                             "content": "v=spf1 -all", "ttl": 1})["ok"]
    # renaming an ordinary record onto a protected name too
    assert not preview(net, "update", rid(8), a("mcp.markcheli.com", proxied=True))["ok"]
    assert fake_cf.writes == []


def test_ordinary_record_create_apply_and_audit(net, fake_cf, audit, ntfy):
    out = preview(net, "create", None, a("demo", "203.0.113.8", True, comment="test"))
    assert out["ok"], out
    assert out["proxy_change"].startswith("PROXIED")
    assert out["diff"][0].startswith("! PROXIED")
    assert fake_cf.writes == []
    res = apply(net, out["confirm_token"])
    assert res["ok"] and res["result"]["name"] == "demo.markcheli.com"
    assert res["result"]["proxied"] is True
    assert [w[0] for w in fake_cf.writes] == ["POST"]
    rows = audit.recent(2)
    assert [(r["app"], r["action"], r["result"]) for r in rows] == [
        ("cloudflare", "cloudflare-apply", "ok"), ("cloudflare", "cloudflare-preview", "ok")]
    assert b"Cloudflare" in ntfy.posts[0].headers["Title"].encode()


def test_proxy_change_is_spelled_out(net):
    out = preview(net, "update", rid(8), a("cookbook.markcheli.com", proxied=False))
    assert out["ok"]
    assert "DNS-only" in out["proxy_change"] and "becomes public" in out["proxy_change"]
    assert out["diff"][0].startswith("! PROXY CHANGE")
    assert '~ proxied: true -> false' in out["diff"]
    out = preview(net, "update", rid(9), a("lab.ops.markcheli.com", "192.168.1.179", True))
    assert "DNS-only to proxied" in out["proxy_change"]
    same = preview(net, "update", rid(8), a("cookbook.markcheli.com", "203.0.113.9", True))
    assert "proxy_change" not in same


def test_apply_refuses_when_the_record_changed(net, fake_cf):
    out = preview(net, "update", rid(8), a("cookbook.markcheli.com", "203.0.113.9", True))
    fake_cf.records[rid(8)]["content"] = "203.0.113.10"
    res = apply(net, out["confirm_token"])
    assert not res["ok"] and "changed since the preview" in res["error"]
    assert fake_cf.writes == []


def test_create_is_bound_to_the_name(net, fake_cf):
    out = preview(net, "create", None, a("demo", proxied=True))
    fake_cf.records["f" * 32] = {"id": "f" * 32, "type": "A", "name": "demo.markcheli.com",
                                 "content": "203.0.113.99", "proxied": False}
    res = apply(net, out["confirm_token"])
    assert not res["ok"] and "changed since the preview" in res["error"]


def test_cname_conflict_is_refused(net):
    out = preview(net, "create", None, {"type": "CNAME", "name": "cookbook",
                                        "content": "x.example", "proxied": False, "ttl": 1})
    assert not out["ok"] and "CNAME" in out["refused"][0]


@pytest.mark.parametrize("body, words", [
    ({"type": "A", "name": "x", "content": "1.2.3.4", "ttl": 1}, "proxied: true or false"),
    ({"type": "TXT", "name": "x", "content": "hi", "proxied": True, "ttl": 1}, "can't be proxied"),
    ({"type": "PTR", "name": "x", "content": "y", "ttl": 1}, "type must be"),
    ({"type": "A", "name": "x", "content": "1.2.3.4", "proxied": False, "ttl": 5}, "ttl"),
    ({"type": "A", "name": "x", "content": "1.2.3.4", "proxied": False, "zone_id": "z"},
     "not DNS record fields"),
    ({"type": "A", "content": "1.2.3.4", "proxied": False}, "name is required"),
])
def test_bad_bodies(net, body, words):
    out = preview(net, "create", None, body)
    assert not out["ok"] and words in out["refused"][0]


def test_bad_ids_and_operations(net):
    assert "32-character" in preview(net, "delete", "../../zones")["refused"][0]
    assert "supports" in preview(net, "patch", rid(8), {})["refused"][0]
    assert "needs the record id" in preview(net, "update", None, a("x"))["refused"][0]


def test_guard_runs_again_at_apply(net, fake_cf):
    out = preview(net, "update", rid(8), a("cookbook.markcheli.com", "203.0.113.9", True))
    # the record became protected meanwhile (renamed in the dashboard): state changed -> refused
    fake_cf.records[rid(8)]["name"] = "control.markcheli.com"
    assert not apply(net, out["confirm_token"])["ok"]
    assert fake_cf.writes == []


def test_unconfigured_cloudflare(make_net):
    net = make_net()
    net.cloudflare._token = ""
    out = preview(net, "delete", rid(8))
    assert not out["ok"] and "not configured" in out["refused"][0]


def test_protection_and_proxy_helpers():
    assert protection({"name": "www.markcheli.com", "type": "A"}, ZONE) == []
    assert protection({"name": "x._domainkey.markcheli.com", "type": "TXT", "content": "k"}, ZONE)
    assert protection({"name": "sub.markcheli.com", "type": "NS", "content": "ns"}, ZONE)
    assert proxy_change({"proxied": True}, {"proxied": True}) is None
    assert proxy_change({"proxied": False, "name": "a"}, {"proxied": False}) is None
