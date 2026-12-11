# 83rr control: sign-in and the action service

v2 adds four buttons per app — **sync**, **restart**, **rollback**,
**resume auto-sync** — behind a Google sign-in that only Mark's address passes.
The console itself stays read-only; one small separate service does the writes.

```
browser ─▶ edge (server.ops, LAN only) ─▶ control-page pod (backend, read-only SA)
                                             │  session cookie + CSRF checked
                                             │  request signed: HMAC(user, method, path, body, ts, nonce)
                                             ▼
                                           control-actions pod (this folder; own SA)
                                             ├─ NetworkPolicy: only the control-page pod, :8001
                                             ├─ checks signature, 60 s window, nonce never seen, email allowed
                                             ├─ allowlist / protected list
                                             ├─ patches Application (argocd) or Deployment (app namespace)
                                             ├─ health gate: watches until Healthy or 300 s
                                             └─ audit log: SQLite on PVC control-actions-data
```

Image `ghcr.io/mcheli/83rr-control-actions`, built from this folder by the same
CI workflow (lint, tests, image smoke test; published from `main` only).
Manifests: the private GitOps repo's `apps/control-actions/` (Argo CD app `control-actions`, namespace
`control-page`) and the console's own `apps/control-page/`.

## Verbs

| Verb | What it does | Health gate |
|---|---|---|
| `sync` | Argo CD sync of the app's current target: sets the Application's `operation` field (what `argocd app sync` does), initiator `83rr-control:<email>`, the reason as operation info | operation Succeeded and app Healthy |
| `restart` | rollout restart of every Deployment in the app (`kubectl.kubernetes.io/restartedAt` pod-template annotation) | every rollout complete and app Healthy |
| `rollback` (`revision_id`) | Argo CD's own rollback: first pauses auto-sync (`spec.syncPolicy.automated.enabled: false`, else it would sync straight back), then syncs to the history entry's revision **and source**. The app is then **pinned**: OutOfSync, auto-sync off, until `resume_autosync` | operation Succeeded and app Healthy |
| `resume_autosync` | removes `enabled: false`, so auto-sync (and Image Updater's latest digest) apply again | Synced and Healthy |

Requests return `pending` with an `audit_id` at once; the outcome (`ok` or
`error` with the reason, e.g. a timeout with the last sync/health seen) lands
in the audit row. One action per app at a time; an app with an Argo CD
operation already running is refused (409).

**Image Updater apps.** Image Updater (write-back `argocd`) writes the digest
into `spec.source.kustomize.images`, and Argo CD records that source in each
history entry. Rolling back to an entry therefore deploys the image that entry
had; an entry without an override deploys the digest pinned in git at that
revision. While pinned, Image Updater may still write a newer digest into the
spec, but nothing syncs it until auto-sync resumes. Tested on tasks-demo
(below): rollback to an entry with an older `ghcr.io/mcheli/tasks` digest ran
that digest; resume brought the current one back.

**The root app doesn't undo a pause.** `root` (selfHeal) manages the child
Applications from git, but git never sets `automated.enabled`, so a live
`enabled: false` is not a diff (checked: root stayed Synced with the field set).
If git ever sets `enabled`, add it to root's `ignoreDifferences`.

## Allowlist

Explicit, in `CONTROL_ACTIONS_ALLOWLIST` (homelab-k8s
`apps/control-actions/deployment.yaml`, mirrored by the Roles in `rbac.yaml`):
Mark's own apps and the demos — cookbook, cookbook-demo, daily-report,
energy-monitor, flask-api, homelab-mcp, house-transcriber, knowledge,
personal-website, server-site, tallied, tallied-demo, tasks, tasks-demo.

Protected (refused even if listed; shown with `protected: true` and no
actions): the built-in list in `app/config.py` — root, argocd, kube-system,
cloudnative-pg, cert-manager, edge, registry, prometheus, grafana,
node-exporter, kube-state-metrics, fluent-bit, opensearch,
opensearch-dashboards, uptime-kuma, ntfy, control-page, control-actions — plus
`CONTROL_ACTIONS_PROTECTED` (asa, minecraft, plex, seafile, openclaw,
basic-memory, obsidian-sync, deptrack). The backend marks every other Argo CD
app protected in the catalog too.

Adding an app: add it to the allowlist **and** add a Role/RoleBinding with its
Deployment names in `rbac.yaml` and its name in the argocd Role. A new
Deployment inside an allowlisted app needs its name in that app's Role. A
StatefulSet would need a rule there and in `admission-policy.yaml` (none of the
allowlisted apps has one).

## Action service scope

ServiceAccount `control-page/control-actions`:

- `argocd`: `get`, `patch` on `applications`, resourceNames = the allowlist.
- each allowlisted namespace: `get`, `patch` on `deployments`, resourceNames =
  that app's Deployments.
- Nothing else: no list/watch, no create/delete, no Secrets, no exec.

RBAC can't say *which fields* a patch touches, so two
ValidatingAdmissionPolicies (`admission-policy.yaml`, matched only for this
ServiceAccount, failurePolicy Fail) pin them: on Applications only `operation`
and `spec.syncPolicy.automated.enabled` may change (source, destination,
project, the rest of syncPolicy, metadata, status must be identical); on
Deployments only the pod-template `restartedAt` annotation.

Proof, 2026-12-08 on the cluster (`kubectl auth can-i ... --as=system:serviceaccount:control-page:control-actions`):

```
get applications/tasks-demo -n argocd             yes
patch applications/tasks-demo -n argocd           yes
patch applications/tasks -n argocd                yes
patch applications/edge -n argocd                 no
patch applications/argocd -n argocd               no
patch applications/root -n argocd                 no
patch applications/control-page -n argocd         no
patch applications/control-actions -n argocd      no
list applications -n argocd                       no
create applications -n argocd                     no
delete applications/tasks-demo -n argocd          no
patch deployments/tasks-demo -n tasks-demo        yes
get deployments/tasks-demo -n tasks-demo          yes
patch deployments/tasks-demo-other -n tasks-demo  no
delete deployments/tasks-demo -n tasks-demo       no
patch deployments/nginx -n edge                   no
patch deployments/control-page -n control-page    no
patch deployments/control-actions -n control-page no
patch deployments/argocd-server -n argocd         no
patch statefulsets -n tasks-demo                  no
get secrets -n control-page                       no
get secrets -A                                    no
list secrets -A                                   no
get configmaps -n argocd                          no
create pods/exec -n tasks-demo                    no
create pods -n tasks-demo                         no
delete pods -n tasks-demo                         no
create deployments -n tasks-demo                  no
patch services -n tasks-demo                      no
create rolebindings -n tasks-demo                 no
* * -A                                            no
```

Admission policies, as the same ServiceAccount with `--dry-run=server`:
pause auto-sync and set `operation` allowed; change source path, destination,
project, prune, syncOptions, finalizers, labels denied; Deployment
`restartedAt` allowed; any other template annotation, replicas, paused, image
denied.

## Request signing

`app/signing.py` (byte-identical copy in `backend/app/signing.py`; CI checks).
Headers `X-Control-User`, `X-Control-Timestamp`, `X-Control-Nonce`,
`X-Control-Signature` = hex HMAC-SHA256 over

```
83rr-control-v1\n<ts>\n<nonce>\n<METHOD>\n<path>\n<user>\n<sha256(body)>
```

so the signature binds the user, the app and verb (path), the parameters and
reason (body), and the time. The service refuses (401, audited as
`unverified`) a missing or wrong signature, a timestamp more than 60 s off, an
email not in `CONTROL_ACTIONS_ALLOWED_EMAILS`, or a nonce it has seen before
(kept in SQLite, so a restart doesn't reopen the window). The query string
(`limit` on the audit list) is not signed; it only reads.

## Audit log

Table `audit` in `/data/audit.db`: id, at, user, app, action, params
(revision_id), reason, result (`pending` → `ok`/`error`, or `refused`),
detail, finished_at. Every action request and every refused request is
written; successful catalog/audit reads are not. The backend shows it at
`GET /api/audit` (session required). Rows are never deleted.

## Alert triage (audit-only)

Tables `triage` (one current record per alert incident: status, note,
set_by, via, set_at, audit_id, title, source, alert_ids) and `triage_history`
(every change) in the same `/data/audit.db`. The control page groups ntfy
alerts into incidents and sends changes here, so every review is audited like
an action; nothing in the cluster is touched and the ServiceAccount is
unchanged.

| Endpoint | |
|---|---|
| `POST /v1/triage/{incident_id}` | body `{status, note, via, reason, title, source, alert_ids}`; status `open`/`investigating`/`resolved`/`ignored`, note ≤ 1,000 characters and required for resolved/ignored. One transaction writes the audit row (app `alerts`, action `alert-triage`, params `{incident_id, status, from_status, title, source}`, result `ok`, detail `from → to: title`), the record and its history row → `{audit_id, status, detail, record}`. Refusals: 400 + a `refused` audit row |
| `GET /v1/triage?since=` | `{records: [... with history, newest change first]}` |
| `GET /v1/triage/{incident_id}` | one record, 404 if never triaged |

Writes need an allowed email like every action. The two GETs also accept the
page's own signature as user `control-page`, so the page can show triage on its
sign-in-free read view; that identity can't write, read the audit log or act.

## Network: UniFi and Cloudflare (`app/net/`)

The service also holds the UniFi API key and the Cloudflare token (optional
Secrets `control-actions-unifi`, `control-actions-cloudflare`, plus
`control-actions-ntfy` for the applied-change push), so it does both the reads
and the guarded writes; the backend only signs and forwards. Design, guards and
tests: the main README, "Network: UniFi and Cloudflare".

| Endpoint | |
|---|---|
| `GET /v1/net/status` | `{unifi, cloudflare, ntfy: configured \| not configured, writes_per_hour}`; also for the page (`control-page`) |
| `GET /v1/net/{unifi\|cloudflare}/read/{view}?…` | redacted reads. UniFi views: summary, overview, devices, device, pending_devices, clients, client, networks, wifi, firewall_zones, firewall_policies, acl_rules, dns_policies, traffic_lists, wans, vpn; Cloudflare: summary, zones, dns_records, settings, analytics, security_overview, security_events, security_rules, traffic, front_door (see docs/cloudflare-security.md). The page may read only the two `summary` views and `cloudflare/front_door`. 503 when not configured |
| `POST /v1/net/{provider}/preview` | UniFi body `{resource, operation, id?, body?, allow_wifi_disconnect?, reason?}`, Cloudflare `{operation, id?, body?, zone?, allow_protected?, reason?}` → `{ok, summary, diff, confirm_token?, refused?, would_break?, proxy_change?, would_disconnect?, audit_id}`; audited (`<provider>-preview`, ok or refused) |
| `POST /v1/net/{provider}/apply` | `{confirm_token, reason?}` → `{ok, audit_id, summary, result}` (200) or `{ok: false, error}` (409); audited (`<provider>-apply`: refused, or pending → ok/error) and pushed to ntfy |

| Variable | Default |
|---|---|
| `UNIFI_API_KEY` | empty → UniFi "not configured" |
| `UNIFI_BASE_URL` | `https://192.168.1.108/proxy/network/integration` |
| `UNIFI_CA_FILE` | `app/net/unifi_gateway.pem` (the pinned gateway certificate) |
| `UNIFI_SITE_ID` | the only site, or `default` |
| `UNIFI_PORT_MAP` | `<switch mac or id>=<port>,…;…` the ports protected hosts use (narrows the power-cycle guard) |
| `CLOUDFLARE_API_TOKEN` | empty → Cloudflare "not configured" |
| `NET_WRITES_PER_HOUR` / `NET_PREVIEWS_PER_HOUR` | `10` / `60` per provider |
| `NTFY_URL` / `NTFY_TOPIC` / `NTFY_PUBLISH_TOKEN` | `http://ntfy.ntfy.svc.cluster.local` / `homelab` / empty (no push) |

## Sign-in (backend)

`backend/app/auth.py`, `backend/app/actions_api.py`; registered in `main.py`.

- Google OAuth 2.0 / OIDC authorization code with PKCE (S256), `state` and
  `nonce` (in a signed, HttpOnly, 10-minute cookie scoped to `/auth`).
- The ID token is verified: RS256 against Google's JWKS, issuer, audience,
  expiry, `email_verified`, nonce; then the email against
  `CONTROL_ALLOWED_EMAILS` (Mark's address only).
- Session: signed cookie `cp_session` (HMAC-SHA256 with
  `CONTROL_SESSION_SECRET`), HttpOnly, Secure, SameSite=Lax, Path=/,
  host-only, persistent (Max-Age and Expires) for 30 days, re-checked against
  the allowlist on every request. Sliding: `/api/me` (loaded on every page
  open, polled every minute) re-issues it with a fresh 30 days once it is a
  day old, never past 90 days after the Google sign-in
  (`CONTROL_SESSION_TTL`, `CONTROL_SESSION_RENEW_AFTER`,
  `CONTROL_SESSION_MAX_AGE`, in seconds). The persistent cookie is what keeps
  an iPhone signed in after Safari or a home-screen web app is closed. It
  carries a random CSRF token, kept across renewals; every POST must send it
  as `X-CSRF-Token` (403 otherwise). Rotating `CONTROL_SESSION_SECRET` signs
  everyone out.
- Sign-in is a same-window link to `/auth/login` (no popup or new tab), and
  the state/nonce/PKCE verifier ride in the signed `cp_oauth` cookie, so
  Google's redirect comes back into the window, or iOS home-screen web app,
  that started it. Keep it that way (`test_login_is_same_window_navigation`).
- Return path: the links are `/auth/login?next=<current route>` (`useLoginHref()`).
  `next` rides in the signed `cp_oauth` cookie (never sent to Google) and the
  callback redirects there. `safe_next()` accepts only a same-origin path:
  printable ASCII, one leading `/`, no `//`, no backslash, no scheme or host
  once parsed, nothing under `/auth/`. Anything else becomes `/`. It is
  checked at login and again at the callback.
- Every sign-in error or refusal is a plain HTML page (no JS) with **Try
  again** (`/auth/login?next=…`) and **Back to the page** (the same `next`).
  The iOS home-screen app has no browser chrome, so the page itself is the way
  back. It shows the same message text as before and nothing more.
- The MCP connector's Google sign-ins return to the same `/auth/callback`;
  mcp_oauth handles those first and never touches `cp_session`/`cp_oauth`.
- Secure cookies need HTTPS: sign in at `https://server.ops.markcheli.com` (the
  NodePort fallback on plain HTTP can read but not sign in).
- Read-only endpoints stay open on the LAN as in v1. `/api/actions/*` and
  `/api/audit` answer 401 without a session.

| Endpoint | |
|---|---|
| `GET /auth/login` | redirect to Google |
| `GET /auth/callback` | Google's redirect; sets the session, back to `/` |
| `POST /auth/logout` | clears the session (CSRF header when signed in) |
| `GET /api/me` | `{signed_in, email, name, picture, csrf_token, configured}` |
| `GET /api/actions/catalog` | `{apps: {NAME: {actions, revisions:[{id, revision, image, deployed_at}], autosync, protected, pinned?, sync?, health?, busy?}}}` |
| `POST /api/actions/{app}/{action}` | body `{revision_id?, reason?}`, header `X-CSRF-Token` → `{audit_id, status: ok/error/pending, detail}` (HTTP 202 when pending) |
| `GET /api/audit?limit=` | `[{id, at, user, app, action, params, result, detail, finished_at}]` |

**OAuth client**: the web client the Tasks, Cookbook and Knowledge apps share, with
`https://server.ops.markcheli.com/auth/callback` added as an authorized
redirect URI on 2026-12-07. No JavaScript origin is needed.

## Secrets (never in git)

Both in namespace `control-page`, created on the server:

- `control-actions-signing`: `CONTROL_ACTIONS_SIGNING_SECRET` (random 32 bytes
  hex), read by both pods.
- `control-page-auth`: `CONTROL_GOOGLE_CLIENT_ID` / `CONTROL_GOOGLE_CLIENT_SECRET`
  (from `TASKS_GOOGLE_CLIENT_ID/_SECRET` in `~/83rr-poweredge/.env`),
  `CONTROL_ALLOWED_EMAILS`, `CONTROL_SESSION_SECRET` (random). The action
  service reads only `CONTROL_ALLOWED_EMAILS` from it.

```bash
umask 077; f=$(mktemp)
printf 'CONTROL_ACTIONS_SIGNING_SECRET=%s\n' "$(openssl rand -hex 32)" > "$f"
kubectl -n control-page create secret generic control-actions-signing --from-env-file="$f"; rm -f "$f"
# control-page-auth the same way, with the four keys above.
```

Rotating the signing secret: recreate it, then restart both Deployments.

## Tests

- Unit (CI): `actions/tests` — signing (binds path/body/user/method, window),
  allowlist/protected, each verb's patches, rollback's pause + history source,
  health gate success/timeout, refusals, HTTP 401/replay. `backend/tests/test_auth.py`
  — PKCE/state/nonce, ID-token checks (wrong key, audience, issuer, expiry,
  unverified email, other address), session/CSRF, 401 on actions without a
  session, signed forwarding.
- In the cluster, 2026-12-08, against tasks-demo through a port-forward with
  signed requests: unsigned, stale, forged, non-allowed email, signature for
  another app, replayed → 401; control-page, control-actions, argocd, edge,
  ntfy, plex → 403; sync → ok in 10 s; restart → ok in 20 s; rollback to an
  entry with the older tasks digest → that digest running, app OutOfSync with
  auto-sync off, still pinned 3 minutes later (Image Updater and root left it);
  resume_autosync → current digest back, Synced/Healthy in 15 s. A throwaway
  pod in the namespace could not connect to the service.

## Run locally

```bash
cd actions          # its own uv project (pyproject.toml + uv.lock); `make setup` at the root does all of it
uv sync --frozen
uv run pytest -q && uv run ruff check .
CONTROL_ACTIONS_SIGNING_SECRET=dev CONTROL_ACTIONS_ALLOWED_EMAILS=me@example.com \
  CONTROL_ACTIONS_DB=/tmp/audit.db uv run uvicorn app.main:create_app --factory --port 8001
```
