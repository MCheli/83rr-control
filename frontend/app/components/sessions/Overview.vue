<script setup lang="ts">
import { Activity, CircleAlert, CircleCheck, ListChecks, PhoneCall, Search, SquareTerminal, TriangleAlert, Workflow } from '@lucide/vue'

const { state, status, error } = useSessions()
const now = useSecondClock()

const rows = computed(() => sessionRows(state.value))
const running = computed(() => rows.value.filter((r) => sessionPhase(r) === 'running'))
const waiting = computed(() => rows.value.filter((r) => sessionPhase(r) === 'waiting'))
const blocked = computed(() => rows.value.filter(needsAttention))
const resolved = computed(() => rows.value.filter((r) => sessionPhase(r) === 'resolved'))
const today = computed(() => rows.value.filter((r) => r.at && new Date(r.at).toDateString() === new Date(now.value).toDateString()))
const probs = computed(() => problems(state.value))
const run = computed(() => latestRun(state.value))
const score = computed(() => checkScore(run.value))
const health = computed(() => cached<any>(state.value, 'bus_health') ?? {})
const byTool = computed<Record<string, any>>(() => health.value.audit?.by_tool ?? {})
const nCalls = computed(() => Object.values(byTool.value).reduce((a: number, t: any) => a + (t.ok || 0) + (t.failed || 0), 0))
const nFail = computed(() => Object.values(byTool.value).reduce((a: number, t: any) => a + (t.failed || 0), 0))

const filter = ref('all')
const q = ref('')
const shown = computed(() => filterSessions(rows.value, filter.value, q.value))
const agoNow = (iso?: string | null) => ago(iso, now.value)
const panelStatus = computed(() => (state.value ? 'ok' : status.value))
</script>

<template>
  <div class="flex flex-col gap-4">
    <template v-if="state">
      <section
        v-for="p in probs"
        :key="p.key"
        class="card hero-glow flex items-start gap-3 p-4"
        :class="`tone-${levelTone(p.level)}`"
        style="border-color: color-mix(in srgb, var(--tone) 40%, var(--line))"
      >
        <TriangleAlert class="mt-0.5 h-4 w-4 shrink-0" style="color: var(--tone)" />
        <div class="min-w-0">
          <div class="text-[13.5px] font-semibold">{{ p.level === 'fail' ? 'Broken' : 'Needs a look' }}: {{ p.name }}</div>
          <div class="text-[13px] break-words text-fg-2">{{ p.text }}</div>
          <div class="mt-1 text-[12px] text-muted">{{ p.fix }}</div>
        </div>
      </section>
      <section v-if="!probs.length" class="card hero-glow tone-ok flex items-center gap-3 p-4">
        <CircleCheck class="h-5 w-5 shrink-0 text-ok" />
        <div>
          <div class="text-[15px] font-semibold">Everything is working</div>
          <div class="text-[12.5px] text-muted">The server reaches the Mac mini, the gateway answers, Claude Code is healthy and the last permission check passed.</div>
        </div>
      </section>
    </template>
    <Panel v-else :status="status === 'error' ? 'error' : 'loading'" :error="error" :rows="2" />

    <div class="grid grid-cols-2 gap-3 lg:grid-cols-4">
      <KpiTile label="Running now" :icon="Activity" :text="state ? String(running.length) : null" :loading="!state" :tone="running.length ? 'accent' : 'muted'" :sub="blocked.length ? plural(blocked.length, 'blocked session') + ' need someone' : waiting.length ? plural(waiting.length, 'waiting on an answer', 'waiting on an answer') : 'nothing blocked'" to="/sessions#blocked" />
      <KpiTile label="Started today" :icon="SquareTerminal" :text="state ? String(today.length) : null" :loading="!state" tone="muted" :sub="today.filter(isCheckSession).length ? `${today.filter(isCheckSession).length} of them permission checks` : 'sessions on the Mac mini'" to="/sessions#all" />
      <KpiTile
        label="Permission check"
        :icon="ListChecks"
        :text="state ? (score ? `${score.passed} / ${score.total}` : '—') : null"
        :loading="!state"
        :tone="!score ? 'muted' : score.passed === score.total ? 'ok' : 'bad'"
        :sub="run ? `last run ${agoNow(run.finished_at || run.started_at)}${state?.canary?.running ? ' · one running now' : ''}` : 'hasn\'t run yet'"
        to="/sessions/checks"
      />
      <KpiTile label="Gateway calls, 24 h" :icon="PhoneCall" :text="state ? String(nCalls) : null" :loading="!state" :tone="nFail ? 'warn' : 'muted'" :sub="health.gateway ? `${nFail ? nFail + ' failed · ' : ''}up ${longDur(health.gateway.uptime_s)}` : 'no answer yet'" to="/sessions/mac-mini" />
    </div>

    <Panel title="How a request flows" :icon="Workflow" sub="colours show what's working right now" :status="panelStatus" :error="error" pad>
      <SessionsDiagram :state="state" />
    </Panel>

    <div class="grid gap-4 xl:grid-cols-[minmax(0,1fr)_380px]">
      <div class="flex min-w-0 flex-col gap-4">
        <Panel title="Running now" :icon="Activity" :sub="running.length + waiting.length ? plural(running.length + waiting.length, 'session') : null" :status="panelStatus" :error="error">
          <div v-if="running.length + waiting.length" class="grid gap-2 p-3 md:grid-cols-2">
            <NuxtLink v-for="r in [...running, ...waiting]" :key="r.name" :to="`/sessions/${r.name}`" class="flex min-w-0 flex-col gap-1.5 rounded-lg border border-line bg-surface-2 p-3 transition hover:border-line-2">
              <div class="flex items-center gap-2">
                <SessionBadge :row="r" />
                <span class="truncate font-mono text-[12.5px] font-medium">{{ r.name }}</span>
                <span class="tnum ml-auto text-[12px] text-muted">{{ since(r.at, now) }}</span>
              </div>
              <div class="flex flex-wrap items-center gap-1.5 text-[11.5px] text-muted">
                <span class="rounded bg-surface-3 px-1.5 py-0.5">{{ basename(r.workdir) || '?' }}</span>
                <span v-if="r.model" class="rounded bg-surface-3 px-1.5 py-0.5">{{ r.model }}</span>
                <span v-if="r.permission_mode" class="rounded bg-surface-3 px-1.5 py-0.5">{{ r.permission_mode }}</span>
                <span v-if="isK3s(r)" class="tone-accent rounded px-1.5 py-0.5 font-medium" style="color: var(--tone); background: color-mix(in srgb, var(--tone) 13%, transparent)">k3s</span>
                <span v-if="isCheckSession(r)" class="rounded bg-surface-3 px-1.5 py-0.5">permission check</span>
                <span v-if="r.parent" class="truncate">from {{ r.parent }}</span>
              </div>
            </NuxtLink>
          </div>
          <EmptyState v-else compact title="Nothing is running" :detail="rows.length ? `The last session started ${agoNow(rows[0].at)}.` : 'No sessions yet.'" />
        </Panel>

        <Panel
          id="blocked"
          title="Blocked"
          :icon="CircleAlert"
          :sub="blocked.length ? plural(blocked.length, 'session') + ' need someone to act' : resolved.length ? `none open · ${resolved.length} resolved` : null"
          :status="panelStatus"
          :error="error"
        >
          <ul v-if="blocked.length" class="flex flex-col">
            <li v-for="r in blocked" :key="r.name" class="border-b border-line/60 last:border-0">
              <NuxtLink :to="`/sessions/${r.name}`" class="flex min-w-0 flex-col gap-1 px-4 py-2.5 transition hover:bg-surface-2">
                <div class="flex items-center gap-2">
                  <SessionBadge :row="r" />
                  <span class="truncate font-mono text-[12.5px] font-medium">{{ r.name }}</span>
                  <span class="ml-auto shrink-0 text-[12px] text-muted">{{ stamp(r.at, now) }}</span>
                </div>
                <div v-if="r.result_status" class="text-[12px] break-words text-fg-2">{{ String(r.result_status).replace(/^\s*STATUS:\s*blocked\s*[—–-]?\s*/i, '') }}</div>
                <div class="text-[11.5px] break-words text-muted">{{ basename(r.workdir) || '?' }} · {{ followupText(r) }}</div>
              </NuxtLink>
            </li>
          </ul>
          <EmptyState v-else compact title="Nothing is blocked" :detail="resolved.length ? `${plural(resolved.length, 'blocked session')} resolved; they're under Finished.` : 'Every session that reported blocked has been dealt with.'" />
        </Panel>

        <Panel id="all" title="All sessions" :icon="SquareTerminal" :sub="rows.length ? `${rows.length} (${rows.filter(isK3s).length} on k3s), newest first` : null" :status="panelStatus" :error="error">
          <div class="flex flex-wrap items-center gap-2 border-b border-line px-4 py-3">
            <button v-for="f in SESSION_FILTERS" :key="f.key" type="button" class="chip" :class="filter === f.key ? 'chip-on' : ''" @click="filter = f.key">
              {{ f.label }} <span class="tnum text-muted">{{ rows.filter(f.match).length }}</span>
            </button>
            <div class="relative w-full sm:ml-auto sm:w-64">
              <Search class="pointer-events-none absolute top-1/2 left-2.5 h-3.5 w-3.5 -translate-y-1/2 text-muted" />
              <input v-model="q" type="search" class="input w-full pl-8" placeholder="Name, repo, model or task id" aria-label="Search sessions" />
            </div>
          </div>
          <div class="overflow-x-auto">
            <table class="tbl">
              <thead>
                <tr><th>State</th><th>Session</th><th class="hidden sm:table-cell">Repo</th><th class="hidden md:table-cell">Mode · model</th><th>Started</th><th class="hidden md:table-cell">Running for</th></tr>
              </thead>
              <tbody>
                <tr v-for="r in shown" :key="r.name" class="cursor-pointer" @click="navigateTo(`/sessions/${r.name}`)">
                  <td><SessionBadge :row="r" /></td>
                  <td class="max-w-[260px]">
                    <NuxtLink :to="`/sessions/${r.name}`" class="block truncate font-mono text-[12.5px] font-medium hover:text-accent" @click.stop>{{ r.name }}</NuxtLink>
                    <div class="flex gap-1.5 text-[11px] text-muted">
                      <span class="sm:hidden">{{ basename(r.workdir) }}</span>
                      <span v-if="isK3s(r)" class="tone-accent font-medium" style="color: var(--tone)">k3s</span>
                      <span v-if="isCheckSession(r)">check</span>
                      <span v-if="r.followup" class="truncate" :title="followupText(r)">Tasks #{{ r.followup.item }}</span>
                      <span v-if="r.stale_state" class="text-warn" :title="`Claude Code's tracker still says ${r.stale_state}`">tracker lags</span>
                    </div>
                  </td>
                  <td class="hidden sm:table-cell">{{ basename(r.workdir) }}</td>
                  <td class="hidden text-[12px] text-fg-2 md:table-cell">{{ [r.permission_mode, r.model].filter(Boolean).join(' · ') }}</td>
                  <td class="text-[12px] whitespace-nowrap text-fg-2" :title="r.at">{{ stamp(r.at, now) }}</td>
                  <td class="tnum hidden text-[12px] whitespace-nowrap md:table-cell">{{ isLive(r) ? since(r.at, now) : '—' }}</td>
                </tr>
              </tbody>
            </table>
            <EmptyState v-if="!shown.length" compact title="No sessions match" />
          </div>
        </Panel>
      </div>

      <div class="flex min-w-0 flex-col gap-4">
        <Panel title="Health checks" :icon="ListChecks" :status="panelStatus" :error="error">
          <ul class="flex flex-col">
            <li v-for="a in AREAS" :key="a.key" class="flex items-start gap-3 border-b border-line/60 px-4 py-2.5 last:border-0" :class="`tone-${levelTone(verdict(state, a.key).level)}`">
              <span class="mt-1.5 h-2 w-2 shrink-0 rounded-full" style="background: var(--tone)" />
              <div class="min-w-0">
                <div class="text-[13px] font-medium">{{ a.name }}</div>
                <div class="text-[12px] break-words text-muted">{{ verdict(state, a.key).text }}</div>
              </div>
            </li>
          </ul>
        </Panel>
        <Panel title="Latest calls from the dispatcher" :icon="PhoneCall" :status="panelStatus" :error="error">
          <template #actions><NuxtLink to="/sessions/mac-mini" class="tap-area text-[12px] font-normal text-muted hover:text-fg">More</NuxtLink></template>
          <SessionsCallsTable :calls="(state?.calls ?? []).slice(0, 8)" compact />
        </Panel>
      </div>
    </div>
  </div>
</template>
