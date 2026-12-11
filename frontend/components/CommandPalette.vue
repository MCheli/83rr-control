<script setup lang="ts">
import { Boxes, CornerDownLeft, ExternalLink, Moon, RefreshCw, Search, SquareTerminal } from '@lucide/vue'
import type { Component } from 'vue'

interface Item {
  id: string
  label: string
  hint?: string
  group: string
  icon: Component
  tone?: string
  run: () => void
}

const open = usePalette()
const router = useRouter()
const apps = useApi<any>('/api/apps')
const links = useApi<any>('/api/links', { interval: 300_000 })
const q = ref('')
const active = ref(0)
const input = ref<HTMLInputElement>()
const list = ref<HTMLDivElement>()

const items = computed<Item[]>(() => {
  const go = (to: string) => () => router.push(to)
  const out: Item[] = NAV.map((n) => ({ id: `nav:${n.to}`, label: n.label, hint: n.desc, group: 'Pages', icon: n.icon, run: go(n.to) }))
  // The Sessions section's own pages (its overview is the NAV entry above).
  for (const p of SESSION_PAGES.slice(1)) out.push({ id: `nav:${p.to}`, label: p.label, hint: p.desc, group: 'Pages', icon: SquareTerminal, run: go(p.to) })
  for (const a of apps.data.value?.apps ?? [])
    out.push({
      id: `app:${a.name}`,
      label: a.name,
      hint: `${a.health} · ${a.sync}${a.image_tags?.[0] ? ' · ' + a.image_tags[0] : ''}`,
      group: 'Apps',
      icon: Boxes,
      tone: worst(tone(a.health), tone(a.sync)),
      run: go(`/apps/${encodeURIComponent(a.name)}`),
    })
  for (const l of links.data.value?.links ?? [])
    out.push({ id: `link:${l.name}`, label: `Open ${l.name}`, hint: l.what, group: 'Links', icon: ExternalLink, run: () => window.open(l.url, '_blank', 'noopener') })
  out.push(
    { id: 'cmd:refresh', label: 'Refresh all data', group: 'Commands', icon: RefreshCw, run: () => refreshAll() },
    { id: 'cmd:theme', label: 'Toggle light / dark theme', group: 'Commands', icon: Moon, run: () => toggleTheme() },
  )
  return out
})

const results = computed(() => {
  const scored = items.value
    .map((it) => ({ it, s: fuzzy(q.value, `${it.label} ${it.group === 'Apps' ? '' : it.hint ?? ''}`) }))
    .filter((x) => x.s != null)
  if (q.value) scored.sort((a, b) => a.s! - b.s!)
  return scored.map((x) => x.it).slice(0, q.value ? 30 : 60)
})
const grouped = computed(() => {
  const g: { name: string; items: { it: Item; i: number }[] }[] = []
  results.value.forEach((it, i) => {
    let grp = g.find((x) => x.name === it.group)
    if (!grp) g.push((grp = { name: it.group, items: [] }))
    grp.items.push({ it, i })
  })
  return g
})

watch(open, (o) => {
  if (o) {
    q.value = ''
    active.value = 0
    nextTick(() => input.value?.focus())
  }
})
watch(q, () => (active.value = 0))

function choose(it?: Item) {
  if (!it) return
  open.value = false
  it.run()
}
function onKey(e: KeyboardEvent) {
  if (e.key === 'ArrowDown') {
    e.preventDefault()
    active.value = Math.min(results.value.length - 1, active.value + 1)
  } else if (e.key === 'ArrowUp') {
    e.preventDefault()
    active.value = Math.max(0, active.value - 1)
  } else if (e.key === 'Enter') {
    e.preventDefault()
    choose(results.value[active.value])
  } else if (e.key === 'Escape') open.value = false
  nextTick(() => list.value?.querySelector('[data-active="true"]')?.scrollIntoView({ block: 'nearest' }))
}
</script>

<template>
  <Teleport to="body">
    <Transition name="fade">
      <div v-if="open" class="fixed inset-0 z-50 bg-black/55 backdrop-blur-sm" @click="open = false" />
    </Transition>
    <Transition name="pop">
      <div v-if="open" class="fixed inset-x-3 top-[max(12vh,calc(env(safe-area-inset-top)+8px))] z-50 mx-auto max-w-xl overflow-hidden rounded-2xl border border-line-2 bg-surface shadow-2xl" role="dialog" aria-label="Command palette">
        <div class="flex items-center gap-3 border-b border-line px-4">
          <Search class="h-4 w-4 text-muted" />
          <input ref="input" v-model="q" class="h-12 flex-1 bg-transparent text-[14.5px] outline-none placeholder:text-muted" placeholder="Jump to a page, app or link…" @keydown="onKey" />
          <span class="kbd">esc</span>
        </div>
        <div ref="list" class="max-h-[56vh] overflow-y-auto p-2">
          <div v-for="g in grouped" :key="g.name" class="mb-1">
            <div class="px-2 pt-2 pb-1 text-[10.5px] font-semibold tracking-wider text-muted uppercase">{{ g.name }}</div>
            <button
              v-for="{ it, i } in g.items"
              :key="it.id"
              :data-active="i === active"
              class="flex w-full items-center gap-3 rounded-lg px-2.5 py-2 text-left text-[13.5px] transition-colors"
              :class="i === active ? 'bg-surface-3 text-fg' : 'text-fg-2'"
              @mousemove="active = i"
              @click="choose(it)"
            >
              <component :is="it.icon" class="h-4 w-4 shrink-0" :class="it.tone ? '' : 'text-muted'" :style="it.tone ? { color: `var(--${it.tone === 'muted' ? 'muted' : it.tone})` } : {}" />
              <span class="truncate" :class="it.group === 'Apps' ? 'font-mono text-[13px]' : ''">{{ it.label }}</span>
              <span v-if="it.hint" class="ml-auto truncate pl-3 text-[12px] text-muted">{{ it.hint }}</span>
              <CornerDownLeft v-if="i === active" class="h-3.5 w-3.5 shrink-0 text-muted" />
            </button>
          </div>
          <EmptyState v-if="!results.length" compact title="No matches" :detail="`Nothing matches “${q}”.`" />
        </div>
        <div class="flex items-center gap-3 border-t border-line px-4 py-2 text-[11px] text-muted">
          <span><span class="kbd">↑</span> <span class="kbd">↓</span> move</span>
          <span><span class="kbd">↵</span> open</span>
          <span class="ml-auto">{{ apps.data.value?.apps?.length ?? 0 }} apps · {{ NAV.length + SESSION_PAGES.length - 1 }} pages</span>
        </div>
      </div>
    </Transition>
  </Teleport>
</template>
