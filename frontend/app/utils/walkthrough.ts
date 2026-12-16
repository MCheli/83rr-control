// The 3D map's walkthrough (components/ClusterMap3D.vue with `walk`): instead of the auto tour's jumps to whatever
// is active, the camera glides through the whole city one building (pod) at a time, in a fixed order, and lingers a
// moment on each. After the last building it rises to the overview for a few seconds and starts the next lap.
// Pure, so it can be unit tested.
//
// Route: the namespaces in the layout's rows, left to right on the first row, right to left on the next and so on
// (a serpentine, so the camera never flies back across the field), and inside each namespace the nearest building
// next, starting from the one closest to where the camera came from.
//
// Timing: each building gets TRAVEL_S + its distance / SPEED to glide there (eased in and out) and DWELL_S to
// linger. A lap of the ~100 pods takes about seven minutes.

export const DWELL_S = 2.6
export const TRAVEL_S = 1.4
/** World units per second on the longer glides between namespaces (a hexagon has radius 1). */
export const SPEED = 7
export const OVERVIEW_S = 9
/** The overview's travel time to and from the first building, on top of its dwell. */
export const OVERVIEW_TRAVEL_S = 3.5

export interface WalkCell {
  pod: { uid: string }
  x: number
  z: number
}
export interface WalkCluster {
  ns: { name: string }
  x: number
  z: number
  cells: WalkCell[]
}

export interface WalkStop {
  ns: string
  uid: string
  x: number
  z: number
  /** Index of the namespace in the route (0 = first visited). */
  nsIndex: number
}

export interface WalkSeg {
  /** Index into stops, or -1 for the overview at the end of each lap. */
  i: number
  start: number
  travel: number
  dwell: number
  fromX: number
  fromZ: number
  x: number
  z: number
}

export interface WalkPlan {
  stops: WalkStop[]
  segs: WalkSeg[]
  lapS: number
}

/** The clusters in serpentine row order. A new row starts where the layout's x goes back to the left. */
export function serpentine<C extends { x: number }>(clusters: C[]): C[] {
  const rows: C[][] = []
  let prev = -Infinity
  for (const c of clusters) {
    if (!rows.length || c.x < prev - 0.5) rows.push([])
    rows[rows.length - 1].push(c)
    prev = c.x
  }
  return rows.flatMap((row, i) => (i % 2 ? [...row].reverse() : row))
}

const dist = (ax: number, az: number, bx: number, bz: number) => Math.hypot(ax - bx, az - bz)

/** Every building once: serpentine through the namespaces, nearest-next inside each. */
export function walkRoute(clusters: WalkCluster[]): WalkStop[] {
  const out: WalkStop[] = []
  const order = serpentine(clusters)
  let px = order.length ? Math.min(...order[0].cells.map((c) => c.x)) - 4 : 0
  let pz = order.length ? order[0].z : 0
  order.forEach((cl, nsIndex) => {
    const left = [...cl.cells]
    while (left.length) {
      let bi = 0
      let bd = Infinity
      left.forEach((c, k) => {
        const d = dist(px, pz, c.x, c.z)
        if (d < bd - 1e-9) [bi, bd] = [k, d]
      })
      const c = left.splice(bi, 1)[0]
      out.push({ ns: cl.ns.name, uid: c.pod.uid, x: c.x, z: c.z, nsIndex })
      px = c.x
      pz = c.z
    }
  })
  return out
}

/** The route as timed segments, one per building and one overview at the end of the lap. */
export function walkPlan(stops: WalkStop[]): WalkPlan {
  const segs: WalkSeg[] = []
  let t = 0
  let fx = 0
  let fz = 0
  stops.forEach((s, i) => {
    const travel = i === 0 ? OVERVIEW_TRAVEL_S : TRAVEL_S + dist(fx, fz, s.x, s.z) / SPEED
    segs.push({ i, start: t, travel, dwell: DWELL_S, fromX: fx, fromZ: fz, x: s.x, z: s.z })
    t += travel + DWELL_S
    fx = s.x
    fz = s.z
  })
  if (stops.length) {
    segs.push({ i: -1, start: t, travel: OVERVIEW_TRAVEL_S, dwell: OVERVIEW_S, fromX: fx, fromZ: fz, x: 0, z: 0 })
    t += OVERVIEW_TRAVEL_S + OVERVIEW_S
  }
  return { stops, segs, lapS: t }
}

const smoothstep = (k: number) => k * k * (3 - 2 * k)

export interface WalkPoint {
  /** The segment's stop (-1 = the overview). */
  i: number
  /** The building the camera is closest to now: the one it left until halfway, then the one it is going to. */
  near: number
  x: number
  z: number
  /** 0..1 across the glide; 1 while lingering. */
  arrive: number
  /** 0..1 through the lap. */
  lap: number
  /** The overview's share (0..1): how far the camera has risen towards it (for the distance and tilt). */
  overview: number
}

/** Where the walk is `t` seconds into it (laps repeat). */
export function walkAt(plan: WalkPlan, t: number): WalkPoint | null {
  if (!plan.segs.length || plan.lapS <= 0) return null
  const lt = ((t % plan.lapS) + plan.lapS) % plan.lapS
  let lo = 0
  let hi = plan.segs.length - 1
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1
    if (plan.segs[mid].start <= lt) lo = mid
    else hi = mid - 1
  }
  const s = plan.segs[lo]
  const k = s.travel > 0 ? Math.min(1, (lt - s.start) / s.travel) : 1
  const e = smoothstep(k)
  const prev = lo > 0 ? plan.segs[lo - 1].i : plan.segs.length > 1 ? -1 : s.i
  const n = plan.stops.length
  const near = s.i >= 0 ? (k < 0.5 && prev >= 0 ? prev : s.i) : k < 0.5 && prev >= 0 ? prev : -1
  // The overview: up while gliding to it, down again on the glide to the first building.
  const overview = s.i === -1 ? e : lo === 0 ? 1 - e : 0
  return {
    i: s.i,
    near: n ? near : -1,
    x: s.fromX + (s.x - s.fromX) * e,
    z: s.fromZ + (s.z - s.fromZ) * e,
    arrive: k,
    lap: lt / plan.lapS,
    overview,
  }
}

/** The time (into the lap) at which the walk arrives at the building `uid`, to carry on there after a rebuild. */
export function timeAt(plan: WalkPlan, uid: string | null): number | null {
  if (!uid) return null
  const i = plan.stops.findIndex((s) => s.uid === uid)
  if (i < 0) return null
  const seg = plan.segs[i]
  return seg.start + seg.travel
}
