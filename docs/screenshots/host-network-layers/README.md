# 3D map: host and network layers (live)

Taken from the deployed site (https://server.ops.markcheli.com, build
`fc511c88`, image `ghcr.io/mcheli/83rr-control@sha256:24bf86cb…` from #38) on
2026-12-09 with headless Chrome (Playwright, ANGLE/Metal on the Mac mini).

| File | What |
|---|---|
| `kiosk-overview-1920x1080.png` | Kiosk (`/?view=3d&kiosk=1`), first overview stop: the slab with the CPU rim (orange/blue on the left is the memory band on the top edge), drums at the back, the LAN mast top right with its in/out streams into `edge`, edge→app arcs, dashed allowed routes, LAN devices on the floor ring |
| `kiosk-namespace-1920x1080.png` | A namespace stop (OpenSearch): close up, the CPU rim segments along the slab edge and the slab's side |
| `kiosk-host-stop-1920x1080.png` | The new host stop: drums for `/storage` 83 %, `/data` 23 %, `/` 25 % with I/O ticks, the UPS block, the six RAID bay lights, and the info panel for the R630 |
| `page-3d-1920x1080.png` | The normal page in 3D: the legend's Host and Network parts with their on/off toggles |
| `phone-390x844.png` | Phone: layers on, fewer particles, no labels on the slab |

## Storage sizes (round 4, mocked data)

Local build with mocked API data (a small Node server answering `/api/*` from fixtures; nothing live), headless
Chrome on the Mac mini, 2026-12-09. The mocked volumes: `/` 98.4 GB with 73.5 GB free, `/data` 1.97 TB with
1.52 TB free, `/storage` 4.96 TB with 842 GB free. The pods, apps and alerts are made up too, so the overview
panel's Argo CD and deploy numbers are empty.

| File | What |
|---|---|
| `storage-host-stop-1920x1080.png` | Kiosk host stop: each drum labelled with its size, used, free and used %; the info panel's new storage table |
| `storage-drums-crop.png` | The drums close up: `/storage · 4.96 TB` / `4.12 TB used · 842 GB free · 83 %`, `/data · 1.97 TB` / `450 GB used · 1.52 TB free · 23 %`, `/ · 98.4 GB` / `24.9 GB used · 73.5 GB free · 25 %` |
| `storage-panel-crop.png` | The host stop's panel: `/STORAGE 83 %` with `4.12 TB of 4.96 TB used`, then the table per volume and the total (7.03 TB, 4.59 TB used, 2.44 TB free, 65 %) |
| `storage-overview-1920x1080.png` | Kiosk overview: the same labels from the overview distance, clear of each other, the UPS and the RAID lights |
| `storage-phone-390x844.png` | Phone: still no labels on the slab |

Sizes are decimal (GB, TB; 1000-based) to three figures, like `df -H`. Used = size − available, so used + free =
size and used / size is the used % shown. The drum, UPS and RAID labels move up on screen when they would
overlap another label.

Fast soak of this build on the mocked data (60 cycles, as below):

| | start | cycle 1 | cycle 10 | cycle 30 | cycle 60 |
|---|---|---|---|---|---|
| live geometries | 25 | 25 | 25 | 25 | 25 |
| shader programs | 19 | 19 | 19 | 19 | 19 |
| textures | 1 | 1 | 1 | 1 | 1 |
| canvases | 1 | 1 | 1 | 1 | 1 |
| slab labels | 11 | 11 | 11 | 11 | 11 |
| DOM nodes | 937 | 1003 | 1014 | 1014 | 1014 |
| JS listeners | 91 | 104 | 110 | 110 | 110 |
| JS heap (MB) | 9.5 | 11.2 | 13.0 | 13.9 | 15.0 |

## Drums sized by capacity (round 4b, mocked data)

Same local setup as above, with the volumes at their real sizes: `/` 105 GB, `/data` 1.00 TB, `/storage` 4.96 TB
(roughly 1 : 10 : 50). Each drum's radius and height scale by the cube root of its capacity relative to the
largest volume (so the drums' volumes follow the capacities), with a floor of 40 % of full size so the system
disk stays visible. A volume without a size keeps the old fixed size, and one volume alone gets the full size.

| Volume | Size | Cube root of share | Radius | Height |
|---|---|---|---|---|
| `/storage` | 4.96 TB | 1.00 | 1.75 | 5.20 (as before) |
| `/data` | 1.00 TB | 0.59 | 1.03 | 3.05 |
| `/` | 105 GB | 0.28 → 0.40 (floor) | 0.70 | 2.08 |

The drums stand 1.0 apart and 1.0 behind the slab's back edge, the row centred; the UPS stays 1.6 right of the row
and the RAID lights end 1.0 left of it, and the RAID label now sits over the middle of the lights. Each drum's label
sits 0.5 above its own top, the I/O ticks start on its own top, and the fill is the used % of its own height.

| File | What |
|---|---|
| `drum-capacity-host-stop-1920x1080.png` | Kiosk host stop: `/storage` dominates, `/data` mid-sized, `/` small but clear, each with its label above it; the info panel's storage table |
| `drum-capacity-drums-crop.png` | The drums, UPS and RAID lights close up from the host stop |
| `drum-capacity-closeup-1920x1080.png` | A closer view of the three drums (kiosk, camera moved in by `__map3dLook`) |

Fast soak of this build on the mocked data (60 cycles, as below):

| | start | cycle 1 | cycle 10 | cycle 30 | cycle 60 |
|---|---|---|---|---|---|
| live geometries | 25 | 25 | 25 | 25 | 25 |
| shader programs | 19 | 19 | 19 | 19 | 19 |
| textures | 1 | 1 | 1 | 1 | 1 |
| canvases | 1 | 1 | 1 | 1 | 1 |
| slab labels | 11 | 11 | 11 | 11 | 11 |
| DOM nodes | 937 | 1003 | 1014 | 1014 | 1014 |
| JS listeners | 91 | 104 | 110 | 110 | 110 |
| JS heap (MB) | 9.0 | 10.9 | 13.9 | 14.6 | 15.1 |

## Frame rate

Kiosk at 1920×1080 in headed Chrome on the Mac mini (Apple M6, 100 Hz display):
**100 fps** averaged over 60 s on the live site (98.5 fps with both layers
switched off on the local build, 99.9 with them on: the display's cap either
way). Headless Chrome throttles requestAnimationFrame to ~15 fps whatever is
drawn, so headless numbers say nothing about cost.

## Fast soak (rebuilds and mode changes)

Local build of #38 against live data, headless Chrome 1920×1080. Each cycle
leaves the map for /overview and comes back (the 3D view and both layers are
disposed and built again, a new WebGL context), clicks through all six colour
modes, and switches both layers off and on. Samples after a forced GC:

| | start | cycle 1 | cycle 10 | cycle 30 | cycle 60 |
|---|---|---|---|---|---|
| live geometries | 24 | 24 | 24 | 24 | 24 |
| shader programs | 18 | 18 | 18 | 18 | 18 |
| textures | 0 | 0 | 0 | 0 | 0 |
| canvases | 1 | 1 | 1 | 1 | 1 |
| slab labels | 13 | 13 | 13 | 13 | 13 |
| DOM nodes | 1009 | 1075 | 1087 | 1087 | 1087 |
| JS listeners | 91 | 104 | 110 | 110 | 110 |
| JS heap (MB) | 9.9 | 11.4 | 14.7 | 15.0 | 15.6 |

The same soak on the site before #38 (no layers): heap 8.5 → 10.5 (cycle 1) →
12.2 (10) → 13.2 (30) → 13.2 (50), DOM 990 and listeners 108 flat from cycle 10.

## Kiosk soak (2 hours, live)

`/?view=3d&kiosk=1` on the live site in headless Chrome 1920×1080 for 125
minutes (19:16–21:21 UTC), the tour, mode cycle and both layers running, one
sample every 5 minutes after a forced GC (26 samples):

| | start | +30 min | +60 min | +90 min | +125 min | range over the run |
|---|---|---|---|---|---|---|
| JS heap (MB) | 8.6 | 11.4 | 10.6 | 9.9 | 10.6 | 8.6–11.4; 9.9–11.4 after the first 10 min |
| live geometries | 24 | 23 | 24 | 24 | 24 | 23–24 (rings come and go) |
| shader programs | 18 | 18 | 19 | 19 | 19 | 18–19 (one more ring variant compiled at +40 min, then flat) |
| textures | 0 | 0 | 0 | 0 | 0 | 0 |
| canvases | 1 | 1 | 1 | 1 | 1 | 1 |
| slab labels | 13 | 13 | 13 | 13 | 13 | 13 |
| DOM nodes | 686 | 684 | 675 | 675 | 675 | 672–708 (the info panel's content varies by stop) |
| JS listeners | 52 | 52 | 52 | 52 | 52 | 52 |

Nothing grows over the two hours.
