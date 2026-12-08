<script setup lang="ts">
// Count-per-day bar chart (CSS only). `days` are oldest → newest; each bar can stack tones.
import type { DayBar } from '~/utils/days'

const props = withDefaults(defineProps<{ days: DayBar[]; height?: number }>(), { height: 96 })
const max = computed(() => Math.max(1, ...props.days.map((d) => d.parts.reduce((s, p) => s + p.n, 0))))
const hover = ref<DayBar | null>(null)
</script>

<template>
  <div>
    <div class="flex items-end gap-[3px]" :style="{ height: `${height}px` }" @mouseleave="hover = null">
      <div v-for="d in days" :key="d.key" class="group flex h-full flex-1 flex-col-reverse" @mouseenter="hover = d">
        <div
          v-for="(p, i) in d.parts.filter((x) => x.n)"
          :key="i"
          class="w-full transition-all duration-500 first:rounded-b-[3px] last:rounded-t-[3px] group-hover:brightness-125"
          :class="`tone-${p.tone}`"
          :style="{ height: `${(p.n / max) * 100}%`, background: 'var(--tone)', opacity: 0.85 }"
        />
        <div v-if="!d.parts.some((x) => x.n)" class="h-[2px] w-full rounded bg-line-2" />
      </div>
    </div>
    <div class="mt-2 flex justify-between text-[11px] text-muted">
      <span>{{ days[0]?.label }}</span>
      <span v-if="hover" class="text-fg-2">{{ hover.label }}: {{ hover.parts.map((p) => p.n).reduce((a, b) => a + b, 0) }}</span>
      <span>{{ days[days.length - 1]?.label }}</span>
    </div>
  </div>
</template>
