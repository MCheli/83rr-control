<script setup lang="ts">
// Phone summary: what matters on a phone, in order — active alerts, recent deploys, error-log spikes,
// the health tiles, then the other tabs. The Home Screen web app opens here (manifest start_url).
import { ArrowUpRight, BellRing, Boxes, ChevronRight, CircleCheck, Container, Cpu, Flame, HardDrive, MemoryStick, Rocket } from '@lucide/vue'
import type { Alert } from '~/utils/alerts'

useHead({ title: '83rr control · summary' })

const now = useNow()
const { summary, issues, level: healthLevel, headline } = useHealth()
const host = useApi<any>('/api/host')
const alerts = useApi<any>('/api/alerts')
const deploys = useApi<any>('/api/deploys')
const stored = useApi<any>('/api/history/deploys?days=7', { interval: 120_000 })
const spikes = useApi<any>('/api/logs/spikes', { interval: 60_000 })
const samples = useSamples()

const s = computed(() => summary.data.value)
const h = computed(() => host.data.value?.host)
const incidents = computed(() => phoneIncidents((alerts.data.value?.alerts ?? []) as Alert[], now.value, 8))
const firing = computed(() => incidents.value.filter((i) => i.state === 'open').length)
const recentDeploys = computed(() => mergeDeploys(deploys.data.value?.deploys ?? [], stored.data.value?.deploys ?? [], 7, now.value).slice(0, 10))
const spikeList = computed<any[]>(() => spikes.data.value?.spikes ?? [])
const deployStatus = computed(() => (deploys.status.value === 'loading' ? 'loading' : deploys.status.value === 'error' && stored.status.value !== 'ok' ? 'error' : 'ok'))
const tabs = computed(() => NAV.filter((n) => n.to !== '/'))
</script>

<template>
  <div class="mx-auto flex w-full max-w-xl flex-col gap-4">
    <!-- One-line verdict -->
    <NuxtLink to="/overview" class="card hero-glow flex min-h-[44px] items-center gap-3 px-4 py-3" :class="`tone-${healthLevel}`">
      <span class="live-dot shrink-0" />
      <div class="min-w-0 flex-1">
        <div class="truncate text-[15px] font-semibold">{{ headline }}</div>
        <div class="truncate text-[12px] text-muted">
          <template v-if="s?.apps?.available">{{ s.apps.healthy }}/{{ s.apps.total }} apps healthy · </template>
          <template v-if="s?.pods?.available">{{ s.pods.total }} pods · </template>
          <template v-if="h">up {{ duration(h.uptime_seconds) }}</template>
        </div>
      </div>
      <ChevronRight class="h-4 w-4 shrink-0 text-muted" />
    </NuxtLink>
    <div v-if="issues.length > 1" class="-mt-1 flex flex-wrap gap-2">
      <NuxtLink
        v-for="i in issues.slice(1)"
        :key="i.text"
        :to="i.to ?? '/overview'"
        class="inline-flex min-h-[44px] items-center gap-1.5 rounded-full border px-3 text-[12.5px]"
        :class="`tone-${i.tone}`"
        style="border-color: color-mix(in srgb, var(--tone) 35%, transparent); color: var(--tone); background: color-mix(in srgb, var(--tone) 8%, transparent)"
      >
        {{ upper(i.text) }} <ArrowUpRight class="h-3 w-3" />
      </NuxtLink>
    </div>

    <!-- 1. Active alerts -->
    <Panel title="Alerts" :icon="BellRing" :status="alerts.status.value" :src="alerts.data.value?.source" :sub="incidents.length ? (firing ? `${firing} firing` : 'none firing') : null" :rows="3">
      <ul class="divide-y divide-line/60">
        <li v-for="{ group: g, state } in incidents" :key="g.key">
          <NuxtLink to="/alerts" class="flex min-h-[56px] items-start gap-3 px-4 py-3 active:bg-surface-2">
            <span class="mt-1.5 h-2 w-2 shrink-0 rounded-full" :class="`tone-${state === 'open' ? priorityTone(g.maxPriority) : 'muted'}`" style="background: var(--tone)" />
            <div class="min-w-0 flex-1">
              <div class="line-clamp-2 text-[13.5px] font-medium break-words" :class="state === 'open' ? '' : 'text-fg-2'">{{ g.title }}</div>
              <div class="mt-1 flex flex-wrap items-center gap-1.5">
                <Badge :tone="state === 'open' ? priorityTone(g.maxPriority) : 'muted'" :label="priorityLabel(g.maxPriority)" />
                <Badge v-if="state === 'open'" tone="bad" label="firing" dot />
                <Badge v-else :tone="state === 'resolved' ? 'ok' : 'muted'" :label="state === 'resolved' ? 'resolved' : 'no recovery seen'" />
                <span v-if="g.count > 1" class="text-[11.5px] text-muted">×{{ g.count }}</span>
              </div>
            </div>
            <span class="shrink-0 text-[12px] text-muted tnum" :title="g.latest.time">{{ ago(g.latest.time, now) }}</span>
          </NuxtLink>
        </li>
      </ul>
      <EmptyState v-if="!incidents.length" compact title="All quiet" detail="Nothing firing and nothing resolved in the last 24 h." />
      <NuxtLink to="/alerts" class="flex min-h-[44px] items-center justify-center gap-1 border-t border-line text-[12.5px] text-muted">All alerts <ChevronRight class="h-3.5 w-3.5" /></NuxtLink>
    </Panel>

    <!-- 2. Recent deploys -->
    <Panel title="Deploys" :icon="Rocket" :status="deployStatus" :src="deploys.data.value?.source" sub="last 10" :rows="4">
      <ul class="divide-y divide-line/60">
        <li v-for="d in recentDeploys" :key="`${d.app}-${d.revision}-${d.deployed_at}`">
          <NuxtLink :to="`/apps/${d.app}`" class="flex min-h-[48px] items-center gap-3 px-4 py-2 active:bg-surface-2">
            <span class="h-2 w-2 shrink-0 rounded-full" :class="`tone-${deployTone(d)}`" style="background: var(--tone)" />
            <div class="min-w-0 flex-1">
              <div class="truncate text-[13.5px] font-medium">{{ d.app }}</div>
              <div class="truncate font-mono text-[11.5px] text-muted">{{ d.revision_short ?? d.revision?.slice(0, 7) ?? '' }}{{ d.images?.length ? ` · ${shortImage(d.images[0])}` : '' }}</div>
            </div>
            <Badge v-if="deployTone(d) !== 'ok'" :tone="deployTone(d)" :label="deployResultLabel(d)" />
            <span class="shrink-0 text-[12px] text-muted tnum" :title="d.deployed_at">{{ ago(d.deployed_at, now) }}</span>
          </NuxtLink>
        </li>
      </ul>
      <EmptyState v-if="!recentDeploys.length" compact detail="No deploys in the last 7 days." />
      <NuxtLink to="/deploys" class="flex min-h-[44px] items-center justify-center gap-1 border-t border-line text-[12.5px] text-muted">All deploys <ChevronRight class="h-3.5 w-3.5" /></NuxtLink>
    </Panel>

    <!-- 3. Error-log spikes -->
    <Panel
      title="Error spikes"
      :icon="Flame"
      :status="spikes.status.value"
      :src="spikes.data.value?.source"
      sub="last hour vs usual"
      :rows="2"
      not-connected-detail="Error-spike detection needs the logs/spikes endpoint on the server."
    >
      <ul class="divide-y divide-line/60">
        <li v-for="x in spikeList" :key="x.app">
          <a :href="x.errors_link" target="_blank" rel="noopener" class="flex min-h-[48px] items-center gap-3 px-4 py-2 active:bg-surface-2">
            <Flame class="h-4 w-4 shrink-0 text-bad" />
            <div class="min-w-0 flex-1">
              <div class="truncate text-[13.5px] font-medium">{{ x.app }}</div>
              <div class="text-[12px] text-muted">
                {{ x.error_1h }} error{{ x.error_1h === 1 ? '' : 's' }} in the last hour ·
                {{ x.ratio ? `${x.ratio}× its usual ${x.baseline_per_hour}/h` : 'none in the 23 h before' }}
              </div>
            </div>
            <ArrowUpRight class="h-4 w-4 shrink-0 text-muted" />
          </a>
        </li>
      </ul>
      <div v-if="!spikeList.length" class="flex items-center gap-2 px-4 py-3 text-[12.5px] text-ok">
        <CircleCheck class="h-4 w-4" /> No app is logging errors above its usual rate.
      </div>
      <NuxtLink to="/logs" class="flex min-h-[44px] items-center justify-center gap-1 border-t border-line text-[12.5px] text-muted">Logs &amp; metrics <ChevronRight class="h-3.5 w-3.5" /></NuxtLink>
    </Panel>

    <!-- 4. Health -->
    <section class="grid grid-cols-2 gap-3">
      <KpiTile
        label="Apps healthy"
        :icon="Boxes"
        to="/apps"
        :loading="!s"
        :text="s?.apps?.available ? `${s.apps.healthy}/${s.apps.total}` : '—'"
        :sub="s?.apps?.available ? `${s.apps.out_of_sync} drifted` : 'Argo CD unavailable'"
        :tone="!s?.apps?.available ? 'muted' : s.apps.degraded ? 'bad' : s.apps.out_of_sync || s.apps.progressing ? 'warn' : 'ok'"
        :points="samplePoints(samples, 'healthy')"
      />
      <KpiTile
        label="Pods"
        :icon="Container"
        to="/infrastructure"
        :loading="!s"
        :value="s?.pods?.available ? s.pods.total : null"
        :sub="s?.pods?.available ? `${s.pods.restarting} restarting` : 'unavailable'"
        :tone="!s?.pods?.available ? 'muted' : s.pods.restarting ? 'bad' : s.pods.not_ready ? 'warn' : 'ok'"
        :points="samplePoints(samples, 'pods')"
      />
      <KpiTile label="CPU" :icon="Cpu" to="/infrastructure" :loading="!s" :value="s?.host?.cpu_percent" suffix="%" :sub="h ? `load ${h.load1?.toFixed(1)}` : ''" :tone="level(s?.host?.cpu_percent)" :points="samplePoints(samples, 'cpu')" :min="0" />
      <KpiTile label="Memory" :icon="MemoryStick" to="/infrastructure" :loading="!s" :value="s?.host?.memory_percent" suffix="%" :sub="h ? `${bytes(h.memory_available_bytes)} free` : ''" :tone="level(s?.host?.memory_percent, 85, 95)" :points="samplePoints(samples, 'mem')" :min="0" />
      <KpiTile label="Disk (fullest)" :icon="HardDrive" to="/infrastructure" :loading="!s" :value="s?.host?.disk_max_percent" suffix="%" :sub="s?.host?.disk_max_mount ?? ''" :tone="level(s?.host?.disk_max_percent, 85, 90)" :points="samplePoints(samples, 'disk')" />
      <KpiTile
        label="Alerts 24h"
        :icon="BellRing"
        to="/alerts"
        :loading="!s"
        :value="s?.alerts?.available ? s.alerts.last_24h : null"
        :sub="s?.alerts?.available ? `${s.alerts.high_24h} high priority` : 'not connected'"
        :tone="!s?.alerts?.available ? 'muted' : s.alerts.high_24h ? 'warn' : 'ok'"
      />
    </section>

    <!-- 5. Everything else -->
    <nav class="grid grid-cols-2 gap-2">
      <NuxtLink v-for="n in tabs" :key="n.to" :to="n.to" class="card flex min-h-[48px] items-center gap-2.5 px-3 py-2 text-[13px] active:bg-surface-2">
        <component :is="n.icon" class="h-4 w-4 shrink-0 text-muted" />
        <span class="truncate">{{ n.label }}</span>
      </NuxtLink>
      <NuxtLink to="/" class="card col-span-2 flex min-h-[48px] items-center gap-2.5 px-3 py-2 text-[13px] active:bg-surface-2">
        <component :is="NAV[0].icon" class="h-4 w-4 shrink-0 text-muted" />
        <span>Cluster map</span>
      </NuxtLink>
    </nav>
  </div>
</template>
