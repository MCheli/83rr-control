"""Cloudflare security and traffic views against the fake API: read-only, degrade to
available=false with the missing permission, and respect the GraphQL plan limits."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from app import signing
from app.net.cloudflare_security import mask_expression, spans

NOW = datetime(2026, 12, 11, 11, 0, tzinfo=UTC)


@pytest.fixture
def cf(net, fake_cf):
    net.cf_security.now = lambda: NOW
    fake_cf.can_read_analytics = True
    return net


def read(net, view, **params):
    return net.read("cloudflare", view, {k: str(v) for k, v in params.items()})


# ---- not permitted ------------------------------------------------------------


@pytest.mark.parametrize("view", ["security_overview", "security_events", "traffic",
                                  "front_door"])
def test_analytics_views_say_which_permission_is_missing_http_403(net, fake_cf, view):
    out = read(net, view)
    assert out["available"] is False and out["needs"] == "Analytics Read"
    assert fake_cf.writes == []


@pytest.mark.parametrize("view", ["security_overview", "security_events", "traffic",
                                  "front_door"])
def test_analytics_views_graphql_authz_error(cf, fake_cf, view):
    fake_cf.gql_error = {"message": "not authorized: token lacks zone.analytics.read",
                         "extensions": {"code": "authz"}}
    out = read(cf, view)
    assert out["available"] is False and out["needs"] == "Analytics Read"
    assert "zone.analytics.read" in out["error"]


def test_rules_mark_each_missing_permission(net, fake_cf):
    out = read(net, "security_rules")
    for key in ("custom", "managed", "rate_limit"):
        assert out[key] == {"available": False, "needs": "Zone WAF Read",
                            "error": out[key]["error"], "phase": out[key]["phase"]}
    assert out["ip_access_rules"]["needs"] == "Firewall Services Read"
    assert out["bots"]["needs"] == "Bot Management Read"
    assert out["settings"]["needs"] == "Zone Settings Read"
    assert out["missing_permissions"] == ["Bot Management Read", "Firewall Services Read",
                                          "Zone Settings Read", "Zone WAF Read"]
    assert fake_cf.writes == []


# ---- with permission ------------------------------------------------------------


def test_security_overview(cf, fake_cf):
    out = read(cf, "security_overview")
    assert out["available"] is True and out["window"] == "24h"
    assert out["events"] == 50 and out["stopped"] == 42  # block + managed_challenge
    assert out["requests"] == 100 and out["stopped_share"] == 0.42
    assert {a["action"]: a["stopped"] for a in out["by_action"]} == {
        "block": True, "managed_challenge": True, "skip": False, "log": False}
    assert out["by_source"][0] == {"source": "firewallManaged", "label": "Managed rules (WAF)",
                                   "count": 25}
    assert [s["label"] for s in out["by_source"]][-1] == "IP access rules"
    assert out["top_countries"][0] == {"country": "CN", "count": 20}
    assert out["top_paths"][0]["path"] == "/wp-login.php"
    assert out["top_asns"][0] == {"asn": "4134", "name": "CHINANET", "count": 14}
    assert out["top_hosts"][0]["host"] == "markcheli.com"
    assert "window_note" not in out
    # one settings query, one span for 24h, one totals query; nothing written
    assert len(fake_cf.gql_queries) == 3 and fake_cf.writes == []


def test_overview_splits_long_windows_by_max_duration(cf, fake_cf):
    out = read(cf, "security_overview", window="7d")
    assert out["events"] == 7 * 50  # seven one-day spans, merged
    assert out["period"] == {"from": "2026-12-04T11:00:00Z", "to": "2026-12-11T11:00:00Z"}
    spans_q = [q for q in fake_cf.gql_queries if "by_action:" in q]
    assert len(spans_q) == 7
    assert 'datetime_geq: "2026-12-10T11:00:00Z"' in spans_q[0]


def test_overview_respects_not_older_than(cf, fake_cf):
    fake_cf.gql_limits["firewallEventsAdaptiveGroups"]["notOlderThan"] = 3 * 86400
    out = read(cf, "security_overview", window="30d")
    assert out["events"] == 3 * 50
    assert "3 day(s)" in out["window_note"] and "30 day(s)" in out["window_note"]
    assert out["period"]["from"] == "2026-12-08T11:00:00Z"


def test_overview_never_goes_past_31_days_or_31_spans(cf, fake_cf):
    fake_cf.gql_limits["firewallEventsAdaptiveGroups"]["maxDuration"] = 3600
    out = read(cf, "security_overview", window="7d")
    assert len([q for q in fake_cf.gql_queries if "by_action:" in q]) == 31
    assert "query limit" in out["window_note"]


def test_dataset_not_on_plan_is_a_plan_limit(cf, fake_cf):
    fake_cf.gql_limits["firewallEventsAdaptiveGroups"]["enabled"] = False
    out = read(cf, "security_overview")
    assert out["available"] is False and out["limit"] is True and "plan" in out["error"]


def test_graphql_limit_error_is_reported_as_plan_limit(cf, fake_cf):
    fake_cf.gql_error = {"message": "cannot request data older than 259200s",
                         "extensions": {"code": "bad_request"}}
    out = read(cf, "traffic", window="30d")
    assert out["available"] is False and out["limit"] is True
    assert "older than" in out["error"]


def test_bad_window(cf):
    from app.net.cloudflare import CloudflareError
    with pytest.raises(CloudflareError, match="window must be"):
        read(cf, "traffic", window="1y")


def test_security_events_filters_limit_and_truncation(cf, fake_cf):
    out = read(cf, "security_events", action="block", source="firewallCustom",
               host="MarkCheli.com", country="cn", path="wp-", limit=10)
    assert out["available"] is True and out["count"] == 10
    e = out["events"][0]
    assert e["client_ip"] == "198.51.100.23" and e["rule_id"] == "r" * 32
    assert e["description"] == "Block wp probes" and e["source_label"] == "Custom rules"
    assert e["asn_name"] == "CHINANET" and e["country"] == "CN"
    assert len(e["query"]) == 120 and len(e["user_agent"]) == 160
    q = [q for q in fake_cf.gql_queries if "firewallEventsAdaptive(" in q][0]
    for frag in ('action: "block"', 'source: "firewallCustom"',
                 'clientRequestHTTPHost: "markcheli.com"', 'clientCountryName: "CN"',
                 'clientRequestPath_like: "%wp-%"', "orderBy: [datetime_DESC]", "limit: 10"):
        assert frag in q


def test_security_events_limit_is_capped_and_walks_spans(cf, fake_cf):
    fake_cf.fw_events = fake_cf.fw_events * 5  # 150 events, served 1 span at a time
    out = read(cf, "security_events", window="7d", limit=500)
    assert out["count"] == 100
    q = [q for q in fake_cf.gql_queries if "firewallEventsAdaptive(" in q]
    assert "limit: 100" in q[0] and len(q) == 1


def test_security_events_filter_values_are_quoted(cf, fake_cf):
    read(cf, "security_events", path='x") { evil }')
    q = [q for q in fake_cf.gql_queries if "firewallEventsAdaptive(" in q][0]
    assert 'clientRequestPath_like: "%x\\") { evil }%"' in q


def test_traffic(cf, fake_cf):
    out = read(cf, "traffic")
    assert out["available"] is True and out["granularity"] == "hour"
    assert out["requests"] == 100 and out["cached_share"] == 0.1
    assert out["bytes"] == 5000 and out["page_views"] == 40
    assert out["status_classes"] == {"2xx": 80, "4xx": 15, "5xx": 5}
    assert out["top_countries"][0] == {"country": "US", "requests": 70, "threats": 0,
                                       "bytes": 3500}
    assert out["countries"] == 3
    assert out["unique_visitors_by_day"] == [{"date": "2026-12-09", "uniques": 7}]
    assert out["top_hosts"][0] == {"host": "markcheli.com", "requests": 60, "bytes": 3000}
    host_q = [q for q in fake_cf.gql_queries if "httpRequestsAdaptiveGroups(" in q][0]
    assert 'requestSource: "eyeball"' in host_q
    week = read(cf, "traffic", window="7d")
    assert week["granularity"] == "day"


def test_traffic_hosts_window_cut_to_plan(cf, fake_cf):
    fake_cf.gql_limits["httpRequestsAdaptiveGroups"]["notOlderThan"] = 86400
    out = read(cf, "traffic", window="7d")
    assert out["top_hosts"][0]["requests"] == 60  # only one day queried
    assert "1 day(s)" in out["hosts_note"]


def test_rules_when_permitted(cf, fake_cf):
    fake_cf.can_read_waf = fake_cf.can_read_firewall = fake_cf.can_read_bots = True
    fake_cf.can_read_settings = True
    out = read(cf, "security_rules")
    assert "missing_permissions" not in out
    custom = out["custom"]
    assert custom["configured"] is True and custom["enabled_rules"] == 2
    assert custom["rules"][0]["action"] == "block"
    # a shared secret compared against a header never leaves the action service
    assert "s3cr3t" not in str(out)
    assert custom["rules"][1]["expression"].endswith('eq "[redacted]")')
    assert custom["rules"][1]["skips"] == {"products": ["bic"]}
    managed = out["managed"]["rules"][0]["managed_ruleset"]
    assert managed["name"] == "Cloudflare Managed Ruleset"
    assert managed["sensitivity"] == "medium" and managed["category_overrides"] == 1
    assert out["rate_limit"] == {"available": True, "phase": "http_ratelimit",
                                 "configured": False}
    assert out["ip_access_rules"]["by_mode"] == {"block": 1}
    assert out["bots"]["bot_fight_mode"] is True
    s = out["settings"]
    assert s["security_level"] == "medium" and s["under_attack_mode"] is False
    assert s["privacy_pass_support"] == "on"  # not swallowed by the secret redactor
    assert fake_cf.writes == []


def test_front_door_is_aggregates_only(cf, fake_cf):
    out = read(cf, "front_door")
    assert out["available"] is True and out["requests"] == 100 and out["stopped"] == 42
    assert out["stopped_share"] == 0.42 and out["cached_share"] == 0.1
    assert out["reasons"][0] == {"label": "Managed rules (WAF)", "count": 25}
    assert out["countries"][0]["country"] == "US" and out["country_count"] == 3
    text = str(out)
    for leak in ("198.51.100", "wp-login", "Mozilla", "CHINANET"):
        assert leak not in text


def test_mask_expression_and_spans():
    assert mask_expression('http.cookie contains "abc"') == 'http.cookie contains "[redacted]"'
    assert mask_expression('ip.src in {1.2.3.4}') == 'ip.src in {1.2.3.4}'
    assert mask_expression(None) is None
    parts, note = spans(86400, {"maxDuration": 86400, "notOlderThan": 2678400}, NOW)
    assert len(parts) == 1 and note is None
    parts, note = spans(30 * 86400, {"maxDuration": 7 * 86400, "notOlderThan": 99 * 86400},
                        NOW)
    assert len(parts) == 5 and note is None  # 7+7+7+7+2 days, capped at 31 days back anyway


# ---- through the HTTP API -----------------------------------------------------------


def test_page_may_read_front_door_but_not_events(net, audit, fake_cf):
    from test_actions import SECRET, USER, FakeKube

    from app.config import Settings
    from app.engine import Engine
    from app.main import create_app

    settings = Settings(signing_secret=SECRET, allowed_emails=(USER,), db_path=":memory:")
    engine = Engine(settings, FakeKube(), audit, sleep=lambda s: None, spawn=lambda fn: fn())
    client = TestClient(create_app(settings, engine, audit, net))

    def get(path, user):
        return client.get(path, headers=signing.sign(SECRET, "GET", path, user, b""))

    r = get("/v1/net/cloudflare/read/front_door", "control-page")
    assert r.status_code == 200 and r.json()["needs"] == "Analytics Read"
    for view in ("security_events", "security_overview", "security_rules", "traffic"):
        assert get(f"/v1/net/cloudflare/read/{view}", "control-page").status_code == 401
    r = get("/v1/net/cloudflare/read/security_rules", USER)
    assert r.status_code == 200 and "Zone WAF Read" in r.json()["missing_permissions"]
    assert fake_cf.writes == []


def test_rules_page_through_rulesets_and_access_rules(cf, fake_cf):
    """Cloudflare refuses per_page > 50 on the rulesets list and pages it by cursor;
    IP access rules page by number with only total_count."""
    fake_cf.can_read_waf = fake_cf.can_read_firewall = fake_cf.can_read_bots = True
    fake_cf.can_read_settings = True
    fake_cf.rulesets = [{"id": f"{i:032x}", "name": f"ruleset {i}", "kind": "custom"}
                        for i in range(120)] + fake_cf.rulesets
    fake_cf.access_rules = [dict(fake_cf.access_rules[0], id=f"{i:032x}")
                            for i in range(75)]
    out = read(cf, "security_rules")
    assert "missing_permissions" not in out
    managed = out["managed"]["rules"][0]["managed_ruleset"]
    assert managed["name"] == "Cloudflare Managed Ruleset"  # found on the third page
    assert out["ip_access_rules"]["total"] == 75
    lists = [c for c in fake_cf.calls if c[1].endswith(("/rulesets", "/access_rules/rules"))]
    assert len([c for c in lists if c[1].endswith("/rulesets")]) == 3
    assert len([c for c in lists if c[1].endswith("/access_rules/rules")]) == 2
