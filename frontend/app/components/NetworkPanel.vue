<script setup lang="ts">
// Home network (UniFi, through the action service's summary view): gateway, WANs,
// device/client counts and the load on each access point. No client names on the page.
import { Router, Wifi } from '@lucide/vue'

const unifi = useApi<any>('/api/network', { interval: 60_000 })
const d = computed(() => unifi.data.value)
const gw = computed(() => d.value?.gateway)
const aps = computed<any[]>(() => d.value?.access_points ?? [])
const apMax = computed(() => Math.max(1, ...aps.value.map((a) => a.clients ?? 0)))
const offline = computed(() => {
  const by = d.value?.devices?.by_state ?? {}
  return Object.entries(by).filter(([k]) => k !== 'ONLINE').reduce((n, [, v]) => n + Number(v), 0)
})
function rate(bps?: number | null) {
  if (bps == null) return '—'
  const units = ['bit/s', 'kbit/s', 'Mbit/s', 'Gbit/s']
  let v = bps
  let i = 0
  while (v >= 1000 && i < units.length - 1) {
    v /= 1000
    i++
  }
  return `${v.toFixed(v < 10 && i ? 1 : 0)} ${units[i]}`
}
</script>

<template>
  <Panel
    title="Home network"
    :icon="Router"
    :status="unifi.status.value"
    :src="d?.source"
    :sub="d?.version ? `UniFi Network ${d.version}` : null"
    not-connected-detail="The action service has no UniFi API key yet."
  >
    <div class="grid grid-cols-2 gap-3 p-4 sm:grid-cols-4">
      <div>
        <div class="text-[11.5px] text-muted">Gateway</div>
        <div class="mt-0.5 flex items-center gap-1.5 text-[13px]">
          <Badge :tone="gw?.state === 'ONLINE' ? 'ok' : 'bad'" :label="gw?.state === 'ONLINE' ? 'online' : (gw?.state ?? 'unknown').toLowerCase()" dot />
        </div>
        <div class="mt-0.5 truncate text-[11.5px] text-muted">{{ gw?.model ?? '—' }}<span v-if="gw?.firmware"> · {{ gw.firmware }}</span></div>
      </div>
      <div>
        <div class="text-[11.5px] text-muted">Gateway load</div>
        <div class="mt-0.5 text-[13px] tnum">CPU {{ gw?.cpu_percent != null ? `${Math.round(gw.cpu_percent)} %` : '—' }}</div>
        <div class="text-[11.5px] text-muted tnum">memory {{ gw?.memory_percent != null ? `${Math.round(gw.memory_percent)} %` : '—' }} · up {{ gw?.uptime_seconds ? duration(gw.uptime_seconds) : '—' }}</div>
      </div>
      <div>
        <div class="text-[11.5px] text-muted">Devices</div>
        <div class="mt-0.5 text-[13px] tnum">{{ d?.devices?.total ?? '—' }}</div>
        <div class="text-[11.5px]" :class="offline ? 'text-bad' : 'text-muted'">{{ offline ? `${offline} not online` : 'all online' }}</div>
      </div>
      <div>
        <div class="text-[11.5px] text-muted">Clients</div>
        <div class="mt-0.5 text-[13px] tnum">{{ d?.clients?.total ?? '—' }}</div>
        <div class="text-[11.5px] text-muted tnum">{{ d?.clients?.wireless ?? 0 }} Wi-Fi · {{ d?.clients?.wired ?? 0 }} wired</div>
      </div>
    </div>
    <div v-if="gw?.uplink" class="flex flex-wrap gap-x-4 gap-y-1 border-t border-line/60 px-4 py-2.5 text-[12px] text-muted">
      <span>WAN{{ (d?.wans?.length ?? 0) > 1 ? 's' : '' }}: {{ (d?.wans ?? []).map((w: any) => w.name).join(', ') || '—' }}</span>
      <span class="tnum">down {{ rate(gw.uplink.rxRateBps) }}</span>
      <span class="tnum">up {{ rate(gw.uplink.txRateBps) }}</span>
    </div>
    <div v-else-if="d?.wans?.length" class="border-t border-line/60 px-4 py-2.5 text-[12px] text-muted">
      WANs: {{ d.wans.map((w: any) => w.name).join(', ') }}
    </div>
    <div v-if="aps.length" class="border-t border-line/60 px-4 py-3">
      <div class="mb-2 flex items-center gap-1.5 text-[11.5px] text-muted"><Wifi class="h-3.5 w-3.5" /> Access points</div>
      <div v-for="a in aps" :key="a.name" class="flex items-center gap-2 py-1 text-[12.5px]">
        <span class="w-36 shrink-0 truncate">{{ a.name }}</span>
        <FillBar :value="((a.clients ?? 0) / apMax) * 100" tone="accent" :height="5" />
        <span class="w-20 shrink-0 text-right tnum">{{ a.clients }} client{{ a.clients === 1 ? '' : 's' }}</span>
        <Badge v-if="a.state !== 'ONLINE'" tone="bad" :label="(a.state ?? 'offline').toLowerCase()" />
      </div>
    </div>
  </Panel>
</template>
