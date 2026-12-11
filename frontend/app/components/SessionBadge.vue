<script setup lang="ts">
const props = defineProps<{ row?: { state?: string } | null }>()
const b = computed(() => phaseBadge(props.row))
</script>

<template>
  <Badge :tone="b.tone">
    <span v-if="b.live" class="live-dot !h-1.5 !w-1.5" />
    <span v-else class="h-1.5 w-1.5 rounded-full" style="background: var(--tone)" />
    {{ b.label || row?.state }}
  </Badge>
</template>
