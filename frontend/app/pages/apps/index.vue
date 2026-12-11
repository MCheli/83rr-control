<script setup lang="ts">
import { Boxes, LayoutGrid, List, Search, GitBranch, Container } from '@lucide/vue'

const route = useRoute()
const router = useRouter()
const now = useNow()
const apps = useApi<any>('/api/apps')
const { catalog } = useAuth()

const q = ref(String(route.query.q ?? ''))
const health = ref(String(route.query.health ?? ''))
const sync = ref(String(route.query.sync ?? ''))
const view = ref<'grid' | 'table'>(route.query.view === 'table' ? 'table' : 'grid')
const sort = ref<'name' | 'deployed' | 'restarts'>((route.query.sort as any) ?? 'name')

watch([q, health, sync, view, sort], () => {
  const query: Record<string, string> = {}
  if (q.value) query.q = q.value
  if (health.value) query.health = health.value
  if (sync.value) query.sync = sync.value
  if (view.value !== 'grid') query.view = view.value
  if (sort.value !== 'name') query.sort = sort.value
  router.replace({ query })
})

const all = computed<any[]>(() => apps.data.value?.apps ?? [])
const healthCounts = computed(() => countBy(all.value, (a) => a.health))
const syncCounts = computed(() => countBy(all.value, (a) => a.sync))

function countBy(list: any[], f: (a: any) => string) {
  const m: Record<string, number> = {}
  for (const a of list) m[f(a)] = (m[f(a)] ?? 0) + 1
  return m
}

const rows = computed(() => {
  const needle = q.value.toLowerCase().trim()
  let out = all.value.filter(
    (a) =>
      (!health.value || a.health === health.value) &&
      (!sync.value || a.sync === sync.value) &&
      (!needle || [a.name, a.namespace, ...(a.image_tags ?? []), ...(a.images ?? [])].some((x) => String(x ?? '').toLowerCase().includes(needle))),
  )
  if (sort.value === 'deployed') out = [...out].sort((a, b) => Date.parse(b.last_deployed ?? 0) - Date.parse(a.last_deployed ?? 0))
  else if (sort.value === 'restarts') out = [...out].sort((a, b) => (b.restarts ?? 0) - (a.restarts ?? 0))
  // Problems first, always.
  const rank = (a: any) => (tone(a.health) === 'bad' ? 0 : tone(a.health) === 'warn' || tone(a.sync) === 'warn' ? 1 : 2)
  return [...out].sort((a, b) => rank(a) - rank(b))
})

function appTone(a: any) {
  return worst(tone(a.health), tone(a.sync), a.restarts ? 'warn' : 'ok')
}
function pinned(a: any) {
  const e = catalog.value?.apps?.[a.name]
  return !!(e?.pinned ?? e?.autosync === false)
}
</script>

<template>
  <div class="flex flex-col gap-4">
    <div class="flex flex-wrap items-end gap-3">
      <div>
        <h1 class="text-[22px] font-semibold tracking-tight">Apps</h1>
        <p class="text-[13px] text-muted">Every Argo CD application synced from MCheli/homelab-k8s.</p>
      </div>
      <div class="ml-auto flex w-full flex-wrap items-center gap-2 sm:w-auto">
        <div class="relative w-full sm:w-auto">
          <Search class="pointer-events-none absolute top-1/2 left-2.5 h-3.5 w-3.5 -translate-y-1/2 text-muted" />
          <input v-model="q" class="input w-full pl-8 sm:w-56" placeholder="Filter by name, image…" />
        </div>
        <select v-model="sort" class="input">
          <option value="name">Sort: name</option>
          <option value="deployed">Sort: last deploy</option>
          <option value="restarts">Sort: restarts</option>
        </select>
        <div class="flex rounded-lg border border-line-2 p-0.5">
          <button class="tap rounded-md p-1.5" :class="view === 'grid' ? 'bg-surface-3 text-fg' : 'text-muted'" title="Grid" @click="view = 'grid'"><LayoutGrid class="h-3.5 w-3.5" /></button>
          <button class="tap rounded-md p-1.5" :class="view === 'table' ? 'bg-surface-3 text-fg' : 'text-muted'" title="Table" @click="view = 'table'"><List class="h-3.5 w-3.5" /></button>
        </div>
      </div>
    </div>

    <div class="flex flex-wrap items-center gap-1.5">
      <button class="chip" :class="!health && !sync ? 'chip-on' : ''" @click="(health = ''), (sync = '')">All <span class="text-muted tnum">{{ all.length }}</span></button>
      <span class="mx-1 h-4 w-px bg-line-2" />
      <button v-for="(n, k) in healthCounts" :key="`h${k}`" class="chip" :class="health === k ? 'chip-on' : ''" @click="health = health === k ? '' : String(k)">
        <span class="h-1.5 w-1.5 rounded-full" :class="`tone-${tone(String(k))}`" style="background: var(--tone)" />{{ k }} <span class="text-muted tnum">{{ n }}</span>
      </button>
      <span class="mx-1 h-4 w-px bg-line-2" />
      <button v-for="(n, k) in syncCounts" :key="`s${k}`" class="chip" :class="sync === k ? 'chip-on' : ''" @click="sync = sync === k ? '' : String(k)">
        <span class="h-1.5 w-1.5 rounded-full" :class="`tone-${tone(String(k))}`" style="background: var(--tone)" />{{ k }} <span class="text-muted tnum">{{ n }}</span>
      </button>
    </div>

    <Panel v-if="apps.status.value !== 'ok' || apps.data.value?.source?.available === false" :status="apps.status.value" :src="apps.data.value?.source" :error="apps.entry.value.error" :rows="8" />

    <!-- Grid -->
    <TransitionGroup v-if="view === 'grid'" tag="div" name="fade" class="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-3 2xl:grid-cols-4">
      <NuxtLink
        v-for="a in rows"
        :key="a.name"
        :to="`/apps/${a.name}`"
        class="card group relative flex flex-col gap-3 overflow-hidden p-4 transition hover:-translate-y-0.5 hover:border-line-2"
        :class="`tone-${appTone(a)}`"
      >
        <span class="absolute inset-y-0 left-0 w-0.5" style="background: var(--tone)" />
        <div class="flex items-center gap-2.5">
          <span class="grid h-8 w-8 shrink-0 place-items-center rounded-lg bg-surface-3" style="color: var(--tone)"><Boxes class="h-4 w-4" /></span>
          <div class="min-w-0">
            <div class="truncate font-medium">{{ a.name }}</div>
            <div class="truncate font-mono text-[11.5px] text-muted">{{ a.namespace }}</div>
          </div>
          <div class="ml-auto flex flex-col items-end gap-1">
            <Badge :status="a.health" dot />
          </div>
        </div>
        <div class="flex flex-wrap items-center gap-1.5">
          <Badge :status="a.sync" />
          <Badge v-if="pinned(a)" tone="warn" label="pinned" />
          <Badge v-if="a.restarts" tone="warn" :label="`${a.restarts} restarts`" />
        </div>
        <div class="grid grid-cols-3 gap-2 border-t border-line/60 pt-3 text-[12px]">
          <div class="min-w-0"><div class="text-muted">Image</div><div class="truncate font-mono text-[11.5px]" :title="a.images?.join('\n')">{{ a.image_tags?.[0] ?? '—' }}</div></div>
          <div><div class="text-muted">Deployed</div><div class="tnum" :title="a.last_deployed">{{ ago(a.last_deployed, now).replace(' ago', '') }}</div></div>
          <div><div class="text-muted">Pods</div><div class="tnum">{{ a.pod_count == null ? '—' : `${a.pods_ready}/${a.pod_count}` }}</div></div>
        </div>
      </NuxtLink>
    </TransitionGroup>

    <!-- Table -->
    <div v-else class="card overflow-x-auto">
      <table class="tbl">
        <thead>
          <tr><th>App</th><th>Health</th><th>Sync</th><th class="hidden md:table-cell">Image</th><th class="hidden sm:table-cell">Revision</th><th>Last deploy</th><th class="text-right">Pods</th><th class="text-right">Restarts</th></tr>
        </thead>
        <tbody>
          <tr v-for="a in rows" :key="a.name" class="cursor-pointer" @click="router.push(`/apps/${a.name}`)">
            <td><div class="font-medium">{{ a.name }}</div><div class="font-mono text-[11.5px] text-muted">{{ a.namespace }}</div></td>
            <td><Badge :status="a.health" dot /></td>
            <td><Badge :status="a.sync" /> <Badge v-if="pinned(a)" tone="warn" label="pinned" /></td>
            <td class="hidden max-w-[220px] truncate font-mono text-[12px] md:table-cell"><Container class="mr-1 inline h-3 w-3 text-muted" />{{ a.image_tags?.slice(0, 2).join(', ') || '—' }}</td>
            <td class="hidden font-mono text-[12px] text-muted sm:table-cell"><GitBranch class="mr-1 inline h-3 w-3" />{{ a.revision_short ?? '—' }}</td>
            <td class="text-muted" :title="a.last_deployed">{{ ago(a.last_deployed, now) }}</td>
            <td class="text-right tnum">{{ a.pod_count == null ? '—' : `${a.pods_ready}/${a.pod_count}` }}</td>
            <td class="text-right tnum"><span :class="a.restarts ? 'text-warn' : 'text-muted'">{{ a.restarts ?? '—' }}</span></td>
          </tr>
        </tbody>
      </table>
    </div>

    <EmptyState v-if="apps.status.value === 'ok' && !rows.length" title="No matching apps" detail="Clear the filters to see every application." />
  </div>
</template>
