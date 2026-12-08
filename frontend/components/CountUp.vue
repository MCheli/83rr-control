<script setup lang="ts">
// Animates from the previous value to the new one (ease-out, ~600 ms).
const props = withDefaults(defineProps<{ value: number | null | undefined; digits?: number; suffix?: string }>(), {
  digits: 0,
  suffix: '',
})
const shown = ref<number | null>(null)
let raf = 0
let settle: ReturnType<typeof setTimeout> | undefined

function animate(to: number) {
  cancelAnimationFrame(raf)
  clearTimeout(settle)
  const from = shown.value ?? 0
  const start = performance.now()
  const dur = 600
  // rAF pauses in background tabs: make sure the final value always lands.
  settle = setTimeout(() => {
    cancelAnimationFrame(raf)
    shown.value = to
  }, dur + 100)
  const step = (now: number) => {
    const k = Math.min(1, (now - start) / dur)
    const e = 1 - Math.pow(1 - k, 3)
    shown.value = from + (to - from) * e
    if (k < 1) raf = requestAnimationFrame(step)
  }
  raf = requestAnimationFrame(step)
}

watch(
  () => props.value,
  (v) => {
    if (v == null || !Number.isFinite(v)) shown.value = null
    else animate(v)
  },
  { immediate: true },
)
onBeforeUnmount(() => {
  cancelAnimationFrame(raf)
  clearTimeout(settle)
})
</script>

<template>
  <span class="tnum">{{ shown == null ? '—' : num(shown, digits) + suffix }}</span>
</template>
