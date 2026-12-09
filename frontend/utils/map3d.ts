// Layout and helpers for the cluster map's 3D view (components/ClusterMap3D.vue). Pure functions, so they
// can be unit tested. Ported from the ambient display's Cluster 3D slide (MCheli/ambient-display,
// web/hexmap.js), with this page's /api/map field names.

import { cellCenter, spiral } from './honeycomb.ts'

/** Tallest and shortest column, in world units (a hexagon has radius 1). */
export const HEIGHT_MAX = 6
export const HEIGHT_MIN = 0.22

/** Column height for memory position t (0..1 on the log memory scale); null = no data. */
export function columnHeight(t: number | null): number {
  return t == null ? HEIGHT_MIN : HEIGHT_MIN + 0.3 + t * (HEIGHT_MAX - HEIGHT_MIN - 0.3)
}

/** Biggest namespaces first, then by name: the same order as the 2D map, so both views read alike. */
export function sortNamespaces<T extends { name: string; pods: unknown[] }>(namespaces: T[]): T[] {
  return [...namespaces].sort((a, b) => b.pods.length - a.pods.length || a.name.localeCompare(b.name))
}

export interface PackOptions {
  gapX?: number
  gapY?: number
  captionH?: number
  textWidth?: (name: string) => number
}

export interface Packed<N> {
  width: number
  height: number
  clusters: { ns: N; cells: { pod: any; cx: number; cy: number }[] }[]
}

/** One hex spiral per namespace, packed into rows of the given width that share a baseline. */
export function pack<N extends { name: string; pods: any[] }>(namespaces: N[], size: number, width: number, opts: PackOptions = {}): Packed<N> {
  const { gapX = size * 0.9, gapY = size * 0.4, captionH = 0, textWidth = () => 0 } = opts
  const pad = size * 1.12
  const items = namespaces.map((ns) => {
    const centers = spiral(ns.pods.length).map(([q, r]) => cellCenter(q, r, size))
    const xs = centers.map((c) => c[0])
    const ys = centers.map((c) => c[1])
    const minX = Math.min(...xs) - pad
    const minY = Math.min(...ys) - pad
    const hexW = Math.max(...xs) - Math.min(...xs) + 2 * pad
    const hexH = Math.max(...ys) - Math.min(...ys) + 2 * pad
    const w = Math.max(hexW, textWidth(ns.name) + size * 0.4)
    return { ns, centers, minX, minY, hexW, hexH, w, h: hexH + captionH }
  })
  const rows: { items: typeof items; w: number }[] = []
  for (const it of items) {
    const row = rows[rows.length - 1]
    if (row && row.w + gapX + it.w <= width) {
      row.items.push(it)
      row.w += gapX + it.w
    } else rows.push({ items: [it], w: it.w })
  }
  const clusters: Packed<N>['clusters'] = []
  let y = 0
  for (const row of rows) {
    const rowH = Math.max(...row.items.map((it) => it.h))
    let x = (width - row.w) / 2
    for (const it of row.items) {
      const top = y + rowH - it.h
      const ox = x + (it.w - it.hexW) / 2 - it.minX
      const oy = top - it.minY
      clusters.push({ ns: it.ns, cells: it.ns.pods.map((pod, i) => ({ pod, cx: it.centers[i][0] + ox, cy: it.centers[i][1] + oy })) })
      x += it.w + gapX
    }
    y += rowH + gapY
  }
  return { clusters, width, height: Math.max(0, y - gapY) }
}

export interface Cell {
  pod: any
  x: number
  z: number
}
export interface Cluster3D<N> {
  ns: N
  cells: Cell[]
  x: number
  z: number
  radius: number
}
export interface World<N> {
  width: number
  height: number
  clusters: Cluster3D<N>[]
}

/** The honeycomb packed with hexagon radius 1 into roughly a 4:3 field, centred on the origin (x, z). */
export function worldLayout<N extends { name: string; pods: any[] }>(namespaces: N[]): World<N> {
  const opts: PackOptions = { gapX: 1.6, gapY: 1.6, captionH: 0.6, textWidth: (name) => Math.min(6, name.length * 0.32) }
  const list = namespaces.filter((ns) => ns.pods.length)
  let best: (Packed<N> & { score: number }) | null = null
  for (let w = 16; w <= 140; w += 2) {
    const p = pack(list, 1, w, opts)
    const score = Math.abs(Math.log((p.height || 1) / w / 0.75))
    if (!best || score < best.score) best = { ...p, score }
  }
  const ox = best!.width / 2
  const oz = best!.height / 2
  return {
    width: best!.width,
    height: best!.height,
    clusters: best!.clusters.map((c) => {
      const cells = c.cells.map((cell) => ({ pod: cell.pod, x: cell.cx - ox, z: cell.cy - oz }))
      const x = cells.reduce((s, q) => s + q.x, 0) / cells.length
      const z = cells.reduce((s, q) => s + q.z, 0) / cells.length
      const radius = Math.max(1.2, ...cells.map((q) => Math.hypot(q.x - x, q.z - z) + 1))
      return { ns: c.ns, cells, x, z, radius }
    }),
  }
}

type RingPod = {
  restarts?: number | null
  boot_restart?: boolean | null
  restarting?: boolean | null
  health?: string | null
  owner?: string | null
  deployed_at?: string | null
  deploy_age_seconds?: number | null
}
/** The node's last boot, from /api/map: restarts and pod (re)creations inside its settle window are the boot. */
export type BootInfo = { node_boot_at?: string | null; boot_settle_seconds?: number | null } | null | undefined

/** A rollout this recent gets the slow teal "just deployed" ring. */
export const DEPLOY_RING_S = 30 * 60
const BOOT_SETTLE_DEFAULT_S = 15 * 60

/**
 * Restarts that count in the Restarts colour view: a node reboot restarts every container once, so the
 * restart a boot caused is left out (never below 0). The raw count stays in the details panel.
 */
export function countedRestarts(pod: RingPod): number {
  return Math.max(0, (pod.restarts ?? 0) - (pod.boot_restart ? 1 : 0))
}

/**
 * Whether the pod's workload was rolled out in the last 30 minutes (deployed_at is the ReplicaSet's creation
 * for a Deployment, the pod's own otherwise). Finished Jobs aren't deploys, and anything created inside the
 * boot window counts as the reboot recreating it, not as a deploy (the map can't tell an image change there).
 */
export function recentlyDeployed(pod: RingPod, boot?: BootInfo): boolean {
  const age = pod.deploy_age_seconds
  if (age == null || age < 0 || age > DEPLOY_RING_S) return false
  if (pod.health === 'done' || (pod.owner ?? '').startsWith('Job/')) return false
  const bootAt = boot?.node_boot_at ? Date.parse(boot.node_boot_at) : NaN
  const at = pod.deployed_at ? Date.parse(pod.deployed_at) : NaN
  if (Number.isFinite(bootAt)) {
    if (!Number.isFinite(at)) return false
    const settle = (boot?.boot_settle_seconds ?? BOOT_SETTLE_DEFAULT_S) * 1000
    if (at >= bootAt && at <= bootAt + settle) return false
  }
  return true
}

/**
 * The ring at a pod's foot, the same in every colour view; healthy, settled pods have none.
 *   'restarting'  red, fast double pulse: the API's `restarting` (a back-off now or a real restart in the
 *                 last hour; restarts a node boot causes are left out once the pod is ready again)
 *   'deployed'    one slow teal ring: rolled out in the last 30 minutes (recentlyDeployed)
 * Not ready / failing stay beams and alerts the ◆ marker: they get no ring.
 */
export type RingKind = 'restarting' | 'deployed' | null
export function ringKind(pod: RingPod, boot?: BootInfo): RingKind {
  if (pod.restarting) return 'restarting'
  return recentlyDeployed(pod, boot) ? 'deployed' : null
}

/** Tour stops in order of interest: failing first, then not ready, then alerts, then biggest by memory. */
export function cameraStops<N extends { name: string; pods: any[] }>(clusters: Cluster3D<N>[], alerts: Record<string, number> = {}): Cluster3D<N>[] {
  const score = (c: Cluster3D<N>) => {
    const bad = c.ns.pods.filter((p) => p.health === 'bad').length
    const warn = c.ns.pods.filter((p) => p.health === 'warn').length
    const mem = c.ns.pods.reduce((s, p) => s + (p.memory_bytes || 0), 0)
    return bad * 1e15 + warn * 1e14 + (alerts[c.ns.name] || 0) * 1e13 + mem
  }
  return [...clusters].sort((a, b) => score(b) - score(a))
}

export interface AlertLike {
  epoch?: number | null
  title?: string | null
  message?: string | null
  tags?: string[] | null
}

const escapeRe = (s: string) => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')

/** The words an alert may use for a namespace: its name, its apps and its workloads. */
export function namespaceWords(ns: { name: string; apps?: string[] | null; pods?: any[] }): string[] {
  const workloads = (ns.pods ?? []).map((p) => p.owner?.split('/').slice(1).join('/') || p.name).filter(Boolean)
  return [...new Set([ns.name, ...(ns.apps ?? []), ...workloads])]
}

/**
 * Namespace -> how many alerts since `since` (epoch seconds) mention it (its name, an app or a workload in it,
 * as a whole word, three letters or more). ntfy alerts aren't tagged with a namespace, so a mention is the best
 * link there is. Same rule as the ambient display's slide.
 */
export function alertCounts(alerts: AlertLike[], namespaces: { name: string; apps?: string[] | null; pods?: any[] }[], since: number): Record<string, number> {
  const texts = alerts
    .filter((a) => (a.epoch ?? 0) >= since)
    .map((a) => [a.title ?? '', a.message ?? '', (a.tags ?? []).join(' ')].join(' ').toLowerCase())
  // A Grafana alert names its namespace as a label: then it counts there alone, not for every namespace its text
  // mentions (its "grafana" source tag would otherwise count it under the grafana namespace too).
  const labelled = texts.map((t) => new Set([...t.matchAll(/\bnamespace\s*[=:]\s*([a-z0-9][a-z0-9-]*)/g)].map((m) => m[1])))
  const out: Record<string, number> = {}
  for (const ns of namespaces) {
    const pats = namespaceWords(ns)
      .filter((w) => w.length >= 3)
      .map((w) => new RegExp(`(?<![\\w-])${escapeRe(w.toLowerCase())}(?![\\w-])`))
    const n = texts.filter((t, i) => (labelled[i].size ? labelled[i].has(ns.name) : pats.some((p) => p.test(t)))).length
    if (n) out[ns.name] = n
  }
  return out
}

/** One alert as the namespace panel lists it (the ambient display's Cluster 3D slide shows the same). */
export interface NsAlert {
  title: string
  state: 'firing' | 'recovered' | 'quiet'
  first: number
  last: number
  back: number | null
  count: number
  review: string | null
  note: string | null
}

export const NS_ALERTS_MAX = 3
const STATE_RANK: Record<string, number> = { firing: 0, quiet: 1, recovered: 2 }
// Grafana titles start with "🚨 [FIRING:2]" or "✅ [RESOLVED]", which would contradict the state shown beside them.
const GRAFANA_PREFIX = /^\W*\[(firing(:\d+)?|resolved)\]\s*/i
const clip = (s: unknown, n: number) => {
  const t = String(s ?? '').split(/\s+/).filter(Boolean).join(' ')
  return t.length <= n ? t : `${t.slice(0, n - 1).trimEnd()}…`
}

/**
 * Namespace -> its alert incidents (from /api/alerts/incidents) active since `since`: still firing first, then
 * newest, with the triage status and note once someone reviewed it. Matched like alertCounts: a Grafana namespace
 * label if the alerts carry one, else the namespace's name, apps or workloads as whole words.
 */
export function alertLists(
  incidents: any[],
  namespaces: { name: string; apps?: string[] | null; pods?: any[] }[],
  since: number,
): Record<string, NsAlert[]> {
  const items = incidents
    .filter((inc) => (inc.last_epoch ?? 0) >= since)
    .map((inc) => {
      const sub: any[] = inc.alerts ?? []
      const text = [inc.title ?? '', ...sub.map((a) => `${a.title ?? ''} ${a.message ?? ''} ${(a.tags ?? []).join(' ')}`)].join(' ').toLowerCase()
      const status = inc.status ?? 'open'
      const item: NsAlert = {
        title: clip(String(inc.title || 'Alert').replace(GRAFANA_PREFIX, '').replace(' Homelab alerts', ''), 100) || 'Alert',
        state: inc.state === 'recovered' || inc.state === 'quiet' ? inc.state : 'firing',
        first: inc.first_epoch ?? inc.last_epoch ?? 0,
        last: inc.last_epoch ?? 0,
        back: sub.find((a) => a.recovery)?.epoch ?? null,
        count: Number(inc.failures || inc.count || 1),
        review: status === 'open' ? null : status,
        note: clip(inc.triage?.note, 160) || null,
      }
      const own = new Set([...text.matchAll(/\bnamespace\s*[=:]\s*([a-z0-9][a-z0-9-]*)/g)].map((m) => m[1]))
      return { text, own, item }
    })
  const out: Record<string, NsAlert[]> = {}
  for (const ns of namespaces) {
    const pats = namespaceWords(ns)
      .filter((w) => w.length >= 3)
      .map((w) => new RegExp(`(?<![\\w-])${escapeRe(w.toLowerCase())}(?![\\w-])`))
    const hits = items.filter((x) => (x.own.size ? x.own.has(ns.name) : pats.some((p) => p.test(x.text)))).map((x) => x.item)
    if (hits.length) out[ns.name] = hits.sort((a, b) => (STATE_RANK[a.state] ?? 1) - (STATE_RANK[b.state] ?? 1) || b.last - a.last)
  }
  return out
}

const REVIEW_WORD: Record<string, string> = { investigating: 'being looked at', resolved: 'reviewed: resolved', ignored: 'reviewed: ignored' }
const clockAt = (s: number) => new Date(s * 1000).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })
const agoS = (s: number, nowS: number) => {
  const m = Math.max(0, Math.round((nowS - s) / 60))
  return m < 60 ? `${m} min ago` : `${Math.round(m / 60)} h ago`
}

/** "FIRING" + "since 9:25 PM (2 h ago) · 6×", "RECOVERED" + "9:25 PM → 9:27 PM"; quiet = no recovery seen. */
export function alertWhen(a: NsAlert, nowS = Date.now() / 1000): { word: string; when: string } {
  const n = a.count > 1 ? ` · ${a.count}×` : ''
  if (a.state === 'recovered')
    return { word: 'RECOVERED', when: `${a.back && a.back > a.first ? `${clockAt(a.first)} → ${clockAt(a.back)}` : agoS(a.back || a.last, nowS)}${n}` }
  if (a.state === 'quiet') return { word: 'NOT RECOVERED', when: `last ${clockAt(a.last)} (${agoS(a.last, nowS)})${n}` }
  return { word: 'FIRING', when: `since ${clockAt(a.first)} (${agoS(a.first, nowS)})${n}` }
}

export function reviewWord(r: string | null): string | null {
  return r ? (REVIEW_WORD[r] ?? r) : null
}

/** A CSS colour from the map ('#rrggbb' or 'rgb(r, g, b)') as 0..1 floats. */
export function cssRgb(c: string): [number, number, number] {
  const m = /^rgba?\(\s*([\d.]+)[,\s]+([\d.]+)[,\s]+([\d.]+)/i.exec(c)
  if (m) return [Number(m[1]) / 255, Number(m[2]) / 255, Number(m[3]) / 255]
  const h = c.replace('#', '')
  const full = h.length === 3 ? h.split('').map((x) => x + x).join('') : h
  const n = parseInt(full.slice(0, 6), 16)
  if (Number.isNaN(n)) return [0.14, 0.15, 0.18]
  return [((n >> 16) & 255) / 255, ((n >> 8) & 255) / 255, (n & 255) / 255]
}

/**
 * Where a ray first hits a pod column (a vertical cylinder of radius r standing on y = 0 with height h), or null.
 * Columns are hexagonal prisms; a cylinder just inside them is close enough for picking.
 */
export function rayColumn(
  o: [number, number, number],
  d: [number, number, number],
  cx: number,
  cz: number,
  r: number,
  h: number,
): number | null {
  let best: number | null = null
  const ox = o[0] - cx
  const oz = o[2] - cz
  const a = d[0] * d[0] + d[2] * d[2]
  if (a > 1e-12) {
    const b = 2 * (ox * d[0] + oz * d[2])
    const c = ox * ox + oz * oz - r * r
    const disc = b * b - 4 * a * c
    if (disc >= 0) {
      const t = (-b - Math.sqrt(disc)) / (2 * a)
      const y = o[1] + t * d[1]
      if (t > 0 && y >= 0 && y <= h) best = t
    }
  }
  if (Math.abs(d[1]) > 1e-12) {
    const t = (h - o[1]) / d[1]
    if (t > 0) {
      const x = ox + t * d[0]
      const z = oz + t * d[2]
      if (x * x + z * z <= r * r && (best == null || t < best)) best = t
    }
  }
  return best
}
