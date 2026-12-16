// The kiosk's (and Full screen's) mode cycle. The 3D view's colours are each pod's status and never cycle (its other
// numbers are drawn on the buildings, utils/map3dCity.ts), so the 3D slots all show status; the flat 2D honeycomb
// still steps through the colour modes, Health in every other slot. By default the kiosk stays in 3D, so nothing
// cycles; &views=3d,2d adds a round on the 2D honeycomb after each 3D round (as long as one).
// URL parameters:  &modes=health,cpu  &views=3d,2d  &dwell=30 (seconds per slot)  &cycle=0 (off).

import type { Metric } from './honeycomb.ts'
import type { MapView } from './mapView.ts'

export const CYCLE_METRICS: Metric[] = ['health', 'memory', 'cpu', 'network', 'restarts', 'deploy']
/** The views &views= may name. */
export const CYCLE_VIEWS: MapView[] = ['3d', '2d']
/** The views cycled without &views=: 3D only (the 2D rounds showed the same thing again, flat). */
export const DEFAULT_VIEWS: MapView[] = ['3d']
/** Seconds per slot: long enough to read the legend and for the camera to make two or three tour stops. */
export const DWELL_S = 25
export const DWELL_MIN_S = 3
export const DWELL_MAX_S = 600

export interface CycleSlot {
  metric: Metric
  view: MapView
}

export interface CycleConfig {
  /** Off with &cycle=0: the kiosk then stays in Health colours and 3D, as before. */
  enabled: boolean
  modes: Metric[]
  views: MapView[]
  dwellS: number
}

function first(v: unknown): string | null {
  const x = Array.isArray(v) ? v[0] : v
  return typeof x === 'string' ? x : null
}

/** A comma list of known values, in the order given, without repeats; null when nothing in it is known. */
function list<T extends string>(raw: unknown, known: readonly T[], alias: Record<string, T> = {}): T[] | null {
  const s = first(raw)
  if (!s) return null
  const out: T[] = []
  for (const w of s.toLowerCase().split(/[\s,]+/)) {
    const k = (alias[w] ?? w) as T
    if (known.includes(k) && !out.includes(k)) out.push(k)
  }
  return out.length ? out : null
}

/** The cycle from the page's query (?modes=, ?views=, ?dwell=, ?cycle=); unknown or empty values fall back to the defaults. */
export function parseCycle(query: Record<string, unknown>, webgl = true): CycleConfig {
  const off = first(query.cycle)
  const modes = list(query.modes, CYCLE_METRICS, { since: 'deploy', 'since-deploy': 'deploy', mem: 'memory', net: 'network' }) ?? [...CYCLE_METRICS]
  let views = list(query.views, CYCLE_VIEWS) ?? [...DEFAULT_VIEWS]
  if (!webgl) views = ['2d']
  const d = Number(first(query.dwell))
  const dwellS = Number.isFinite(d) && d > 0 ? Math.min(DWELL_MAX_S, Math.max(DWELL_MIN_S, Math.round(d))) : DWELL_S
  return { enabled: off !== '0' && off !== 'false', modes, views, dwellS }
}

/** One round of modes: Health in every other slot when it is in the list (health, memory, health, cpu, ...). */
export function modeRound(modes: Metric[]): Metric[] {
  const others = modes.filter((m) => m !== 'health')
  if (!modes.includes('health') || !others.length) return [...modes]
  return others.flatMap((m) => ['health', m] as Metric[])
}

/** The colour the 3D view shows: status (the 'health' metric), whatever the slot's mode. */
export const METRIC_3D: Metric = 'health'

/** Every slot of a whole cycle: one round of modes in each view in turn; in 3D every slot is status. */
export function cycleSchedule(cfg: Pick<CycleConfig, 'modes' | 'views'>): CycleSlot[] {
  const round = modeRound(cfg.modes)
  return cfg.views.flatMap((view) => round.map((metric) => ({ metric: view === '3d' ? METRIC_3D : metric, view })))
}

/** The slot `step` steps in (it wraps around). */
export function slotAt(schedule: CycleSlot[], step: number): CycleSlot | null {
  if (!schedule.length) return null
  const n = schedule.length
  return schedule[((step % n) + n) % n]
}

export interface CycleClock {
  /** Index into the schedule; -1 = still showing what was on screen when the cycle started. */
  step: number
  /** Seconds shown in this slot so far (not counting pauses). */
  inSlot: number
}

/**
 * Moves the clock on by `dt` seconds. While paused (someone tapped in the last minute, or a details panel is open)
 * the slot holds, and the cycle carries on from there afterwards instead of jumping ahead.
 */
export function tick(clock: CycleClock, dt: number, paused: boolean, dwellS: number): CycleClock {
  if (paused) return clock
  const inSlot = clock.inSlot + dt
  if (inSlot < dwellS) return { step: clock.step, inSlot }
  return { step: clock.step + 1, inSlot: 0 }
}

/** Whether the cycle has anything to change: more than one slot that differs from the others. */
export function cycles(schedule: CycleSlot[]): boolean {
  return new Set(schedule.map((s) => `${s.metric}/${s.view}`)).size > 1
}
