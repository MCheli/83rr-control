// The 3D map's network layer (utils/map3dLayers.ts draws it) from /api/net3d and /api/host3d. Pure functions.
//   uplink        a small cloud straight above the edge namespace (nginx) and a vertical stream of bits between
//                 them: the host's LAN port, in coming down, out going up (log-scaled density). MEASURED
//                 (cAdvisor, eno*).
// Links between namespaces are drawn along Tron streets (utils/map3dStreets.ts); an Arc here carries its ends
// (from / to) for that, and only the links inside one namespace are drawn as the small arcs themselves.
//   edge routes   from the edge namespace to every namespace (or LAN device) it proxies, from the vhost map
//                 in homelab-k8s apps/edge/conf.d; trails = MEASURED requests/min per route from the edge's
//                 access log. Idle routes stay faint. Without the log counts: the streets only, "configured routes".
//   allowed       dashed faint links from the NetworkPolicies' egress rules: app -> its own database, one namespace
//                 to another, a pod to a LAN device. The flow hint on them is the SOURCE pods' own transmit
//                 bytes (cAdvisor), not traffic on that link: there is no pod-to-pod flow data on this cluster.
//   home network  a marker per LAN device the policies name, all on the floor along the slab's LEFT side (-x), with a
//                 faint rail: the side at a right angle to both the storage (drums, bays, UPS behind the back edge,
//                 -z) and the CPU and memory (the front bay, +z). The right side (+x) holds the drones' landing pad
//                 (utils/map3dAgents.ts padLayout), so each has a side of its own and nothing overlaps.

import { FRONT_BAY, SLAB_MARGIN, SLAB_T, logLevel, type Slab } from './map3dHost.ts'

export type ArcKind = 'rx' | 'tx' | 'route' | 'allowed'
export type Vec3 = [number, number, number]

export interface Arc {
  kind: ArcKind
  p0: Vec3
  p1: Vec3
  p2: Vec3
  /** 0..1: how many particles run along it (0 = the arc alone). */
  level: number
  /** Dashed = an allowed route (configured), solid = traffic we measure. */
  dashed: boolean
  /** For the info panel and tests. */
  label: string
  /** The namespaces (or LAN pad) it joins, for the street routing (utils/map3dStreets.ts); none inside a namespace. */
  from?: string
  to?: { ns: string } | { lan: [number, number] }
}

export interface LanMark {
  id: string
  name: string
  x: number
  z: number
}

export interface NetScene {
  arcs: Arc[]
  lan: LanMark[]
  /** The uplink: `base` just over the edge namespace's tallest column, the cloud straight above it. */
  uplink: { base: Vec3; cloud: Vec3 } | null
  ring: { off: number; y: number }
}

/** Where the home-network rail (and the first column of LAN devices) runs: this far outside the slab's left edge. */
export const RING_OFF = 1.6
/** A LAN device's floor pad radius (utils/map3dLayers.ts draws it), the least spacing between two along the side,
 *  the most (a few devices spread out no further than this), and the spacing between columns when one isn't enough. */
export const LAN_PAD_R = 0.75
export const LAN_MIN_GAP = 2.4
export const LAN_MAX_GAP = 5
export const LAN_COL_GAP = 3.4

/** The z range LAN devices use on the left side: the honeycomb's depth, clear of the back edge's bay lights (and the
 *  drums behind it) and of the front bay's CPU and memory. */
export function lanSpan(s: Slab): [number, number] {
  return [s.z0 + SLAB_MARGIN, s.z1 - SLAB_MARGIN - FRONT_BAY]
}

/**
 * Where n LAN devices stand: on the floor along the slab's left side (-x), RING_OFF out, evenly spaced and centred
 * in lanSpan (at most LAN_MAX_GAP apart). When they don't fit LAN_MIN_GAP apart, more columns open further out
 * (LAN_COL_GAP apart), filled in turn (device k: column k % cols, row k / cols), all columns sharing the rows. In
 * order: back (-z) to front.
 */
export function lanSide(s: Slab, n: number): { x: number; z: number }[] {
  if (n <= 0) return []
  const [za, zb] = lanSpan(s)
  const span = Math.max(0, zb - za)
  const perCol = Math.max(1, Math.floor(span / LAN_MIN_GAP) + 1)
  const cols = Math.ceil(n / perCol)
  const rows = Math.ceil(n / cols)
  const gap = rows > 1 ? Math.min(LAN_MAX_GAP, span / (rows - 1)) : 0
  const mid = (za + zb) / 2
  const out: { x: number; z: number }[] = []
  for (let k = 0; k < n; k++) {
    const c = k % cols
    const r = Math.floor(k / cols)
    out.push({ x: s.x0 - RING_OFF - c * LAN_COL_GAP, z: mid + (r - (rows - 1) / 2) * gap })
  }
  return out
}
const RING_Y = -SLAB_T + 0.04
/** The uplink cloud's height over the slab top, and how far apart the in and out streams run. */
export const CLOUD_Y = 15
/** How far below its centre the (small) cloud's underside is: where the bit stream meets it. */
export const CLOUD_UNDER = 0.6
const STREAM_GAP = 0.32

interface CellLike {
  pod: { uid: string; net_tx_bytes_per_s?: number | null; host_network?: boolean | null }
  x: number
  z: number
}
interface ClusterLike {
  ns: { name: string }
  x: number
  z: number
  radius: number
  cells: { pod: any; x: number; z: number }[]
}

/** The nearest point on the ring (a rectangle RING_OFF outside the slab) to (x, z), and how far along it runs. */
export function onRing(s: Slab, x: number, z: number, off = RING_OFF): { x: number; z: number; t: number } {
  const x0 = s.x0 - off
  const x1 = s.x1 + off
  const z0 = s.z0 - off
  const z1 = s.z1 + off
  const cx = Math.max(x0, Math.min(x1, x))
  const cz = Math.max(z0, Math.min(z1, z))
  // Distance to each edge from the clamped point: snap to the closest edge.
  const d = [cz - z0, x1 - cx, z1 - cz, cx - x0]
  const k = d.indexOf(Math.min(...d))
  const w = x1 - x0
  const h = z1 - z0
  if (k === 0) return { x: cx, z: z0, t: cx - x0 }
  if (k === 1) return { x: x1, z: cz, t: w + (cz - z0) }
  if (k === 2) return { x: cx, z: z1, t: w + h + (x1 - cx) }
  return { x: x0, z: cz, t: 2 * w + h + (z1 - cz) }
}

/** The point `t` along the ring (inverse of onRing's t, wrapping). */
export function ringAt(s: Slab, t: number, off = RING_OFF): { x: number; z: number } {
  const x0 = s.x0 - off
  const x1 = s.x1 + off
  const z0 = s.z0 - off
  const z1 = s.z1 + off
  const w = x1 - x0
  const h = z1 - z0
  const per = 2 * (w + h)
  let u = ((t % per) + per) % per
  if (u < w) return { x: x0 + u, z: z0 }
  u -= w
  if (u < h) return { x: x1, z: z0 + u }
  u -= h
  if (u < w) return { x: x1 - u, z: z1 }
  u -= w
  return { x: x0, z: z1 - u }
}

const dist = (a: Vec3, b: Vec3) => Math.hypot(a[0] - b[0], a[2] - b[2])
function arc(kind: ArcKind, p0: Vec3, p2: Vec3, lift: number, level: number, dashed: boolean, label: string, side = 0): Arc {
  const d = dist(p0, p2)
  // A side offset (perpendicular, in the ground plane) keeps the in and out streams apart.
  const nx = d ? -(p2[2] - p0[2]) / d : 0
  const nz = d ? (p2[0] - p0[0]) / d : 0
  const p1: Vec3 = [(p0[0] + p2[0]) / 2 + nx * side, Math.max(p0[1], p2[1]) + lift(d), (p0[2] + p2[2]) / 2 + nz * side]
  return { kind, p0: [p0[0] + nx * side * 0.3, p0[1], p0[2] + nz * side * 0.3], p1, p2: [p2[0] + nx * side * 0.3, p2[1], p2[2] + nz * side * 0.3], level, dashed, label }
}
// A link inside one namespace arcs over its columns, higher the farther apart its ends are.
const LOCAL_LIFT = (d: number) => 1.1 + d * 0.35
/** A link between namespaces: its ends only (the streets draw it), so the curve's middle is just their midpoint. */
function link(kind: ArcKind, p0: Vec3, p2: Vec3, level: number, dashed: boolean, label: string, from: string, to: NonNullable<Arc['to']>): Arc {
  const p1: Vec3 = [(p0[0] + p2[0]) / 2, (p0[1] + p2[1]) / 2, (p0[2] + p2[2]) / 2]
  return { kind, p0, p1, p2, level, dashed, label, from, to }
}

/**
 * Everything the network layer draws, for the honeycomb's clusters (worldLayout) on slab `s`. `heights` gives a
 * column's height by pod uid (the links inside a namespace run between column tops).
 */
export function netScene(net: any, host: any, clusters: ClusterLike[], s: Slab, heights: (uid: string) => number): NetScene {
  const arcs: Arc[] = []
  const byNs = new Map(clusters.map((c) => [c.ns.name, c]))
  const cellByUid = new Map<string, CellLike & { ns: string }>()
  for (const c of clusters) for (const q of c.cells) cellByUid.set(q.pod.uid, { pod: q.pod, x: q.x, z: q.z, ns: c.ns.name })
  const centre = (c: ClusterLike, y = 2): Vec3 => [c.x, y, c.z]
  const centroid = (uids: string[], top: boolean): Vec3 | null => {
    const cs = uids.map((u) => cellByUid.get(u)).filter((x): x is CellLike & { ns: string } => !!x)
    if (!cs.length) return null
    const y = top ? Math.max(...cs.map((q) => heights(q.pod.uid))) + 0.15 : 2
    return [cs.reduce((a, q) => a + q.x, 0) / cs.length, y, cs.reduce((a, q) => a + q.z, 0) / cs.length]
  }

  // LAN devices along the slab's left side (lanSide), in the order of where the namespaces that reach them are
  // (back to front), so their links stay short and don't cross each other more than they must.
  const lanDefs: { id: string; name: string }[] = net?.lan ?? []
  const want = new Map<string, { x: number; z: number; n: number }>()
  const near = (id: string, c: ClusterLike | undefined) => {
    if (!c) return
    const w = want.get(id) ?? { x: 0, z: 0, n: 0 }
    want.set(id, { x: w.x + c.x, z: w.z + c.z, n: w.n + 1 })
  }
  for (const l of net?.links ?? []) if (l.kind === 'lan') near(l.to.lan, byNs.get(l.from.namespace))
  for (const r of net?.routes ?? []) if (r.lan) near(r.lan, byNs.get(net.edge_namespace))
  const placed = lanDefs
    .filter((d) => want.has(d.id))
    .map((d) => ({ ...d, wz: want.get(d.id)!.z / want.get(d.id)!.n }))
    .sort((a, b) => a.wz - b.wz || (a.id < b.id ? -1 : a.id > b.id ? 1 : 0))
  const spots = lanSide(s, placed.length)
  const lan: LanMark[] = placed.map((p, k) => ({ id: p.id, name: p.name, ...spots[k] }))
  const lanPos = new Map(lan.map((l) => [l.id, [l.x, RING_Y, l.z] as Vec3]))

  // The uplink: a cloud straight above the edge namespace, in coming down and out going up side by side.
  const edge = byNs.get(net?.edge_namespace ?? 'edge')
  let uplink: NetScene['uplink'] = null
  if (edge) {
    const top = Math.max(0.5, ...edge.cells.map((q) => heights(q.pod.uid))) + 0.3
    uplink = { base: [edge.x, top, edge.z], cloud: [edge.x, CLOUD_Y, edge.z] }
    const nic = host?.nic
    const line = (kind: ArcKind, from: number, to: number, dx: number, level: number, label: string): Arc => ({
      kind,
      p0: [edge.x + dx, from, edge.z],
      p1: [edge.x + dx, (from + to) / 2, edge.z],
      p2: [edge.x + dx, to, edge.z],
      level,
      dashed: false,
      label,
    })
    // 2 KB/s (a trickle) .. 20 MB/s (a busy gigabit port) on a log scale. The cloud's underside is ~0.6 below it.
    arcs.push(line('rx', CLOUD_Y - CLOUD_UNDER, top, -STREAM_GAP, logLevel(nic?.rx_bytes_per_s, 2e3, 2e7), 'LAN in'))
    arcs.push(line('tx', top, CLOUD_Y - CLOUD_UNDER, STREAM_GAP, logLevel(nic?.tx_bytes_per_s, 2e3, 2e7), 'LAN out'))

    // Edge -> app routes, one arc per target (its vhosts' requests summed).
    const perTarget = new Map<string, { rpm: number | null; hosts: string[] }>()
    for (const r of net?.routes ?? []) {
      const key = r.namespace ? `ns:${r.namespace}` : `lan:${r.lan}`
      const t = perTarget.get(key) ?? { rpm: null, hosts: [] }
      if (r.requests_per_min != null) t.rpm = (t.rpm ?? 0) + r.requests_per_min
      t.hosts.push(r.host)
      perTarget.set(key, t)
    }
    for (const [key, t] of perTarget) {
      const target = key.startsWith('ns:') ? byNs.get(key.slice(3)) : null
      const p2 = target ? centre(target) : lanPos.get(key.slice(4))
      if (!p2 || target === edge) continue
      // 0.05 req/min (one an hour or so) .. 300 req/min.
      const label = `${t.hosts[0]} → ${key.slice(key.indexOf(':') + 1)}`
      const to = target ? { ns: target.ns.name } : { lan: [p2[0], p2[2]] as [number, number] }
      arcs.push(link('route', centre(edge), p2, logLevel(t.rpm, 0.05, 300), false, label, edge.ns.name, to))
    }
  }

  // Allowed connections (NetworkPolicies). Flow hint: the source pods' own transmit bytes.
  for (const l of net?.links ?? []) {
    const src: string[] = l.from?.uids ?? []
    const tx = src.reduce((a, u) => {
      const c = cellByUid.get(u)
      return a + (c && !c.pod.host_network ? (c.pod.net_tx_bytes_per_s ?? 0) : 0)
    }, 0)
    // 200 B/s .. 5 MB/s.
    const level = logLevel(tx, 200, 5e6)
    const inside = l.kind === 'app'
    const p0 = centroid(src, inside)
    if (!p0) continue
    let p2: Vec3 | null = null
    if (l.kind === 'lan') p2 = lanPos.get(l.to.lan) ?? null
    else if (l.to?.whole && byNs.get(l.to.namespace)) p2 = centre(byNs.get(l.to.namespace)!)
    else p2 = centroid(l.to?.uids ?? [], inside)
    if (!p2) continue
    const label = `${l.from.namespace} → ${l.to.lan ?? l.to.namespace}`
    if (inside) arcs.push(arc('allowed', p0, p2, LOCAL_LIFT, level, true, label))
    else arcs.push(link('allowed', p0, p2, level, true, label, l.from.namespace, l.kind === 'lan' ? { lan: [p2[0], p2[2]] } : { ns: l.to.namespace }))
  }
  return { arcs, lan, uplink, ring: { off: RING_OFF, y: RING_Y } }
}

/** Particle budget per arc kind (full size; phones get a third). */
export const PARTICLES_PER_ARC: Record<ArcKind, number> = { rx: 40, tx: 40, route: 12, allowed: 5 }
export const PARTICLE_CAP = 720
export const PARTICLE_CAP_LITE = 220

/** How many particles each arc gets, within the cap: none for an idle arc, at least one for any traffic. */
export function particleCounts(arcs: Arc[], lite = false): number[] {
  const scale = lite ? 1 / 3 : 1
  const want = arcs.map((a) => (a.level > 0 ? Math.max(1, Math.round(a.level * PARTICLES_PER_ARC[a.kind] * scale)) : 0))
  const cap = lite ? PARTICLE_CAP_LITE : PARTICLE_CAP
  const total = want.reduce((s, n) => s + n, 0)
  if (total <= cap) return want
  const k = cap / total
  return want.map((n) => (n ? Math.max(1, Math.floor(n * k)) : 0))
}

/** The busiest edge routes, for the info panel: "server.ops 23/min". */
export function busiestRoutes(net: any, n = 3): { host: string; rpm: number }[] {
  return (net?.routes ?? [])
    .filter((r: any) => (r.requests_per_min ?? 0) > 0)
    .sort((a: any, b: any) => b.requests_per_min - a.requests_per_min)
    .slice(0, n)
    .map((r: any) => ({ host: String(r.host).replace(/\.markcheli\.com$/, ''), rpm: r.requests_per_min }))
}
