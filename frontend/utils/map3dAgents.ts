// The 3D map's agents layer: Claude Code sessions on the Mac mini as small quadcopter drones hovering over the
// app each one works on (/api/agents3d, backend app/agents3d.py). Pure layout and encoding functions, so
// node --test can check them (tests/map3dAgents.test.ts); utils/map3dAgentsLayer.ts draws them.
//   position   over the app's namespace, a little above its tallest column; several drones on one app share a
//              slow orbit ring; a session with no app (an infrastructure repo) circles over the host slab's centre
//   LED        phase: running blue, waiting amber (blinking slowly: waiting on Mark), blocked red (blinking: needs
//              attention, hovering low and slow), finished green, stopped / ended / resolved gray
//   tint       where it runs (hull and rotor rims): Mac mini silver, k3s teal, cloud violet, local model orange
//   size       total tokens, log scale 0.7..1.4x (1x without them)
//   spin, bob  how busy it is: tool calls a minute (recent_tools), else running = steady, waiting = slow
//   beam       a short light beam down onto the app when its tool-call count went up since the last poll
//   landed     finished, resolved, stopped or ended: it sets down on a column top, rotors stop, and it fades out
//              over 15 min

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
/** A landed drone fades out over this long after its last activity, then it is gone. */
export const FADE_S = 15 * 60
/** How high over its app's tallest column a drone hovers. */
export const HOVER_ABOVE = 3
/** Where drones with no app circle: over the slab's centre, above the tallest column anywhere. */
export const HUB_Y = 10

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
  const rt = a.recent_tools
  const n = Array.isArray(rt) ? rt.length : typeof rt === 'number' ? rt : null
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

/** 1 while live; a landed drone fades from 1 to 0 over FADE_S from its last activity (or start). */
export function fadeOf(a: Pick<Agent, 'phase' | 'last_at' | 'started_at'>, nowMs: number): number {
  if (!isLanded(a)) return 1
  const t = ms(a.last_at) ?? ms(a.started_at)
  if (t == null) return 0.5
  return Math.max(0, Math.min(1, 1 - (nowMs - t) / 1000 / FADE_S))
}

/** The waiting LED's slow blink (period ~2.9 s) and the blocked one's quicker one (~1.6 s), 0.3..1; steady 1
 *  otherwise or with calm motion. */
export function ledLevel(phase: string, t: number, calm = false): number {
  if (calm || (phase !== 'waiting' && phase !== 'blocked')) return 1
  return 0.3 + 0.7 * (0.5 + 0.5 * Math.sin(t * (phase === 'blocked' ? 4 : 2.2)))
}

// ------------------------------------------------------------------ layout

export interface AppAnchor {
  x: number
  z: number
  /** The cluster's radius on the floor. */
  radius: number
  /** The top of its tallest column. */
  top: number
}
export interface Spot {
  /** Ring centre and radius, and this drone's angle on it. */
  cx: number
  cz: number
  r: number
  angle: number
  /** Hover height. */
  y: number
  /** The app it hovers over (null = the hub over the slab). */
  app: string | null
}

/**
 * Each agent's place: grouped by app (apps not on the map go to the hub), spread evenly round one ring per group.
 * One drone alone hovers just off the app's centre; more widen the ring.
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
        y: an ? an.top + HOVER_ABOVE : HUB_Y,
        app: an ? key : null,
      }
    })
  }
  return out
}

/** Orbit rate (radians a second) of a ring: slow, and slower the wider it is. */
export const orbitRate = (r: number) => 0.18 / Math.max(1, r)

/** Where a landed drone sets down: on top of the column nearest (x, z), else on the slab (y = 0). */
export function landingSpot(x: number, z: number, cells: { x: number; z: number; h: number }[]): { x: number; y: number; z: number } {
  let best = -1
  let bd = Infinity
  for (let i = 0; i < cells.length; i++) {
    const d = (cells[i].x - x) ** 2 + (cells[i].z - z) ** 2
    if (d < bd) {
      bd = d
      best = i
    }
  }
  if (best < 0 || bd > 25) return { x, y: 0.15, z }
  const c = cells[best]
  return { x: c.x, y: c.h + 0.15, z: c.z }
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
