<script setup lang="ts">
// Card with a header, and the shared states every data panel needs: loading skeleton,
// "not connected yet" (endpoint missing or switched off), errors and stale-data notes.
import type { Component } from 'vue'
import type { ApiStatus, Src } from '~/composables/useApi'

const props = defineProps<{
  title?: string
  icon?: Component
  sub?: string | null
  status?: ApiStatus
  src?: Src | null
  error?: string | null
  rows?: number
  pad?: boolean
  notConnectedDetail?: string
}>()
const note = computed(() => sourceNote(props.src))
const unavailable = computed(() => props.src && !props.src.available)
</script>

<template>
  <section class="card flex min-w-0 flex-col">
    <header v-if="title || $slots.actions" class="card-h">
      <component :is="icon" v-if="icon" class="h-4 w-4 text-muted" />
      <span>{{ title }}</span>
      <span v-if="sub" class="truncate text-[12px] font-normal text-muted">{{ sub }}</span>
      <span class="ml-auto flex items-center gap-2"><slot name="actions" /></span>
    </header>
    <div v-if="status === 'loading'" class="flex flex-col gap-3 p-4">
      <div v-for="i in rows ?? 4" :key="i" class="skeleton h-4" :style="{ width: `${92 - ((i * 17) % 40)}%` }" />
    </div>
    <EmptyState
      v-else-if="status === 'notConnected'"
      kind="notConnected"
      :detail="notConnectedDetail ?? 'This data source is not available on the server yet. It will appear here by itself once it is.'"
      compact
    />
    <EmptyState v-else-if="status === 'error'" kind="error" :detail="error" compact />
    <template v-else>
      <div v-if="note" class="mx-4 mt-3 flex items-center gap-2 rounded-lg border px-3 py-2 text-[12px]" :class="unavailable ? 'tone-bad' : 'tone-warn'" style="border-color: color-mix(in srgb, var(--tone) 35%, transparent); background: color-mix(in srgb, var(--tone) 8%, transparent); color: var(--tone)">
        {{ note }}
      </div>
      <div class="min-w-0 flex-1" :class="pad ? 'p-4' : ''"><slot /></div>
    </template>
  </section>
</template>
