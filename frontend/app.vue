<script setup lang="ts">
// Shell: header, theme toggle and the tabs. The map is the home tab; the
// original status page lives on under "Overview".
type Tab = 'map' | 'overview'
const TABS: { key: Tab; label: string }[] = [
  { key: 'map', label: 'Map' },
  { key: 'overview', label: 'Overview' },
]

const tab = ref<Tab>('map')
const theme = ref<'auto' | 'light' | 'dark'>('auto')

function tabFromHash(): Tab {
  const h = window.location.hash.replace('#', '')
  return TABS.some((t) => t.key === h) ? (h as Tab) : 'map'
}

function setTab(t: Tab) {
  tab.value = t
  history.replaceState(null, '', t === 'map' ? window.location.pathname : `#${t}`)
}

function cycleTheme() {
  theme.value = theme.value === 'auto' ? 'dark' : theme.value === 'dark' ? 'light' : 'auto'
  applyTheme()
  try {
    localStorage.setItem('theme', theme.value)
  } catch {}
}

function applyTheme() {
  const el = document.documentElement
  if (theme.value === 'auto') el.removeAttribute('data-theme')
  else el.setAttribute('data-theme', theme.value)
}

function onHash() {
  tab.value = tabFromHash()
}

onMounted(() => {
  try {
    const saved = localStorage.getItem('theme')
    if (saved === 'light' || saved === 'dark') theme.value = saved
  } catch {}
  applyTheme()
  tab.value = tabFromHash()
  window.addEventListener('hashchange', onHash)
})
onBeforeUnmount(() => window.removeEventListener('hashchange', onHash))
</script>

<template>
  <div class="wrap" :class="{ wide: tab === 'map' }">
    <header class="top">
      <h1>83rr control</h1>
      <span class="sub">R630 · k3s · read-only</span>
      <nav class="tabs" role="tablist">
        <button
          v-for="t in TABS"
          :key="t.key"
          role="tab"
          :aria-selected="tab === t.key"
          :class="{ on: tab === t.key }"
          @click="setTab(t.key)"
        >
          {{ t.label }}
        </button>
      </nav>
      <span class="spacer" />
      <button
        class="theme-btn"
        @click="cycleTheme"
        :title="`Colour theme: ${theme === 'auto' ? 'follows your system setting' : theme}. Click to switch (auto → dark → light).`"
        :aria-label="`Colour theme: ${theme}. Click to switch.`"
      >
        <span aria-hidden="true">{{ theme === 'auto' ? '◐' : theme === 'dark' ? '☾' : '☀' }}</span>
        Theme: {{ theme }}
      </button>
    </header>

    <ClusterMap v-if="tab === 'map'" />
    <OverviewTab v-else />
  </div>
</template>
