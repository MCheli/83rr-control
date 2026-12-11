<script setup lang="ts">
import { DatabaseBackup, Clock, CircleCheck, CircleX, RotateCcw } from '@lucide/vue'

const now = useNow()
const backups = useApi<any>('/api/backups', { interval: 120_000 })

const jobs = computed(() =>
  listOf(backups.data.value, 'jobs', 'backups').map((j: any) => {
    const age = j.age_hours ?? (j.last_run ? (Date.now() - Date.parse(j.last_run)) / 3600_000 : null)
    const res = String(j.result ?? j.status ?? '').toLowerCase()
    const bad = /fail|error/.test(res)
    const t = bad ? 'bad' : res === 'stale' || res === 'never ran' ? 'warn' : res === 'unknown' ? 'muted' : age == null ? 'muted' : age > 48 ? 'bad' : age > 26 ? 'warn' : res ? 'ok' : 'muted'
    return { ...j, age, res, t }
  }),
)
const counts = computed(() => ({
  ok: jobs.value.filter((j) => j.t === 'ok').length,
  bad: jobs.value.filter((j) => j.t === 'bad').length,
  warn: jobs.value.filter((j) => j.t === 'warn').length,
}))
const oldest = computed(() => jobs.value.reduce((m: any, j: any) => (j.age != null && (!m || j.age > m.age) ? j : m), null))
const lastRestore = computed(() =>
  jobs.value
    .map((j) => j.last_restore_test)
    .filter(Boolean)
    .map((r: any) => (typeof r === 'string' ? { at: r } : r))
    .sort((a: any, b: any) => Date.parse(b.at ?? b.time ?? 0) - Date.parse(a.at ?? a.time ?? 0))[0],
)
function size(v: any) {
  return typeof v === 'number' ? bytes(v) : (v ?? '—')
}
</script>

<template>
  <div class="flex flex-col gap-4">
    <div>
      <h1 class="text-[22px] font-semibold tracking-tight">Backups</h1>
      <p class="text-[13px] text-muted">restic to Cloudflare R2, the nightly NAS backup and any other backup jobs, with their last run and restore tests.</p>
    </div>

    <section v-if="backups.status.value === 'ok'" class="grid grid-cols-2 gap-3 md:grid-cols-4">
      <div class="card p-4 tone-ok"><div class="flex items-center gap-1.5 text-[12px] text-muted"><CircleCheck class="h-3.5 w-3.5" /> Healthy</div><div class="mt-1 text-[26px] font-semibold" style="color: var(--tone)"><CountUp :value="counts.ok" /></div><div class="text-[12px] text-muted">of {{ jobs.length }} jobs</div></div>
      <div class="card p-4" :class="counts.bad ? 'tone-bad' : 'tone-muted'"><div class="flex items-center gap-1.5 text-[12px] text-muted"><CircleX class="h-3.5 w-3.5" /> Failing or stale</div><div class="mt-1 text-[26px] font-semibold" :style="counts.bad ? 'color: var(--tone)' : ''"><CountUp :value="counts.bad + counts.warn" /></div><div class="text-[12px] text-muted">{{ counts.bad }} failing · {{ counts.warn }} late</div></div>
      <div class="card p-4"><div class="flex items-center gap-1.5 text-[12px] text-muted"><Clock class="h-3.5 w-3.5" /> Oldest last run</div><div class="mt-1 text-[26px] font-semibold">{{ oldest ? duration(oldest.age * 3600) : '—' }}</div><div class="truncate text-[12px] text-muted">{{ oldest?.name ?? '' }}</div></div>
      <div class="card p-4"><div class="flex items-center gap-1.5 text-[12px] text-muted"><RotateCcw class="h-3.5 w-3.5" /> Last restore test</div><div class="mt-1 text-[26px] font-semibold">{{ lastRestore ? ago(lastRestore.at ?? lastRestore.time, now).replace(' ago', '') : '—' }}</div><div class="text-[12px] text-muted">{{ lastRestore?.result ?? (lastRestore ? 'ago' : 'none recorded') }}</div></div>
    </section>

    <Panel title="Backup jobs" :icon="DatabaseBackup" :status="backups.status.value" :src="backups.data.value?.sources?.prometheus ?? backups.data.value?.source" :error="backups.entry.value.error" :rows="5" not-connected-detail="Backup jobs (restic/R2, NAS) with last run, age, size and snapshot counts appear once the /api/backups endpoint ships.">
      <div class="grid gap-3 p-4 md:grid-cols-2 xl:grid-cols-3">
        <div v-for="j in jobs" :key="j.name" class="relative overflow-hidden rounded-xl border border-line bg-surface-2 p-4" :class="`tone-${j.t}`">
          <span class="absolute inset-x-0 top-0 h-0.5" style="background: var(--tone)" />
          <div class="flex items-center gap-2">
            <DatabaseBackup class="h-4 w-4" style="color: var(--tone)" />
            <span class="font-medium">{{ j.label ?? j.name }}</span>
            <Badge class="ml-auto" :tone="j.t" :label="j.result ?? j.status ?? 'unknown'" dot />
          </div>
          <dl class="mt-3 grid grid-cols-2 gap-x-4 gap-y-2 text-[12.5px]">
            <div><dt class="text-muted">Last run</dt><dd :title="j.last_run">{{ ago(j.last_run, now) }}</dd></div>
            <div><dt class="text-muted">Age</dt><dd :class="j.t === 'ok' ? '' : 'text-' + j.t">{{ j.age != null ? duration(j.age * 3600) : '—' }}</dd></div>
            <div><dt class="text-muted">Size</dt><dd class="tnum">{{ size(j.size ?? j.size_bytes) }}</dd></div>
            <div><dt class="text-muted">{{ j.snapshots != null ? 'Snapshots' : 'Runs (30 d)' }}</dt><dd class="tnum">{{ j.snapshots ?? j.runs_30d ?? '—' }}</dd></div>
            <div class="col-span-2">
              <dt class="text-muted">Restore test</dt>
              <dd>
                <template v-if="j.last_restore_test">
                  <Badge :status="String(j.last_restore_test.result ?? 'ok').toLowerCase()" :label="j.last_restore_test.result ?? 'passed'" />
                  <span class="ml-1 text-muted">{{ ago(j.last_restore_test.at ?? j.last_restore_test.time ?? j.last_restore_test, now) }}</span>
                </template>
                <span v-else class="text-muted">none recorded</span>
              </dd>
            </div>
          </dl>
          <div v-if="j.target || j.repository" class="mt-3 truncate font-mono text-[11px] text-muted">{{ j.target ?? j.repository }}</div>
        </div>
      </div>
      <EmptyState v-if="!jobs.length" compact detail="No backup jobs reported." />
    </Panel>
  </div>
</template>
