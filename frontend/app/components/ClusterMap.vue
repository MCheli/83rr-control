<script setup lang="ts">
import { ago, bytes, cores, duration, rate, when } from '~/utils/format'
import {
  FRESH,
  HEAT,
  NO_DATA,
  STATUS,
  cellCenter,
  hexPoints,
  makeScale,
  position,
  rampColor,
  spiral,
  valueAt,
  type Metric,
  type Scale,
} from '~/utils/honeycomb'
import { KIOSK_IDLE_MS, KIOSK_RELOAD_MS, VIEW_KEY, initialView, isKiosk, isPhone, viewQuery, type MapView } from '~/utils/mapView'
import { cycleSchedule, cycles, parseCycle, slotAt, tick, type CycleClock } from '~/utils/kioskCycle'
import { describeNamespace } from '~/utils/namespaceDescriptions'
import { countedRestarts } from '~/utils/map3d'
import { STATUS_3D, STATUS_ORDER, statusCounts } from '~/utils/map3dCity'
import { embedFromQuery, embedMessage, type EmbedState } from '~/utils/embed'

const REFRESH_MS = 12_000

const METRICS: { key: Metric; label: string; what: string }[] = [
  { key: 'memory', label: 'Memory', what: 'Memory in use right now (working set). Brighter = more memory.' },
  { key: 'cpu', label: 'CPU', what: 'CPU used over the last 2 minutes, in cores. Brighter = busier.' },
  { key: 'network', label: 'Network', what: 'Traffic in + out over the last 2 minutes. Brighter = more traffic.' },
  { key: 'health', label: 'Health', what: 'Green = running and ready, amber = starting or not ready, red = crashing or failed.' },
  { key: 'restarts', label: 'Restarts', what: 'How many times the pod’s containers have restarted, not counting the restart a node reboot caused. Brighter = more restarts.' },
  { key: 'deploy', label: 'Since deploy', what: 'Time since the running version was rolled out. Brighter = deployed more recently.' },
]

const data = ref<any>(null)
const fetchError = ref<string | null>(null)
const lastUpdated = ref<number | null>(null)
const lastGood = ref<number | null>(null)
const now = ref(Date.now())
const metric = ref<Metric>('memory')
const selectedUid = ref<string | null>(null)
const hover = ref<{ pod: any; x: number; y: number } | null>(null)
const stage = ref<HTMLElement | null>(null)
const narrow = ref(false)
// Under 901 px the details panel floats over the page (with a scrim) instead of taking a column.
const overlay = ref(false)
// 2D honeycomb (default) or 3D columns (components/ClusterMap3D.vue, loaded only when picked).
const view = ref<MapView>('2d')
const webgl = ref(false)
const phone = ref(false)
// 3D is offered on phones too; it draws fewer pixels there (see ClusterMap3D's `lite`).
const PHONE_3D = true
const canPick3d = computed(() => webgl.value && (PHONE_3D || !phone.value))
// Bare map: the 3D view alone on the screen, either as the kiosk page (/?view=3d&kiosk=1, the layout
// drops its chrome too) or after the 3D view's Full screen button (the Fullscreen API on .map-tab).
const kiosk = computed(() => isKiosk(route.query.kiosk))
const mapTab = ref<HTMLElement | null>(null)
const canFullscreen = ref(false)
const fullscreen = ref(false)
const bare = computed(() => kiosk.value || fullscreen.value)
function toggleFullscreen() {
  if (document.fullscreenElement) document.exitFullscreen?.().catch(() => {})
  else mapTab.value?.requestFullscreen?.().catch(() => {})
}
// Esc (the browser's own) or the button: either way this follows.
function onFullscreenChange() {
  fullscreen.value = !!mapTab.value && document.fullscreenElement === mapTab.value
  // A walkthrough started with the button is a full-screen thing: it ends with full screen.
  if (!fullscreen.value) walkButton.value = false
}

// Walkthrough (utils/walkthrough.ts): the camera goes through every building in turn, with the R630's CPU and
// memory on screen. &walk=1 on the URL (with &kiosk=1 for the screen by the server), or the 3D view's Walkthrough
// button, which goes full screen with it. The colour mode cycle stays off while it runs.
const walkQuery = computed(() => isKiosk(route.query.walk))
const walkButton = ref(false)
const walk = computed(() => walkQuery.value || walkButton.value)
function toggleWalk() {
  if (walkButton.value) {
    walkButton.value = false
    if (fullscreen.value) toggleFullscreen()
    return
  }
  walkButton.value = true
  if (!fullscreen.value && canFullscreen.value) toggleFullscreen()
}

// Mode cycle (utils/kioskCycle.ts): on the kiosk page, and in Full screen while the auto tour is on, the bare map
// also steps through the colour modes (and between 3D and 2D with &views=3d,2d). A tap, drag, scroll or key holds it for a minute, as
// it does the camera tour, and so does an open details panel. Full screen gives back the user's view and colours
// when it ends; nothing the cycle shows is remembered on the device.
const tourOn = ref(false)
const cycleCfg = computed(() => parseCycle(route.query, webgl.value))
const schedule = computed(() => cycleSchedule(cycleCfg.value))
const cycling = computed(() => !walk.value && cycleCfg.value.enabled && cycles(schedule.value) && (kiosk.value || (fullscreen.value && tourOn.value)))
// The 3D scene stays alive (hidden, not drawing) under the 2D phase instead of being rebuilt every few minutes.
const keep3d = computed(() => cycling.value && webgl.value && schedule.value.some((x) => x.view === '3d'))
const show3d = computed(() => !!data.value && (view.value === '3d' || keep3d.value))
watch(show3d, (on) => {
  if (!on) tourOn.value = false
})
let clock: CycleClock = { step: -1, inSlot: 0 }
const cycleInSlot = ref(0)
let cycleTimer: ReturnType<typeof setInterval> | undefined
let lastInput = 0
let before: { view: MapView; metric: Metric } | null = null
function onInput() {
  lastInput = Date.now()
}
function applySlot(step: number) {
  const x = slotAt(schedule.value, step)
  if (!x) return
  metric.value = x.metric
  if (x.view !== view.value) {
    view.value = x.view
    hover.value = null
  }
}
function cycleTick() {
  const next = tick(clock, 1, Date.now() - lastInput < KIOSK_IDLE_MS || !!selectedUid.value, cycleCfg.value.dwellS)
  if (next.step !== clock.step) applySlot(next.step)
  clock = next
  cycleInSlot.value = next.inSlot
}
function onCycling(on: boolean) {
  clearInterval(cycleTimer)
  cycleTimer = undefined
  if (on) {
    before = { view: view.value, metric: metric.value }
    // The kiosk starts on the first slot; Full screen first keeps what was picked for one slot.
    clock = { step: kiosk.value ? 0 : -1, inSlot: 0 }
    cycleInSlot.value = 0
    if (kiosk.value) applySlot(0)
    cycleTimer = setInterval(cycleTick, 1000)
  } else if (before) {
    if (!kiosk.value) {
      metric.value = before.metric
      view.value = webgl.value ? before.view : '2d'
    }
    before = null
  }
}
const slotProgress = computed(() => Math.min(1, cycleInSlot.value / cycleCfg.value.dwellS))

async function refresh() {
  if (!embed.value.visible) return
  try {
    const r = await fetch('/api/map', { cache: 'no-store' })
    if (!r.ok) throw new Error(`/api/map: HTTP ${r.status}`)
    data.value = await r.json()
    fetchError.value = null
    lastGood.value = Date.now()
  } catch (e: any) {
    fetchError.value = `Could not load the map (${e?.message ?? e})`
  }
  lastUpdated.value = Date.now()
}

function onResize() {
  narrow.value = window.innerWidth < 640
  overlay.value = window.innerWidth < 901
}
function onKey(e: KeyboardEvent) {
  onInput()
  if (e.key === 'Escape') close()
}

// Kiosk: reload once a day to pick up a new version (and start from a clean page), but only when
// the server answers, so a reload never lands on the browser's error page while it is down.
async function kioskReload() {
  try {
    const r = await fetch('/healthz', { cache: 'no-store' })
    if (r.ok) return window.location.reload()
  } catch {}
  reloadTimer = setTimeout(kioskReload, 5 * 60_000)
}
// Kiosk: a details panel someone opened by tapping closes again after a minute.
let closeTimer: ReturnType<typeof setTimeout> | undefined
watch(selectedUid, (uid) => {
  clearTimeout(closeTimer)
  if (uid && kiosk.value) closeTimer = setTimeout(close, KIOSK_IDLE_MS)
})

// Framed by the ambient display (utils/embed.ts): ?privacy=1 and the parent's messages; off screen there, the 3D
// view stops drawing and the map stops polling until the slide comes round again.
const embed = ref<EmbedState>({ privacy: false, visible: true })
function onEmbedMessage(e: MessageEvent) {
  const next = embedMessage(embed.value, e.data, e.source === window.parent)
  if (!next) return
  const back = next.visible && !embed.value.visible
  embed.value = next
  if (back) refresh()
}

let refreshTimer: ReturnType<typeof setInterval> | undefined
let clockTimer: ReturnType<typeof setInterval> | undefined
let reloadTimer: ReturnType<typeof setTimeout> | undefined
let stopCycleWatch: (() => void) | undefined
onMounted(() => {
  if (kiosk.value) metric.value = 'health'
  else
    try {
      const saved = localStorage.getItem('map-metric') as Metric | null
      if (saved && METRICS.some((m) => m.key === saved)) metric.value = saved
    } catch {}
  const params = new URLSearchParams(window.location.search)
  const m = params.get('metric') as Metric | null
  if (m && METRICS.some((x) => x.key === m)) metric.value = m
  wantedPod.value = params.get('pod')
  embed.value = embedFromQuery(route.query)
  if (window.parent !== window) window.addEventListener('message', onEmbedMessage)
  webgl.value = hasWebgl()
  phone.value = isPhone(window.innerWidth, !!window.matchMedia?.('(pointer: coarse)').matches)
  let saved: string | null = null
  try {
    saved = localStorage.getItem(VIEW_KEY)
  } catch {}
  view.value = initialView({ query: kiosk.value ? '3d' : params.get('view'), saved, webgl: webgl.value, allowed: canPick3d.value })
  canFullscreen.value = !!document.fullscreenEnabled && typeof mapTab.value?.requestFullscreen === 'function'
  document.addEventListener('fullscreenchange', onFullscreenChange)
  onResize()
  window.addEventListener('resize', onResize)
  window.addEventListener('keydown', onKey)
  refresh()
  refreshTimer = setInterval(refresh, REFRESH_MS)
  clockTimer = setInterval(() => (now.value = Date.now()), 5_000)
  if (kiosk.value) reloadTimer = setTimeout(kioskReload, KIOSK_RELOAD_MS)
  // After the view and WebGL are known, so the first slot isn't overwritten by them.
  stopCycleWatch = watch(cycling, onCycling, { immediate: true })
})
onBeforeUnmount(() => {
  clearInterval(refreshTimer)
  clearInterval(clockTimer)
  clearTimeout(reloadTimer)
  clearTimeout(closeTimer)
  clearInterval(cycleTimer)
  stopCycleWatch?.()
  document.removeEventListener('fullscreenchange', onFullscreenChange)
  window.removeEventListener('resize', onResize)
  window.removeEventListener('keydown', onKey)
  window.removeEventListener('message', onEmbedMessage)
})

// The workload a pod belongs to (`Deployment/deptrack-apiserver` -> `deptrack-apiserver`):
// tells apart pods of the same app, e.g. an app and its database.
function workload(p: any): string {
  return p.owner?.split('/').slice(1).join('/') || p.name
}
// "workload · namespace", leaving out the namespace when it adds nothing.
function label(p: any): { main: string; sub: string | null } {
  const main = workload(p)
  return { main, sub: main.startsWith(p.namespace) ? null : p.namespace }
}

function podKey(p: any): string {
  return `${p.namespace}/${p.name}`
}

// Ranked rows that would still read the same (replicas of one workload) get the
// pod name's last segment, so two "deptrack-apiserver" rows can be told apart.
const rankedSuffix = computed(() => {
  const key = (p: any) => `${p.namespace}/${workload(p)}`
  const seen = new Map<string, number>()
  for (const p of ranked.value) seen.set(key(p), (seen.get(key(p)) ?? 0) + 1)
  const out: Record<string, string> = {}
  for (const p of ranked.value) {
    if (seen.get(key(p))! > 1) out[p.uid] = p.name.split('-').pop() ?? ''
  }
  return out
})

// ?pod=<namespace>/<name> opens that pod's details, so a view can be linked.
const wantedPod = ref<string | null>(null)
const router = useRouter()
const route = useRoute()
// Through the router (not history.replaceState) so Vue Router's history state stays intact.
// Opening the floating panel adds a history entry, so the browser's Back gesture closes it, and
// closing it any other way steps back over that entry. The side-by-side panel only replaces.
let pushed = false
watch(selectedUid, (uid, prev) => {
  const p = selected.value
  const want = p ? podKey(p) : undefined
  if ((route.query.pod ?? undefined) === want) return
  const query = { ...route.query }
  if (want) query.pod = want
  else delete query.pod
  if (want && !prev && overlay.value) {
    pushed = true
    router.push({ query })
  } else if (!want && pushed) {
    pushed = false
    router.back()
  } else router.replace({ query })
})
// Back (or Forward) moved to an entry with or without ?pod=: follow it.
watch(
  () => route.query.pod,
  (pod) => {
    if (!pod) {
      pushed = false
      selectedUid.value = null
      return
    }
    const p = allPods.value.find((x) => podKey(x) === pod)
    if (p && p.uid !== selectedUid.value) {
      pushed = overlay.value
      selectedUid.value = p.uid
    }
  },
)
function close() {
  selectedUid.value = null
}

// Swipe the floating panel to the right to close it.
const dragX = ref(0)
let touch: { x: number; y: number; sideways: boolean | null } | null = null
function onTouchStart(e: TouchEvent) {
  if (!overlay.value || e.touches.length !== 1) return
  touch = { x: e.touches[0].clientX, y: e.touches[0].clientY, sideways: null }
}
function onTouchMove(e: TouchEvent) {
  if (!touch) return
  const dx = e.touches[0].clientX - touch.x
  const dy = e.touches[0].clientY - touch.y
  if (touch.sideways == null && Math.hypot(dx, dy) > 10) touch.sideways = Math.abs(dx) > Math.abs(dy)
  if (touch.sideways) dragX.value = Math.max(0, dx)
}
function onTouchEnd() {
  if (touch?.sideways && dragX.value > 80) close()
  touch = null
  dragX.value = 0
}
// A tap on the map itself, not on a tile, closes the panel.
function onMapClick(e: MouseEvent) {
  if (!(e.target as Element).closest('.tile')) close()
}
watch(data, () => {
  if (!wantedPod.value) return
  const p = allPods.value.find((x) => podKey(x) === wantedPod.value)
  if (p) selectedUid.value = p.uid
  wantedPod.value = null
})

function hasWebgl(): boolean {
  try {
    const c = document.createElement('canvas')
    return !!(c.getContext('webgl2') || c.getContext('webgl'))
  } catch {
    return false
  }
}
function setView(v: MapView) {
  if (v === view.value) return
  view.value = v
  hover.value = null
  try {
    localStorage.setItem(VIEW_KEY, v)
  } catch {}
  router.replace({ query: viewQuery(route.query, v) as any })
}
// The 3D view could not start WebGL after all: back to 2D, and stop offering 3D here.
function no3d() {
  webgl.value = false
  view.value = '2d'
  router.replace({ query: viewQuery(route.query, '2d') as any })
}
function onHover3d(pod: any, clientX: number, clientY: number) {
  if (!pod || narrow.value) {
    hover.value = null
    return
  }
  const box = stage.value?.getBoundingClientRect()
  if (!box) return
  hover.value = { pod, x: clientX - box.left, y: clientY - box.top }
}

function setMetric(m: Metric) {
  metric.value = m
  try {
    localStorage.setItem('map-metric', m)
  } catch {}
}

// The 3D view's colour is each pod's status, steady (utils/map3dCity.ts): there the side list, tooltip and legend
// follow status too, while the metric picked for the 2D honeycomb is kept for when it comes back.
const shownMetric = computed<Metric>(() => (view.value === '3d' ? 'health' : metric.value))
const metricInfo = computed(() => METRICS.find((m) => m.key === shownMetric.value)!)
const counts3d = computed(() => statusCounts(allPods.value))
const allPods = computed<any[]>(() => (data.value?.namespaces ?? []).flatMap((ns: any) => ns.pods))
const selected = computed(() => allPods.value.find((p) => p.uid === selectedUid.value) ?? null)

function net(p: any): number | null {
  if (p.net_rx_bytes_per_s == null && p.net_tx_bytes_per_s == null) return null
  return (p.net_rx_bytes_per_s ?? 0) + (p.net_tx_bytes_per_s ?? 0)
}

function valueOf(p: any, m: Metric): number | null {
  switch (m) {
    case 'memory':
      return p.memory_bytes
    case 'cpu':
      return p.cpu_cores
    case 'network':
      return net(p)
    case 'restarts':
      return countedRestarts(p)
    case 'deploy':
      return p.deploy_age_seconds
    default:
      return null
  }
}

function fmt(v: number | null | undefined, m: Metric): string {
  if (v == null) return '—'
  switch (m) {
    case 'memory':
      return bytes(v)
    case 'cpu':
      return cores(v)
    case 'network':
      return rate(v)
    case 'restarts':
      return String(Math.round(v))
    case 'deploy':
      return duration(v)
    default:
      return String(v)
  }
}

// Host-network pods (Plex, the registry) report the whole node's traffic, so
// they are left out of the network scale instead of washing everything else out.
function inScale(p: any, m: Metric) {
  return !(m === 'network' && p.host_network)
}

const scale = computed<Scale | null>(() => {
  if (shownMetric.value === 'health') return null
  const vals = allPods.value
    .filter((p) => inScale(p, shownMetric.value))
    .map((p) => valueOf(p, shownMetric.value))
    .filter((v): v is number => v != null)
  return makeScale(vals, shownMetric.value)
})

function tileT(p: any): number | null {
  if (!scale.value) return null
  const v = valueOf(p, shownMetric.value)
  if (v == null) return null
  if (!inScale(p, shownMetric.value)) return 1
  return position(v, scale.value)
}

function tileFill(p: any): string {
  if (shownMetric.value === 'health') return STATUS[p.health] ?? NO_DATA
  const t = tileT(p)
  if (t == null) return NO_DATA
  return rampColor(shownMetric.value === 'deploy' ? FRESH : HEAT, t)
}

function glows(p: any): boolean {
  if (shownMetric.value === 'health') return p.health === 'bad'
  const t = tileT(p)
  return t != null && t >= 0.88 && inScale(p, shownMetric.value)
}

const legendStops = computed(() => {
  const ramp = shownMetric.value === 'deploy' ? FRESH : HEAT
  return `linear-gradient(90deg, ${ramp.join(', ')})`
})
const legendTicks = computed(() => {
  const s = scale.value
  if (!s) return []
  return [0, 0.5, 1].map((t) => fmt(valueAt(t, s), shownMetric.value))
})

// ---------------------------------------------------------------- layout

// The bare 2D map (kiosk cycle) is looked at from across the room: bigger tiles.
const size = computed(() => (narrow.value ? 16 : bare.value ? 38 : 24))
const GAP = 0.9

const clusters = computed(() => {
  const r = size.value
  const list = (data.value?.namespaces ?? []).map((ns: any) => {
    const cells = spiral(ns.pods.length)
    const centers = cells.map(([q, rr]) => cellCenter(q, rr, r))
    const xs = centers.map((c) => c[0])
    const ys = centers.map((c) => c[1])
    const pad = r + 3
    const minX = Math.min(...xs) - pad
    const minY = Math.min(...ys) - pad
    const width = Math.max(...xs) - Math.min(...xs) + 2 * pad
    const height = Math.max(...ys) - Math.min(...ys) + 2 * pad
    return {
      name: ns.name,
      apps: ns.apps,
      memory: ns.memory_bytes,
      count: ns.pods.length,
      unhealthy: ns.pods.filter((p: any) => p.health === 'bad' || p.health === 'warn').length,
      viewBox: `${minX.toFixed(1)} ${minY.toFixed(1)} ${width.toFixed(1)} ${height.toFixed(1)}`,
      width,
      height,
      tiles: ns.pods.map((p: any, i: number) => ({
        pod: p,
        points: hexPoints(centers[i][0], centers[i][1], r * GAP),
        cx: centers[i][0],
        cy: centers[i][1],
      })),
    }
  })
  // Biggest groups first, then by name, so positions stay put between refreshes.
  list.sort((a: any, b: any) => b.count - a.count || a.name.localeCompare(b.name))
  return list
})

// ---------------------------------------------------------------- side lists

const ranked = computed(() => {
  if (shownMetric.value === 'health') {
    const order: Record<string, number> = { bad: 0, warn: 1 }
    return allPods.value
      .filter((p) => p.health === 'bad' || p.health === 'warn')
      .sort((a, b) => order[a.health] - order[b.health] || a.name.localeCompare(b.name))
      .slice(0, 10)
  }
  const m = shownMetric.value
  // Restarts lists only pods with a restart that counts (not the one a node boot caused).
  const measured = allPods.value.filter((p) => valueOf(p, m) != null && (m !== 'restarts' || valueOf(p, m)! > 0))
  measured.sort((a, b) =>
    m === 'deploy' ? valueOf(a, m)! - valueOf(b, m)! : valueOf(b, m)! - valueOf(a, m)!,
  )
  return measured.slice(0, 10)
})

const counts = computed(() => {
  const c = { ok: 0, warn: 0, bad: 0, done: 0 }
  for (const p of allPods.value) c[p.health as keyof typeof c]++
  return c
})

function sourceNote(src?: any): string | null {
  if (!src) return null
  if (!src.available) return `unavailable (${src.error ?? 'unknown error'})`
  if (src.stale) return `showing last good data (${src.error ?? ''})`
  return null
}
const notes = computed(() => {
  const s = data.value?.sources
  if (!s) return []
  const out: string[] = []
  const pods = sourceNote(s.pods)
  if (pods) out.push(`Pods: ${pods}`)
  const metrics = sourceNote(s.metrics)
  if (metrics) out.push(`Usage metrics: ${metrics}`)
  const apps = sourceNote(s.applications)
  if (apps) out.push(`Argo CD apps: ${apps}`)
  const rs = sourceNote(s.replicasets)
  if (rs) out.push(`Deploy times: ${rs}`)
  return out
})

// ---------------------------------------------------------------- interaction

function onEnter(e: MouseEvent, pod: any) {
  if (narrow.value) return
  moveTip(e, pod)
}
function moveTip(e: MouseEvent, pod: any) {
  const box = stage.value?.getBoundingClientRect()
  if (!box) return
  hover.value = { pod, x: e.clientX - box.left, y: e.clientY - box.top }
}
function select(pod: any) {
  hover.value = null
  selectedUid.value = selectedUid.value === pod.uid ? null : pod.uid
}

const tipStyle = computed(() => {
  const h = hover.value
  if (!h || !stage.value) return {}
  const w = stage.value.clientWidth
  const left = h.x + 260 > w ? h.x - 252 : h.x + 14
  return { left: `${Math.max(4, left)}px`, top: `${h.y + 14}px` }
})

// What the selected pod's namespace is for (utils/namespaceDescriptions.ts); nothing for one not listed there.
const nsDescription = computed(() => {
  const d = selected.value ? describeNamespace(selected.value.namespace) : null
  return d?.known ? d : null
})

function healthWord(p: any): string {
  return { ok: 'Healthy', warn: 'Not ready', bad: 'Failing', done: 'Completed' }[p.health as string] ?? p.health
}
// Actions apply to the pod's Argo CD application (shared confirm dialog + toasts from the layout).
const actionApp = computed(() => (selected.value?.app_source === 'argocd' ? selected.value.app : (selected.value?.argocd ? selected.value.app : null)))
const actions = useActions(actionApp)

function grafana(p: any): string {
  return data.value?.grafana_url ?? 'https://dashboard.ops.markcheli.com'
}
</script>

<template>
  <div
    ref="mapTab"
    class="map-tab"
    :class="{ split: selected && !narrow && !bare, bare, kiosk }"
    @pointerdown.capture="onInput"
    @wheel.capture.passive="onInput"
  >
    <!-- Glow filter shared by every tile SVG on the page. -->
    <svg width="0" height="0" style="position: absolute" aria-hidden="true">
      <defs>
        <filter id="tile-glow" x="-60%" y="-60%" width="220%" height="220%">
          <feGaussianBlur stdDeviation="4" result="b" />
          <feMerge><feMergeNode in="b" /><feMergeNode in="SourceGraphic" /></feMerge>
        </filter>
        <pattern id="hatch" width="5" height="5" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
          <line x1="0" y1="0" x2="0" y2="5" stroke="rgba(13,16,21,0.55)" stroke-width="2" />
        </pattern>
      </defs>
    </svg>

    <div class="map-stage" ref="stage" @mouseleave="hover = null">
      <div class="map-head">
        <div class="map-title">
          <strong>Cluster map</strong>
          <span v-if="data" class="dim">
            {{ data.totals.pods }} pods · {{ data.namespaces.length }} namespaces
            <template v-if="data.metrics_available"> · {{ bytes(data.totals.memory_bytes) }} memory · {{ cores(data.totals.cpu_cores) }} cores</template>
          </span>
        </div>
        <div v-if="canPick3d" class="view-toggle" role="group" aria-label="Map view">
          <button :class="{ on: view === '2d' }" :aria-pressed="view === '2d'" @click="setView('2d')">2D</button>
          <button :class="{ on: view === '3d' }" :aria-pressed="view === '3d'" @click="setView('3d')">3D</button>
        </div>
        <div class="map-updated dim">
          <span class="live-dot" :class="fetchError ? 'tone-bad' : 'tone-ok'" />
          {{ fetchError ? 'offline' : lastUpdated ? `live · updated ${ago(new Date(lastUpdated).toISOString(), now)}` : 'loading…' }}
        </div>
      </div>

      <!-- 2D only: in 3D the colour is always status (the other numbers are drawn on the buildings). -->
      <div v-if="view !== '3d'" class="metric-bar" role="tablist" aria-label="Colour tiles by">
        <button
          v-for="m in METRICS"
          :key="m.key"
          role="tab"
          :aria-selected="metric === m.key"
          :class="{ on: metric === m.key }"
          @click="setMetric(m.key)"
        >
          {{ m.label }}
        </button>
      </div>

      <div class="legend-row" :class="{ 'hud-has-it': bare && view === '3d' && !phone && !walk }">
        <!-- Bare map: which colours these are (the metric buttons are hidden), and how long until the next ones. -->
        <div v-if="bare" class="mode-name">
          {{ view === '3d' ? 'STATUS' : metricInfo.label.toUpperCase() }}<span class="dim"> · {{ view === '3d' ? '3D' : '2D' }}</span>
          <span v-if="cycling" class="mode-bar" aria-hidden="true"><i :style="{ width: `${(slotProgress * 100).toFixed(1)}%` }" /></span>
        </div>
        <!-- 3D: one steady colour per status, each named with its live count. -->
        <div class="legend" v-if="view === '3d'">
          <template v-for="k in STATUS_ORDER" :key="k"><span class="sw" :style="{ background: STATUS_3D[k].color }" /> {{ STATUS_3D[k].label }} {{ counts3d[k] }}</template>
        </div>
        <div class="legend" v-else-if="shownMetric === 'health'">
          <span class="sw" :style="{ background: STATUS.ok }" /> Healthy {{ counts.ok }}
          <span class="sw" :style="{ background: STATUS.warn }" /> Not ready {{ counts.warn }}
          <span class="sw" :style="{ background: STATUS.bad }" /> Failing {{ counts.bad }}
          <span class="sw" :style="{ background: STATUS.done }" /> Completed {{ counts.done }}
        </div>
        <div class="legend" v-else>
          <div class="ramp-wrap">
            <div class="ramp" :style="{ background: legendStops }" />
            <div class="ticks"><span v-for="(t, i) in legendTicks" :key="i">{{ t }}</span></div>
          </div>
          <span class="sw nodata" /> <span class="dim">no data</span>
          <template v-if="shownMetric === 'network'"><span class="sw hatched" /> <span class="dim">host network (node-wide)</span></template>
        </div>
        <div class="legend-what dim">{{ view === '3d' ? 'Building colour = status, and it stays put. Height = memory, lit windows = CPU, roof pips = restarts, antenna = log lines, roof crown = network.' : metricInfo.what }}</div>
      </div>

      <div v-if="fetchError" class="map-banner bad">{{ fetchError }}</div>
      <div v-for="n in notes" :key="n" class="map-banner">{{ n }}</div>
      <div v-if="data && shownMetric !== 'health' && shownMetric !== 'restarts' && shownMetric !== 'deploy' && !data.metrics_available" class="map-banner">
        No usage metrics from Prometheus right now, so tiles show no data for this view.
      </div>

      <div class="map-body">
        <LazyClusterMap3D
          v-if="show3d"
          v-show="view === '3d'"
          :namespaces="data.namespaces"
          :selected-uid="selectedUid"
          :lite="phone"
          :kiosk="kiosk"
          :can-fullscreen="canFullscreen && !kiosk"
          :fullscreen="fullscreen"
          :hidden="view !== '3d'"
          :paused="!embed.visible"
          :privacy="embed.privacy"
          :map="data"
          :signed-in="actions.signedIn.value"
          :walk="walk"
          :walk-button="walkQuery ? null : walkButton"
          @select="select"
          @deselect="close"
          @hover="onHover3d"
          @unsupported="no3d"
          @fullscreen="toggleFullscreen"
          @touring="tourOn = $event"
          @walk="toggleWalk"
        />
        <div v-if="view !== '3d' || !data" class="honeycomb" @click="onMapClick">
          <figure v-for="c in clusters" :key="c.name" class="cluster">
            <svg
              :viewBox="c.viewBox"
              :width="c.width"
              :height="c.height"
              role="img"
              :aria-label="`Namespace ${c.name}: ${c.count} pods`"
            >
              <g
                v-for="t in c.tiles"
                :key="t.pod.uid"
                class="tile"
                :class="{ sel: t.pod.uid === selectedUid, done: t.pod.health === 'done' }"
                @mouseenter="onEnter($event, t.pod)"
                @mousemove="onEnter($event, t.pod)"
                @mouseleave="hover = null"
                @click="select(t.pod)"
              >
                <polygon
                  :points="t.points"
                  :style="{ fill: tileFill(t.pod) }"
                  :filter="glows(t.pod) ? 'url(#tile-glow)' : undefined"
                  class="hex"
                  :class="{ nodata: tileFill(t.pod) === NO_DATA }"
                />
                <polygon v-if="shownMetric === 'network' && t.pod.host_network" :points="t.points" fill="url(#hatch)" pointer-events="none" />
                <circle v-if="t.pod.health === 'bad' && shownMetric !== 'health'" :cx="t.cx" :cy="t.cy" :r="size * 0.22" class="alarm" pointer-events="none" />
              </g>
            </svg>
            <figcaption>
              <span class="ns">{{ c.name }}</span>
              <span class="dim">{{ c.count }} pod{{ c.count === 1 ? '' : 's' }}<template v-if="c.memory"> · {{ bytes(c.memory) }}</template></span>
              <span v-if="c.unhealthy" class="warnmark">{{ c.unhealthy }} need{{ c.unhealthy === 1 ? 's' : '' }} attention</span>
            </figcaption>
          </figure>
          <div v-if="data && !clusters.length" class="dim" style="padding: 24px">No pods to show.</div>
          <div v-if="!data && !fetchError" class="dim" style="padding: 24px">Loading the cluster…</div>
        </div>
        <!-- Bare map: how fresh the picture is and what needs attention, since nothing else on screen says it. -->
        <div v-if="bare && data" class="bare-status" :class="{ off: fetchError }">
          <span class="live-dot" :class="fetchError ? 'tone-bad' : 'tone-ok'" />
          <template v-if="fetchError">offline · showing the map from {{ ago(new Date(lastGood ?? lastUpdated ?? now).toISOString(), now) }}</template>
          <template v-else-if="view === '3d'">{{ data.totals.pods }} pods · <b :class="{ bad: counts3d.failing }">{{ counts3d.failing }} failing</b> · <b :class="{ warn: counts3d.notready }">{{ counts3d.notready }} not ready</b> · {{ counts3d.starting }} starting · updated {{ ago(new Date(lastUpdated ?? now).toISOString(), now) }}</template>
          <template v-else>{{ data.totals.pods }} pods · <b :class="{ bad: counts.bad }">{{ counts.bad }} failing</b> · <b :class="{ warn: counts.warn }">{{ counts.warn }} not ready</b> · updated {{ ago(new Date(lastUpdated ?? now).toISOString(), now) }}</template>
        </div>

        <aside class="ranked">
          <div class="ranked-title">
            {{ shownMetric === 'health' ? 'Needs attention' : shownMetric === 'deploy' ? 'Most recently deployed' : `Biggest by ${metricInfo.label.toLowerCase()}` }}
          </div>
          <ol v-if="ranked.length">
            <li v-for="p in ranked" :key="p.uid" @click="select(p)" :class="{ sel: p.uid === selectedUid }">
              <span class="sw" :style="{ background: tileFill(p) }" />
              <span class="rn" :title="podKey(p)">{{ label(p).main }}<span v-if="rankedSuffix[p.uid]" class="mono suffix"> {{ rankedSuffix[p.uid] }}</span><span v-if="label(p).sub" class="dim"> · {{ label(p).sub }}</span></span>
              <span class="rv">{{ shownMetric === 'health' ? p.status : fmt(valueOf(p, shownMetric), shownMetric) }}<span v-if="shownMetric === 'network' && p.host_network" class="dim" title="Host network: node-wide traffic"> *</span></span>
            </li>
          </ol>
          <div v-else class="dim small">{{ shownMetric === 'health' ? 'Every pod is healthy.' : shownMetric === 'restarts' ? 'No restarts apart from the node boot.' : 'No data yet.' }}</div>
          <div v-if="shownMetric === 'network' && ranked.some((p) => p.host_network)" class="dim small" style="margin-top: 6px">* host-network pod: the number is the whole node’s traffic.</div>
          <p v-if="view === '3d'" class="explain dim small">
            Each building is a <strong>pod</strong>, grouped by <strong>namespace</strong>. Its colour is its status and
            stays put; its height is memory in use (the wire scaffold above it is the memory limit), lit windows are CPU,
            the pips on the roof restarts, the antenna its log lines a minute (tip amber for warnings, red for errors) and
            the band round the roof network traffic. Drag to turn, {{ phone ? 'pinch' : 'scroll' }} to zoom, {{ phone ? 'tap' : 'click' }} a building for details.
          </p>
          <p v-else class="explain dim small">
            Each hexagon is a <strong>pod</strong>: one running copy of an app. Pods are grouped by
            <strong>namespace</strong>, the folder each app is deployed into. Hover a tile for numbers, click it for details.
          </p>
        </aside>
      </div>

      <!-- Hover tooltip -->
      <div v-if="hover" class="tip" :style="tipStyle">
        <div class="tip-name">{{ label(hover.pod).main }} <span v-if="label(hover.pod).sub" class="dim">· {{ label(hover.pod).sub }}</span></div>
        <div class="mono dim tip-pod">{{ hover.pod.name }}</div>
        <div class="tip-main" v-if="shownMetric !== 'health'">
          {{ metricInfo.label }}: <strong>{{ fmt(valueOf(hover.pod, shownMetric), shownMetric) }}</strong>
          <span v-if="shownMetric === 'network' && hover.pod.host_network" class="dim"> (node-wide)</span>
        </div>
        <div class="tip-grid">
          <span>Status</span><span><span class="dot" :style="{ background: STATUS[hover.pod.health] }" /> {{ hover.pod.status }} · {{ hover.pod.ready }} ready</span>
          <span>Memory</span><span>{{ bytes(hover.pod.memory_bytes) }}<span v-if="hover.pod.memory_limit_bytes" class="dim"> of {{ bytes(hover.pod.memory_limit_bytes) }}</span></span>
          <span>CPU</span><span>{{ cores(hover.pod.cpu_cores) }}</span>
          <span>Network</span><span>↓ {{ rate(hover.pod.net_rx_bytes_per_s) }} ↑ {{ rate(hover.pod.net_tx_bytes_per_s) }}</span>
          <span>Restarts</span><span>{{ hover.pod.restarts }}</span>
          <span>Deployed</span><span>{{ duration(hover.pod.deploy_age_seconds) }} ago</span>
        </div>
      </div>
    </div>

    <!-- Details panel -->
    <Transition name="slide">
      <aside
        v-if="selected"
        class="details"
        role="dialog"
        :aria-label="`Details for ${selected.name}`"
        :style="dragX ? { transform: `translateX(${dragX}px)`, transition: 'none' } : undefined"
        @touchstart="onTouchStart"
        @touchmove="onTouchMove"
        @touchend="onTouchEnd"
        @touchcancel="onTouchEnd"
      >
        <div class="d-head">
          <div>
            <div class="d-app">{{ workload(selected) }}</div>
            <div class="mono dim d-pod">{{ selected.name }}</div>
          </div>
          <button class="d-close" @click="close" aria-label="Close">✕</button>
        </div>
        <div class="d-status">
          <span class="dot big" :style="{ background: STATUS[selected.health] }" />
          <strong>{{ healthWord(selected) }}</strong>
          <span class="dim">· {{ selected.status }} · {{ selected.ready }} containers ready</span>
        </div>
        <p v-if="nsDescription" class="d-desc"><strong>{{ nsDescription.title }}:</strong> {{ nsDescription.text }}</p>

        <div class="d-stats">
          <div><div class="k">Memory</div><div class="v">{{ bytes(selected.memory_bytes) }}</div><div class="dim small" v-if="selected.memory_limit_bytes">limit {{ bytes(selected.memory_limit_bytes) }}</div></div>
          <div><div class="k">CPU</div><div class="v">{{ cores(selected.cpu_cores) }}</div><div class="dim small">{{ selected.cpu_limit_cores ? `limit ${cores(selected.cpu_limit_cores)}` : 'cores' }}</div></div>
          <div><div class="k">Network in</div><div class="v">{{ rate(selected.net_rx_bytes_per_s) }}</div></div>
          <div><div class="k">Network out</div><div class="v">{{ rate(selected.net_tx_bytes_per_s) }}</div></div>
        </div>
        <div v-if="selected.host_network" class="d-note">Uses the host’s network, so its traffic numbers are for the whole server, not just this pod.</div>

        <dl class="d-list">
          <dt>Namespace</dt><dd>{{ selected.namespace }}</dd>
          <dt>App</dt><dd>{{ selected.app }} <span class="dim small">({{ selected.app_source === 'argocd' ? 'Argo CD application' : selected.app_source === 'label' ? 'from pod labels' : 'namespace name' }})</span></dd>
          <template v-if="selected.argocd"><dt>Argo CD</dt><dd>{{ selected.argocd.sync }} · {{ selected.argocd.health }}<span class="dim small" v-if="selected.argocd.last_deployed"> · last sync {{ ago(selected.argocd.last_deployed, now) }}</span></dd></template>
          <dt>Node</dt><dd>{{ selected.node ?? '—' }}</dd>
          <dt>Owner</dt><dd>{{ selected.owner ?? '—' }}<span v-if="selected.revision" class="dim small"> · revision {{ selected.revision }}</span></dd>
          <dt>Age</dt><dd>{{ duration(selected.age_seconds) }} <span class="dim small">(started {{ when(selected.created) }})</span></dd>
          <dt>Deployed</dt><dd>{{ duration(selected.deploy_age_seconds) }} ago <span class="dim small">({{ when(selected.deployed_at) }}{{ selected.deploy_source === 'replicaset' ? '' : ', pod start' }})</span></dd>
          <dt>Restarts</dt><dd>{{ selected.restarts }}<span v-if="selected.last_restart" class="dim small"> · last {{ ago(selected.last_restart, now) }}{{ selected.boot_restart ? ', when the node booted' : '' }}</span></dd>
        </dl>

        <div class="d-sub">Containers</div>
        <div v-for="c in selected.containers" :key="c.name" class="d-container">
          <div><span class="dot" :style="{ background: c.ready ? STATUS.ok : c.state === 'terminated' && selected.health === 'done' ? STATUS.done : STATUS.warn }" /> <strong>{{ c.name }}</strong> <span class="dim small">{{ c.reason ?? c.state ?? '' }} · {{ c.restarts }} restarts</span></div>
          <div class="mono dim small img">{{ c.image }}</div>
        </div>

        <!-- The confirm dialog lives in the page layout, which a bare map doesn't show. -->
        <div v-if="!bare && (actions.available.value.length || actions.can('resume_autosync'))" class="d-actions">
          <button v-if="actions.can('sync')" class="btn" @click="actions.request('sync')">Sync</button>
          <button v-if="actions.can('restart')" class="btn" @click="actions.request('restart')">Restart</button>
          <button v-if="actions.can('rollback')" class="btn" @click="actions.request('rollback')">Roll back</button>
          <button v-if="!actions.autosync.value && actions.can('resume_autosync')" class="btn btn-primary" @click="actions.request('resume_autosync')">Resume auto-sync</button>
        </div>
        <div v-if="actionApp && !actions.autosync.value" class="d-note">Pinned to an earlier revision: auto-sync paused.</div>

        <div class="d-links">
          <NuxtLink v-if="actionApp" :to="`/apps/${actionApp}`">App details →</NuxtLink>
          <a v-if="selected.argocd_url" :href="selected.argocd_url" target="_blank" rel="noopener">Open in Argo CD ↗</a>
          <a :href="grafana(selected)" target="_blank" rel="noopener">Grafana dashboards ↗</a>
        </div>
        <div v-if="!bare && !actions.signedIn.value" class="dim small" style="margin-top: 10px">Read-only view. Sign in to sync, restart or roll back this app.</div>
      </aside>
    </Transition>
    <div v-if="selected && overlay" class="scrim" @click="close" />
  </div>
</template>

<style scoped>
/* ------------------------------------------------------------ cluster map
   The map stage is always dark (the heat colours are built to glow on it); its palette is the
   console's dark theme so it reads the same in either theme. */

.map-tab,
.details {
  --m-bg: #0e1015;
  --m-panel: #12141a;
  --m-panel-2: #181b23;
  --m-border: #232733;
  --m-text: #e8eaf0;
  --m-dim: #7d8494;
}
.small {
  font-size: 12px;
}
.mono {
  font-family: var(--font-mono);
}
.d-close {
  border: 1px solid transparent;
  border-radius: 8px;
  cursor: pointer;
}
.map-stage {
  position: relative;
  background:
    radial-gradient(1200px 500px at 20% -10%, rgb(139 92 246 / 8%), transparent 60%),
    radial-gradient(900px 500px at 100% 110%, rgb(6 182 212 / 6%), transparent 60%),
    var(--m-bg);
  color: var(--m-text);
  border: 1px solid var(--m-border);
  border-radius: 12px;
  padding: 16px 18px 18px;
  box-shadow: var(--glow);
  color-scheme: dark;
}
.map-stage .dim {
  color: var(--m-dim);
}
.map-head {
  display: flex;
  justify-content: space-between;
  align-items: baseline;
  gap: 8px 16px;
  flex-wrap: wrap;
}
.map-title strong {
  font-size: 16px;
  margin-right: 8px;
}
.map-title .dim {
  font-size: 13px;
}
.view-toggle {
  display: inline-flex;
  margin-left: auto;
  border: 1px solid var(--m-border);
  border-radius: 999px;
  overflow: hidden;
  background: var(--m-panel);
}
.view-toggle button {
  padding: 3px 12px;
  font-size: 12.5px;
  color: var(--m-dim);
  background: transparent;
}
.view-toggle button + button {
  border-left: 1px solid var(--m-border);
}
.view-toggle button:hover {
  color: var(--m-text);
}
.view-toggle button.on {
  background: rgb(139 92 246 / 22%);
  color: var(--m-text);
  font-weight: 650;
}
.map-updated {
  font-size: 12.5px;
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

/* Wraps onto a second line on a phone, so every metric stays visible. */
.metric-bar {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin: 12px 0 10px;
}
.metric-bar button {
  flex: none;
  background: var(--m-panel);
  color: var(--m-dim);
  border: 1px solid var(--m-border);
  border-radius: 999px;
  padding: 5px 14px;
  transition: all 0.15s ease;
  font-size: 13px;
}
.metric-bar button:hover {
  background: var(--m-panel-2);
  color: var(--m-text);
}
.metric-bar button.on {
  background: rgb(139 92 246 / 18%);
  border-color: #8b5cf6;
  color: var(--m-text);
  font-weight: 650;
}

.legend-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px 18px;
  font-size: 12.5px;
  margin-bottom: 6px;
}
.legend {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px 8px;
}
.legend .sw,
.ranked .sw {
  display: inline-block;
  width: 12px;
  height: 12px;
  border-radius: 3px;
  flex: none;
}
.legend .sw + .sw,
.legend .sw {
  margin-left: 6px;
}
.legend .sw:first-child {
  margin-left: 0;
}
.sw.nodata {
  background: #23272e;
  outline: 1px dashed #4a515c;
  outline-offset: -1px;
}
.sw.hatched {
  background: repeating-linear-gradient(45deg, #ffd3b0 0 3px, #5a4a40 3px 5px);
}
.ramp-wrap {
  width: 220px;
}
.ramp {
  height: 10px;
  border-radius: 5px;
}
.ticks {
  display: flex;
  justify-content: space-between;
  color: var(--m-dim);
  font-size: 11.5px;
  font-variant-numeric: tabular-nums;
  margin-top: 2px;
}
.legend-what {
  flex: 1 1 260px;
}

.map-banner {
  margin: 8px 0 0;
  padding: 7px 10px;
  border-radius: 8px;
  font-size: 13px;
  background: rgb(250 178 25 / 12%);
  color: #fac35a;
}
.map-banner.bad {
  background: rgb(208 59 59 / 15%);
  color: #f08a8a;
}

.map-body {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 290px;
  gap: 16px;
  margin-top: 8px;
}
.honeycomb {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-end;
  gap: 10px 22px;
  min-height: 200px;
}
.cluster {
  margin: 0;
  display: flex;
  flex-direction: column;
  align-items: center;
  max-width: 100%;
}
.cluster svg {
  max-width: 100%;
  height: auto;
  overflow: visible;
}
.cluster figcaption {
  text-align: center;
  font-size: 12px;
  line-height: 1.3;
  margin-top: 2px;
  display: flex;
  flex-direction: column;
  align-items: center;
  max-width: 180px;
}
.cluster .ns {
  font-weight: 600;
  color: var(--m-text);
  overflow-wrap: anywhere;
}
.cluster .warnmark {
  color: #fab219;
}
.tile {
  cursor: pointer;
}
.tile .hex {
  stroke: rgb(255 255 255 / 7%);
  stroke-width: 1;
  transition:
    fill 0.9s ease,
    stroke 0.2s ease;
}
.tile .hex.nodata {
  stroke: #4a515c;
  stroke-dasharray: 3 2;
}
.tile.done .hex {
  opacity: 0.55;
}
.tile:hover .hex {
  stroke: #fff;
  stroke-width: 1.5;
}
.tile.sel .hex {
  stroke: #fff;
  stroke-width: 2.5;
}
.tile .alarm {
  fill: #d03b3b;
  stroke: #0d1015;
  stroke-width: 1.5;
  animation: alarm 1.6s ease-in-out infinite;
}
@keyframes alarm {
  50% { opacity: 0.35; }
}

.ranked {
  background: var(--m-panel);
  border: 1px solid var(--m-border);
  border-radius: 12px;
  padding: 12px 14px;
  align-self: start;
}
.ranked-title {
  font-weight: 600;
  font-size: 13px;
  margin-bottom: 6px;
}
.ranked ol {
  list-style: none;
  margin: 0;
  padding: 0;
}
.ranked li {
  display: grid;
  grid-template-columns: 12px minmax(0, 1fr) auto;
  align-items: center;
  gap: 8px;
  padding: 5px 4px;
  border-radius: 6px;
  font-size: 12.5px;
  cursor: pointer;
}
.ranked li:hover,
.ranked li.sel {
  background: var(--m-panel-2);
}
.ranked .rn {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.ranked .suffix {
  color: var(--m-dim);
  font-size: 11.5px;
}
.ranked .rv {
  font-variant-numeric: tabular-nums;
  font-weight: 600;
}
.ranked .explain {
  margin: 12px 0 0;
  padding-top: 10px;
  border-top: 1px solid var(--m-border);
  line-height: 1.45;
}
.ranked .explain strong {
  color: var(--m-text);
  font-weight: 600;
}

.tip {
  position: absolute;
  z-index: 5;
  width: 250px;
  pointer-events: none;
  background: rgb(20 25 34 / 96%);
  border: 1px solid #333c4a;
  border-radius: 10px;
  padding: 9px 11px;
  font-size: 12.5px;
  box-shadow: 0 10px 30px rgb(0 0 0 / 45%);
  backdrop-filter: blur(6px);
}
.tip-name {
  font-weight: 650;
}
.tip-pod {
  font-size: 11.5px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.tip-main {
  margin: 6px 0;
  font-size: 13.5px;
}
.tip-grid {
  display: grid;
  grid-template-columns: auto 1fr;
  gap: 2px 10px;
  margin-top: 4px;
}
.tip-grid > span:nth-child(odd) {
  color: var(--m-dim);
}
.dot {
  display: inline-block;
  width: 8px;
  height: 8px;
  border-radius: 50%;
  vertical-align: 1px;
}
.dot.big {
  width: 11px;
  height: 11px;
}

.details {
  position: fixed;
  top: 0;
  right: 0;
  bottom: 0;
  z-index: 46;
  width: min(420px, 100vw);
  overflow-y: auto;
  background: var(--m-panel);
  color: var(--m-text);
  border-left: 1px solid var(--m-border);
  box-shadow: -20px 0 50px rgb(0 0 0 / 40%);
  /* Clear of the status bar / Dynamic Island in the Home Screen app (black-translucent), and of a
     landscape notch; env() is 0 elsewhere, so these are the plain 16/18/24 px on a desktop. */
  --d-pt: max(16px, calc(env(safe-area-inset-top) + 8px));
  --d-pr: max(18px, env(safe-area-inset-right));
  --d-pl: 18px;
  padding: var(--d-pt) var(--d-pr) max(24px, calc(env(safe-area-inset-bottom) + 16px)) var(--d-pl);
  color-scheme: dark;
}
.details .dim {
  color: var(--m-dim);
}
.d-head {
  display: flex;
  justify-content: space-between;
  gap: 10px;
}
.d-app {
  font-size: 19px;
  font-weight: 700;
}
.d-pod {
  font-size: 12px;
  overflow-wrap: anywhere;
}
.d-close {
  background: var(--m-panel-2);
  color: var(--m-text);
  border-color: var(--m-border);
  height: 32px;
  width: 32px;
  padding: 0;
  flex: none;
  position: relative;
}
/* A 44 px hit area around the 32 px button. */
.d-close::after {
  content: '';
  position: absolute;
  inset: -6px;
}
.d-status {
  margin: 12px 0;
  display: flex;
  gap: 6px;
  align-items: center;
  flex-wrap: wrap;
}
.d-desc {
  margin: -4px 0 12px;
  font-size: 13px;
  line-height: 1.45;
  color: var(--m-dim);
}
.d-desc strong {
  color: var(--m-text);
  font-weight: 600;
}
.d-stats {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 8px;
}
.d-stats > div {
  background: var(--m-panel-2);
  border: 1px solid var(--m-border);
  border-radius: 8px;
  padding: 8px 10px;
}
.d-stats .k {
  color: var(--m-dim);
  font-size: 12px;
}
.d-stats .v {
  font-size: 17px;
  font-weight: 650;
  font-variant-numeric: tabular-nums;
}
.d-note {
  margin-top: 8px;
  font-size: 12.5px;
  color: #fac35a;
}
.d-list {
  display: grid;
  grid-template-columns: 92px minmax(0, 1fr);
  gap: 6px 10px;
  margin: 14px 0;
  font-size: 13px;
}
.d-list dt {
  color: var(--m-dim);
}
.d-list dd {
  margin: 0;
  overflow-wrap: anywhere;
}
.d-sub {
  font-weight: 600;
  margin: 6px 0;
}
.d-container {
  padding: 6px 0;
  border-top: 1px solid var(--m-border);
  font-size: 13px;
}
.d-container .img {
  overflow-wrap: anywhere;
  margin-top: 2px;
}
.d-actions {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
  margin-top: 14px;
}
.d-links {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
  margin-top: 14px;
}
.d-links a {
  border: 1px solid rgb(139 92 246 / 35%);
  background: rgb(139 92 246 / 12%);
  color: #c4b5fd;
  border-radius: 8px;
  padding: 7px 12px;
  font-size: 13px;
}
.d-links a:hover {
  background: rgb(139 92 246 / 22%);
  text-decoration: none;
}
.slide-enter-active,
.slide-leave-active {
  transition:
    transform 0.25s ease,
    opacity 0.25s ease;
}
.slide-enter-from,
.slide-leave-to {
  transform: translateX(30px);
  opacity: 0;
}
.scrim {
  position: fixed;
  inset: 0;
  z-index: 45;
  background: rgb(0 0 0 / 45%);
}

@media (max-width: 900px) {
  .map-body {
    grid-template-columns: minmax(0, 1fr);
  }
}

/* On a wide screen the open details panel takes its own column and the map
   reflows narrower beside it, instead of covering the right-hand tiles. */
@media (min-width: 901px) {
  .map-tab.split {
    display: grid;
    grid-template-columns: minmax(0, 1fr) 380px;
    gap: 16px;
    align-items: start;
  }
  .map-tab.split .details {
    position: sticky;
    top: calc(var(--topbar-h) + 12px); /* below the layout's sticky header (56 px + the safe area) */
    right: auto;
    bottom: auto;
    z-index: auto;
    width: auto;
    max-height: calc(100vh - var(--topbar-h) - 24px);
    padding: 16px 18px 24px; /* in the page, which already clears the safe area */
    border: 1px solid var(--m-border);
    border-radius: 12px;
    box-shadow: none;
  }
}
/* Not enough width for map + ranked list + panel: the list moves under the map. */
@media (min-width: 901px) and (max-width: 1599px) {
  .map-tab.split .map-body {
    grid-template-columns: minmax(0, 1fr);
  }
}

@media (max-width: 640px) {
  .map-stage {
    padding: 12px;
    border-radius: 12px;
  }
  .honeycomb {
    gap: 8px 14px;
    justify-content: center;
  }
  .ramp-wrap {
    width: 180px;
  }
}

/* The floating panel (phones, tablets, a narrow window): its header stays at the top while the
   rest scrolls, its close button is a full 44 px, and touch scrolling stays vertical so a
   sideways swipe can close it. */
@media (max-width: 900px) {
  .details {
    padding-top: 0;
    touch-action: pan-y;
    overscroll-behavior: contain;
  }
  .d-head {
    position: sticky;
    top: 0;
    z-index: 2;
    margin: 0 calc(-1 * var(--d-pr)) 0 calc(-1 * var(--d-pl));
    padding: var(--d-pt) var(--d-pr) 6px var(--d-pl);
    background: var(--m-panel);
    align-items: flex-start;
  }
  .d-close {
    height: 44px;
    width: 44px;
    font-size: 18px;
  }
  .d-close::after {
    content: none;
  }
}
/* Phones: the panel takes the whole width. */
@media (max-width: 767.98px) {
  .details {
    left: 0;
    width: 100vw;
    border-left: 0;
    --d-pl: max(18px, env(safe-area-inset-left));
  }
}

/* Bare map (kiosk page or Full screen): the 3D view fills the screen, the details panel floats
   over it, and the title, view/metric buttons, legend and side list are hidden. */
.map-tab.bare {
  position: relative;
  height: 100%;
  background: #020507;
}
.map-tab.bare:fullscreen {
  width: 100vw;
  height: 100vh;
}
.map-tab.bare .map-stage {
  height: 100%;
  padding: 0;
  border: 0;
  border-radius: 0;
  box-shadow: none;
  background: #020507;
}
.map-tab.bare .map-head,
.map-tab.bare .metric-bar,
.map-tab.bare .ranked {
  display: none;
}
/* Bare 3D on a big screen: the HUD key names the colours (with counts), so the floating legend stays away;
   the walkthrough has no HUD key, so there the legend stays (status colours and counts). */
.map-tab.bare .legend-row.hud-has-it {
  display: none;
}
/* The legend floats at the top in the middle, with the mode's name over it. */
.map-tab.bare .legend-row {
  position: absolute;
  z-index: 3;
  top: 10px;
  left: 50%;
  transform: translateX(-50%);
  width: max-content;
  max-width: min(560px, calc(100% - 24px));
  flex-direction: column;
  align-items: center;
  gap: 4px;
  margin: 0;
  padding: 7px 14px 8px;
  pointer-events: none;
  text-align: center;
  color: #a9eefc;
  background: rgb(2 12 16 / 72%);
  border: 1px solid rgb(90 220 255 / 30%);
  border-radius: 6px;
}
.map-tab.bare .legend-what {
  flex: none;
  font-size: 11.5px;
}
.mode-name {
  display: flex;
  align-items: center;
  gap: 8px;
  font-family: 'JetBrains Mono Variable', 'SF Mono', Menlo, monospace;
  font-size: 15px;
  font-weight: 700;
  letter-spacing: 0.14em;
  color: #dffbff;
  text-shadow: 0 0 6px rgb(80 220 255 / 45%);
}
.mode-bar {
  display: inline-block;
  width: 54px;
  height: 3px;
  border-radius: 2px;
  background: rgb(90 220 255 / 18%);
  overflow: hidden;
}
.mode-bar i {
  display: block;
  height: 100%;
  background: #6fe7ff;
  transition: width 1s linear;
}
.map-tab.bare .map-banner {
  position: absolute;
  z-index: 3;
  left: 12px;
  right: 12px;
  top: 104px;
  margin: 0;
}
/* The bare 2D phase: the honeycomb in the middle of the screen, clear of the legend and the status line. */
.map-tab.bare .honeycomb {
  height: 100%;
  overflow: hidden;
  box-sizing: border-box;
  align-content: center;
  justify-content: center;
  padding: 96px 32px 52px;
  gap: 14px 30px;
}
.map-tab.bare .cluster figcaption {
  font-size: 14px;
  max-width: 220px;
}
.map-tab.bare .map-body {
  display: block;
  height: 100%;
  margin: 0;
}
.map-tab.bare .map-body :deep(.m3-root) {
  height: 100%;
  min-height: 0;
  border: 0;
  border-radius: 0;
}
.bare-status {
  position: absolute;
  right: 14px;
  bottom: 12px;
  z-index: 2;
  display: flex;
  align-items: center;
  gap: 6px;
  pointer-events: none;
  font-family: 'JetBrains Mono Variable', 'SF Mono', Menlo, monospace;
  font-size: 12px;
  letter-spacing: 0.04em;
  color: #a9eefc;
  background: rgb(2 12 16 / 72%);
  border: 1px solid rgb(90 220 255 / 30%);
  border-radius: 6px;
  padding: 6px 10px;
}
.bare-status b {
  font-weight: 600;
}
.bare-status b.bad,
.bare-status.off {
  color: #ff6b5a;
}
.bare-status b.warn {
  color: #ffc24a;
}

@media (prefers-reduced-motion: reduce) {
  .tile .hex,
  .slide-enter-active,
  .slide-leave-active {
    transition: none;
  }
  .tile .alarm {
    animation: none;
  }
}
</style>
