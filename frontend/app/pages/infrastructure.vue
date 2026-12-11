<script setup lang="ts">
import { BatteryCharging, Container, Cpu, Gauge, HardDrive, Layers, MemoryStick, Network, Server, ShieldCheck, TriangleAlert, Zap } from '@lucide/vue'
import type { Range } from '~/composables/useMetrics'

const route = useRoute()
const router = useRouter()
const now = useNow()
const range = ref<Range>((route.query.range as Range) ?? '6h')
watch(range, (r) => router.replace({ query: r === '6h' ? {} : { range: r } }))

const host = useApi<any>('/api/host')
const workloads = useApi<any>('/api/workloads')
const cpu = useSeries('cpu', range)
const mem = useSeries('memory', range)
const load = useSeries('load', range)
const net = useSeries('net', range)
const disk = useSeries('disk_io', range)
const samples = useSamples()

const h = computed(() => host.data.value?.host)
const node = computed(() => workloads.data.value?.nodes?.[0])
const events = computed<any[]>(() => workloads.data.value?.events ?? [])
const namespaces = computed<any[]>(() => workloads.data.value?.namespaces ?? [])
const podTotals = computed(() => {
  let total = 0
  let ready = 0
  let restarts = 0
  for (const ns of namespaces.value)
    for (const p of ns.pods ?? []) {
      total++
      if (p.is_ready) ready++
      restarts += p.restarts ?? 0
    }
  return { total, ready, restarts }
})
const problemPods = computed(() =>
  namespaces.value.flatMap((ns) => (ns.pods ?? []).filter((p: any) => !p.is_ready || p.restarting || tone(p.status) !== 'ok')),
)
const memCap = computed(() => {
  const kib = node.value?.capacity?.memory
  return kib ? Number(String(kib).replace('Ki', '')) * 1024 : null
})

const fallbackCpu = computed(() => [{ name: 'CPU', points: samplePoints(samples.value, 'cpu') }])
const fallbackMem = computed(() => [{ name: 'Memory', points: samplePoints(samples.value, 'mem') }])
const upsTone = computed(() => (!h.value?.ups ? 'muted' : !h.value.ups.up || h.value.ups.on_battery ? 'bad' : h.value.ups.low_battery ? 'warn' : 'ok'))
</script>

<template>
  <div class="flex flex-col gap-4">
    <div class="flex flex-wrap items-end gap-3">
      <div>
        <h1 class="text-[22px] font-semibold tracking-tight">Infrastructure</h1>
        <p class="font-mono text-[12.5px] text-muted">
          {{ node?.name ?? '83rr-poweredge' }} · Dell PowerEdge R630 · {{ node?.os_image ?? '' }} · {{ node?.kernel ?? '' }} · k3s {{ node?.kubelet_version ?? '' }}
        </p>
      </div>
      <div class="ml-auto"><RangePicker v-model="range" /></div>
    </div>

    <!-- Top stats -->
    <section class="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-6">
      <div class="card p-4">
        <div class="flex items-center gap-1.5 text-[12px] text-muted"><Cpu class="h-3.5 w-3.5" /> CPU</div>
        <div class="mt-1 text-[24px] font-semibold"><CountUp :value="h?.cpu_percent" suffix="%" /></div>
        <FillBar class="mt-2" :value="h?.cpu_percent" />
        <div class="mt-1.5 text-[11.5px] text-muted">{{ h?.cpu_count ?? '—' }} threads</div>
      </div>
      <div class="card p-4">
        <div class="flex items-center gap-1.5 text-[12px] text-muted"><MemoryStick class="h-3.5 w-3.5" /> Memory</div>
        <div class="mt-1 text-[24px] font-semibold"><CountUp :value="h?.memory_percent" suffix="%" /></div>
        <FillBar class="mt-2" :value="h?.memory_percent" :warn="85" :bad="95" />
        <div class="mt-1.5 text-[11.5px] text-muted">{{ bytes(h?.memory_available_bytes) }} free of {{ bytes(h?.memory_total_bytes ?? memCap) }}</div>
      </div>
      <div class="card p-4">
        <div class="flex items-center gap-1.5 text-[12px] text-muted"><Gauge class="h-3.5 w-3.5" /> Load</div>
        <div class="mt-1 text-[24px] font-semibold"><CountUp :value="h?.load1" :digits="2" /></div>
        <div class="mt-2 font-mono text-[11.5px] text-muted">5m {{ h?.load5?.toFixed(2) ?? '—' }} · 15m {{ h?.load15?.toFixed(2) ?? '—' }}</div>
        <div class="mt-1 text-[11.5px] text-muted">up {{ duration(h?.uptime_seconds) }}</div>
      </div>
      <div class="card p-4">
        <div class="flex items-center gap-1.5 text-[12px] text-muted"><Container class="h-3.5 w-3.5" /> Pods</div>
        <div class="mt-1 text-[24px] font-semibold"><CountUp :value="podTotals.total" /></div>
        <div class="mt-2 text-[11.5px] text-muted">{{ podTotals.ready }} ready · {{ podTotals.restarts }} restarts</div>
        <div class="mt-1 text-[11.5px] text-muted">{{ namespaces.length }} namespaces · max {{ node?.capacity?.pods ?? '—' }}</div>
      </div>
      <div class="card p-4" :class="`tone-${upsTone}`">
        <div class="flex items-center gap-1.5 text-[12px] text-muted"><BatteryCharging class="h-3.5 w-3.5" /> UPS</div>
        <template v-if="h?.ups">
          <div class="mt-1 text-[24px] font-semibold" style="color: var(--tone)"><CountUp :value="h.ups.charge_percent" suffix="%" /></div>
          <FillBar class="mt-2" :value="h.ups.charge_percent" :tone="upsTone" />
          <div class="mt-1.5 text-[11.5px] text-muted">{{ !h.ups.up ? 'not reporting' : h.ups.on_battery ? 'ON BATTERY' : 'on mains' }} · load {{ pct(h.ups.load_percent) }} · {{ duration(h.ups.runtime_seconds) }} runtime</div>
        </template>
        <div v-else class="mt-2 text-[12px] text-muted">No UPS metrics</div>
      </div>
      <div class="card p-4" :class="node?.ready && !node?.problems?.length ? 'tone-ok' : 'tone-bad'">
        <div class="flex items-center gap-1.5 text-[12px] text-muted"><Server class="h-3.5 w-3.5" /> Node</div>
        <div class="mt-1 text-[24px] font-semibold" style="color: var(--tone)">{{ node ? (node.ready ? 'Ready' : 'Not ready') : '—' }}</div>
        <div class="mt-2 flex flex-wrap gap-1">
          <Badge v-for="c in (node?.conditions ?? []).filter((c: any) => c.type !== 'Ready')" :key="c.type" :tone="c.status === 'False' ? 'ok' : 'bad'" :label="c.type.replace('Pressure', '')" />
        </div>
      </div>
    </section>

    <!-- Charts -->
    <section class="grid gap-3 lg:grid-cols-2">
      <Panel title="CPU" :icon="Cpu" :sub="cpu.status.value === 'notConnected' ? 'sampled in this browser' : range">
        <div class="px-2 pt-3 pb-1"><TimeChart :series="cpu.series.value.length ? cpu.series.value : fallbackCpu" :unit="cpu.unit.value || '%'" :min="0" :height="200" /></div>
      </Panel>
      <Panel title="Memory" :icon="MemoryStick" :sub="mem.status.value === 'notConnected' ? 'sampled in this browser' : range">
        <div class="px-2 pt-3 pb-1"><TimeChart :series="mem.series.value.length ? mem.series.value : fallbackMem" :unit="mem.unit.value || '%'" :min="0" :height="200" :colors="['--accent-2', '--accent']" /></div>
      </Panel>
      <Panel title="Load average" :icon="Gauge" :status="load.status.value" :src="load.data.value?.source" :sub="range">
        <div class="px-2 pt-3 pb-1"><TimeChart :series="load.series.value" :unit="load.unit.value" :height="200" :colors="['--warn', '--accent', '--accent-2']" /></div>
      </Panel>
      <Panel title="Network" :icon="Network" :status="net.status.value" :src="net.data.value?.source" :sub="range">
        <div class="px-2 pt-3 pb-1"><TimeChart :series="net.series.value" :unit="net.unit.value || 'bytes/s'" :height="200" :colors="['--ok', '--info']" /></div>
      </Panel>
      <Panel title="Disk I/O" :icon="HardDrive" :status="disk.status.value" :src="disk.data.value?.source" :sub="range" class="lg:col-span-2">
        <div class="px-2 pt-3 pb-1"><TimeChart :series="disk.series.value" :unit="disk.unit.value || 'bytes/s'" :height="200" :colors="['--accent', '--warn', '--accent-2', '--ok']" /></div>
      </Panel>
    </section>

    <section class="grid gap-3 lg:grid-cols-3">
      <!-- Filesystems -->
      <Panel title="Filesystems" :icon="HardDrive" :status="host.status.value" :src="host.data.value?.source" class="lg:col-span-2">
        <div class="flex flex-col gap-4 p-4">
          <div v-for="f in h?.filesystems ?? []" :key="f.mount">
            <div class="mb-1.5 flex items-baseline gap-2">
              <span class="font-mono text-[13px] font-medium">{{ f.mount }}</span>
              <span class="text-[12px] text-muted">{{ bytes(f.size_bytes - f.avail_bytes) }} used of {{ bytes(f.size_bytes) }}</span>
              <span class="ml-auto text-[13px] font-semibold tnum" :class="`text-${level(f.used_percent, 80, 90)}`">{{ pct(f.used_percent) }}</span>
            </div>
            <FillBar :value="f.used_percent" :warn="80" :bad="90" :height="8" />
            <div class="mt-1 text-[11.5px] text-muted">{{ bytes(f.avail_bytes) }} free</div>
          </div>
        </div>
      </Panel>

      <!-- Hardware -->
      <Panel title="Hardware" :icon="ShieldCheck" :status="host.status.value">
        <div class="flex flex-col divide-y divide-line/60">
          <div v-for="r in h?.raid ?? []" :key="r.device" class="flex items-center gap-3 px-4 py-3">
            <Layers class="h-4 w-4 text-muted" />
            <div class="flex-1"><div class="text-[13px] font-medium">RAID {{ r.device }}</div><div class="text-[12px] text-muted">{{ r.disks_active ?? '?' }}/{{ r.disks_required }} disks active<span v-if="r.disks_failed"> · {{ r.disks_failed }} failed</span></div></div>
            <Badge :tone="r.disks_failed ? 'bad' : r.state === 'active' ? 'ok' : 'warn'" :label="r.state ?? '?'" dot />
          </div>
          <div v-if="!h?.raid?.length" class="px-4 py-3 text-[12.5px] text-muted">No md RAID metrics</div>
          <div class="flex items-center gap-3 px-4 py-3">
            <MemoryStick class="h-4 w-4 text-muted" />
            <div class="flex-1"><div class="text-[13px] font-medium">ECC memory</div><div class="text-[12px] text-muted">{{ h?.edac?.correctable ?? 0 }} corrected · {{ h?.edac?.uncorrectable ?? 0 }} uncorrected</div></div>
            <Badge :tone="h?.edac?.uncorrectable ? 'bad' : h?.edac?.correctable ? 'warn' : 'ok'" :label="h?.edac ? (h.edac.uncorrectable ? 'errors' : 'clean') : 'n/a'" dot />
          </div>
          <div class="flex items-center gap-3 px-4 py-3">
            <Zap class="h-4 w-4 text-muted" />
            <div class="flex-1"><div class="text-[13px] font-medium">Power</div><div class="text-[12px] text-muted">CyberPower UPS · {{ h?.ups ? `${pct(h.ups.load_percent)} load` : 'no data' }}</div></div>
            <Badge :tone="upsTone" :label="!h?.ups ? 'n/a' : h.ups.on_battery ? 'battery' : 'mains'" dot />
          </div>
        </div>
      </Panel>
    </section>

    <!-- Home network (UniFi) and Cloudflare DNS, read through the action service -->
    <section class="grid gap-3 lg:grid-cols-2">
      <NetworkPanel />
      <CloudflarePanel />
    </section>

    <!-- Cloudflare front door: what reaches the edge, what it stops and where it comes from -->
    <FrontDoorPanel />


    <section class="grid gap-3 lg:grid-cols-2">
      <!-- Top pods -->
      <Panel title="Top pods by memory" :icon="Container" :status="host.status.value">
        <div class="overflow-x-auto">
          <table class="tbl">
            <thead><tr><th>Pod</th><th class="text-right">CPU</th><th class="w-[40%]">Memory</th></tr></thead>
            <tbody>
              <tr v-for="p in host.data.value?.top_pods ?? []" :key="`${p.namespace}/${p.name}`">
                <td class="max-w-[260px]"><div class="truncate font-mono text-[12px]">{{ p.name }}</div><div class="text-[11px] text-muted">{{ p.namespace }}</div></td>
                <td class="text-right tnum">{{ cores(p.cpu_cores) }}</td>
                <td>
                  <div class="flex items-center gap-2">
                    <FillBar :value="(p.memory_bytes / (host.data.value.top_pods[0].memory_bytes || 1)) * 100" tone="accent" :height="5" />
                    <span class="w-16 shrink-0 text-right text-[12px] tnum">{{ bytes(p.memory_bytes) }}</span>
                  </div>
                </td>
              </tr>
            </tbody>
          </table>
          <EmptyState v-if="!host.data.value?.top_pods?.length" compact detail="No per-pod metrics yet." />
        </div>
      </Panel>

      <!-- Events -->
      <Panel title="Warning events" :icon="TriangleAlert" :status="workloads.status.value" :src="workloads.data.value?.sources?.events" :sub="events.length ? String(events.length) : null">
        <div class="max-h-[520px] divide-y divide-line/60 overflow-y-auto">
          <div v-for="(e, i) in events.slice(0, 40)" :key="i" class="px-4 py-2.5">
            <div class="flex flex-wrap items-center gap-2 text-[12.5px]">
              <Badge tone="warn" :label="e.reason" />
              <span class="font-mono text-[12px]">{{ e.namespace }}/{{ e.object }}</span>
              <span class="ml-auto text-[11.5px] text-muted">{{ ago(e.last_seen, now) }}<span v-if="e.count > 1"> · ×{{ e.count }}</span></span>
            </div>
            <div class="mt-1 text-[12px] break-words text-muted">{{ e.message }}</div>
          </div>
        </div>
        <EmptyState v-if="!events.length" compact title="No warnings" detail="Kubernetes reported no Warning events recently." />
      </Panel>
    </section>

    <Panel v-if="problemPods.length" title="Pods needing attention" :icon="TriangleAlert">
      <div class="overflow-x-auto">
        <table class="tbl">
          <thead><tr><th>Pod</th><th>Status</th><th>Ready</th><th class="text-right">Restarts</th><th>Age</th></tr></thead>
          <tbody>
            <tr v-for="p in problemPods" :key="p.uid">
              <td class="font-mono text-[12px]">{{ p.namespace }}/{{ p.name }}</td>
              <td><Badge :status="p.status" dot /></td>
              <td>{{ p.ready }}</td>
              <td class="text-right tnum">{{ p.restarts }}</td>
              <td class="text-muted">{{ duration(p.age_seconds) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </Panel>
  </div>
</template>
