<script setup lang="ts">
// One session: what it was asked (prompt), what it did (activity, with refused and failed steps marked),
// its report, the files and git state it left, cleaned logs, and the facts (mode, model, timings, tokens).
import { ArrowLeft } from '@lucide/vue'

const props = defineProps<{ name: string }>()
const { state } = useSessions()
const now = useSecondClock()

const listRow = computed<SessionRow>(() => sessionRows(state.value).find((r) => r.name === props.name) ?? { name: props.name })
const live = computed(() => isLive({ ...listRow.value, ...(detail.data.value?.status ?? {}) }))
const detail = useSessionDetail(() => props.name, live)
const d = computed(() => detail.data.value ?? {})
const info = computed(() => sessionFacts(listRow.value, detail.data.value, { stamp: (iso) => stamp(iso, now.value), ago: (iso) => ago(iso, now.value) }))
const tr = computed(() => info.value.transcript)
const events = computed<any[]>(() => tr.value?.events ?? [])
const files = computed<any[]>(() => tr.value?.files ?? [])
const det = computed(() => d.value.detail ?? {})
const report = computed(() => det.value.result || (d.value.status?.report?.text ? { text: d.value.status.report.text } : null))
const logs = computed(() => d.value.logs)

const tab = ref<'activity' | 'prompt' | 'report' | 'files' | 'logs'>('activity')
const evFilter = ref('all')
const shownEvents = computed(() => filterEvents(events.value, evFilter.value))
const toolCounts = computed(() => Object.entries<number>(tr.value?.tool_counts ?? {}).sort((a, b) => b[1] - a[1]).slice(0, 6))
const tabs = computed(() => [
  { key: 'activity', label: 'Activity', n: events.value.length, bad: tr.value?.denied ?? 0 },
  { key: 'prompt', label: 'Prompt' },
  { key: 'report', label: 'Report' },
  { key: 'files', label: 'Files', n: files.value.length + info.value.git.reduce((a: number, g: any) => a + (g.changes ?? []).length, 0) },
  { key: 'logs', label: 'Logs', n: logs.value?.lines?.length ?? 0 },
] as const)
const logLabel: Record<string, string> = { user: 'asked', assistant: 'said', tool: 'tool', result: 'result', text: '' }
</script>

<template>
  <div class="flex flex-col gap-4">
    <NuxtLink to="/sessions" class="flex w-fit items-center gap-1.5 text-[12.5px] text-muted hover:text-fg"><ArrowLeft class="h-3.5 w-3.5" /> All sessions</NuxtLink>

    <section class="card">
      <div class="flex flex-wrap items-center gap-3 border-b border-line px-4 py-3">
        <SessionBadge :row="info.row" />
        <div class="min-w-0 flex-1">
          <div class="truncate font-mono text-[14px] font-semibold">{{ info.row.name }}</div>
          <div class="truncate text-[12px] text-muted">{{ [basename(info.row.workdir), info.row.workdir].filter(Boolean).join(' · ') }}</div>
        </div>
        <div class="text-right">
          <div class="text-[11px] text-muted">{{ live ? 'Running for' : info.took !== null ? 'Active for' : 'Started' }}</div>
          <div class="tnum text-[18px] font-semibold">{{ live ? since(info.started, now) : info.took !== null ? longDur(info.took) : stamp(info.started, now) }}</div>
        </div>
      </div>
      <div class="flex flex-col gap-2 px-4 pt-3 empty:hidden">
        <div v-if="detail.error.value" class="rounded-lg border border-line bg-surface-2 px-3 py-2 text-[12.5px] text-warn">Couldn't load this session: {{ detail.error.value }}</div>
        <div v-if="d.detail_error" class="rounded-lg border border-line bg-surface-2 px-3 py-2 text-[12.5px] text-warn">{{ d.detail_error }} Until then this page shows only the report and logs.</div>
        <div v-if="d.status_error" class="rounded-lg border border-line bg-surface-2 px-3 py-2 text-[12.5px] text-warn">Status: {{ d.status_error }}</div>
        <div v-if="info.row.stale_state" class="rounded-lg border border-line bg-surface-2 px-3 py-2 text-[12.5px] text-fg-2">Claude Code's own tracker still says "{{ info.row.stale_state }}", but the session has reported and its job is idle, so it counts as ended.</div>
        <div
          v-if="['blocked', 'resolved'].includes(sessionPhase(info.row))"
          class="rounded-lg border border-line bg-surface-2 px-3 py-2 text-[12.5px] break-words text-fg-2"
          :class="sessionPhase(info.row) === 'blocked' ? 'tone-bad' : ''"
        >
          {{ sessionPhase(info.row) === 'blocked' ? 'This session stopped and needs someone to act.' : 'This session reported blocked; its follow-up is done.' }} {{ followupText(info.row) }}.
        </div>
        <div v-if="!detail.data.value && !detail.error.value" class="rounded-lg border border-line bg-surface-2 px-3 py-2 text-[12.5px] text-muted">Loading this session from the Mac mini…</div>
      </div>
      <dl class="grid grid-cols-2 gap-x-4 gap-y-3 p-4 sm:grid-cols-3 lg:grid-cols-5">
        <div v-for="[k, v] in info.facts" :key="k" class="min-w-0">
          <dt class="text-[11px] tracking-wide text-muted uppercase">{{ k }}</dt>
          <dd class="truncate text-[13px]" :title="v">{{ v }}</dd>
        </div>
      </dl>
    </section>

    <section class="card min-w-0">
      <div class="flex gap-1 overflow-x-auto border-b border-line px-3 pt-2" role="tablist">
        <button
          v-for="t in tabs"
          :key="t.key"
          type="button"
          role="tab"
          :aria-selected="tab === t.key"
          class="flex shrink-0 items-center gap-1.5 border-b-2 px-3 py-2 text-[13px] whitespace-nowrap transition"
          :class="tab === t.key ? 'border-accent text-fg' : 'border-transparent text-muted hover:text-fg'"
          @click="tab = t.key"
        >
          {{ t.label }}
          <span v-if="'n' in t && t.n" class="tnum rounded-full bg-surface-3 px-1.5 text-[11px]">{{ t.n }}</span>
          <span v-if="'bad' in t && t.bad" class="tone-bad rounded-full px-1.5 text-[11px]" style="color: var(--tone); background: color-mix(in srgb, var(--tone) 13%, transparent)">{{ t.bad }} refused</span>
        </button>
      </div>

      <!-- Activity -->
      <div v-if="tab === 'activity'">
        <EmptyState v-if="!tr" compact :title="detail.data.value ? 'No transcript found for this session on the Mac mini' : 'Loading…'" />
        <template v-else>
          <div class="flex flex-wrap items-center gap-2 px-4 py-3">
            <button v-for="f in EVENT_FILTERS" :key="f.key" type="button" class="chip" :class="evFilter === f.key ? 'chip-on' : ''" @click="evFilter = f.key">{{ f.label }}</button>
            <span class="ml-auto text-[12px] text-muted">{{ toolCounts.map(([k, n]) => `${k} ${n}`).join(' · ') }}</span>
          </div>
          <div v-if="tr.partial || tr.events_total > events.length" class="mx-4 mb-2 text-[12px] text-muted">A long session: showing the last {{ events.length }} of {{ tr.events_total }} steps.</div>
          <ol v-if="shownEvents.length" class="max-h-[640px] overflow-y-auto px-4 pb-4">
            <li v-for="(e, i) in shownEvents" :key="i" class="grid grid-cols-[4.75rem_14px_minmax(0,1fr)] gap-2 border-l-0 py-1.5" :class="e.outcome === 'denied' ? 'rounded-md bg-bad/8' : e.outcome === 'error' ? 'rounded-md bg-warn/8' : ''">
              <span class="tnum pt-0.5 text-[11.5px] text-muted">{{ clockSec(e.at) }}</span>
              <span class="pt-1.5" :class="`tone-${e.kind === 'said' ? 'accent' : eventTone(e.outcome)}`"><span class="block h-2 w-2 rounded-full" style="background: var(--tone)" /></span>
              <div v-if="e.kind === 'said'" class="text-[13px] break-words whitespace-pre-wrap text-fg-2">{{ e.text }}</div>
              <div v-else class="min-w-0">
                <span class="mr-2 font-mono text-[12px] font-semibold">{{ e.tool }}</span>
                <span class="font-mono text-[12px] break-all text-fg-2">{{ e.input }}</span>
                <div v-if="e.outcome === 'denied'" class="text-[12px] text-bad">Refused by the permission system. {{ e.note }}</div>
                <div v-else-if="e.outcome === 'error'" class="text-[12px] text-warn">Failed: {{ e.note }}</div>
                <div v-else-if="e.outcome === 'pending'" class="text-[12px] text-accent">running…</div>
              </div>
            </li>
          </ol>
          <EmptyState v-else compact title="Nothing to show for this filter" />
          <div v-if="live" class="tone-accent flex items-center gap-2 border-t border-line px-4 py-2 text-[12px] text-muted"><span class="live-dot" /> Live: new steps appear every few seconds.</div>
        </template>
      </div>

      <!-- Prompt / Report -->
      <div v-else-if="tab === 'prompt' || tab === 'report'">
        <template v-for="doc in [tab === 'prompt' ? det.brief : report]" :key="tab">
          <EmptyState
            v-if="!doc || (!doc.text && !doc.error)"
            compact
            :title="tab === 'prompt' ? 'No task text was saved for this session' : live ? 'No report yet: the session is still working' : 'This session didn\'t write a report'"
          />
          <EmptyState v-else-if="doc.error" compact kind="error" :detail="`Couldn't read it: ${doc.error}`" />
          <div v-else>
            <div class="px-4 pt-3 text-[12px] text-muted">
              {{ tab === 'prompt' ? 'The full task the session was given, as session-bus saved it.' : 'What the session wrote back when it finished.' }}
              {{ doc.truncated ? "It's long, so only the start is shown." : '' }} Anything that looks like a token or password is masked.
            </div>
            <pre class="m-4 max-h-[640px] overflow-auto rounded-lg border border-line bg-surface-2 p-3 font-mono text-[12.5px] leading-relaxed break-words whitespace-pre-wrap">{{ doc.text }}</pre>
          </div>
        </template>
      </div>

      <!-- Files -->
      <div v-else-if="tab === 'files'" class="flex flex-col">
        <template v-if="files.length">
          <div class="px-4 pt-3 pb-1 text-[12px] text-muted">Files the session opened or changed, newest first, from its transcript.</div>
          <div class="overflow-x-auto">
            <table class="tbl">
              <thead><tr><th>File</th><th>What it did</th><th class="text-right">Times</th><th class="hidden sm:table-cell">Last</th></tr></thead>
              <tbody>
                <tr v-for="f in files" :key="f.path">
                  <td class="max-w-[420px] font-mono text-[12px] break-all">{{ f.path }}</td>
                  <td><span class="flex flex-wrap gap-1"><span v-for="a in f.actions ?? []" :key="a" class="rounded bg-surface-3 px-1.5 py-0.5 text-[11.5px]">{{ a }}</span><Badge v-if="f.denied" tone="bad" label="refused" /></span></td>
                  <td class="tnum text-right">{{ f.count }}</td>
                  <td class="hidden text-[12px] whitespace-nowrap text-fg-2 sm:table-cell">{{ clockSec(f.last_at) }}</td>
                </tr>
              </tbody>
            </table>
          </div>
        </template>
        <template v-for="(g, gi) in info.git" :key="gi">
          <div class="px-4 pt-4 pb-1 text-[12.5px]"><b>Git:</b> <span class="font-mono text-[12px] break-all">{{ g.folder }}</span><span v-if="g.branch"> on <span class="font-mono">{{ g.branch }}</span></span><span v-if="g.error" class="text-warn"> ({{ g.error }})</span></div>
          <div v-if="(g.changes ?? []).length" class="overflow-x-auto">
            <table class="tbl">
              <thead><tr><th>Uncommitted change</th><th>Path</th></tr></thead>
              <tbody><tr v-for="c in g.changes" :key="c.path"><td><span class="rounded bg-surface-3 px-1.5 py-0.5 text-[11.5px]">{{ gitWord(c.state) }}</span></td><td class="font-mono text-[12px] break-all">{{ c.path }}</td></tr></tbody>
            </table>
          </div>
          <div v-else-if="!g.error" class="px-4 pb-2 text-[12.5px] text-muted">No uncommitted changes.</div>
          <div v-if="(g.unpushed ?? []).length" class="overflow-x-auto">
            <table class="tbl">
              <thead><tr><th>Commit not yet on GitHub</th><th class="hidden sm:table-cell">When</th></tr></thead>
              <tbody><tr v-for="c in g.unpushed" :key="c.sha"><td><span class="mr-2 font-mono text-[12px] text-muted">{{ c.sha }}</span>{{ c.subject }}</td><td class="hidden text-[12px] whitespace-nowrap text-fg-2 sm:table-cell">{{ stamp(c.at, now) }}</td></tr></tbody>
            </table>
          </div>
        </template>
        <EmptyState v-if="!files.length && !info.git.length" compact :title="detail.data.value && !d.detail ? 'File details need the newer gateway on the Mac mini' : 'No files recorded'" />
      </div>

      <!-- Logs -->
      <div v-else>
        <EmptyState v-if="d.logs_error" compact kind="error" :detail="`Couldn't read the logs: ${d.logs_error}`" />
        <EmptyState v-else-if="!logs?.lines?.length" compact title="No log output" />
        <template v-else>
          <div class="px-4 pt-3 text-[12px] text-muted">The raw tail session-bus keeps ({{ logs.source || 'log' }}), cleaned up: no spinner text or escape codes. The Activity tab is usually easier to read.</div>
          <ol class="m-4 max-h-[640px] overflow-auto rounded-lg border border-line bg-surface-2 p-3 font-mono text-[12px] leading-relaxed">
            <li v-for="(l, i) in logs.lines" :key="i" class="grid grid-cols-[3.5rem_minmax(0,1fr)] gap-2">
              <span class="text-muted">{{ logLabel[l.kind] ?? '' }}</span><span class="break-words whitespace-pre-wrap" :class="l.kind === 'assistant' ? 'text-fg' : 'text-fg-2'">{{ l.text }}</span>
            </li>
          </ol>
        </template>
      </div>
    </section>
  </div>
</template>
