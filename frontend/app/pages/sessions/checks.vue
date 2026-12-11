<script setup lang="ts">
useHead({ title: 'Permission checks · Sessions · 83rr control' })
definePageMeta({ crumb: 'Permission checks' })
</script>

<template>
  <SessionsShell
    title="Permission checks"
    intro="Every few hours, and when you press the button, the server starts a short Claude Code session on the Mac mini in dontAsk mode, exactly the way real work runs. It tries each step once: red if the permission system refused it, amber if it ran but failed. Nothing it does changes anything outside its own throwaway worktree."
  >
    <SessionsChecks />
  </SessionsShell>
</template>
