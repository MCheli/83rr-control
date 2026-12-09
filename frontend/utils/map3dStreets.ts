// "Streets": the 3D map's links drawn Tron-style (utils/map3dLayers.ts draws them). Instead of arcs flying from
// one namespace's centre to another's, a link runs across the slab top along right-angle streets in the gaps
// between the namespaces (Manhattan routing on the honeycomb's row layout), and its packets are light-cycle trails.
// The streets are a way of drawing the link, not a cable path. Pure functions, so they can be unit tested.
//
// Revert: set LINK_STYLE_DEFAULT to 'straight' (one line), or `git revert` the commit that added this file.
// Either way ?links=straight / ?links=streets picks one per page.

import { SLAB_T, type Slab } from './map3dHost.ts'
import type { Vec3 } from './map3dNetwork.ts'

export type LinkStyle = 'streets' | 'straight'
/** The links' default look; `?links=straight` or `?links=streets` overrides it per page. */
export const LINK_STYLE_DEFAULT: LinkStyle = 'streets'

export function linkStyle(search: string | null | undefined): LinkStyle {
  const v = new URLSearchParams(search ?? '').get('links')
  return v === 'straight' || v === 'streets' ? v : LINK_STYLE_DEFAULT
}

/** Most points a street path has (stub, street, alley in and out, street, stub; for a LAN pad: the drop and the floor). */
export const PATH_POINTS = 10
/** Half a hexagon's extent plus a little: the honeycomb packer's padding around a namespace. */
const PAD = 1.12
/** How far a street keeps from a block when it picks an alley. */
const CLEAR = 0.45
/** Street height over the slab top, and the floor's (the LAN ring) just above the floor grid. */
export const STREET_Y = 0.05
const FLOOR_Y = -SLAB_T + 0.06

interface ClusterLike {
  ns: { name: string }
  x: number
  z: number
  cells: { x: number; z: number }[]
}

interface Block {
  name: string
  x0: number
  x1: number
  z0: number
  z1: number
  cx: number
  row: number
}
interface Row {
  z0: number
  z1: number
  blocks: Block[]
}

export interface Streets {
  rows: Row[]
  /** z of street k: street k runs just before row k (k = 0 the back margin, k = rows.length the front). */
  streets: number[]
  blocks: Map<string, Block>
  /** x range the alleys may use (inside the CPU rim). */
  xMin: number
  xMax: number
  slab: Slab
}

/** The street grid for the honeycomb's clusters on slab `s`: rows of namespaces and the streets between them. */
export function streetGrid(clusters: ClusterLike[], s: Slab): Streets {
  const blocks: Block[] = clusters
    .filter((c) => c.cells.length)
    .map((c) => {
      const xs = c.cells.map((q) => q.x)
      const zs = c.cells.map((q) => q.z)
      return { name: c.ns.name, x0: Math.min(...xs) - PAD, x1: Math.max(...xs) + PAD, z0: Math.min(...zs) - PAD, z1: Math.max(...zs) + PAD, cx: c.x, row: 0 }
    })
    .sort((a, b) => a.z0 - b.z0)
  // Namespaces whose z ranges overlap share a row (the packer lays them out in rows with a gap between).
  const rows: Row[] = []
  for (const b of blocks) {
    const r = rows[rows.length - 1]
    if (r && b.z0 < r.z1 - 0.05) {
      r.blocks.push(b)
      r.z1 = Math.max(r.z1, b.z1)
    } else rows.push({ z0: b.z0, z1: b.z1, blocks: [b] })
  }
  rows.forEach((r, i) => {
    r.blocks.sort((a, b) => a.x0 - b.x0)
    for (const b of r.blocks) b.row = i
  })
  const back = s.z0 + 1.3
  const front = s.z1 - 1.3
  const streets: number[] = []
  for (let k = 0; k <= rows.length; k++) {
    if (k === 0) streets.push(rows.length ? Math.max(back, (back + rows[0].z0) / 2) : back)
    else if (k === rows.length) streets.push(Math.min(front, rows[k - 1].z1 + 0.4))
    else streets.push((rows[k - 1].z1 + rows[k].z0) / 2)
  }
  return { rows, streets, blocks: new Map(blocks.map((b) => [b.name, b])), xMin: s.x0 + 1.3, xMax: s.x1 - 1.3, slab: s }
}

/** Free x intervals of a row (gaps between its blocks and the margins), kept CLEAR of the blocks. */
function freeX(g: Streets, r: Row): [number, number][] {
  const out: [number, number][] = []
  let x = g.xMin
  for (const b of r.blocks) {
    if (b.x0 - CLEAR > x) out.push([x, b.x0 - CLEAR])
    x = Math.max(x, b.x1 + CLEAR)
  }
  if (g.xMax > x) out.push([x, g.xMax])
  return out
}

/** An x where a vertical alley crosses rows lo..hi-1 without running through a namespace, nearest `want`. */
export function alleyX(g: Streets, lo: number, hi: number, want: number): number {
  let free: [number, number][] = [[g.xMin, g.xMax]]
  for (let r = lo; r < hi; r++) {
    const f = freeX(g, g.rows[r])
    const next: [number, number][] = []
    for (const [a0, a1] of free)
      for (const [b0, b1] of f) {
        const lo2 = Math.max(a0, b0)
        const hi2 = Math.min(a1, b1)
        if (hi2 > lo2) next.push([lo2, hi2])
      }
    free = next
  }
  if (!free.length) return g.xMin
  let best = free[0][0]
  for (const [a, b] of free) {
    const x = Math.max(a, Math.min(b, want))
    if (Math.abs(x - want) < Math.abs(best - want)) best = x
  }
  return best
}

export type End = { ns: string } | { lan: [number, number] }

/**
 * The street path (corner points, x/y/z) from one namespace to another or to a LAN pad on the floor ring, or null
 * when an end isn't on the map. `lane` shifts the whole path sideways within its streets so parallel links stay
 * apart (routes on one side of the street, allowed links on the other).
 */
export function streetPath(g: Streets, from: string, to: End, lane: number): Vec3[] | null {
  const a = g.blocks.get(from)
  if (!a) return null
  const y = STREET_Y
  const pts: Vec3[] = []
  const add = (x: number, yy: number, z: number) => {
    const p = pts[pts.length - 1]
    if (p && Math.abs(p[0] - x) < 1e-6 && Math.abs(p[1] - yy) < 1e-6 && Math.abs(p[2] - z) < 1e-6) return
    pts.push([x, yy, z])
  }
  const sx = a.cx + lane
  // Go along street i from x to an alley and on to street j (both already lane-shifted where needed).
  const hop = (i: number, x: number, j: number, toX: number) => {
    if (i !== j) {
      const ax = alleyX(g, Math.min(i, j), Math.max(i, j), (x + toX) / 2 - lane) + lane
      add(ax, y, g.streets[i] + lane)
      add(ax, y, g.streets[j] + lane)
    }
    add(toX, y, g.streets[j] + lane)
  }
  if ('ns' in to) {
    const b = g.blocks.get(to.ns)
    if (!b || b === a) return null
    const tx = b.cx + lane
    // Leave on the side facing the target's row (same row: the back street), come in on the side facing back.
    const down = b.row > a.row
    const si = b.row === a.row ? a.row : down ? a.row + 1 : a.row
    const ti = b.row === a.row ? a.row : down ? b.row : b.row + 1
    add(sx, y, si === a.row ? a.z0 : a.z1)
    add(sx, y, g.streets[si] + lane)
    hop(si, sx, ti, tx)
    add(tx, y, ti === b.row ? b.z0 : b.z1)
    return pts
  }
  // A LAN pad on the floor ring: along a street to the slab's edge, down its side, across the floor to the pad.
  const s = g.slab
  const [px, pz] = to.lan
  const last = g.streets.length - 1
  let ti: number
  if (pz < s.z0) ti = 0
  else if (pz > s.z1) ti = last
  else {
    ti = 0
    for (let k = 1; k <= last; k++) if (Math.abs(g.streets[k] - pz) < Math.abs(g.streets[ti] - pz)) ti = k
  }
  const si = ti <= a.row ? a.row : a.row + 1
  add(sx, y, si === a.row ? a.z0 : a.z1)
  add(sx, y, g.streets[si] + lane)
  if (pz < s.z0 || pz > s.z1) {
    const ex = Math.max(g.xMin, Math.min(g.xMax, px)) + lane
    hop(si, sx, ti, ex)
    const ez = pz < s.z0 ? s.z0 : s.z1
    add(ex, y, ez)
    add(ex, FLOOR_Y, ez)
    add(ex, FLOOR_Y, pz)
    add(px, FLOOR_Y, pz)
  } else {
    const ex = px < s.x0 ? s.x0 : s.x1
    hop(si, sx, ti, ex)
    const zz = g.streets[ti] + lane
    add(ex, FLOOR_Y, zz)
    add(px, FLOOR_Y, zz)
    add(px, FLOOR_Y, pz)
  }
  return pts
}

/** Cumulative length along a path, per point (0 at the start). */
export function pathLengths(p: Vec3[]): number[] {
  const out = [0]
  for (let i = 1; i < p.length; i++) out.push(out[i - 1] + Math.hypot(p[i][0] - p[i - 1][0], p[i][1] - p[i - 1][1], p[i][2] - p[i - 1][2]))
  return out
}

/** The lane for the n-th path of a kind: routes on the + side of a street, allowed links on the - side. */
export function laneOf(kind: 'route' | 'allowed', n: number): number {
  return (kind === 'route' ? 1 : -1) * (0.12 + 0.11 * (n % 4))
}
