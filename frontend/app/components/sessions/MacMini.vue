<script setup lang="ts">
import { Laptop, PhoneCall, ScrollText, Stethoscope, Terminal } from '@lucide/vue'

const { state, status, error } = useSessions()
const now = useNow()
const he = computed(() => state.value?.cache?.bus_health ?? {})
const hh = computed<any>(() => cached(state.value, 'bus_health') ?? {})
const doctor = computed(() => cached(state.value, 'bus_doctor'))
const gw = computed(() => hh.value.gateway ?? {})
const sw = computed(() => hh.value.switches ?? {})
const pol = computed(() => hh.value.policy ?? {})
const last = computed(() => hh.value.claude_health?.last_run ?? null)
const audit = computed(() => hh.value.audit ?? {})
const panelStatus = computed(() => (state.value ? 'ok' : status.value))

const gatewayPairs = computed(() =>
  (
    [
      ['Status', hh.value.busy ? `busy with ${hh.value.busy.call} for ${longDur(hh.value.busy.for_s)}` : gw.value.pid ? 'idle, ready' : ''],
      ['Up since', gw.value.started_at ? `${stamp(gw.value.started_at, now.value)} (${longDur(gw.value.uptime_s)})` : ''],
      ['Process', gw.value.pid ? `pid ${gw.value.pid}, Python ${gw.value.python}` : ''],
      ['Remote access', sw.value.remote_off === undefined ? '' : sw.value.remote_off ? 'switched off (remote-off file exists)' : 'on'],
      ['iMessage sending', sw.value.imessage_send_off === undefined ? '' : sw.value.imessage_send_off ? 'switched off' : 'on'],
      ['iMessage service', hh.value.imessage_service ? (hh.value.imessage_service.socket_present ? 'running' : 'not running') : ''],
      ['Sessions work in', pol.value.allowed_root],
      ['Never in', (pol.value.deny_repos ?? []).join(', ')],
      ['Permission modes allowed', (pol.value.permission_modes ?? []).join(', ')],
      ['Most sessions at once', pol.value.max_active],
    ] as [string, unknown][]
  ).filter(([, v]) => v !== undefined && v !== null && v !== ''),
)
const doctorPairs = computed(() => (doctor.value ? flattenPairs(doctor.value).slice(0, 18) : []))
const toolRows = computed(() => Object.entries<any>(audit.value.by_tool ?? {}).sort((a, b) => b[1].ok + b[1].failed - (a[1].ok + a[1].failed)))
const tail = computed(() => (audit.value.tail ?? []).slice().reverse())
</script>

<template>
  <div class="flex flex-col gap-4">
    <p class="text-[12.5px] text-muted">The dispatcher asks every {{ state?.polling?.health_s ?? 60 }} s while a Sessions page is open, and every 60 s otherwise.</p>
    <div class="grid gap-4 lg:grid-cols-2">
      <Panel title="Gateway" :icon="Laptop" :sub="he.at ? `answered ${ago(he.at, now)}${he.ms ? ` in ${he.ms} ms` : ''}` : null" :status="panelStatus" :error="error">
        <div v-if="he.error && !he.result" class="mx-4 mt-3 rounded-lg border border-line bg-surface-2 px-3 py-2 text-[12.5px] text-warn">{{ he.error }}</div>
        <dl class="grid grid-cols-[minmax(0,10rem)_minmax(0,1fr)] gap-x-4 gap-y-1.5 p-4 text-[13px]">
          <template v-for="[k, v] in gatewayPairs" :key="k">
            <dt class="text-muted">{{ k }}</dt>
            <dd class="break-words">{{ v }}</dd>
          </template>
        </dl>
      </Panel>
      <Panel title="Mac mini self-check" :icon="Stethoscope" :sub="last ? `claude-health, every 15 min · last ${ago(last.at, now)}` : 'claude-health'" :status="panelStatus" :error="error">
        <ul v-if="last && Array.isArray(last.results)" class="flex flex-col">
          <li v-for="x in last.results" :key="x.name" class="flex items-start gap-3 border-b border-line/60 px-4 py-2 last:border-0" :class="`tone-${x.ok ? 'ok' : x.warn_only ? 'warn' : 'bad'}`">
            <span class="mt-1.5 h-2 w-2 shrink-0 rounded-full" style="background: var(--tone)" />
            <div class="min-w-0">
              <div class="font-mono text-[12.5px]">{{ x.name }}</div>
              <div v-if="x.detail || x.error" class="text-[12px] break-words text-muted">{{ x.detail || x.error }}</div>
            </div>
          </li>
        </ul>
        <div v-else class="p-4 text-[13px] text-fg-2">{{ verdict(state, 'claude_health').text }}</div>
      </Panel>
    </div>
    <div class="grid gap-4 lg:grid-cols-2">
      <Panel title="Claude Code" :icon="Terminal" sub="bus_doctor, every 15 min" :status="panelStatus" :error="error">
        <dl v-if="doctorPairs.length" class="grid grid-cols-[minmax(0,10rem)_minmax(0,1fr)] gap-x-4 gap-y-1.5 p-4 text-[13px]">
          <template v-for="[k, v] in doctorPairs" :key="k">
            <dt class="text-muted">{{ k }}</dt>
            <dd class="font-mono text-[12px] break-all">{{ v }}</dd>
          </template>
        </dl>
        <div v-else class="p-4 text-[13px] text-fg-2">{{ verdict(state, 'claude_cli').text }}</div>
      </Panel>
      <Panel title="Gateway calls, last 24 hours" :icon="PhoneCall" sub="everyone's calls, from the gateway's audit log" :status="panelStatus" :error="error">
        <div class="overflow-x-auto">
          <table v-if="toolRows.length" class="tbl">
            <thead><tr><th>Call</th><th class="text-right">Worked</th><th class="text-right">Refused or failed</th><th class="text-right">Too slow</th></tr></thead>
            <tbody>
              <tr v-for="[k, t] in toolRows" :key="k">
                <td class="font-mono text-[12px]">{{ k }}</td>
                <td class="tnum text-right">{{ t.ok }}</td>
                <td class="tnum text-right"><Badge v-if="t.failed" tone="bad" :label="t.failed" /><span v-else>0</span></td>
                <td class="tnum text-right">{{ t.deadline || 0 }}</td>
              </tr>
            </tbody>
          </table>
          <EmptyState v-else compact title="No calls in the last 24 hours" />
        </div>
      </Panel>
    </div>
    <Panel v-if="tail.length" title="Latest gateway calls" :icon="ScrollText" sub="who asked for what, newest first" :status="panelStatus">
      <div class="overflow-x-auto">
        <table class="tbl">
          <thead><tr><th>When</th><th>Call</th><th class="hidden sm:table-cell">Session or repo</th><th class="hidden md:table-cell">Asked by</th><th>Result</th></tr></thead>
          <tbody>
            <tr v-for="(a, i) in tail" :key="i">
              <td class="text-[12px] whitespace-nowrap text-fg-2">{{ stamp(a.at, now) }}</td>
              <td class="font-mono text-[12px]">{{ a.tool }}</td>
              <td class="hidden text-[12px] break-words sm:table-cell">{{ a.target || a.name || a.started || a.repo || '' }}</td>
              <td class="hidden text-[12px] text-fg-2 md:table-cell">{{ a.caller }}</td>
              <td class="text-[12px]">
                <Badge v-if="a.ok" tone="ok" label="ok" />
                <span v-else class="flex flex-wrap items-center gap-1.5"><Badge tone="bad" label="refused or failed" /><span class="break-words text-muted">{{ a.error }}</span></span>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </Panel>
    <Panel title="The dispatcher's calls to the Mac mini" :icon="PhoneCall" sub="its own polling and everything Claude asked for" :status="panelStatus" :error="error">
      <SessionsCallsTable :calls="state?.calls ?? []" />
    </Panel>
  </div>
</template>
