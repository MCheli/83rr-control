# Reboot-aware restart health and kiosk (2026-12-09)

After the Dec 9 kernel-update reboot (node booted 12:41:51Z) every pod had one restart and the 3D views went red; #26 leaves restarts within 15 min of the boot out of `restarting` once the pod is ready again (live after the deploy: `restarting` 0, `boot_restarted` 61, `restarts_total` 71). Taken with Playwright at about 14:00Z.

- `reboot-health/ambient-cluster3d-health-2560x1440.png`: the ambient display's Cluster 3D slide (1.5.3) in its Health colour phase (`?slide=server3d&t=14`), live data: 63 healthy, no restart rings, RESTARTS 71 not highlighted.
- `reboot-health/control-map-3d-health-1440x900.png`: the Map in 3D, Health colours (`/?view=3d&metric=health`), with the Full screen button.
- `kiosk/kiosk-3d-1920x1080.png`: the kiosk URL (`/?view=3d&kiosk=1`): no page chrome, auto tour, status line bottom right.

The two control page shots are the deployed build (main at f14aae8) served from 127.0.0.1 with the live API's JSON fetched by curl a minute earlier: the Mac mini's Playwright browser gets ERR_ADDRESS_UNREACHABLE for LAN addresses (macOS Local Network privacy; curl and ssh are exempt).
