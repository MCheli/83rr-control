# 83rr control

One LAN-only page that shows what runs on the R630 homelab server
(83rr-poweredge, 192.168.1.179, k3s + Argo CD) and how healthy it is, plus a
claude.ai connector for the same data.

- **Anyone on the LAN can look**: apps, deploys, pods, host, alerts, uptime,
  certificates, backups, security, logs, a live 2D/3D cluster map and a
  kiosk mode for a wall screen. Viewing needs no sign-in.
- **Mark can act**: a Google sign-in limited to his address unlocks Sync,
  Restart, Roll back and Resume auto-sync on allowlisted apps, and alert
  triage notes. Those requests go to a separate action service
  (`actions/`) that checks an allowlist and writes an audit log. The page's
  own backend still has no write rights in Kubernetes.
- **Claude can read and act** through the MCP connector at
  `control.markcheli.com/mcp`, with the same allowlist and audit log.
- **The home network and DNS too** (Dec 10 2026): the UniFi gateway (UDM SE)
  and Cloudflare, read and changed through the action service only, with a
  preview → Mark's yes → apply step and guards that keep the LAN, the servers
  and the connectors' names working. See "Network: UniFi and Cloudflare".

v1 was read-only: no buttons that changed anything. v2 (Dec 7 2026) added
the sign-in and the action service; the connector and alert triage followed.

It runs at `server.ops.markcheli.com` through the edge and on NodePort 30220
(`http://192.168.1.179:30220`); both are LAN only, and the router forwards no
port to them. Argo CD deploys it from a private GitOps repo
(`apps/control-page/` and `apps/control-actions/`).

![cluster map, memory view](docs/map-memory.png)

## What the page shows

A dark-first console with a left sidebar, a top bar with one global status
pill ("All systems healthy" or the worst open issue), a command palette
(<kbd>⌘K</kbd> or <kbd>/</kbd>: jump to any tab, any app, any link) and a
light/dark toggle. Every tab is a real URL, so it can be bookmarked or shared,
and works down to phone width. Full-page screenshots of every tab are in
[`docs/screenshots/`](docs/screenshots/).

| Tab | URL | What it shows |
|---|---|---|
| **Map** (home) | `/` | Live honeycomb of every pod, grouped by namespace, coloured by memory, CPU, network, health, restarts or time since deploy; click a tile for details and the app's actions; a 2D/3D toggle switches to a 3D view of the same pods |
| **Overview** | `/overview` | Health hero with the open issues, KPI tiles with sparklines (apps healthy, pods, alerts 24 h, CPU, memory, fullest disk), live CPU/memory/network charts, recent deploys, active alerts, Uptime Kuma strip, quick links |
| **Apps** | `/apps` | Every Argo CD application as a grid or table: search, health/sync filter chips, sort by name, last deploy or restarts; problems float to the top |
| App detail | `/apps/<name>` | Status header with Sync / Restart / Roll back (signed in only), the "pinned: auto-sync paused" banner with Resume, pods table, per-app CPU and memory charts (1h–7d), deploy history with image and revision, log error/warning counts, alerts that mention the app, links to Argo CD, Grafana, logs and manifests |
| **Deploys** | `/deploys` | Timeline across apps grouped by day, deploys-per-day chart, filter by app, window up to 90 days (Argo CD's last 10 per app plus the stored history) |
| **Alerts** | `/alerts` | ntfy alerts grouped into incidents (a failure and its recovery are one row; firing, auto-recovered or "no recovery seen" after 24 h), each with a review: status (open, investigating, resolved, ignored) and a note on what happened, set signed in and kept in the audit log. Incidents needing attention on top ("recovered, not reviewed" when one fixed itself but nobody said why), reviewed ones collapsed below with their note; alerts per day, filters, search, up to 90 days. See "Alert triage" below |
| **Infrastructure** | `/infrastructure` | CPU, memory, load, network and disk I/O charts with a 1h/6h/24h/7d picker, filesystems with fill bars, RAID, ECC, UPS (charge, load, runtime), the **home network** (UniFi: gateway state and load, WAN throughput, devices, wired/Wi-Fi clients, clients per access point) **Cloudflare DNS** (every record, proxied or DNS-only, guarded records marked with a lock) and the **Front door** (Cloudflare, last 24 hours: requests vs. what Cloudflare blocked or challenged, the top block reasons and the countries requests come from; "needs Analytics Read on the token" until that permission is granted), node conditions, top pods by memory, Warning events, pods needing attention |
| **Uptime** | `/uptime` | Uptime Kuma monitors: status, latency sparkline, 24 h and 30 d uptime bars |
| **Security** | `/security` | Certificate days-left for every public and `*.ops` host, fail2ban bans per jail and current bans, Postgres auth failures by source, Dependency-Track findings per image |
| **Backups** | `/backups` | Every backup job (NAS, restic to R2, database dumps, AI Context): result, last run, age, size, runs, restore test |
| **Logs & metrics** | `/logs` | Error and warning counts per container over 1 h / 24 h with Discover deep links, plus Grafana, OpenSearch Dashboards and Prometheus |
| **Activity** | `/activity` | Sign-in state and the audit log of every action (who, app, action, parameters, result) |
| Phone summary | `/mobile` | For phones (linked from the drawer; the Home Screen app opens here): alerts to review from the last 3 days (firing first, with priority and age; tap one for its alerts and to set status + note), a collapsed "Reviewed" list with the notes, the last 10 deploys, error-log spikes, the health tiles and links to every tab |

### On a phone / iPhone Home Screen

Safari → Share → **Add to Home Screen** installs the page as a standalone web
app ("83rr", hexagon icon) like Cookbook, Tasks and Tallied: `public/manifest.webmanifest`
(`start_url` `/mobile`, `scope` `/` so the sign-in callback stays inside the app,
`display` standalone, dark theme colours), `apple-touch-icon.png` (180, opaque)
and `icon-192/512/maskable-512.png`, all rendered from `public/icon.svg`. No
service worker: it is a live status page. `index.html` and the manifest are
served `Cache-Control: no-cache`, so the installed app picks up a release on
its next launch; the content-hashed `/_nuxt` files are `public, max-age=31536000,
immutable`, except Nuxt's app manifest `/_nuxt/builds/*` (`no-cache`).

iOS resumes the app where it left off rather than relaunching it, so
`plugins/update-check.client.ts` (logic in `utils/updateCheck.ts`) checks for a
new build when the page becomes visible again (`visibilitychange`, `pageshow`,
`focus`) and every 5 minutes while visible, at most once per 30 s: it fetches
`/_nuxt/builds/latest.json` (`no-store`) and compares its `id` with the build the
page runs. A newer build reloads the page at once (same URL), unless something
is in progress: an open sheet or dialog (`role="dialog"`), a focused text field
or a form marked `data-unsaved` (the triage editor with unsaved changes). Then a
"New version available · Refresh" banner shows and the page reloads by itself at
the next safe moment. Errors, redirects and non-JSON answers are ignored, and it
never reloads twice for the same build within 60 s (sessionStorage). Nuxt's own
hourly check is off (`experimental.checkOutdatedBuildInterval: false`).

Below 768 px the shell pads by `env(safe-area-inset-*)` (the top bar runs under
the status bar), controls are 44 px tall, fields use 16 px text on touch screens
(no zoom on focus), and no tab scrolls sideways at 390 px; wide tables scroll
inside their card. Desktop rendering is unchanged. Screenshots:
[`docs/screenshots/mobile/`](docs/screenshots/mobile/).

**Error spikes** (`GET /api/logs/spikes`): an app spikes when its last hour has
at least 3 error-level log lines and at least 3× its own hourly average over
the 23 hours before (the same cached OpenSearch aggregation as `/api/logs/summary`).

Data refreshes every 30 s (the map every 12 s); the backend caches each source
about 20 s. A source that fails, or an endpoint that is not deployed yet, shows
"not connected" or "unavailable" in its own panel and never breaks the page.

![Overview tab](docs/screenshot.png)

### Map (home tab)

A live honeycomb of the cluster: every pod is a hexagon, grouped by
namespace (the label under each group gives its pod count and memory).

- **Colour by** one metric at a time: **Memory** (working set), **CPU** (cores,
  rate over 2m), **Network** (in + out, rate over 2m), **Health**
  (green ready, amber not ready/pending, red crashing or failed, grey
  completed), **Restarts**, **Since deploy** (when the running revision was
  rolled out: the owning ReplicaSet's creation time, else the pod start).
- **Reboot-aware health.** A pod counts as restarting (red) when it is in a
  back-off now (CrashLoopBackOff, image pull) or restarted in the last hour,
  except when that restart came within 15 minutes of the node booting
  (Prometheus `node_boot_time_seconds`) and the pod is ready again. After the
  Dec 9 2026 kernel-update reboot every pod had one restart and the map went
  red; now a reboot leaves it green, and pods still not ready or crashing
  stay amber/red. The raw count stays in `restarts`; `boot_restart` marks a
  pod whose last restart was the boot, and the Restarts view colours by
  `restarts - 1` for those (never below 0), so a reboot doesn't light it up. Without
  Prometheus every recent restart counts, as before. The same flag feeds
  `/api/summary` (`pods.restarting`, plus `boot_restarted` and
  `node_boot_at`) and the MCP connector's `control_summary`.
- Usage metrics use a one-hue orange heat scale, time since deploy a blue
  one (newest brightest). Every scale is logarithmic so the biggest users
  stand out without blacking out the rest; the legend shows min, middle and
  max. The top values glow, failing pods carry a pulsing red dot in every view.
- Host-network pods (Plex, the registry) report the whole node's traffic, so
  in the network view they are hatched and left out of the scale.
- Hover a tile for its numbers; click it for a details panel (containers,
  images, limits, deploy time, Argo CD state) with links to the app in Argo CD
  and to Grafana. `?pod=<namespace>/<name>` opens a pod's panel directly,
  `?metric=cpu` picks the view. A "Biggest by …" list beside the map is the
  same ranking as text.
- Refreshes every 12 s; colours fade between values. Works at phone width
  (the panel becomes a bottom sheet).

| Details panel | Phone |
|---|---|
| ![details panel](docs/map-details.png) | ![phone](docs/map-phone.png) |

**2D / 3D.** A toggle by the live status switches the map between the flat
honeycomb (the default) and a 3D view of the same pods, ported from the
ambient display's Cluster 3D slide, drawn as a small city: each pod is a
hexagonal building whose **colour is its status and nothing else**, steady
(it changes only when the status does; the metric buttons are 2D only): green
healthy, yellow starting (Pending, ContainerCreating, PodInitializing, Init, or
not ready yet in its first 3 minutes), orange not ready (running but not ready,
Terminating), red failing (pulsing), gray completed. A legend over the map
names each colour with a live count. Its other numbers are always drawn on it
(`frontend/app/utils/map3dCity.ts`):

| on the building | means |
|---|---|
| height | memory in use (log scale) |
| dashed wire scaffold above it | the memory limit: the gap is headroom |
| lit windows (warm white, steady) | CPU: more lit = more CPU, log scale from 1 millicore |
| stacked pips on the roof | restarts, not counting the node boot's: one each up to 5, a spire for 6 or more |
| antenna | log lines a minute over the last 15 min (`/api/logs3d`); tip white, amber with warnings, red with errors; a dark stub for a quiet pod |
| band round the roof edge | network traffic (rx + tx): brighter = more |
| plaques on the side | the numbers: CPU, MEM (of the limit), restarts, logs/min; for the namespace shown and the buildings near the camera (a few on a phone), never over another label |

The `edge` namespace (the nginx every request comes in through) stands in the
middle of the city, with the other namespaces in rows around it by size
(`worldLayout` in `frontend/app/utils/map3d.ts`), so the cloud's uplink and the
routes to the apps fan out from the centre. The 2D honeycomb keeps its own order.

Healthy, settled pods have no ring. A red ring pulsing
fast at a column's foot means the pod is restarting now (`restarting`: a
back-off or a real restart in the last hour, not the node booting); one slow
teal ring means its workload was rolled out in the last 30 minutes
(`deployed_at`; finished Jobs and anything created in the boot window don't
count). A light beam means not ready (amber) or failing (red), and a ◆ hangs
over a namespace that alerts named in the last 24 h. Nothing else in the scene
moves on its own (no floor sweep or scan bands), so motion always means one of
these. Drag to turn (right- or shift-drag to
pan), scroll or pinch to zoom, click or tap a column for the same details
panel. The **Building key** button opens a key to all of it (always open on the
kiosk and in full screen). **Auto tour** drifts the camera between what is active right now; any
drag stops it (see *How the tour picks stops* below). The choice is
remembered on the device; `?view=3d` links straight to it. three.js r170 is
vendored in `frontend/vendor/three` (MIT) and only loads when 3D is picked;
the render loop stops when the map is off screen or the tab is hidden. With
no WebGL the toggle is hidden and the map stays 2D.

**Full screen and kiosk.** The 3D view's **Full screen** button (hidden where
the browser has no Fullscreen API, e.g. an iPhone) puts the 3D map alone on
the screen, with the details panel floating over it when a column is tapped;
Esc or the button leaves. For a screen left running, the kiosk URL opens
straight into it with no sidebar, header or map controls and the auto tour on
(it picks the tour up again a minute after a tap, and closes an open details
panel after a minute):

    https://server.ops.markcheli.com/?view=3d&kiosk=1

**Walkthrough.** Instead of the tour's jumps to whatever is active, the
camera glides through the whole city one building (pod) at a time, in a
fixed order (namespaces row by row, back and forth, each namespace's
buildings nearest-first), lingering about 3 s on each, then rises to the
overview and starts the next lap (about seven minutes for ~100 pods). The
building it is at gets a blue outline and its namespace lights up; a card on
the right gives its name, status, CPU and memory (against its limits),
restarts, network, age and last deploy. A panel on the left shows the R630's
CPU and memory now, in big type, with the last hour as sparklines (from
`/api/host3d` and `/api/metrics/series`), plus load, `/storage`, LAN traffic
and uptime. The 3D view's **Walkthrough** button starts it full screen
(leaving full screen ends it); for the screen by the server add `&walk=1` to
the kiosk URL. A tap, drag or scroll pauses it and it carries on 30 s after
the last one (and after an open details panel closes); the colour mode cycle
stays off while it runs. The planner is `frontend/app/utils/walkthrough.ts`.

    https://server.ops.markcheli.com/?view=3d&kiosk=1&walk=1

**Info panel.** Whenever the auto tour is on (the kiosk, Full screen, or the
page's Auto tour button), a panel on the right says what the camera is
looking at, in type sized to the view's height so it reads from across a
room at 1920×1080. At a namespace stop: its name and a one- or two-sentence
description of what it is for, pods and their health, memory and CPU in use
(with the memory limit), restarts (and "restarting now", or "all at the node
boot"), how long the pods have been up, the last deploy and what it changed
(a new image digest, a config change in Git, or a re-sync, from Argo CD's
history), the Argo CD sync and health, and the alert incidents that named it
in the last 24 h with their review status and triage note. At an overview
stop: the whole server (pods and health, memory, CPU, restarts, time since
the node booted, the newest deploy, how many Argo CD apps are synced and
healthy, and the namespaces alerts named). It fades between stops (12 s
each), and the camera keeps the namespace centred in the part of the screen
the panel leaves free. It uses what the page already fetches (`/api/map`,
`/api/deploys`, `/api/alerts/incidents`); phones don't show it. The
descriptions live in `frontend/app/utils/namespaceDescriptions.ts` (every
namespace on the server; a new one gets a generic line until it is added
there) and also show in the pod details panel.

**How the tour picks stops** (`frontend/app/utils/tour.ts`, unit tested in
`tests/tour.test.ts`; more in [`docs/map-3d-tour.md`](docs/map-3d-tour.md)). Every fifth stop is the overview, and every other
overview the host stop, as before. The other stops go mostly to what is
active: namespaces with failing or not-ready pods, alerts in the last 24 h,
or an Argo CD deploy or rollout in the last 6 h (newer counts more), and each
live Claude Code session (running, waiting or blocked) as a stop of its own.
At a session stop the camera glides to its drone and follows it round its
orbit for the whole stop, the HUD reads `AUTO TOUR ▸ SESSION <name>` (`A
SESSION` in privacy mode) and the drone's panel shows what it is working on
(below); if the drone lands or goes away mid-stop the tour moves on. Blocked
and waiting sessions rank above running ones, busier running ones a little
higher; at most every other stop is a drone, so a dozen sessions can't crowd
out alerts and deploys. One stop in four goes to a quiet namespace, rotating
through the rest of the cluster (all of them rotate when nothing is active,
no longer biggest-memory first). Within each group the pick is weighted
round robin (weight × stops since its last visit, new ones first), so urgent
things come round more often and everything comes round. The plan is worked
out once per stop, so the 5 s polls in between never reshuffle it. A live
session usually comes up within the first 30 s of the tour. No drone stops
while the agents layer is switched off; phones get the drone stops too (the
agent panel is the one panel they show).

![Kiosk info panel at a namespace with alerts](docs/screenshots/kiosk/kiosk-info-alerts-1920x1080.png)
![Kiosk info panel at an overview stop](docs/screenshots/kiosk/kiosk-info-cluster-1920x1080.png)

**Host and network layers.** The same 3D scene also shows the server itself
and the links between apps, quietly, so the pods stay the subject
(`utils/map3dLayers.ts` draws them from `utils/map3dHost.ts` and
`utils/map3dNetwork.ts`; data from `/api/host3d` every 10 s and `/api/net3d`
every 60 s, fetched only while the view is drawing):

- *Host* (the R630). The honeycomb stands on a dark chassis slab, deeper in
  front, where the CPU and the memory stand well apart, each with a two-line
  label over its middle in its own colour, and shaped so they can't be taken
  for each other. The **CPU** (left) is the R630's two processors as two flat
  square chips (dark package, silver lid edge) with one small square tile per
  logical core (28 each, 56 in all), raised and lit ice-blue → white → amber by
  that core's busy % (`node_cpu_seconds_total` by `cpu`, 1 m); its label reads
  "CPU · 56 CORES · x %" with the package temperature. The slab's top grid
  brightens and breathes very softly with the total. The **memory** (right) is
  the R630's own DIMM slots standing upright: two banks of 12, 20 of them empty
  sockets and the four real 32 GiB sticks in them (EDAC lists 4 × 32 GiB); its
  label reads "MEMORY · 128 GiB · x % USED" (used = apps) with apps, cache and
  free below. The sticks share the total equally and light from the bottom
  up, one after another: apps in use (orange), then cache + buffers (blue), the
  rest dark board (`node_memory_*`: apps = total − free − buffers − cached −
  SReclaimable). Three big drums centred behind the back edge are `/`,
  `/data` and `/storage`, filled to used % (amber from 85 %, red from 90 %;
  /storage at ~83 % stays calm), with small ticks rising by read (cyan) and
  write (lavender) rate of their device (`node_disk_*_bytes_total`: dm-0, sdh,
  md0; log scale). Six bay lights on the back face, left of the drums, are RAID md0's disks (green
  active, red failed, dark missing; `node_md_disks`), a small battery block is
  the UPS charge (amber pulse only on battery, red on low battery;
  `homelab_ups_*`), and a red spark appears on any ECC error
  (`node_edac_*`).
- *Network*. A small wireframe cloud straight above the edge namespace (nginx)
  is the server's LAN port, with a vertical stream of bits between it and
  `edge`: receive coming down (cyan), transmit going up (orange), of `eno*`
  (cAdvisor's root cgroup, log scale; measured). It is the whole port, so LAN
  traffic counts too, and the label says "LAN PORT".
  Links from `edge` to every namespace it proxies are the vhosts in homelab-k8s
  `apps/edge/conf.d` (`backend/app/scene3d.py` `ROUTES`); their trails are
  the **measured** requests per minute per route over the last 10 minutes,
  counted in OpenSearch from the edge's access log (`host="…"` in the log line;
  the ingest pipeline doesn't parse it into a field for k8s pods, so each vhost
  is a phrase match). Idle routes stay a faint street. Without OpenSearch the
  streets stay and the legend says "configured routes". Faint dashed links are the
  **allowed** routes from the cluster's NetworkPolicies (egress rules resolved
  to the pods they select): an app to its own database, one namespace to
  another (Prometheus, OpenSearch, ntfy, basic-memory…), and stubs to LAN
  devices (Mac mini, UniFi gateway, Home Assistant, the thermal printer, the
  LAN). The devices have a side of their own: on the floor along the slab's
  left edge, on a faint "home network" rail, evenly spaced (at most 5 apart)
  over the honeycomb's depth and ordered back to front by where the
  namespaces that reach them are; a second column opens further out if they
  don't fit 2.4 apart (`utils/map3dNetwork.ts` `lanSide`). That is the side at
  a right angle to both the storage (the drums, bay lights and UPS behind the
  back edge) and the CPU and memory (the front bay), so none stands on them,
  on a namespace or on the drones' landing pad (the right side). The trails on them are the
  *source pods' own* transmit bytes (cAdvisor), not traffic on that link: the
  cluster has no pod-to-pod flow data (no Hubble, no conntrack exporter), and
  the legend says "allowed route; trails = the app's own traffic". The policies
  are read live once the ServiceAccount may list them (homelab-k8s #74), else
  from `backend/app/netpol_snapshot.json` (taken 2026-12-09).
- *Streets*. The links between namespaces run across the slab top
  Tron-style, along right-angle
  streets in the gaps between the namespaces (Manhattan routing on the
  honeycomb's rows: out of the namespace to the street beside it, along it, up
  or down an alley that crosses no namespace, into the target), and their
  packets are light-cycle trails. Routes keep to one side of a street, allowed
  routes (dashed) to the other; links to LAN devices leave the slab, drop down
  its side and cross the floor to their pad (round the CPU and memory, not
  through them). The streets are a way of drawing, not the real wiring, and
  the legend says so; the uplink stays the vertical stream of bits and links
  inside a namespace stay small arcs (`utils/map3dStreets.ts`). There is no
  other mode: the earlier straight arcs between namespaces are gone.
- The legend (top left) has a Host and a Network part, each with an on/off
  toggle on the page (remembered on the device); the kiosk always shows both.
  The overview frames the slab and the drums, and every other overview stop
  of the tour is the **host stop**: the camera looks at the drums, bay lights
  and UPS from behind the middle of the slab, and the info panel shows the R630 (CPU busy
  and package temperature, memory split, disks, RAID, UPS, ECC, LAN in/out,
  the busiest routes and how many routes the policies allow). On a phone
  there are fewer particles and no labels on the slab; the layers stay on.
  Everything is made once when the view opens (fixed-size buffers, rewritten
  in place on new data, nothing allocated per frame) and disposed with it.
  Screenshots, frame rate and soak numbers:
  [`docs/screenshots/host-network-layers/`](docs/screenshots/host-network-layers/).

![Kiosk with the host and network layers](docs/screenshots/host-network-layers/kiosk-overview-1920x1080.png)
![The tour's host stop](docs/screenshots/host-network-layers/kiosk-host-stop-1920x1080.png)

**Agents layer (drones).** Claude Code sessions on the Mac mini fly over the
apps they work on as small low-poly quadcopters: a flat body, four arms in an
X, four translucent spinning rotor discs and a small LED dome on top
(`utils/map3dAgents.ts` lays them out, `utils/map3dAgentsLayer.ts` draws them;
data from `/api/agents3d` every 5 s, only while the view is drawing).

- *Where*: over the session's app (its repo mapped to a namespace in
  `backend/app/agents3d.py` `REPO_APP`, else a namespace with the repo's
  name). Several drones on one app share a slow orbit ring; sessions in a repo
  with no app (homelab-k8s, 83rr-poweredge, mac-mini-collector, …) circle over
  the middle of the slab. *Height*: a fixed clearance (1.6 units) between the
  drone's lowest point, bob included, and the top of the tallest column under
  any part of it (rotor rims included) anywhere round its orbit, so a
  neighbour's taller columns count too. It is worked out every frame from the
  columns' live heights (the drawn one and the one it is easing to), so when a
  refresh makes a column grow the drone rises before the column gets to it; on
  the way to another app or the pad it climbs over what is in its path. They
  always ease between places.
- *LED* (a small dome on top of the canopy, with a small halo that stays a
  few pixels wide from across the room) = state: running blue (the map's
  accent) with a gentle blink, waiting amber blinking slowly (waiting on
  Mark), blocked red blinking faster (it ended its turn blocked and needs
  attention until its Tasks follow-up is done; it idles in the air); landed
  dim and steady (finished green, stopped, ended or resolved gray). *Tint* of
  the hull and rotor rims = where it runs: Mac mini silver, k3s teal (a
  session-dispatch Job, its `where`), cloud violet, a local model on the Mac
  mini orange. *Size* = total tokens (log, 0.7–1.4×; 1×
  without). *Spin and bob* = how busy: tool calls a minute (8 or more is flat
  out), else running steady and waiting slow. *Beam*: while a running session
  is making tool calls a bright beam (a white core in a soft glow of its LED
  colour, a light packet running down it) goes from the drone to its app's
  nearest column top, with a splash ring there, for 2.6 s: every 6 s at one
  call a minute down to every 2 s at 8 or more, and also when its tool-call
  count went up since the last poll. At most 6 beams at once (3 on a phone).
- *Landing pad.* A session that finished, was resolved, stopped or ended
  today flies to the landing pad, a deck against the slab's right edge at its
  front (outside the slab, so it covers no namespace; the LAN devices have the
  left side), sets down on a spot,
  stops its rotors and dims its LED. It takes the next free spot, in reading
  order from the front corner by the slab (marked with a dot), so the ones
  already down stay put: 24 spots (18 on a phone). When it is full the newest
  are shown and the oldest give way; the caption reads `LANDED TODAY · n`, with
  `+N` for the ones not shown.
  The pad keeps the day's sessions (local day, America/New_York) and empties
  at midnight. Their names show only on hover or when picked (never in
  privacy mode); the tour doesn't visit them.
- *Activity numbers.* session-dispatch's session list has no tool calls or
  tokens, so a small background worker in the backend reads them from its
  existing per-session detail call (the transcript summary the Sessions page
  shows), for live sessions only and gently (three ssh calls to the Mac mini
  each): at most one read per session every 30 s, two at a time, 120 s back
  off after an error, and a request never waits for it. It keeps only last
  activity, tool calls, tokens (input + output), refused and failed calls, and
  works out tool calls a minute between reads; a finished session keeps its
  last numbers while it is on the pad. Numbers on session-dispatch's own rows, should
  it ever add them, win. A blocked session (idle, but a tour stop) is read
  once, for its caption.
- *Caption (`about`).* From the same read: a title or summary if
  session-dispatch's detail ever carries one, else the first sentence of the
  task brief's Task section, with "Task:" style prefixes dropped, anything
  that looks like a file path (`/Users/...`, `~/...`) removed, whitespace
  collapsed, cut to 140 characters on a word boundary with an ellipsis and
  credential-masked. Never more of the prompt than that, and never reports or
  logs. Like the rest of `/api/agents3d` it is public on the LAN; the map
  hides it on screen in privacy mode (the ambient display's kiosk).
- Name tags over the flying drones (none in privacy mode; on a phone only the
  tapped one; on the pad only on hover or when picked). Click or tap a drone (or let the tour land on it) for its panel: a
  **Working on** caption in larger type under the name (the session's
  `about` line; at most three lines on a phone), phase, repo, app, where it
  runs, model, started, last activity, tool calls, tokens, and, signed in, a
  link to its session page. In privacy mode the panel shows neither the name
  nor the caption, only "Details hidden in privacy mode". The legend has an AGENTS part with its own toggle (remembered; the
  kiosk always shows it). Reduced motion (not on the kiosk): no orbit, bob,
  blink, spin or beams (drones still fly to the pad).
- At most 48 drones (16 on a phone); each part is one instanced draw over
  fixed buffers (hull, rotors, LED halo, a pool of 8 beams and their splash
  rings, the pad), so they cost a handful of draws and no GPU allocation per
  poll or frame. Screenshots (synthetic sessions):
  [`docs/screenshots/agents3d/`](docs/screenshots/agents3d/), made with
  `node tests/e2e/agents3d-shots.mjs` in `frontend/`.

![Drones in the kiosk view](docs/screenshots/agents3d/agents3d-kiosk-privacy.png)

**Mode cycle.** The 3D view's colours never cycle (Dec 16 2026): they are
each pod's status, and its other numbers are on the buildings. So the kiosk,
which stays in 3D by default, has nothing to cycle. `&views=3d,2d` still adds
a round on the flat 2D map (bigger tiles there) after each 3D round, and that
2D round steps through the colour modes, 25 s each with Health in every other
slot (Health, Memory, Health, CPU, Health, Network, Health, Restarts, Health,
Since deploy). A label at the top says which colours are on, with their legend
and a bar running down to the next mode. A tap,
drag, scroll or key holds the cycle for a minute, as it does the
tour, and so does an open details panel. Full screen cycles the same way while
its auto tour is on (after one dwell on what was picked), and gives the
picked view and colours back when it ends. URL parameters:

| parameter | default | |
|---|---|---|
| `modes=health,cpu` | all six | the 2D rounds' modes: `health`, `memory`, `cpu`, `network`, `restarts`, `deploy` (or `since`); Health goes in every other slot when it is listed. 3D slots always show status |
| `views=3d,2d` | `3d` | one round per view, in this order; `views=3d,2d` adds the 2D map |
| `dwell=30` | `25` | seconds per mode, 3 to 600 |
| `cycle=0` | on | no cycle |

With `views=3d,2d` the 3D scene stays alive under the 2D phase (hidden, its render loop
stopped) instead of being torn down and rebuilt, so a WebGL context is made
once per page load. A 50-cycle soak (100 switches between 3D and 2D, 200 mode
changes, headless Chrome at 1920×1080) ended with the same live geometries
(7), shader programs (7), textures (0), canvases (1), DOM nodes (605) and
listeners (59) as it started, and the JS heap after a forced GC at 6.8 MB
(6.4 MB after the first cycle).

![Kiosk cycle: CPU in 3D with an alert panel](docs/screenshots/kiosk/kiosk-cycle-cpu-3d-1920x1080.png)
![Kiosk cycle: the 2D phase (with views=3d,2d)](docs/screenshots/kiosk/kiosk-cycle-health-2d-1920x1080.png)

A corner line shows the pod count, failing / not ready and how fresh the
data is (or "offline" with the age of the last good map while the API
doesn't answer; the map keeps the last data and recovers on the next
12 s poll). The page reloads itself once a day, only after `/healthz`
answers, so it never lands on an error page. Viewing needs no sign-in. On a
Linux box (Chromium), wait for the page before starting the browser so a
cold boot doesn't stop on an error page:

    until curl -fsS -o /dev/null https://server.ops.markcheli.com/healthz; do sleep 5; done
    chromium --kiosk --noerrdialogs --disable-session-crashed-bubble --incognito \
      "https://server.ops.markcheli.com/?view=3d&kiosk=1"

![3D view](docs/screenshots/map-3d.png)

### Frontend layout

Nuxt 4 pages in `frontend/app/pages/` (paths below are under `frontend/app/`), the shell in `layouts/default.vue`,
Tailwind v4 design tokens in `assets/main.css` (Inter and JetBrains Mono are
bundled; no font CDN), uPlot for time series, Lucide icons.

- `composables/useApi.ts`: one shared, polled cache per API path. A 404 or a
  top-level `{available: false}` is "not connected"; pages light up by
  themselves once the endpoint ships.
- `composables/useAuth.ts`: `/api/me` and `/api/actions/catalog`.
- Reusable for any view that needs app actions (the map's detail panel uses
  them):
  - `useActions(app)` (`composables/useActions.ts`): takes an app name (ref or
    getter) and returns `can(action)` (signed in, the catalog lists the action,
    the app isn't protected), `request(action)` (opens the shared confirm
    dialog), `available`, `autosync`, `revisions` and the catalog `entry`.
    `action` is `sync | restart | rollback | resume_autosync`.
  - `<ActionConfirm />`: mounted once in the layout; no props. It names the
    app, the action and what it will do, asks for a revision and the typed app
    name for a rollback, takes an optional reason, sends `X-CSRF-Token` from
    `/api/me`, toasts the result and refreshes every panel.
  - `toast(tone, title, detail?)` (`composables/useToast.ts`) with
    `<Toasts />` in the layout; `tone` is `ok | bad | warn | info`.
- Building blocks: `Panel` (header + loading / not connected / error / stale
  states), `KpiTile`, `Sparkline`, `TimeChart`, `RangePicker`, `DayBars`,
  `FillBar`, `Badge`, `CountUp`, `EmptyState`, `CommandPalette`.

## Architecture

```
browser ──▶ NodePort 30220 ──▶ control-page pod (FastAPI, uvicorn, uid 10001, read-only root fs)
                                 ├─ Kubernetes API  (ServiceAccount control-page: get/list/watch only)
                                 │    applications.argoproj.io, pods, nodes, events, networkpolicies
                                 ├─ Prometheus       http://prometheus.prometheus.svc:9090 (no auth)
                                 ├─ ntfy             http://ntfy.ntfy.svc/homelab/json?poll=1&since=72h
                                 │                    (read-only user claude-reader, token from a Secret)
                                 ├─ Uptime Kuma      status-page JSON + badges (public, no key)
                                 ├─ OpenSearch       _search only (logs, backup heartbeats, fail2ban, auth)
                                 ├─ Dependency-Track GET /api/v1/project (VIEW_PORTFOLIO key from a Secret)
                                 ├─ edge nginx       TLS handshakes on 192.168.1.179:443 (certificate expiry)
                                 ├─ SQLite           /var/lib/control/history.db (PVC): 90-day event history
                                 └─ control-actions  :8001, HMAC-signed requests (actions, triage, audit log)
                                                      └─ its own ServiceAccount: the only writer
```

- `backend/app/sources.py`: one reader per source; raises on failure.
- `backend/app/cache.py`: per-source TTL cache. A failing source becomes
  `"available": false` with the error (or the last good data marked
  `"stale": true`); it never takes the page down. One refresh per source at
  a time, in its own thread. For session-dispatch (`/api/agents3d`, the
  connector's session banners) callers wait at most 0.3 s for it, then get
  the last good data marked stale (or `available: false` on a cold start),
  and a failure is kept 30 s before session-dispatch is called again, so a
  slow session-dispatch never ties up the worker threads (#559).
- `backend/app/views.py`: pure transforms from raw JSON to API payloads.
- `backend/app/dashboard.py`: combines them; `backend/app/main.py`: routes,
  and serves the generated Nuxt site.
- `frontend/`: Nuxt 4 (source in `frontend/app/`), `ssr: false`, `nuxt generate` → `.output/public`,
  copied into the image as `/app/static`.

One container image, `ghcr.io/mcheli/83rr-control`, published by GitHub
Actions only after the backend tests, the frontend build check and an image
smoke test pass on `main`. Argo CD Image Updater follows the digest behind
`:latest`, so a merge here rolls out within a few minutes.

### Data sources

| Source | What | How |
|---|---|---|
| Argo CD | per-app sync, health, revision, operation state, images (`status.summary.images`), history | Application CRDs through the Kubernetes API (no Argo CD API, no Argo CD config change) |
| Kubernetes | pods (phase, ready, restarts, age, image, owner), ReplicaSets (rollout time), node conditions/capacity, Warning events | Kubernetes API |
| Prometheus | node CPU/memory/filesystems/load/uptime (node-exporter), UPS (`homelab_ups_*` textfile metrics), RAID (`node_md_*`), EDAC; per-pod CPU/memory from cAdvisor's pod cgroups, matched to pods by UID; per-pod network rx/tx summed by the `namespace`/`pod` labels (without `lo`, `veth*`, `cni*`, `flannel*`) | in-cluster service |
| ntfy | topic `homelab`, last 72 h | JSON poll as `claude-reader` (read-only) |

v2 sources (`backend/app/sources_v2/`, combined in `backend/app/data.py`,
routes in `backend/app/routes_data.py`):

| Source | What | How |
|---|---|---|
| Prometheus (range) | CPU, memory, disk I/O (`sd*`), host NIC traffic, load; CPU/memory per namespace or per pod | `query_range`, step 30 s (1 h) / 3 min (6 h) / 10 min (24 h) / 1 h (7 d), so 7 days is ~170 points per series. node-exporter runs in the pod network, so NIC counters come from the kubelet cAdvisor root cgroup (`id="/"`, `eno*`) |
| Uptime Kuma | every monitor on the status page `homelab`: status, 24 h uptime, last 100 checks (latency), 30-day uptime | the public status-page JSON and the `/api/badge/<id>/uptime/720` badge, both what status.markcheli.com already publishes: no login, no API key |
| Certificates | issuer, notAfter, days left, whether the certificate covers the name | TLS handshake with SNI to the edge nginx (192.168.1.179:443) for every name in homelab-k8s `apps/edge/conf.d`; never read from Secrets. Cached 10 min |
| Backups | NAS backup, R2 off-site backup, AI Context sync jobs, each CloudNativePG dump CronJob | cron textfile metrics (`homelab_cron_*`), kube-state-metrics (`kube_cronjob_*`) and the OpenSearch heartbeats `backup_completed` (with size) / `offsite_backup_completed`. restic is never run from here |
| Security | fail2ban bans/finds and current bans, Postgres auth failures (24 h / 7 d), Dependency-Track portfolio and per-project findings | OpenSearch `event_type` fail2ban_* / pg_auth_failure; `deptrack_portfolio_*` textfile metrics; Dependency-Track `GET /api/v1/project` with a VIEW_PORTFOLIO-only key |
| Logs | error/warn line counts per container over 1 h / 24 h, links into OpenSearch Dashboards | one OpenSearch `_search` with aggregations (`level`, `container_name`) |
| History | alerts, Argo CD deploys (and failed syncs), pod restarts for 90 days | a background thread copies ntfy, the Application CRDs and pod restart state into SQLite (`/var/lib/control/history.db` on a 1 Gi local-path PVC) once a minute; keyed rows, so re-reading is a no-op; rows older than 90 days are pruned hourly |

### API

All JSON. Reads are `GET` and need no sign-in. The few `POST`s (actions,
alert triage, logout) need the Google session and an `X-CSRF-Token`, and the
backend only forwards them, signed, to the action service. Every read payload
carries a `source` (or `sources`) block: `{available, stale, error, fetched_at}`.

| Path | |
|---|---|
| `/healthz` | liveness/readiness; touches no source |
| `/api/summary` | tile numbers |
| `/api/issues` | the status pill and Overview hero: `{level ok\|warn\|bad, headline, issues: [{key, tone, text, to, detail, since}]}`, bad first. Computed in `backend/app/issues.py`, which also answers the MCP connector's `control_issues`, so the two always agree. No session data |
| `/api/apps` | apps with their pods and last 10 deploys |
| `/api/deploys` | all deploys, newest first (100) |
| `/api/workloads` | pods by namespace, nodes, Warning events |
| `/api/host` | host metrics + top pods by memory |
| `/api/alerts` | ntfy messages, newest first |
| `/api/links` | links out |
| `/api/map` | one entry per pod by namespace: app, health, restarts, age, time since deploy, node, images, containers, memory/CPU/network rates, `host_network` |
| `/api/host3d` | the 3D map's host layer: `cpu {count, cores: [busy 0..1 per core], busy, temp_c, load1}`, `memory {total, apps, cache, free, available}_bytes`, `nic {rx,tx}_bytes_per_s`, `disks [{mount, used_percent, device, read/write_bytes_per_s}]`, `raid`, `ups`, `edac`, `uptime_seconds`; cached ~10 s |
| `/api/net3d` | the network layer: `routes [{host, namespace \| lan, requests_per_min}]` (measured over `rate_window_minutes`, null when OpenSearch is down; `routes_measured`), `links [{kind app\|ns\|lan, from {namespace, uids, internet}, to {namespace, uids, whole} \| {lan}, ports, policies}]` from the NetworkPolicies (`sources.policies.from` live or snapshot), `lan [{id, name, cidr}]`, `pod_to_pod_flows: false`; cached ~60 s |
| `/api/logs3d` | the building antennas: `{measured, window_minutes: 15, pods: [{namespace, pod, lines, warnings, errors, lines_per_min}]}`, one OpenSearch terms aggregation on `k8s_namespace` / `k8s_pod` over `logs-homelab-*`. Counts only, never a log line; `measured: false` with no pods when OpenSearch is down (the error text stays in the server log). Polled every 60 s by the 3D view, only while it is drawing; cached ~60 s |
| `/api/agents3d` | the agents layer: `{available, agents: [{name, phase running\|waiting\|blocked\|resolved\|finished\|stopped\|ended, place mac-mini\|k3s\|cloud\|local, repo, app, model opus\|sonnet\|haiku\|fable\|local\|other, started_at}]}` plus, once the activity worker has read them, `last_at`, `tool_calls`, `recent_tools` (tool calls a minute), `tokens` (input + output), `denied`, `errors`, and `about` (one line of at most 140 characters on what it is working on: the first sentence of its task, no file paths, masked; hidden on screen in privacy mode). Public on the LAN like the rest of the read API, so it is deliberately minimal: the repo's folder name, never workdir paths, more of the prompt than that one line, reports, task ids, branches, tool names or logs (those stay behind sign-in in `/api/sessions`), credential masking on top. Live and blocked sessions plus the ones that finished (finished, resolved, stopped, ended) today, local day in `CONTROL_TZ` (America/New_York), by last activity else start; at most 48, every live one first, then at most 24 finished ones, newest first; no `perm-check-*`. It can only list what session-dispatch's `/api/state` still lists; `stale: false`, or `stale: true` with `as_of` (the last good list, drawn with a "last known" note on the map) while session-dispatch is slow or failing; `available: false` with no agents (200) when it is down with nothing cached yet; cached ~5 s, a failure kept 30 s |
| `/api/metrics/series?metric=cpu\|memory\|disk_io\|net\|load\|pod_cpu\|pod_memory&range=1h\|6h\|24h\|7d[&app=NS]` | `{series: [{name, points: [[unix_ts, value]]}], unit, step}`; `pod_*` without `app` = top 10 namespaces, with `app` = that namespace's pods |
| `/api/uptime` | Kuma monitors `{name, group, status up\|down\|pending\|maintenance\|paused, uptime_24h, uptime_30d, latency_ms, latency_avg_ms, latency: [[ts, ms]]}`, down first |
| `/api/certs` | `{host, issuer, not_after, days_left, covers_host, error}`, soonest first |
| `/api/backups` | `{name, label, kind nas\|offsite\|sync\|db-dump, last_run, result ok\|failed\|stale\|never ran\|not run yet, age_hours, size, snapshots, last_restore_test}` |
| `/api/security` | `{fail2ban: {bans_24h, bans_7d, found_24h, currently_banned, recent}, auth_failures: {postgres_24h, postgres_7d, by_namespace_24h, top_sources_24h}, dependency_track: {portfolio, projects: [{name, critical, high, medium, low}]}}` |
| `/api/logs/summary` | per app `{error_1h, warn_1h, error_24h, warn_24h, lines_24h, errors_link, warnings_link}` and totals |
| `/api/logs/spikes` | apps erroring well above their own baseline: `{app, error_1h, error_24h, baseline_per_hour, ratio (null = no errors in the 23 h before), errors_link}` plus the `rule` |
| `/api/history/alerts?days=1..90` | stored alerts, newest first, plus `per_day` counts (default 7 days) |
| `/api/alerts/incidents?days=1..90[&status=open,investigating,...][&include_reviewed=false][&source=][&limit=]` | alert incidents with their triage, needing attention first: `{incidents: [{id, title, source, state firing\|recovered\|quiet, recovered, recovery_id, status, triage {status, note, set_by, via, set_at, audit_id, history}, needs_review, reviewed, refired_after_review, review_label, max_priority, count, first_at, last_at, alerts}], counts, source, triage_source}` |
| `POST /api/alerts/incidents/{id}/triage` | session + `X-CSRF-Token`; body `{status, note}`; `id` may be any alert id in the incident → `{audit_id, status, detail, record}` |
| `/api/history/deploys?days=1..90` | stored deploys (`result` Succeeded, or Failed/Error for failed syncs) |
| `/api/history/restarts?days=1..90` | stored container restarts (pod, container, reason, exit code) |
| `/auth/login`, `/auth/callback`, `POST /auth/logout` | Google sign-in (same-window redirect; session cookie) |
| `/api/me` | sign-in state and the CSRF token |
| `/api/actions/catalog` | session; allowlisted apps with their actions, revisions and auto-sync state; every other app as protected |
| `POST /api/actions/{app}/{action}` | session + `X-CSRF-Token`; `action` is `sync`, `restart`, `rollback` or `resume_autosync`; body `{revision_id?, reason?}` → `{audit_id, status: pending}` |
| `/api/audit?limit=` | session; the action service's audit log, newest first |
| `/api/sessions` | session (401 otherwise, nothing fetched); session-dispatch's status, proxied in-cluster and masked: `{at, polling, cache {bus_health, bus_sessions, bus_doctor}, calls, canary {running, runs, every_h, checks}, verdicts}` plus `areas` (each health area with its verdict) and `problems` (the "Broken" / "Needs a look" banners), both from `backend/app/session_checks.py` |
| `/api/sessions/{name}` | session; one Claude Code session on the Mac mini: `{status, detail {brief, result, transcript, git}, logs}` (masked) |
| `POST /api/sessions/checks/run` | session + `X-CSRF-Token`; start the permission check now (202, or 429 within the 30-minute cooldown) |
| `POST /api/sessions/refresh` | session + `X-CSRF-Token`; ask session-dispatch to re-poll the Mac mini now |
| `/api/network` | UniFi summary through the action service: `{version, devices {total, by_state}, clients {total, wired, wireless}, access_points [{name, model, state, clients}], wans [{name}], gateway {model, state, firmware, uptime_seconds, cpu_percent, memory_percent, uplink}}`; `{available: false}` without a UniFi key; cached 60 s |
| `/api/cloudflare` | `{zones: [{name, status, records: [{name, type, content, proxied, protected}]}]}`; `{available: false}` without a Cloudflare token |
| `/api/cloudflare/front-door` | last 24 hours: `{zone, requests, cached_share, events, stopped, stopped_share, actions, reasons: [{label, count}], countries: [{country, requests, threats}], country_count}` (aggregates only: no IPs, paths or user agents; cached 5 minutes); `{available: false, needs: "Analytics Read"}` until the token may read analytics |

Bad parameters answer 400. Pages with several sources carry a `sources`
block with one entry per source.

### Configuration

| Variable | Default |
|---|---|
| `CONTROL_PROMETHEUS_URL` | `http://prometheus.prometheus.svc.cluster.local:9090` |
| `CONTROL_NTFY_URL` | `http://ntfy.ntfy.svc.cluster.local` |
| `CONTROL_NTFY_TOPIC` | `homelab` |
| `CONTROL_NTFY_TOKEN` | empty → alerts show "not connected" |
| `CONTROL_NTFY_SINCE` | `72h` (what ntfy keeps) |
| `CONTROL_CACHE_TTL` | `20` seconds |
| `CONTROL_MAP_CACHE_TTL` | `10` seconds (pods, ReplicaSets and usage for `/api/map`) |
| `CONTROL_HTTP_TIMEOUT` | `5` seconds |
| `CONTROL_KUMA_URL` / `CONTROL_KUMA_SLUG` | `http://uptime-kuma.uptime-kuma.svc.cluster.local:3001` / `homelab` |
| `CONTROL_CERT_CONNECT_HOST` / `CONTROL_CERT_PORT` | `192.168.1.179` / `443` (the edge's hostPort) |
| `CONTROL_CERT_HOSTS` | comma-separated names; default: every name the edge serves |
| `CONTROL_OPENSEARCH_URL` / `CONTROL_OPENSEARCH_INDEX` | `http://opensearch.opensearch.svc.cluster.local:9200` / `logs-homelab-*` |
| `CONTROL_DASHBOARDS_URL` | `https://logs.ops.markcheli.com` (deep links) |
| `CONTROL_DEPTRACK_URL` | `http://deptrack-apiserver.deptrack.svc.cluster.local:8080` |
| `CONTROL_DEPTRACK_API_KEY` | empty → per-project findings say "not connected" (the portfolio totals still show) |
| `CONTROL_HISTORY_DB` | `/var/lib/control/history.db`; history is off when its directory doesn't exist |
| `CONTROL_HISTORY_DAYS` / `CONTROL_HISTORY_INTERVAL` | `90` days / `60` seconds |
| `CONTROL_SLOW_CACHE_TTL` | `600` seconds (certificates, 30-day uptime, Dependency-Track projects) |

## Run locally

Tooling: [uv](https://docs.astral.sh/uv/) for the two Python services (each is
its own uv project: `backend/` and `actions/` have a `pyproject.toml`, `uv.lock`
and `.python-version` 3.11, the images' Python), pnpm 10 for the frontend
(version pinned in `frontend/package.json`'s `packageManager`; `corepack enable`
or `npm i -g pnpm@10.34.9`), Node from `.nvmrc` (24.23.0, the Dockerfile's base).

```bash
make setup          # uv sync in backend/ and actions/, pnpm install in frontend/
make test           # what CI's backend, actions and frontend jobs run (lint + tests)
make build          # nuxt generate + the build check

# backend (uses ~/.kube/config when not in a cluster; without one, the k8s panels say unavailable)
cd backend
uv run pytest -q
CONTROL_PROMETHEUS_URL=http://localhost:9090 uv run uvicorn app.main:app --reload --port 8000

# frontend (dev server proxies /api to :8000)
cd frontend
pnpm dev
pnpm dev:live                           # same UI against the live API (LAN): http://127.0.0.1:3300
pnpm test && pnpm build && pnpm build:check   # what CI runs

# or the whole image
docker build -t 83rr-control . && docker run --rm --read-only --tmpfs /tmp -p 8000:8000 83rr-control
```

Dependencies: change `pyproject.toml` with `uv add`/`uv remove` (or edit it and
run `uv lock`) inside the service directory, and `pnpm add` in `frontend/`;
commit the lockfile with it. The images install exactly what the lockfiles
say (`uv sync --frozen --no-dev`, `pnpm install --frozen-lockfile`).

## Security

- The ServiceAccount has only `get/list/watch` on pods, deployments,
  replicasets, statefulsets, daemonsets, services, nodes, events,
  persistentvolumeclaims, namespaces, `networkpolicies.networking.k8s.io`
  (for the 3D map's allowed routes; homelab-k8s #74) and `applications.argoproj.io`. No
  secrets, no write verbs (`kubectl auth can-i get secrets
  --as=system:serviceaccount:control-page:control-page` → `no`). This is
  still true with v2: the buttons don't give the page any write rights.
- Writes (actions and triage) happen only in the action service, which
  accepts nothing but HMAC-signed requests from the control-page pod, checks
  the email against its allowlist and the app against its own allowlist and
  protected list, and audits every request. See "Actions and sign-in" below.
- The pod runs as non-root with a read-only root filesystem, all
  capabilities dropped; its NetworkPolicy admits the LAN, the node and pods on
  :8000 and lets it reach only DNS, the Kubernetes API, Prometheus, ntfy,
  Uptime Kuma (:3001), OpenSearch (:9200), the Dependency-Track API (:8080),
  the action service (:8001) and the edge on 192.168.1.179:443.
- The page is LAN only. The one public route is control.markcheli.com, where
  the edge passes only the MCP connector's paths (see "MCP connector" below);
  every `/mcp` call needs a token from the Google sign-in, the agent key or the k3s pod key.
- v2 sources are read-only too: OpenSearch gets only `_search` (its
  security plugin is off in this cluster, so the client code is the guard;
  `tests/test_data.py` fails on any other request), Kuma only its public
  status-page JSON and badges, Dependency-Track a key whose team holds only
  `VIEW_PORTFOLIO` (it gets 403 on `/api/v1/team`), certificates a TLS
  handshake. The only thing the app writes is its SQLite history file
  (alert triage is stored by the action service, below).
- Secrets (created out of band, never in git): `control-page-env`
  (`CONTROL_NTFY_TOKEN`) and `control-page-data` (`CONTROL_DEPTRACK_API_KEY`,
  from the Dependency-Track team "83rr-control (read-only)").

## Actions and sign-in (v2)

Sync, restart, rollback and resume auto-sync of allowlisted apps, behind a
Google sign-in limited to Mark (`CONTROL_ALLOWED_EMAILS`). The page's own
backend still has no write rights: it signs each request (HMAC, 60 s window,
single-use nonce) and hands it to a separate action service (`actions/`, image
`ghcr.io/mcheli/83rr-control-actions`) with its own narrowly scoped
ServiceAccount, admission policies, an allowlist and an audit log.

| Button | What happens |
|---|---|
| **Sync** | Argo CD sync of the app's current target |
| **Restart** | rollout restart of the app's Deployments |
| **Roll back** | pauses auto-sync and syncs to an earlier Argo CD history entry (asks for the revision and the typed app name); the app stays pinned until Resume |
| **Resume auto-sync** | turns auto-sync back on, so the latest commit and image apply again |

Signed out, the page shows no buttons. Apps not on the allowlist show as
protected. A request returns `pending` at once; the service watches the app
until it is healthy (or times out) and writes the result into the audit log,
which the Activity tab shows (who, app, action, parameters, reason, result).
Design, endpoints, scope proof and tests: [actions/README.md](actions/README.md).

## Sessions (Claude Code on the Mac mini)

The Sessions section (Operate → Sessions, `/sessions`, `/sessions/<name>`, `/sessions/checks`,
`/sessions/mac-mini`, `/sessions/how-it-works`) shows the session bus that
[session-dispatch](https://github.com/MCheli/session-dispatch) drives: what's running and what's
broken, the request path, each session's prompt, report, step-by-step activity (refused and failed
steps marked), files, git state and logs, the permission-check history with a "Run the check now"
button, and the Mac mini's own health. It replaced the separate dispatch.ops site.

- **Signed in only.** Unlike the rest of the page, every `/api/sessions*` route needs the
  signed-in owner (401 otherwise) and the POSTs need the CSRF token. Signed out, the pages show a
  sign-in card and fetch nothing. Everything else stays open on the LAN as before.
- **No new secret.** `backend/app/sessions_api.py` calls session-dispatch's status JSON API
  in-cluster (`CONTROL_SESSIONS_URL`, default
  `http://session-dispatch-status.session-dispatch.svc.cluster.local:8001`); NetworkPolicy lets
  only the control-page pods reach that port (MCheli/homelab-k8s `apps/session-dispatch`).
- **Masked twice.** session-dispatch redacts credentials; the backend masks again (tokens, keys,
  auth headers, `password=`-style assignments, URL passwords) before anything reaches the browser.
- Polls every 5 s while a Sessions page is open and visible; one session's detail every 5 s while
  it runs. Logic: `frontend/app/utils/sessions.ts` (tests in `frontend/tests/sessions.test.ts`,
  `backend/tests/test_sessions.py`). Screenshots with synthetic data:
  [docs/screenshots/sessions](docs/screenshots/sessions/README.md).

## Alert triage

So Mark can see what each alert actually was. `backend/app/incidents.py`.

- **Store**: every ntfy push (topic homelab) is copied once a minute into the
  history store (90 days; ntfy keeps 72 h): id, time, priority, title, message
  (up to 4,000 characters), tags, click, source. Each poll asks ntfy for its
  whole 72 h, so a new pod backfills them at once; rows still in that window
  are refreshed, so older rows gain the source and full message.
- **Incidents**: alerts grouped on the server. A recovery is linked to its
  failure: cron (`cron job failed/recovered: <job>`), Uptime Kuma
  (`<monitor> Down/Up [Uptime-Kuma]`), Grafana (`[FIRING:n]`/`[RESOLVED]`,
  same rule, labels equal or one a subset of the other), the UPS (`connection
  lost`/`unreachable` → `connected`, `on battery` → `back on mains`), otherwise
  the title without counts and failed/recovered words. Repeats join until a
  recovery or 24 h of quiet; a recovery links to its failure up to 7 days
  later. The incident id is its first alert's ntfy id; any alert id in it is
  accepted wherever an incident id is.
- **Triage**: status `open` (default), `investigating`, `resolved`, `ignored`,
  a note (up to 1,000 characters; required for resolved and ignored), set_by,
  via (web, `MCP agent key`, `agent-pod`, `MCP (<client>)`), set_at and the history of
  changes. "Auto-recovered" is shown as a fact beside it; an untriaged
  incident whose recovery arrived is "recovered, not reviewed". A resolved
  incident that fires again counts as needing attention. The status pill,
  Overview and phone counts include only open/investigating incidents.
- **Writes are audited**: records live in the action service's SQLite next to
  its audit log (`/v1/triage`, an audit-only action `alert-triage` that never
  touches Kubernetes, no RBAC change); one transaction writes the record, its
  history row and the audit row (Activity tab: who, from → to status, the
  note as reason, result). The page signs triage reads as `control-page` (read
  only) so its read view needs no sign-in; changes need the Google session and
  CSRF token, or an MCP token.

## Alert dispatcher (alerts → Claude)

Real alerts reach a Claude "Alert responder" within about two minutes, not only
Mark's phone (Dec 11 2026). Two halves, so the fire target's token lives only where
the one outbound call is made:

```
ntfy homelab ──stream──▶ control-page backend (alert_dispatch.py)
                          store the push, group into incidents, filter candidates
                          │ every 10 s and right after a push: POST /v1/alert-dispatch/offer
                          ▼   (HMAC-signed as "alert-dispatcher", accepted on that path only)
                         control-actions (actions/app/dispatch.py, SQLite next to the audit log)
                          triage check, debounce, recovery skip, caps, batching
                          ├─ FIRE_TARGET=bus: POST session-dispatch-responder.session-dispatch:8002
                          │    /v1/alert-responder {"key", "alerts"} → one k3s pod session (agents)
                          │  FIRE_TARGET=routine: POST api.anthropic.com/v1/claude_code/routines/{id}/fire
                          ├─ triage → investigating ("Sent to Claude (Alert responder) at …, run: k3s pod session alert-…")
                          └─ ntfy notice (priority 3, tag alert-dispatch) when held or failing
```

- **Fire target** (`FIRE_TARGET`, `bus` in the cluster): Session dispatch's alert
  responder trigger (MCheli/session-dispatch `app/responder.py`, README "Alert
  responder trigger") starts one Claude Code session as a k3s Job in `agents`. The
  prompt, backend (claude), model, no repo, no browser and a 60-minute deadline are
  fixed there (since Dec 12 2026 the responder also fixes repo-level causes through
  signed PRs merged with gh-safe-merge once CI is green; session-dispatch README
  "Repo fixes"); this service sends only the fire text and a 16-hex idempotency key,
  with a dedicated token (Secret `control-actions-alert-bus`, key `ALERT_BUS_TOKEN`;
  the same value is `session-dispatch/alert-responder`), and only control-actions
  reaches that port (NetworkPolicies on both sides). control-actions has no
  Kubernetes RBAC for it. The session is `alert-<key>`; the triage note and the
  Alerts tab link name it (`/sessions/alert-<key>`). `routine` (the Claude routine
  fire API) stays as the alternative.
- **Fixes (Dec 11 2026, Mark's yes):** the responder may restart a crash-looping
  allowlisted app or re-sync one stuck after a deploy, at most 2 per run, and records
  each as `FIX: <restart|sync> <app>, audit <id>, reason: <cause>, result:
  <healthy|failed>` in the triage note (`NEEDS MARK:` plus a Tasks item when it fails).
  Responder pods use their own MCP key (`CONTROL_MCP_RESPONDER_KEY_SHA256`, caller
  `alert-responder`). With that key the MCP layer refuses every write except triage,
  restart and sync, and marks restarts/syncs `"agent": "alert-responder"` in the
  signed body. control-actions then refuses, for those calls only: any other action,
  the responder deny list (databases and DB-named apps, Plex, ARK/game servers, Argo
  CD, edge/ingress, DNS, monitoring, control-page/control-actions, session-dispatch;
  `config.RESPONDER_DENY`), a restart that would touch a StatefulSet, the same app
  twice within an hour, and more than 4 fixes an hour. Mark's and other agents' calls
  are unaffected. Audit rows carry `agent`; `alerts_dispatch_status.responder_fixes`
  lists the last 24 h of them for the hourly check to verify. The fire text starts
  with a `Dispatched at:` line in Eastern time with the current UTC offset (the pod
  has no time zone data). Test markers: `[dispatch-test]` (set ignored) and
  `[dispatch-test-fix]` (restart server-site as a real fix, then resolved). An Argo CD
  app named `dispatch-test*` gets `[dispatch-test]` in its incident title (the test of
  the Argo path).
- **Intake**: one long-lived ntfy JSON stream (`/homelab/json?since=<last id>`, the
  claude-reader token), reconnecting with backoff; each push is written to the
  history store at once.
- **Candidates**: priority ≥ 4, not a recovery, not deploy noise (tag
  `deploy-noise`, what `alerts_recent include_noise=false` drops), not the weekly
  route tests (`OpenSearch alert test`, Kuma's `homelab [Uptime-Kuma]` /
  "Uptime Kuma alert test"), not the dispatcher's own notices. A title with
  `[dispatch-test]` is always a candidate. **Priority 3** counts too (Dec 12 2026)
  when it reports a failure or drift from Mark's own tooling: `FAILED` or `drift` in
  the title, or a result line ending in `: FAILED` (e.g. "markcheli.com catalog
  drift … catalog: FAILED", a repo fix the responder can make). Informational
  priority-3 notices (SBOM suppressions carried to a new build, updates installed)
  still don't: in the 30 days to Dec 12 those were the only two priority-3 incidents.
- **Argo CD apps** (Dec 12 2026; before, a Degraded app dispatched nothing): an app
  whose health is Degraded or Missing, or whose sync is OutOfSync, for more than
  `CONTROL_ALERT_DISPATCH_ARGO_AFTER_S` (1200 s; `0` = off) is offered as an
  incident with source `argocd` (`alert_dispatch.ArgoWatch`), through the same
  decisions and caps below. Its id is `argo_<app>_h<hash of Argo's
  health.lastTransitionTime>` or `argo_<app>_s<hash of the target revision>`, and its
  candidate time is when it crossed the 20 minutes; control-actions decides an
  argocd id once and never re-arms it (an OutOfSync episode's start is the backend's
  first sight, which a restart resets), so each episode goes at most once, across
  restarts, however long it lasts; a "." in an app name becomes "-" in the id; one already Degraded longer than
  ~35 min when first seen is never replayed. control-actions skips an argocd incident
  when the app is in `ALERT_DISPATCH_ARGO_WAITING` (`app=Tasks #n;…`, shown as
  `argo_waiting` in the status; remove an entry once its item is done) or an earlier
  episode of the same app has an open or ignored triage note starting "Waiting on
  Mark" or "NEEDS MARK" that names a Tasks item, set in the last 14 days.
- **Decisions** (control-actions): skip incidents triaged resolved, ignored or
  investigating (a resolved one that fired again goes); wait 90 s after the
  incident's first alert and skip it if its recovery came inside that window (left
  open for the check-ins); one fire carries every incident due; each incident at
  most once per 6 h; at most 4 fires an hour and 12 a day (rolling), 2 min apart;
  capped incidents are held and go with the next allowed fire, with one notice
  ("Alert dispatch held: cap reached") once a hold passes 30 min. An incident first
  seen with its newest alert older than 15 min is never fired, so a restart (or
  switching it on) doesn't replay old alerts; every decision and fire is in SQLite,
  so a restart never fires twice.
- **Errors**: 5xx and connection failures retried 3 times (2 s, 6 s); 429 waits for
  `Retry-After`; 400/401/403/404 stop firing (incidents stay open) until the
  routine credentials change or 6 h pass, with one "Alert dispatch failing: HTTP
  <code>" notice per 6 h. For the bus a 429 means the Claude session cap is full.
  A bus start that timed out is retried with the same key (the trigger returns the
  session it already started); after the last try it counts as sent. The routine API
  has no idempotency, so a timeout after its request went out (or, for both, a
  restart in the middle of a fire) counts as sent and is never resent.
- **Dry run**: without the chosen target's token (bus: `ALERT_BUS_TOKEN` from the
  optional Secret `control-actions-alert-bus`; routine: `ROUTINE_ID` and
  `ROUTINE_TOKEN` from `control-actions-alert-routine`) the same decisions are
  recorded as "would fire" and nothing is called; triage is left alone.
- **Visibility**: `/api/alerts/dispatch` (no sign-in, like the other alert reads) and
  the MCP tool `alerts_dispatch_status`: enabled, dry_run, caps, fires used this
  hour/day, can_fire_now, blocked, last_error, pending/held ids, the last fire with
  its text, recent fires and decisions with reasons. The Alerts tab marks handled
  incidents "Sent to Claude" (or "Would send" in a dry run, "Held for Claude").

| Variable (control-actions) | Default |
|---|---|
| `ALERT_DISPATCH_ENABLED` | `false` (the kill switch; the Deployment sets `true`) |
| `FIRE_TARGET` | `bus` (`routine` is the alternative) |
| `ALERT_BUS_TOKEN` / `ALERT_BUS_URL` | from the optional Secret; empty → dry run / the trigger's in-cluster URL |
| `ALERT_DISPATCH_SESSIONS_URL` | `https://server.ops.markcheli.com/sessions` (links to the session) |
| `ROUTINE_ID` / `ROUTINE_TOKEN` | routine target; from the optional Secret; empty → dry run |
| `ALERT_DISPATCH_DEBOUNCE_S` / `_PER_INCIDENT_H` | `90` / `6` |
| `ALERT_DISPATCH_MAX_PER_HOUR` / `_MAX_PER_DAY` / `_MIN_INTERVAL_S` | `4` / `12` / `120` |
| `ALERT_DISPATCH_MAX_AGE_S` / `_HOLD_NOTICE_S` / `_FAIL_NOTICE_H` | `900` / `1800` / `6` |
| `ALERT_DISPATCH_API_VERSION` | `2026-10-21` |

The backend side has `CONTROL_ALERT_DISPATCH` (`true`; `false` stops the stream and
the offers) and `CONTROL_ALERT_DISPATCH_EVERY_S` (`10`).

## MCP connector (claude.ai)

`https://control.markcheli.com/mcp`: the control plane as a claude.ai custom
connector (`backend/app/mcp_server.py`, official `mcp` SDK). The public host
(homelab-k8s `apps/edge`, `public-mcp-connectors.conf`) exposes only `/mcp`,
the OAuth endpoints, `/consent`, `/auth/callback` and `/.well-known/oauth-*`;
the page itself stays LAN-only on server.ops.

- **Sign-in**: the shared OAuth server vendored from MCheli/mcp-oauth
  (`backend/app/vendor/mcp_oauth`, v0.1.1; CI runs `check_vendored.py`; never
  edit the copy, re-vendor). Google with the page's own OAuth client and
  allowlist (`CONTROL_ALLOWED_EMAILS`). Google returns to the page's existing
  `/auth/callback`, which hands MCP sign-ins to `handle_google_callback_if_mcp`
  first; the page's own login falls through unchanged. Tokens are SQLite on
  the history volume (`/var/lib/control/mcp_oauth.db`, tables `mcp_oauth_*`).
- **Agent key**: one bearer key for scripts; the app holds only its SHA-256
  and maps it to `CONTROL_MCP_AGENT_EMAIL`.
- **Read tools** (same data as the API): `control_summary`, `control_apps`,
  `control_deploys`, `control_workloads`, `control_host`, `control_alerts`,
  `control_links`, `control_map`, `control_uptime`, `control_certs`,
  `control_backups`, `control_security`, `control_logs`, `control_metrics`,
  `control_history`, `control_actions_catalog`, `control_audit`,
  `control_audit_entry`, and `alerts_recent` (moved from homelab-mcp: same
  name, parameters and behaviour; reads ntfy as claude-reader with
  `CONTROL_NTFY_TOKEN`), and `alerts_triage_list(since="7d", status,
  include_reviewed=false, source, limit=50)`: incidents with their alerts,
  recovery link, triage state and note (see "Alert triage").
- **Log lines** (Dec 15 2026, `backend/app/logs.py`): `control_logs` only
  counts. `control_logs_search(query, source, level, since="24h", limit=50)`,
  `control_logs_tail(source, lines=100, since="7d")` and
  `control_logs_sources(since="24h")` read the lines themselves from both
  index families Fluent Bit writes: `logs-homelab-*` (pods, Docker, Plex,
  Seafile, fail2ban) and `logs-host-*` (the R630's own script and cron log
  files, container_name `host-<file>`, e.g. `host-backup`; see 83rr-poweredge
  docs/OBSERVABILITY.md). So an agent reads the backup log without sudo or
  Mark's account. Only `_search` requests; lines redacted (authorization
  headers, password/token/key values, credentials in URLs, GitHub/AWS/Slack/
  ntfy tokens, JWTs, private keys), cut at 2000 characters, an answer stops
  at 150,000 characters; `since` is at most 90 days.
- **What the page flags** (Dec 13 2026): `control_issues(include_panels=true)`
  returns every problem the page shows right now, from the same code that
  draws it (`issues.py`, `session_checks.py`): the status pill's issues
  (area `health`) and the Sessions page's "Broken" / "Needs a look" banners
  (area `sessions`), each with severity, title, detail, since, link and
  where it shows. While session-dispatch is slow or failing the session
  banners are the last known ones, `sessions_source` says `stale: true`
  (with `as_of` and the error), and a warning "Session data is stale" (or
  "Session data unavailable" when nothing is cached) is added, so old or
  missing session data never reads as all clear; plus `panel_warnings`,
  what the other tabs colour red or amber (monitors down, backups late, certificates near expiry, findings,
  error spikes, firing alerts, sources not connected).
  `control_permission_checks` is the Permission checks page: the verdict,
  the latest run, each step (outcome, error text, last passed, failing
  since) and the last 14 runs. `control_summary` carries `issues` (count,
  bad, warn, headline, titles) for a quick health read.
- **Network read tools**: `unifi_overview`, `unifi_devices`, `unifi_device`,
  `unifi_pending_devices`, `unifi_clients` (filters name, mac, ip, network,
  kind), `unifi_client`, `unifi_networks`, `unifi_wifi`, `unifi_firewall_zones`,
  `unifi_firewall_policies` (with a zone pair's ordering), `unifi_acl_rules`,
  `unifi_dns_policies`, `unifi_traffic_lists`, `unifi_wans`, `unifi_vpn`;
  `cloudflare_zones`, `cloudflare_dns_records` (filter name/type),
  `cloudflare_zone_settings`, `cloudflare_analytics`; Cloudflare security and
  traffic (read-only, see [docs/cloudflare-security.md](docs/cloudflare-security.md)):
  `cloudflare_security_overview(window)`, `cloudflare_security_events(window,
  action, source, host, country, path, limit)`, `cloudflare_security_rules`,
  `cloudflare_traffic(window)`. Previews:
  `unifi_change_preview`, `cloudflare_dns_preview` (change nothing).
- **Write tools**: `control_sync`, `control_restart`, `control_rollback`,
  `control_resume_autosync`, `alerts_triage_set(incident_id, status, note)`,
  `unifi_change_apply(confirm_token)`, `cloudflare_dns_apply(confirm_token)`.
  Each signs its request with the caller's email
  and goes through the action service exactly like the page's buttons, so its
  allowlist, protected list, admission policies and audit log all apply; the
  audit reason starts with `[MCP (<client>)]`, `[MCP agent key]` or `[agent-pod]`
  (the k3s pod key).

| Variable | Default |
|---|---|
| `CONTROL_MCP_PUBLIC_URL` | `https://control.markcheli.com` |
| `CONTROL_MCP_GOOGLE_REDIRECT_URI` | `<public URL>/auth/callback` (registered on the Google client) |
| `CONTROL_MCP_DB` | `/var/lib/control/mcp_oauth.db` |
| `CONTROL_MCP_AGENT_KEY_SHA256` | empty → no agent key |
| `CONTROL_MCP_POD_KEY_SHA256` | empty → no pod key. SHA-256 hex of a second key for the Claude Code pods on the home k3s cluster; acts as `CONTROL_MCP_AGENT_EMAIL` with the same read and write tools, audited as `agent-pod` |
| `CONTROL_MCP_AGENT_EMAIL` | the first `CONTROL_ALLOWED_EMAILS` address |
| `CONTROL_MCP_ENABLED` | `true`; `/mcp` is mounted only when Google sign-in is configured |
| `CONTROL_TZ` | `America/New_York` (alerts_recent times) |
| `FORWARDED_ALLOW_IPS` | uvicorn: proxies trusted for `X-Forwarded-For` (the Deployment sets the pod network) |

## Network: UniFi and Cloudflare

Added Dec 10 2026 in place of a separate UniFi connector that was never
deployed (its client, guards, fake API and tests moved here). Code:
`actions/app/net/` (everything that talks to UniFi or Cloudflare) and
`backend/app/mcp_net.py` + `backend/app/network.py` (tools and panels that
only sign and forward).

```
claude.ai ─▶ /mcp (control-page backend: no UniFi key, no Cloudflare token)
               │ signed with the caller's email (HMAC, as for every action)
               ▼
           control-actions ─┬─ HTTPS, pinned cert, X-API-KEY ─▶ UDM SE 192.168.1.108
           (guards, tokens, ├─ HTTPS, Bearer token ───────────▶ api.cloudflare.com/client/v4
            audit, ntfy)    └─ ntfy push on every applied change (topic homelab)
```

- **Only the action service holds the credentials** (Secrets
  `control-actions-unifi` → `UNIFI_API_KEY`, `control-actions-cloudflare` →
  `CLOUDFLARE_API_TOKEN`, `control-actions-ntfy` → `NTFY_PUBLISH_TOKEN`), so it
  does the reads too: they come back redacted (Wi-Fi passphrases, RADIUS
  secrets, VPN keys, anything key/password/token/secret-like) and the backend
  just relays them. Missing a Secret, that side answers "not configured".
- **UniFi**: the official Network Integration API only
  (`/proxy/network/integration/v1`, spec for the gateway's version saved as
  `actions/app/net/unifi_integration_v11.1.61.json`; every change body is
  validated against it). TLS is verified, not skipped: the gateway's
  self-signed certificate (`actions/app/net/unifi_gateway.pem`, CN unifi.local,
  SHA-256 `1A:0E:88:08:…:E9:87:94`, valid to 2028-04-23) is the only trust
  anchor and the hostname checked is unifi.local; any other certificate fails
  the handshake before the key is sent. Refresh the file if the gateway renews it.
- **Cloudflare**: API v4 and GraphQL; reads zones, DNS records, zone settings,
  HTTP analytics, security events, rulesets, IP access rules and bot settings
  (`actions/app/net/cloudflare_security.py`). Anything the token may not read
  answers `available: false` with `needs`, the permission as Cloudflare's token
  page names it, instead of failing. Which permission each tool needs:
  [docs/cloudflare-security.md](docs/cloudflare-security.md).
- **Changes are two steps.** `*_preview` reads the object, validates, runs the
  guards and returns a before/after diff and a confirm token, bound to the
  caller, the exact request and a hash of the object's current state (10
  minutes, single use, in memory: a restart voids it). The tool descriptions
  tell Claude to show Mark the diff and get his explicit yes first. `*_apply`
  spends the token, re-reads the object and refuses if anything changed, runs
  the guards again, sends the change, reads it back. At most 10 applied
  changes per provider per hour (counted from the audit log, so it survives a
  restart) and 60 previews.
- **Audit**: every preview and apply is an audit row (app `unifi` or
  `cloudflare`, action `unifi-preview`/`unifi-apply`/`cloudflare-preview`/
  `cloudflare-apply`, result ok/refused/pending → ok/error, the summary and
  diff, never a secret), visible in `control_audit`, `control_audit_entry` and
  the Activity tab. Every applied change is pushed to ntfy.
- **UniFi guards** (`actions/app/net/unifi_guards.py`, checked at preview and
  again at apply; anything they can't decide is refused): the 192.168.1.0/24
  LAN is never deleted, disabled, re-subnetted, re-zoned, isolated or cut off,
  and no network may overlap it; WAN is never touched (the API has no port
  forwarding or static routes either); no firewall policy or switch ACL rule
  (new, edited, deleted, disabled or reordered) may block or shadow LAN →
  gateway 443/22 or LAN ↔ 192.168.1.179/.161/.162; system-defined policies and
  their zones are never deleted or edited; the UDM SE (recognised by model, as
  it reports only "switching" and its WAN address), the USW Pro 24 and any
  switch a protected host is wired to are never restarted, the gateway's ports
  are never power-cycled, and neither is any port on a switch the R630, Mac
  mini, NAS (.201) or HA Yellow (.121) is wired to (the API doesn't say which
  port; `UNIFI_PORT_MAP` can name them); deleting or disabling a Wi-Fi
  broadcast needs `allow_wifi_disconnect=true` and the preview lists who drops.
- **Cloudflare guards** (`actions/app/net/cloudflare.py`): records for
  control, knowledge, imessage, dispatch, mcp and tasks .markcheli.com, the
  zone apex, MX, SPF, DKIM, DMARC and NS are refused unless
  `allow_protected=true`, and the preview's `would_break` says what stops
  working; a change between proxied and DNS-only is spelled out in
  `proxy_change` and as the first diff line.
- **Network**: control-actions may reach the gateway (192.168.1.108:443), ntfy
  (:8080) and public HTTPS (Cloudflare) besides the Kubernetes API (homelab-k8s
  `apps/control-actions/networkpolicy.yaml`).
- Tests: `actions/tests/test_unifi_guards.py` (every guard against a fake
  UniFi API shaped like the real one, including the real UDM SE's listing),
  `test_cloudflare.py`, `test_cloudflare_security.py` (GraphQL and rulesets
  against a fake, not-permitted paths, plan limits), `test_net_gate.py` (tokens, rate limits, audit, ntfy,
  redaction), `test_unifi_tls.py` (the pin against a real local TLS server),
  `test_net_http.py` (signatures, who may read what).

## Roadmap

### Shipped

- **v1** (read-only): Argo CD apps and deploys, pods, host metrics, ntfy
  alerts, links.
- **v2 data**: Uptime Kuma, Dependency-Track, backups, fail2ban and auth
  failures, certificates, log summary and error spikes, metric series and
  the 90-day event store (SQLite rather than Postgres: one writer, one small
  table).
- **v2 actions**: Google sign-in, Sync / Restart / Roll back / Resume
  auto-sync through the separate action service (own ServiceAccount, app
  allowlist, audit log); the page's backend stays without write rights.
- **Alert triage**: incidents with status and notes, on the page, the phone
  view and the connector.
- **MCP connector** for claude.ai with read and write tools.
- **Map**: 2D honeycomb and 3D view with host and network layers, auto tour,
  kiosk URL and mode cycle; reboot-aware health.
- **Phone**: `/mobile` summary and the Home Screen app with update check.

### Still planned

- **Off-site backup detail**: snapshot count, repository size and the
  weekly restore-test result need `offsite-backup.sh` (83rr-poweredge) to
  write them as textfile metrics; the API already has the fields.
- Grafana firing alerts as a second alert source (needs a read-only Grafana
  service account token).

## Related

- [83rr-poweredge](https://github.com/MCheli/83rr-poweredge): the server's host
  config; its cron jobs write the backup, cron and UPS metrics this page reads.
- [mcp-oauth](https://github.com/MCheli/mcp-oauth): the OAuth 2.1 server the MCP
  connector vendors for sign-in.
- [server.markcheli.com](https://server.markcheli.com)
  ([source](https://github.com/MCheli/server-site)): how the server this page
  watches is built, deployed and secured.

Built by [Mark Cheli](https://markcheli.com).
