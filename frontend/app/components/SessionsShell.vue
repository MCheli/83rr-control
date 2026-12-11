<script setup lang="ts">
// The frame every Sessions page shares: heading, the section's tabs, the live headline and refresh.
// Signed out it shows only a sign-in card, and the page inside (which fetches) is never mounted.
import { Lock, LogIn, RefreshCw } from '@lucide/vue'

defineProps<{ title: string; intro?: string }>()

const route = useRoute()
const { signedIn, authKnown, authAvailable, meStatus, state, status } = useSessions()
const login = computed(() => sessionsLoginHref(route.fullPath))
const head = computed(() => sessionsHeadline(state.value))
const refreshing = ref(false)

async function refresh() {
  refreshing.value = true
  await Promise.all([refreshSessions(), new Promise((r) => setTimeout(r, 400))])
  refreshing.value = false
}
const active = (to: string) => (to === '/sessions' ? route.path === '/sessions' || !SESSION_PAGES.some((p) => p.to !== '/sessions' && route.path.startsWith(p.to)) : route.path.startsWith(to))
</script>

<template>
  <div class="flex flex-col gap-4">
    <div class="flex flex-wrap items-end gap-3">
      <div class="min-w-0">
        <h1 class="text-[22px] font-semibold tracking-tight">{{ title }}</h1>
        <p v-if="intro" class="max-w-3xl text-[13px] text-muted">{{ intro }}</p>
      </div>
      <!-- min-w-0 on both: on a phone this row wraps under the title and the headline truncates to the
           screen instead of pushing the page wider than it (which let iOS pan and zoom the whole page). -->
      <div v-if="signedIn" class="ml-auto flex min-w-0 max-w-full items-center gap-2">
        <NuxtLink
          to="/sessions"
          class="flex min-w-0 max-w-[360px] items-center gap-2 rounded-full border px-3 py-1 text-[12px] font-medium"
          :class="`tone-${status === 'error' && !state ? 'bad' : levelTone(head.level)}`"
          style="border-color: color-mix(in srgb, var(--tone) 35%, transparent); background: color-mix(in srgb, var(--tone) 10%, transparent); color: var(--tone)"
          :title="head.text"
        >
          <span class="live-dot" /><span class="truncate">{{ status === 'error' && !state ? "Can't reach session-dispatch" : head.text }}</span>
        </NuxtLink>
        <button class="btn !px-2" title="Ask the Mac mini again now" @click="refresh"><RefreshCw class="h-3.5 w-3.5" :class="refreshing ? 'animate-spin' : ''" /></button>
      </div>
    </div>

    <nav class="-mx-1 flex gap-1 overflow-x-auto px-1 pb-0.5" aria-label="Sessions pages">
      <NuxtLink
        v-for="p in SESSION_PAGES"
        :key="p.to"
        :to="p.to"
        class="chip shrink-0 whitespace-nowrap"
        :class="active(p.to) ? 'chip-on' : ''"
      >
        {{ p.label === 'Sessions' ? 'Overview' : p.label === 'How sessions work' ? 'How it works' : p.label }}
      </NuxtLink>
    </nav>

    <template v-if="!authKnown">
      <section class="card flex flex-col gap-3 p-4"><div v-for="i in 3" :key="i" class="skeleton h-4" :style="{ width: `${90 - i * 15}%` }" /></section>
    </template>
    <section v-else-if="!signedIn" class="card flex flex-wrap items-center gap-4 p-5" data-testid="sessions-signin">
      <span class="grid h-10 w-10 shrink-0 place-items-center rounded-full bg-surface-3 text-muted"><Lock class="h-5 w-5" /></span>
      <div class="min-w-0 flex-1">
        <div class="font-medium">Sign in to see sessions</div>
        <div class="text-[12.5px] text-muted">
          <template v-if="authAvailable">Session prompts, reports and logs are private, so this section is shown only to the signed-in owner. Nothing is loaded until you sign in.</template>
          <template v-else-if="meStatus === 'ok'">Sign-in is not configured on this server, so this section stays closed.</template>
          <template v-else>Google sign-in is not reachable on the server right now, so this section stays closed.</template>
        </div>
      </div>
      <a v-if="authAvailable" :href="login" class="btn btn-primary"><LogIn class="h-3.5 w-3.5" /> Sign in with Google</a>
    </section>
    <template v-else>
      <slot />
    </template>
  </div>
</template>
