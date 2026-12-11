<script setup lang="ts">
useHead({ title: 'Mac mini · Sessions · 83rr control' })
definePageMeta({ crumb: 'Mac mini' })
</script>

<template>
  <SessionsShell title="Mac mini" intro="What the Mac mini's gateway reports about itself, answered from its own files so it works even when session-bus is busy.">
    <SessionsMacMini />
  </SessionsShell>
</template>
