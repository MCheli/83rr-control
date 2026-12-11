<script setup lang="ts">
const route = useRoute()
const name = computed(() => String(route.params.name ?? ''))
useHead({ title: () => `${name.value} · Sessions · 83rr control` })
</script>

<template>
  <SessionsShell :title="name">
    <SessionsDetail :key="name" :name="name" />
  </SessionsShell>
</template>
