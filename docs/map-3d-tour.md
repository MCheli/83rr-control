# The 3D map's auto tour

The auto tour (`frontend/app/components/ClusterMap3D.vue`, order from `frontend/app/utils/tour.ts`) moves the
camera every 12 s. It runs on the kiosk (`/?view=3d&kiosk=1`), in Full screen and when the page's
**Auto tour** button is on; any drag, tap or scroll stops it (the kiosk picks it up again after a minute).

## How it picks the next stop

| Stop | When |
| --- | --- |
| Overview (the whole server) | every 5th stop |
| Host ("THE R630": drums, bay lights, UPS) | every other overview, when the host layer is on |
| Active namespace | failing pods (weight 10+), not-ready pods (6+), alerts naming it in the last 24 h (4+), an Argo CD deploy or a rollout in the last 6 h (2 to 6, newer more) |
| Session (a drone) | each live session (running, waiting, blocked): blocked 6, waiting 5, running 3 to 4.5 by tool calls a minute |
| Quiet namespace | one stop in four while anything is active, every stop when nothing is |

- At most every other stop is a drone, so many sessions can't crowd out alerts and deploys.
- Within each group: weighted round robin, the highest *weight × stops since its last visit* wins and
  anything never visited goes first. Urgent things come round more often; everything comes round.
- Quiet namespaces rotate in layout order (no longer biggest memory first), so the whole cluster gets seen.
- The first content stop prefers an active namespace, the next a drone: a live session comes up about
  24 s into the tour.
- The next stop is worked out once, at the stop boundary, from what the page has then (`/api/map`,
  `/api/deploys`, alert counts, `/api/agents3d`); the 5 s polls in between never reshuffle the tour.
- No drone stops while the agents layer is switched off. Phones (lite) get them too.

## A session stop

The camera glides to the drone and follows it round its orbit for the whole stop, looking up to its
height; if the drone finishes (and flies to the landing pad) or leaves the map mid-stop the tour moves
on. Drones on the landing pad (sessions that finished today) are never stops. The HUD reads
`AUTO TOUR ▸ SESSION <NAME>` (`AUTO TOUR ▸ A SESSION` in privacy mode). The drone's info panel opens with
a **Working on** caption under the name, for example:

> Working on
> Change the 3D map's auto tour in 83rr control so it spends its time on what is active right now
> (alerts, recent deploys, live agent…

The same panel and caption show when a drone is clicked or tapped (the tour then stops). On a phone the
caption is cut to three lines.

## The `about` field

`GET /api/agents3d` gives each session an optional `about`: one line of at most 140 characters. The
backend's activity worker (`backend/app/agents3d.py`) already reads each live session's detail from
session-dispatch every 30 s for its activity numbers; `about` comes from that same read (a blocked
session, which the worker otherwise skips, is read once). It is a title or summary if the detail ever
carries one, else the first sentence of the task brief's Task section, with "Task:" style prefixes
dropped, anything that looks like a file path removed, whitespace collapsed, cut on a word boundary with
an ellipsis and credential-masked. Never more of the prompt than that, never reports or logs.

Like the rest of the read API, `/api/agents3d` is public on the LAN. In privacy mode (the ambient
display's kiosk, `?privacy=1` or the embed's postMessage toggle) the map never renders `about` or the
session's name: the panel says "Details hidden in privacy mode".

## The walkthrough

`&walk=1` (or the 3D view's Walkthrough button) swaps the tour for a fixed walk past every building:
`utils/walkthrough.ts` plans the route (serpentine over the layout's rows, nearest-next inside a namespace) and
its timing (glide `TRAVEL_S` + distance / `SPEED`, linger `DWELL_S`, overview `OVERVIEW_S` at the end of a lap),
and `ClusterMap3D.vue` moves the camera along it each frame. The route is planned again when pods come or go and
the walk carries on from the building it was at. `Map3DWalkHud.vue` draws the server metrics panel and the
building card.

## What the buildings show at every stop

The tour doesn't change what the scene shows. Each pod's building keeps one colour, its status (green healthy,
yellow starting, orange not ready, red failing, gray completed), and the colours never cycle, on the kiosk or
anywhere else. The rest is drawn on the building all the time (`frontend/app/utils/map3dCity.ts`): height =
memory in use, a dashed wire scaffold up to the memory limit, lit windows = CPU, roof pips = restarts (a spire
for 6 or more), an antenna = log lines a minute over 15 min (tip amber with warnings, red with errors), the band
round the roof edge = network traffic. At a namespace stop its buildings also get plaques with the numbers
(CPU, MEM, restarts, logs/min).
