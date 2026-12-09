<script setup lang="ts">
// "New version available": shown when a newer build is live but the page had something open
// (plugins/update-check.client.ts); the reload then happens by itself at the next safe moment.
import { RefreshCw } from '@lucide/vue'

const available = useState('update-available', () => false)
const reload = () => window.location.reload()
</script>

<template>
  <Transition name="pop">
    <div
      v-if="available"
      class="update-banner fixed inset-x-0 z-[60] mx-auto flex w-max max-w-[calc(100vw-24px)] items-center gap-3 rounded-full border border-line-2 bg-surface py-1.5 pr-1.5 pl-4 text-[13px] shadow-2xl"
      role="status"
      data-update-banner
    >
      <span class="truncate">New version available</span>
      <button class="btn btn-primary min-h-[36px] rounded-full !px-3" @click="reload"><RefreshCw class="h-3.5 w-3.5" /> Refresh</button>
    </div>
  </Transition>
</template>

<style scoped>
.update-banner {
  top: max(12px, calc(env(safe-area-inset-top) + 8px));
}
</style>
