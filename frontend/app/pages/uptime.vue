<script setup lang="ts">
import { Activity, ArrowUpRight, Search } from '@lucide/vue'

const uptime = useApi<any>('/api/uptime', { interval: 60_000 })
const links = useApi<any>('/api/links', { interval: 300_000 })
const q = ref('')
const only = ref<'all' | 'down'>('all')

const monitors = computed(() =>
  listOf(uptime.data.value, 'monitors').map((m: any) => ({
    ...m,
    u24: asPct(m.uptime_24h),
    u30: asPct(m.uptime_30d),
    spark: asPoints(m.latency_series ?? m.latency_history ?? m.latency ?? m.series ?? m.heartbeats),
    beats: Array.isArray(m.heartbeats) ? m.heartbeats.slice(-48) : null,
  })),
)
const rows = computed(() => {
  const n = q.value.toLowerCase()
  return monitors.value
    .filter((m) => (only.value === 'all' || m.status !== 'up') && (!n || `${m.name} ${m.url ?? ''}`.toLowerCase().includes(n)))
    .sort((a, b) => (a.status === b.status ? a.name.localeCompare(b.name) : a.status === 'down' ? -1 : b.status === 'down' ? 1 : 0))
})
const counts = computed(() => {
  const c: Record<string, number> = { up: 0, down: 0, pending: 0, paused: 0 }
  for (const m of monitors.value) c[m.status] = (c[m.status] ?? 0) + 1
  return c
})
const avg24 = computed(() => {
  const v = monitors.value.map((m) => m.u24).filter((x): x is number => x != null)
  return v.length ? v.reduce((a, b) => a + b, 0) / v.length : null
})
const avgLatency = computed(() => {
  const v = monitors.value.map((m) => m.latency_ms).filter((x) => x != null)
  return v.length ? v.reduce((a: number, b: number) => a + b, 0) / v.length : null
})
// status_page is Kuma's in-cluster address; prefer the public link from /api/links.
const kuma = computed(() => (links.data.value?.links ?? []).find((l: any) => /kuma/i.test(l.name))?.url)
const kumaSrc = computed(() => uptime.data.value?.sources?.kuma ?? uptime.data.value?.source ?? null)

function uptimeTone(v: number | null) {
  return v == null ? 'muted' : v >= 99.9 ? 'ok' : v >= 99 ? 'warn' : 'bad'
}
function beatTone(b: any) {
  const s = typeof b === 'object' ? (b.status ?? b.up) : b
  return s === 1 || s === true || s === 'up' ? 'ok' : s === 2 || s === 'pending' ? 'warn' : s === 3 || s === 'maintenance' ? 'info' : 'bad'
}
</script>

<template>
  <div class="flex flex-col gap-4">
    <div class="flex flex-wrap items-end gap-3">
      <div>
        <h1 class="text-[22px] font-semibold tracking-tight">Uptime</h1>
        <p class="text-[13px] text-muted">Uptime Kuma probes of the public, LAN and game endpoints.</p>
      </div>
      <div class="ml-auto flex items-center gap-2">
        <div class="relative">
          <Search class="pointer-events-none absolute top-1/2 left-2.5 h-3.5 w-3.5 -translate-y-1/2 text-muted" />
          <input v-model="q" class="input w-48 pl-8" placeholder="Filter monitors…" />
        </div>
        <button class="chip" :class="only === 'all' ? 'chip-on' : ''" @click="only = 'all'">All</button>
        <button class="chip" :class="only === 'down' ? 'chip-on' : ''" @click="only = 'down'">Not up</button>
        <a v-if="kuma" :href="kuma" target="_blank" rel="noopener" class="btn">Status page <ArrowUpRight class="h-3.5 w-3.5" /></a>
      </div>
    </div>

    <template v-if="uptime.status.value === 'ok'">
      <section class="grid grid-cols-2 gap-3 md:grid-cols-4">
        <div class="card p-4 tone-ok"><div class="text-[12px] text-muted">Up</div><div class="mt-1 text-[26px] font-semibold" style="color: var(--tone)"><CountUp :value="counts.up" /></div><div class="text-[12px] text-muted">of {{ monitors.length }} monitors</div></div>
        <div class="card p-4" :class="counts.down ? 'tone-bad' : 'tone-muted'"><div class="text-[12px] text-muted">Down</div><div class="mt-1 text-[26px] font-semibold" :style="counts.down ? 'color: var(--tone)' : ''"><CountUp :value="counts.down" /></div><div class="text-[12px] text-muted">{{ counts.pending }} pending · {{ counts.paused }} paused</div></div>
        <div class="card p-4"><div class="text-[12px] text-muted">Average uptime 24 h</div><div class="mt-1 text-[26px] font-semibold"><CountUp :value="avg24" :digits="2" suffix="%" /></div></div>
        <div class="card p-4"><div class="text-[12px] text-muted">Average latency</div><div class="mt-1 text-[26px] font-semibold"><CountUp :value="avgLatency" suffix=" ms" /></div></div>
      </section>
    </template>

    <Panel title="Monitors" :icon="Activity" :status="uptime.status.value" :src="kumaSrc" :error="uptime.entry.value.error" :rows="8" not-connected-detail="Uptime Kuma monitor states, latency and uptime bars appear here once the /api/uptime endpoint ships.">
      <div class="overflow-x-auto">
        <table class="tbl">
          <thead><tr><th>Monitor</th><th>Status</th><th class="w-40">Latency</th><th class="w-44">24 h</th><th class="w-44">30 d</th></tr></thead>
          <tbody>
            <tr v-for="m in rows" :key="m.id ?? m.name">
              <td class="max-w-[280px]">
                <div class="flex items-center gap-2"><span class="h-2 w-2 shrink-0 rounded-full" :class="[`tone-${tone(m.status)}`, m.status === 'down' ? 'live-dot' : '']" style="background: var(--tone)" /><span class="truncate font-medium">{{ m.name }}</span></div>
                <div v-if="m.url" class="truncate pl-4 font-mono text-[11px] text-muted">{{ m.url }}</div>
              </td>
              <td><Badge :status="m.status" /></td>
              <td>
                <div class="flex items-center gap-2">
                  <div class="w-20"><Sparkline :points="m.spark" tone="info" :height="22" :min="0" /></div>
                  <span class="text-[12px] tnum text-fg-2">{{ m.latency_ms != null ? `${Math.round(m.latency_ms)} ms` : '—' }}</span>
                </div>
              </td>
              <td>
                <div v-if="m.beats" class="flex h-5 items-stretch gap-[2px]">
                  <span v-for="(b, i) in m.beats" :key="i" class="w-[3px] rounded-sm" :class="`tone-${beatTone(b)}`" style="background: var(--tone)" />
                </div>
                <div class="flex items-center gap-2"><FillBar :value="m.u24" :tone="uptimeTone(m.u24)" :height="5" /><span class="w-14 shrink-0 text-right text-[12px] tnum">{{ m.u24 != null ? `${m.u24.toFixed(2)}%` : '—' }}</span></div>
              </td>
              <td><div class="flex items-center gap-2"><FillBar :value="m.u30" :tone="uptimeTone(m.u30)" :height="5" /><span class="w-14 shrink-0 text-right text-[12px] tnum">{{ m.u30 != null ? `${m.u30.toFixed(2)}%` : '—' }}</span></div></td>
            </tr>
          </tbody>
        </table>
        <EmptyState v-if="!rows.length" compact title="No monitors" :detail="only === 'down' ? 'Every monitor is up.' : 'No monitors match.'" />
      </div>
    </Panel>
  </div>
</template>
