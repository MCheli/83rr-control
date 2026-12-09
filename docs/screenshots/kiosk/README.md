# Kiosk (2026-12-09)

- `kiosk-3d-1920x1080.png`: the kiosk URL (`/?view=3d&kiosk=1`) as of #26: no page chrome, auto tour, status line bottom right.

## Mode cycle (#29)

The kiosk steps through the colour modes (Health every other slot) and between 3D and 2D alongside the camera tour. Taken with `/?view=3d&kiosk=1&modes=health,cpu&views=3d,2d&dwell=10` so four slots fit in 40 s; the default is all six modes at 25 s.

- `kiosk-cycle-health-3d-1920x1080.png`: Health in 3D, tour on the overview; the mode label with its legend and countdown bar at the top.
- `kiosk-cycle-cpu-3d-1920x1080.png`: CPU in 3D, the tour on a namespace that alerts named, with the alert panel top right (incident title, FIRING since, review status and triage note).
- `kiosk-cycle-health-2d-1920x1080.png`: the 2D phase in Health colours: bigger tiles centred on the screen.
- `kiosk-cycle-cpu-2d-1920x1080.png`: the 2D phase in CPU colours.

## Info panel (#31)

While the auto tour is on, a panel on the right says what the stop is; the camera keeps the namespace centred in the space left of it. Default kiosk URL (`/?view=3d&kiosk=1`, 3D only now), main at 2f9cf37, live API JSON from 16:5x UTC.

- `kiosk-info-alerts-1920x1080.png`: a namespace alerts named (argocd): description, pods and health, memory and limit, CPU, restarts ("all at the node boot"), age, last deploy, Argo CD, and the alert incident with its review status and triage note.
- `kiosk-info-namespace-1920x1080.png`: a namespace without alerts (asa, the ARK server), in the Network colours.
- `kiosk-info-cluster-1920x1080.png`: an overview stop: the whole server, with the newest deploy (what it changed) and the namespaces alerts named.

All shots here, these and the earlier ones: the deployed build (main at 4b26b66 for #29/#30, 2f9cf37 for #31) served from 127.0.0.1 with the live API's JSON fetched by curl a minute earlier, in headless Chrome: the Mac mini's Playwright browser can't reach LAN addresses (macOS Local Network privacy; curl and ssh are exempt).
