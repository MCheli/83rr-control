// What the 3D view's info panel shows while the auto tour is on (components/ClusterMap3D.vue): one namespace at a
// namespace stop, the whole server at an overview stop. Pure functions over what the page already fetches
// (/api/map, /api/deploys, /api/alerts/incidents), so they can be unit tested.

import { shortImage } from './format.ts'
import { CLUSTER_DESCRIPTION, describeNamespace } from './namespaceDescriptions.ts'
import type { NsAlert } from './map3d.ts'

export interface HealthCounts {
  ok: number
  warn: number
  bad: number
  done: number
}

export interface DeployInfo {
  /** ISO time of the newest deploy. */
  at: string
  /** The Argo CD app it was (null when only the map's pod times were known). */
  app: string | null
  /** What changed, when the data says: "new image cookbook:latest@6536bcc", "config change b90bfe4", "re-sync". */
  what: string | null
}

export interface ArgoInfo {
  sync: string
  health: string
  tone: 'ok' | 'warn' | 'bad'
  apps: number
}

export interface NsInfo {
  kind: 'ns'
  name: string
  title: string
  description: string
  apps: string[]
  pods: number
  health: HealthCounts
  /** "All 3 pods healthy", "1 failing · 2 healthy", ... */
  healthLine: string
  tone: 'ok' | 'warn' | 'bad'
  memoryBytes: number | null
  memoryLimitBytes: number | null
  cpuCores: number | null
  restarts: number
  restartingNow: number
  /** Every restart counted came from the node booting. */
  bootOnly: boolean
  deploy: DeployInfo | null
  argo: ArgoInfo | null
  /** Seconds since the newest and the oldest running pod started. */
  newestAgeS: number | null
  oldestAgeS: number | null
  alerts: NsAlert[]
  alertCount: number
  moreAlerts: number
}

export interface ClusterInfo {
  kind: 'cluster'
  title: string
  description: string
  namespaces: number
  pods: number
  health: HealthCounts
  healthLine: string
  tone: 'ok' | 'warn' | 'bad'
  memoryBytes: number | null
  cpuCores: number | null
  restarts: number
  restartingNow: number
  bootOnly: boolean
  argo: { apps: number; synced: number; healthy: number; tone: 'ok' | 'warn' | 'bad' }
  deploy: DeployInfo | null
  bootAt: string | null
  alertCount: number
  /** Namespaces alerts named, most first. */
  alertNamespaces: { name: string; count: number }[]
  moreAlertNamespaces: number
}

export const INFO_ALERTS_MAX = 3
export const INFO_ALERT_NS_MAX = 4

function countHealth(pods: any[]): HealthCounts {
  const c: HealthCounts = { ok: 0, warn: 0, bad: 0, done: 0 }
  for (const p of pods) if (p.health in c) c[p.health as keyof HealthCounts]++
  return c
}

/** One line for the pod states, worst first; completed jobs come last and only when there are any. */
export function healthLine(c: HealthCounts): string {
  const live = c.ok + c.warn + c.bad
  const s = (n: number) => (n === 1 ? '' : 's')
  const done = c.done ? ` · ${c.done} completed job${s(c.done)}` : ''
  if (!live) return c.done ? `${c.done} completed job${s(c.done)}` : 'No pods'
  if (!c.warn && !c.bad) return `${live === 1 ? 'Healthy, 1 pod' : `All ${live} pods healthy`}${done}`
  const parts = [c.bad && `${c.bad} failing`, c.warn && `${c.warn} not ready`, c.ok && `${c.ok} healthy`].filter(Boolean)
  return parts.join(' · ') + done
}

function healthTone(c: HealthCounts): 'ok' | 'warn' | 'bad' {
  return c.bad ? 'bad' : c.warn ? 'warn' : 'ok'
}

function sumOrNull(pods: any[], key: string): number | null {
  const vals = pods.map((p) => p[key]).filter((v): v is number => typeof v === 'number')
  return vals.length ? vals.reduce((s, v) => s + v, 0) : null
}

const ageS = (iso: string | null | undefined, nowMs: number) => {
  const t = iso ? Date.parse(iso) : NaN
  return Number.isNaN(t) ? null : Math.max(0, (nowMs - t) / 1000)
}

/** The image in `now` that isn't in `before` (the one Image Updater just bumped), else the first one. */
function changedImage(now: string[], before: string[] | null): string | null {
  if (!now.length) return null
  return now.find((i) => !(before ?? []).includes(i)) ?? null
}

/**
 * The newest Argo CD deploy of these apps (/api/deploys entries) and what changed against the deploy before it:
 * a new image, a config change (a new Git revision), or a re-sync of the same. Without a deploy entry it falls back
 * to the newest Argo CD sync or pod rollout the map knows, with nothing to say about what changed.
 */
export function lastDeploy(apps: string[], deploys: any[], pods: any[] = []): DeployInfo | null {
  const mine = deploys
    .filter((d) => d?.app && apps.includes(d.app) && d.deployed_at)
    .sort((a, b) => String(b.deployed_at).localeCompare(String(a.deployed_at)))
  if (mine.length) {
    const d = mine[0]
    const prev = mine.slice(1).find((x) => x.app === d.app) ?? null
    const img = changedImage(d.images ?? [], prev?.images ?? null)
    let what: string | null
    if (img) what = `${prev ? 'new image' : 'image'} ${shortImage(img)}`
    else if (prev && prev.revision !== d.revision) what = `config change ${d.revision_short ?? String(d.revision ?? '').slice(0, 7)}`
    else if (prev) what = 're-sync, nothing changed'
    else what = d.revision_short ? `revision ${d.revision_short}` : null
    return { at: d.deployed_at, app: d.app, what }
  }
  const times = [
    ...pods.map((p) => p.argocd?.last_deployed),
    ...pods.filter((p) => p.health !== 'done').map((p) => p.deployed_at),
  ].filter((t): t is string => typeof t === 'string' && !Number.isNaN(Date.parse(t)))
  if (!times.length) return null
  times.sort()
  return { at: times[times.length - 1], app: null, what: null }
}

const SYNC_RANK: Record<string, number> = { OutOfSync: 2, Unknown: 1, Synced: 0 }
const HEALTH_RANK: Record<string, number> = { Degraded: 4, Missing: 4, Unknown: 3, Progressing: 2, Suspended: 2, Healthy: 0 }

/** The Argo CD state of the namespace's apps, the worst of them when there are several. */
export function argoState(pods: any[]): ArgoInfo | null {
  const byApp = new Map<string, any>()
  for (const p of pods) if (p.argocd && p.app) byApp.set(p.app, p.argocd)
  if (!byApp.size) return null
  const list = [...byApp.values()]
  const sync = list.map((a) => a.sync ?? 'Unknown').sort((a, b) => (SYNC_RANK[b] ?? 1) - (SYNC_RANK[a] ?? 1))[0]
  const health = list.map((a) => a.health ?? 'Unknown').sort((a, b) => (HEALTH_RANK[b] ?? 3) - (HEALTH_RANK[a] ?? 3))[0]
  const hr = HEALTH_RANK[health] ?? 3
  const tone = hr >= 3 ? 'bad' : hr >= 2 || sync !== 'Synced' ? 'warn' : 'ok'
  return { sync, health, tone, apps: list.length }
}

/** The panel for one namespace of /api/map. */
export function namespaceInfo(ns: any, opts: { deploys?: any[]; alerts?: NsAlert[]; alertCount?: number; nowMs?: number } = {}): NsInfo {
  const nowMs = opts.nowMs ?? Date.now()
  const pods: any[] = ns?.pods ?? []
  const live = pods.filter((p) => p.health !== 'done')
  const apps: string[] = ns?.apps ?? []
  const d = describeNamespace(ns?.name ?? '', apps)
  const health = countHealth(pods)
  const restarts = pods.reduce((s, p) => s + (p.restarts || 0), 0)
  const restarted = pods.filter((p) => (p.restarts || 0) > 0)
  const limits = live.map((p) => p.memory_limit_bytes)
  const ages = live.map((p) => ageS(p.created, nowMs)).filter((v): v is number => v != null)
  const alerts = opts.alerts ?? []
  const alertCount = Math.max(opts.alertCount ?? 0, alerts.length)
  return {
    kind: 'ns',
    name: ns?.name ?? '',
    title: d.title,
    description: d.text,
    apps,
    pods: pods.length,
    health,
    healthLine: healthLine(health),
    tone: healthTone(health),
    memoryBytes: sumOrNull(pods, 'memory_bytes'),
    memoryLimitBytes: limits.length && limits.every((v) => typeof v === 'number') ? limits.reduce((s, v) => s + v, 0) : null,
    cpuCores: sumOrNull(pods, 'cpu_cores'),
    restarts,
    restartingNow: pods.filter((p) => p.restarting).length,
    bootOnly: restarted.length > 0 && restarted.every((p) => p.boot_restart),
    deploy: lastDeploy(apps, opts.deploys ?? [], pods),
    argo: argoState(pods),
    newestAgeS: ages.length ? Math.min(...ages) : null,
    oldestAgeS: ages.length ? Math.max(...ages) : null,
    alerts: alerts.slice(0, INFO_ALERTS_MAX),
    alertCount,
    moreAlerts: Math.max(0, alertCount - Math.min(alerts.length, INFO_ALERTS_MAX)),
  }
}

/** The panel for an overview stop: the whole server. */
export function clusterInfo(
  map: any,
  opts: { deploys?: any[]; alertsByNs?: Record<string, number> } = {},
): ClusterInfo {
  const namespaces: any[] = (map?.namespaces ?? []).filter((ns: any) => ns.pods?.length)
  const pods = namespaces.flatMap((ns) => ns.pods)
  const health = countHealth(pods)
  const byApp = new Map<string, any>()
  for (const p of pods) if (p.argocd && p.app) byApp.set(p.app, p.argocd)
  const argoList = [...byApp.values()]
  const synced = argoList.filter((a) => a.sync === 'Synced').length
  const healthy = argoList.filter((a) => a.health === 'Healthy').length
  const argoTone = argoList.some((a) => (HEALTH_RANK[a.health] ?? 3) >= 3) ? 'bad' : synced < argoList.length || healthy < argoList.length ? 'warn' : 'ok'
  // The app-of-apps "root" re-syncs whenever any app changes; the app that changed is the news.
  const deploys = (opts.deploys ?? []).filter((d) => d?.app && d.app !== 'root')
  const deploy = lastDeploy([...new Set(deploys.map((d) => d.app))], deploys)
  const alertNamespaces = Object.entries(opts.alertsByNs ?? {})
    .filter(([, n]) => n > 0)
    .map(([name, count]) => ({ name, count }))
    .sort((a, b) => b.count - a.count || a.name.localeCompare(b.name))
  return {
    kind: 'cluster',
    title: '83RR PowerEdge',
    description: CLUSTER_DESCRIPTION,
    namespaces: namespaces.length,
    pods: pods.length,
    health,
    healthLine: healthLine(health),
    tone: healthTone(health),
    memoryBytes: map?.metrics_available === false ? null : (map?.totals?.memory_bytes ?? sumOrNull(pods, 'memory_bytes')),
    cpuCores: map?.metrics_available === false ? null : (map?.totals?.cpu_cores ?? sumOrNull(pods, 'cpu_cores')),
    restarts: pods.reduce((s, p) => s + (p.restarts || 0), 0),
    restartingNow: pods.filter((p) => p.restarting).length,
    bootOnly: pods.some((p) => (p.restarts || 0) > 0) && pods.filter((p) => (p.restarts || 0) > 0).every((p) => p.boot_restart),
    argo: { apps: argoList.length, synced, healthy, tone: argoTone },
    deploy,
    bootAt: map?.node_boot_at ?? null,
    alertCount: alertNamespaces.reduce((s, x) => s + x.count, 0),
    alertNamespaces: alertNamespaces.slice(0, INFO_ALERT_NS_MAX),
    moreAlertNamespaces: Math.max(0, alertNamespaces.length - INFO_ALERT_NS_MAX),
  }
}
