<script setup lang="ts">
// Phone summary: what matters on a phone, in order — active alerts, recent deploys, error-log spikes,
// the health tiles, then the other tabs. The Home Screen web app opens here (manifest start_url).
import { ArrowUpRight, BellRing, Boxes, ChevronRight, CircleCheck, Container, Cpu, Flame, HardDrive, MemoryStick, Rocket, X } from '@lucide/vue'

useHead({ title: '83rr control · summary' })

const now = useNow()
const { summary, issues, level: healthLevel, headline } = useHealth()
const host = useApi<any>('/api/host')
const alerts = useIncidents(3)
const deploys = useApi<any>('/api/deploys')
const stored = useApi<any>('/api/history/deploys?days=7', { interval: 120_000 })
const spikes = useApi<any>('/api/logs/spikes', { interval: 60_000 })
const samples = useSamples()

const s = computed(() => summary.data.value)
const h = computed(() => host.data.value?.host)
const phone = computed(() => phoneTriage(alerts.list.value, now.value, 8))
const firing = computed(() => phone.value.open.filter((i) => i.state === 'firing').length)
// The incident whose sheet is open (by id, so it follows the list as it refreshes).
const sheet = ref<string | null>(null)
const selected = computed(() => (sheet.value ? alerts.list.value.find((i) => i.id === sheet.value) ?? null : null))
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

    <!-- 1. Alerts: needing attention first, then the reviewed ones (collapsed) -->
    <Panel title="Alerts" :icon="BellRing" :status="alerts.status.value" :src="alerts.data.value?.source" :sub="phone.open.length ? (firing ? `${firing} firing · ${phone.open.length + phone.more} to review` : `${phone.open.length + phone.more} to review`) : null" :rows="3">
      <ul class="divide-y divide-line/60">
        <li v-for="i in phone.open" :key="i.id">
          <button class="flex min-h-[56px] w-full items-start gap-3 px-4 py-3 text-left active:bg-surface-2" @click="sheet = i.id">
            <span class="mt-1.5 h-2 w-2 shrink-0 rounded-full" :class="`tone-${i.recovered ? 'ok' : priorityTone(i.max_priority)}`" style="background: var(--tone)" />
            <div class="min-w-0 flex-1">
              <div class="line-clamp-2 text-[13.5px] font-medium break-words">{{ i.title }}</div>
              <div class="mt-1 flex flex-wrap items-center gap-1.5">
                <Badge :tone="priorityTone(i.max_priority)" :label="priorityLabel(i.max_priority)" />
                <Badge :tone="stateTone(i)" :label="stateLabel(i)" :dot="i.state === 'firing'" />
                <Badge v-if="i.needs_review" tone="warn" label="not reviewed" />
                <Badge v-else :tone="statusTone(i.status)" :label="i.refired_after_review ? 'fired again' : i.status === 'open' ? 'not reviewed' : STATUS_LABEL[i.status]" />
                <span v-if="i.count > 1" class="text-[11.5px] text-muted">×{{ i.count }}</span>
              </div>
            </div>
            <span class="shrink-0 text-[12px] text-muted tnum" :title="i.last_at">{{ ago(i.last_at, now) }}</span>
          </button>
        </li>
      </ul>
      <EmptyState v-if="!phone.open.length" compact title="All quiet" detail="Nothing needs a look in the last 3 days." />
      <NuxtLink v-if="phone.more" to="/alerts" class="flex min-h-[44px] items-center justify-center border-t border-line text-[12.5px] text-muted">+{{ phone.more }} more to review</NuxtLink>
      <details v-if="phone.reviewed.length" class="border-t border-line">
        <summary class="flex min-h-[44px] cursor-pointer list-none items-center gap-2 px-4 text-[12.5px] text-muted">
          <ChevronRight class="chev h-3.5 w-3.5 transition" /> Reviewed ({{ phone.reviewedTotal }})
        </summary>
        <ul class="divide-y divide-line/60 border-t border-line/60">
          <li v-for="i in phone.reviewed" :key="i.id">
            <button class="flex min-h-[48px] w-full items-start gap-3 px-4 py-2.5 text-left active:bg-surface-2" @click="sheet = i.id">
              <span class="mt-1.5 h-2 w-2 shrink-0 rounded-full" :class="`tone-${statusTone(i.status)}`" style="background: var(--tone)" />
              <div class="min-w-0 flex-1">
                <div class="line-clamp-1 text-[13px] break-words text-fg-2">{{ i.title }}</div>
                <div class="mt-0.5 line-clamp-2 text-[12px] break-words text-muted"><Badge :tone="statusTone(i.status)" :label="STATUS_LABEL[i.status]" /> {{ i.triage?.note }}</div>
              </div>
              <span class="shrink-0 text-[12px] text-muted tnum">{{ ago(i.last_at, now) }}</span>
            </button>
          </li>
        </ul>
        <NuxtLink v-if="phone.reviewedTotal > phone.reviewed.length" to="/alerts?reviewed=1" class="flex min-h-[44px] items-center justify-center border-t border-line/60 text-[12.5px] text-muted">+{{ phone.reviewedTotal - phone.reviewed.length }} more reviewed</NuxtLink>
      </details>
      <NuxtLink to="/alerts" class="flex min-h-[44px] items-center justify-center gap-1 border-t border-line text-[12.5px] text-muted">All alerts <ChevronRight class="h-3.5 w-3.5" /></NuxtLink>
    </Panel>

    <!-- Incident detail + review (bottom sheet) -->
    <Teleport to="body">
      <Transition name="fade">
        <div v-if="selected" class="fixed inset-0 z-50 bg-black/60" @click="sheet = null" />
      </Transition>
      <Transition name="pop">
        <div v-if="selected" class="fixed inset-x-0 bottom-0 z-50 flex max-h-[min(88vh,calc(100vh-env(safe-area-inset-top)-12px))] flex-col overflow-hidden rounded-t-2xl border-t border-line-2 bg-surface pr-[env(safe-area-inset-right)] pl-[env(safe-area-inset-left)] shadow-2xl" role="dialog" aria-modal="true" :aria-label="selected.title">
          <div class="flex items-start gap-3 border-b border-line px-4 py-3">
            <div class="min-w-0 flex-1">
              <div class="text-[15px] font-semibold break-words">{{ selected.title }}</div>
              <div class="mt-1 flex flex-wrap items-center gap-1.5">
                <Badge :tone="priorityTone(selected.max_priority)" :label="priorityLabel(selected.max_priority)" />
                <Badge :tone="stateTone(selected)" :label="stateLabel(selected)" />
                <Badge tone="muted" :label="selected.source" />
                <span class="text-[11.5px] text-muted">×{{ selected.count }} · {{ ago(selected.last_at, now) }}</span>
              </div>
            </div>
            <button class="grid h-11 w-11 shrink-0 place-items-center rounded-lg text-muted active:bg-surface-2" aria-label="Close" @click="sheet = null"><X class="h-5 w-5" /></button>
          </div>
          <div class="flex-1 overflow-y-auto overscroll-contain px-4 pt-3 pb-[max(0.75rem,env(safe-area-inset-bottom))]">
            <TriageEditor :incident="selected" compact @saved="sheet = null" />
            <div class="mt-4 mb-1 text-[12px] font-medium text-muted">Alerts</div>
            <div v-for="a in selected.alerts" :key="a.id" class="border-b border-line/40 py-2 text-[12.5px] last:border-0">
              <div class="flex items-center gap-2"><span class="h-1.5 w-1.5 shrink-0 rounded-full" :class="`tone-${a.recovery ? 'ok' : priorityTone(a.priority)}`" style="background: var(--tone)" /><span class="text-muted tnum">{{ when(a.time) }}</span><span v-if="a.recovery" class="text-ok">recovery</span></div>
              <div class="mt-0.5 font-medium break-words">{{ a.title }}</div>
              <div class="line-clamp-6 break-words whitespace-pre-line text-muted">{{ a.message }}</div>
            </div>
          </div>
        </div>
      </Transition>
    </Teleport>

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
        :sub="s?.alerts?.available ? `${phone.open.length + phone.more} to review` : 'not connected'"
        :tone="!s?.alerts?.available ? 'muted' : phone.open.some((i) => i.max_priority >= 4) ? 'warn' : 'ok'"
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

<style scoped>
details[open] .chev {
  transform: rotate(90deg);
}
summary::-webkit-details-marker {
  display: none;
}
</style>
