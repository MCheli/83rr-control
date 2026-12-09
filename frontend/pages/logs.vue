<script setup lang="ts">
import { ArrowUpRight, ScrollText, Search } from '@lucide/vue'

const logs = useApi<any>('/api/logs/summary', { interval: 60_000 })
const links = useApi<any>('/api/links', { interval: 300_000 })
const win = ref<'1h' | '24h'>('24h')
const q = ref('')

const rows = computed(() =>
  listOf(logs.data.value, 'apps', 'services', 'namespaces').map((r: any) => ({
    ...r,
    name: r.app ?? r.name ?? r.namespace ?? r.service,
    e1: r.errors_1h ?? r.error_1h ?? 0,
    e24: r.errors_24h ?? r.error_24h ?? 0,
    w1: r.warns_1h ?? r.warnings_1h ?? r.warn_1h ?? 0,
    w24: r.warns_24h ?? r.warnings_24h ?? r.warn_24h ?? 0,
  })),
)
const filtered = computed(() => {
  const n = q.value.toLowerCase()
  const key = win.value === '1h' ? 'e1' : 'e24'
  const wkey = win.value === '1h' ? 'w1' : 'w24'
  return rows.value.filter((r) => !n || String(r.name).toLowerCase().includes(n)).sort((a, b) => b[key] - a[key] || b[wkey] - a[wkey])
})
const totals = computed(() => rows.value.reduce((t, r) => ({ e1: t.e1 + r.e1, e24: t.e24 + r.e24, w1: t.w1 + r.w1, w24: t.w24 + r.w24 }), { e1: 0, e24: 0, w1: 0, w24: 0 }))
const max = computed(() => Math.max(1, ...filtered.value.map((r) => (win.value === '1h' ? r.e1 + r.w1 : r.e24 + r.w24))))

const tools = computed(() => {
  const ls: any[] = links.data.value?.links ?? []
  const extra = logs.data.value?.links
  const want = ['Grafana', 'OpenSearch Dashboards', 'Prometheus']
  const out = want.map((n) => ls.find((l) => l.name === n)).filter(Boolean)
  if (extra && typeof extra === 'object' && !Array.isArray(extra))
    for (const [k, v] of Object.entries(extra))
      if (typeof v === 'string' && !out.some((o: any) => o.url.replace(/\/$/, '') === v.replace(/\/$/, '')))
        out.push({ name: k === 'errors_24h' ? 'All errors, 24 h' : upper(k.replace(/_/g, ' ')), url: v, what: 'OpenSearch Discover' })
  return out as { name: string; url: string; what: string }[]
})
function appLink(r: any): string | null {
  return r.errors_link ?? r.links?.opensearch ?? r.links?.logs ?? r.link ?? r.url ?? null
}
</script>

<template>
  <div class="flex flex-col gap-4">
    <div class="flex flex-wrap items-end gap-3">
      <div>
        <h1 class="text-[22px] font-semibold tracking-tight">Logs &amp; metrics</h1>
        <p class="text-[13px] text-muted">Error and warning counts per app from the log store, and the tools to dig deeper.</p>
      </div>
      <div class="ml-auto flex items-center gap-2">
        <div class="relative">
          <Search class="pointer-events-none absolute top-1/2 left-2.5 h-3.5 w-3.5 -translate-y-1/2 text-muted" />
          <input v-model="q" class="input w-48 pl-8" placeholder="Filter apps…" />
        </div>
        <div class="inline-flex rounded-lg border border-line-2 bg-surface-2 p-0.5 text-[12px] font-medium">
          <button v-for="w in ['1h', '24h'] as const" :key="w" class="tap rounded-md px-2.5 py-1" :class="win === w ? 'bg-surface-3 text-fg' : 'text-muted'" @click="win = w">{{ w }}</button>
        </div>
      </div>
    </div>

    <section class="grid gap-3 md:grid-cols-3">
      <a v-for="t in tools" :key="t.name" :href="t.url" target="_blank" rel="noopener" class="card group flex items-center gap-3 p-4 transition hover:border-line-2">
        <span class="grid h-9 w-9 place-items-center rounded-lg bg-surface-3 text-accent"><ScrollText class="h-4 w-4" /></span>
        <div class="min-w-0 flex-1"><div class="font-medium">{{ t.name }}</div><div class="truncate text-[12px] text-muted">{{ t.what }}</div></div>
        <ArrowUpRight class="h-4 w-4 text-muted transition group-hover:-translate-y-0.5 group-hover:translate-x-0.5 group-hover:text-fg" />
      </a>
    </section>

    <section v-if="logs.status.value === 'ok'" class="grid grid-cols-2 gap-3 md:grid-cols-4">
      <div class="card p-4 tone-bad"><div class="text-[12px] text-muted">Errors 1 h</div><div class="mt-1 text-[26px] font-semibold" :style="totals.e1 ? 'color: var(--tone)' : ''"><CountUp :value="totals.e1" /></div></div>
      <div class="card p-4"><div class="text-[12px] text-muted">Errors 24 h</div><div class="mt-1 text-[26px] font-semibold"><CountUp :value="totals.e24" /></div></div>
      <div class="card p-4 tone-warn"><div class="text-[12px] text-muted">Warnings 1 h</div><div class="mt-1 text-[26px] font-semibold" :style="totals.w1 ? 'color: var(--tone)' : ''"><CountUp :value="totals.w1" /></div></div>
      <div class="card p-4"><div class="text-[12px] text-muted">Warnings 24 h</div><div class="mt-1 text-[26px] font-semibold"><CountUp :value="totals.w24" /></div></div>
    </section>

    <Panel title="Per app" :icon="ScrollText" :sub="`last ${win}`" :status="logs.status.value" :src="logs.data.value?.source" :error="logs.entry.value.error" :rows="8" not-connected-detail="Per-app error and warning counts appear once the /api/logs/summary endpoint ships. The tools above work now.">
      <div class="overflow-x-auto">
        <table class="tbl">
          <thead><tr><th>App</th><th class="text-right">Errors</th><th class="text-right">Warnings</th><th class="w-[40%]"></th><th></th></tr></thead>
          <tbody>
            <tr v-for="r in filtered" :key="r.name">
              <td><NuxtLink :to="`/apps/${r.name}`" class="font-medium hover:text-accent">{{ r.name }}</NuxtLink></td>
              <td class="text-right font-semibold tnum" :class="(win === '1h' ? r.e1 : r.e24) ? 'text-bad' : 'text-muted'">{{ num(win === '1h' ? r.e1 : r.e24) }}</td>
              <td class="text-right tnum" :class="(win === '1h' ? r.w1 : r.w24) ? 'text-warn' : 'text-muted'">{{ num(win === '1h' ? r.w1 : r.w24) }}</td>
              <td>
                <div class="flex h-2 overflow-hidden rounded-full bg-surface-3" :style="{ width: `${Math.max(2, (((win === '1h' ? r.e1 + r.w1 : r.e24 + r.w24) / max) * 100))}%` }">
                  <span class="tone-bad" :style="{ flex: win === '1h' ? r.e1 : r.e24, background: 'var(--tone)' }" />
                  <span class="tone-warn" :style="{ flex: win === '1h' ? r.w1 : r.w24, background: 'var(--tone)' }" />
                </div>
              </td>
              <td class="text-right"><a v-if="appLink(r)" :href="appLink(r)!" target="_blank" rel="noopener" class="inline-flex items-center gap-1 text-[12px] text-muted hover:text-fg">logs <ArrowUpRight class="h-3 w-3" /></a></td>
            </tr>
          </tbody>
        </table>
        <EmptyState v-if="!filtered.length" compact detail="No log counts." />
      </div>
    </Panel>
  </div>
</template>
