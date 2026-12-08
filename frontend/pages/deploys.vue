<script setup lang="ts">
import { GitBranch, Rocket, Search } from '@lucide/vue'

const route = useRoute()
const router = useRouter()
const now = useNow()
const days = ref(Number(route.query.days ?? 14))
const appFilter = ref(String(route.query.app ?? ''))
const q = ref('')

const live = useApi<any>('/api/deploys')
const stored = useApi<any>(() => `/api/history/deploys?days=${days.value}`, { interval: 120_000 })

watch([days, appFilter], () => {
  const query: Record<string, string> = {}
  if (days.value !== 14) query.days = String(days.value)
  if (appFilter.value) query.app = appFilter.value
  router.replace({ query })
})

function result(d: any): string {
  const r = (d.result ?? d.phase ?? d.status ?? 'Succeeded').toString()
  return /fail|error/i.test(r) ? 'bad' : /run|progress|pending/i.test(r) ? 'warn' : 'ok'
}
function resultLabel(d: any): string {
  return d.result ?? d.phase ?? d.status ?? 'Succeeded'
}

const all = computed<any[]>(() => {
  const s = stored.data.value
  const list = [...(live.data.value?.deploys ?? []), ...(s?.deploys ?? (Array.isArray(s) ? s : []))]
  const seen = new Set<string>()
  const out: any[] = []
  for (const d of list) {
    const k = `${d.app}-${d.revision}-${d.deployed_at}`
    if (seen.has(k)) continue
    seen.add(k)
    out.push(d)
  }
  const cutoff = Date.now() - days.value * 86400_000
  return out.filter((d) => Date.parse(d.deployed_at) >= cutoff).sort((a, b) => Date.parse(b.deployed_at) - Date.parse(a.deployed_at))
})
const appNames = computed(() => [...new Set(all.value.map((d) => d.app))].sort())
const rows = computed(() => {
  const n = q.value.toLowerCase()
  return all.value.filter(
    (d) => (!appFilter.value || d.app === appFilter.value) && (!n || `${d.app} ${d.revision} ${(d.images ?? []).join(' ')} ${d.initiated_by ?? ''}`.toLowerCase().includes(n)),
  )
})
const grouped = computed(() => {
  const g: { key: string; items: any[] }[] = []
  for (const d of rows.value) {
    const k = dayKey(d.deployed_at)
    let grp = g[g.length - 1]
    if (!grp || grp.key !== k) g.push((grp = { key: k, items: [] }))
    grp.items.push(d)
  }
  return g
})
const bars = computed(() => dayBuckets(rows.value, Math.min(days.value, 30), (d) => d.deployed_at, result, ['ok', 'warn', 'bad']))
const failures = computed(() => rows.value.filter((d) => result(d) === 'bad').length)
const status = computed(() => (live.status.value === 'loading' ? 'loading' : live.status.value === 'error' && stored.status.value !== 'ok' ? 'error' : 'ok'))
</script>

<template>
  <div class="flex flex-col gap-4">
    <div class="flex flex-wrap items-end gap-3">
      <div>
        <h1 class="text-[22px] font-semibold tracking-tight">Deploys</h1>
        <p class="text-[13px] text-muted">
          Every sync Argo CD recorded across apps
          <span v-if="isDisconnected(stored.entry.value)">(last 10 per app from Argo CD; the stored history is not connected)</span>.
        </p>
      </div>
      <div class="ml-auto flex flex-wrap items-center gap-2">
        <div class="relative">
          <Search class="pointer-events-none absolute top-1/2 left-2.5 h-3.5 w-3.5 -translate-y-1/2 text-muted" />
          <input v-model="q" class="input w-48 pl-8" placeholder="Revision, image…" />
        </div>
        <select v-model="appFilter" class="input">
          <option value="">All apps</option>
          <option v-for="a in appNames" :key="a" :value="a">{{ a }}</option>
        </select>
        <select v-model.number="days" class="input">
          <option :value="1">24 hours</option>
          <option :value="7">7 days</option>
          <option :value="14">14 days</option>
          <option :value="30">30 days</option>
          <option :value="90">90 days</option>
        </select>
      </div>
    </div>

    <section class="grid gap-3 md:grid-cols-4">
      <div class="card p-4"><div class="text-[12px] text-muted">Deploys</div><div class="mt-1 text-[26px] font-semibold"><CountUp :value="rows.length" /></div><div class="text-[12px] text-muted">in {{ days === 1 ? '24 h' : `${days} days` }}</div></div>
      <div class="card p-4"><div class="text-[12px] text-muted">Apps touched</div><div class="mt-1 text-[26px] font-semibold"><CountUp :value="new Set(rows.map((d) => d.app)).size" /></div><div class="text-[12px] text-muted">of {{ appNames.length }} with history</div></div>
      <div class="card p-4"><div class="text-[12px] text-muted">Failed</div><div class="mt-1 text-[26px] font-semibold" :class="failures ? 'text-bad' : ''"><CountUp :value="failures" /></div><div class="text-[12px] text-muted">sync operations</div></div>
      <div class="card p-4"><div class="text-[12px] text-muted">Latest</div><div class="mt-1 truncate text-[17px] font-semibold">{{ rows[0]?.app ?? '—' }}</div><div class="text-[12px] text-muted">{{ ago(rows[0]?.deployed_at, now) }}</div></div>
    </section>

    <Panel title="Deploys per day" :icon="Rocket" pad :status="status">
      <DayBars :days="bars" :height="90" />
    </Panel>

    <Panel :status="status" :src="live.data.value?.source" :error="live.entry.value.error" :rows="10">
      <div v-for="g in grouped" :key="g.key">
        <div class="sticky top-14 z-10 border-b border-line bg-surface/95 px-4 py-2 text-[12px] font-semibold text-fg-2 backdrop-blur">
          {{ dayLabel(g.key) }} <span class="font-normal text-muted">· {{ g.items.length }} deploy{{ g.items.length > 1 ? 's' : '' }}</span>
        </div>
        <ol class="relative ml-[5.5rem] border-l border-line">
          <li v-for="d in g.items" :key="`${d.app}-${d.id}-${d.deployed_at}`" class="relative py-2.5 pr-4 pl-5">
            <span class="absolute top-[14px] -left-[5.5rem] w-[4.5rem] text-right text-[11.5px] whitespace-nowrap text-muted tnum">{{ clock(d.deployed_at) }}</span>
            <span class="absolute top-[18px] -left-[5px] h-2.5 w-2.5 rounded-full ring-4 ring-surface" :class="`tone-${result(d)}`" style="background: var(--tone)" />
            <div class="flex flex-wrap items-center gap-2 text-[13px]">
              <NuxtLink :to="`/apps/${d.app}`" class="font-medium hover:text-accent">{{ d.app }}</NuxtLink>
              <span class="inline-flex items-center gap-1 font-mono text-[12px] text-muted"><GitBranch class="h-3 w-3" />{{ d.revision_short ?? d.revision?.slice(0, 7) }}</span>
              <Badge v-if="result(d) !== 'ok'" :tone="result(d)" :label="resultLabel(d)" />
              <span class="text-[12px] text-muted">{{ d.initiated_by ?? '' }}</span>
            </div>
            <div v-if="d.images?.length" class="mt-0.5 font-mono text-[11.5px] break-all text-muted">{{ d.images.map(shortImage).join(' · ') }}</div>
          </li>
        </ol>
      </div>
      <EmptyState v-if="!rows.length" title="No deploys" detail="Nothing deployed in this window." />
    </Panel>
  </div>
</template>
