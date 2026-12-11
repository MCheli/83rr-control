<script setup lang="ts">
// Tiny SVG sparkline: a line with a soft gradient fill. Points are [t, v].
const props = withDefaults(
  defineProps<{ points: [number, number][]; tone?: string; height?: number; min?: number; max?: number }>(),
  { tone: 'accent', height: 36 },
)
const W = 120
const id = `sp-${Math.random().toString(36).slice(2, 9)}`

const path = computed(() => {
  const pts = props.points.filter((p) => p[1] != null && Number.isFinite(p[1]))
  if (pts.length < 2) return null
  const t0 = pts[0][0]
  const t1 = pts[pts.length - 1][0]
  const vs = pts.map((p) => p[1])
  let lo = props.min ?? Math.min(...vs)
  let hi = props.max ?? Math.max(...vs)
  if (hi - lo < 1e-9) {
    hi += 1
    lo -= 1
  }
  const h = props.height
  const x = (t: number) => ((t - t0) / (t1 - t0 || 1)) * W
  const y = (v: number) => h - 2 - ((v - lo) / (hi - lo)) * (h - 4)
  const line = pts.map((p, i) => `${i ? 'L' : 'M'}${x(p[0]).toFixed(1)},${y(p[1]).toFixed(1)}`).join(' ')
  const last = pts[pts.length - 1]
  return { line, area: `${line} L${W},${h} L0,${h} Z`, cx: x(last[0]), cy: y(last[1]) }
})
</script>

<template>
  <svg :viewBox="`0 0 ${W} ${height}`" preserveAspectRatio="none" class="block w-full overflow-visible" :class="`tone-${tone}`" :style="{ height: `${height}px` }">
    <defs>
      <linearGradient :id="id" x1="0" y1="0" x2="0" y2="1">
        <stop offset="0" stop-color="var(--tone)" stop-opacity="0.35" />
        <stop offset="1" stop-color="var(--tone)" stop-opacity="0" />
      </linearGradient>
    </defs>
    <template v-if="path">
      <path :d="path.area" :fill="`url(#${id})`" />
      <path :d="path.line" fill="none" stroke="var(--tone)" stroke-width="1.6" vector-effect="non-scaling-stroke" stroke-linejoin="round" stroke-linecap="round" />
    </template>
    <line v-else x1="0" :y1="height - 2" :x2="W" :y2="height - 2" stroke="var(--line-2)" stroke-dasharray="3 4" vector-effect="non-scaling-stroke" />
  </svg>
</template>
