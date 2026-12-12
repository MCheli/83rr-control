<script setup lang="ts">
import { ArrowLeft, ArrowUpRight, BellRing, Boxes, Container, Cpu, GitBranch, MemoryStick, Pin, Play, RefreshCw, Rocket, RotateCcw, ScrollText, Undo2 } from '@lucide/vue'
import type { Alert } from '~/utils/alerts'
import type { Range } from '~/composables/useMetrics'

const route = useRoute()
const name = computed(() => String(route.params.name))
const now = useNow()
const range = ref<Range>('6h')

const apps = useApi<any>('/api/apps')
const alerts = useApi<any>('/api/alerts')
const histDeploys = useApi<any>('/api/history/deploys?days=30', { interval: 120_000 })
const logs = useApi<any>('/api/logs/summary', { interval: 60_000 })
const links = useApi<any>('/api/links', { interval: 300_000 })
const podCpu = useSeries('pod_cpu', range, name)
const podMem = useSeries('pod_memory', range, name)
const actions = useActions(name)
const { authAvailable } = useAuth()
const loginHref = useLoginHref()

const app = computed(() => (apps.data.value?.apps ?? []).find((a: any) => a.name === name.value))
const appTone = computed(() => (app.value ? worst(tone(app.value.health), tone(app.value.sync)) : 'muted'))

const history = computed(() => {
  const seen = new Set<string>()
  const out: any[] = []
  const stored = (histDeploys.data.value?.deploys ?? (Array.isArray(histDeploys.data.value) ? histDeploys.data.value : [])).filter((d: any) => d.app === name.value)
  for (const d of [...(app.value?.history ?? []), ...stored]) {
    const k = `${d.revision}-${d.deployed_at}`
    if (seen.has(k)) continue
    seen.add(k)
    out.push(d)
  }
  return out.sort((a, b) => Date.parse(b.deployed_at ?? 0) - Date.parse(a.deployed_at ?? 0))
})

const appAlerts = computed(() => {
  const n = name.value.toLowerCase()
  const ns = app.value?.namespace?.toLowerCase()
  return groupAlerts(
    (alerts.data.value?.alerts ?? []).filter((a: Alert) => {
      const t = `${a.title ?? ''} ${a.message ?? ''}`.toLowerCase()
      return t.includes(n) || (ns && ns !== n && t.includes(ns))
    }),
  ).slice(0, 8)
})

const logEntry = computed(() => {
  const d = logs.data.value
  const list: any[] = d?.apps ?? (Array.isArray(d) ? d : [])
  return list.find((x) => x.app === name.value || x.name === name.value || x.namespace === app.value?.namespace) ?? null
})

// The repo URL's host, parsed (not a substring match): https://github.com/... or git@github.com:...
function isGithubRepo(repo: unknown): boolean {
  if (typeof repo !== 'string') return false
  const scp = /^[\w.-]+@([\w.-]+):/.exec(repo)
  if (scp) return scp[1]!.toLowerCase() === 'github.com'
  try {
    return new URL(repo).hostname.toLowerCase() === 'github.com'
  } catch {
    return false
  }
}

const deepLinks = computed(() => {
  const ls: any[] = links.data.value?.links ?? []
  const base = (n: string) => ls.find((l) => l.name === n)?.url?.replace(/\/$/, '')
  const out: { name: string; url: string; what: string }[] = []
  const argo = base('Argo CD')
  if (argo) out.push({ name: 'Argo CD', url: `${argo}/applications/argocd/${name.value}`, what: 'Sync status, diff, resource tree' })
  const ns = app.value?.namespace ?? name.value
  const graf = logEntry.value?.links?.grafana ?? (base('Grafana') ? `${base('Grafana')}/explore` : null)
  if (graf) out.push({ name: 'Grafana', url: graf, what: 'Metrics for this namespace' })
  const os = logEntry.value?.errors_link ?? (base('OpenSearch Dashboards') ? `${base('OpenSearch Dashboards')}/app/discover#/?_a=(query:(language:kuery,query:'${encodeURIComponent(ns)}'))` : null)
  if (os) out.push({ name: 'Logs', url: os, what: 'OpenSearch Dashboards, this app' })
  if (isGithubRepo(app.value?.repo)) out.push({ name: 'Manifests', url: `https://github.com/MCheli/homelab-k8s/tree/main/${app.value.path}`, what: app.value.path })
  return out
})

const pinnedRev = computed(() => actions.entry.value?.pinned_revision ?? app.value?.revision_short ?? '?')
const totalCpu = computed(() => (app.value?.pods ?? []).reduce((s: number, p: any) => s + (p.cpu_cores ?? 0), 0))
const totalMem = computed(() => (app.value?.pods ?? []).reduce((s: number, p: any) => s + (p.memory_bytes ?? 0), 0))
</script>

<template>
  <div class="flex flex-col gap-4">
    <NuxtLink to="/apps" class="inline-flex w-fit items-center gap-1 text-[12.5px] text-muted hover:text-fg"><ArrowLeft class="h-3.5 w-3.5" /> All apps</NuxtLink>

    <Panel v-if="apps.status.value !== 'ok'" :status="apps.status.value" :error="apps.entry.value.error" :rows="5" />
    <EmptyState v-else-if="!app" title="App not found" :detail="`No Argo CD application named “${name}”.`" />

    <template v-else>
      <!-- Header -->
      <section class="card hero-glow overflow-hidden p-5" :class="`tone-${appTone}`">
        <div class="flex flex-col gap-4 md:flex-row md:items-center">
          <div class="flex min-w-0 items-center gap-3.5">
            <span class="grid h-12 w-12 shrink-0 place-items-center rounded-xl border border-line-2 bg-surface-2" style="color: var(--tone)"><Boxes class="h-6 w-6" /></span>
            <div class="min-w-0">
              <h1 class="truncate text-[22px] font-semibold tracking-tight">{{ app.name }}</h1>
              <div class="mt-1 flex flex-wrap items-center gap-1.5">
                <Badge :status="app.health" dot />
                <Badge :status="app.sync" />
                <Badge v-if="!actions.autosync.value" tone="warn"><Pin class="h-3 w-3" /> pinned</Badge>
                <span class="font-mono text-[12px] text-muted">ns/{{ app.namespace }} · {{ app.path }} @ {{ app.target_revision }}</span>
              </div>
            </div>
          </div>
          <div class="flex flex-wrap items-center gap-2 md:ml-auto">
            <template v-if="actions.signedIn.value">
              <button v-if="actions.can('sync')" class="btn" @click="actions.request('sync')"><RefreshCw class="h-3.5 w-3.5" /> Sync</button>
              <button v-if="actions.can('restart')" class="btn" @click="actions.request('restart')"><RotateCcw class="h-3.5 w-3.5" /> Restart</button>
              <button v-if="actions.can('rollback')" class="btn" @click="actions.request('rollback')"><Undo2 class="h-3.5 w-3.5" /> Roll back</button>
              <span v-if="!actions.available.value.length" class="text-[12px] text-muted">{{ actions.entry.value?.protected ? 'Protected: no actions for this app' : 'No actions available for this app' }}</span>
            </template>
            <a v-else-if="authAvailable" :href="loginHref" class="text-[12px] text-muted hover:text-fg">Sign in to sync, restart or roll back</a>
          </div>
        </div>
        <div v-if="app.health_message || (app.operation?.message && app.operation.phase !== 'Succeeded')" class="mt-4 rounded-lg border border-line bg-surface-2 px-3 py-2 text-[12.5px] text-fg-2">
          {{ app.health_message || app.operation.message }}
        </div>
      </section>

      <!-- Pinned banner -->
      <div v-if="!actions.autosync.value" class="tone-warn flex flex-wrap items-center gap-3 rounded-xl border px-4 py-3" style="border-color: color-mix(in srgb, var(--tone) 40%, transparent); background: color-mix(in srgb, var(--tone) 9%, transparent)">
        <Pin class="h-4 w-4" style="color: var(--tone)" />
        <div class="text-[13px]"><strong style="color: var(--tone)">Pinned to <code class="font-mono">{{ String(pinnedRev).slice(0, 7) }}</code>: auto-sync paused.</strong> <span class="text-fg-2">New commits and image bumps will not apply until auto-sync is resumed.</span></div>
        <button v-if="actions.can('resume_autosync')" class="btn btn-primary ml-auto" @click="actions.request('resume_autosync')"><Play class="h-3.5 w-3.5" /> Resume auto-sync</button>
      </div>

      <!-- Stat strip -->
      <section class="grid grid-cols-2 gap-3 md:grid-cols-4">
        <div class="card p-4"><div class="text-[12px] text-muted">Pods ready</div><div class="mt-1 text-[22px] font-semibold tnum">{{ app.pod_count == null ? '—' : `${app.pods_ready}/${app.pod_count}` }}</div></div>
        <div class="card p-4"><div class="text-[12px] text-muted">Restarts</div><div class="mt-1 text-[22px] font-semibold tnum" :class="app.restarts ? 'text-warn' : ''">{{ app.restarts ?? '—' }}</div></div>
        <div class="card p-4"><div class="text-[12px] text-muted">CPU now</div><div class="mt-1 text-[22px] font-semibold tnum">{{ cores(totalCpu) }}</div></div>
        <div class="card p-4"><div class="text-[12px] text-muted">Memory now</div><div class="mt-1 text-[22px] font-semibold tnum">{{ bytes(totalMem) }}</div></div>
      </section>

      <!-- Charts -->
      <section class="grid gap-3 lg:grid-cols-2">
        <Panel title="CPU" :icon="Cpu" :status="podCpu.status.value" :src="podCpu.data.value?.source" not-connected-detail="Per-app history needs the metrics series endpoint; current usage is in the pods table below.">
          <template #actions><RangePicker v-model="range" /></template>
          <div class="px-2 pt-3 pb-1"><TimeChart :series="podCpu.series.value" :unit="podCpu.unit.value || 'cores'" :height="190" /></div>
        </Panel>
        <Panel title="Memory" :icon="MemoryStick" :status="podMem.status.value" :src="podMem.data.value?.source" not-connected-detail="Per-app history needs the metrics series endpoint; current usage is in the pods table below.">
          <template #actions><RangePicker v-model="range" /></template>
          <div class="px-2 pt-3 pb-1"><TimeChart :series="podMem.series.value" :unit="podMem.unit.value || 'bytes'" :height="190" :colors="['--accent-2', '--accent', '--ok', '--warn']" /></div>
        </Panel>
      </section>

      <!-- Pods -->
      <Panel title="Pods" :icon="Container" :sub="`${app.pods?.length ?? 0}`">
        <div class="overflow-x-auto">
          <table class="tbl">
            <thead><tr><th>Pod</th><th>Status</th><th>Ready</th><th class="text-right">Restarts</th><th>Age</th><th class="text-right">CPU</th><th class="text-right">Memory</th><th class="hidden lg:table-cell">Image</th></tr></thead>
            <tbody>
              <tr v-for="p in app.pods" :key="p.uid">
                <td class="font-mono text-[12px]">{{ p.name }}<div class="text-[11px] text-muted">{{ p.owner }}</div></td>
                <td><Badge :status="p.status" dot /></td>
                <td class="tnum">{{ p.ready }}</td>
                <td class="text-right tnum"><span :class="p.restarts ? 'text-warn' : ''">{{ p.restarts }}</span><div v-if="p.last_restart" class="text-[11px] text-muted">{{ ago(p.last_restart, now) }}</div></td>
                <td class="text-muted">{{ duration(p.age_seconds) }}</td>
                <td class="text-right tnum">{{ cores(p.cpu_cores) }}</td>
                <td class="text-right tnum">{{ bytes(p.memory_bytes) }}</td>
                <td class="hidden max-w-[280px] truncate font-mono text-[11.5px] text-muted lg:table-cell" :title="p.images?.join('\n')">{{ (p.images ?? []).map(shortImage).join(', ') }}</td>
              </tr>
            </tbody>
          </table>
          <EmptyState v-if="!app.pods?.length" compact detail="No pods (cluster-scoped or config-only app)." />
        </div>
      </Panel>

      <section class="grid grid-cols-1 gap-3 lg:grid-cols-5">
        <!-- Deploy history -->
        <Panel title="Deploy history" :icon="Rocket" class="lg:col-span-3" :sub="!isDisconnected(histDeploys.entry.value) ? 'Argo CD + stored history' : 'last 10 from Argo CD'">
          <ol class="relative ml-6 border-l border-line py-3">
            <li v-for="(d, i) in history" :key="`${d.revision}-${d.deployed_at}`" class="relative pr-4 pb-4 pl-5 last:pb-1">
              <span class="absolute top-1 -left-[5px] h-2.5 w-2.5 rounded-full border-2 border-surface" :class="i === 0 ? 'tone-ok' : 'tone-muted'" style="background: var(--tone)" />
              <div class="flex flex-wrap items-center gap-2 text-[13px]">
                <GitBranch class="h-3.5 w-3.5 text-muted" />
                <code class="font-mono">{{ d.revision_short ?? d.revision?.slice(0, 7) }}</code>
                <Badge v-if="i === 0" tone="ok" label="live" />
                <span class="text-muted">{{ d.initiated_by ?? '' }}</span>
                <span class="ml-auto text-[12px] text-muted" :title="d.deployed_at">{{ when(d.deployed_at) }} · {{ ago(d.deployed_at, now) }}</span>
              </div>
              <div v-if="d.images?.length" class="mt-1 font-mono text-[11.5px] break-all text-muted">{{ d.images.map(shortImage).join(' · ') }}</div>
            </li>
          </ol>
          <EmptyState v-if="!history.length" compact detail="No deploy history recorded." />
        </Panel>

        <div class="flex flex-col gap-3 lg:col-span-2">
          <!-- Links -->
          <Panel title="Open in" :icon="ArrowUpRight">
            <div class="grid gap-2 p-3">
              <a v-for="l in deepLinks" :key="l.name" :href="l.url" target="_blank" rel="noopener" class="group flex items-center gap-3 rounded-lg border border-line bg-surface-2 px-3 py-2 transition hover:border-line-2">
                <div class="min-w-0 flex-1"><div class="text-[13px] font-medium">{{ l.name }}</div><div class="truncate text-[11.5px] text-muted">{{ l.what }}</div></div>
                <ArrowUpRight class="h-3.5 w-3.5 text-muted transition group-hover:text-fg" />
              </a>
            </div>
          </Panel>

          <!-- Logs summary -->
          <Panel title="Logs" :icon="ScrollText" :status="logs.status.value" :src="logs.data.value?.source" not-connected-detail="Error and warning counts arrive with the log summary endpoint.">
            <div v-if="logEntry" class="grid grid-cols-2 gap-3 p-4">
              <a :href="logEntry.errors_link" target="_blank" rel="noopener" class="block rounded-lg p-1 hover:bg-surface-2"><div class="text-[12px] text-muted">Errors 1h / 24h</div><div class="mt-1 text-[18px] font-semibold tnum" :class="logEntry.error_1h ? 'text-bad' : ''">{{ logEntry.error_1h ?? '—' }} <span class="text-[13px] font-normal text-muted">/ {{ logEntry.error_24h ?? '—' }}</span></div></a>
              <a :href="logEntry.warnings_link" target="_blank" rel="noopener" class="block rounded-lg p-1 hover:bg-surface-2"><div class="text-[12px] text-muted">Warnings 1h / 24h</div><div class="mt-1 text-[18px] font-semibold tnum" :class="logEntry.warn_1h ? 'text-warn' : ''">{{ logEntry.warn_1h ?? '—' }} <span class="text-[13px] font-normal text-muted">/ {{ logEntry.warn_24h ?? '—' }}</span></div></a>
            </div>
            <EmptyState v-else compact detail="No log counts for this app." />
          </Panel>

          <!-- Alerts -->
          <Panel title="Recent alerts" :icon="BellRing" :status="alerts.status.value" :src="alerts.data.value?.source">
            <ul class="divide-y divide-line/60">
              <li v-for="g in appAlerts" :key="g.key" class="flex items-start gap-3 px-4 py-2.5">
                <span class="mt-1.5 h-2 w-2 shrink-0 rounded-full" :class="`tone-${g.resolved ? 'ok' : priorityTone(g.maxPriority)}`" style="background: var(--tone)" />
                <div class="min-w-0 flex-1">
                  <div class="truncate text-[13px]">{{ g.title }}</div>
                  <div class="text-[11.5px] text-muted">{{ g.resolved ? 'resolved' : 'open' }} · {{ ago(g.latest.time, now) }}<span v-if="g.count > 1"> · ×{{ g.count }}</span></div>
                </div>
              </li>
            </ul>
            <EmptyState v-if="!appAlerts.length" compact title="No alerts" detail="Nothing mentioned this app in the last 72 h." />
          </Panel>
        </div>
      </section>
    </template>
  </div>
</template>
