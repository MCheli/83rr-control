<script setup lang="ts">
import { ago, bytes, cores, duration, level, pct, tone, when } from '~/utils/format'

type Source = { available: boolean; stale: boolean; error: string | null }
const REFRESH_MS = 30_000

const summary = ref<any>(null)
const apps = ref<any>(null)
const deploys = ref<any>(null)
const alerts = ref<any>(null)
const host = ref<any>(null)
const workloads = ref<any>(null)
const links = ref<any>(null)
const fetchError = ref<string | null>(null)
const lastUpdated = ref<number | null>(null)
const now = ref(Date.now())
const expanded = ref<Set<string>>(new Set())
const theme = ref<'auto' | 'light' | 'dark'>('auto')

async function get(path: string) {
  const r = await fetch(path, { cache: 'no-store' })
  if (!r.ok) throw new Error(`${path}: HTTP ${r.status}`)
  return r.json()
}

async function refresh() {
  const targets: [string, Ref<any>][] = [
    ['/api/summary', summary],
    ['/api/apps', apps],
    ['/api/deploys', deploys],
    ['/api/alerts', alerts],
    ['/api/host', host],
    ['/api/workloads', workloads],
    ['/api/links', links],
  ]
  const results = await Promise.allSettled(targets.map(([p]) => get(p)))
  const failed: string[] = []
  results.forEach((r, i) => {
    if (r.status === 'fulfilled') targets[i][1].value = r.value
    else failed.push(targets[i][0])
  })
  fetchError.value = failed.length ? `Could not load ${failed.join(', ')}` : null
  lastUpdated.value = Date.now()
}

function toggle(name: string) {
  const s = new Set(expanded.value)
  s.has(name) ? s.delete(name) : s.add(name)
  expanded.value = s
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

let refreshTimer: ReturnType<typeof setInterval> | undefined
let clockTimer: ReturnType<typeof setInterval> | undefined
onMounted(() => {
  try {
    const saved = localStorage.getItem('theme')
    if (saved === 'light' || saved === 'dark') theme.value = saved
  } catch {}
  applyTheme()
  refresh()
  refreshTimer = setInterval(refresh, REFRESH_MS)
  clockTimer = setInterval(() => (now.value = Date.now()), 5_000)
})
onBeforeUnmount(() => {
  clearInterval(refreshTimer)
  clearInterval(clockTimer)
})

const s = computed(() => summary.value)
const appRows = computed(() => apps.value?.apps ?? [])
const hostData = computed(() => host.value?.host)
const node = computed(() => workloads.value?.nodes?.[0])
const events = computed(() => workloads.value?.events ?? [])
const recentAlerts = computed(() => (alerts.value?.alerts ?? []).slice(0, 40))

function sourceNote(src?: Source | null): string | null {
  if (!src) return null
  if (!src.available) return `Unavailable: ${src.error ?? 'unknown error'}`
  if (src.stale) return `Showing last good data: ${src.error ?? ''}`
  return null
}

function syncTone(n?: number) {
  return n ? 'warn' : 'ok'
}

function pickTone(...tones: string[]) {
  if (tones.includes('bad')) return 'bad'
  if (tones.includes('warn')) return 'warn'
  if (tones.includes('ok')) return 'ok'
  return 'muted'
}
</script>

<template>
  <div class="wrap">
    <header class="top">
      <h1>83rr control</h1>
      <span class="sub">R630 · k3s · read-only</span>
      <span class="spacer" />
      <span class="sub" v-if="lastUpdated">updated {{ ago(new Date(lastUpdated).toISOString(), now) }}</span>
      <button @click="refresh" title="Refresh now">Refresh</button>
      <button @click="cycleTheme" :title="`Theme: ${theme}`">{{ theme === 'auto' ? 'Auto' : theme === 'dark' ? 'Dark' : 'Light' }}</button>
    </header>

    <div v-if="fetchError" class="panel"><div class="banner bad">{{ fetchError }}</div></div>

    <!-- Summary tiles -->
    <section class="tiles" v-if="s">
      <div class="tile" :class="s.apps.available ? syncTone(s.apps.out_of_sync) : 'muted'">
        <div class="label">Apps synced</div>
        <div class="value">{{ s.apps.available ? `${s.apps.synced}/${s.apps.total}` : '—' }}</div>
        <div class="detail">{{ s.apps.out_of_sync }} out of sync</div>
      </div>
      <div class="tile" :class="!s.apps.available ? 'muted' : s.apps.degraded ? 'bad' : s.apps.progressing ? 'warn' : 'ok'">
        <div class="label">Apps healthy</div>
        <div class="value">{{ s.apps.available ? `${s.apps.healthy}/${s.apps.total}` : '—' }}</div>
        <div class="detail">{{ s.apps.degraded }} degraded · {{ s.apps.progressing }} progressing</div>
      </div>
      <div class="tile" :class="!s.alerts.available ? 'muted' : s.alerts.high_24h ? 'bad' : s.alerts.last_24h ? 'warn' : 'ok'">
        <div class="label">Alerts 24h</div>
        <div class="value">{{ s.alerts.available ? s.alerts.last_24h : '—' }}</div>
        <div class="detail">{{ s.alerts.available ? `${s.alerts.high_24h} high priority` : 'not connected' }}</div>
      </div>
      <div class="tile" :class="!s.pods.available ? 'muted' : s.pods.restarting ? 'bad' : s.pods.not_ready ? 'warn' : 'ok'">
        <div class="label">Pods restarting</div>
        <div class="value">{{ s.pods.available ? s.pods.restarting : '—' }}</div>
        <div class="detail">{{ s.pods.not_ready }} not ready · {{ s.pods.total }} pods</div>
      </div>
      <div class="tile" :class="level(s.host.cpu_percent)">
        <div class="label">Node CPU</div>
        <div class="value">{{ pct(s.host.cpu_percent) }}</div>
        <div class="detail">load {{ hostData?.load1?.toFixed(1) ?? '—' }} / {{ hostData?.cpu_count ?? '—' }} threads</div>
      </div>
      <div class="tile" :class="level(s.host.memory_percent, 85, 95)">
        <div class="label">Node memory</div>
        <div class="value">{{ pct(s.host.memory_percent) }}</div>
        <div class="detail">{{ bytes(hostData?.memory_available_bytes) }} free</div>
      </div>
      <div class="tile" :class="level(s.host.disk_max_percent, 80, 90)">
        <div class="label">Fullest disk</div>
        <div class="value">{{ pct(s.host.disk_max_percent) }}</div>
        <div class="detail">{{ s.host.disk_max_mount ?? '—' }}</div>
      </div>
    </section>

    <!-- Apps -->
    <section class="panel">
      <h2>Apps <span class="count" v-if="apps">{{ appRows.length }} Argo CD applications</span></h2>
      <div v-if="sourceNote(apps?.source)" class="banner">{{ sourceNote(apps?.source) }}</div>
      <div class="scroll">
        <table>
          <thead>
            <tr>
              <th>Name</th>
              <th>Sync</th>
              <th>Health</th>
              <th class="hide-sm">Image</th>
              <th>Last deployed</th>
              <th class="num">Pods</th>
              <th class="num">Restarts</th>
            </tr>
          </thead>
          <tbody>
            <template v-for="a in appRows" :key="a.name">
              <tr class="row" @click="toggle(a.name)">
                <td><span class="muted">{{ expanded.has(a.name) ? '▾' : '▸' }}</span> {{ a.name }}</td>
                <td><span class="pill" :class="tone(a.sync)">{{ a.sync }}</span></td>
                <td><span class="pill" :class="tone(a.health)">{{ a.health }}</span></td>
                <td class="hide-sm mono">{{ a.image_tags.slice(0, 2).join(', ') || '—' }}<span v-if="a.image_tags.length > 2" class="muted"> +{{ a.image_tags.length - 2 }}</span></td>
                <td :title="a.last_deployed">{{ ago(a.last_deployed, now) }}</td>
                <td class="num">{{ a.pod_count == null ? '—' : `${a.pods_ready}/${a.pod_count}` }}</td>
                <td class="num"><span :class="a.restarts ? 'pill warn' : ''">{{ a.restarts ?? '—' }}</span></td>
              </tr>
              <tr v-if="expanded.has(a.name)" class="detail">
                <td colspan="7">
                  <div class="small muted" style="margin-bottom: 6px">
                    {{ a.path }} @ {{ a.target_revision }} · revision <code>{{ a.revision_short ?? '—' }}</code>
                    <span v-if="a.operation"> · last sync {{ a.operation.phase }} {{ ago(a.operation.finished_at, now) }}</span>
                    <span v-if="a.health_message"> · {{ a.health_message }}</span>
                  </div>
                  <div v-if="a.operation?.message && a.operation.phase !== 'Succeeded'" class="small" style="margin-bottom: 6px">{{ a.operation.message }}</div>
                  <div v-if="a.images.length" class="small mono muted" style="margin-bottom: 8px; overflow-wrap: anywhere">{{ a.images.join(' · ') }}</div>
                  <div class="scroll" v-if="a.pods?.length">
                    <table class="sub-table small">
                      <thead><tr><th>Pod</th><th>Status</th><th>Ready</th><th class="num">Restarts</th><th>Age</th><th class="num">CPU</th><th class="num">Memory</th><th>Owner</th></tr></thead>
                      <tbody>
                        <tr v-for="p in a.pods" :key="p.uid">
                          <td class="mono">{{ p.name }}</td>
                          <td><span class="pill" :class="tone(p.status)">{{ p.status }}</span></td>
                          <td>{{ p.ready }}</td>
                          <td class="num">{{ p.restarts }}<span v-if="p.last_restart" class="muted"> ({{ ago(p.last_restart, now) }})</span></td>
                          <td>{{ duration(p.age_seconds) }}</td>
                          <td class="num">{{ cores(p.cpu_cores) }}</td>
                          <td class="num">{{ bytes(p.memory_bytes) }}</td>
                          <td class="muted">{{ p.owner }}</td>
                        </tr>
                      </tbody>
                    </table>
                  </div>
                  <div v-else class="small muted">No pods.</div>
                  <div v-if="a.history.length" style="margin-top: 10px">
                    <div class="small muted" style="margin-bottom: 4px">Deploy history</div>
                    <table class="sub-table small">
                      <tbody>
                        <tr v-for="h in a.history" :key="h.id">
                          <td>{{ when(h.deployed_at) }}</td>
                          <td class="mono">{{ h.revision_short }}</td>
                          <td class="mono muted" style="white-space: normal; overflow-wrap: anywhere">{{ h.images.join(', ') }}</td>
                          <td class="muted">{{ h.initiated_by ?? '' }}</td>
                        </tr>
                      </tbody>
                    </table>
                  </div>
                </td>
              </tr>
            </template>
          </tbody>
        </table>
      </div>
      <div v-if="apps && !appRows.length" class="empty">No applications.</div>
    </section>

    <div class="grid2">
      <!-- Deploy timeline -->
      <section class="panel">
        <h2>Deploys <span class="count" v-if="deploys">{{ deploys.deploys.length }} newest first</span></h2>
        <div v-if="sourceNote(deploys?.source)" class="banner">{{ sourceNote(deploys?.source) }}</div>
        <ul class="timeline" v-if="deploys?.deploys?.length">
          <li v-for="d in deploys.deploys" :key="`${d.app}-${d.id}`">
            <span class="t" :title="d.deployed_at">{{ when(d.deployed_at) }}</span>
            <span class="what">
              <strong>{{ d.app }}</strong>
              <code class="muted"> {{ d.revision_short }}</code>
              <span v-if="d.images.length" class="mono muted small"> · {{ d.images.map((i: string) => i.split('/').pop()).join(', ') }}</span>
              <span v-if="d.initiated_by" class="muted small"> · {{ d.initiated_by }}</span>
            </span>
          </li>
        </ul>
        <div v-else-if="deploys" class="empty">No deploy history.</div>
      </section>

      <!-- Alerts -->
      <section class="panel">
        <h2>Recent alerts <span class="count" v-if="alerts">ntfy · last {{ alerts.window }} · {{ alerts.alerts.length }}</span></h2>
        <div v-if="sourceNote(alerts?.source)" class="banner">{{ sourceNote(alerts?.source) }}</div>
        <div style="max-height: 460px; overflow-y: auto">
          <div v-for="al in recentAlerts" :key="al.id" class="alert" :class="`p${al.priority}`">
            <div class="head">
              <strong>{{ al.title || 'Alert' }}</strong>
              <span class="muted small" :title="al.time">{{ ago(al.time, now) }}</span>
              <span v-if="al.priority >= 4" class="pill bad">p{{ al.priority }}</span>
            </div>
            <div class="msg">{{ al.message }}</div>
          </div>
          <div v-if="alerts?.source?.available && !recentAlerts.length" class="empty">No alerts in the window.</div>
        </div>
      </section>
    </div>

    <!-- Host -->
    <section class="panel">
      <h2>Host <span class="count" v-if="node">{{ node.name }} · {{ node.kubelet_version }} · {{ node.os_image }}</span></h2>
      <div v-if="sourceNote(host?.source)" class="banner">{{ sourceNote(host?.source) }}</div>
      <div class="body" v-if="hostData">
        <div class="kv">
          <div><div class="k">CPU</div><div class="v">{{ pct(hostData.cpu_percent) }} of {{ hostData.cpu_count }} threads</div>
            <div class="bar" :class="level(hostData.cpu_percent)"><span :style="{ width: `${hostData.cpu_percent ?? 0}%` }" /></div></div>
          <div><div class="k">Memory</div><div class="v">{{ pct(hostData.memory_percent) }} of {{ bytes(hostData.memory_total_bytes) }}</div>
            <div class="bar" :class="level(hostData.memory_percent, 85, 95)"><span :style="{ width: `${hostData.memory_percent ?? 0}%` }" /></div></div>
          <div v-for="f in hostData.filesystems" :key="f.mount">
            <div class="k">Disk {{ f.mount }}</div>
            <div class="v">{{ pct(f.used_percent) }} · {{ bytes(f.avail_bytes) }} free</div>
            <div class="bar" :class="level(f.used_percent, 80, 90)"><span :style="{ width: `${f.used_percent ?? 0}%` }" /></div>
          </div>
          <div><div class="k">Load 1 / 5 / 15</div><div class="v">{{ hostData.load1?.toFixed(2) }} / {{ hostData.load5?.toFixed(2) }} / {{ hostData.load15?.toFixed(2) }}</div></div>
          <div><div class="k">Uptime</div><div class="v">{{ duration(hostData.uptime_seconds) }}</div></div>
          <div v-if="hostData.ups"><div class="k">UPS</div>
            <div class="v"><span class="pill" :class="!hostData.ups.up ? 'bad' : hostData.ups.on_battery ? 'bad' : 'ok'">{{ !hostData.ups.up ? 'down' : hostData.ups.on_battery ? 'on battery' : 'on mains' }}</span>
              {{ pct(hostData.ups.charge_percent) }} · load {{ pct(hostData.ups.load_percent) }} · {{ duration(hostData.ups.runtime_seconds) }}</div></div>
          <div v-else><div class="k">UPS</div><div class="v muted">no metrics</div></div>
          <div v-for="r in hostData.raid ?? []" :key="r.device"><div class="k">RAID {{ r.device }}</div>
            <div class="v"><span class="pill" :class="r.disks_failed ? 'bad' : r.state === 'active' ? 'ok' : 'warn'">{{ r.state ?? '?' }}</span>
              {{ r.disks_active ?? '?' }}/{{ r.disks_required }} disks<span v-if="r.disks_failed"> · {{ r.disks_failed }} failed</span></div></div>
          <div v-if="hostData.edac"><div class="k">ECC memory errors</div>
            <div class="v"><span :class="hostData.edac.uncorrectable ? 'pill bad' : ''">{{ hostData.edac.correctable ?? 0 }} corrected · {{ hostData.edac.uncorrectable ?? 0 }} uncorrected</span></div></div>
          <div v-if="node"><div class="k">Node conditions</div>
            <div class="v"><span class="pill" :class="node.ready && !node.problems.length ? 'ok' : 'bad'">{{ node.ready ? 'Ready' : 'Not ready' }}</span>
              <span v-for="p in node.problems" :key="p" class="pill bad" style="margin-left: 4px">{{ p }}</span>
              <span class="muted small"> {{ node.capacity.cpu }} CPU · {{ node.capacity.pods }} pods max</span></div></div>
        </div>
      </div>
      <div class="grid2" style="gap: 0">
        <div>
          <div class="body small muted" style="padding-bottom: 0">Top pods by memory</div>
          <div class="body" v-if="host?.top_pods?.length">
            <table class="sub-table small">
              <thead><tr><th>Pod</th><th class="num">CPU</th><th class="num">Memory</th></tr></thead>
              <tbody>
                <tr v-for="p in host.top_pods" :key="`${p.namespace}/${p.name}`">
                  <td class="mono" style="white-space: normal; overflow-wrap: anywhere">{{ p.namespace }}/{{ p.name }}</td>
                  <td class="num">{{ cores(p.cpu_cores) }}</td>
                  <td class="num">{{ bytes(p.memory_bytes) }}</td>
                </tr>
              </tbody>
            </table>
          </div>
          <div v-else class="empty">No per-pod metrics yet.</div>
        </div>
        <div>
          <div class="body small muted" style="padding-bottom: 0">Recent warning events</div>
          <div v-if="sourceNote(workloads?.sources?.events)" class="banner">{{ sourceNote(workloads?.sources?.events) }}</div>
          <div class="body" v-if="events.length" style="max-height: 420px; overflow-y: auto">
            <div v-for="(e, i) in events.slice(0, 25)" :key="i" class="small" style="padding: 5px 0; border-bottom: 1px solid var(--border)">
              <span class="pill warn">{{ e.reason }}</span>
              <span class="mono"> {{ e.namespace }}/{{ e.object }}</span>
              <span class="muted"> · {{ ago(e.last_seen, now) }}<span v-if="e.count > 1"> · ×{{ e.count }}</span></span>
              <div class="muted" style="overflow-wrap: anywhere">{{ e.message }}</div>
            </div>
          </div>
          <div v-else-if="workloads" class="empty">No warning events.</div>
        </div>
      </div>
    </section>

    <!-- Links -->
    <section class="panel">
      <h2>Links</h2>
      <div class="body links">
        <a v-for="l in links?.links ?? []" :key="l.name" :href="l.url" target="_blank" rel="noopener">
          <strong>{{ l.name }}</strong>
          <div class="d">{{ l.what }}</div>
        </a>
      </div>
    </section>

    <footer class="muted small" style="text-align: center; padding: 8px 0 24px">
      Read-only. Refreshes every 30 s; each source is cached about 20 s on the server.
    </footer>
  </div>
</template>
