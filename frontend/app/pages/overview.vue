<script setup lang="ts">
import { ArrowUpRight, BellRing, Boxes, Container, Cpu, HardDrive, MemoryStick, Network, Rocket, Activity, Link2, CircleCheck } from '@lucide/vue'
import type { Alert } from '~/utils/alerts'

const now = useNow()
const { summary, issues, level: healthLevel, headline } = useHealth()
const host = useApi<any>('/api/host')
const deploys = useApi<any>('/api/deploys')
const alerts = useApi<any>('/api/alerts')
const workloads = useApi<any>('/api/workloads')
const uptime = useApi<any>('/api/uptime', { interval: 60_000 })
const links = useApi<any>('/api/links', { interval: 300_000 })
const samples = useSamples()

const cpu = useSeries('cpu', '1h')
const mem = useSeries('memory', '1h')
const net = useSeries('net', '1h')

const s = computed(() => summary.data.value)
const h = computed(() => host.data.value?.host)
const node = computed(() => workloads.data.value?.nodes?.[0])
const alertList = computed<Alert[]>(() => alerts.data.value?.alerts ?? [])
const hourly = computed(() => hourlyCounts(alertList.value, 24, now.value))

// Server series when cp2-data's endpoint exists, else what this browser sampled from /api/summary.
const cpuSeries = computed(() => (cpu.series.value.length ? cpu.series.value : [{ name: 'CPU', points: samplePoints(samples.value, 'cpu') }]))
const memSeries = computed(() => (mem.series.value.length ? mem.series.value : [{ name: 'Memory', points: samplePoints(samples.value, 'mem') }]))
const cpuSpark = computed(() => (cpu.spark.value.length ? cpu.spark.value : samplePoints(samples.value, 'cpu')))
const memSpark = computed(() => (mem.spark.value.length ? mem.spark.value : samplePoints(samples.value, 'mem')))
const sampledOnly = computed(() => cpu.status.value === 'notConnected')

// Still firing, priority ≥ 3, and not reviewed (resolved/ignored incidents never count here).
const incidents = useIncidents(1)
const activeAlerts = computed(() =>
  incidents.list.value.filter((i) => i.attention && i.state === 'firing' && i.max_priority >= 3).slice(0, 6),
)
const toReview = computed(() => incidents.list.value.filter((i) => i.attention && i.max_priority >= 3))
const recentDeploys = computed(() => (deploys.data.value?.deploys ?? []).slice(0, 7))
const monitors = computed<any[]>(() => uptime.data.value?.monitors ?? (Array.isArray(uptime.data.value) ? uptime.data.value : []))
const monitorsUp = computed(() => monitors.value.filter((m) => m.status === 'up').length)

const heroTone = computed(() => healthLevel.value)
</script>

<template>
  <div class="flex flex-col gap-5">
    <!-- Hero -->
    <section class="card hero-glow relative overflow-hidden p-5 sm:p-6" :class="`tone-${heroTone}`">
      <div class="flex flex-col gap-5 lg:flex-row lg:items-center">
        <div class="min-w-0 flex-1">
          <div class="flex items-center gap-2 text-[12px] font-medium" style="color: var(--tone)">
            <span class="live-dot" />
            <span>{{ heroTone === 'ok' ? 'Operational' : heroTone === 'warn' ? 'Needs attention' : heroTone === 'bad' ? 'Problem' : 'Connecting' }}</span>
          </div>
          <h1 class="mt-2 text-[26px] leading-tight font-semibold tracking-tight sm:text-[30px]">{{ headline }}</h1>
          <p class="mt-1.5 text-[13.5px] text-fg-2">
            <template v-if="s?.apps?.available">{{ s.apps.healthy }} of {{ s.apps.total }} apps healthy, {{ s.apps.synced }} synced · </template>
            <template v-if="s?.pods?.available">{{ s.pods.total }} pods · </template>
            <template v-if="h">up {{ duration(h.uptime_seconds) }}</template>
          </p>
          <div v-if="issues.length" class="mt-4 flex flex-wrap gap-2">
            <NuxtLink
              v-for="i in issues"
              :key="i.text"
              :to="i.to ?? '/'"
              class="inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-[12.5px] transition hover:brightness-125"
              :class="`tone-${i.tone}`"
              style="border-color: color-mix(in srgb, var(--tone) 35%, transparent); color: var(--tone); background: color-mix(in srgb, var(--tone) 8%, transparent)"
            >
              {{ upper(i.text) }} <ArrowUpRight class="h-3 w-3" />
            </NuxtLink>
          </div>
          <div v-else-if="s" class="mt-4 inline-flex items-center gap-1.5 text-[12.5px] text-ok"><CircleCheck class="h-3.5 w-3.5" /> No open issues</div>
        </div>
        <dl class="grid grid-cols-2 gap-x-6 gap-y-3 text-[12.5px] sm:grid-cols-4 lg:grid-cols-2 lg:border-l lg:border-line lg:pl-6">
          <div><dt class="text-muted">Node</dt><dd class="font-mono text-[12px]">{{ node?.name ?? '—' }}</dd></div>
          <div><dt class="text-muted">k3s</dt><dd class="font-mono text-[12px]">{{ node?.kubelet_version ?? '—' }}</dd></div>
          <div><dt class="text-muted">Load (1m)</dt><dd class="tnum">{{ h?.load1?.toFixed(2) ?? '—' }} <span class="text-muted">/ {{ h?.cpu_count ?? '—' }}</span></dd></div>
          <div><dt class="text-muted">UPS</dt><dd>{{ h?.ups ? (h.ups.on_battery ? 'On battery' : 'On mains') + ' · ' + pct(h.ups.charge_percent) : '—' }}</dd></div>
        </dl>
      </div>
    </section>

    <!-- KPIs -->
    <section class="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-6">
      <KpiTile
        label="Apps healthy"
        :icon="Boxes"
        to="/apps"
        :loading="!s"
        :text="s?.apps?.available ? `${s.apps.healthy}/${s.apps.total}` : '—'"
        :sub="s?.apps?.available ? `${s.apps.synced} synced · ${s.apps.out_of_sync} drifted` : 'Argo CD unavailable'"
        :tone="!s?.apps?.available ? 'muted' : s.apps.degraded ? 'bad' : s.apps.out_of_sync || s.apps.progressing ? 'warn' : 'ok'"
        :points="samplePoints(samples, 'healthy')"
      />
      <KpiTile
        label="Pods"
        :icon="Container"
        to="/infrastructure"
        :loading="!s"
        :value="s?.pods?.available ? s.pods.total : null"
        :sub="s?.pods?.available ? `${s.pods.restarting} restarting · ${s.pods.not_ready} not ready` : 'unavailable'"
        :tone="!s?.pods?.available ? 'muted' : s.pods.restarting ? 'bad' : s.pods.not_ready ? 'warn' : 'ok'"
        :points="samplePoints(samples, 'pods')"
      />
      <KpiTile
        label="Alerts 24h"
        :icon="BellRing"
        to="/alerts"
        :loading="!s"
        :value="s?.alerts?.available ? s.alerts.last_24h : null"
        :sub="s?.alerts?.available ? `${toReview.length} incident${toReview.length === 1 ? '' : 's'} to review` : 'not connected'"
        :tone="!s?.alerts?.available ? 'muted' : toReview.some((i) => i.max_priority >= 4) ? 'warn' : 'ok'"
        :points="hourly"
        :min="0"
      />
      <KpiTile
        label="CPU"
        :icon="Cpu"
        to="/infrastructure"
        :loading="!s"
        :value="s?.host?.cpu_percent"
        suffix="%"
        :sub="h ? `load ${h.load1?.toFixed(1)} · ${h.cpu_count} threads` : ''"
        :tone="level(s?.host?.cpu_percent)"
        :points="cpuSpark"
        :min="0"
      />
      <KpiTile
        label="Memory"
        :icon="MemoryStick"
        to="/infrastructure"
        :loading="!s"
        :value="s?.host?.memory_percent"
        suffix="%"
        :sub="h ? `${bytes(h.memory_available_bytes)} free of ${bytes(h.memory_total_bytes)}` : ''"
        :tone="level(s?.host?.memory_percent, 85, 95)"
        :points="memSpark"
        :min="0"
      />
      <KpiTile
        label="Disk (fullest)"
        :icon="HardDrive"
        to="/infrastructure"
        :loading="!s"
        :value="s?.host?.disk_max_percent"
        suffix="%"
        :sub="s?.host?.disk_max_mount ?? ''"
        :tone="level(s?.host?.disk_max_percent, 85, 90)"
        :points="samplePoints(samples, 'disk')"
      />
    </section>

    <!-- Live charts -->
    <section class="grid gap-3 lg:grid-cols-3">
      <Panel title="CPU" :icon="Cpu" :sub="sampledOnly ? 'sampled in this browser' : 'last hour'" :status="!s && cpu.loading.value ? 'loading' : 'ok'">
        <template #actions><span class="live-dot tone-accent" /></template>
        <div class="px-2 pt-3 pb-1"><TimeChart :series="cpuSeries" unit="%" :height="170" :min="0" :colors="['--accent']" /></div>
      </Panel>
      <Panel title="Memory" :icon="MemoryStick" :sub="sampledOnly ? 'sampled in this browser' : 'last hour'" :status="!s && mem.loading.value ? 'loading' : 'ok'">
        <template #actions><span class="live-dot tone-info" /></template>
        <div class="px-2 pt-3 pb-1"><TimeChart :series="memSeries" unit="%" :height="170" :min="0" :colors="['--accent-2']" /></div>
      </Panel>
      <Panel title="Network" :icon="Network" sub="last hour" :status="net.status.value" :src="net.data.value?.source" not-connected-detail="Network throughput needs the metrics series endpoint (coming with the data update).">
        <template #actions><span class="live-dot tone-ok" /></template>
        <div class="px-2 pt-3 pb-1"><TimeChart :series="net.series.value" :unit="net.unit.value || 'bytes/s'" :height="170" :colors="['--ok', '--warn']" /></div>
      </Panel>
    </section>

    <!-- Deploys + alerts -->
    <section class="grid gap-3 lg:grid-cols-2">
      <Panel title="Recent deploys" :icon="Rocket" :status="deploys.status.value" :src="deploys.data.value?.source">
        <template #actions><NuxtLink to="/deploys" class="tap-area text-[12px] font-normal text-muted hover:text-fg">All deploys →</NuxtLink></template>
        <ul class="divide-y divide-line/60">
          <li v-for="d in recentDeploys" :key="`${d.app}-${d.id}`">
            <NuxtLink :to="`/apps/${d.app}`" class="flex items-center gap-3 px-4 py-2.5 transition hover:bg-surface-2">
              <span class="grid h-7 w-7 shrink-0 place-items-center rounded-lg bg-surface-3 text-accent"><Rocket class="h-3.5 w-3.5" /></span>
              <div class="min-w-0 flex-1">
                <div class="flex items-center gap-2 text-[13px]"><span class="font-medium">{{ d.app }}</span><code class="font-mono text-[11.5px] text-muted">{{ d.revision_short }}</code></div>
                <div class="truncate font-mono text-[11.5px] text-muted">{{ d.images?.length ? d.images.map(shortImage).join(', ') : d.initiated_by ?? 'manifest change' }}</div>
              </div>
              <span class="shrink-0 text-[12px] text-muted" :title="d.deployed_at">{{ ago(d.deployed_at, now) }}</span>
            </NuxtLink>
          </li>
        </ul>
        <EmptyState v-if="!recentDeploys.length" compact detail="No deploy history." />
      </Panel>

      <Panel title="Active alerts" :icon="BellRing" :status="incidents.status.value" :src="incidents.data.value?.source" sub="firing, not reviewed, priority ≥ 3">
        <template #actions><NuxtLink to="/alerts" class="tap-area text-[12px] font-normal text-muted hover:text-fg">All alerts →</NuxtLink></template>
        <ul class="divide-y divide-line/60">
          <li v-for="i in activeAlerts" :key="i.id">
            <NuxtLink :to="`/alerts?incident=${i.id}`" class="flex items-start gap-3 px-4 py-2.5 hover:bg-surface-2">
              <span class="mt-1.5 h-2 w-2 shrink-0 rounded-full" :class="`tone-${priorityTone(i.max_priority)}`" style="background: var(--tone)" />
              <div class="min-w-0 flex-1">
                <div class="truncate text-[13px] font-medium">{{ i.title }}</div>
                <div class="line-clamp-1 text-[12px] text-muted">{{ i.status === 'investigating' ? `investigating: ${i.triage?.note || i.triage?.set_by}` : failureMessage(i) }}</div>
              </div>
              <div class="flex shrink-0 flex-col items-end gap-1">
                <span class="text-[12px] text-muted">{{ ago(i.last_at, now) }}</span>
                <Badge v-if="i.count > 1" tone="muted" :label="`×${i.count}`" />
              </div>
            </NuxtLink>
          </li>
        </ul>
        <EmptyState v-if="!activeAlerts.length" compact title="All quiet" detail="Nothing firing that hasn't been reviewed in the last 24 h." />
      </Panel>
    </section>

    <!-- Uptime strip -->
    <Panel title="Uptime" :icon="Activity" :status="uptime.status.value" :src="uptime.data.value?.sources?.kuma ?? uptime.data.value?.source":sub="monitors.length ? `${monitorsUp}/${monitors.length} monitors up` : null" not-connected-detail="Uptime Kuma monitors appear here once the uptime endpoint ships.">
      <template #actions><NuxtLink to="/uptime" class="tap-area text-[12px] font-normal text-muted hover:text-fg">Details →</NuxtLink></template>
      <div class="grid grid-cols-2 gap-2 p-4 sm:grid-cols-3 lg:grid-cols-6">
        <div v-for="m in monitors" :key="m.name" class="flex items-center gap-2 rounded-lg border border-line bg-surface-2 px-2.5 py-2" :class="`tone-${tone(m.status)}`">
          <span class="h-2 w-2 shrink-0 rounded-full" style="background: var(--tone)" />
          <span class="truncate text-[12.5px]">{{ m.name }}</span>
          <span class="ml-auto shrink-0 text-[11.5px] text-muted tnum">{{ m.uptime_24h != null ? pct(m.uptime_24h > 1 ? m.uptime_24h : m.uptime_24h * 100) : '' }}</span>
        </div>
      </div>
    </Panel>

    <!-- Quick links -->
    <Panel title="Quick links" :icon="Link2" :status="links.status.value">
      <div class="grid grid-cols-1 gap-2 p-4 sm:grid-cols-2 lg:grid-cols-4">
        <a v-for="l in links.data.value?.links ?? []" :key="l.name" :href="l.url" target="_blank" rel="noopener" class="group flex items-start gap-3 rounded-lg border border-line bg-surface-2 p-3 transition hover:border-line-2 hover:bg-surface-3">
          <div class="min-w-0 flex-1">
            <div class="flex items-center gap-1 text-[13px] font-medium">{{ l.name }} <ArrowUpRight class="h-3 w-3 text-muted transition group-hover:translate-x-0.5 group-hover:-translate-y-0.5 group-hover:text-fg" /></div>
            <div class="truncate text-[12px] text-muted">{{ l.what }}</div>
          </div>
        </a>
      </div>
    </Panel>
  </div>
</template>
