<script setup lang="ts">
import { CircleCheck, CircleX, Info, TriangleAlert, X } from '@lucide/vue'

const toasts = useToasts()
const icons = { ok: CircleCheck, bad: CircleX, warn: TriangleAlert, info: Info }
</script>

<template>
  <Teleport to="body">
    <div class="pointer-events-none fixed right-[max(1rem,env(safe-area-inset-right))] bottom-[max(1rem,env(safe-area-inset-bottom))] z-[60] flex w-[min(380px,calc(100vw-2rem))] flex-col gap-2">
      <TransitionGroup name="toast">
        <div
          v-for="t in toasts"
          :key="t.id"
          class="card pointer-events-auto flex items-start gap-3 p-3.5"
          :class="`tone-${t.tone}`"
          style="border-color: color-mix(in srgb, var(--tone) 40%, var(--line))"
        >
          <component :is="icons[t.tone]" class="mt-0.5 h-4 w-4 shrink-0" style="color: var(--tone)" />
          <div class="min-w-0 flex-1">
            <div class="text-[13px] font-medium">{{ t.title }}</div>
            <div v-if="t.detail" class="mt-0.5 text-[12px] break-words text-muted">{{ t.detail }}</div>
          </div>
          <button class="text-muted hover:text-fg" aria-label="Dismiss" @click="dismissToast(t.id)"><X class="h-3.5 w-3.5" /></button>
        </div>
      </TransitionGroup>
    </div>
  </Teleport>
</template>
