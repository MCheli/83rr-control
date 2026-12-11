<script setup lang="ts">
const props = defineProps<{ tone?: string; label?: string | number | null; dot?: boolean; status?: string | null }>()
const t = computed(() => props.tone ?? tone(props.status ?? undefined))
</script>

<template>
  <span
    class="inline-flex items-center gap-1.5 rounded-full px-2 py-0.5 text-[11.5px] font-medium whitespace-nowrap"
    :class="`tone-${t}`"
    style="color: var(--tone); background: color-mix(in srgb, var(--tone) 13%, transparent); box-shadow: inset 0 0 0 1px color-mix(in srgb, var(--tone) 25%, transparent)"
  >
    <span v-if="dot" class="h-1.5 w-1.5 rounded-full" style="background: var(--tone)" />
    <slot>{{ label ?? status }}</slot>
  </span>
</template>
