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

## Capacity-sized drums, live (2026-12-11)

Taken from the deployed site (build `bcf564a6`, origin/main at the time contained #43's merge `9a3e3ac`) on
2026-12-11 00:52–00:56 UTC with headless Chrome 1920×1080 (Playwright 1.66, Chrome 159, ANGLE/Metal on the Apple
M6), against live `/api/host3d`. Camera moves after the host stop use `window.__map3dLook`.

| File | What |
|---|---|
| `live-host-stop-1920x1080.png` | The tour's own host stop (reached 61 s into the tour) with the R630 info panel and its storage table |
| `live-host-panel-crop.png` | The info panel alone |
| `live-drums-closeup-1920x1080.png` | The three drums from behind: `/storage` largest, `/data` mid, `/` smallest, each labelled; UPS and RAID 6/6 |
| `live-cpu-memory-1920x1080.png` | The front bay: the two CPU chips (56 tiles) and the memory DIMM banks with their labels |
| `live-overview-1920x1080.png` | A wide overview: slab, drums, the cloud over `edge` with its LAN PORT label, the floor ring |
| `live-uplink-crop.png` | A crop of the overview around the cloud uplink |

Live labels against `/api/host3d` at the time (decimal units, used = size − available):

| Volume | API size / avail | Label | Panel row |
|---|---|---|---|
| `/` | 105.09 GB / 78.20 GB | `/ · 105 GB` · `26.9 GB used · 78.2 GB free · 26 %` | 105 GB · 26.9 GB · 78.2 GB · 26 % |
| `/data` | 1006.3 GB / 762.6 GB | `/data · 1.01 TB` · `244 GB used · 763 GB free · 24 %` | 1.01 TB · 244 GB · 763 GB · 24 % |
| `/storage` | 4959.8 GB / 841.8 GB | `/storage · 4.96 TB` · `4.12 TB used · 842 GB free · 83 %` | 4.96 TB · 4.12 TB · 842 GB · 83 % |
| Total | | | 6.07 TB · 4.39 TB · 1.68 TB · 72 % |

CPU label `56 CORES` (API: 56 cores), memory label `128 GiB` (4 × 32 GiB), `RAID 6/6` (md0 6 of 6 active), `UPS 100 %`.
No two host/network labels overlap on screen at the host stop, the drum close-up, the front bay or the overview
(bounding boxes of the labels at opacity > 0.3). They can still cross namespace names and the floor ring's labels
(e.g. THERMAL PRINTER drawn across the `/data` drum from behind); only the drum, UPS and RAID labels are nudged.

Frame rate: 60 fps (3601 frames in 60 s) at 1920×1080 in this headless Chrome, with a real Metal GPU this time. The
headless cap is 60, so this says the scene keeps up, not what it costs; headed Chrome on the 100 Hz display measured
100 fps earlier (above).

## Kiosk soak (2 hours, live, 2026-12-11)

`/?view=3d&kiosk=1` on the live site, headless Chrome 1920×1080, the normal kiosk cycle and auto tour, no mocks,
00:56–02:57 UTC, one sample every 5 minutes after a forced GC (25 samples):

| | start | +15 min | +30 min | +60 min | +90 min | +120 min | range over the run |
|---|---|---|---|---|---|---|---|
| JS heap (MB, CDP) | 8.2 | 9.5 | 9.4 | 8.6 | 9.8 | 9.1 | 8.1–10.1 |
| live geometries | 26 | 26 | 26 | 26 | 26 | 25 | 25–27 (rings come and go) |
| shader programs | 20 | 21 | 21 | 21 | 21 | 21 | 20–21 (one more variant at +5 min, then flat) |
| textures | 1 | 1 | 1 | 1 | 1 | 1 | 1 |
| canvases | 1 | 1 | 1 | 1 | 1 | 1 | 1 |
| DOM nodes (CDP) | 753 | 728 | 777 | 767 | 776 | 775 | 725–785 (varies with the stop) |
| JS listeners | 49 | 43 | 49 | 49 | 49 | 49 | 43–49 |
| status line | 6s ago | 5s ago | 5s ago | 5s ago | 0s ago | 1s ago | always fresh, never stale |

No page errors or console errors. One reload: at 02:06:29 UTC the update check picked up a new build (`db1f22a0`,
manifest 02:04:28 UTC) and reloaded the page; it came back on its own and the samples after it match the ones
before. No daily reload in the window. Nothing grows over the two hours.
