<script setup lang="ts">
// The body is its own component (components/sessions/Overview.vue) so it mounts, and fetches, only
// once SessionsShell knows the owner is signed in.
useHead({ title: 'Sessions · 83rr control' })
</script>

<template>
  <SessionsShell title="Sessions" intro="Claude Code sessions on the Mac mini, started through the session bus: what's running, what's broken, and the path every request takes.">
    <SessionsOverview />
  </SessionsShell>
</template>
