<script setup lang="ts">
const props = withDefaults(defineProps<{ value?: number | null; warn?: number; bad?: number; tone?: string; height?: number }>(), {
  warn: 75,
  bad: 90,
  height: 6,
})
const t = computed(() => props.tone ?? level(props.value, props.warn, props.bad))
const w = ref(0)
onMounted(() => requestAnimationFrame(() => (w.value = Math.max(0, Math.min(100, props.value ?? 0)))))
watch(
  () => props.value,
  (v) => (w.value = Math.max(0, Math.min(100, v ?? 0))),
)
</script>

<template>
  <div class="w-full overflow-hidden rounded-full bg-surface-3" :style="{ height: `${height}px` }" :class="`tone-${t}`">
    <div class="h-full rounded-full transition-[width] duration-700 ease-out" :style="{ width: `${w}%`, background: 'linear-gradient(90deg, color-mix(in srgb, var(--tone) 70%, transparent), var(--tone))' }" />
  </div>
</template>
