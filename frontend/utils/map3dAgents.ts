// The 3D map's agents layer: Claude Code sessions on the Mac mini as small quadcopter drones hovering over the
// app each one works on (/api/agents3d, backend app/agents3d.py). Pure layout and encoding functions, so
// node --test can check them (tests/map3dAgents.test.ts); utils/map3dAgentsLayer.ts draws them.
//   position   over the app's namespace on a slow orbit ring (several drones on one app share it); a session with
//              no app (an infrastructure repo) circles over the host slab's centre. Its height is CLEARANCE above
//              the tallest column anywhere under its whole orbit (its rotors included, bob included), worked out
//              every frame from the columns' live heights, so a column that grows never reaches it
//   LED        a small dome on top of the canopy, blinking by phase: running blue (a gentle blink), waiting amber
//              (slow: waiting on Mark), blocked red (quicker: needs attention, idling); landed dim and steady
//   tint       where it runs (hull and rotor rims): Mac mini silver, k3s teal, cloud violet, local model orange
//   size       total tokens, log scale 0.7..1.4x (1x without them)
//   spin, bob  how busy it is: tool calls a minute (recent_tools), else running = steady, waiting = slow
//   beam       a bright beam from the drone onto its app's nearest column, with a splash ring where it hits: every
//              2-6 s while it is making tool calls (busier = more often), and when its tool-call count went up
//   landed     finished, resolved, stopped or ended today: it flies to the landing pad by the slab's front right
//              corner and sets down on the next free spot (in the order they finished, reading order from the front
//              corner by the slab), rotors stopped, LED dim; when it is full the oldest give way and count as "+N";
//              it empties at local midnight (the backend only lists the sessions that finished today)

export interface Agent {
  name: string
  phase: 'running' | 'waiting' | 'blocked' | 'resolved' | 'finished' | 'stopped' | 'ended' | 'other' | 'unknown' | string
  place: 'mac-mini' | 'k3s' | 'cloud' | 'local' | string
  repo: string | null
  app: string | null
  model: string
  started_at: string | null
  last_at?: string
  tool_calls?: number
  recent_tools?: string[] | number
  tokens?: number
  denied?: number
  errors?: number
  /** One short line on what it is working on (from its task); never shown in privacy mode. */
  about?: string
}

export const AGENT_CAP = 48
export const AGENT_CAP_LITE = 16
export const AGENTS_POLL_MS = 5000
/** Drones with no app circle over the slab's centre at least this high (columns are at most HEIGHT_MAX = 6). */
export const HUB_Y = 10

// The drone's own size (utils/map3dAgentsLayer.ts builds it in these units): drawn DRONE_SIZE x its token scale.
/** Drones are drawn this much bigger than their unit model, so they read from the tour's distance. */
export const DRONE_SIZE = 1.5
/** From the drone's centre to the outer edge of a rotor disc (arm end at 0.56, 0.56 plus the rotor's 0.3). */
export const DRONE_REACH = 0.56 * Math.SQRT2 + 0.3
/** From the drone's centre down to its lowest point (the body's underside). */
export const DRONE_BELOW = 0.07
/** The most a drone bobs up or down (motion() at full activity). */
export const BOB_MAX = 0.3
/** A column's hexagon radius (its corners). */
export const CELL_R = 0.86
/** The gap kept between a drone's lowest point (bob included) and the top of any column under any part of it. */
export const CLEARANCE = 1.6

/** The 3D map's selection blue (its accent), the page's warn amber and ok green, and the muted gray. */
export const PHASE_RGB: Record<string, [number, number, number]> = {
  running: [0.3, 0.72, 1.0],
  waiting: [0.98, 0.75, 0.14],
  blocked: [1.0, 0.36, 0.3],
  finished: [0.2, 0.83, 0.6],
  resolved: [0.49, 0.52, 0.58],
  stopped: [0.49, 0.52, 0.58],
  ended: [0.49, 0.52, 0.58],
}
export const PHASE_CSS: Record<string, string> = {
  running: '#4db8ff',
  waiting: '#fbbf24',
  blocked: '#ff6b5a',
  finished: '#34d399',
  resolved: '#7d8494',
  stopped: '#7d8494',
  ended: '#7d8494',
}
export const PLACE_RGB: Record<string, [number, number, number]> = {
  'mac-mini': [0.78, 0.82, 0.86],
  k3s: [0.18, 0.85, 0.75],
  cloud: [0.65, 0.55, 1.0],
  local: [1.0, 0.58, 0.29],
}
export const PLACE_WORD: Record<string, string> = {
  'mac-mini': 'Mac mini',
  k3s: 'k3s (the R630)',
  cloud: 'Cloud',
  local: 'Mac mini, local model',
}

const LANDED = new Set(['finished', 'resolved', 'stopped', 'ended'])
export const isLanded = (a: { phase?: string }) => LANDED.has(a.phase ?? '')
export const isAirborne = (a: { phase?: string }) => !isLanded(a)
export const ledRgb = (a: { phase?: string }) => PHASE_RGB[a.phase ?? ''] ?? PHASE_RGB.running
export const tintRgb = (a: { place?: string }) => PLACE_RGB[a.place ?? ''] ?? PLACE_RGB['mac-mini']

const ms = (iso?: string | null) => {
  const v = iso ? Date.parse(iso) : NaN
  return Number.isNaN(v) ? null : v
}

/** Size from total tokens: 10k or fewer 0.7x, 100M or more 1.4x, log in between; 1x when unknown. */
export function agentScale(tokens?: number | null): number {
  if (tokens == null || !Number.isFinite(tokens) || tokens < 0) return 1
  const t = Math.max(0, Math.min(1, (Math.log10(Math.max(1, tokens)) - 4) / 4))
  return 0.7 + 0.7 * t
}

/**
 * How busy, 0..1: from recent_tools (tool calls a minute, which the backend works out between its reads of the
 * transcript; or a list of the last few tool names), else from the phase. 8 a minute or more is flat out. A blocked
 * session isn't running anything: it idles.
 */
export function activity(a: Pick<Agent, 'phase' | 'recent_tools'>): number {
  if (isLanded(a)) return 0
  if (a.phase === 'blocked') return 0.05
  const n = toolRate(a)
  if (n != null) return Math.max(a.phase === 'waiting' ? 0.05 : 0.15, Math.min(1, n / 8))
  return a.phase === 'waiting' ? 0.15 : 0.6
}

/** Rotor speed (radians a second) and bob (amplitude, rate) for an activity level. */
export function motion(act: number, landed: boolean, out = { spin: 0, bobAmp: 0, bobRate: 0 }): { spin: number; bobAmp: number; bobRate: number } {
  // `out` lets the render loop reuse one object (no allocation per frame).
  out.spin = landed ? 0 : 5 + 30 * act
  out.bobAmp = landed ? 0 : 0.08 + 0.22 * act
  out.bobRate = landed ? 0 : 1.1 + 1.6 * act
  return out
}

/** When it finished (its last activity, else its start), ms; null without either. */
export const finishedAt = (a: Pick<Agent, 'last_at' | 'started_at'>) => ms(a.last_at) ?? ms(a.started_at)

/** A landed drone's LED: dim and steady. */
export const LED_LANDED = 0.22
/**
 * The LED's brightness, 0..1, at time t: running a gentle blink (period ~2.4 s, never dark), waiting a slow amber
 * blink (~3.1 s, nearly off between), blocked a quicker red one (~1.1 s); landed dim and steady. With calm motion
 * steady (landed still dim). A blink is a short bright flash, not a sine, so it reads as a status light.
 */
export function ledLevel(phase: string, t: number, calm = false): number {
  if (LANDED.has(phase)) return LED_LANDED
  if (calm) return 1
  const period = phase === 'blocked' ? 1.1 : phase === 'waiting' ? 3.1 : 2.4
  const lo = phase === 'blocked' || phase === 'waiting' ? 0.12 : 0.5
  const f = (t / period) % 1
  // On for the first ~40 % of the period (soft edges), off the rest.
  const on = Math.min(1, Math.max(0, (0.42 - f) / 0.06)) * Math.min(1, f / 0.04)
  return lo + (1 - lo) * on
}

// ------------------------------------------------------------------ beams
/** How long one beam lasts, s. */
export const BEAM_LIFE = 2.6
/** At most this many beams at once (a phone: BEAM_MAX_LITE), so many busy drones don't turn the map into clutter. */
export const BEAM_MAX = 6
export const BEAM_MAX_LITE = 3

/** Tool calls a minute from recent_tools (a count, or a list of the last few tool names); null if unknown. */
export function toolRate(a: Pick<Agent, 'recent_tools'>): number | null {
  const rt = a.recent_tools
  return Array.isArray(rt) ? rt.length : typeof rt === 'number' ? rt : null
}

/**
 * Seconds between beams while a drone is working: a running session making tool calls (recent_tools above 0)
 * beams every 6 s at one a minute down to every 2 s at 8 or more; null (no regular beam) otherwise.
 */
export function beamEvery(a: Pick<Agent, 'phase' | 'recent_tools'>): number | null {
  if (a.phase !== 'running') return null
  const n = toolRate(a)
  if (n == null || n <= 0) return null
  return 6 - 4 * Math.min(1, (n - 1) / 7)
}

// ------------------------------------------------------------------ layout

export interface AppAnchor {
  x: number
  z: number
  /** The cluster's radius on the floor. */
  radius: number
}
export interface Spot {
  /** Ring centre and radius, and this drone's angle on it. */
  cx: number
  cz: number
  r: number
  angle: number
  /** The app it hovers over (null = the hub over the slab). */
  app: string | null
}

/**
 * Each agent's place: grouped by app (apps not on the map go to the hub), spread evenly round one ring per group.
 * One drone alone hovers just off the app's centre; more widen the ring. The height is hoverY's, per frame.
 */
export function hoverSpots(agents: Pick<Agent, 'app' | 'name'>[], anchors: Map<string, AppAnchor>, hub: { x: number; z: number }): Spot[] {
  const groups = new Map<string, number[]>()
  agents.forEach((a, i) => {
    const key = a.app && anchors.has(a.app) ? a.app : ''
    const g = groups.get(key)
    if (g) g.push(i)
    else groups.set(key, [i])
  })
  const out: Spot[] = new Array(agents.length)
  for (const [key, idx] of groups) {
    const an = key ? anchors.get(key)! : null
    const n = idx.length
    const base = an ? Math.max(0.9, Math.min(an.radius * 0.55, 3)) : 2.2
    const r = n === 1 ? base * 0.6 : Math.max(base, (n * 2.4) / (2 * Math.PI))
    // A fixed start angle per group (from its name), so the ring doesn't jump when a drone joins.
    const a0 = hash(key) * Math.PI * 2
    idx.forEach((ai, k) => {
      out[ai] = {
        cx: an ? an.x : hub.x,
        cz: an ? an.z : hub.z,
        r,
        angle: a0 + (k / n) * Math.PI * 2,
        app: an ? key : null,
      }
    })
  }
  return out
}

/** Orbit rate (radians a second) of a ring: slow, and slower the wider it is. */
export const orbitRate = (r: number) => 0.18 / Math.max(1, r)

/**
 * The map's columns as the agents layer reads them: centres (fixed per layout) and two live height arrays,
 * the height drawn now (eases) and the one it is easing to (the latest data). The layer passes the map's own
 * arrays, so a refresh that changes heights in place is seen on the next frame.
 */
export interface Columns {
  n: number
  x: ArrayLike<number>
  z: ArrayLike<number>
  h: ArrayLike<number>
  hTarget?: ArrayLike<number>
}

/** A drone's horizontal reach (centre to rotor rim), world units, at token scale `scale`. */
export const droneReach = (scale: number) => DRONE_REACH * DRONE_SIZE * scale

/**
 * The top of the tallest column any part of which is within `reach` of (x, z) (its hexagon's corners count), at the
 * higher of its drawn and target height, so a drone rises before a growing column gets to it. 0 with none near.
 */
export function topWithin(x: number, z: number, reach: number, cols: Columns | null): number {
  if (!cols) return 0
  let top = 0
  const lim = (reach + CELL_R) ** 2
  for (let i = 0; i < cols.n; i++) {
    const dx = cols.x[i] - x
    const dz = cols.z[i] - z
    if (dx * dx + dz * dz > lim) continue
    const h = cols.hTarget ? Math.max(cols.h[i], cols.hTarget[i]) : cols.h[i]
    if (h > top) top = h
  }
  return top
}

/** The centre height that keeps a drone's lowest point (bobbing down its most) CLEARANCE above `top`. */
export const clearY = (top: number, scale: number) => top + CLEARANCE + BOB_MAX + DRONE_BELOW * DRONE_SIZE * scale

/**
 * A drone's hover height on its ring: CLEARANCE above the tallest column under any point of its orbit (ring radius
 * plus its own reach round the ring's centre: the app's columns and any taller neighbour's the ring passes over).
 * The hub's drones (no app) at least HUB_Y.
 */
export function hoverY(cx: number, cz: number, r: number, onApp: boolean, scale: number, cols: Columns | null): number {
  const y = clearY(topWithin(cx, cz, r + droneReach(scale), cols), scale)
  return onApp ? y : Math.max(HUB_Y, y)
}

/**
 * Where a beam lands: on top of the nearest column of the drone's app (its cluster index in `cluster`), else the
 * nearest column within 4 units, else the slab straight below. Writes x, y, z into `out` (no allocation).
 */
export function beamFoot(x: number, z: number, app: number, cols: Columns | null, cluster: ArrayLike<number> | null, out: { x: number; y: number; z: number }) {
  let best = -1
  let bd = Infinity
  let bestAny = -1
  let bdAny = 16
  for (let i = 0; cols && i < cols.n; i++) {
    const d = (cols.x[i] - x) ** 2 + (cols.z[i] - z) ** 2
    if (app >= 0 && cluster && cluster[i] === app && d < bd) {
      bd = d
      best = i
    }
    if (d < bdAny) {
      bdAny = d
      bestAny = i
    }
  }
  const i = best >= 0 ? best : bestAny
  if (i < 0 || !cols) {
    out.x = x
    out.y = 0
    out.z = z
  } else {
    out.x = cols.x[i]
    out.y = cols.h[i]
    out.z = cols.z[i]
  }
  return out
}

// ------------------------------------------------------------------ the landing pad
/** Landed drones are drawn this size (not by tokens), so the pad's spots fit them. */
export const PAD_SCALE = 0.6
/** Spot spacing on the pad: a landed drone's span (2 x reach) plus a little. */
export const PAD_PITCH = 2.1
/** The pad's border round its spots, and its gap from the slab's edge. */
export const PAD_MARGIN = 0.5
export const PAD_GAP = 0.4

export interface Pad {
  /** Its rectangle on the floor (x0..x1, z0..z1); the top is level with the slab's (y = 0). */
  x0: number
  x1: number
  z0: number
  z1: number
  cols: number
  rows: number
  /** The spots' centres in order (spot 0 first: the front row, nearest the slab, then outwards, then the next row
   *  back). */
  spots: { x: number; z: number }[]
}

/**
 * The landing pad: a deck against the host slab's right edge (+x), flush with its front (z1), outside it, so it never
 * covers a namespace, a column or the slab's CPU and memory. cols x rows spots (4 x 6 = 24; a phone 3 x 6).
 */
export function padLayout(slab: { x1: number; z1: number }, lite = false): Pad {
  const cols = lite ? 3 : 4
  const rows = 6
  const x0 = slab.x1 + PAD_GAP
  const x1 = x0 + cols * PAD_PITCH + 2 * PAD_MARGIN
  const z1 = slab.z1
  const z0 = z1 - rows * PAD_PITCH - 2 * PAD_MARGIN
  const spots: { x: number; z: number }[] = []
  for (let r = 0; r < rows; r++) {
    for (let c = 0; c < cols; c++) spots.push({ x: x0 + PAD_MARGIN + (c + 0.5) * PAD_PITCH, z: z1 - PAD_MARGIN - (r + 0.5) * PAD_PITCH })
  }
  return { x0, x1, z0, z1, cols, rows, spots }
}

/**
 * Which landed drone sets down on which spot: in the order they finished (by when: last activity, else start; then
 * by name, so the order is stable), spot k for the k-th, so a new one takes the next free spot and the rest stay
 * put. Past the spots the newest are shown and the oldest only counted (`extra`, the pad's "+N"). Names not in
 * `spot` don't land (they aren't drawn).
 */
export function padOrder(agents: Pick<Agent, 'name' | 'phase' | 'last_at' | 'started_at'>[], spots: number): { spot: Map<string, number>; landed: number; extra: number } {
  const landed = agents.filter(isLanded)
  landed.sort((a, b) => (finishedAt(a) ?? 0) - (finishedAt(b) ?? 0) || (a.name < b.name ? -1 : a.name > b.name ? 1 : 0))
  const spot = new Map<string, number>()
  landed.slice(Math.max(0, landed.length - spots)).forEach((a, k) => spot.set(a.name, k))
  return { spot, landed: landed.length, extra: Math.max(0, landed.length - spots) }
}

/** The names whose tool-call count went up since the last poll (a beam each). First sight doesn't count. */
export function toolBursts(prev: Map<string, number>, agents: Pick<Agent, 'name' | 'tool_calls'>[]): string[] {
  const out: string[] = []
  for (const a of agents) {
    const p = prev.get(a.name)
    if (typeof a.tool_calls === 'number' && p != null && a.tool_calls > p) out.push(a.name)
  }
  return out
}

/** Keep each name on its instance slot between polls (so drones glide, never swap), new names in free slots. */
export function assignSlots(slots: (string | null)[], names: string[]): (string | null)[] {
  const want = new Set(names)
  const next = slots.map((s) => (s && want.has(s) ? s : null))
  const have = new Set(next.filter(Boolean))
  for (const n of names) {
    if (have.has(n)) continue
    const free = next.indexOf(null)
    if (free < 0) break
    next[free] = n
    have.add(n)
  }
  return next
}

/** The app with the most live drones (ties: the busier ones), for the kiosk tour's drone stop; null if none. */
export function busiestApp(agents: Agent[], onMap: (app: string) => boolean = () => true): string | null {
  const score = new Map<string, number>()
  for (const a of agents) {
    if (!a.app || !isAirborne(a) || !onMap(a.app)) continue
    score.set(a.app, (score.get(a.app) ?? 0) + 1 + activity(a) * 0.5)
  }
  let best: string | null = null
  let bs = 0
  for (const [k, v] of score) if (v > bs) [best, bs] = [k, v]
  return best
}

/** Where a ray first comes within r of a point (a drone), or null. */
export function raySphere(o: [number, number, number], d: [number, number, number], c: [number, number, number], r: number): number | null {
  const ox = o[0] - c[0]
  const oy = o[1] - c[1]
  const oz = o[2] - c[2]
  const a = d[0] * d[0] + d[1] * d[1] + d[2] * d[2]
  const b = 2 * (ox * d[0] + oy * d[1] + oz * d[2])
  const cc = ox * ox + oy * oy + oz * oz - r * r
  const disc = b * b - 4 * a * cc
  if (disc < 0 || a < 1e-12) return null
  const t = (-b - Math.sqrt(disc)) / (2 * a)
  return t > 0 ? t : null
}

// ------------------------------------------------------------------ words

export const PHASE_WORD: Record<string, string> = {
  running: 'Running',
  waiting: 'Waiting on Mark',
  blocked: 'Blocked: needs attention',
  resolved: 'Resolved',
  finished: 'Finished',
  stopped: 'Stopped',
  ended: 'Ended',
}

const num = (n?: number | null) => (typeof n === 'number' ? n.toLocaleString('en-US') : '')

/** The info panel's rows for one drone (label, value); rows without data are left out. */
export function agentFacts(a: Agent, ago: (iso: string) => string): [string, string][] {
  const rows: [string, string | null | undefined][] = [
    ['Phase', PHASE_WORD[a.phase] ?? a.phase],
    ['Repo', a.repo],
    ['App', a.app ?? (a.repo ? 'none (infrastructure)' : null)],
    ['Runs on', PLACE_WORD[a.place] ?? a.place],
    ['Model', a.model && a.model !== 'other' ? a.model[0].toUpperCase() + a.model.slice(1) : null],
    ['Started', a.started_at ? ago(a.started_at) : null],
    ['Last activity', a.last_at ? ago(a.last_at) : null],
    ['Tool calls', num(a.tool_calls)],
    ['Tool calls a minute', typeof a.recent_tools === 'number' ? num(a.recent_tools) : null],
    ['Tokens', num(a.tokens)],
    ['Refused · failed', a.denied != null || a.errors != null ? `${a.denied ?? 0} · ${a.errors ?? 0}` : null],
  ]
  return rows.filter((r): r is [string, string] => !!r[1])
}

/** A stable 0..1 number for a string. */
export function hash(s: string): number {
  let h = 2166136261
  for (let i = 0; i < s.length; i++) {
    h ^= s.charCodeAt(i)
    h = Math.imul(h, 16777619)
  }
  return ((h >>> 0) % 10007) / 10007
}
