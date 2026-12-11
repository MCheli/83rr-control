<script setup lang="ts">
// Cloudflare DNS (through the action service's summary view): every record of each zone,
// whether it is proxied (orange cloud) or DNS-only, and whether it is one of the guarded
// records (connectors, apex, mail) that changes refuse without an explicit override.
import { Cloud, Lock } from '@lucide/vue'

const cf = useApi<any>('/api/cloudflare', { interval: 120_000 })
const zones = computed<any[]>(() => cf.data.value?.zones ?? [])
const filter = ref('')
const rows = computed(() =>
  zones.value.flatMap((z) =>
    (z.records ?? [])
      .filter((r: any) => !filter.value || `${r.name} ${r.type} ${r.content}`.toLowerCase().includes(filter.value.toLowerCase()))
      .map((r: any) => ({ ...r, zone: z.name })),
  ),
)
const counts = computed(() => {
  const all = zones.value.flatMap((z) => z.records ?? [])
  return { total: all.length, proxied: all.filter((r: any) => r.proxied).length }
})
</script>

<template>
  <Panel
    title="Cloudflare DNS"
    :icon="Cloud"
    :status="cf.status.value"
    :src="cf.data.value?.source"
    :sub="counts.total ? `${zones.map((z) => z.name).join(', ')} · ${counts.total} records · ${counts.proxied} proxied` : null"
    not-connected-detail="The action service has no Cloudflare API token yet."
  >
    <template #actions>
      <input v-model="filter" type="search" placeholder="Filter" class="input h-7 w-32 text-[12px]" aria-label="Filter DNS records" />
    </template>
    <div class="max-h-[520px] overflow-auto">
      <table class="tbl">
        <thead><tr><th>Name</th><th>Type</th><th>Content</th><th>Proxy</th></tr></thead>
        <tbody>
          <tr v-for="r in rows" :key="`${r.zone}/${r.name}/${r.type}/${r.content}`">
            <td class="max-w-[240px]">
              <div class="flex items-center gap-1.5 truncate font-mono text-[12px]">
                <Lock v-if="r.protected" class="h-3 w-3 shrink-0 text-muted" aria-label="guarded record" />
                <span class="truncate">{{ r.name }}</span>
              </div>
            </td>
            <td class="text-[12px]">{{ r.type }}</td>
            <td class="max-w-[220px] truncate font-mono text-[11.5px] text-muted">{{ r.content }}</td>
            <td>
              <Badge v-if="['A', 'AAAA', 'CNAME'].includes(r.type)" :tone="r.proxied ? 'warn' : 'muted'" :label="r.proxied ? 'proxied' : 'DNS only'" />
            </td>
          </tr>
        </tbody>
      </table>
      <EmptyState v-if="!rows.length" compact :detail="filter ? 'No record matches.' : 'No DNS records.'" />
    </div>
  </Panel>
</template>
