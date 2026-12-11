<script setup lang="ts">
// Front door: everything from the internet reaches Cloudflare first. Last 24 hours of the
// zone: all requests vs. what Cloudflare blocked or challenged, why (the security product that
// acted), and where requests come from. Aggregates only, read through the action service's
// front_door view; until the token may read analytics the panel says which permission it needs.
import { ShieldCheck } from '@lucide/vue'
import { bars, countryName, flag, frontDoorUnavailable, share } from '~/utils/frontDoor'

const fd = useApi<any>('/api/cloudflare/front-door', { interval: 300_000 })
const d = computed(() => fd.data.value)
const ok = computed(() => d.value?.available === true)
const reasons = computed(() => bars<any>(d.value?.reasons ?? [], (r) => r.count))
const countries = computed(() => bars<any>(d.value?.countries ?? [], (c) => c.requests))
const passed = computed(() => (ok.value ? Math.max(0, (d.value.requests ?? 0) - (d.value.stopped ?? 0)) : 0))
</script>

<template>
  <Panel
    title="Front door"
    :icon="ShieldCheck"
    :status="fd.status.value"
    :src="d?.source"
    :sub="ok ? `${d.zone} · Cloudflare · last 24 hours` : d?.zone ? `${d.zone} · Cloudflare` : null"
    :not-connected-detail="frontDoorUnavailable(d)"
  >
    <div v-if="ok" class="flex flex-col gap-4 p-4">
      <!-- requests vs stopped -->
      <div class="grid grid-cols-3 gap-3">
        <div>
          <div class="text-[11.5px] text-muted">Requests</div>
          <div class="font-mono text-[20px] font-semibold">{{ num(d.requests) }}</div>
          <div class="text-[11.5px] text-muted">{{ share(d.cached_share) }} from cache</div>
        </div>
        <div>
          <div class="text-[11.5px] text-muted">Stopped by Cloudflare</div>
          <div class="font-mono text-[20px] font-semibold tone-warn" style="color: var(--tone)">{{ num(d.stopped) }}</div>
          <div class="text-[11.5px] text-muted">{{ share(d.stopped_share) }} blocked or challenged</div>
        </div>
        <div>
          <div class="text-[11.5px] text-muted">Reached the servers</div>
          <div class="font-mono text-[20px] font-semibold">{{ num(passed) }}</div>
          <div class="text-[11.5px] text-muted">{{ num(d.events) }} security events</div>
        </div>
      </div>
      <FillBar :value="(d.stopped_share ?? 0) * 100" tone="warn" :height="6" aria-label="share stopped" />

      <div class="grid gap-4 md:grid-cols-2">
        <!-- why -->
        <div class="min-w-0">
          <div class="mb-2 text-[12px] font-medium">Top block reasons</div>
          <div v-for="r in reasons" :key="r.label" class="mb-1.5">
            <div class="flex justify-between gap-2 text-[12px]">
              <span class="truncate">{{ r.label }}</span><span class="font-mono text-muted">{{ num(r.count) }}</span>
            </div>
            <FillBar :value="r.width" tone="warn" :height="4" />
          </div>
          <EmptyState v-if="!reasons.length" compact detail="Nothing blocked or challenged in the last 24 hours." />
        </div>
        <!-- where from -->
        <div class="min-w-0">
          <div class="mb-2 flex items-baseline justify-between text-[12px] font-medium">
            <span>Where requests come from</span><span class="font-normal text-muted">{{ d.country_count }} countries</span>
          </div>
          <div v-for="c in countries" :key="c.country" class="mb-1.5">
            <div class="flex justify-between gap-2 text-[12px]">
              <span class="truncate"><span aria-hidden="true">{{ flag(c.country) }}</span> {{ countryName(c.country) }}</span>
              <span class="font-mono text-muted">{{ num(c.requests) }}</span>
            </div>
            <FillBar :value="c.width" tone="info" :height="4" />
          </div>
          <EmptyState v-if="!countries.length" compact detail="No requests in the last 24 hours." />
        </div>
      </div>
      <div v-if="d.window_note" class="text-[11.5px] text-muted">{{ d.window_note }}</div>
    </div>
  </Panel>
</template>
