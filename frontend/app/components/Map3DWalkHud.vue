<script setup lang="ts">
// The walkthrough's on-screen display (ClusterMap3D with `walk`, utils/walkthrough.ts), made to be left up on a
// screen by the server and read from across the room: on the left the R630's CPU and memory now (/api/host3d,
// every 10 s) over the last hour (/api/metrics/series, Prometheus), on the right the building the camera is at,
// with its own figures from /api/map and how far through the lap the walk is.
import { bytes, cores, duration, rate } from '~/utils/format'
// The status dot in the building's own colour (utils/map3dCity.ts), so card and building match.
import { STATUS_3D, buildingStatus } from '~/utils/map3dCity'
import { countedRestarts } from '~/utils/map3d'
import { diskSpace } from '~/utils/map3dHost'

const props = defineProps<{
  host: any
  /** The building the walk is at: its pod as /api/map has it now, and its namespace. */
  stop: { pod: any; ns: string } | null
  index: number
  total: number
  /** How far through the lap (0..1). */
  lap: number
  held?: boolean
  lite?: boolean
  /** Under the view's buttons (the map on the page, not full screen or the kiosk). */
  low?: boolean
}>()

const cpuSeries = useSeries('cpu', '1h')
const memSeries = useSeries('memory', '1h')
const last = (pts: [number, number][]) => (pts.length ? pts[pts.length - 1][1] : null)

const cpuPct = computed(() => (props.host?.cpu?.busy != null ? props.host.cpu.busy * 100 : last(cpuSeries.spark.value)))
const memUsed = computed(() => props.host?.memory?.apps_bytes ?? null)
const memTotal = computed(() => props.host?.memory?.total_bytes ?? null)
const memPct = computed(() => (memUsed.value != null && memTotal.value ? (memUsed.value / memTotal.value) * 100 : last(memSeries.spark.value)))
const storage = computed(() => {
  const d = (props.host?.disks ?? []).find((x: any) => x.mount === '/storage')
  return d ? diskSpace(d) : null
})
const tone = (p: number | null | undefined, warn = 75, bad = 90) => (p == null ? '' : p >= bad ? 'bad' : p >= warn ? 'warn' : 'ok')
const whole = (p: number | null | undefined) => (p == null ? '—' : String(Math.round(p)))

const pod = computed(() => props.stop?.pod ?? null)
const podName = computed(() => {
  const p = pod.value
  if (!p) return ''
  return p.app && p.app !== p.name ? p.app : p.name
})
const statusWord = computed(() => {
  const p = pod.value
  if (!p) return ''
  const s = p.status || p.phase || ''
  return p.health === 'ok' && (s === 'Running' || !s) ? 'Running' : s || p.health
})
const restarts = computed(() => (pod.value ? countedRestarts(pod.value) : 0))
const ofLimit = (v: number | null | undefined, lim: number | null | undefined) => (v != null && lim ? `${Math.round((v / lim) * 100)} % of its limit` : 'no limit set')
</script>

<template>
  <div class="wh" :class="{ lite, low }">
    <section v-if="!lite" class="srv" aria-label="The R630 now">
      <div class="cap">THE R630 · NOW</div>
      <div class="big">
        <div class="m">
          <span class="k">CPU</span>
          <span class="v" :class="tone(cpuPct)">{{ whole(cpuPct) }}<small>%</small></span>
          <span class="s">{{ host?.cpu?.count ?? '—' }} cores<template v-if="host?.cpu?.temp_c != null"> · {{ Math.round(host.cpu.temp_c) }} °C</template></span>
          <Sparkline class="sp" :points="cpuSeries.spark.value" tone="accent" :height="38" :min="0" :max="100" />
        </div>
        <div class="m">
          <span class="k">MEMORY</span>
          <span class="v" :class="tone(memPct, 80, 92)">{{ whole(memPct) }}<small>%</small></span>
          <span class="s">{{ bytes(memUsed) }} of {{ bytes(memTotal) }}</span>
          <Sparkline class="sp" :points="memSeries.spark.value" tone="accent" :height="38" :min="0" :max="100" />
        </div>
      </div>
      <dl class="rows">
        <div><dt>Load</dt><dd>{{ host?.cpu?.load1 != null ? host.cpu.load1.toFixed(1) : '—' }}</dd></div>
        <div><dt>/storage</dt><dd :class="tone(storage?.pct ?? null, 85, 95)">{{ storage?.pct != null ? `${Math.round(storage.pct)} % used` : '—' }}</dd></div>
        <div><dt>LAN</dt><dd>↓ {{ rate(host?.nic?.rx_bytes_per_s) }} · ↑ {{ rate(host?.nic?.tx_bytes_per_s) }}</dd></div>
        <div><dt>Up</dt><dd>{{ duration(host?.uptime_seconds) }}</dd></div>
      </dl>
      <div class="foot">last hour · CPU and memory</div>
    </section>

    <Transition name="wh-card" mode="out-in">
      <section v-if="pod && stop" :key="pod.uid" class="bld" aria-live="polite">
        <div class="cap">BUILDING {{ index + 1 }} OF {{ total }} · {{ stop.ns.toUpperCase() }}</div>
        <div class="title">{{ podName }}</div>
        <div v-if="podName !== pod.name" class="sub">{{ pod.name }}</div>
        <div class="st"><i :style="{ background: STATUS_3D[buildingStatus(pod)].color }" />{{ statusWord }}<template v-if="pod.ready"> · {{ pod.ready }} ready</template></div>
        <dl class="grid">
          <div><dt>CPU</dt><dd>{{ cores(pod.cpu_cores) }}</dd><small>{{ ofLimit(pod.cpu_cores, pod.cpu_limit_cores) }}</small></div>
          <div><dt>Memory</dt><dd>{{ bytes(pod.memory_bytes) }}</dd><small>{{ ofLimit(pod.memory_bytes, pod.memory_limit_bytes) }}</small></div>
          <div><dt>Restarts</dt><dd :class="{ warn: restarts > 0 }">{{ restarts }}</dd><small>not counting the reboot's</small></div>
          <div><dt>Network</dt><dd>{{ rate((pod.net_rx_bytes_per_s ?? 0) + (pod.net_tx_bytes_per_s ?? 0)) }}</dd><small>in and out</small></div>
          <div><dt>Running for</dt><dd>{{ duration(pod.age_seconds) }}</dd></div>
          <div><dt>Deployed</dt><dd>{{ pod.deploy_age_seconds != null ? `${duration(pod.deploy_age_seconds)} ago` : '—' }}</dd></div>
        </dl>
        <div class="lap" aria-hidden="true"><i :style="{ width: `${(lap * 100).toFixed(1)}%` }" /></div>
      </section>
      <section v-else-if="total" key="overview" class="bld" aria-live="polite">
        <div class="cap">WALKTHROUGH · OVERVIEW</div>
        <div class="title">The whole city</div>
        <div class="sub">{{ total }} buildings, one for each app's pod. Next lap starts in a moment.</div>
        <div class="lap" aria-hidden="true"><i :style="{ width: `${(lap * 100).toFixed(1)}%` }" /></div>
      </section>
    </Transition>
  </div>
</template>

<style scoped>
/* Sized in container units like the tour's info panel (1cqh = 1% of the view's height), so a 1080p screen by the
   server gets type readable from across the room. */
.wh {
  position: absolute;
  inset: 0;
  pointer-events: none;
  z-index: 2;
  font-family: 'JetBrains Mono Variable', 'SF Mono', Menlo, monospace;
  color: #a9eefc;
}
section {
  position: absolute;
  box-sizing: border-box;
  background: rgb(2 12 16 / 88%);
  border: 1px solid rgb(90 220 255 / 32%);
  border-radius: 8px;
  box-shadow: 0 0 24px rgb(60 200 255 / 8%) inset;
  padding: max(10px, 1.6cqh) max(12px, 1.9cqh);
  line-height: 1.3;
}
.cap {
  font-size: max(10px, 1.3cqh);
  letter-spacing: 0.16em;
  color: #49b3cf;
}
.srv {
  left: 12px;
  top: 34px;
  width: min(25cqw, 46cqh);
  font-size: max(11px, 1.6cqh);
}
.big {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: max(10px, 1.6cqh);
  margin-top: 0.6em;
}
.m {
  display: flex;
  flex-direction: column;
}
.m .k {
  font-size: max(10px, 1.3cqh);
  letter-spacing: 0.12em;
  color: #6fe7ff;
}
.m .v {
  font-size: max(30px, 7.2cqh);
  font-weight: 750;
  line-height: 1;
  color: #fff;
  text-shadow: 0 0 10px rgb(80 220 255 / 35%);
}
.m .v small {
  font-size: 0.45em;
  margin-left: 0.1em;
  color: #8fd8ea;
}
.m .s {
  margin-top: 0.25em;
  font-size: max(10px, 1.35cqh);
  color: #8fd8ea;
}
.m .sp {
  margin-top: 0.5em;
  --accent: #4db8ff;
  --line-2: rgb(90 220 255 / 25%);
}
.v.warn,
dd.warn {
  color: #ffc24a !important;
}
.v.bad,
dd.bad {
  color: #ff6b5a !important;
}
.rows {
  margin: 0.8em 0 0;
  display: grid;
  gap: 0.25em;
}
.rows div {
  display: flex;
  justify-content: space-between;
  gap: 1em;
  border-top: 1px solid rgb(90 220 255 / 12%);
  padding-top: 0.25em;
}
.rows dt {
  color: #6fe7ff;
}
.rows dd {
  margin: 0;
  color: #dffbff;
}
.foot {
  margin-top: 0.6em;
  font-size: max(9px, 1.1cqh);
  color: #49b3cf;
}
.bld {
  right: 12px;
  top: 12px;
  width: min(30cqw, 56cqh);
  font-size: max(12px, 1.8cqh);
}
.bld .title {
  margin-top: 0.3em;
  font-size: max(19px, 3.8cqh);
  font-weight: 750;
  line-height: 1.1;
  color: #fff;
  overflow-wrap: anywhere;
}
.bld .sub {
  margin-top: 0.2em;
  font-size: max(11px, 1.45cqh);
  color: #8fd8ea;
  overflow-wrap: anywhere;
}
.bld .st {
  margin-top: 0.5em;
  display: flex;
  align-items: center;
  gap: 0.5em;
  color: #dffbff;
}
.bld .st i {
  width: 0.8em;
  height: 0.8em;
  border-radius: 2px;
  display: inline-block;
}
.bld .grid {
  margin: 0.7em 0 0;
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 0.6em 1em;
}
.bld .grid dt {
  font-size: max(10px, 1.25cqh);
  letter-spacing: 0.12em;
  text-transform: uppercase;
  color: #6fe7ff;
}
.bld .grid dd {
  margin: 0.1em 0 0;
  font-size: max(15px, 2.7cqh);
  font-weight: 700;
  color: #fff;
}
.bld .grid small {
  display: block;
  font-size: max(9px, 1.15cqh);
  color: #49b3cf;
}
.lap {
  margin-top: 0.9em;
  height: 3px;
  border-radius: 2px;
  background: rgb(90 220 255 / 16%);
  overflow: hidden;
}
.lap i {
  display: block;
  height: 100%;
  background: #4db8ff;
}
/* On the page the view's buttons are along the top right. */
.wh.low .bld {
  top: 46px;
}
/* Phones: the building card only, along the bottom. */
.wh.lite .bld {
  top: auto;
  bottom: 12px;
  left: 12px;
  right: 12px;
  width: auto;
}
.wh-card-enter-active,
.wh-card-leave-active {
  transition: opacity 0.35s ease;
}
.wh-card-enter-from,
.wh-card-leave-to {
  opacity: 0;
}
</style>
