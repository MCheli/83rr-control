# Cloudflare security and traffic

Everything from the internet reaches Cloudflare before it reaches the R630. These
read-only tools show what Cloudflare stops there, which protections are switched
on and where requests come from. Nothing here writes to Cloudflare.

Same design as the other network tools: the action service (`control-actions`)
holds the token (Secret `control-actions-cloudflare`, from the 1Password
Agents item "Cloudflare DNS token (83rr control)") and does every read; the
backend's connector tools sign the caller's request and forward it; the page
reads only the small `front_door` view. Code: `actions/app/net/cloudflare_security.py`,
tools in `backend/app/mcp_net.py`, panel `frontend/app/components/FrontDoorPanel.vue`.

## Tools

| Tool | What it returns | Token permission |
|---|---|---|
| `cloudflare_security_overview(window=24h\|7d\|30d)` | security events in total, by action (block, managed_challenge, js_challenge, challenge, skip, log…) and by source (managed rules, custom rules, rate limiting, Bot Fight Mode, browser integrity check, security level, IP access rules…), top countries, paths, ASNs and hosts, all requests in the window, and `stopped_share` (blocked or challenged ÷ all requests) | Analytics Read |
| `cloudflare_security_events(window, action, source, host, country, path, limit≤100)` | recent events newest first: time, action, source, rule id and description, host, method, path, query and user agent (truncated), country, ASN and name, client IP, ray id | Analytics Read |
| `cloudflare_security_rules()` | custom rules (`http_request_firewall_custom`), managed rulesets with sensitivity and overrides (`http_request_firewall_managed`), rate-limit rules (`http_ratelimit`) | Zone WAF Read |
| | IP access rules | Firewall Services Read |
| | Bot Fight Mode / Super Bot Fight Mode | Bot Management Read |
| | security level, Under Attack mode, browser integrity check, challenge passage, SSL/TLS, HSTS | Zone Settings Read (already granted) |
| `cloudflare_traffic(window)` | requests, cached share, bandwidth, threats, page views, unique visitors per day, status-code classes, top countries, top hosts | Analytics Read |
| page panel **Front door** (`/api/cloudflare/front-door`) | last 24 hours: requests vs. stopped, top block reasons, countries (aggregates only) | Analytics Read |

The permission names are the ones on Cloudflare's dashboard (My Profile → API
Tokens → edit the token → Permissions, all **Zone**-level, scoped to
markcheli.com). Until a permission is added, each part answers
`{"available": false, "needs": "<permission>", "error": "…"}`;
`cloudflare_security_rules` also lists every missing one in
`missing_permissions`. Nothing needs redeploying after a permission is added:
the next call uses it.

To light everything up, add to the existing token (Zone Read, DNS Read/Edit and
Zone Settings Read stay as they are):

- Zone → **Analytics** → Read
- Zone → **Zone WAF** → Read
- Zone → **Firewall Services** → Read
- Zone → **Bot Management** → Read

## Limits and privacy

- GraphQL datasets have per-plan limits. Each call first reads the zone's
  `settings` node (`maxDuration`, `notOlderThan`, `maxPageSize`, `enabled` per
  dataset), splits the window into spans no longer than `maxDuration`, never
  goes further back than `notOlderThan` or 31 days, and adds `window_note` when
  the answer covers less than was asked. A dataset the plan lacks, or a limit
  error from Cloudflare, answers `available: false, limit: true`.
- Totals, countries, status codes and unique visitors come from the hourly
  (24h) or daily (7d, 30d) rollups; top hosts from `httpRequestsAdaptiveGroups`
  (eyeball traffic). Unique visitors are per day (Cloudflare counts unique IPs
  per day; days don't add up).
- "Stopped" means blocked, challenged (managed, JS or interactive) or connection
  closed by Cloudflare: those requests never reached the origin.
- Client IPs appear only in `cloudflare_security_events` (connector, signed-in
  callers). The page's `front_door` view has counts only: no IPs, paths, ASNs or
  user agents. String literals compared against headers, cookies or query
  arguments in rule expressions are replaced with `[redacted]`.
- Tests: `actions/tests/test_cloudflare_security.py` (fake GraphQL and REST:
  every not-permitted path, span splitting, retention cut, plan limit errors,
  filters, truncation, redaction, page access), `backend/tests/test_mcp.py`,
  `backend/tests/test_network.py`, `frontend/tests/frontDoor.test.ts`.
