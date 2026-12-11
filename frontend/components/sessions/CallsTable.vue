<script setup lang="ts">
// The dispatcher's own recent calls to the Mac mini (its poller and everything Claude asked for).
defineProps<{ calls: { at: string; tool: string; source: string; ok: boolean; ms: number; error?: string | null }[]; compact?: boolean }>()
</script>

<template>
  <div class="overflow-x-auto">
    <table v-if="calls.length" class="tbl">
      <thead>
        <tr><th>When</th><th>Call</th><th v-if="!compact" class="hidden sm:table-cell">Asked by</th><th class="text-right">Time</th><th>Result</th></tr>
      </thead>
      <tbody>
        <tr v-for="(c, i) in calls" :key="`${c.at}-${i}`">
          <td class="text-[12px] whitespace-nowrap text-fg-2">{{ clockSec(c.at) }}</td>
          <td class="font-mono text-[12px]">{{ c.tool }}</td>
          <td v-if="!compact" class="hidden text-[12px] text-fg-2 sm:table-cell">{{ c.source }}</td>
          <td class="tnum text-right text-[12px] whitespace-nowrap">{{ c.ms }} ms</td>
          <td class="text-[12px]">
            <Badge v-if="c.ok" tone="ok" label="ok" />
            <span v-else class="flex flex-wrap items-center gap-1.5"><Badge tone="bad" label="failed" /><span class="break-words text-muted">{{ c.error }}</span></span>
          </td>
        </tr>
      </tbody>
    </table>
    <EmptyState v-else compact title="No calls yet" />
  </div>
</template>
