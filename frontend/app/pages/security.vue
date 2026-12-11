<script setup lang="ts">
import { Bug, KeyRound, Lock, ShieldAlert } from '@lucide/vue'

const now = useNow()
const certs = useApi<any>('/api/certs', { interval: 300_000 })
const sec = useApi<any>('/api/security', { interval: 60_000 })

const certRows = computed(() =>
  listOf(certs.data.value, 'certs', 'certificates', 'hosts')
    .map((c: any) => ({ ...c, days: c.days_left ?? (c.not_after ? Math.floor((Date.parse(c.not_after) - Date.now()) / 86400_000) : null) }))
    .sort((a: any, b: any) => (a.days ?? 1e9) - (b.days ?? 1e9)),
)
function certTone(d: number | null, err?: string | null) {
  if (err) return 'bad'
  return d == null ? 'muted' : d < 7 ? 'bad' : d < 21 ? 'warn' : 'ok'
}

// /api/security: fail2ban {bans_24h, bans_7d, bans_24h_by_jail, currently_banned:[{jail, ip, since}], recent},
// auth_failures {postgres_24h, postgres_7d, by_namespace_24h, top_sources_24h:[{ip, count}]}.
const logsSrc = computed(() => sec.data.value?.sources?.opensearch ?? sec.data.value?.source ?? null)
const f2b = computed(() => sec.data.value?.fail2ban ?? null)
const bans = computed<any[]>(() => listOf(f2b.value, 'currently_banned', 'bans', 'banned'))
const banCount = computed(() => (f2b.value ? bans.value.length : null))
const jails = computed(() => {
  const j = f2b.value?.bans_24h_by_jail ?? f2b.value?.jails
  if (Array.isArray(j)) return j
  return j && typeof j === 'object' ? Object.entries(j).map(([name, n]) => ({ name, n: Number(n) })) : []
})
const auth = computed(() => sec.data.value?.auth_failures ?? null)
const authCount = computed(() => {
  const a = auth.value
  if (a == null) return null
  if (typeof a === 'number') return a
  return a.postgres_24h ?? a.last_24h ?? a.count ?? null
})
const authList = computed<any[]>(() => listOf(auth.value, 'top_sources_24h', 'recent', 'events'))
const authByNs = computed(() => Object.entries(auth.value?.by_namespace_24h ?? {}) as [string, number][])
const dt = computed(() => sec.data.value?.dependency_track ?? null)
const projects = computed<any[]>(() =>
  listOf(dt.value, 'projects')
    .map((p: any) => ({ ...p, critical: p.critical ?? 0, high: p.high ?? 0, medium: p.medium ?? 0, low: p.low ?? 0 }))
    .sort((a: any, b: any) => b.critical - a.critical || b.high - a.high || b.medium - a.medium),
)
const vulnTotals = computed(() =>
  projects.value.reduce((t, p) => ({ critical: t.critical + p.critical, high: t.high + p.high, medium: t.medium + p.medium, low: t.low + p.low }), { critical: 0, high: 0, medium: 0, low: 0 }),
)
const vt = computed(() =>
  projects.value.length || !dt.value?.portfolio ? vulnTotals.value : { critical: dt.value.portfolio.critical ?? 0, high: dt.value.portfolio.high ?? 0 },
)
const maxVuln = computed(() => Math.max(1, ...projects.value.map((p) => p.critical + p.high + p.medium + p.low)))
const soonest = computed(() => certRows.value[0])
</script>

<template>
  <div class="flex flex-col gap-4">
    <div>
      <h1 class="text-[22px] font-semibold tracking-tight">Security</h1>
      <p class="text-[13px] text-muted">TLS certificates (read by handshake), fail2ban, authentication failures and Dependency-Track findings.</p>
    </div>

    <section class="grid grid-cols-2 gap-3 md:grid-cols-4">
      <div class="card p-4" :class="`tone-${certTone(soonest?.days ?? null)}`">
        <div class="flex items-center gap-1.5 text-[12px] text-muted"><Lock class="h-3.5 w-3.5" /> Next cert expiry</div>
        <div class="mt-1 text-[26px] font-semibold" style="color: var(--tone)">{{ soonest?.days != null ? `${soonest.days} d` : '—' }}</div>
        <div class="truncate text-[12px] text-muted">{{ soonest?.host ?? (certs.status.value === 'notConnected' ? 'not connected yet' : '') }}</div>
      </div>
      <div class="card p-4">
        <div class="flex items-center gap-1.5 text-[12px] text-muted"><ShieldAlert class="h-3.5 w-3.5" /> Banned IPs</div>
        <div class="mt-1 text-[26px] font-semibold"><CountUp :value="sec.status.value === 'ok' ? banCount : null" /></div>
        <div class="text-[12px] text-muted">{{ f2b ? `${f2b.bans_24h ?? 0} bans in 24 h · ${f2b.bans_7d ?? 0} in 7 d` : 'fail2ban' }}</div>
      </div>
      <div class="card p-4" :class="authCount ? 'tone-warn' : 'tone-muted'">
        <div class="flex items-center gap-1.5 text-[12px] text-muted"><KeyRound class="h-3.5 w-3.5" /> Auth failures</div>
        <div class="mt-1 text-[26px] font-semibold"><CountUp :value="authCount" /></div>
        <div class="text-[12px] text-muted">Postgres, last 24 h<span v-if="auth?.postgres_7d != null"> · {{ auth.postgres_7d }} in 7 d</span></div>
      </div>
      <div class="card p-4" :class="vt.critical ? 'tone-bad' : vt.high ? 'tone-warn' : 'tone-ok'">
        <div class="flex items-center gap-1.5 text-[12px] text-muted"><Bug class="h-3.5 w-3.5" /> Critical / high CVEs</div>
        <div class="mt-1 text-[26px] font-semibold" style="color: var(--tone)">{{ dt ? `${vt.critical} / ${vt.high}` : '—' }}</div>
        <div class="text-[12px] text-muted">{{ projects.length ? `across ${projects.length} images` : 'Dependency-Track' }}</div>
      </div>
    </section>

    <Panel title="Certificates" :icon="Lock" :status="certs.status.value" :src="certs.data.value?.source" :error="certs.entry.value.error" not-connected-detail="Certificate expiry for every public and *.ops hostname appears once the /api/certs endpoint ships.">
      <div class="overflow-x-auto">
        <table class="tbl">
          <thead><tr><th>Host</th><th>Issuer</th><th>Expires</th><th class="w-56">Days left</th></tr></thead>
          <tbody>
            <tr v-for="c in certRows" :key="c.host">
              <td class="font-mono text-[12.5px]">{{ c.host }}<div v-if="c.error" class="text-[11px] text-bad">{{ c.error }}</div></td>
              <td class="text-fg-2">{{ c.issuer ?? '—' }}</td>
              <td class="text-muted">{{ c.not_after ? new Date(c.not_after).toLocaleDateString() : '—' }}</td>
              <td>
                <div class="flex items-center gap-2">
                  <FillBar :value="c.days != null ? Math.min(100, (c.days / 90) * 100) : 0" :tone="certTone(c.days, c.error)" :height="5" />
                  <span class="w-14 shrink-0 text-right text-[12.5px] font-medium tnum" :class="`text-${certTone(c.days, c.error)}`">{{ c.days != null ? `${c.days} d` : '—' }}</span>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </Panel>

    <section class="grid gap-3 lg:grid-cols-2">
      <Panel title="fail2ban" :icon="ShieldAlert" :status="sec.status.value" :src="logsSrc" :error="sec.entry.value.error" not-connected-detail="Current bans per jail appear once the /api/security endpoint ships.">
        <div v-if="jails.length" class="flex flex-wrap gap-2 px-4 pt-4">
          <div v-for="j in jails" :key="j.name" class="rounded-lg border border-line bg-surface-2 px-3 py-2">
            <div class="font-mono text-[12px] text-muted">{{ j.name }}</div>
            <div class="text-[18px] font-semibold tnum">{{ j.n }} <span class="text-[11.5px] font-normal text-muted">bans 24 h</span></div>
          </div>
        </div>
        <div class="px-4 pt-3 pb-1 text-[12px] font-medium text-muted">Banned now</div>
        <div v-if="bans.length" class="max-h-72 overflow-y-auto">
          <table class="tbl">
            <thead><tr><th>IP</th><th>Jail</th><th>Since</th></tr></thead>
            <tbody>
              <tr v-for="(b, i) in bans" :key="i">
                <td class="font-mono text-[12px]">{{ typeof b === 'string' ? b : b.ip }}</td>
                <td class="text-muted">{{ b.jail ?? '' }}</td>
                <td class="text-muted">{{ b.at || b.since ? ago(b.at ?? b.since, now) : '' }}</td>
              </tr>
            </tbody>
          </table>
        </div>
        <EmptyState v-else compact title="No active bans" detail="fail2ban is not banning anyone right now." />
      </Panel>

      <Panel title="Authentication failures" :icon="KeyRound" :status="sec.status.value" :src="logsSrc" sub="Postgres, 24 h">
        <div v-if="authByNs.length" class="flex flex-wrap gap-2 px-4 pt-4">
          <Badge v-for="[ns, n] in authByNs" :key="ns" tone="warn">{{ ns }} · {{ n }}</Badge>
        </div>
        <div v-if="authList.length" class="max-h-80 divide-y divide-line/60 overflow-y-auto pt-2">
          <div v-for="(a, i) in authList.slice(0, 50)" :key="i" class="flex items-center gap-3 px-4 py-2 text-[12.5px]">
            <span class="font-mono">{{ a.ip ?? a.source ?? '—' }}</span>
            <span class="text-muted">{{ a.service ?? a.user ?? a.jail ?? '' }}</span>
            <span class="ml-auto text-muted tnum">{{ a.count != null ? `×${a.count}` : a.at || a.time ? ago(a.at ?? a.time, now) : '' }}</span>
          </div>
        </div>
        <EmptyState v-else compact :title="authCount ? `${authCount} failures` : 'No failures'" :detail="authCount ? 'No per-source detail.' : 'No authentication failures in the last 24 h.'" />
      </Panel>
    </section>

    <Panel title="Dependency-Track findings" :icon="Bug" :status="sec.status.value === 'ok' && !dt ? 'notConnected' : sec.status.value" :src="sec.data.value?.sources?.deptrack_projects ?? sec.data.value?.sources?.deptrack_portfolio" not-connected-detail="Per-image CVE counts appear once Dependency-Track is connected.">
      <template #actions>
        <span class="flex items-center gap-3 text-[11.5px] font-normal text-muted">
          <span class="flex items-center gap-1"><span class="tone-bad h-2 w-2 rounded-sm" style="background: var(--tone)" />critical</span>
          <span class="flex items-center gap-1"><span class="tone-warn h-2 w-2 rounded-sm" style="background: var(--tone)" />high</span>
          <span class="flex items-center gap-1"><span class="tone-info h-2 w-2 rounded-sm" style="background: var(--tone)" />medium</span>
          <span class="flex items-center gap-1"><span class="tone-muted h-2 w-2 rounded-sm" style="background: var(--tone)" />low</span>
        </span>
      </template>
      <div class="overflow-x-auto">
        <table class="tbl">
          <thead><tr><th>Project</th><th class="text-right">Crit</th><th class="text-right">High</th><th class="text-right">Med</th><th class="text-right">Low</th><th class="w-[35%]"></th></tr></thead>
          <tbody>
            <tr v-for="p in projects" :key="p.name + (p.version ?? '')">
              <td class="max-w-[280px] truncate font-mono text-[12px]">{{ p.name }}<span v-if="p.version" class="text-muted">:{{ p.version }}</span></td>
              <td class="text-right font-semibold tnum" :class="p.critical ? 'text-bad' : 'text-muted'">{{ p.critical }}</td>
              <td class="text-right tnum" :class="p.high ? 'text-warn' : 'text-muted'">{{ p.high }}</td>
              <td class="text-right tnum text-muted">{{ p.medium }}</td>
              <td class="text-right tnum text-muted">{{ p.low }}</td>
              <td>
                <div class="flex h-2 overflow-hidden rounded-full bg-surface-3" :style="{ width: `${Math.max(4, ((p.critical + p.high + p.medium + p.low) / maxVuln) * 100)}%` }">
                  <span class="tone-bad" :style="{ flex: p.critical, background: 'var(--tone)' }" />
                  <span class="tone-warn" :style="{ flex: p.high, background: 'var(--tone)' }" />
                  <span class="tone-info" :style="{ flex: p.medium, background: 'var(--tone)' }" />
                  <span class="tone-muted" :style="{ flex: p.low, background: 'var(--tone)' }" />
                </div>
              </td>
            </tr>
          </tbody>
        </table>
        <EmptyState v-if="!projects.length" compact title="No findings" detail="No projects reported." />
      </div>
    </Panel>
  </div>
</template>
