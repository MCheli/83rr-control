// One verdict for the whole server, used by the top-bar pill and the Overview hero.

export interface Issue {
  tone: 'bad' | 'warn'
  text: string
  to?: string
}

export function useHealth() {
  const summary = useApi<any>('/api/summary', { interval: 15_000 })
  const host = useApi<any>('/api/host')
  const alerts = useApi<any>('/api/alerts')
  const now = useNow()

  const issues = computed<Issue[]>(() => {
    const out: Issue[] = []
    const s = summary.data.value
    if (!s) return out
    const a = s.apps
    if (a?.available) {
      if (a.degraded) out.push({ tone: 'bad', text: `${a.degraded} app${a.degraded > 1 ? 's' : ''} degraded`, to: '/apps?health=Degraded' })
      if (a.out_of_sync) out.push({ tone: 'warn', text: `${a.out_of_sync} app${a.out_of_sync > 1 ? 's' : ''} out of sync`, to: '/apps?sync=OutOfSync' })
      if (a.progressing) out.push({ tone: 'warn', text: `${a.progressing} app${a.progressing > 1 ? 's' : ''} progressing`, to: '/apps?health=Progressing' })
    } else out.push({ tone: 'warn', text: 'Argo CD status unavailable' })
    const p = s.pods
    if (p?.available) {
      if (p.restarting) out.push({ tone: 'bad', text: `${p.restarting} pod${p.restarting > 1 ? 's' : ''} restarting`, to: '/infrastructure' })
      if (p.not_ready) out.push({ tone: 'warn', text: `${p.not_ready} pod${p.not_ready > 1 ? 's' : ''} not ready`, to: '/infrastructure' })
    }
    const h = s.host
    if (h?.available) {
      if (h.disk_max_percent >= 90) out.push({ tone: 'bad', text: `${h.disk_max_mount} is ${pct(h.disk_max_percent)} full`, to: '/infrastructure' })
      else if (h.disk_max_percent >= 85) out.push({ tone: 'warn', text: `${h.disk_max_mount} is ${pct(h.disk_max_percent)} full`, to: '/infrastructure' })
      if (h.memory_percent >= 95) out.push({ tone: 'bad', text: `Memory at ${pct(h.memory_percent)}`, to: '/infrastructure' })
      if (h.cpu_percent >= 90) out.push({ tone: 'warn', text: `CPU at ${pct(h.cpu_percent)}`, to: '/infrastructure' })
    }
    const hd = host.data.value?.host
    if (hd?.ups && (!hd.ups.up || hd.ups.on_battery)) out.push({ tone: 'bad', text: hd.ups.up ? 'UPS on battery' : 'UPS not reporting', to: '/infrastructure' })
    for (const r of hd?.raid ?? []) if (r.disks_failed) out.push({ tone: 'bad', text: `RAID ${r.device}: ${r.disks_failed} disk failed`, to: '/infrastructure' })
    if (hd?.edac?.uncorrectable) out.push({ tone: 'bad', text: 'Uncorrectable ECC memory errors', to: '/infrastructure' })
    // Incidents (failure + later recovery grouped) still open whose last message is under an hour old.
    const recentHigh = groupAlerts(alerts.data.value?.alerts ?? []).filter(
      (g) => !g.resolved && g.maxPriority >= 4 && now.value / 1000 - g.latest.epoch < 3600,
    )
    if (recentHigh.length) out.push({ tone: 'warn', text: `${recentHigh.length} high-priority alert${recentHigh.length > 1 ? 's' : ''} in the last hour`, to: '/alerts' })
    return out.sort((x, y) => (x.tone === y.tone ? 0 : x.tone === 'bad' ? -1 : 1))
  })

  const level = computed<'ok' | 'warn' | 'bad' | 'muted'>(() => {
    if (!summary.data.value) return summary.status.value === 'error' ? 'bad' : 'muted'
    if (issues.value.some((i) => i.tone === 'bad')) return 'bad'
    if (issues.value.length) return 'warn'
    return 'ok'
  })
  const headline = computed(() => {
    if (!summary.data.value) return summary.status.value === 'error' ? 'Control API unreachable' : 'Checking…'
    if (level.value === 'ok') return 'All systems healthy'
    const first = issues.value[0]
    return issues.value.length > 1 ? `${upper(first.text)} · +${issues.value.length - 1} more` : upper(first.text)
  })
  return { summary, issues, level, headline }
}

const nowRef = ref(Date.now())
let nowTimer: ReturnType<typeof setInterval> | undefined
/** A clock that ticks every 5 s, for "x ago" labels. */
export function useNow() {
  if (!nowTimer && import.meta.client) nowTimer = setInterval(() => (nowRef.value = Date.now()), 5_000)
  return nowRef
}
