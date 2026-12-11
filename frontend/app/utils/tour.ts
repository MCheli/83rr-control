// The 3D map's auto tour: which stop comes next (components/ClusterMap3D.vue calls nextStop() once per stop).
// Pure, so it can be unit tested.
//
// Every fifth stop is the overview (every other one of those the host, "THE R630"), as before. The other stops
// go mostly to what is active right now:
//   namespaces  failing pods, not-ready pods, alerts in the window, an Argo CD deploy or rollout in the last 6 h
//   drones      each live Claude Code session (running, waiting, blocked) is a stop of its own
// and one in four of them (all of them when nothing is active) to a quiet namespace, rotating through the rest of
// the cluster so all of it still gets seen. At most every other stop is a drone, so a dozen sessions can't crowd
// out alerts and deploys. Within a group the pick is weighted round robin: weight × stops since its last visit, a
// stop never visited first. So more urgent things come round more often, but everything comes round.
//
// The choice depends only on the inputs at that moment and the visit history in TourState, and the component asks
// only at stop boundaries, so polls in between never reshuffle the tour.

export const DEPLOY_WINDOW_S = 6 * 3600
/** One stop in this many (of the non-overview ones) is a quiet namespace while something is active. */
export const QUIET_EVERY = 4
const NEVER = 1e6
const LIVE = new Set(['running', 'waiting', 'blocked'])

export type TourStop =
  | { kind: 'overview' }
  | { kind: 'host' }
  | { kind: 'ns'; ns: string; why: 'active' | 'quiet' }
  | { kind: 'agent'; name: string }

export interface TourNs {
  name: string
  pods: { health?: string | null; memory_bytes?: number | null }[]
}

export interface TourDrone {
  name: string
  phase: string
  /** 0..1, utils/map3dAgents.ts activity(). */
  activity?: number
}

export interface TourInput {
  /** The namespaces on the map, in layout order. */
  namespaces: TourNs[]
  /** Namespace -> alerts in the window (map3d.ts alertCounts). */
  alerts?: Record<string, number>
  /** Namespace -> its newest deploy (epoch ms), see deployTimes(). */
  deployedAt?: Record<string, number>
  /** The drones the tour may visit (already filtered to ones drawn on the map); [] when the layer is off. */
  drones?: TourDrone[]
  nowMs: number
  /** Whether the host stop exists (its layer is on). */
  host?: boolean
}

export interface TourState {
  /** Stops handed out so far (the next stop's number). */
  k: number
  /** Content stops handed out so far (overview and host left out). */
  j: number
  lastWasDrone: boolean
  /** 'ns:<name>' / 'agent:<name>' -> the content stop number it was last shown at. */
  seen: Record<string, number>
}

// Starts as if a drone was just shown, so an active namespace (a failing one, say) comes before the first drone.
export const newTour = (): TourState => ({ k: 0, j: 0, lastWasDrone: true, seen: {} })

/** How much a namespace wants a visit now; 0 = quiet. */
export function nsWeight(ns: TourNs, alerts: number, deployedAtMs: number | undefined, nowMs: number): number {
  const bad = ns.pods.filter((p) => p.health === 'bad').length
  const warn = ns.pods.filter((p) => p.health === 'warn').length
  let w = 0
  if (bad) w += 10 + bad
  if (warn) w += 6 + warn
  if (alerts) w += 4 + Math.min(alerts, 6) * 0.5
  if (deployedAtMs != null) {
    const age = (nowMs - deployedAtMs) / 1000
    if (age >= -60 && age <= DEPLOY_WINDOW_S) w += 2 + 4 * (1 - Math.max(0, age) / DEPLOY_WINDOW_S)
  }
  return w
}

/** How much a drone wants a visit: blocked and waiting (they need Mark) above running, busier a bit higher. */
export function droneWeight(d: TourDrone): number {
  if (d.phase === 'blocked') return 6
  if (d.phase === 'waiting') return 5
  return 3 + 1.5 * Math.max(0, Math.min(1, d.activity ?? 0))
}

export const isLiveDrone = (d: { phase?: string }) => LIVE.has(d.phase ?? '')

/** The candidate with the highest weight × stops since its last visit (never visited first; ties: list order). */
function pick<T>(items: { key: string; w: number; v: T }[], st: TourState): { key: string; v: T } | null {
  let best: { key: string; v: T } | null = null
  let bs = -1
  for (const it of items) {
    const last = st.seen[it.key]
    const since = last == null ? NEVER : st.j - last
    const s = it.w * (since + 1)
    if (s > bs) [best, bs] = [it, s]
  }
  return best
}

/** The next stop, and the state to pass next time (the input state is not changed). */
export function nextStop(state: TourState, input: TourInput): { stop: TourStop; state: TourState } {
  const st: TourState = { ...state, seen: { ...state.seen } }
  const k = st.k++
  if (k % 5 === 0) return { stop: k % 10 === 5 && input.host ? { kind: 'host' } : { kind: 'overview' }, state: st }

  const alerts = input.alerts ?? {}
  const deployed = input.deployedAt ?? {}
  const active: { key: string; w: number; v: string }[] = []
  const quiet: { key: string; w: number; v: string }[] = []
  for (const ns of input.namespaces) {
    if (!ns.pods.length) continue
    const w = nsWeight(ns, alerts[ns.name] ?? 0, deployed[ns.name], input.nowMs)
    ;(w > 0 ? active : quiet).push({ key: `ns:${ns.name}`, w: w || 1, v: ns.name })
  }
  const drones = (input.drones ?? []).filter(isLiveDrone).map((d) => ({ key: `agent:${d.name}`, w: droneWeight(d), v: d.name }))

  // Forget what isn't there any more, so a session that comes back counts as new.
  const keys = new Set([...active, ...quiet, ...drones].map((x) => x.key))
  for (const key of Object.keys(st.seen)) if (!keys.has(key)) delete st.seen[key]

  const anyActive = active.length > 0 || drones.length > 0
  const j = st.j
  let chosen: { key: string; v: string } | null = null
  let isDrone = false
  if (!anyActive || (j % QUIET_EVERY === QUIET_EVERY - 1 && quiet.length)) chosen = pick(quiet, st)
  if (!chosen && drones.length && (!st.lastWasDrone || (j === 0 && !active.length))) {
    chosen = pick(drones, st)
    isDrone = !!chosen
  }
  if (!chosen) chosen = pick(active, st)
  if (!chosen) chosen = pick(quiet, st)
  // Only drones and no quiet namespace left to put between them: a drone again rather than nothing.
  if (!chosen && drones.length) {
    chosen = pick(drones, st)
    isDrone = !!chosen
  }
  if (!chosen) return { stop: { kind: 'overview' }, state: st }

  st.seen[chosen.key] = j
  st.j = j + 1
  st.lastWasDrone = isDrone
  const stop: TourStop = isDrone
    ? { kind: 'agent', name: chosen.v }
    : { kind: 'ns', ns: chosen.v, why: active.some((a) => a.key === chosen!.key) ? 'active' : 'quiet' }
  return { stop, state: st }
}

/**
 * Namespace -> its newest deploy (epoch ms): Argo CD deploys of its apps (/api/deploys entries with app and
 * deployed_at), and the pods the map rings as just deployed (`recent(pod)`, map3d.ts recentlyDeployed, which leaves
 * out a node boot recreating everything).
 */
export function deployTimes(
  namespaces: { name: string; apps?: string[] | null; pods: any[] }[],
  deploys: { app?: string | null; deployed_at?: string | null }[],
  recent: (pod: any) => boolean = () => false,
): Record<string, number> {
  const byApp = new Map<string, number>()
  for (const d of deploys) {
    const t = d?.deployed_at ? Date.parse(d.deployed_at) : NaN
    if (d?.app && Number.isFinite(t)) byApp.set(d.app, Math.max(byApp.get(d.app) ?? 0, t))
  }
  const out: Record<string, number> = {}
  for (const ns of namespaces) {
    let best = 0
    for (const app of ns.apps ?? []) best = Math.max(best, byApp.get(app) ?? 0)
    for (const p of ns.pods) {
      if (!recent(p)) continue
      const t = p.deployed_at ? Date.parse(p.deployed_at) : NaN
      if (Number.isFinite(t)) best = Math.max(best, t)
    }
    if (best) out[ns.name] = best
  }
  return out
}
