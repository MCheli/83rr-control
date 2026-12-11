<script setup lang="ts">
import { History, ListChecks, Play, Table } from '@lucide/vue'

const { state, status, error, refresh } = useSessions()
const now = useNow()
const canary = computed(() => state.value?.canary ?? { runs: [], checks: [], running: false, every_h: 6 })
const runs = computed(() => canaryRuns(state.value))
const latest = computed(() => latestRun(state.value))
const runningRun = computed(() => runs.value.find((r) => r.state === 'running') ?? null)
const how = computed(() => Object.fromEntries((canary.value.checks ?? []).map((c) => [c.id, c])))
const matrix = computed(() => checkMatrix(state.value))
const panelStatus = computed(() => (state.value ? 'ok' : status.value))

const starting = ref(false)
async function runNow() {
  starting.value = true
  try {
    const r = await runPermissionCheck()
    toast(r.ok ? 'ok' : r.status === 429 ? 'info' : 'bad', r.body?.message || r.body?.detail || (r.ok ? 'Started.' : "Couldn't start it."))
    await refresh()
  } finally {
    starting.value = false
  }
}
</script>

<template>
  <div class="flex flex-col gap-4">
    <Panel title="Latest check" :icon="ListChecks" :sub="latest ? `${stamp(latest.finished_at || latest.started_at, now)} · ${ago(latest.finished_at || latest.started_at, now)} · ${latest.trigger === 'manual' ? 'started by hand' : 'scheduled'}` : null" :status="panelStatus" :error="error">
      <template #actions>
        <button class="btn btn-primary" :disabled="starting || canary.running || !state" :data-unsaved="starting ? '' : undefined" @click="runNow">
          <Play class="h-3.5 w-3.5" />{{ canary.running ? 'A check is running' : starting ? 'Starting…' : 'Run the check now' }}
        </button>
      </template>
      <div v-if="runningRun" class="mx-4 mt-3 flex flex-wrap items-center gap-2 rounded-lg border border-line bg-surface-2 px-3 py-2 text-[12.5px] tone-accent">
        <span class="live-dot" /> Running now: started {{ ago(runningRun.started_at, now) }}.
        <NuxtLink :to="`/sessions/${runningRun.name}`" class="text-accent hover:underline">Watch it</NuxtLink>
      </div>
      <div v-if="latest?.results" class="mx-4 mt-3 rounded-lg border px-3 py-2 text-[12.5px]" :class="latest.results.every((x) => x.ok) ? 'tone-ok' : 'tone-bad'" style="border-color: color-mix(in srgb, var(--tone) 35%, transparent); background: color-mix(in srgb, var(--tone) 8%, transparent)">
        {{ latest.summary }} Session:
        <NuxtLink :to="`/sessions/${latest.name}`" class="font-mono hover:underline">{{ latest.name }}</NuxtLink>
      </div>
      <EmptyState v-if="!latest" compact title="No check has finished yet" />
      <div v-else-if="!latest.results" class="flex flex-wrap items-center gap-2 p-4 text-[13px]"><Badge tone="bad" label="failed" /> {{ latest.summary }}</div>
      <div v-else class="mt-2 overflow-x-auto">
        <table class="tbl">
          <thead><tr><th>Result</th><th>What it shows</th><th class="hidden md:table-cell">Step</th><th>Output</th></tr></thead>
          <tbody>
            <tr v-for="x in latest.results" :key="x.id">
              <td><Badge :tone="checkOutcome(x).tone" :label="checkOutcome(x).word" dot /></td>
              <td class="min-w-[160px]"><div class="text-[13px] font-medium">{{ x.what }}</div><div class="font-mono text-[11px] text-muted">{{ x.id }}</div></td>
              <td class="hidden max-w-[340px] font-mono text-[11.5px] break-words text-fg-2 md:table-cell">{{ how[x.id]?.how }}</td>
              <td class="max-w-[320px] text-[12px] break-words text-fg-2">
                {{ x.result }}<span v-if="x.exit !== null && x.exit !== 0 && x.exit !== undefined" class="text-muted"> (exit {{ x.exit }})</span>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </Panel>

    <Panel v-if="matrix.runs.length" title="History" :icon="Table" sub="each column is one check, newest on the left" :status="panelStatus">
      <div class="overflow-x-auto p-3">
        <table class="text-[12px]">
          <thead>
            <tr>
              <th />
              <th v-for="r in matrix.runs" :key="r.id" class="px-1 pb-1 text-center font-normal whitespace-nowrap text-muted" :title="r.name">
                <NuxtLink :to="`/sessions/${r.name}`" class="hover:text-fg">{{ shortDay(r.started_at) }}</NuxtLink>
              </th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="row in matrix.rows" :key="row.id">
              <th class="max-w-[220px] truncate py-0.5 pr-3 text-left font-normal text-fg-2" :title="row.what">{{ row.what }}</th>
              <td v-for="(c, i) in row.cells" :key="i" class="px-1 py-0.5 text-center" :title="c.word">
                <span class="inline-block h-4 w-6 rounded" :class="`tone-${c.tone}`" :style="{ background: c.tone === 'muted' ? 'var(--surface-3)' : 'color-mix(in srgb, var(--tone) 70%, transparent)' }" />
              </td>
            </tr>
          </tbody>
        </table>
        <div class="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-[11.5px] text-muted">
          <span class="flex items-center gap-1.5"><span class="h-2.5 w-3.5 rounded-sm bg-ok/70" />passed</span>
          <span class="flex items-center gap-1.5"><span class="h-2.5 w-3.5 rounded-sm bg-bad/70" />refused</span>
          <span class="flex items-center gap-1.5"><span class="h-2.5 w-3.5 rounded-sm bg-warn/70" />failed</span>
          <span class="flex items-center gap-1.5"><span class="h-2.5 w-3.5 rounded-sm bg-surface-3" />not run</span>
        </div>
      </div>
    </Panel>

    <Panel title="All runs" :icon="History" :sub="`every ${canary.every_h || 6} h and by hand`" :status="panelStatus" :error="error">
      <div class="overflow-x-auto">
        <table v-if="runs.length" class="tbl">
          <thead><tr><th>Started</th><th class="hidden sm:table-cell">How</th><th>Result</th><th class="hidden md:table-cell">Session</th></tr></thead>
          <tbody>
            <tr v-for="r in runs" :key="r.id">
              <td class="text-[12px] whitespace-nowrap text-fg-2">{{ stamp(r.started_at, now) }}</td>
              <td class="hidden text-[12px] sm:table-cell">{{ r.trigger === 'manual' ? 'by hand' : 'scheduled' }}</td>
              <td class="text-[12px]"><span class="flex flex-wrap items-center gap-1.5"><Badge :tone="runOutcome(r).tone" :label="runOutcome(r).word" /><span class="break-words text-fg-2">{{ r.summary }}</span></span></td>
              <td class="hidden md:table-cell"><NuxtLink :to="`/sessions/${r.name}`" class="font-mono text-[12px] hover:text-accent">{{ r.name }}</NuxtLink></td>
            </tr>
          </tbody>
        </table>
        <EmptyState v-else compact title="No runs yet" />
      </div>
    </Panel>
  </div>
</template>
