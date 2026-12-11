// ntfy alerts → grouped incidents. A "failed: X" and a later "recovered: X" share a key, so the
// group's latest message tells whether it is still active.

export interface Alert {
  id: string
  time: string
  epoch: number
  title?: string | null
  message?: string | null
  priority: number
  tags?: string[]
  click?: string | null
  source?: string | null
}

export interface AlertGroup {
  key: string
  title: string
  latest: Alert
  first: Alert
  count: number
  maxPriority: number
  resolved: boolean
  source: string
  items: Alert[]
}

const RECOVERY = /\b(recovered|resolved|back up|is up|succeeded again|ok again)\b|✅/i
const NOISE = /\b(failed|failing|recovered|resolved|firing|alerting|down|up|again|is|back)\b|\[(firing|resolved)(:\d+)?\]|[✅❌⚠️🔥]/gi

export function isRecovery(a: Alert): boolean {
  const t = a.title ?? ''
  // Uptime Kuma titles its recoveries "<monitor> Up [Uptime-Kuma]".
  const kumaUp = /\bup\b/i.test(t) && !/\b(down|fail|failing|error)\b/i.test(t)
  return RECOVERY.test(t) || kumaUp || (a.tags ?? []).some((x) => x === 'white_check_mark' || x === 'heavy_check_mark' || x === 'resolved')
}

/** An unresolved group whose last message is older than this is shown as "quiet", not open. */
export const QUIET_AFTER_S = 24 * 3600

export function groupState(g: AlertGroup, nowMs = Date.now()): 'resolved' | 'open' | 'quiet' {
  if (g.resolved) return 'resolved'
  return nowMs / 1000 - g.latest.epoch > QUIET_AFTER_S ? 'quiet' : 'open'
}

export function alertKey(a: Alert): string {
  return (a.title ?? a.message ?? '').replace(NOISE, ' ').replace(/[:\-–]+/g, ' ').replace(/\s+/g, ' ').trim().toLowerCase()
}

/** Best-effort sender: ntfy tags first (cron, grafana, kuma, …), then words in the title. */
export function alertSource(a: Alert): string {
  if (a.source) return a.source
  const known = ['cron', 'grafana', 'opensearch', 'kuma', 'uptime-kuma', 'dependency-track', 'deptrack', 'watchtower', 'ups', 'nut', 'backup', 'fail2ban', 'argocd', 'k8s']
  const tags = (a.tags ?? []).map((t) => t.toLowerCase())
  for (const k of known) if (tags.includes(k)) return normalizeSource(k)
  const t = `${a.title ?? ''}`.toLowerCase()
  if (t.includes('cron job')) return 'cron'
  if (t.includes('[firing') || t.includes('grafana')) return 'grafana'
  if (t.includes('monitor') || t.includes('opensearch')) return 'opensearch'
  if (t.includes('kuma') || /\b(down|up)\b/.test(t)) return 'uptime-kuma'
  if (t.includes('dependency') || t.includes('cve')) return 'dependency-track'
  if (t.includes('ups') || t.includes('battery')) return 'ups'
  if (t.includes('backup')) return 'backup'
  if (t.includes('watchtower') || t.includes('image updater')) return 'updates'
  return 'other'
}

function normalizeSource(k: string): string {
  if (k === 'kuma') return 'uptime-kuma'
  if (k === 'deptrack') return 'dependency-track'
  if (k === 'nut') return 'ups'
  return k
}

export function groupAlerts(list: Alert[]): AlertGroup[] {
  const map = new Map<string, AlertGroup>()
  const sorted = [...list].sort((a, b) => b.epoch - a.epoch)
  for (const a of sorted) {
    const key = alertKey(a) || a.id
    let g = map.get(key)
    if (!g) {
      g = { key, title: a.title || 'Alert', latest: a, first: a, count: 0, maxPriority: 0, resolved: isRecovery(a), source: alertSource(a), items: [] }
      map.set(key, g)
    }
    g.items.push(a)
    g.count++
    g.first = a
    if (!isRecovery(a)) {
      g.maxPriority = Math.max(g.maxPriority, a.priority)
      if (isRecovery(g.latest) && g.title === g.latest.title) g.title = a.title || g.title
    }
  }
  return [...map.values()]
}

/**
 * The phone summary's incident list: still-firing incidents first (highest priority, then newest),
 * then the ones that resolved or went quiet in the last 24 h (newest first). Priority ≥ 3 only.
 */
export function phoneIncidents(list: Alert[], nowMs = Date.now(), limit = 8): { group: AlertGroup; state: 'open' | 'resolved' | 'quiet' }[] {
  const groups = groupAlerts(list)
    .filter((g) => g.maxPriority >= 3)
    .map((group) => ({ group, state: groupState(group, nowMs) }))
  const open = groups.filter((x) => x.state === 'open').sort((a, b) => b.group.maxPriority - a.group.maxPriority || b.group.latest.epoch - a.group.latest.epoch)
  const recent = groups
    .filter((x) => x.state !== 'open' && nowMs / 1000 - x.group.latest.epoch < 24 * 3600)
    .sort((a, b) => b.group.latest.epoch - a.group.latest.epoch)
  return [...open, ...recent].slice(0, limit)
}

export function priorityTone(p: number): string {
  return p >= 5 ? 'bad' : p >= 4 ? 'bad' : p >= 3 ? 'warn' : p >= 2 ? 'info' : 'muted'
}

export function priorityLabel(p: number): string {
  return ['', 'min', 'low', 'default', 'high', 'urgent'][p] ?? `p${p}`
}

/** Counts per hour for the last `hours` hours: [ts, count]. */
export function hourlyCounts(list: Alert[], hours = 24, nowMs = Date.now()): [number, number][] {
  const end = Math.floor(nowMs / 3600_000) * 3600
  const out: [number, number][] = []
  for (let i = hours - 1; i >= 0; i--) out.push([end - i * 3600, 0])
  for (const a of list) {
    const b = Math.floor(a.epoch / 3600) * 3600
    const slot = out.find((x) => x[0] === b)
    if (slot) slot[1]++
  }
  return out
}
