<script setup lang="ts">
import { LogIn, LogOut, Menu, Moon, RefreshCw, Search, Smartphone, Sun, X } from '@lucide/vue'

const route = useRoute()
const theme = useTheme()
const { level, headline } = useHealth()
const { me, signedIn, authAvailable } = useAuth()
const loginHref = useLoginHref()
const palette = usePalette()
const now = useNow()
useSamples()

// /?kiosk=1: the map alone, no chrome (utils/mapView.ts).
const kiosk = computed(() => route.path === '/' && isKiosk(route.query.kiosk))

const drawer = ref(false)
const refreshing = ref(false)
const avatarMenu = ref(false)

const current = computed(() => NAV.find((n) => (n.to === '/' ? route.path === '/' : route.path.startsWith(n.to))))
// A detail page's name, or a sub-page's own crumb (definePageMeta({ crumb }), e.g. /sessions/checks).
const crumb = computed(() => (route.params.name ? String(route.params.name) : typeof route.meta.crumb === 'string' ? route.meta.crumb : null))
const updated = computed(() => {
  const t = lastUpdated()
  return t ? ago(new Date(t).toISOString(), now.value) : null
})

async function refresh() {
  refreshing.value = true
  await Promise.all([refreshAll(), new Promise((r) => setTimeout(r, 500))])
  refreshing.value = false
}

async function doSignOut() {
  avatarMenu.value = false
  await signOut()
  toast('info', 'Signed out')
}

watch(() => route.fullPath, () => (drawer.value = false))

function onKey(e: KeyboardEvent) {
  if (kiosk.value) return
  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
    e.preventDefault()
    palette.value = !palette.value
  } else if (e.key === '/' && !palette.value && !(e.target instanceof HTMLInputElement || e.target instanceof HTMLTextAreaElement)) {
    e.preventDefault()
    palette.value = true
  }
}
onMounted(() => window.addEventListener('keydown', onKey))
onBeforeUnmount(() => window.removeEventListener('keydown', onKey))

const statusTone = computed(() => level.value)
</script>

<template>
  <div v-if="kiosk" class="kiosk-page">
    <slot />
  </div>
  <div v-else class="relative min-h-dvh bg-bg">
    <!-- Paints the sidebar column down the whole page behind the fixed sidebar (long pages, full-page captures). -->
    <div class="pointer-events-none absolute inset-y-0 left-0 hidden w-60 border-r border-line bg-bg-2 lg:block" />
    <!-- Sidebar -->
    <aside
      class="app-sidebar fixed inset-y-0 left-0 z-40 flex w-60 flex-col border-r border-line bg-bg-2 transition-transform duration-200 lg:translate-x-0"
      :class="drawer ? 'translate-x-0' : '-translate-x-full'"
    >
      <div class="flex h-14 items-center gap-2.5 border-b border-line px-4">
        <div class="grid h-7 w-7 place-items-center rounded-lg text-white shadow-lg" style="background: linear-gradient(135deg, var(--accent), var(--accent-2))">
          <svg viewBox="0 0 16 16" class="h-4 w-4"><path d="M4 11V5h2l2 3 2-3h2v6" stroke="currentColor" fill="none" stroke-width="1.6" /></svg>
        </div>
        <div class="leading-tight">
          <div class="text-[13.5px] font-semibold tracking-tight">83rr control</div>
          <div class="font-mono text-[10.5px] text-muted">r630 · k3s · argo cd</div>
        </div>
        <button class="tap ml-auto rounded-md p-1 text-muted hover:text-fg lg:hidden" aria-label="Close menu" @click="drawer = false"><X class="h-4 w-4" /></button>
      </div>

      <button class="mx-3 mt-3 flex items-center gap-2 rounded-lg border border-line bg-surface px-2.5 py-1.5 text-[12.5px] text-muted transition hover:border-line-2 hover:text-fg" @click="palette = true">
        <Search class="h-3.5 w-3.5" />
        <span>Jump to…</span>
        <span class="ml-auto flex items-center gap-0.5"><span class="kbd">⌘</span><span class="kbd">K</span></span>
      </button>

      <nav class="flex-1 overflow-y-auto px-3 py-3">
        <!-- Phones only (the drawer): the summary the Home Screen app opens on. -->
        <NuxtLink
          to="/mobile"
          class="mb-4 flex items-center gap-2.5 rounded-lg px-2 py-2.5 text-[13px] text-fg-2 transition hover:bg-surface-2 hover:text-fg lg:hidden"
          :class="route.path === '/mobile' ? 'bg-surface-2 !text-fg' : ''"
        >
          <Smartphone class="h-4 w-4" :class="route.path === '/mobile' ? 'text-accent' : 'text-muted'" />
          Phone summary
        </NuxtLink>
        <div v-for="g in NAV_GROUPS" :key="g" class="mb-4">
          <div class="px-2 pb-1.5 text-[10.5px] font-semibold tracking-wider text-muted uppercase">{{ g }}</div>
          <NuxtLink
            v-for="n in NAV.filter((x) => x.group === g)"
            :key="n.to"
            :to="n.to"
            class="group relative flex items-center gap-2.5 rounded-lg px-2 py-1.5 text-[13px] text-fg-2 transition hover:bg-surface-2 hover:text-fg"
            :class="current?.to === n.to ? 'bg-surface-2 !text-fg' : ''"
          >
            <span v-if="current?.to === n.to" class="absolute top-1.5 bottom-1.5 left-0 w-0.5 rounded-full bg-accent" />
            <component :is="n.icon" class="h-4 w-4" :class="current?.to === n.to ? 'text-accent' : 'text-muted group-hover:text-fg-2'" />
            {{ n.label }}
          </NuxtLink>
        </div>
      </nav>

      <div class="border-t border-line px-4 py-3 text-[11.5px] text-muted">
        <div class="flex items-center gap-2"><span class="live-dot tone-ok" /> Live · refreshes every 30 s</div>
        <div v-if="updated" class="mt-0.5 pl-4">updated {{ updated }}</div>
      </div>
    </aside>
    <Transition name="fade">
      <div v-if="drawer" class="fixed inset-0 z-30 bg-black/50 backdrop-blur-sm lg:hidden" @click="drawer = false" />
    </Transition>

    <!-- Main column -->
    <div class="lg:pl-60">
      <header class="app-topbar sticky top-0 z-20 flex h-14 items-center gap-2 border-b border-line bg-bg/80 px-4 backdrop-blur-md sm:gap-3 sm:px-6">
        <button class="tap -ml-1 rounded-md p-1.5 text-muted hover:text-fg lg:hidden" aria-label="Open menu" @click="drawer = true"><Menu class="h-5 w-5" /></button>
        <div class="flex min-w-0 items-center gap-1.5 text-[13.5px]">
          <NuxtLink v-if="crumb" :to="current?.to ?? '/'" class="text-muted hover:text-fg">{{ current?.label }}</NuxtLink>
          <span v-if="crumb" class="text-muted">/</span>
          <span class="truncate font-semibold">{{ crumb ?? current?.label ?? (route.path === '/mobile' ? 'Summary' : '83rr control') }}</span>
        </div>

        <NuxtLink
          to="/overview"
          class="ml-1 hidden items-center gap-2 rounded-full border px-3 py-1 text-[12px] font-medium transition hover:brightness-125 sm:flex"
          :class="`tone-${statusTone}`"
          style="border-color: color-mix(in srgb, var(--tone) 35%, transparent); background: color-mix(in srgb, var(--tone) 10%, transparent); color: var(--tone)"
        >
          <span class="live-dot" />
          <span class="max-w-[280px] truncate">{{ headline }}</span>
        </NuxtLink>

        <div class="ml-auto flex items-center gap-1.5">
          <button class="btn !px-2 sm:!px-3" title="Search (⌘K)" @click="palette = true">
            <Search class="h-3.5 w-3.5" /><span class="hidden text-muted md:inline">Search</span><span class="kbd hidden md:inline">⌘K</span>
          </button>
          <button class="btn !px-2" title="Refresh now" @click="refresh"><RefreshCw class="h-3.5 w-3.5" :class="refreshing ? 'animate-spin' : ''" /></button>
          <button class="btn !px-2" :title="theme === 'dark' ? 'Light theme' : 'Dark theme'" @click="toggleTheme">
            <Sun v-if="theme === 'dark'" class="h-3.5 w-3.5" /><Moon v-else class="h-3.5 w-3.5" />
          </button>

          <div v-if="signedIn" class="relative">
            <button class="flex items-center gap-2 rounded-full border border-line-2 p-0.5 pr-2 transition hover:border-muted" @click="avatarMenu = !avatarMenu">
              <img v-if="me?.picture" :src="me.picture" alt="" class="h-7 w-7 rounded-full" referrerpolicy="no-referrer" />
              <span v-else class="grid h-7 w-7 place-items-center rounded-full bg-accent text-[12px] font-semibold text-white">{{ (me?.name || me?.email || '?').charAt(0).toUpperCase() }}</span>
              <span class="hidden text-[12.5px] md:inline">{{ me?.name?.split(' ')[0] ?? me?.email }}</span>
            </button>
            <Transition name="pop">
              <div v-if="avatarMenu" class="card absolute right-0 z-50 mt-2 w-60 overflow-hidden p-1" @mouseleave="avatarMenu = false">
                <div class="px-3 py-2">
                  <div class="text-[13px] font-medium">{{ me?.name }}</div>
                  <div class="truncate text-[12px] text-muted">{{ me?.email }}</div>
                </div>
                <NuxtLink to="/activity" class="block rounded-md px-3 py-1.5 text-[13px] hover:bg-surface-2" @click="avatarMenu = false">Audit log</NuxtLink>
                <button class="flex w-full items-center gap-2 rounded-md px-3 py-1.5 text-left text-[13px] text-bad hover:bg-surface-2" @click="doSignOut"><LogOut class="h-3.5 w-3.5" /> Sign out</button>
              </div>
            </Transition>
          </div>
          <a v-else-if="authAvailable" :href="loginHref" class="btn btn-primary"><LogIn class="h-3.5 w-3.5" /><span class="hidden sm:inline">Sign in with Google</span></a>
          <span v-else class="btn hidden cursor-default opacity-60 xl:inline-flex" title="Sign-in is not configured on the server: the console is read-only"><LogIn class="h-3.5 w-3.5" /> Read-only</span>
        </div>
      </header>

      <!-- Mobile status strip -->
      <NuxtLink v-if="route.path !== '/mobile'" to="/overview" class="flex items-center gap-2 border-b border-line px-4 py-2 text-[12px] sm:hidden" :class="`tone-${statusTone}`" style="color: var(--tone)">
        <span class="live-dot" /><span class="truncate">{{ headline }}</span>
      </NuxtLink>

      <main class="app-main mx-auto w-full max-w-[1480px] px-4 py-5 sm:px-6 sm:py-6">
        <slot />
      </main>
    </div>

    <CommandPalette />
    <ActionConfirm />
    <Toasts />
  </div>
</template>

<style scoped>
.kiosk-page {
  position: fixed;
  inset: 0;
  overflow: hidden;
  background: #020507;
}
</style>
