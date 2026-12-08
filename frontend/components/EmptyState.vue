<script setup lang="ts">
import { PlugZap, Inbox, TriangleAlert } from '@lucide/vue'

const props = withDefaults(defineProps<{ kind?: 'notConnected' | 'empty' | 'error'; title?: string; detail?: string | null; compact?: boolean }>(), {
  kind: 'empty',
})
const icon = computed(() => (props.kind === 'notConnected' ? PlugZap : props.kind === 'error' ? TriangleAlert : Inbox))
const heading = computed(
  () => props.title ?? (props.kind === 'notConnected' ? 'Not connected yet' : props.kind === 'error' ? 'Could not load' : 'Nothing here'),
)
</script>

<template>
  <div class="flex flex-col items-center justify-center text-center" :class="compact ? 'gap-1 px-4 py-6' : 'gap-2 px-6 py-12'">
    <div
      class="grid place-items-center rounded-full border border-line-2 bg-surface-2"
      :class="[compact ? 'h-8 w-8' : 'h-11 w-11', kind === 'error' ? 'text-bad' : kind === 'notConnected' ? 'text-accent' : 'text-muted']"
    >
      <component :is="icon" :class="compact ? 'h-4 w-4' : 'h-5 w-5'" />
    </div>
    <div class="text-[13px] font-medium text-fg">{{ heading }}</div>
    <div v-if="detail || $slots.default" class="max-w-sm text-[12px] text-muted"><slot>{{ detail }}</slot></div>
  </div>
</template>
