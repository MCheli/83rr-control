<script setup lang="ts">
import { BellRing, ChevronRight, ClipboardCheck, Search } from '@lucide/vue'
import type { Incident } from '~/utils/incidents'

const route = useRoute()
const router = useRouter()
const now = useNow()
const { signedIn } = useAuth()
const days = ref(Number(route.query.days ?? 7))
const prio = ref<number>(Number(route.query.min ?? 0))
const src = ref(String(route.query.source ?? ''))
const q = ref('')
const open = ref<Set<string>>(new Set(route.query.incident ? [String(route.query.incident)] : []))
const showReviewed = ref(route.query.reviewed === '1')

const inc = useIncidents(days, { interval: 60_000 })

watch([days, prio, src, showReviewed], () => {
  const query: Record<string, string> = {}
  if (days.value !== 7) query.days = String(days.value)
  if (prio.value) query.min = String(prio.value)
  if (src.value) query.source = src.value
  if (showReviewed.value) query.reviewed = '1'
  router.replace({ query })
})

const all = computed<Incident[]>(() => inc.list.value)
const sources = computed(() => {
  const m: Record<string, number> = {}
  for (const i of all.value) m[i.source] = (m[i.source] ?? 0) + i.count
  return Object.entries(m).sort((a, b) => b[1] - a[1])
})
const filtered = computed(() => {
  const n = q.value.toLowerCase()
  return all.value.filter(
    (i) =>
      (!src.value || i.source === src.value) &&
      (!prio.value || i.max_priority >= prio.value) &&
      (!n || `${i.title} ${i.triage?.note ?? ''} ${i.alerts.map((a) => a.message).join(' ')}`.toLowerCase().includes(n)),
  )
})
const split = computed(() => splitIncidents(filtered.value))
const alertsIn = computed(() => filtered.value.flatMap((i) => i.alerts))
const firing = computed(() => split.value.attention.filter((i) => i.state === 'firing').length)
const needsReview = computed(() => split.value.attention.filter((i) => i.needs_review).length)
const highCount = computed(() => alertsIn.value.filter((a) => a.priority >= 4 && !a.recovery).length)
const bars = computed(() =>
  dayBuckets(alertsIn.value.filter((a) => !a.recovery), Math.min(days.value, 30), (a) => a.time, (a) => (a.priority >= 4 ? 'bad' : a.priority === 3 ? 'warn' : 'info'), ['bad', 'warn', 'info']),
)
const triageDown = computed(() => inc.data.value?.triage_source && !inc.data.value.triage_source.available)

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
          Everything that reached Mark's phone through ntfy, grouped by incident (a failure and its recovery are one row), with what was found out about each.
        </p>
      </div>
      <div class="ml-auto flex flex-wrap items-center gap-2">
        <div class="relative">
          <Search class="pointer-events-none absolute top-1/2 left-2.5 h-3.5 w-3.5 -translate-y-1/2 text-muted" />
          <input v-model="q" class="input w-48 pl-8" placeholder="Search alerts and notes…" />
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
      <div class="card p-4"><div class="text-[12px] text-muted">Needs attention</div><div class="mt-1 text-[26px] font-semibold" :class="split.attention.length ? 'text-warn' : 'text-ok'"><CountUp :value="split.attention.length" /></div><div class="text-[12px] text-muted">open or investigating · {{ firing }} still firing</div></div>
      <div class="card p-4"><div class="text-[12px] text-muted">Recovered, not reviewed</div><div class="mt-1 text-[26px] font-semibold" :class="needsReview ? 'text-warn' : ''"><CountUp :value="needsReview" /></div><div class="text-[12px] text-muted">fixed itself; nobody said why yet</div></div>
      <div class="card p-4"><div class="text-[12px] text-muted">Reviewed</div><div class="mt-1 text-[26px] font-semibold text-ok"><CountUp :value="split.reviewed.length" /></div><div class="text-[12px] text-muted">resolved or ignored, with a note</div></div>
      <div class="card p-4"><div class="text-[12px] text-muted">High-priority alerts</div><div class="mt-1 text-[26px] font-semibold" :class="highCount ? 'text-bad' : ''"><CountUp :value="highCount" /></div><div class="text-[12px] text-muted">{{ alertsIn.length }} alerts · noisiest: {{ sources[0]?.[0] ?? '—' }}</div></div>
    </section>

    <Panel title="Alerts per day" :icon="BellRing" pad :status="inc.status.value === 'loading' ? 'loading' : 'ok'">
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
    </div>

    <div v-if="triageDown" class="tone-warn rounded-lg border px-3 py-2 text-[12.5px]" style="border-color: color-mix(in srgb, var(--tone) 35%, transparent); background: color-mix(in srgb, var(--tone) 8%, transparent); color: var(--tone)">
      Review notes are unavailable right now ({{ inc.data.value?.triage_source?.error }}); every incident shows as open until they are back.
    </div>

    <Panel title="Needs attention" :icon="BellRing" :sub="`${split.attention.length} open or investigating`" :status="inc.status.value" :src="inc.data.value?.source" :error="inc.entry.value.error" :rows="10">
      <div class="divide-y divide-line/60">
        <div v-for="i in split.attention" :key="i.id">
          <button class="flex w-full items-start gap-3 px-4 py-3 text-left transition hover:bg-surface-2" :aria-expanded="open.has(i.id)" @click="toggle(i.id)">
            <ChevronRight class="mt-0.5 h-4 w-4 shrink-0 text-muted transition" :class="open.has(i.id) ? 'rotate-90' : ''" />
            <span class="mt-1.5 h-2 w-2 shrink-0 rounded-full" :class="`tone-${i.recovered ? 'ok' : priorityTone(i.max_priority)}`" style="background: var(--tone)" />
            <div class="min-w-0 flex-1">
              <div class="flex flex-wrap items-center gap-2">
                <span class="text-[13.5px] font-medium break-words">{{ i.title }}</span>
                <Badge :tone="stateTone(i)" :label="stateLabel(i)" />
                <Badge v-if="i.needs_review" tone="warn" label="recovered, not reviewed" dot />
                <Badge v-else-if="i.refired_after_review" tone="bad" label="fired again after review" dot />
                <Badge v-else :tone="statusTone(i.status)" :label="i.status === 'open' ? 'not reviewed' : STATUS_LABEL[i.status]" />
                <Badge v-if="i.max_priority >= 4" tone="bad" :label="priorityLabel(i.max_priority)" />
                <Badge tone="muted" :label="i.source" />
                <Badge v-if="dispatchMark(i)" :tone="dispatchMark(i)!.tone" :label="dispatchMark(i)!.label" :title="dispatchMark(i)!.title" data-test="dispatch-mark" dot />
              </div>
              <div v-if="i.triage?.note" class="mt-0.5 line-clamp-2 text-[12.5px] text-fg-2">“{{ i.triage.note }}” — {{ i.triage.set_by }}</div>
              <div v-else class="mt-0.5 line-clamp-2 text-[12.5px] text-muted">{{ failureMessage(i) }}</div>
            </div>
            <div class="flex shrink-0 flex-col items-end gap-1 text-[12px] text-muted">
              <span :title="i.last_at">{{ ago(i.last_at, now) }}</span>
              <span v-if="i.count > 1" class="tnum">×{{ i.count }} since {{ when(i.first_at) }}</span>
            </div>
          </button>
          <div v-if="open.has(i.id)" class="grid gap-4 border-t border-line/60 bg-bg-2 px-4 py-3 pl-14 lg:grid-cols-[minmax(0,1fr)_minmax(0,420px)]">
            <div>
              <div class="mb-1 text-[12px] font-medium text-muted">Alerts in this incident</div>
              <div v-for="a in i.alerts" :key="a.id" class="flex gap-3 border-b border-line/40 py-2 text-[12.5px] last:border-0">
                <span class="w-28 shrink-0 text-muted tnum">{{ when(a.time) }}</span>
                <span class="h-1.5 w-1.5 shrink-0 translate-y-1.5 rounded-full" :class="`tone-${a.recovery ? 'ok' : priorityTone(a.priority)}`" style="background: var(--tone)" />
                <div class="min-w-0"><div class="font-medium">{{ a.title }}<span v-if="a.recovery" class="ml-1.5 text-ok">recovery</span></div><div class="break-words whitespace-pre-line text-muted">{{ a.message }}</div><a v-if="a.click" :href="a.click" target="_blank" rel="noopener" class="text-accent hover:underline">Open link</a></div>
              </div>
            </div>
            <div>
              <div class="mb-1 flex items-center gap-1.5 text-[12px] font-medium text-muted"><ClipboardCheck class="h-3.5 w-3.5" /> Review <span class="font-mono font-normal opacity-70">{{ i.id }}</span></div>
              <TriageEditor :incident="i" />
            </div>
          </div>
        </div>
      </div>
      <EmptyState v-if="!split.attention.length" title="Nothing needs attention" :detail="split.reviewed.length ? 'Every incident in this window has been reviewed.' : 'No alerts match these filters in this window.'" />
    </Panel>

    <Panel title="Reviewed" :icon="ClipboardCheck" :sub="`${split.reviewed.length} resolved or ignored`" :status="inc.status.value === 'loading' ? 'loading' : 'ok'" :rows="3">
      <template #actions>
        <button class="chip font-normal" :aria-expanded="showReviewed" @click="showReviewed = !showReviewed">{{ showReviewed ? 'Hide' : 'Show' }}</button>
      </template>
      <div v-if="showReviewed" class="divide-y divide-line/60">
        <div v-for="i in split.reviewed" :key="i.id">
          <button class="flex w-full items-start gap-3 px-4 py-3 text-left transition hover:bg-surface-2" :aria-expanded="open.has(i.id)" @click="toggle(i.id)">
            <ChevronRight class="mt-0.5 h-4 w-4 shrink-0 text-muted transition" :class="open.has(i.id) ? 'rotate-90' : ''" />
            <span class="mt-1.5 h-2 w-2 shrink-0 rounded-full" :class="`tone-${statusTone(i.status)}`" style="background: var(--tone)" />
            <div class="min-w-0 flex-1">
              <div class="flex flex-wrap items-center gap-2">
                <span class="text-[13.5px] font-medium break-words text-fg-2">{{ i.title }}</span>
                <Badge :tone="statusTone(i.status)" :label="STATUS_LABEL[i.status]" dot />
                <Badge :tone="stateTone(i)" :label="stateLabel(i)" />
                <Badge tone="muted" :label="i.source" />
                <Badge v-if="dispatchMark(i)" :tone="dispatchMark(i)!.tone" :label="dispatchMark(i)!.label" :title="dispatchMark(i)!.title" data-test="dispatch-mark" dot />
              </div>
              <div class="mt-0.5 text-[12.5px] break-words text-fg-2">“{{ i.triage?.note }}”</div>
              <div class="text-[11.5px] text-muted">{{ i.triage?.set_by }}<template v-if="i.triage?.via && i.triage.via !== 'web'"> · {{ i.triage.via }}</template> · {{ ago(i.triage?.set_at, now) }}</div>
            </div>
            <div class="flex shrink-0 flex-col items-end gap-1 text-[12px] text-muted">
              <span :title="i.last_at">{{ ago(i.last_at, now) }}</span>
              <span v-if="i.count > 1" class="tnum">×{{ i.count }}</span>
            </div>
          </button>
          <div v-if="open.has(i.id)" class="grid gap-4 border-t border-line/60 bg-bg-2 px-4 py-3 pl-14 lg:grid-cols-[minmax(0,1fr)_minmax(0,420px)]">
            <div>
              <div v-for="a in i.alerts" :key="a.id" class="flex gap-3 border-b border-line/40 py-2 text-[12.5px] last:border-0">
                <span class="w-28 shrink-0 text-muted tnum">{{ when(a.time) }}</span>
                <div class="min-w-0"><div class="font-medium">{{ a.title }}</div><div class="break-words whitespace-pre-line text-muted">{{ a.message }}</div></div>
              </div>
            </div>
            <TriageEditor :incident="i" />
          </div>
        </div>
      </div>
      <div v-else class="px-4 py-3 text-[12.5px] text-muted">
        {{ split.reviewed.length ? `${split.reviewed.length} incident${split.reviewed.length > 1 ? 's' : ''} marked resolved or ignored, each with a note on what happened.` : 'Nothing reviewed in this window yet.' }}
        <template v-if="!signedIn"> Sign in to review incidents.</template>
      </div>
    </Panel>
  </div>
</template>
