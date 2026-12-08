<script setup lang="ts">
import type { Component } from 'vue'
import { NuxtLink } from '#components'

defineProps<{
  label: string
  value?: number | null
  text?: string | null
  digits?: number
  suffix?: string
  sub?: string | null
  tone?: string
  points?: [number, number][]
  min?: number
  max?: number
  icon?: Component
  to?: string
  loading?: boolean
}>()
</script>

<template>
  <component
    :is="to ? NuxtLink : 'div'"
    :to="to"
    class="card group relative flex flex-col overflow-hidden p-4 transition hover:border-line-2"
    :class="`tone-${tone ?? 'muted'}`"
  >
    <span class="absolute inset-x-0 top-0 h-px" style="background: linear-gradient(90deg, transparent, var(--tone), transparent); opacity: 0.6" />
    <div class="flex items-center gap-2 text-[12px] font-medium text-muted">
      <component :is="icon" v-if="icon" class="h-3.5 w-3.5" />
      <span>{{ label }}</span>
      <span class="ml-auto h-1.5 w-1.5 rounded-full" style="background: var(--tone)" />
    </div>
    <div v-if="loading" class="skeleton mt-3 h-7 w-20" />
    <div v-else class="mt-2 text-[26px] leading-none font-semibold tracking-tight text-fg">
      <template v-if="text != null">{{ text }}</template>
      <CountUp v-else :value="value" :digits="digits" :suffix="suffix" />
    </div>
    <div class="mt-1.5 min-h-[18px] truncate text-[12px] text-muted">{{ sub }}</div>
    <div class="-mx-4 -mb-4 mt-2">
      <Sparkline :points="points ?? []" :tone="tone === 'muted' || !tone ? 'accent' : tone" :min="min" :max="max" :height="34" />
    </div>
  </component>
</template>
