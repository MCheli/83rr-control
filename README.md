# 83rr control

One LAN-only page that shows what runs on the R630 homelab server
(83rr-poweredge, 192.168.1.179, k3s + Argo CD) and how healthy it is.
**Read-only:** v1 has no buttons that change anything.

Live at **http://192.168.1.179:30220** (LAN only; the router forwards no port
in the NodePort range). Deployed from
[MCheli/homelab-k8s](https://github.com/MCheli/homelab-k8s) `apps/control-page/`.

![screenshot](docs/screenshot.png)

## What the page shows

- **Summary tiles**: apps synced / out of sync, healthy / degraded, alerts in
  the last 24 h (high priority = ntfy priority 4-5), pods restarting (in a
  crash or pull loop, or restarted in the last hour) and not ready, node CPU,
  memory and the fullest of `/`, `/data`, `/storage`.
- **Apps**: every Argo CD Application with sync, health, image tag, last
  deploy, pods ready and restarts. Click a row for its pods (status, restarts,
  age, CPU/memory, owner), the last sync operation and its deploy history.
- **Deploys**: every app's Argo CD history merged into one timeline, newest
  first (revision, the image Image Updater set, who started it).
- **Recent alerts**: the ntfy topic `homelab` for the last 72 h (everything
  that reached Mark's phone: Grafana, OpenSearch monitors, Uptime Kuma, cron,
  Dependency-Track, the UPS).
- **Host**: CPU, memory, disks, load, uptime, UPS, RAID (md), ECC (EDAC)
  errors, node conditions, top pods by memory and recent Warning events.
- **Links** to Argo CD, Grafana, Prometheus, OpenSearch Dashboards, Uptime
  Kuma, Dependency-Track and ntfy.

The page refreshes every 30 s; the backend caches each source about 20 s.

## Architecture

```
browser ──▶ NodePort 30220 ──▶ control-page pod (FastAPI, uvicorn, uid 10001, read-only root fs)
                                 ├─ Kubernetes API  (ServiceAccount control-page: get/list/watch only)
                                 │    applications.argoproj.io, pods, nodes, events
                                 ├─ Prometheus       http://prometheus.prometheus.svc:9090 (no auth)
                                 └─ ntfy             http://ntfy.ntfy.svc/homelab/json?poll=1&since=72h
                                                      (read-only user claude-reader, token from a Secret)
```

- `backend/app/sources.py`: one reader per source; raises on failure.
- `backend/app/cache.py`: per-source TTL cache. A failing source becomes
  `"available": false` with the error (or the last good data marked
  `"stale": true`); it never takes the page down.
- `backend/app/views.py`: pure transforms from raw JSON to API payloads.
- `backend/app/dashboard.py`: combines them; `backend/app/main.py`: routes,
  and serves the generated Nuxt site.
- `frontend/`: Nuxt 3, `ssr: false`, `nuxt generate` → `.output/public`,
  copied into the image as `/app/static`.

One container image, `ghcr.io/mcheli/83rr-control`, published by GitHub
Actions only after the backend tests, the frontend build check and an image
smoke test pass on `main`. Argo CD Image Updater follows the digest behind
`:latest`, so a merge here rolls out within a few minutes.

### Data sources

| Source | What | How |
|---|---|---|
| Argo CD | per-app sync, health, revision, operation state, images (`status.summary.images`), history | Application CRDs through the Kubernetes API (no Argo CD API, no Argo CD config change) |
| Kubernetes | pods (phase, ready, restarts, age, image, owner), node conditions/capacity, Warning events | Kubernetes API |
| Prometheus | node CPU/memory/filesystems/load/uptime (node-exporter), UPS (`homelab_ups_*` textfile metrics), RAID (`node_md_*`), EDAC; per-pod CPU/memory from cAdvisor's pod cgroups, matched to pods by UID | in-cluster service |
| ntfy | topic `homelab`, last 72 h | JSON poll as `claude-reader` (read-only) |

### API

All `GET`, all JSON. Every payload carries a `source` (or `sources`) block:
`{available, stale, error, fetched_at}`.

| Path | |
|---|---|
| `/healthz` | liveness/readiness; touches no source |
| `/api/summary` | tile numbers |
| `/api/apps` | apps with their pods and last 10 deploys |
| `/api/deploys` | all deploys, newest first (100) |
| `/api/workloads` | pods by namespace, nodes, Warning events |
| `/api/host` | host metrics + top pods by memory |
| `/api/alerts` | ntfy messages, newest first |
| `/api/links` | links out |

### Configuration

| Variable | Default |
|---|---|
| `CONTROL_PROMETHEUS_URL` | `http://prometheus.prometheus.svc.cluster.local:9090` |
| `CONTROL_NTFY_URL` | `http://ntfy.ntfy.svc.cluster.local` |
| `CONTROL_NTFY_TOPIC` | `homelab` |
| `CONTROL_NTFY_TOKEN` | empty → alerts show "not connected" |
| `CONTROL_NTFY_SINCE` | `72h` (what ntfy keeps) |
| `CONTROL_CACHE_TTL` | `20` seconds |
| `CONTROL_HTTP_TIMEOUT` | `5` seconds |

## Run locally

```bash
# backend (uses ~/.kube/config when not in a cluster; without one, the k8s panels say unavailable)
cd backend
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q
CONTROL_PROMETHEUS_URL=http://localhost:9090 .venv/bin/uvicorn app.main:app --reload --port 8000

# frontend (dev server proxies /api to :8000)
cd frontend
npm ci
npm run dev
npm run build && npm run build:check   # what CI runs

# or the whole image
docker build -t 83rr-control . && docker run --rm --read-only --tmpfs /tmp -p 8000:8000 83rr-control
```

## Security

- The ServiceAccount has only `get/list/watch` on pods, deployments,
  replicasets, statefulsets, daemonsets, services, nodes, events,
  persistentvolumeclaims, namespaces and `applications.argoproj.io`. No
  secrets, no write verbs (`kubectl auth can-i get secrets
  --as=system:serviceaccount:control-page:control-page` → `no`).
- The pod runs as non-root with a read-only root filesystem, all
  capabilities dropped; its NetworkPolicy admits the LAN, the node and pods on
  :8000 and lets it reach only DNS, the Kubernetes API, Prometheus and ntfy.
- No ingress, DNS name or Cloudflare route: LAN only.

## Roadmap (v2)

- **Actions**: deploy, sync, restart and roll back an app, behind a separate
  allowlisted deployer service (its own ServiceAccount with narrow write
  rights, an explicit app allowlist, an audit log); this page stays read-only.
- **Uptime Kuma**: monitor states and response times once Kuma runs in k3s.
- **Dependency-Track**: HIGH/CRITICAL findings per app image.
- **Backups, fail2ban, certificates**: last backup result and age, current
  bans, certificate expiry (Prometheus textfile metrics already exist for
  some of these).
- **Event store**: keep deploys, alerts and pod restarts beyond ntfy's 72 h
  and Argo CD's 10-entry history (a small Postgres on CloudNativePG).
- **Claude connector tools**: expose the same read-only summary to the
  claude.ai homelab connector (homelab-mcp) as `control_*` tools.
- Grafana firing alerts as a second alert source (needs a read-only Grafana
  service account token).
