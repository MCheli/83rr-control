<script setup lang="ts">
// uPlot time-series chart that follows the theme and its container's width.
import uPlot from 'uplot'
import type { Series } from '~/composables/useMetrics'

const props = withDefaults(
  defineProps<{ series: Series[]; unit?: string; height?: number; min?: number; max?: number; colors?: string[]; fill?: boolean }>(),
  { unit: '', height: 220, fill: true },
)

const el = ref<HTMLDivElement>()
const theme = useTheme()
let plot: uPlot | null = null
let ro: ResizeObserver | null = null

function fmt(v: number | null | undefined): string {
  if (v == null) return '—'
  switch (props.unit) {
    case '%':
    case 'percent':
      return `${v.toFixed(v < 10 ? 1 : 0)}%`
    case 'bytes':
      return bytes(v)
    case 'bytes/s':
    case 'bytes_per_second':
    case 'B/s':
      return `${bytes(v)}/s`
    case 'cores':
      return cores(v)
    case 'ms':
      return `${v.toFixed(0)} ms`
    default:
      return Math.abs(v) >= 100 ? v.toFixed(0) : v.toFixed(2)
  }
}

function aligned(): uPlot.AlignedData {
  const ts = new Set<number>()
  for (const s of props.series) for (const p of s.points) ts.add(Math.round(p[0]))
  const xs = [...ts].sort((a, b) => a - b)
  const idx = new Map(xs.map((t, i) => [t, i]))
  const cols = props.series.map((s) => {
    const col: (number | null)[] = new Array(xs.length).fill(null)
    for (const [t, v] of s.points) col[idx.get(Math.round(t))!] = v == null ? null : Number(v)
    return col
  })
  return [xs, ...cols] as uPlot.AlignedData
}

function build() {
  if (!el.value) return
  plot?.destroy()
  const grid = cssVar('--line')
  const muted = cssVar('--muted')
  const palette = (props.colors ?? SERIES_VARS).map((c) => (c.startsWith('--') ? cssVar(c) : c))
  const opts: uPlot.Options = {
    width: el.value.clientWidth || 600,
    height: props.height,
    padding: [8, 8, 0, 0],
    cursor: { points: { size: 6 }, drag: { x: false, y: false } },
    legend: { show: props.series.length > 1, live: true },
    scales: { x: { time: true }, y: { range: (_u, lo, hi) => [props.min ?? Math.min(0, lo), props.max ?? (hi > 0 ? hi * 1.1 : 1)] } },
    axes: [
      { stroke: muted, grid: { stroke: grid, width: 1 }, ticks: { show: false }, font: '11px Inter Variable, sans-serif' },
      {
        stroke: muted,
        grid: { stroke: grid, width: 1 },
        ticks: { show: false },
        font: '11px Inter Variable, sans-serif',
        size: 56,
        values: (_u, vals) => vals.map((v) => fmt(v)),
      },
    ],
    series: [
      {},
      ...props.series.map((s, i) => {
        const c = palette[i % palette.length]
        return {
          label: s.name,
          stroke: c,
          width: 1.6,
          spanGaps: true,
          points: { show: false },
          value: (_u: uPlot, v: number | null) => fmt(v),
          fill: props.fill && props.series.length <= 3
            ? (u: uPlot) => {
                if (!Number.isFinite(u.bbox.top) || !Number.isFinite(u.bbox.height)) return c + '22'
                const g = u.ctx.createLinearGradient(0, u.bbox.top, 0, u.bbox.top + u.bbox.height)
                g.addColorStop(0, c + '55')
                g.addColorStop(1, c + '00')
                return g
              }
            : undefined,
        }
      }),
    ],
  }
  plot = new uPlot(opts, aligned(), el.value)
}

onMounted(() => {
  build()
  ro = new ResizeObserver(() => {
    if (plot && el.value) plot.setSize({ width: el.value.clientWidth, height: props.height })
  })
  if (el.value) ro.observe(el.value)
})
onBeforeUnmount(() => {
  ro?.disconnect()
  plot?.destroy()
})

watch(
  () => props.series.map((s) => s.name).join('|'),
  () => build(),
)
watch(
  () => props.series,
  () => (plot ? plot.setData(aligned()) : build()),
  { deep: true },
)
watch(theme, () => nextTick(build))
</script>

<template>
  <div ref="el" class="w-full" :style="{ minHeight: `${height}px` }" />
</template>
