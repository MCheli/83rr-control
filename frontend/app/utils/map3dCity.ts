// The 3D map as a city (components/ClusterMap3D.vue): each pod a building whose colour is its status alone, and
// whose details show its other numbers at all times. Pure functions, unit tested in tests/map3dCity.test.ts.
//   colour     status, steady (never the 2D map's metric, never cycling): buildingStatus / STATUS_3D
//   height     memory in use (map3d columnHeight, log scale); a wire scaffold above it up to the memory limit
//   windows    CPU: more lit windows = more CPU (log scale), steady warm white (windowLevel)
//   pips       restarts: a stacked tier on the roof per restart up to 5, a spire on top for more (restartPips)
//   antenna    log lines per minute, last 15 min (antennaHeight); its tip white, amber with warnings, red with errors
//   crown      the band round the roof edge: brighter = more network traffic (crownLevel)

import { countedRestarts } from './map3d.ts'
import { makeScale, position, type Scale } from './honeycomb.ts'

export type BuildingStatus = 'healthy' | 'starting' | 'notready' | 'failing' | 'completed'

/** Legend order, colour and words. The colours stay put: a building only changes colour when its status does. */
export const STATUS_3D: Record<BuildingStatus, { color: string; label: string; what: string }> = {
  healthy: { color: '#0ca30c', label: 'Healthy', what: 'running and ready' },
  starting: { color: '#f2d20f', label: 'Starting', what: 'pending, pulling or initialising' },
  notready: { color: '#f07c1a', label: 'Not ready', what: 'running but not ready, or terminating' },
  failing: { color: '#d03b3b', label: 'Failing', what: 'crashing, failed or restarting now' },
  completed: { color: '#4a505a', label: 'Completed', what: 'a finished job or run' },
}
export const STATUS_ORDER: BuildingStatus[] = ['healthy', 'starting', 'notready', 'failing', 'completed']

// Container waiting reasons (and pod statuses) that mean "on its way up", not "stuck".
const STARTING = new Set(['Pending', 'ContainerCreating', 'PodInitializing', 'Init'])
/** A running container that isn't ready yet this soon after the pod started counts as starting. */
export const STARTING_GRACE_S = 180

type StatusPod = {
  health?: string | null
  phase?: string | null
  status?: string | null
  age_seconds?: number | null
  containers?: { state?: string | null; reason?: string | null; ready?: boolean | null }[] | null
}

/**
 * The building's status from /api/map's fields. The API's health word decides healthy / failing / completed;
 * its "warn" is split into starting (Pending, ContainerCreating, PodInitializing, Init:..., or not ready yet in
 * the first three minutes) and not ready (running but not ready later on, Terminating, Unknown).
 */
export function buildingStatus(pod: StatusPod): BuildingStatus {
  const h = pod.health
  if (h === 'done') return 'completed'
  if (h === 'bad') return 'failing'
  if (h !== 'warn') return 'healthy'
  const s = pod.status ?? ''
  if (s === 'Terminating' || s === 'Unknown') return 'notready'
  if (pod.phase === 'Pending' || STARTING.has(s) || s.startsWith('Init:')) return 'starting'
  const waiting = (pod.containers ?? []).filter((c) => c.state === 'waiting')
  if (waiting.length && waiting.every((c) => STARTING.has(c.reason ?? '') || (c.reason ?? '').startsWith('Init'))) return 'starting'
  if (pod.age_seconds != null && pod.age_seconds < STARTING_GRACE_S) return 'starting'
  return 'notready'
}

/** Pods per status, every status present (0 when none), for the legend. */
export function statusCounts(pods: StatusPod[]): Record<BuildingStatus, number> {
  const out = Object.fromEntries(STATUS_ORDER.map((s) => [s, 0])) as Record<BuildingStatus, number>
  for (const p of pods) out[buildingStatus(p)]++
  return out
}

/** One shared memory scale for heights and scaffolds: usage and limits together, so a limit is never off the top. */
export function memoryScale(pods: { memory_bytes?: number | null; memory_limit_bytes?: number | null }[]): Scale {
  const vals: number[] = []
  for (const p of pods) {
    if (p.memory_bytes != null) vals.push(p.memory_bytes)
    if (p.memory_limit_bytes != null) vals.push(p.memory_limit_bytes)
  }
  return makeScale(vals, 'memory')
}

/** The windows' CPU scale: log, from 1 millicore (an idle pod stays dark) to the busiest pod or 1 core, whichever is
 *  more, so a quiet cluster doesn't light every building up. */
export const CPU_FLOOR = 0.001
export function cpuScale(pods: { cpu_cores?: number | null }[]): Scale {
  const hi = Math.max(1, ...pods.map((p) => p.cpu_cores ?? 0).filter((v) => Number.isFinite(v)))
  return { lo: CPU_FLOOR, hi, shift: 0, invert: false }
}

/** Share of windows lit for a pod's CPU (0..1) on cpuScale; none without CPU, a few for any. */
export function windowLevel(cpu: number | null | undefined, scale: Scale): number {
  if (cpu == null || !(cpu > 0)) return 0
  // A little under linear at the low end, so 3 millicores reads darker than 30.
  return 0.04 + 0.91 * Math.pow(position(cpu, scale), 1.3)
}

/** Restart pips on the roof: one tier per counted restart (the node boot's left out) up to 5, then a spire. */
export const PIPS_MAX = 5
export function restartPips(pod: Parameters<typeof countedRestarts>[0]): { tiers: number; spire: boolean } {
  const n = countedRestarts(pod)
  return { tiers: Math.min(PIPS_MAX, n), spire: n > PIPS_MAX }
}

/** Antenna mast height (world units) for log lines per minute: log scale, a short stub for a quiet pod. */
export const ANTENNA_MIN = 0.18
export const ANTENNA_MAX = 2.2
export function antennaHeight(linesPerMin: number): number {
  if (!(linesPerMin > 0)) return ANTENNA_MIN
  return Math.min(ANTENNA_MAX, ANTENNA_MIN + 0.62 * Math.log10(1 + linesPerMin))
}

/** The antenna tip: errors beat warnings; a pod that logged nothing has no light. */
export type TipKind = 'error' | 'warn' | 'normal' | 'off'
export function tipKind(c: { lines: number; warnings: number; errors: number }): TipKind {
  if (c.errors > 0) return 'error'
  if (c.warnings > 0) return 'warn'
  return c.lines > 0 ? 'normal' : 'off'
}
export const TIP_RGB: Record<TipKind, [number, number, number]> = {
  error: [1, 0.25, 0.18],
  warn: [1, 0.72, 0.2],
  normal: [0.92, 0.95, 1],
  off: [0, 0, 0],
}

/** Network traffic (rx + tx) on the cluster's log scale, 0..1, for the roof crown; host-network pods are left at 0. */
export function netOf(p: { net_rx_bytes_per_s?: number | null; net_tx_bytes_per_s?: number | null; host_network?: boolean | null }): number | null {
  if (p.host_network) return null
  if (p.net_rx_bytes_per_s == null && p.net_tx_bytes_per_s == null) return null
  return (p.net_rx_bytes_per_s ?? 0) + (p.net_tx_bytes_per_s ?? 0)
}
export function crownLevel(net: number | null, scale: Scale): number {
  if (net == null || !(net > 0)) return 0
  return position(net, scale)
}

/** Log counts by "namespace/pod" from /api/logs3d. */
export type PodLogs = { lines: number; warnings: number; errors: number; lines_per_min: number }
export function logIndex(body: any): Map<string, PodLogs> | null {
  if (!body || body.measured === false || !Array.isArray(body.pods)) return null
  const out = new Map<string, PodLogs>()
  for (const p of body.pods) {
    if (typeof p?.namespace !== 'string' || typeof p?.pod !== 'string') continue
    out.set(`${p.namespace}/${p.pod}`, {
      lines: Number(p.lines) || 0,
      warnings: Number(p.warnings) || 0,
      errors: Number(p.errors) || 0,
      lines_per_min: Number(p.lines_per_min) || 0,
    })
  }
  return out
}

/** A pod's log counts: zeros when the counts were measured and it logged nothing in the window (OpenSearch has no
 *  bucket for it), null when there are no counts at all (OpenSearch down). */
export function podLogsOf(index: Map<string, PodLogs> | null | undefined, namespace: string, pod: string): PodLogs | null {
  if (!index) return null
  return index.get(`${namespace}/${pod}`) ?? { lines: 0, warnings: 0, errors: 0, lines_per_min: 0 }
}

/** The numbers on a building's plaque (CPU, MEM, restarts, logs/min); null fields show as a dash. */
export function plaqueLines(
  p: { cpu_cores?: number | null; memory_bytes?: number | null; memory_limit_bytes?: number | null } & Parameters<typeof countedRestarts>[0],
  logs: PodLogs | null | undefined,
  fmt: { cores: (v: number) => string; bytes: (v: number) => string },
): [string, string][] {
  const mem = p.memory_bytes == null ? '—' : fmt.bytes(p.memory_bytes) + (p.memory_limit_bytes ? ` / ${fmt.bytes(p.memory_limit_bytes)}` : '')
  return [
    ['CPU', p.cpu_cores == null ? '—' : fmt.cores(p.cpu_cores)],
    ['MEM', mem],
    ['RST', String(countedRestarts(p))],
    ['LOG', logs ? `${logs.lines_per_min < 10 ? logs.lines_per_min.toFixed(1) : Math.round(logs.lines_per_min)}/min` : '—'],
  ]
}
