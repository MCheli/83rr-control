// Unit tests for the 3D map's host and network layers (utils/map3dHost.ts, utils/map3dNetwork.ts; node --test).
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { CPU_SOCKETS, FRONT_BAY, SLAB_MARGIN, bayLights, cpuLayout, diskTone, edacErrors, hostLines, logLevel, memorySplit, slabLayout, stickFill, upsState } from '../app/utils/map3dHost.ts'
import { CLOUD_UNDER, CLOUD_Y, LAN_MAX_GAP, LAN_MIN_GAP, LAN_PAD_R, PARTICLE_CAP, PARTICLE_CAP_LITE, busiestRoutes, lanSide, lanSpan, netScene, onRing, particleCounts, ringAt } from '../app/utils/map3dNetwork.ts'
import { padLayout } from '../app/utils/map3dAgents.ts'

const slab = slabLayout(40, 30)

test('the slab wraps the honeycomb with a margin (deeper in front) and the drums stand behind its back edge', () => {
  assert.equal(slab.w, 40 + 2 * SLAB_MARGIN)
  assert.equal(slab.d, 30 + 2 * SLAB_MARGIN + FRONT_BAY)
  assert.equal(slab.z0, -15 - SLAB_MARGIN)
  assert.equal(slab.z1, 15 + SLAB_MARGIN + FRONT_BAY)
  assert.equal(slab.zMid, (slab.z0 + slab.z1) / 2)
  assert.ok(slab.extentD / 2 >= slab.z1 && slab.extentD / 2 >= -slab.drums[0][1], 'the centred overview frames the front and the drums')
  assert.equal(slab.drums.length, 3)
  for (const [, z] of slab.drums) assert.ok(z < slab.z0, 'behind the back edge')
  assert.equal(slab.drums[1][0], 0, 'centred')
  assert.ok(slab.drums[0][0] < 0 && slab.drums[2][0] > 0)
  assert.ok(slab.ups[0] > slab.drums[2][0] && slab.bays[0] < slab.drums[0][0])
  assert.ok(slab.extentD > slab.d, 'the overview frames the drums too')
})

test('DIMM slots: two banks of 12 in the front bay, centred on the memory label, the four sticks in fill order', () => {
  assert.equal(slab.dimms.length, 24)
  for (const d of slab.dimms) assert.ok(d.z < slab.z1 - 1 && d.z > 15, 'in front of the honeycomb')
  assert.deepEqual(
    slab.dimms.filter((d) => d.stick >= 0).map((d) => d.stick),
    [0, 1, 2, 3],
  )
  const mid = (slab.dimms[0].x + slab.dimms[23].x) / 2
  assert.ok(Math.abs(mid - slab.mem[0]) < 1e-9, 'the memory label stands over the middle of the slots')
  assert.equal(slab.dimms[0].z, slab.mem[1])
  // The four real sticks stand together in the middle (each bank's slots 1 and 2, banks mirrored), left to right.
  assert.deepEqual(
    slab.dimms.map((d, i) => (d.stick >= 0 ? i : -1)).filter((i) => i >= 0),
    [10, 11, 12, 13],
  )
  for (let i = 1; i < 24; i++) assert.ok(slab.dimms[i].x > slab.dimms[i - 1].x, 'left to right')
})

test('CPU on the left, memory on the right, well apart and clear of each other', () => {
  assert.ok(slab.cpu[0] < slab.mem[0])
  const [cpuX, memX] = slab.hw
  assert.ok(memX[0] - cpuX[1] > 4.9, `gap ${memX[0] - cpuX[1]}`)
  for (const [a, b] of slab.hw) assert.ok(a > slab.x0 && b < slab.x1, 'on the slab')
  // The whole CPU + memory group is centred on the slab.
  assert.ok(Math.abs(cpuX[0] + memX[1]) < 1e-9)
})

test('CPU: two square chips with a tile per core, centred over the CPU label, inside its x range', () => {
  const { tiles, plates } = cpuLayout(slab, 56)
  assert.equal(tiles.length, 56)
  assert.equal(plates.length, CPU_SOCKETS)
  assert.equal(new Set(tiles.map((p) => `${p.x.toFixed(3)},${p.z.toFixed(3)}`)).size, 56, 'no two tiles overlap')
  assert.ok(Math.abs((plates[0].x + plates[1].x) / 2 - slab.cpu[0]) < 1e-9, 'chips centred on the label')
  for (const p of plates) assert.ok(Math.abs(p.w - p.d) < 1, 'roughly square')
  for (const t of tiles) {
    const on = plates.some((p) => Math.abs(t.x - p.x) < p.w / 2 && Math.abs(t.z - p.z) < p.d / 2)
    assert.ok(on, `tile ${t.x},${t.z} on a chip`)
    assert.ok(t.x > slab.hw[0][0] && t.x < slab.hw[0][1])
  }
  // Half the cores on each chip.
  assert.equal(tiles.filter((t) => t.x < slab.cpu[0]).length, 28)
  assert.deepEqual(cpuLayout(slab, 0), { tiles: [], plates: [] })
})

test('sticks fill one after another: apps, then cache', () => {
  const m = { apps: 0.3, cache: 0.15, free: 0.55 }
  assert.deepEqual(stickFill(m, 0, 4), { apps: 1, cache: 1 })
  const s1 = stickFill(m, 1, 4)
  assert.ok(Math.abs(s1.apps - 0.2) < 1e-9 && Math.abs(s1.cache - 0.8) < 1e-9)
  assert.deepEqual(stickFill(m, 2, 4), { apps: 0, cache: 0 })
  assert.deepEqual(stickFill(null, 0, 4), { apps: 0, cache: 0 })
})

test('memory split adds up and survives missing data', () => {
  const m = memorySplit({ total_bytes: 1000, apps_bytes: 250, cache_bytes: 150, free_bytes: 600 })!
  assert.deepEqual(m, { apps: 0.25, cache: 0.15, free: 0.6 })
  assert.equal(memorySplit(null), null)
  assert.equal(memorySplit({ total_bytes: 0 }), null)
  const over = memorySplit({ total_bytes: 100, apps_bytes: 90, cache_bytes: 50 })!
  assert.ok(Math.abs(over.apps + over.cache + over.free - 1) < 1e-9)
})

test('disk tones: amber from 85 %, red from 90 %; /storage at 83 % stays calm', () => {
  assert.equal(diskTone(83), 'ok')
  assert.equal(diskTone(85), 'warn')
  assert.equal(diskTone(89.9), 'warn')
  assert.equal(diskTone(90), 'bad')
  assert.equal(diskTone(null), 'ok')
})

test('log levels', () => {
  assert.equal(logLevel(0, 1, 100), 0)
  assert.equal(logLevel(null, 1, 100), 0)
  assert.equal(logLevel(10, 1, 100), 0.5)
  assert.equal(logLevel(1e9, 1, 100), 1)
})

test('RAID bay lights, UPS state, ECC errors', () => {
  assert.deepEqual(bayLights({ disks_required: 6, disks_active: 6, disks_failed: 0 }), ['ok', 'ok', 'ok', 'ok', 'ok', 'ok'])
  assert.deepEqual(bayLights({ disks_required: 6, disks_active: 4, disks_failed: 1 }), ['ok', 'ok', 'ok', 'ok', 'bad', 'off'])
  assert.deepEqual(bayLights(null), [])
  assert.equal(upsState({ up: true, on_battery: false }), 'mains')
  assert.equal(upsState({ up: true, on_battery: true }), 'battery')
  assert.equal(upsState({ up: true, on_battery: true, low_battery: true }), 'low')
  assert.equal(upsState({ up: false }), null)
  assert.equal(upsState(null), null)
  assert.equal(edacErrors({ correctable: 2, uncorrectable: 1 }), 3)
  assert.equal(edacErrors(null), 0)
})

const HOST = {
  cpu: { cores: [0.1, 0.6, 0.05, 0.02], busy: 0.19, temp_c: 58.4 },
  memory: { total_bytes: 128 * 2 ** 30, apps_bytes: 31 * 2 ** 30, cache_bytes: 19 * 2 ** 30, free_bytes: 78 * 2 ** 30 },
  disks: [
    { mount: '/', used_percent: 25.4 },
    { mount: '/data', used_percent: 23.1 },
    { mount: '/storage', used_percent: 86 },
  ],
  raid: { device: 'md0', disks_required: 6, disks_active: 6, disks_failed: 0, state: 'active' },
  ups: { up: true, on_battery: false, charge_percent: 100 },
  edac: { correctable: 0, uncorrectable: 0 },
  nic: { rx_bytes_per_s: 170_000, tx_bytes_per_s: 50_000 },
}

test('host lines for the info panel', () => {
  const lines = Object.fromEntries(hostLines(HOST).map((l) => [l.k, l]))
  assert.equal(lines.CPU.v, '19 % of 4 cores · 1 busy · 58 °C')
  assert.match(lines.Memory.v, /^31\.0 GiB apps · 19\.0 GiB cache · 78\.0 GiB free$/)
  assert.equal(lines.Disks.v, '/ 25 % · /data 23 % · /storage 86 %')
  assert.equal(lines.Disks.tone, 'warn')
  assert.equal(lines.Hardware.v, 'RAID 6/6 · UPS 100 % · ECC clean')
  assert.equal(lines.Hardware.tone, undefined)
  assert.match(lines['LAN port'].v, /^↓ 166 KiB\/s · ↑ 48\.8 KiB\/s$/)
  const bad = Object.fromEntries(
    hostLines({ ...HOST, ups: { up: true, on_battery: true, charge_percent: 60 }, edac: { correctable: 1 } }).map((l) => [l.k, l]),
  )
  assert.equal(bad.Hardware.v, 'RAID 6/6 · UPS 60 % on battery · 1 ECC error')
  assert.equal(bad.Hardware.tone, 'bad')
  assert.deepEqual(hostLines(null), [])
})

test('the ring: nearest point and the way back', () => {
  const p = onRing(slab, 0, slab.z0 - 50)
  assert.equal(p.z, slab.z0 - 1.6)
  assert.equal(p.x, 0)
  const q = ringAt(slab, p.t)
  assert.ok(Math.abs(q.x - p.x) < 1e-9 && Math.abs(q.z - p.z) < 1e-9)
  const r = onRing(slab, slab.x1 + 10, 3)
  assert.equal(r.x, slab.x1 + 1.6)
  const back = ringAt(slab, r.t)
  assert.ok(Math.abs(back.z - 3) < 1e-9)
})

const cluster = (name: string, x: number, z: number, uids: string[], tx = 0) => ({
  ns: { name },
  x,
  z,
  radius: 2,
  cells: uids.map((uid, i) => ({ pod: { uid, net_tx_bytes_per_s: tx }, x: x + i, z })),
})
const CLUSTERS = [
  cluster('edge', 10, 5, ['e1']),
  cluster('tasks', -8, 0, ['t1', 't2'], 50_000),
  cluster('prometheus', 0, -6, ['p1']),
  cluster('imessage-mcp', 4, 8, ['i1'], 3000),
]
const NET = {
  edge_namespace: 'edge',
  routes_measured: true,
  routes: [
    { host: 'tasks.markcheli.com', namespace: 'tasks', lan: null, requests_per_min: 13.3 },
    { host: 'tasks-demo.markcheli.com', namespace: 'tasks', lan: null, requests_per_min: 0.7 },
    { host: 'prometheus.ops.markcheli.com', namespace: 'prometheus', lan: null, requests_per_min: 0 },
    { host: 'home.markcheli.com', namespace: null, lan: 'home-assistant', requests_per_min: 4 },
    { host: 'gone.markcheli.com', namespace: 'not-on-the-map', lan: null, requests_per_min: 9 },
  ],
  links: [
    { kind: 'app', from: { namespace: 'tasks', uids: ['t1'] }, to: { namespace: 'tasks', uids: ['t2'], whole: false } },
    { kind: 'ns', from: { namespace: 'tasks', uids: ['t1'] }, to: { namespace: 'prometheus', uids: ['p1'], whole: true } },
    { kind: 'lan', from: { namespace: 'imessage-mcp', uids: ['i1'] }, to: { lan: 'mac-mini' } },
  ],
  lan: [
    { id: 'mac-mini', name: 'Mac mini' },
    { id: 'home-assistant', name: 'Home Assistant' },
    { id: 'printer', name: 'Thermal printer' },
  ],
}

test('the network scene: uplink, one arc per routed namespace, allowed links dashed', () => {
  const s = netScene(NET, HOST, CLUSTERS, slab, () => 2)
  const kinds = s.arcs.map((a) => a.kind)
  assert.deepEqual(kinds.filter((k) => k === 'rx' || k === 'tx'), ['rx', 'tx'])
  const routes = s.arcs.filter((a) => a.kind === 'route')
  // tasks (both vhosts summed), prometheus (idle), Home Assistant; the namespace that isn't on the map is left out.
  assert.equal(routes.length, 3)
  const tasks = routes.find((a) => a.label.endsWith('tasks'))!
  const prom = routes.find((a) => a.label.endsWith('prometheus'))!
  assert.ok(tasks.level > 0 && prom.level === 0)
  assert.ok(routes.every((a) => !a.dashed))
  const allowed = s.arcs.filter((a) => a.kind === 'allowed')
  assert.equal(allowed.length, 3)
  assert.ok(allowed.every((a) => a.dashed))
  // The flow hint on an allowed link is the source's own transmit bytes.
  assert.ok(allowed[0].level > 0)
  // LAN markers only for devices something reaches; the printer is listed but nothing on the map reaches it.
  assert.deepEqual(s.lan.map((l) => l.id).sort(), ['home-assistant', 'mac-mini'])
  // The uplink stands straight over the edge namespace: in comes down, out goes up, both vertical.
  assert.ok(s.uplink)
  assert.deepEqual([s.uplink.cloud[0], s.uplink.cloud[2]], [10, 5])
  assert.equal(s.uplink.cloud[1], CLOUD_Y)
  assert.ok(s.uplink.base[1] > 2 && s.uplink.base[1] < CLOUD_Y)
  const rx = s.arcs.find((a) => a.kind === 'rx')!
  const tx = s.arcs.find((a) => a.kind === 'tx')!
  assert.ok(rx.p0[1] > rx.p2[1] && tx.p0[1] < tx.p2[1])
  for (const a of [rx, tx]) assert.ok(a.p0[0] === a.p2[0] && a.p0[2] === a.p2[2] && a.p1[0] === a.p0[0], 'vertical')
  // The bit stream meets the (smaller) cloud's underside.
  assert.equal(rx.p0[1], CLOUD_Y - CLOUD_UNDER)
  // Every link between namespaces carries its ends for the streets; only links inside one namespace are arcs.
  for (const a of [...routes, ...allowed]) {
    const inside = !a.from
    assert.equal(!a.to, inside)
    if (inside) assert.ok(a.p1[1] > Math.max(a.p0[1], a.p2[1]), 'a link inside a namespace arcs over its columns')
  }
  assert.ok(routes.every((a) => a.from === 'edge'))
})

// How far a circle (a LAN device's pad) is from a rectangle; <= 0 = they overlap.
const rectGap = (x: number, z: number, r: number, [x0, x1, z0, z1]: number[]) => Math.hypot(Math.max(x0 - x, 0, x - x1), Math.max(z0 - z, 0, z - z1)) - r

test('LAN devices: all on the left side, evenly spaced, clear of storage, CPU, memory, namespaces and the landing pad', () => {
  for (const [w, h] of [
    [8, 8],
    [16, 12],
    [40, 30],
    [90, 60],
  ]) {
    const s = slabLayout(w, h)
    // What else stands on or round the slab (footprints on the floor, with a little room).
    const keepOut: [string, number[]][] = [
      // The honeycomb's namespaces and their columns.
      ['namespaces', [-Math.max(8, w) / 2, Math.max(8, w) / 2, -Math.max(8, h) / 2, Math.max(8, h) / 2]],
      // The storage: the drums behind the back edge, the bay lights along it (up to 12, 0.62 apart), the UPS.
      ...s.drums.map((d, k): [string, number[]] => [`drum ${k}`, [d[0] - s.drumDims[k].r, d[0] + s.drumDims[k].r, d[1] - s.drumDims[k].r, d[1] + s.drumDims[k].r]]),
      ['bay lights', [s.bays[0] - 12 * 0.62, s.bays[0] + 0.4, s.z0 - 0.5, s.z0 + 0.5]],
      ['UPS', [s.ups[0] - 0.8, s.ups[0] + 0.8, s.ups[1] - 1, s.ups[1] + 1]],
      // The CPU and the memory in the front bay.
      ...s.hw.map(([a, b], k): [string, number[]] => [k ? 'memory' : 'CPU', [a, b, s.cpu[1] - 1.8, s.cpu[1] + 1.8]]),
      // The drones' landing pad (a phone's is narrower; the full one covers it).
      ['landing pad', (({ x0, x1, z0, z1 }) => [x0, x1, z0, z1])(padLayout(s))],
    ]
    for (const n of [1, 2, 5, 9, 16]) {
      const pts = lanSide(s, n)
      assert.equal(pts.length, n)
      const [za, zb] = lanSpan(s)
      for (const p of pts) {
        assert.ok(p.x + LAN_PAD_R < s.x0, `${w}x${h}, ${n}: left of the slab`)
        assert.ok(p.z >= za - 1e-9 && p.z <= zb + 1e-9, `${w}x${h}, ${n}: within the side's span`)
        for (const [what, box] of keepOut) assert.ok(rectGap(p.x, p.z, LAN_PAD_R, box) > 0.2, `${w}x${h}, ${n}: a device on ${what}`)
      }
      // Never on each other, and evenly spaced down each column.
      for (let i = 0; i < n; i++) for (let j = i + 1; j < n; j++) assert.ok(Math.hypot(pts[i].x - pts[j].x, pts[i].z - pts[j].z) >= LAN_MIN_GAP - 1e-9)
      const col = pts.filter((p) => p.x === pts[0].x).map((p) => p.z)
      for (let i = 2; i < col.length; i++) assert.ok(Math.abs(col[i] - col[i - 1] - (col[1] - col[0])) < 1e-9, 'even')
      if (col.length > 1) assert.ok(col[1] - col[0] <= LAN_MAX_GAP + 1e-9)
    }
  }
})

test('LAN devices in the scene stand on the left side in the order of the namespaces that reach them', () => {
  const s = netScene(NET, HOST, CLUSTERS, slab, () => 2)
  assert.ok(s.lan.every((l) => l.x < slab.x0))
  // mac-mini is reached from imessage-mcp (z 8), home-assistant from the edge (z 5): back to front.
  assert.deepEqual(
    s.lan.map((l) => l.id),
    ['home-assistant', 'mac-mini'],
  )
  assert.ok(s.lan[0].z < s.lan[1].z)
  assert.equal(lanSide(slab, 0).length, 0)
})

test('without the edge namespace there is no uplink and no routes', () => {
  const s = netScene(NET, HOST, CLUSTERS.filter((c) => c.ns.name !== 'edge'), slab, () => 2)
  assert.equal(s.uplink, null)
  assert.ok(s.arcs.every((a) => a.kind === 'allowed'))
})

test('particles: none on idle arcs, a third on phones, never over the cap', () => {
  const s = netScene(NET, HOST, CLUSTERS, slab, () => 2)
  const full = particleCounts(s.arcs)
  const lite = particleCounts(s.arcs, true)
  s.arcs.forEach((a, i) => {
    if (a.level === 0) assert.equal(full[i], 0)
    else assert.ok(full[i] >= 1 && lite[i] >= 1 && lite[i] <= full[i])
  })
  const many = Array.from({ length: 400 }, () => ({ ...s.arcs[0], level: 1 }))
  assert.ok(particleCounts(many).reduce((a, b) => a + b, 0) <= Math.max(PARTICLE_CAP, many.length))
  assert.ok(particleCounts(many, true).reduce((a, b) => a + b, 0) <= Math.max(PARTICLE_CAP_LITE, many.length))
})

test('busiest routes for the info panel', () => {
  assert.deepEqual(busiestRoutes(NET, 2), [
    { host: 'tasks', rpm: 13.3 },
    { host: 'gone', rpm: 9 },
  ])
  assert.deepEqual(busiestRoutes(null), [])
})
