<script setup lang="ts">
import { RANGES, type Range } from '~/composables/useMetrics'

const model = defineModel<Range>({ required: true })
defineProps<{ options?: Range[] }>()
</script>

<template>
  <div class="inline-flex rounded-lg border border-line-2 bg-surface-2 p-0.5 text-[11.5px] font-medium">
    <button
      v-for="r in options ?? RANGES"
      :key="r"
      class="tap rounded-md px-2 py-0.5 transition"
      :class="model === r ? 'bg-surface-3 text-fg shadow-sm' : 'text-muted hover:text-fg'"
      @click="model = r"
    >
      {{ r }}
    </button>
  </div>
</template>
