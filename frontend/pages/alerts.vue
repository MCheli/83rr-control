<script setup lang="ts">
import { BellRing, ChevronRight, Search } from '@lucide/vue'
import type { Alert } from '~/utils/alerts'

const route = useRoute()
const router = useRouter()
const now = useNow()
const days = ref(Number(route.query.days ?? 7))
const prio = ref<number>(Number(route.query.min ?? 0))
const src = ref(String(route.query.source ?? ''))
const showResolved = ref(route.query.resolved !== '0')
const q = ref('')
const open = ref<Set<string>>(new Set())

const live = useApi<any>('/api/alerts')
const hist = useApi<any>(() => `/api/history/alerts?days=${days.value}`, { interval: 120_000 })

watch([days, prio, src, showResolved], () => {
  const query: Record<string, string> = {}
  if (days.value !== 7) query.days = String(days.value)
  if (prio.value) query.min = String(prio.value)
  if (src.value) query.source = src.value
  if (!showResolved.value) query.resolved = '0'
  router.replace({ query })
})

const all = computed<Alert[]>(() => {
  const h = hist.data.value
  const list: Alert[] = [...(live.data.value?.alerts ?? []), ...(h?.alerts ?? (Array.isArray(h) ? h : []))]
  const seen = new Set<string>()
  const cutoff = Date.now() / 1000 - days.value * 86400
  return list
    .map((a) => ({ ...a, epoch: a.epoch ?? Date.parse(a.time) / 1000 }))
    .filter((a) => {
      if (seen.has(a.id) || a.epoch < cutoff) return false
      seen.add(a.id)
      return true
    })
})
const sources = computed(() => {
  const m: Record<string, number> = {}
  for (const a of all.value) m[alertSource(a)] = (m[alertSource(a)] ?? 0) + 1
  return Object.entries(m).sort((a, b) => b[1] - a[1])
})
const filtered = computed(() => {
  const n = q.value.toLowerCase()
  return all.value.filter(
    (a) => (!src.value || alertSource(a) === src.value) && (!n || `${a.title} ${a.message}`.toLowerCase().includes(n)),
  )
})
const groups = computed(() =>
  groupAlerts(filtered.value).filter((g) => (showResolved.value || !g.resolved) && (prio.value ? g.maxPriority >= prio.value : true)),
)
const openCount = computed(() => groups.value.filter((g) => groupState(g, now.value) === 'open').length)
const stateTone = { resolved: 'ok', open: 'warn', quiet: 'muted' } as const
const bars = computed(() =>
  dayBuckets(filtered.value.filter((a) => !isRecovery(a)), Math.min(days.value, 30), (a) => a.time, (a) => (a.priority >= 4 ? 'bad' : a.priority === 3 ? 'warn' : 'info'), ['bad', 'warn', 'info']),
)
const highCount = computed(() => filtered.value.filter((a) => a.priority >= 4 && !isRecovery(a)).length)

function toggle(k: string) {
  const s = new Set(open.value)
  s.has(k) ? s.delete(k) : s.add(k)
  open.value = s
}
</script>

<template>
  <div class="flex flex-col gap-4">
    <div class="flex flex-wrap items-end gap-3">
      <div>
        <h1 class="text-[22px] font-semibold tracking-tight">Alerts</h1>
        <p class="text-[13px] text-muted">
          Everything that reached Mark's phone through ntfy, grouped by incident.
          <span v-if="isDisconnected(hist.entry.value)">Showing ntfy's last 72 h; the stored history is not connected.</span>
        </p>
      </div>
      <div class="ml-auto flex flex-wrap items-center gap-2">
        <div class="relative">
          <Search class="pointer-events-none absolute top-1/2 left-2.5 h-3.5 w-3.5 -translate-y-1/2 text-muted" />
          <input v-model="q" class="input w-48 pl-8" placeholder="Search alerts…" />
        </div>
        <select v-model.number="days" class="input">
          <option :value="1">24 hours</option>
          <option :value="3">3 days</option>
          <option :value="7">7 days</option>
          <option :value="30">30 days</option>
          <option :value="90">90 days</option>
        </select>
      </div>
    </div>

    <section class="grid gap-3 md:grid-cols-4">
      <div class="card p-4"><div class="text-[12px] text-muted">Open incidents</div><div class="mt-1 text-[26px] font-semibold" :class="openCount ? 'text-warn' : 'text-ok'"><CountUp :value="openCount" /></div><div class="text-[12px] text-muted">no recovery yet, active in the last 24 h</div></div>
      <div class="card p-4"><div class="text-[12px] text-muted">Alerts</div><div class="mt-1 text-[26px] font-semibold"><CountUp :value="filtered.length" /></div><div class="text-[12px] text-muted">{{ groups.length }} groups</div></div>
      <div class="card p-4"><div class="text-[12px] text-muted">High priority</div><div class="mt-1 text-[26px] font-semibold" :class="highCount ? 'text-bad' : ''"><CountUp :value="highCount" /></div><div class="text-[12px] text-muted">ntfy priority 4–5</div></div>
      <div class="card p-4"><div class="text-[12px] text-muted">Noisiest source</div><div class="mt-1 truncate text-[17px] font-semibold">{{ sources[0]?.[0] ?? '—' }}</div><div class="text-[12px] text-muted">{{ sources[0]?.[1] ?? 0 }} messages</div></div>
    </section>

    <Panel title="Alerts per day" :icon="BellRing" pad :status="live.status.value === 'loading' ? 'loading' : 'ok'">
      <template #actions>
        <span class="flex items-center gap-3 text-[11.5px] font-normal text-muted">
          <span class="flex items-center gap-1"><span class="tone-bad h-2 w-2 rounded-sm" style="background: var(--tone)" />high</span>
          <span class="flex items-center gap-1"><span class="tone-warn h-2 w-2 rounded-sm" style="background: var(--tone)" />default</span>
          <span class="flex items-center gap-1"><span class="tone-info h-2 w-2 rounded-sm" style="background: var(--tone)" />low</span>
        </span>
      </template>
      <DayBars :days="bars" :height="100" />
    </Panel>

    <div class="flex flex-wrap items-center gap-1.5">
      <button v-for="p in [0, 3, 4, 5]" :key="p" class="chip" :class="prio === p ? 'chip-on' : ''" @click="prio = p">{{ p === 0 ? 'Any priority' : `≥ ${priorityLabel(p)}` }}</button>
      <span class="mx-1 h-4 w-px bg-line-2" />
      <button class="chip" :class="!src ? 'chip-on' : ''" @click="src = ''">All sources</button>
      <button v-for="[s, n] in sources" :key="s" class="chip" :class="src === s ? 'chip-on' : ''" @click="src = src === s ? '' : s">{{ s }} <span class="text-muted tnum">{{ n }}</span></button>
      <span class="mx-1 h-4 w-px bg-line-2" />
      <label class="chip cursor-pointer"><input v-model="showResolved" type="checkbox" class="accent-[var(--accent)]" /> show resolved</label>
    </div>

    <Panel :status="live.status.value" :src="live.data.value?.source" :error="live.entry.value.error" :rows="10">
      <div class="divide-y divide-line/60">
        <div v-for="g in groups" :key="g.key">
          <button class="flex w-full items-start gap-3 px-4 py-3 text-left transition hover:bg-surface-2" @click="toggle(g.key)">
            <ChevronRight class="mt-0.5 h-4 w-4 shrink-0 text-muted transition" :class="open.has(g.key) ? 'rotate-90' : ''" />
            <span class="mt-1.5 h-2 w-2 shrink-0 rounded-full" :class="`tone-${g.resolved ? 'ok' : priorityTone(g.maxPriority)}`" style="background: var(--tone)" />
            <div class="min-w-0 flex-1">
              <div class="flex flex-wrap items-center gap-2">
                <span class="text-[13.5px] font-medium">{{ g.title }}</span>
                <Badge :tone="stateTone[groupState(g, now)]" :label="groupState(g, now) === 'quiet' ? 'no recovery seen' : groupState(g, now)" />
                <Badge v-if="g.maxPriority >= 4" tone="bad" :label="priorityLabel(g.maxPriority)" />
                <Badge tone="muted" :label="g.source" />
              </div>
              <div class="mt-0.5 line-clamp-2 text-[12.5px] text-muted">{{ g.latest.message }}</div>
            </div>
            <div class="flex shrink-0 flex-col items-end gap-1 text-[12px] text-muted">
              <span :title="g.latest.time">{{ ago(g.latest.time, now) }}</span>
              <span v-if="g.count > 1" class="tnum">×{{ g.count }} since {{ when(g.first.time) }}</span>
            </div>
          </button>
          <div v-if="open.has(g.key)" class="border-t border-line/60 bg-bg-2 px-4 py-2 pl-14">
            <div v-for="a in g.items" :key="a.id" class="flex gap-3 border-b border-line/40 py-2 text-[12.5px] last:border-0">
              <span class="w-28 shrink-0 text-muted tnum">{{ when(a.time) }}</span>
              <span class="h-1.5 w-1.5 shrink-0 translate-y-1.5 rounded-full" :class="`tone-${isRecovery(a) ? 'ok' : priorityTone(a.priority)}`" style="background: var(--tone)" />
              <div class="min-w-0"><div class="font-medium">{{ a.title }}</div><div class="break-words whitespace-pre-line text-muted">{{ a.message }}</div></div>
            </div>
          </div>
        </div>
      </div>
      <EmptyState v-if="!groups.length" title="No alerts" detail="Nothing matches these filters in this window." />
    </Panel>
  </div>
</template>
