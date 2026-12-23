<script setup lang="ts">
// The cluster map's 3D view: every pod as a hexagonal column on a dark grid floor, laid out in the same
// honeycomb as the 2D map. Ported from the ambient display's "Cluster 3D" slide (MCheli/ambient-display,
// web/slides/server3d.js), with the camera under the user's control and an optional auto tour.
// The pods are buildings of a small city (utils/map3dCity.ts). Everything below is on screen at all times:
//   colour        the pod's status and nothing else, steady: green healthy, yellow starting, orange not ready,
//                 red failing, gray completed. Never the 2D map's metric buttons, never cycling.
//   height        memory in use (log scale); a dashed wire scaffold above it up to the memory limit (headroom)
//   windows       CPU: more lit windows = more CPU (log scale over the cluster), steady warm white
//   roof pips     restarts (not counting the node boot's): a stacked tier each up to 5, a spire for more
//   antenna       log lines per minute over the last 15 min (/api/logs3d, polled every minute while shown);
//                 its tip white, amber if any warnings, red if any errors; a dark stub for a quiet pod
//   roof crown    the band round the roof edge: brighter = more network traffic (rx + tx, log scale)
//   plaques       the numbers (CPU, MEM, restarts, logs/min) on the sides of the buildings near the camera or
//                 in the namespace shown, culled where they would overlap the labels; few on phones
//   glow          a failing pod's building pulses
//   red ring      fast double pulse at the foot: a pod restarting now (the API's `restarting`, which leaves
//                 out the restarts a node boot causes); the same in every colour view, rate fixed
//   teal ring     one slow ring: its workload was rolled out in the last 30 min (utils/map3d recentlyDeployed;
//                 not finished Jobs, not pods the node boot recreated). Healthy, settled pods have no ring.
//   beam          a light beam up from a pod that's not ready (amber) or failing (red)
//   ◆ marker      over a namespace that alerts mentioned in the last 24 h
//   blue          the namespace being shown (the tour stop, or the picked pod's namespace): its floor pads lit and
//                 outlined in blue, the other namespaces dimmed a little, the info panel's heading barred in blue;
//                 and one blue ripple across the floor from its centre once the camera has got there
//                 (utils/ripple.ts; from the scene's centre at an overview stop). Never from the moving camera.
// Nothing else moves on its own (no scan bands up the columns): motion always means one of these.
// While the auto tour is on, an info panel on the right says what the stop is (utils/nsInfo.ts): at a namespace
// its description, pods and health, memory and CPU, restarts, last deploy, Argo CD state, age and its alert
// incidents with their triage notes; at an overview stop the whole server. The camera keeps the namespace in the
// part of the screen the panel leaves free (a view offset).
// The tour's order comes from utils/tour.ts: mostly what is active now (failing or not-ready pods, alerts, a deploy
// in the last 6 h, and each live session's drone as a stop of its own, where the camera follows the drone and the
// panel shows what the session is working on), a quiet namespace now and then, the overview every fifth stop.
// three.js r170 is vendored in vendor/three (MIT). Nuxt loads this component (and three.js with it) only
// when someone picks 3D. Each kind of mark is one instanced draw; the render loop runs only while the view
// is on screen and the tab is visible, and everything is disposed when the view closes.
import * as THREE from '~~/vendor/three/three.module.min.js'
import { ago, bytes, cores, duration } from '~/utils/format'
import { makeScale, position, NO_DATA } from '~/utils/honeycomb'
import { alertCounts, alertLists, alertWhen, cameraStops, columnHeight, cssRgb, rayColumn, recentlyDeployed, reviewWord, ringKind, sortNamespaces, worldLayout, type Cell, type Cluster3D, type NsAlert } from '~/utils/map3d'
import { deployTimes, isLiveDrone, newTour, nextStop } from '~/utils/tour'
import { clusterInfo, namespaceInfo } from '~/utils/nsInfo'
import { KIOSK_IDLE_MS } from '~/utils/mapView'
import { timeAt, walkAt, walkPlan, walkRoute, type WalkPlan } from '~/utils/walkthrough'
import { RIPPLE_REACH, armRipple, cancelRipple, newRipple, rippleRadius, stepRipple } from '~/utils/ripple'
import { SceneLayers, type LayerData } from '~/utils/map3dLayers'
import { SLAB_T } from '~/utils/map3dHost'
import { PHASE_CSS, PHASE_WORD, PLACE_RGB, activity, agentFacts, type Agent } from '~/utils/map3dAgents'
import { STATUS_3D, STATUS_ORDER, TIP_RGB, antennaHeight, buildingStatus, cpuScale, crownLevel, logIndex, podLogsOf, memoryScale, netOf, plaqueLines, restartPips, statusCounts, tipKind, windowLevel, type PodLogs } from '~/utils/map3dCity'

const props = defineProps<{
  namespaces: any[]
  selectedUid: string | null
  /** Phone or other small device: fewer pixels drawn, no HUD key. */
  lite?: boolean
  /** Kiosk page: always tours, and picks the tour up again after a minute without input. */
  kiosk?: boolean
  /** Offer the Full screen button (the browser has the Fullscreen API). */
  canFullscreen?: boolean
  fullscreen?: boolean
  /** Kept alive under the 2D phase of the kiosk cycle: hidden, nothing drawn, the scene and its WebGL context kept. */
  hidden?: boolean
  /** Framed by the ambient display while its slide is off screen: nothing drawn, the tour resumes when shown. */
  paused?: boolean
  /** The ambient display's privacy mode: the info panel's alerts show their count only (utils/embed.ts). */
  privacy?: boolean
  /** The rest of /api/map (totals, node boot time) for the info panel's overview stops. */
  map?: any
  /** Signed in: a drone's panel links to its session page (/sessions/<name>). */
  signedIn?: boolean
  /** Walkthrough (utils/walkthrough.ts): one building at a time through the whole city, with the R630's CPU and
   *  memory on screen (Map3DWalkHud). Replaces the auto tour while on; input holds it for WALK_IDLE_MS. */
  walk?: boolean
  /** The Walkthrough button's state (on or off), or null when the URL turned the walk on and there is no button. */
  walkButton?: boolean | null
}>()
const emit = defineEmits<{
  select: [pod: any]
  // A tap on empty space (no column under it): the map closes an open details panel.
  deselect: []
  hover: [pod: any | null, clientX: number, clientY: number]
  unsupported: []
  fullscreen: []
  // The auto tour went on or off (the page's mode cycle runs alongside it).
  touring: [on: boolean]
  // The Walkthrough button: the page turns the walk on (and full screen) or off.
  walk: []
}>()

const root = ref<HTMLElement | null>(null)
const labelsEl = ref<HTMLElement | null>(null)
const touring = ref(true)
const trackName = ref<string | null>(null)
// The drone the tour is following now (a session stop), or null.
const tourDrone = ref<string | null>(null)
const fps = ref(0)
const ALERT_WINDOW_S = 24 * 3600
const alertsByNs = ref<Record<string, number>>({})
let alertList: any[] = []
// Alert incidents (a failure and its recovery joined, with the triage note), when /api/alerts/incidents answers.
let incidentList: any[] | null = null
const alertItems = shallowRef<Record<string, NsAlert[]>>({})
// Argo CD's deploy history (/api/deploys), for the panel's "last deploy" and what it changed.
const deploys = shallowRef<any[]>([])
// The tour stop the info panel is about: a namespace, or null for an overview stop. A new key fades it in again.
const infoStop = ref<{ ns: string | null; key: number; host?: boolean; agent?: string } | null>(null)
const infoNow = ref(Date.now())
const info = computed(() => {
  const s = infoStop.value
  if (s?.agent) {
    const a = agentsData.value.find((x) => x.name === s.agent)
    return a ? { kind: 'agent' as const, agent: a, facts: agentFacts(a, agoIso) } : null
  }
  if (!s || props.lite) return null
  if (s.host) return { kind: 'host' as const }
  if (s.ns == null) return clusterInfo({ ...(props.map ?? {}), namespaces: props.namespaces }, { deploys: deploys.value, alertsByNs: alertsByNs.value })
  const ns = (props.namespaces ?? []).find((x: any) => x.name === s.ns)
  if (!ns) return null
  return namespaceInfo(ns, { deploys: deploys.value, alerts: alertItems.value[s.ns] ?? [], alertCount: alertsByNs.value[s.ns] ?? 0, nowMs: infoNow.value })
})
const agoIso = (iso: string | null | undefined) => ago(iso, infoNow.value)
// The agents layer (utils/map3dAgents.ts): its sessions as the last poll saw them, and the drone picked (its panel).
const agentsData = shallowRef<Agent[]>([])
const agentsNote = ref('')
const agentSel = ref<string | null>(null)
const placeCss = (p: string) => `rgb(${(PLACE_RGB[p] ?? PLACE_RGB['mac-mini']).map((v) => Math.round(v * 255)).join(' ')})`

// The host and network layers in this same scene (utils/map3dLayers.ts: the chassis slab under the honeycomb,
// the uplink and the links between apps). The page can switch each off (remembered); the kiosk shows both.
let layers: SceneLayers | null = null
const layerData = shallowRef<LayerData>({ host: null, net: null })
const LAYERS_KEY = 'map3d.layers'
const layerShow = ref({ host: true, net: true, agents: true })
function toggleLayer(k: 'host' | 'net' | 'agents') {
  layerShow.value = { ...layerShow.value, [k]: !layerShow.value[k] }
  layers?.setVisible(layerShow.value.host, layerShow.value.net, layerShow.value.agents)
  if (k === 'agents' && !layerShow.value.agents && infoStop.value?.agent) closeAgent()
  try {
    localStorage.setItem(LAYERS_KEY, JSON.stringify(layerShow.value))
  } catch {}
}

// ------------------------------------------------------------------ shaders (as on the ambient slide)
// aNs: the namespace's index; uSel the shown namespace's (-1 none), uSelAmt how far the others are dimmed (0..1).
// aDet: the building's details drawn on its sides: x = share of windows lit (CPU), y = roof crown (network).
const COLUMN_VS = `
attribute vec2 aPos; attribute float aH; attribute vec3 aCol; attribute vec2 aFx; attribute float aNs; attribute vec2 aDet;
uniform float uSel; uniform float uSelAmt;
varying vec3 vCol; varying vec3 vN; varying float vY; varying vec3 vW; varying vec2 vFx; varying float vDim;
varying vec2 vDet; varying vec3 vLoc; varying float vH; varying vec2 vSeed;
void main() {
  vec3 p = position; vY = p.y; p.y *= aH;
  vW = vec3(p.x + aPos.x, p.y, p.z + aPos.y);
  vCol = aCol; vN = normal; vFx = aFx; vDet = aDet; vLoc = position; vH = aH; vSeed = aPos;
  vDim = uSelAmt * step(0.5, abs(aNs - uSel));
  gl_Position = projectionMatrix * viewMatrix * vec4(vW, 1.0);
}`
// Windows: 2 per face per floor (0.3 high); which ones are lit is fixed per window (a hash), so more CPU lights more
// of the same windows instead of reshuffling them. Seen from far away they fade into a warm tint of the same share.
const COLUMN_FS = `
uniform float uTime; uniform vec3 uCam; uniform vec3 uFog; uniform vec2 uFogRange;
varying vec3 vCol; varying vec3 vN; varying float vY; varying vec3 vW; varying vec2 vFx; varying float vDim;
varying vec2 vDet; varying vec3 vLoc; varying float vH; varying vec2 vSeed;
float hash(vec3 p) { p = fract(p * vec3(0.1031, 0.1030, 0.0973)); p += dot(p, p.yxz + 33.33); return fract((p.x + p.y) * p.z); }
void main() {
  vec3 n = normalize(vN);
  float top = step(0.5, n.y);
  float diff = 0.38 + 0.62 * max(dot(n, normalize(vec3(0.45, 0.85, 0.3))), 0.0);
  vec3 c = vCol * diff * mix(0.35 + 0.65 * vY, 1.25, top);
  vec3 V = normalize(uCam - vW);
  c += vCol * pow(1.0 - max(dot(n, V), 0.0), 3.0) * 0.55;
  if (top < 0.5) {
    float y = vY * vH;
    float seg = mod(atan(vLoc.x, vLoc.z) / 1.0471976 + 6.0, 6.0);
    float face = floor(seg);
    float u = fract(seg) * 2.0;
    float f = (y - 0.12) / 0.3;
    float fv = fract(f);
    float fu = fract(u);
    float win = step(0.2, fu) * step(fu, 0.8) * step(0.28, fv) * step(fv, 0.82) * step(0.0, f) * step(y, vH - 0.2);
    float lit = step(hash(vec3(face * 5.0 + floor(u), floor(f), vSeed.x * 3.7 + vSeed.y * 1.3)), vDet.x);
    float near = 1.0 - smoothstep(0.3, 0.7, fwidth(f));
    vec3 warm = vec3(1.0, 0.85, 0.6);
    c = mix(c, mix(c * 0.4, warm * 1.1, lit), win * near);
    c += warm * vDet.x * 0.16 * (1.0 - near) * step(y, vH - 0.2);
    // The crown: a band round the roof edge, dim at no traffic, bright white at the most.
    float band = step(vH - 0.12, y) * step(0.3, vH);
    c = mix(c, vec3(0.82, 0.93, 1.0) * (0.18 + 1.15 * vDet.y), band * 0.9);
  }
  c += vCol * vFx.x * (0.35 + 0.25 * sin(uTime * 3.0));
  c *= mix(1.0, 0.45, vFx.y) * mix(1.0, 0.62, vDim);
  float fog = smoothstep(uFogRange.x, uFogRange.y, length(uCam - vW));
  gl_FragColor = vec4(mix(c, uFog, fog), 1.0);
}`
const EDGE_VS = `
attribute vec2 aPos; attribute float aH; attribute vec3 aCol; attribute vec2 aFx; attribute float aNs;
uniform float uSel; uniform float uSelAmt;
varying vec3 vCol; varying vec3 vW; varying float vY;
void main() {
  vec3 p = position; vY = p.y; p.y *= aH;
  vW = vec3(p.x * 1.004 + aPos.x, p.y, p.z * 1.004 + aPos.y);
  vCol = mix(aCol, vec3(1.0), 0.35) * mix(1.0, 0.5, aFx.y) * mix(1.0, 0.55, uSelAmt * step(0.5, abs(aNs - uSel)));
  gl_Position = projectionMatrix * viewMatrix * vec4(vW, 1.0);
}`
const EDGE_FS = `
uniform vec3 uCam; uniform vec2 uFogRange;
varying vec3 vCol; varying vec3 vW; varying float vY;
void main() {
  float fog = smoothstep(uFogRange.x, uFogRange.y, length(uCam - vW));
  gl_FragColor = vec4(vCol * (0.35 + 0.65 * vY) * (1.0 - fog), 1.0);
}`
// aRing: rate (cycles/s), phase, how far it grows; the slow teal ring fades in and out, the red one starts bright.
const RING_VS = `
attribute vec2 aPos; attribute vec3 aRing; attribute vec3 aCol;
uniform float uTime; varying float vA; varying vec3 vCol;
void main() {
  float k = fract(uTime * aRing.x + aRing.y);
  vA = aRing.z > 2.0 ? sin(3.14159 * k) : (1.0 - k) * (1.0 - k);
  vCol = aCol;
  vec3 p = position * (1.0 + k * aRing.z);
  gl_Position = projectionMatrix * viewMatrix * vec4(p.x + aPos.x, 0.04, p.z + aPos.y, 1.0);
}`
const RING_FS = `
varying float vA; varying vec3 vCol;
void main() { gl_FragColor = vec4(vCol * vA, 1.0); }`
// Red: two rings 0.4 s apart, 1.25 pulses/s. Teal: one ring every 4 s, growing further.
const RINGS = {
  restarting: { col: [1, 0.3, 0.2], rate: 1.25, grow: 1.5, phases: [0, 0.5] },
  deployed: { col: [0.15, 0.85, 0.75], rate: 0.25, grow: 2.6, phases: [0] },
} as const
// The memory limit's scaffold: the column's edges from its roof up to the limit's height, dashed on the uprights.
const SCAFFOLD_VS = `
attribute vec2 aPos; attribute float aH; attribute float aTop; attribute float aNs;
uniform float uSel; uniform float uSelAmt;
varying float vA; varying vec3 vW; varying float vT;
void main() {
  vT = position.y;
  vA = step(aH + 0.08, aTop) * mix(1.0, 0.4, uSelAmt * step(0.5, abs(aNs - uSel)));
  vW = vec3(position.x * 1.01 + aPos.x, mix(aH, aTop, position.y), position.z * 1.01 + aPos.y);
  gl_Position = projectionMatrix * viewMatrix * vec4(vW, 1.0);
}`
const SCAFFOLD_FS = `
uniform vec3 uCam; uniform vec2 uFogRange; varying float vA; varying vec3 vW; varying float vT;
void main() {
  float dash = vT > 0.999 ? 1.0 : step(0.001, vT) * step(0.45, fract(vW.y * 3.0));
  float fog = smoothstep(uFogRange.x, uFogRange.y, length(uCam - vW));
  gl_FragColor = vec4(vec3(0.62, 0.78, 0.88) * 0.5 * vA * dash * (1.0 - fog), 1.0);
}`
// Roof parts, one draw: restart pips (stacked tiers), the spire for many restarts and the antenna masts.
// aShape: radius, height, height above the roof, taper (1 = to a point).
const ROOF_VS = `
attribute vec2 aPos; attribute float aBase; attribute vec4 aShape; attribute vec3 aCol; attribute float aNs;
uniform float uSel; uniform float uSelAmt;
varying vec3 vCol; varying vec3 vN; varying vec3 vW; varying float vDim;
void main() {
  float r = aShape.x * (1.0 - position.y * aShape.w);
  vW = vec3(position.x * r + aPos.x, aBase + aShape.z + position.y * aShape.y, position.z * r + aPos.y);
  vCol = aCol; vN = normal;
  vDim = uSelAmt * step(0.5, abs(aNs - uSel));
  gl_Position = projectionMatrix * viewMatrix * vec4(vW, 1.0);
}`
const ROOF_FS = `
uniform vec3 uCam; uniform vec3 uFog; uniform vec2 uFogRange;
varying vec3 vCol; varying vec3 vN; varying vec3 vW; varying float vDim;
void main() {
  vec3 n = normalize(vN);
  float diff = 0.45 + 0.55 * max(dot(n, normalize(vec3(0.45, 0.85, 0.3))), 0.0);
  vec3 c = vCol * diff * mix(1.0, 0.6, vDim);
  float fog = smoothstep(uFogRange.x, uFogRange.y, length(uCam - vW));
  gl_FragColor = vec4(mix(c, uFog, fog), 1.0);
}`
// The antenna tips: small glowing points (additive), steady.
const TIP_VS = `
attribute vec2 aPos; attribute float aBase; attribute float aLen; attribute vec3 aCol;
varying vec3 vCol; varying vec3 vW;
void main() {
  vCol = aCol;
  vW = vec3(position.x * 0.24 + aPos.x, aBase + aLen + position.y * 0.24, position.z * 0.24 + aPos.y);
  gl_Position = projectionMatrix * viewMatrix * vec4(vW, 1.0);
}`
const TIP_FS = `
uniform vec3 uCam; uniform vec2 uFogRange; varying vec3 vCol; varying vec3 vW;
void main() {
  float fog = smoothstep(uFogRange.x, uFogRange.y, length(uCam - vW));
  gl_FragColor = vec4(vCol * 1.3 * (1.0 - fog), 1.0);
}`
// Where on the roof the antenna stands (off centre, clear of the pips), and the pips' tier sizes.
const MAST_AT = [0.47, -0.24]
const PIP_R = [0.42, 0.36, 0.3, 0.24, 0.18]
const PIP_RGB = [0.78, 0.83, 0.88]
const MAST_RGB = [0.42, 0.46, 0.5]
const PLAQUE_NEAR = 26
const BEAM_VS = `
attribute vec2 aPos; attribute float aBase; attribute vec3 aCol; attribute float aR;
varying vec3 vCol; varying float vY;
void main() {
  vY = position.y;
  vCol = aCol;
  vec3 p = vec3(position.x * aR + aPos.x, aBase + position.y * 16.0, position.z * aR + aPos.y);
  gl_Position = projectionMatrix * viewMatrix * vec4(p, 1.0);
}`
const BEAM_FS = `
uniform float uTime; varying vec3 vCol; varying float vY;
void main() {
  float a = pow(1.0 - vY, 2.2) * (0.55 + 0.45 * sin(uTime * 4.0));
  gl_FragColor = vec4(vCol * a, 1.0);
}`
// The shown namespace's pads glow steadily in the selection blue; the others' are dimmed with their columns.
const PAD_VS = `
attribute vec2 aPos; attribute vec3 aCol; attribute float aNs;
uniform float uSel; uniform float uSelAmt;
varying vec3 vCol; varying vec3 vW;
void main() {
  float on = 1.0 - step(0.5, abs(aNs - uSel));
  vCol = aCol * mix(1.0, 0.5, uSelAmt * (1.0 - on)) + vec3(0.07, 0.17, 0.26) * uSelAmt * on;
  vW = vec3(position.x + aPos.x, 0.012, position.z + aPos.y);
  gl_Position = projectionMatrix * viewMatrix * vec4(vW, 1.0);
}`
const PAD_FS = `
uniform vec3 uCam; uniform vec2 uFogRange; varying vec3 vCol; varying vec3 vW;
void main() {
  float fog = smoothstep(uFogRange.x, uFogRange.y, length(uCam - vW));
  gl_FragColor = vec4(vCol * (1.0 - fog), 1.0);
}`
// A steady blue hexagon outline round every pad of the shown namespace (none on the others).
const OUTLINE_VS = `
attribute vec2 aPos; attribute float aNs;
uniform float uSel; uniform float uSelAmt; varying float vA;
void main() {
  vA = uSelAmt * (1.0 - step(0.5, abs(aNs - uSel)));
  gl_Position = projectionMatrix * viewMatrix * vec4(position.x * 1.02 + aPos.x, 0.03, position.z * 1.02 + aPos.y, 1.0);
}`
const OUTLINE_FS = `
uniform vec3 uSelCol; varying float vA;
void main() { gl_FragColor = vec4(uSelCol * 0.85 * vA, 1.0); }`
const FLOOR_VS = `
varying vec3 vW;
void main() { vec4 w = modelMatrix * vec4(position, 1.0); vW = w.xyz; gl_Position = projectionMatrix * viewMatrix * w; }`
// uRipple: the one-shot ripple's origin (x, z) and radius (negative: none running), from utils/ripple.ts.
const FLOOR_FS = `
uniform vec3 uFocus; uniform float uTime; uniform vec3 uBg; uniform float uFar; uniform vec3 uRipple; uniform vec3 uSelCol;
varying vec3 vW;
float grid(vec2 p, float w) { vec2 g = abs(fract(p - 0.5) - 0.5) / fwidth(p); return 1.0 - min(min(g.x, g.y) / w, 1.0); }
void main() {
  float d = length(vW.xz - uFocus.xz);
  float fade = 1.0 - smoothstep(uFar * 0.25, uFar, d);
  float minor = grid(vW.xz / 2.0, 1.0), major = grid(vW.xz / 10.0, 1.4);
  vec3 c = uBg + vec3(0.05, 0.42, 0.5) * (minor * 0.22 + major * 0.5) * fade;
  if (uRipple.z >= 0.0) {
    float r = uRipple.z;
    float ring = (1.0 - smoothstep(0.0, 2.2, abs(length(vW.xz - uRipple.xy) - r))) * (1.0 - r / ${RIPPLE_REACH.toFixed(1)});
    c += uSelCol * ring * (0.32 + 0.4 * (minor + major)) * max(fade, 0.3);
  }
  gl_FragColor = vec4(c, 1.0);
}`
// The selection blue: the ripple, the shown namespace's pads and outline, and the info panel's heading bar (CSS).
const SEL_RGB = [0.3, 0.72, 1.0]

const smooth = (cur: number, target: number, rate: number, dt: number) => cur + (target - cur) * (1 - Math.exp(-rate * dt))
const esc = (s: string) => s.replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' })[c]!)
const FOCUS_S = 12 // seconds per tour stop: time to read the info panel from across the room
const BG = new THREE.Vector3(0.008, 0.02, 0.028)

// ------------------------------------------------------------------ renderer and the parts that outlive a refresh
let renderer: any = null
let scene: any = null
let camera: any = null
let floorMat: any = null
let floorGeo: any = null
const common = {
  uTime: { value: 0 },
  uCam: { value: new THREE.Vector3() },
  uFog: { value: BG.clone() },
  uFogRange: { value: new THREE.Vector2(60, 160) },
  uSel: { value: -1 },
  uSelAmt: { value: 0 },
  uSelCol: { value: new THREE.Vector3(...SEL_RGB) },
}
// Shared geometries (built once).
let prism: any = null
let prismEdges: any = null
let padBase: any = null
let ringBase: any = null
let beamBaseGeo: any = null
let markerGeo: any = null
let roofBase: any = null
const mats: Record<string, any> = {}
let selEdges: any = null
let hoverEdges: any = null
let walkEdges: any = null

// ------------------------------------------------------------------ what one refresh of the data builds
type Built = {
  key: string
  cells: (Cell & { cluster: Cluster3D<any> })[]
  clusters: Cluster3D<any>[]
  width: number
  height: number
  objects: any[]
  geos: any[]
  attrs: Record<string, any>
  aH: Float32Array
  aCol: Float32Array
  aFx: Float32Array
  aDet: Float32Array
  hTarget: Float32Array
  colTarget: Float32Array
  delay: Float32Array
  beamIdx: number[]
  beamBase: Float32Array | null
  beamAttr: any
  markers: any[]
  anchors: { c: Cluster3D<any>; div: HTMLElement; pos: any; w: number; h: number; op: number }[]
  /** Number plaques by cell index, made the first time one is shown. */
  plaques: Map<number, { div: HTMLElement; html: string; w: number; h: number; op: number }>
}
let built: Built | null = null
// The roof details (pips, spires, masts, tips): rebuilt on their own when the numbers change (every map
// refresh, every log poll) without rebuilding the columns. follow: roof-standing parts whose base tracks aH.
type Details = { objects: any[]; geos: any[]; follow: { idx: number[]; arr: Float32Array; attr: any }[] }
let details: Details | null = null
// Log counts per "namespace/pod" (/api/logs3d), null until the first answer or while OpenSearch is down.
const podLogs = shallowRef<Map<string, PodLogs> | null>(null)
// The building key's details: open on the kiosk and in full screen; on the page a click away (remembered).
const KEY_KEY = 'map3d.key'
const keyOpen = ref(false)
const keyShown = computed(() => !!props.kiosk || !!props.fullscreen || keyOpen.value)
function toggleKey() {
  keyOpen.value = !keyOpen.value
  try {
    localStorage.setItem(KEY_KEY, keyOpen.value ? 'open' : 'closed')
  } catch {}
}
// Live status counts for the HUD key's colour legend.
const counts = computed(() => statusCounts((props.namespaces ?? []).flatMap((ns: any) => ns.pods)))
const heightsByUid = new Map<string, number>()
const labelOp = new Map<string, number>()

function layoutKey(list: any[]) {
  return list.map((ns) => `${ns.name}:${ns.pods.map((p: any) => p.uid).join(',')}`).join('|')
}

function clearDetails() {
  if (!details) return
  for (const o of details.objects) scene.remove(o)
  for (const g of details.geos) g.dispose()
  details = null
}

function clearBuilt() {
  clearDetails()
  if (!built) return
  // Only the pods on screen now: replaced pods' heights would pile up over days on a kiosk.
  heightsByUid.clear()
  built.cells.forEach((c, i) => heightsByUid.set(c.pod.uid, built!.aH[i]))
  labelOp.clear()
  for (const a of built.anchors) labelOp.set(a.c.ns.name, a.op)
  for (const o of built.objects) scene.remove(o)
  for (const g of built.geos) g.dispose()
  if (labelsEl.value) labelsEl.value.innerHTML = ''
  built = null
}

function build() {
  if (!scene) return
  const list = sortNamespaces(props.namespaces ?? []).filter((ns: any) => ns.pods.length)
  clearBuilt()
  if (!list.length) return
  const layout = worldLayout(list)
  const cells = layout.clusters.flatMap((c) => c.cells.map((q) => ({ ...q, cluster: c })))
  const n = cells.length
  const objects: any[] = []
  const geos: any[] = []
  const keep = <T,>(g: T) => (geos.push(g), g)

  const aPos = new Float32Array(n * 2)
  const aH = new Float32Array(n)
  const aCol = new Float32Array(n * 3)
  const aFx = new Float32Array(n * 2)
  const aDet = new Float32Array(n * 2)
  const hTarget = new Float32Array(n)
  const colTarget = new Float32Array(n * 3)
  const delay = new Float32Array(n)
  const aNs = new Float32Array(n)
  const mem = memoryScale(list.flatMap((ns: any) => ns.pods))
  const nodata = cssRgb(NO_DATA)
  cells.forEach((c, i) => {
    aPos[i * 2] = c.x
    aPos[i * 2 + 1] = c.z
    hTarget[i] = columnHeight(c.pod.memory_bytes == null ? null : position(c.pod.memory_bytes, mem))
    aH[i] = heightsByUid.get(c.pod.uid) ?? 0
    delay[i] = heightsByUid.has(c.pod.uid) ? 0 : Math.hypot(c.x, c.z) * 0.035
    aFx[i * 2 + 1] = c.pod.health === 'done' ? 1 : 0
    aNs[i] = layout.clusters.indexOf(c.cluster)
    aCol.set(nodata, i * 3)
  })
  const attrs: Record<string, any> = {
    aPos: new THREE.InstancedBufferAttribute(aPos, 2),
    aNs: new THREE.InstancedBufferAttribute(aNs, 1),
    aH: new THREE.InstancedBufferAttribute(aH, 1),
    aCol: new THREE.InstancedBufferAttribute(aCol, 3),
    aFx: new THREE.InstancedBufferAttribute(aFx, 2),
    aDet: new THREE.InstancedBufferAttribute(aDet, 2),
    // The memory limit's height per column (-1: none), filled in by applyDetails.
    aTop: new THREE.InstancedBufferAttribute(new Float32Array(n).fill(-1), 1),
  }
  const instanced = (base: any, names: string[], count = n) => {
    const g = keep(new THREE.InstancedBufferGeometry().copy(base))
    for (const k of names) g.setAttribute(k, attrs[k])
    g.instanceCount = count
    return g
  }
  const add = (o: any) => {
    o.frustumCulled = false
    scene.add(o)
    objects.push(o)
    return o
  }
  add(new THREE.Mesh(instanced(prism, ['aPos', 'aH', 'aCol', 'aFx', 'aNs', 'aDet']), mats.column))
  add(new THREE.LineSegments(instanced(prismEdges, ['aPos', 'aH', 'aCol', 'aFx', 'aNs']), mats.edge))
  // Scaffolds: built with the columns because they share the columns' attributes (disposing a geometry frees its
  // attributes' GL buffers, so it must go with them); applyDetails only refills aTop. Collapsed (vA = 0) where
  // there's no limit or it is no higher than the roof.
  add(new THREE.LineSegments(instanced(prismEdges, ['aPos', 'aH', 'aNs', 'aTop']), mats.scaffold))

  // Floor pads: a faint hexagon under every pod, amber for namespaces alerts mentioned; and the outlines that
  // light up round the shown namespace's pads.
  {
    const pc = new Float32Array(n * 3)
    cells.forEach((c, i) => pc.set(alertsByNs.value[c.cluster.ns.name] ? [0.22, 0.14, 0.02] : [0.03, 0.14, 0.17], i * 3))
    const g = keep(new THREE.InstancedBufferGeometry().copy(padBase))
    g.setAttribute('aPos', attrs.aPos)
    g.setAttribute('aNs', attrs.aNs)
    g.setAttribute('aCol', new THREE.InstancedBufferAttribute(pc, 3))
    g.instanceCount = n
    add(new THREE.Mesh(g, mats.pad))
    add(new THREE.Mesh(instanced(ringBase, ['aPos', 'aNs']), mats.outline))
  }

  // Rings (utils/map3d ringKind, the same in every colour view): red and fast for a pod restarting now,
  // one slow teal ring for a workload rolled out in the last 30 min; none for the rest.
  const ringList = cells.flatMap((c, i) => {
    const kind = ringKind(c.pod, props.map)
    return kind ? RINGS[kind].phases.map((ph) => ({ c, ring: RINGS[kind], ph: ph + ((i * 0.137) % 1) })) : []
  })
  if (ringList.length) {
    const m = ringList.length
    const rp = new Float32Array(m * 2)
    const rr = new Float32Array(m * 3)
    const rc = new Float32Array(m * 3)
    ringList.forEach(({ c, ring, ph }, j) => {
      rp.set([c.x, c.z], j * 2)
      rr.set([ring.rate, ph, ring.grow], j * 3)
      rc.set(ring.col, j * 3)
    })
    const g = keep(new THREE.InstancedBufferGeometry().copy(ringBase))
    g.setAttribute('aPos', new THREE.InstancedBufferAttribute(rp, 2))
    g.setAttribute('aRing', new THREE.InstancedBufferAttribute(rr, 3))
    g.setAttribute('aCol', new THREE.InstancedBufferAttribute(rc, 3))
    g.instanceCount = m
    add(new THREE.Mesh(g, mats.ring))
  }

  // Beams over pods that are not ready or failing: a bright core and a soft halo each.
  const troubled = cells.map((c, i) => ({ c, i })).filter(({ c }) => c.pod.health === 'bad' || c.pod.health === 'warn')
  let beamBase: Float32Array | null = null
  let beamAttr: any = null
  const beamIdx: number[] = []
  if (troubled.length) {
    const m = troubled.length * 2
    const bp = new Float32Array(m * 2)
    const bc = new Float32Array(m * 3)
    const br = new Float32Array(m)
    beamBase = new Float32Array(m)
    troubled.forEach(({ c, i }, k) => {
      const colr = cssRgb(c.pod.health === 'bad' ? '#ff4a3a' : '#ffb21e')
      for (const [j, r, s] of [
        [k * 2, 0.12, 1],
        [k * 2 + 1, 0.55, 0.25],
      ]) {
        bp[j * 2] = c.x
        bp[j * 2 + 1] = c.z
        br[j] = r
        bc.set(colr.map((v) => v * s), j * 3)
        beamIdx[j] = i
        beamBase[j] = aH[i]
      }
    })
    const g = keep(new THREE.InstancedBufferGeometry().copy(beamBaseGeo))
    g.setAttribute('aPos', new THREE.InstancedBufferAttribute(bp, 2))
    g.setAttribute('aCol', new THREE.InstancedBufferAttribute(bc, 3))
    g.setAttribute('aR', new THREE.InstancedBufferAttribute(br, 1))
    beamAttr = new THREE.InstancedBufferAttribute(beamBase, 1)
    g.setAttribute('aBase', beamAttr)
    g.instanceCount = m
    add(new THREE.Mesh(g, mats.beam))
  }

  // Namespace labels (HTML, projected every frame) and alert diamonds over the namespaces alerts named.
  const markers: any[] = []
  const anchors: Built['anchors'] = []
  for (const c of layout.clusters) {
    const maxH = Math.max(...c.cells.map((q) => hTarget[cells.findIndex((x) => x.pod === q.pod)]))
    const pods = c.ns.pods as any[]
    const bad = pods.some((p) => p.health === 'bad')
    const warn = pods.some((p) => p.health === 'warn')
    const memNs = pods.reduce((s, p) => s + (p.memory_bytes || 0), 0)
    const al = alertsByNs.value[c.ns.name] || 0
    const div = document.createElement('div')
    div.className = `m3-label${bad ? ' bad' : warn ? ' warn' : ''}`
    div.innerHTML = `<b>${esc(c.ns.name)}</b><small>${pods.length} pod${pods.length === 1 ? '' : 's'}${memNs ? ` · ${bytes(memNs)}` : ''}</small>${al ? ` <span class="al">◆ ${al}</span>` : ''}`
    const op = labelOp.get(c.ns.name) ?? 0
    div.style.opacity = String(op)
    labelsEl.value?.appendChild(div)
    if (al) {
      const g = new THREE.Group()
      g.add(new THREE.Mesh(markerGeo, mats.marker), new THREE.Mesh(markerGeo, mats.markerCore))
      g.position.set(c.x, maxH + 2.9, c.z)
      g.userData.y = maxH + 2.9
      add(g)
      markers.push(g)
    }
    anchors.push({ c, div, pos: new THREE.Vector3(c.x, maxH + 1.0, c.z), w: div.offsetWidth, h: div.offsetHeight, op })
  }

  built = {
    key: layoutKey(list),
    cells,
    clusters: layout.clusters,
    width: layout.width,
    height: layout.height,
    objects,
    geos,
    attrs,
    aH,
    aCol,
    aFx,
    aDet,
    hTarget,
    colTarget,
    delay,
    beamIdx,
    beamBase,
    beamAttr,
    markers,
    anchors,
    plaques: new Map(),
  }
  recolour(true)
  applyDetails()
  layers?.setWorld(built)
  frameField()
  planWalk()
}

/** Colour = status (utils/map3dCity.ts), the same whatever the page's metric; a failing pod's building pulses.
 *  A building that changes status eases to its new colour. */
function recolour(snap = false) {
  if (!built) return
  built.cells.forEach((c, i) => {
    const st = buildingStatus(c.pod)
    built!.colTarget.set(cssRgb(STATUS_3D[st].color), i * 3)
    built!.aFx[i * 2] = st === 'failing' ? 1 : 0
  })
  if (snap && built.cells.every((c) => heightsByUid.has(c.pod.uid))) built.aCol.set(built.colTarget)
  built.attrs.aFx.needsUpdate = true
  built.attrs.aCol.needsUpdate = true
}

/** The building details from the pods' numbers: windows, crown and scaffold heights (attributes of the columns'
 *  draws), and the roof parts (their own instanced draws with their own attributes, rebuilt here). */
function applyDetails() {
  if (!built || !scene) return
  clearDetails()
  const b = built
  const pods = b.cells.map((c) => c.pod)
  const cpu = cpuScale(pods)
  const netScale = makeScale(pods.map(netOf).filter((v): v is number => v != null && v > 0), 'network')
  const mem = memoryScale(pods)
  const logs = podLogs.value
  const d: Details = { objects: [], geos: [], follow: [] }
  const add = (o: any) => {
    o.frustumCulled = false
    scene.add(o)
    d.objects.push(o)
  }
  const aTop = b.attrs.aTop.array as Float32Array
  type Part = { i: number; x: number; z: number; shape: number[]; col: number[] }
  const parts: Part[] = []
  const tips: { i: number; x: number; z: number; len: number; col: number[] }[] = []
  b.cells.forEach((c, i) => {
    const p = c.pod
    b.aDet[i * 2] = windowLevel(p.cpu_cores, cpu)
    b.aDet[i * 2 + 1] = crownLevel(netOf(p), netScale)
    aTop[i] = p.memory_limit_bytes > 0 ? columnHeight(position(p.memory_limit_bytes, mem)) : -1
    const pip = restartPips(p)
    for (let k = 0; k < pip.tiers; k++) parts.push({ i, x: c.x, z: c.z, shape: [PIP_R[k], 0.075, 0.02 + k * 0.1, 0], col: PIP_RGB })
    if (pip.spire) parts.push({ i, x: c.x, z: c.z, shape: [0.16, 0.6, 0.02 + pip.tiers * 0.1, 0.92], col: [0.95, 0.97, 1] })
    const lg = podLogsOf(logs, c.cluster.ns.name, p.name)
    if (logs) {
      const len = antennaHeight(lg?.lines_per_min ?? 0)
      const x = c.x + MAST_AT[0]
      const z = c.z + MAST_AT[1]
      parts.push({ i, x, z, shape: [0.035, len, 0, 0], col: MAST_RGB })
      const tip = tipKind(lg ?? { lines: 0, warnings: 0, errors: 0 })
      if (tip !== 'off') tips.push({ i, x, z, len, col: TIP_RGB[tip] })
    }
  })
  b.attrs.aDet.needsUpdate = true
  b.attrs.aTop.needsUpdate = true

  const aNs = b.attrs.aNs.array as Float32Array
  if (parts.length) {
    const m = parts.length
    const pos = new Float32Array(m * 2)
    const base = new Float32Array(m)
    const shape = new Float32Array(m * 4)
    const col = new Float32Array(m * 3)
    const ns = new Float32Array(m)
    parts.forEach((q, j) => {
      pos.set([q.x, q.z], j * 2)
      base[j] = b.aH[q.i]
      shape.set(q.shape, j * 4)
      col.set(q.col, j * 3)
      ns[j] = aNs[q.i]
    })
    const g = new THREE.InstancedBufferGeometry().copy(roofBase)
    const attr = new THREE.InstancedBufferAttribute(base, 1)
    g.setAttribute('aPos', new THREE.InstancedBufferAttribute(pos, 2))
    g.setAttribute('aBase', attr)
    g.setAttribute('aShape', new THREE.InstancedBufferAttribute(shape, 4))
    g.setAttribute('aCol', new THREE.InstancedBufferAttribute(col, 3))
    g.setAttribute('aNs', new THREE.InstancedBufferAttribute(ns, 1))
    g.instanceCount = m
    d.geos.push(g)
    d.follow.push({ idx: parts.map((q) => q.i), arr: base, attr })
    add(new THREE.Mesh(g, mats.roof))
  }
  if (tips.length) {
    const m = tips.length
    const pos = new Float32Array(m * 2)
    const base = new Float32Array(m)
    const len = new Float32Array(m)
    const col = new Float32Array(m * 3)
    tips.forEach((t, j) => {
      pos.set([t.x, t.z], j * 2)
      base[j] = b.aH[t.i]
      len[j] = t.len
      col.set(t.col, j * 3)
    })
    const g = new THREE.InstancedBufferGeometry().copy(markerGeo)
    const attr = new THREE.InstancedBufferAttribute(base, 1)
    g.setAttribute('aPos', new THREE.InstancedBufferAttribute(pos, 2))
    g.setAttribute('aBase', attr)
    g.setAttribute('aLen', new THREE.InstancedBufferAttribute(len, 1))
    g.setAttribute('aCol', new THREE.InstancedBufferAttribute(col, 3))
    g.instanceCount = m
    d.geos.push(g)
    d.follow.push({ idx: tips.map((t) => t.i), arr: base, attr })
    add(new THREE.Mesh(g, mats.tip))
  }
  details = d
}

// ------------------------------------------------------------------ camera
// cam eases toward goal; the tour moves goal between namespaces, a drag or the wheel moves it by hand.
const cam = { x: 0, z: 0, dist: 80, el: 0.9, az: 0.7 }
const goal = { x: 0, z: 0, dist: 60, el: 0.88, az: 0.7 }
// The height the camera looks at: the floor's, or a picked drone's (eased like the rest).
let lookY = 1.2
let lookYGoal = 1.2
let overviewDist = 60
// The overview distance that fits the field into the part of the screen the info panel leaves free.
let overviewDistPanel = 60
let sim = 0
let tourClock = 0
let stopIdx = -1
let follow = 1 // how fast cam catches up with goal (fast while dragging)
// The floor ripple: armed with the stop's centre when the tour moves on or a pod is picked, fired once the
// camera has arrived (utils/ripple.ts). Off for a browser that asks for less motion, except on the kiosk.
const ripple = newRipple()
let calm = false
function rippleTo(ns: string | null, x: number, z: number) {
  if (!calm) armRipple(ripple, ns, { x, z }, goal, sim)
}

function frameField() {
  if (!built || !camera) return
  const tanHalf = Math.tan(THREE.MathUtils.degToRad(camera.fov / 2))
  // The overview frames the host layer's slab and drums too.
  const ext = layers?.extent()
  const fw = Math.max(built.width, ext?.w ?? 0)
  const fh = Math.max(built.height, ext?.d ?? 0)
  stats.field = [built.width, built.height]
  overviewDist = (Math.max(fw / camera.aspect, fh) / (2 * tanHalf)) * 1.05 + 8
  const freeAspect = camera.aspect * (1 - panelFrac())
  overviewDistPanel = (Math.max(fw / freeAspect, fh) / (2 * tanHalf)) * 1.05 + 8
  common.uFogRange.value.set(overviewDist * 0.9, overviewDist * 2.4)
  floorMat.uniforms.uFar.value = overviewDist * 1.6
  if (stopIdx < 0 && !props.walk) {
    Object.assign(goal, { x: 0, z: 0, dist: overviewDist, el: 0.88 })
    Object.assign(cam, { x: 0, z: 0, dist: overviewDist * 1.25, el: 0.9, az: goal.az })
  }
}

// The tour's order (utils/tour.ts): mostly what is active now (failing pods, alerts, recent deploys, live sessions
// as drone stops), a quiet namespace now and then, the overview every fifth stop. Asked once per stop only.
let tour = newTour()
function planStop() {
  const nowMs = Date.now()
  const clusters = built?.clusters ?? []
  const drones =
    layerShow.value.agents && layers
      ? agentsData.value.filter((a) => isLiveDrone(a) && layers!.agents.position(a.name)).map((a) => ({ name: a.name, phase: a.phase, activity: activity(a) }))
      : []
  const r = nextStop(tour, {
    namespaces: clusters.map((c) => c.ns),
    alerts: alertsByNs.value,
    deployedAt: deployTimes(clusters.map((c) => c.ns), deploys.value, (p) => recentlyDeployed(p, props.map)),
    drones,
    nowMs,
    host: layerShow.value.host,
  })
  tour = r.state
  return r.stop
}

function stopTour() {
  touring.value = false
  trackName.value = null
  tourDrone.value = null
  agentSel.value = null
  stopIdx = -1
  infoStop.value = null
  cancelRipple(ripple)
}

// The info panel's share of the view's width (as its CSS sizes it: min(32cqw, 58cqh)), and the view offset that
// centres the camera's target in the rest. No panel on phones.
let viewW = 600
let viewH = 400
function panelFrac(): number {
  if (props.lite) return 0
  return Math.min(0.32 * viewW, 0.58 * viewH) / viewW + 24 / viewW
}
let shift = 0
function placeShift(dt: number) {
  const target = infoStop.value ? (panelFrac() * viewW) / 2 : 0
  if (shift === target) return
  shift = Math.abs(shift - target) < 0.5 ? target : smooth(shift, target, 1.6, dt)
  applyShift()
}
function applyShift() {
  if (shift === 0) camera.clearViewOffset()
  else camera.setViewOffset(viewW, viewH, shift, 0, viewW, viewH)
}

let panelKey = 0
function setInfoStop(ns: string | null, host = false) {
  infoNow.value = Date.now()
  agentSel.value = null
  infoStop.value = { ns, key: ++panelKey, host }
}
/** A drone was picked: stop the tour, glide towards it and show its panel. */
function showAgent(name: string) {
  stopTour()
  agentSel.value = name
  infoNow.value = Date.now()
  infoStop.value = { ns: null, key: ++panelKey, agent: name }
  const p = layers?.agents.position(name)
  if (p) {
    Object.assign(goal, { x: p.x, z: p.z, dist: Math.min(goal.dist, 26), el: Math.max(0.4, Math.min(goal.el, 0.7)) })
    lookYGoal = p.y * 0.8
  }
}
function closeAgent() {
  agentSel.value = null
  lookYGoal = 1.2
  if (infoStop.value?.agent) infoStop.value = null
}
function toggleTour() {
  if (touring.value) return stopTour()
  touring.value = true
  tourClock = 0
  stopIdx = -1
  tour = newTour()
}
function resetView() {
  stopTour()
  Object.assign(goal, { x: 0, z: 0, dist: overviewDist, el: 0.88, az: 0.7 })
}
function lookAt(x: number, z: number, dist: number, el: number, az: number, y = 1.2) {
  stopTour()
  touched()
  Object.assign(goal, { x, z, dist, el, az })
  lookYGoal = y
}

/** Glide to a pod (when it is picked here or in the side list). */
function focusPod(uid: string | null) {
  if (!uid || !built) return
  const c = built.cells.find((x) => x.pod.uid === uid)
  if (!c) return
  stopTour()
  Object.assign(goal, { x: c.x, z: c.z, dist: Math.min(goal.dist, 22), el: Math.max(0.45, Math.min(goal.el, 0.75)) })
  rippleTo(c.cluster.ns.name, c.cluster.x, c.cluster.z)
}

/** The namespace being shown: the tour's stop, else the picked pod's namespace (its index in the layout, or -1). */
function shownNs(): number {
  if (!built) return -1
  const name = touring.value || walkOn() ? trackName.value : props.selectedUid ? built.cells.find((c) => c.pod.uid === props.selectedUid)?.cluster.ns.name : null
  return name ? built.clusters.findIndex((c) => c.ns.name === name) : -1
}
function placeSelection(dt: number) {
  const i = shownNs()
  if (i >= 0) common.uSel.value = i
  common.uSelAmt.value = smooth(common.uSelAmt.value, i >= 0 ? 1 : 0, 3, dt)
}

// Kiosk: the tour picks up again a minute after the last tap, drag or scroll.
let lastInput = 0
function touched() {
  lastInput = performance.now()
  if (props.walk) walkHeld = walkHeldShown.value = true
}

// ------------------------------------------------------------------ walkthrough
// The route is planned again on every rebuild; the walk carries on from the building it was at. A tap, drag or
// scroll holds it (the camera is the user's) and an open details panel too; it picks up WALK_IDLE_MS after both.
const WALK_IDLE_MS = 30_000
const WALK_DIST = 16
const WALK_EL = 0.55
let walkPlanV: WalkPlan | null = null
let walkClock = 0
let walkHeld = false
const walkHeldShown = ref(false)
const walkUid = ref<string | null>(null)
let lastWalkNs: string | null = null
const walkIndex = ref(-1)
const walkLap = ref(0)
const walkTotal = ref(0)
function walkOn() {
  return !!props.walk && !walkHeld && !!walkPlanV
}
function planWalk() {
  walkPlanV = built ? walkPlan(walkRoute(built.clusters)) : null
  walkTotal.value = walkPlanV?.stops.length ?? 0
  if (!walkPlanV) return
  // Same building as before the rebuild, else the start of the lap.
  const t = walkUid.value ? timeAt(walkPlanV, walkUid.value) : null
  walkClock = t ?? 0
}
function stepWalk(dt: number) {
  if (walkHeld && !pointers.size && !props.selectedUid && performance.now() - lastInput > WALK_IDLE_MS) walkHeld = walkHeldShown.value = false
  if (!walkOn()) return
  walkClock += dt
  const p = walkAt(walkPlanV!, walkClock)
  if (!p) return
  const ov = p.overview
  goal.x = p.x * (1 - ov)
  goal.z = p.z * (1 - ov)
  goal.dist = WALK_DIST + (overviewDist - WALK_DIST) * ov
  goal.el = WALK_EL + (0.88 - WALK_EL) * ov
  goal.az += dt * 0.05
  walkLap.value = p.lap
  const near = p.near >= 0 ? walkPlanV!.stops[p.near] : null
  const uid = near && ov < 0.5 ? near.uid : null
  if (uid !== walkUid.value || walkIndex.value !== (near ? p.near : -1)) {
    walkUid.value = uid
    walkIndex.value = uid ? p.near : -1
    trackName.value = uid ? near!.ns : null
    // A new namespace: its floor lights up and the ripple runs out from its middle, as on the tour.
    const c = near && near.ns !== lastWalkNs ? built?.clusters.find((x) => x.ns.name === near.ns) : null
    if (c) rippleTo(c.ns.name, c.x, c.z)
    if (near) lastWalkNs = near.ns
  }
}
// The building the walk is at, as /api/map has it now (the panel's figures follow each refresh).
const walkStop = computed(() => {
  const uid = walkUid.value
  if (!uid) return null
  for (const ns of props.namespaces ?? []) for (const p of ns.pods ?? []) if (p.uid === uid) return { pod: p, ns: ns.name }
  return null
})
watch(
  () => props.walk,
  (on) => {
    if (on) {
      stopTour()
      walkHeld = walkHeldShown.value = false
      lookYGoal = 1.2
      planWalk()
    } else {
      walkUid.value = null
      walkIndex.value = -1
      trackName.value = null
      Object.assign(goal, { x: 0, z: 0, dist: overviewDist, el: 0.88 })
    }
  },
)

function advance(dt: number) {
  sim += dt
  if (props.kiosk && !props.walk && !touring.value && !pointers.size && performance.now() - lastInput > KIOSK_IDLE_MS) toggleTour()
  if (props.walk) stepWalk(dt)
  if (touring.value) {
    tourClock += dt
    const k = Math.floor(tourClock / FOCUS_S)
    if (k !== stopIdx) {
      stopIdx = k
      const s = planStop()
      tourDrone.value = null
      const p = s.kind === 'agent' ? layers?.agents.position(s.name) : null
      if (s.kind === 'agent' && p) {
        // A session: glide to its drone and follow it round its orbit (below), with its panel and caption.
        tourDrone.value = s.name
        trackName.value = null
        infoNow.value = Date.now()
        infoStop.value = { ns: null, key: ++panelKey, agent: s.name }
        agentSel.value = s.name
        Object.assign(goal, { x: p.x, z: p.z, dist: props.lite ? 22 : 20, el: 0.5 })
        lookYGoal = p.y * 0.8
      } else {
        const c = s.kind === 'ns' ? built?.clusters.find((x) => x.ns.name === s.ns) : null
        // The host stop: the slab's back corner with the drums, bay lights and UPS.
        const host = !c && s.kind === 'host' && layerShow.value.host ? layers?.hostView(goal.az, !props.lite) : null
        trackName.value = c ? c.ns.name : host ? 'THE R630' : null
        setInfoStop(c ? c.ns.name : null, !!host)
        if (c) Object.assign(goal, { x: c.x, z: c.z, dist: Math.min(40, Math.max(24, 18 + c.radius * 3)), el: 0.6 })
        else if (host) Object.assign(goal, host)
        else Object.assign(goal, { x: 0, z: 0, dist: props.lite ? overviewDist : overviewDistPanel, el: 0.88 })
        rippleTo(c ? c.ns.name : null, c ? c.x : 0, c ? c.z : 0)
      }
    }
    if (tourDrone.value) {
      const p = layers?.agents.position(tourDrone.value)
      // Gone mid-stop (it finished and is flying to the landing pad, or the layer went off): on to the next stop.
      let live = false
      for (const a of agentsData.value) if (a.name === tourDrone.value) live = isLiveDrone(a)
      if (!p || !layerShow.value.agents || !live) tourClock = (stopIdx + 1) * FOCUS_S
      else {
        goal.x = p.x
        goal.z = p.z
        lookYGoal = p.y * 0.8
      }
    }
    goal.az += dt * 0.045
  }
  // The walk's path is already eased: follow it closely so the camera is on the building it names.
  const r = walkOn() ? 2.5 : follow
  cam.x = smooth(cam.x, goal.x, 0.75 * r, dt)
  cam.z = smooth(cam.z, goal.z, 0.75 * r, dt)
  cam.dist = smooth(cam.dist, goal.dist, 0.6 * r, dt)
  cam.el = smooth(cam.el, goal.el + (touring.value || walkOn() ? 0.08 * Math.sin(sim * 0.09) : 0), 0.5 * r, dt)
  cam.az = smooth(cam.az, goal.az, 0.9 * r, dt)
  lookY = smooth(lookY, touring.value && !tourDrone.value ? 1.2 : lookYGoal, 0.8, dt)
  stepRipple(ripple, cam, sim)
  placeSelection(dt)
  if (!built) return
  // Columns rise from the floor the first time, outward from the middle; colours ease between metrics.
  const b = built
  let moving = false
  for (let i = 0; i < b.cells.length; i++) {
    if (sim > b.delay[i] && Math.abs(b.aH[i] - b.hTarget[i]) > 1e-3) {
      b.aH[i] = smooth(b.aH[i], b.hTarget[i], 2.4, dt)
      moving = true
    }
    for (let j = i * 3; j < i * 3 + 3; j++) {
      if (Math.abs(b.aCol[j] - b.colTarget[j]) > 1e-3) {
        b.aCol[j] = smooth(b.aCol[j], b.colTarget[j], 2.2, dt)
        moving = true
      }
    }
  }
  if (moving) {
    b.attrs.aH.needsUpdate = true
    b.attrs.aCol.needsUpdate = true
    if (b.beamAttr && b.beamBase) {
      b.beamIdx.forEach((i, j) => (b.beamBase![j] = b.aH[i]))
      b.beamAttr.needsUpdate = true
    }
    for (const f of details?.follow ?? []) {
      f.idx.forEach((i, j) => (f.arr[j] = b.aH[i]))
      f.attr.needsUpdate = true
    }
  }
}

const look = new THREE.Vector3()
function place() {
  camera.position.set(
    cam.x + Math.sin(cam.az) * Math.cos(cam.el) * cam.dist,
    lookY - 1.2 + Math.sin(cam.el) * cam.dist,
    cam.z + Math.cos(cam.az) * Math.cos(cam.el) * cam.dist,
  )
  look.set(cam.x, lookY, cam.z)
  camera.lookAt(look)
  common.uCam.value.copy(camera.position)
  common.uTime.value = sim
  floorMat.uniforms.uFocus.value.set(cam.x, 0, cam.z)
  const rr = rippleRadius(ripple, sim)
  const o = ripple.fired?.origin
  floorMat.uniforms.uRipple.value.set(o?.x ?? 0, o?.z ?? 0, rr ?? -1)
}

// Outline on the picked (and hovered) column.
function placeOutline(o: any, uid: string | null) {
  const c = uid && built ? built.cells.findIndex((x) => x.pod.uid === uid) : -1
  o.visible = c >= 0
  if (c < 0) return
  const cell = built!.cells[c]
  o.position.set(cell.x, 0, cell.z)
  o.scale.set(1.08, Math.max(0.05, built!.aH[c]) * 1.01, 1.08)
}

// Labels follow their namespaces on screen; where two would overlap, the more interesting one wins.
const v = new THREE.Vector3()
function placeLabels() {
  if (!built || !root.value) return
  const w = root.value.clientWidth
  const h = root.value.clientHeight
  // Most interesting first (failing, not ready, alerted, biggest): the order the old tour used.
  const rank = new Map(cameraStops(built.clusters, alertsByNs.value).map((c, i) => [c, i]))
  const sel = props.selectedUid ? built.cells.find((c) => c.pod.uid === props.selectedUid)?.cluster : null
  const focusName = trackName.value ?? sel?.ns.name ?? null
  const isFocus = (a: Built['anchors'][number]) => a.c.ns.name === focusName
  const order = [...built.anchors].sort((a, b) => Number(isFocus(b)) - Number(isFocus(a)) || rank.get(a.c)! - rank.get(b.c)!)
  const labelFar = overviewDist * 1.4
  const placed: number[][] = []
  for (const a of order) {
    a.div.classList.toggle('focus', isFocus(a))
    if (!a.w) {
      a.w = a.div.offsetWidth
      a.h = a.div.offsetHeight
    }
    v.copy(a.pos).project(camera)
    let op = 0
    if (v.z <= 1 && Math.abs(v.x) <= 1.2 && Math.abs(v.y) <= 1.2) {
      const x = (v.x * 0.5 + 0.5) * w
      const y = (-v.y * 0.5 + 0.5) * h
      const r = [x - a.w / 2 - 6, y - a.h - 4, x + a.w / 2 + 6, y + 4]
      if (!placed.some((p) => r[0] < p[2] && p[0] < r[2] && r[1] < p[3] && p[1] < r[3])) {
        placed.push(r)
        op = isFocus(a) ? 1 : Math.max(0, Math.min(1, 1.25 - camera.position.distanceTo(a.pos) / labelFar))
        a.div.style.transform = `translate(${x.toFixed(1)}px, ${y.toFixed(1)}px) translate(-50%, -100%)`
      }
    }
    if (Math.abs(op - a.op) > 0.01) {
      a.op = op
      a.div.style.opacity = op.toFixed(2)
    }
  }
  placePlaques(w, h, placed, focusName)
}

// Number plaques on the sides of the buildings: the namespace shown, then whatever is near the camera, nearest
// first; never over a namespace label or another plaque. Phones get a few, and only from close by.
const PLAQUES_MAX = 18
const PLAQUES_MAX_LITE = 4
const fmtNum = { cores, bytes }
function placePlaques(w: number, h: number, placed: number[][], focusName: string | null) {
  const b = built!
  const max = props.lite ? PLAQUES_MAX_LITE : PLAQUES_MAX
  const cx = camera.position.x
  const cz = camera.position.z
  const close = cam.dist < 46
  const want: { i: number; d: number; focus: boolean }[] = []
  b.cells.forEach((c, i) => {
    const focus = c.cluster.ns.name === focusName
    const d = Math.hypot(c.x - cx, c.z - cz)
    if ((focus && d < 60) || (close && d < PLAQUE_NEAR && (!props.lite || cam.dist < 24))) want.push({ i, d, focus })
  })
  want.sort((p, q) => Number(q.focus) - Number(p.focus) || p.d - q.d)
  const shown = new Set<number>()
  for (const { i, d, focus } of want) {
    if (shown.size >= max) break
    const c = b.cells[i]
    let pl = b.plaques.get(i)
    if (!pl) {
      const div = document.createElement('div')
      div.className = 'm3-plaque'
      div.style.opacity = '0'
      labelsEl.value?.appendChild(div)
      pl = { div, html: '', w: 0, h: 0, op: 0 }
      b.plaques.set(i, pl)
    }
    const html = plaqueLines(c.pod, podLogsOf(podLogs.value, c.cluster.ns.name, c.pod.name), fmtNum)
      .map(([k, val]) => `<span><i>${k}</i>${esc(val)}</span>`)
      .join('')
    if (html !== pl.html) {
      pl.div.innerHTML = html
      pl.html = html
      pl.w = 0
    }
    if (!pl.w) {
      pl.w = pl.div.offsetWidth
      pl.h = pl.div.offsetHeight
    }
    // On the side that faces the camera, a little under half way up.
    const k = 0.9 / Math.max(1e-6, Math.hypot(cx - c.x, cz - c.z))
    v.set(c.x + (cx - c.x) * k, Math.max(0.25, b.aH[i] * 0.45), c.z + (cz - c.z) * k).project(camera)
    if (v.z > 1 || Math.abs(v.x) > 1.05 || Math.abs(v.y) > 1.05) continue
    const x = (v.x * 0.5 + 0.5) * w
    const y = (-v.y * 0.5 + 0.5) * h
    const r = [x - pl.w / 2 - 2, y - pl.h / 2 - 2, x + pl.w / 2 + 2, y + pl.h / 2 + 2]
    if (placed.some((p) => r[0] < p[2] && p[0] < r[2] && r[1] < p[3] && p[1] < r[3])) continue
    placed.push(r)
    shown.add(i)
    pl.div.style.transform = `translate(${x.toFixed(1)}px, ${y.toFixed(1)}px) translate(-50%, -50%)`
    const op = focus ? 1 : Math.max(0, Math.min(1, 1.6 - d / PLAQUE_NEAR))
    if (Math.abs(op - pl.op) > 0.01) {
      pl.op = op
      pl.div.style.opacity = op.toFixed(2)
    }
  }
  for (const [i, pl] of b.plaques) {
    if (!shown.has(i) && pl.op !== 0) {
      pl.op = 0
      pl.div.style.opacity = '0'
    }
  }
}

// ------------------------------------------------------------------ picking and input
const ray = new THREE.Raycaster()
const ndc = new THREE.Vector2()
function pick(clientX: number, clientY: number): any | null {
  const hit = pickAny(clientX, clientY)
  return hit?.pod ?? null
}
/** The nearest thing under the pointer: a pod's column or a drone (its session's name). */
function pickAny(clientX: number, clientY: number): { pod?: any; agent?: string } | null {
  if (!built || !renderer) return null
  const box = renderer.domElement.getBoundingClientRect()
  ndc.set(((clientX - box.left) / box.width) * 2 - 1, -((clientY - box.top) / box.height) * 2 + 1)
  ray.setFromCamera(ndc, camera)
  const o: [number, number, number] = [ray.ray.origin.x, ray.ray.origin.y, ray.ray.origin.z]
  const d: [number, number, number] = [ray.ray.direction.x, ray.ray.direction.y, ray.ray.direction.z]
  let best: { t: number; pod: any } | null = null
  built.cells.forEach((c, i) => {
    const t = rayColumn(o, d, c.x, c.z, 0.8, Math.max(0.05, built!.aH[i]))
    if (t != null && (!best || t < best.t)) best = { t, pod: c.pod }
  })
  const b = best as { t: number; pod: any } | null
  const drone = layers?.agents.pick(o, d)
  if (drone && (!b || drone.t < b.t)) return { agent: drone.name }
  return b ? { pod: b.pod } : null
}

const pointers = new Map<number, { x: number; y: number }>()
let dragMoved = 0
let pinch: { d: number; mx: number; my: number } | null = null
let hoverUid: string | null = null
// The drone under the mouse: a landed drone's name tag shows only then (or when it is picked).
let hoverAgent: string | null = null
let panMode = false

function onPointerDown(e: PointerEvent) {
  touched()
  pointers.set(e.pointerId, { x: e.clientX, y: e.clientY })
  ;(e.target as HTMLElement).setPointerCapture?.(e.pointerId)
  dragMoved = 0
  panMode = e.button === 2 || e.shiftKey || e.ctrlKey || e.metaKey
  if (pointers.size === 2) {
    const [a, b] = [...pointers.values()]
    pinch = { d: Math.hypot(a.x - b.x, a.y - b.y), mx: (a.x + b.x) / 2, my: (a.y + b.y) / 2 }
  }
}
function panBy(dx: number, dy: number) {
  const k = goal.dist / 600
  const sx = Math.cos(cam.az)
  const sz = -Math.sin(cam.az)
  goal.x -= (dx * sx + dy * Math.sin(cam.az)) * k
  goal.z -= (dx * sz + dy * Math.cos(cam.az)) * k
  const lim = overviewDist
  goal.x = Math.max(-lim, Math.min(lim, goal.x))
  goal.z = Math.max(-lim, Math.min(lim, goal.z))
}
function zoomBy(f: number) {
  goal.dist = Math.max(8, Math.min(overviewDist * 2, goal.dist * f))
}
function onPointerMove(e: PointerEvent) {
  const p = pointers.get(e.pointerId)
  if (!p) {
    if (e.pointerType !== 'mouse') return
    const hit = pickAny(e.clientX, e.clientY)
    const pod = hit?.pod ?? null
    hoverUid = pod?.uid ?? null
    hoverAgent = hit?.agent ?? null
    emit('hover', pod, e.clientX, e.clientY)
    if (renderer) renderer.domElement.style.cursor = hit ? 'pointer' : 'grab'
    return
  }
  const dx = e.clientX - p.x
  const dy = e.clientY - p.y
  p.x = e.clientX
  p.y = e.clientY
  dragMoved += Math.abs(dx) + Math.abs(dy)
  if (dragMoved < 4) return
  if (touring.value) stopTour()
  follow = 6
  hoverUid = null
  emit('hover', null, 0, 0)
  if (pointers.size >= 2 && pinch) {
    const [a, b] = [...pointers.values()]
    const d = Math.hypot(a.x - b.x, a.y - b.y)
    const mx = (a.x + b.x) / 2
    const my = (a.y + b.y) / 2
    if (d > 0 && pinch.d > 0) zoomBy(pinch.d / d)
    goal.el = Math.max(0.15, Math.min(1.45, goal.el + (my - pinch.my) * 0.006))
    pinch = { d, mx, my }
    return
  }
  if (panMode) panBy(dx, dy)
  else {
    goal.az -= dx * 0.006
    goal.el = Math.max(0.15, Math.min(1.45, goal.el + dy * 0.004))
  }
}
function onPointerUp(e: PointerEvent) {
  touched()
  const wasClick = pointers.size === 1 && dragMoved < 4 && e.button === 0
  pointers.delete(e.pointerId)
  if (pointers.size < 2) pinch = null
  follow = 1.6
  if (!wasClick) return
  const hit = pickAny(e.clientX, e.clientY)
  if (hit?.agent) return showAgent(hit.agent)
  closeAgent()
  if (hit?.pod) emit('select', hit.pod)
  else emit('deselect')
}
function onWheel(e: WheelEvent) {
  e.preventDefault()
  touched()
  if (touring.value) stopTour()
  follow = 3
  zoomBy(Math.exp(e.deltaY * 0.0012))
}
function onLeave() {
  hoverUid = null
  hoverAgent = null
  emit('hover', null, 0, 0)
}

// ------------------------------------------------------------------ alerts (namespace mentions, last 24 h)
async function loadAlerts() {
  const get = async (url: string) => {
    try {
      const r = await fetch(url, { cache: 'no-store' })
      return r.ok ? await r.json() : null
    } catch {
      return null
    }
  }
  const [a, inc] = await Promise.all([get('/api/alerts'), get('/api/alerts/incidents?days=2')])
  if (!renderer) return
  if (a) alertList = a.alerts ?? []
  incidentList = Array.isArray(inc?.incidents) ? inc.incidents : null
  countAlerts()
}
async function loadDeploys() {
  if (props.lite) return
  try {
    const r = await fetch('/api/deploys', { cache: 'no-store' })
    const d = r.ok ? await r.json() : null
    if (renderer && Array.isArray(d?.deploys)) deploys.value = d.deploys
  } catch {}
}
function countAlerts() {
  const since = Date.now() / 1000 - ALERT_WINDOW_S
  alertItems.value = incidentList ? alertLists(incidentList, props.namespaces ?? [], since) : {}
  // With incidents a repeat or a recovery doesn't count twice; without them it's the raw mentions.
  const next = incidentList
    ? Object.fromEntries(Object.entries(alertItems.value).map(([k, v]) => [k, v.length]))
    : alertCounts(alertList, props.namespaces ?? [], since)
  if (JSON.stringify(next) !== JSON.stringify(alertsByNs.value)) {
    alertsByNs.value = next
    build()
  }
}
// Log counts per pod for the antennas (/api/logs3d, public, counts only): every minute, and only while the view
// is drawing (not under the kiosk's 2D phase, off screen in the ambient display or in a hidden tab).
const LOGS_MS = 60_000
let logsAt = 0
async function loadLogs() {
  logsAt = Date.now()
  try {
    const r = await fetch('/api/logs3d', { cache: 'no-store' })
    const body = r.ok ? await r.json() : null
    if (renderer) podLogs.value = logIndex(body)
  } catch {}
}
const alertTotal = computed(() => Object.values(alertsByNs.value).reduce((s, n) => s + n, 0))

// ------------------------------------------------------------------ lifecycle
let raf = 0
let running = false
let visible = true
let last = 0
let frames = 0
let fpsAt = 0
let ro: ResizeObserver | null = null
let io: IntersectionObserver | null = null
let alertTimer: ReturnType<typeof setInterval> | undefined
let clockTimer: ReturnType<typeof setInterval> | undefined
let logsTimer: ReturnType<typeof setInterval> | undefined
// window.__map3d: what a soak test reads (renderer.info's live geometries, textures and shader programs too).
const stats = { fps: 0, pods: 0, draws: 0, geometries: 0, textures: 0, programs: 0, frames: 0, ripple: null as ReturnType<typeof newRipple>['fired'], sim: 0, field: [0, 0] }

function resize() {
  if (!renderer || !root.value) return
  const w = root.value.clientWidth || 600
  const h = root.value.clientHeight || 400
  renderer.setSize(w, h, false)
  camera.aspect = w / h
  viewW = w
  viewH = h
  if (shift) shift = Math.min(shift, (panelFrac() * w) / 2)
  applyShift()
  camera.updateProjectionMatrix()
  frameField()
  if (built) for (const a of built.anchors) a.w = 0
}

function frame(now: number) {
  raf = requestAnimationFrame(frame)
  const dt = Math.min(0.1, (now - last) / 1000 || 0)
  last = now
  advance(dt)
  placeShift(dt)
  if (built) for (const m of built.markers) {
    m.rotation.y = sim * 1.4
    m.position.y = m.userData.y + Math.sin(sim * 2) * 0.25
  }
  place()
  placeOutline(selEdges, props.selectedUid)
  placeOutline(hoverEdges, hoverUid !== props.selectedUid ? hoverUid : null)
  placeOutline(walkEdges, walkOn() && walkUid.value !== props.selectedUid ? walkUid.value : null)
  if (layers) {
    layers.setWorld(built)
    layers.update(dt, camera, viewW, viewH, overviewDist * 1.5)
  }
  renderer.render(scene, camera)
  placeLabels()
  frames++
  stats.frames++
  stats.ripple = ripple.fired
  stats.sim = sim
  if (now - fpsAt >= 1000) {
    stats.fps = fps.value = Math.round((frames * 1000) / (now - fpsAt))
    stats.pods = built?.cells.length ?? 0
    stats.draws = renderer.info.render.calls
    stats.geometries = renderer.info.memory.geometries
    stats.textures = renderer.info.memory.textures
    stats.programs = renderer.info.programs?.length ?? 0
    frames = 0
    fpsAt = now
  }
}
function start() {
  if (running || !renderer || document.hidden || !visible || props.hidden || props.paused) return
  running = true
  if (Date.now() - logsAt >= LOGS_MS) loadLogs()
  last = performance.now()
  fpsAt = last
  frames = 0
  raf = requestAnimationFrame(frame)
}
function stop() {
  running = false
  cancelAnimationFrame(raf)
}
const onVis = () => (document.hidden ? stop() : start())

onMounted(() => {
  const el = root.value!
  try {
    renderer = new THREE.WebGLRenderer({ antialias: true, powerPreference: 'high-performance' })
  } catch {
    emit('unsupported')
    return
  }
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, props.lite ? 1.25 : 1.5))
  renderer.setClearColor(0x020507, 1)
  el.prepend(renderer.domElement)
  scene = new THREE.Scene()
  camera = new THREE.PerspectiveCamera(42, 16 / 9, 0.5, 900)

  prism = new THREE.CylinderGeometry(0.86, 0.86, 1, 6, 1).translate(0, 0.5, 0).toNonIndexed()
  prism.computeVertexNormals()
  prismEdges = new THREE.EdgesGeometry(prism, 30)
  padBase = new THREE.CircleGeometry(1, 6, Math.PI / 2).rotateX(-Math.PI / 2)
  ringBase = new THREE.RingGeometry(0.92, 1.04, 6, 1, Math.PI / 2).rotateX(-Math.PI / 2)
  beamBaseGeo = new THREE.CylinderGeometry(1, 1, 1, 6, 1, true).translate(0, 0.5, 0)
  markerGeo = new THREE.OctahedronGeometry(0.55)
  // A unit hexagonal prism (radius 1, y 0..1) for the roof parts, sized per instance in ROOF_VS.
  roofBase = new THREE.CylinderGeometry(1, 1, 1, 6, 1).translate(0, 0.5, 0)
  const additive = { transparent: true, blending: THREE.AdditiveBlending, depthWrite: false }
  mats.column = new THREE.ShaderMaterial({ vertexShader: COLUMN_VS, fragmentShader: COLUMN_FS, uniforms: common })
  mats.edge = new THREE.ShaderMaterial({ vertexShader: EDGE_VS, fragmentShader: EDGE_FS, uniforms: common, ...additive })
  mats.pad = new THREE.ShaderMaterial({ vertexShader: PAD_VS, fragmentShader: PAD_FS, uniforms: common, ...additive })
  mats.ring = new THREE.ShaderMaterial({
    vertexShader: RING_VS,
    fragmentShader: RING_FS,
    uniforms: { uTime: common.uTime },
    ...additive,
    side: THREE.DoubleSide,
  })
  mats.beam = new THREE.ShaderMaterial({ vertexShader: BEAM_VS, fragmentShader: BEAM_FS, uniforms: { uTime: common.uTime }, ...additive, side: THREE.DoubleSide })
  mats.outline = new THREE.ShaderMaterial({ vertexShader: OUTLINE_VS, fragmentShader: OUTLINE_FS, uniforms: common, ...additive, side: THREE.DoubleSide })
  mats.scaffold = new THREE.ShaderMaterial({ vertexShader: SCAFFOLD_VS, fragmentShader: SCAFFOLD_FS, uniforms: common, ...additive })
  mats.roof = new THREE.ShaderMaterial({ vertexShader: ROOF_VS, fragmentShader: ROOF_FS, uniforms: common })
  mats.tip = new THREE.ShaderMaterial({ vertexShader: TIP_VS, fragmentShader: TIP_FS, uniforms: common, ...additive })
  mats.marker = new THREE.MeshBasicMaterial({ color: 0xffc24a, wireframe: true, transparent: true, opacity: 0.95 })
  mats.markerCore = new THREE.MeshBasicMaterial({ color: 0x7a4a00, ...additive })
  mats.sel = new THREE.LineBasicMaterial({ color: 0xc4b5fd, transparent: true, opacity: 1, depthTest: false })
  mats.hover = new THREE.LineBasicMaterial({ color: 0x9be7ff, transparent: true, opacity: 0.6, depthTest: false })
  mats.walk = new THREE.LineBasicMaterial({ color: 0x4db8ff, transparent: true, opacity: 1, depthTest: false })
  selEdges = new THREE.LineSegments(prismEdges, mats.sel)
  hoverEdges = new THREE.LineSegments(prismEdges, mats.hover)
  walkEdges = new THREE.LineSegments(prismEdges, mats.walk)
  selEdges.renderOrder = hoverEdges.renderOrder = walkEdges.renderOrder = 10
  scene.add(selEdges, hoverEdges, walkEdges)

  floorGeo = new THREE.PlaneGeometry(1, 1)
  floorMat = new THREE.ShaderMaterial({
    vertexShader: FLOOR_VS,
    fragmentShader: FLOOR_FS,
    uniforms: {
      uFocus: { value: new THREE.Vector3() },
      uTime: common.uTime,
      uBg: { value: BG.clone() },
      uFar: { value: 120 },
      uRipple: { value: new THREE.Vector3(0, 0, -1) },
      uSelCol: common.uSelCol,
    },
  })
  const floor = new THREE.Mesh(floorGeo, floorMat)
  floor.rotation.x = -Math.PI / 2
  floor.scale.set(1200, 1200, 1)
  // The honeycomb stands on the host layer's slab, so the floor grid runs at the slab's foot.
  floor.position.y = -SLAB_T
  scene.add(floor)
  if (!props.kiosk) {
    try {
      keyOpen.value = localStorage.getItem(KEY_KEY) === 'open'
    } catch {}
    try {
      const saved = JSON.parse(localStorage.getItem(LAYERS_KEY) || 'null')
      if (saved && typeof saved === 'object') layerShow.value = { host: saved.host !== false, net: saved.net !== false, agents: saved.agents !== false }
    } catch {}
  }
  // A kiosk is there to be watched, so it tours whatever the motion setting of its browser.
  calm = !props.kiosk && !!window.matchMedia?.('(prefers-reduced-motion: reduce)').matches
  layers = new SceneLayers(THREE, scene, common, el, {
    lite: !!props.lite,
    active: () => running,
    onData: (d) => (layerData.value = d),
    ripple: floorMat.uniforms.uRipple,
    calm,
    privacy: () => !!props.privacy,
    selectedAgent: () => agentSel.value,
    hoveredAgent: () => hoverAgent,
    onAgents: (a, available, stale) => {
      agentsData.value = a
      // Never show old or missing sessions as current (#559).
      agentsNote.value = !available ? 'session-dispatch not answering' : stale ? 'last known, session-dispatch slow' : ''
    },
  })
  layers.setVisible(layerShow.value.host, layerShow.value.net, layerShow.value.agents)
  if (calm || props.walk) touring.value = false
  resize()
  build()
  if (props.selectedUid) focusPod(props.selectedUid)

  const c = renderer.domElement
  c.addEventListener('pointerdown', onPointerDown)
  c.addEventListener('pointermove', onPointerMove)
  c.addEventListener('pointerup', onPointerUp)
  c.addEventListener('pointercancel', onPointerUp)
  c.addEventListener('pointerleave', onLeave)
  c.addEventListener('wheel', onWheel, { passive: false })
  c.addEventListener('contextmenu', (e: Event) => e.preventDefault())
  c.style.cursor = 'grab'
  ro = new ResizeObserver(resize)
  ro.observe(el)
  io = new IntersectionObserver(([entry]) => {
    visible = entry.isIntersecting
    visible ? start() : stop()
  })
  io.observe(el)
  document.addEventListener('visibilitychange', onVis)
  ;(window as any).__map3d = stats
  // For screenshot scripts: stop the tour and glide to a view (target x, z; distance, elevation, turn).
  ;(window as any).__map3dLook = lookAt
  // ... and where a namespace stands (its centre and radius), to aim __map3dLook at it.
  ;(window as any).__map3dWhere = (ns: string) => {
    const c = built?.clusters.find((x) => x.ns.name === ns)
    return c ? { x: c.x, z: c.z, radius: c.radius } : null
  }
  // For tests and screenshot scripts: feed the agents layer a list (as /api/agents3d would) and read it back.
  ;(window as any).__map3dAgents = { apply: (list: Agent[]) => layers?.agents.apply(list), list: () => agentsData.value, pick: showAgent, position: (n: string) => layers?.agents.position(n) }
  loadAlerts()
  loadDeploys()
  alertTimer = setInterval(() => {
    loadAlerts()
    loadDeploys()
  }, 60_000)
  logsTimer = setInterval(() => running && loadLogs(), LOGS_MS)
  // "4h 12m ago" in the info panel moves on while a stop is up.
  clockTimer = setInterval(() => (infoNow.value = Date.now()), 10_000)
  place()
  renderer.render(scene, camera)
  start()
})

onBeforeUnmount(() => {
  stop()
  clearInterval(alertTimer)
  clearInterval(clockTimer)
  clearInterval(logsTimer)
  document.removeEventListener('visibilitychange', onVis)
  ro?.disconnect()
  io?.disconnect()
  if (!renderer) return
  clearBuilt()
  layers?.dispose()
  layers = null
  for (const g of [prism, prismEdges, padBase, ringBase, beamBaseGeo, markerGeo, roofBase, floorGeo]) g?.dispose()
  for (const m of Object.values(mats)) m.dispose()
  floorMat?.dispose()
  renderer.dispose()
  renderer.forceContextLoss()
  renderer.domElement.remove()
  renderer = null
  if ((window as any).__map3d === stats) delete (window as any).__map3d
  if ((window as any).__map3dLook === lookAt) delete (window as any).__map3dLook
  delete (window as any).__map3dWhere
  delete (window as any).__map3dAgents
})

// A refresh with the same pods updates heights and colours in place; new or gone pods rebuild the scene
// (columns keep their heights, so nothing regrows). The drones read hTarget and aH themselves every frame, so they
// rise over a column that grows here without a rebuild.
watch(
  () => props.namespaces,
  () => {
    if (!scene) return
    const list = sortNamespaces(props.namespaces ?? []).filter((ns: any) => ns.pods.length)
    if (built && built.key === layoutKey(list)) {
      const byUid = new Map(list.flatMap((ns: any) => ns.pods.map((p: any) => [p.uid, p])))
      const changed = built.cells.some((c) => {
        const p = byUid.get(c.pod.uid)
        return p.health !== c.pod.health || ringKind(p, props.map) !== ringKind(c.pod, props.map)
      })
      if (!changed) {
        const mem = memoryScale(list.flatMap((ns: any) => ns.pods))
        built.cells.forEach((c, i) => {
          c.pod = byUid.get(c.pod.uid)
          built!.hTarget[i] = columnHeight(c.pod.memory_bytes == null ? null : position(c.pod.memory_bytes, mem))
        })
        for (const cl of built.clusters) cl.ns = list.find((x: any) => x.name === cl.ns.name)
        recolour()
        applyDetails()
        return
      }
    }
    build()
    countAlerts()
  },
)
// New log counts: only the antennas change.
watch(podLogs, () => applyDetails())
watch(
  () => props.selectedUid,
  (uid) => {
    if (uid) closeAgent()
    focusPod(uid)
  },
)
watch(touring, (on) => emit('touring', on), { immediate: true })
// Under the 2D phase: stop drawing; back on screen: size up again and carry on.
watch(
  () => props.hidden || props.paused,
  (h) => {
    if (h) return stop()
    resize()
    start()
  },
)

defineExpose({ resetView, toggleTour })
</script>

<template>
  <div ref="root" class="m3-root">
    <div ref="labelsEl" class="m3-labels" />
    <div class="m3-fx" />
    <div class="m3-hud m3-tl">
      <template v-if="walk && walkTotal">WALKTHROUGH ▸ {{ walkHeldShown ? 'PAUSED, CARRIES ON 30 S AFTER YOUR LAST TOUCH' : trackName ? trackName.toUpperCase() : 'ALL NAMESPACES' }}<span class="cur" /></template>
      <template v-else-if="touring">AUTO TOUR ▸ {{ tourDrone ? (privacy ? 'A SESSION' : `SESSION ${tourDrone.toUpperCase()}`) : trackName ? trackName.toUpperCase() : 'ALL NAMESPACES' }}<span class="cur" /></template>
      <template v-else>DRAG TO TURN · {{ lite ? 'PINCH' : 'SCROLL' }} TO ZOOM · {{ lite ? 'TAP' : 'CLICK' }} A COLUMN</template>
    </div>
    <div v-if="!kiosk" class="m3-ctrl">
      <button v-if="!walk" :class="{ on: touring }" :aria-pressed="touring" @click="toggleTour">{{ touring ? 'Stop tour' : 'Auto tour' }}</button>
      <button v-if="walkButton != null" :class="{ on: !!walkButton }" :aria-pressed="!!walkButton" title="Go through every building one at a time, full screen, with the server's CPU and memory" @click="emit('walk')">
        {{ walkButton ? 'Stop walkthrough' : 'Walkthrough' }}
      </button>
      <button @click="resetView">Reset view</button>
      <button v-if="canFullscreen" :class="{ on: fullscreen }" :aria-pressed="!!fullscreen" :title="fullscreen ? 'Exit full screen (Esc)' : 'Full screen'" @click="emit('fullscreen')">
        {{ fullscreen ? 'Exit full screen' : 'Full screen' }}
      </button>
    </div>
    <Map3DWalkHud v-if="walk" :host="layerData.host" :stop="walkStop" :index="walkIndex" :total="walkTotal" :lap="walkLap" :held="walkHeldShown" :lite="lite" :low="!kiosk" />
    <Map3DLayerKey
      v-if="!lite && !walk"
      :show-host="layerShow.host"
      :show-net="layerShow.net"
      :show-agents="layerShow.agents"
      :agent-count="agentsData.length"
      :kiosk="kiosk"
      :measured="layerData.net ? layerData.net.routes_measured : null"
      @toggle="toggleLayer"
    />
    <!-- The auto tour's info panel: what this stop is and how it is doing, readable from across the room. -->
    <Transition name="m3-info" mode="out-in">
      <aside v-if="info && infoStop" :key="infoStop.key" class="m3-info" :class="{ low: !kiosk && !fullscreen, bare: kiosk || fullscreen, sel: info.kind === 'ns', agent: info.kind === 'agent', lite }" aria-live="polite">
        <template v-if="info.kind === 'ns'">
          <div class="cap">NAMESPACE · AUTO TOUR</div>
          <div class="title">{{ info.title }}</div>
          <div v-if="info.title.toLowerCase() !== info.name" class="ns">{{ info.name }}</div>
          <p class="desc">{{ info.description }}</p>
          <div class="state" :class="info.tone"><i />{{ info.healthLine }}</div>
          <dl class="grid">
            <div><dt>Memory</dt><dd>{{ bytes(info.memoryBytes) }}</dd><small v-if="info.memoryLimitBytes">of {{ bytes(info.memoryLimitBytes) }} limit</small></div>
            <div><dt>CPU</dt><dd>{{ cores(info.cpuCores) }}</dd><small>cores</small></div>
            <div>
              <dt>Restarts</dt><dd :class="{ bad: info.restartingNow }">{{ info.restarts }}</dd>
              <small v-if="info.restartingNow" class="bad">{{ info.restartingNow }} restarting now</small>
              <small v-else-if="info.bootOnly">all at the node boot</small>
            </div>
            <div><dt>Up</dt><dd>{{ duration(info.newestAgeS) }}</dd><small v-if="duration(info.oldestAgeS) !== duration(info.newestAgeS)">oldest pod {{ duration(info.oldestAgeS) }}</small><small v-else>since pods started</small></div>
            <div class="wide">
              <dt>Last deploy</dt><dd>{{ info.deploy ? agoIso(info.deploy.at) : '—' }}</dd>
              <small v-if="info.deploy?.what">{{ info.deploy.what }}<template v-if="info.deploy.app && info.apps.length > 1"> ({{ info.deploy.app }})</template></small>
            </div>
            <div class="wide">
              <dt>Argo CD</dt>
              <dd v-if="info.argo" :class="info.argo.tone">{{ info.argo.sync }} · {{ info.argo.health }}</dd>
              <dd v-else>—</dd>
              <small>{{ info.argo ? (info.argo.apps > 1 ? `${info.argo.apps} apps, deployed from Git` : 'deployed from Git') : 'not deployed by Argo CD' }}</small>
            </div>
          </dl>
          <div class="al" :class="{ none: !info.alertCount }">
            <div class="k">◆ ALERTS · LAST 24 H<template v-if="info.alertCount"> · {{ info.alertCount }}</template></div>
            <div v-if="!info.alertCount" class="st">None</div>
            <div v-else-if="privacy" class="st">Details hidden in privacy mode</div>
            <template v-if="!privacy">
              <div v-for="(a, i) in info.alerts" :key="i" class="it">
                <div class="ti">{{ a.title }}</div>
                <div class="st" :class="a.state"><b>{{ alertWhen(a).word }}</b>{{ alertWhen(a).when }}<span v-if="a.review" class="rv"> · {{ reviewWord(a.review) }}</span></div>
                <div v-if="a.note" class="nt">“{{ a.note }}”</div>
              </div>
              <div v-if="info.moreAlerts" class="more">+ {{ info.moreAlerts }} more on the Alerts page</div>
            </template>
          </div>
        </template>
        <template v-else-if="info.kind === 'agent'">
          <div class="cap">AGENT · CLAUDE CODE SESSION<template v-if="touring"> · AUTO TOUR</template><button class="x" aria-label="Close" @click="closeAgent">×</button></div>
          <div class="title ag" :style="{ borderLeftColor: PHASE_CSS[info.agent.phase] ?? PHASE_CSS.running }">{{ privacy ? 'A session' : info.agent.name }}</div>
          <!-- What it is doing (the backend's `about`, from its task). Never on the privacy screen: prompts can be personal. -->
          <div v-if="privacy" class="about off"><span>Working on</span>Details hidden in privacy mode</div>
          <div v-else-if="info.agent.about" class="about"><span>Working on</span><p>{{ info.agent.about }}</p></div>
          <div class="state" :style="{ color: PHASE_CSS[info.agent.phase] ?? PHASE_CSS.running }"><i />{{ PHASE_WORD[info.agent.phase] ?? info.agent.phase }}</div>
          <dl class="grid">
            <div v-for="[k, v] in info.facts.filter(([k]) => k !== 'Phase')" :key="k" :class="{ wide: !lite && (k === 'Repo' || k === 'Runs on') }">
              <dt>{{ k }}</dt>
              <dd :style="k === 'Runs on' ? { color: placeCss(info.agent.place) } : undefined">{{ v }}</dd>
            </div>
          </dl>
          <a v-if="signedIn && !kiosk" class="go" :href="`/sessions/${encodeURIComponent(info.agent.name)}`">Open the session →</a>
        </template>
        <Map3DHostInfo v-else-if="info.kind === 'host'" :host="layerData.host" :net="layerData.net" />
        <template v-else>
          <div class="cap">THE WHOLE SERVER · AUTO TOUR</div>
          <div class="title">{{ info.title }}</div>
          <div class="ns">{{ info.namespaces }} namespaces · {{ info.pods }} pods</div>
          <p class="desc">{{ info.description }}</p>
          <div class="state" :class="info.tone"><i />{{ info.healthLine }}</div>
          <dl class="grid">
            <div><dt>Memory</dt><dd>{{ bytes(info.memoryBytes) }}</dd><small>in use</small></div>
            <div><dt>CPU</dt><dd>{{ cores(info.cpuCores) }}</dd><small>cores busy</small></div>
            <div>
              <dt>Restarts</dt><dd :class="{ bad: info.restartingNow }">{{ info.restarts }}</dd>
              <small v-if="info.restartingNow" class="bad">{{ info.restartingNow }} restarting now</small>
              <small v-else-if="info.bootOnly">all at the node boot</small>
              <small v-else>none restarting now</small>
            </div>
            <div><dt>Server up</dt><dd>{{ info.bootAt ? duration(Math.max(0, (infoNow - Date.parse(info.bootAt)) / 1000)) : '—' }}</dd><small>since the last boot</small></div>
            <div class="wide">
              <dt>Last deploy</dt><dd>{{ info.deploy ? agoIso(info.deploy.at) : '—' }}</dd>
              <small v-if="info.deploy">{{ info.deploy.app }}<template v-if="info.deploy.what">: {{ info.deploy.what }}</template></small>
            </div>
            <div class="wide">
              <dt>Argo CD</dt><dd :class="info.argo.tone">{{ info.argo.synced }} of {{ info.argo.apps }} apps synced</dd>
              <small>{{ info.argo.healthy }} healthy</small>
            </div>
          </dl>
          <div class="al" :class="{ none: !info.alertCount }">
            <div class="k">◆ ALERTS · LAST 24 H<template v-if="info.alertCount"> · {{ info.alertCount }}</template></div>
            <div v-if="!info.alertCount" class="st">None</div>
            <div v-for="a in info.alertNamespaces" :key="a.name" class="it row"><span class="ti">{{ a.name }}</span><b>{{ a.count }}</b></div>
            <div v-if="info.moreAlertNamespaces" class="more">+ {{ info.moreAlertNamespaces }} more namespaces</div>
          </div>
        </template>
      </aside>
    </Transition>
    <!-- The building key: the status colours with live counts always; what each detail means in two columns
         (always on the kiosk and in full screen, a click away on the page). -->
    <div v-if="!lite && !walk" class="m3-hud m3-key" :class="{ big: kiosk || fullscreen }">
      <div class="m3-status" aria-label="Building colour = status">
        <span v-for="k in STATUS_ORDER" :key="k" :title="STATUS_3D[k].what"><b :style="{ background: STATUS_3D[k].color }" />{{ STATUS_3D[k].label }} {{ counts[k] }}</span>
        <button v-if="!kiosk && !fullscreen" class="kt" :aria-expanded="keyShown" @click="toggleKey">{{ keyShown ? 'Hide key' : 'Building key' }}</button>
      </div>
      <div v-if="keyShown" class="rows">
        <span><i>▮</i>height = memory in use</span>
        <span><i class="sc">┆</i>dashed scaffold = memory limit</span>
        <span><i style="color: #ffd89a">▦</i>lit windows = CPU (more lit = more)</span>
        <span><i style="color: #c7d3e0">≡</i>roof pips = restarts (spire = 6+)</span>
        <span><i style="color: #eaf2ff">↑</i>antenna = log lines/min (15 min)<template v-if="!podLogs"> · no data</template></span>
        <span><i style="color: #eaf2ff">●</i>tip: white · <b class="w">amber</b> warnings · <b class="e">red</b> errors</span>
        <span><i style="color: #d6eeff">▔</i>bright roof band = network traffic</span>
        <span><i style="color: #e6f6ff">▭</i>plaques = CPU · MEM · restarts · logs</span>
        <span><i style="color: #ff5a3c">◎</i>fast red ring = restarting now</span>
        <span><i style="color: #2fd9bf">◎</i>slow teal ring = deployed, last 30 min</span>
        <span><i style="color: #ffc24a">┃</i>beam = not ready or failing</span>
        <span><i style="color: #ffc24a">◆</i>alerts naming it, 24 h<template v-if="alertTotal"> ({{ alertTotal }})</template></span>
        <span><i style="color: #4db8ff">⬡</i>blue floor + ripple = namespace shown</span>
        <span v-if="layerShow.agents"><i style="color: #4db8ff">✣</i>drone = a Claude Code session ({{ agentsData.length }})<template v-if="agentsNote"> · <b style="color: #ffc24a">{{ agentsNote }}</b></template></span>
        <span><i style="color: #ff6b5a">✷</i>pulsing building = failing</span>
      </div>
    </div>
  </div>
</template>

<style scoped>
.m3-root {
  position: relative;
  overflow: hidden;
  background: #020507;
  border: 1px solid var(--m-border, #262b36);
  border-radius: 10px;
  height: clamp(420px, 64vh, 780px);
  user-select: none;
  /* The info panel sizes its type from the view's height (cqh). */
  container-type: size;
}
.m3-root :deep(canvas) {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  display: block;
  touch-action: pan-y;
}
.m3-fx {
  position: absolute;
  inset: 0;
  pointer-events: none;
  background:
    repeating-linear-gradient(0deg, rgb(0 0 0 / 18%) 0 1px, transparent 1px 3px),
    radial-gradient(ellipse at center, transparent 60%, rgb(0 0 0 / 55%) 100%);
}
.m3-labels {
  position: absolute;
  inset: 0;
  pointer-events: none;
}
.m3-labels :deep(.m3-label) {
  position: absolute;
  left: 0;
  top: 0;
  font-family: 'JetBrains Mono Variable', 'SF Mono', Menlo, monospace;
  color: #8ff0ff;
  font-size: 11.5px;
  white-space: nowrap;
  text-align: center;
  text-shadow: 0 0 3px #000, 0 0 8px rgb(60 200 255 / 60%);
  will-change: transform, opacity;
  transition: opacity 0.5s ease;
}
.m3-labels :deep(.m3-label b) {
  display: block;
  font-weight: 700;
  letter-spacing: 0.05em;
  color: #dffbff;
}
.m3-labels :deep(.m3-label small) {
  color: #49b3cf;
  font-size: 10px;
}
.m3-labels :deep(.m3-label.warn b) {
  color: #ffc24a;
}
.m3-labels :deep(.m3-label.bad b) {
  color: #ff6b5a;
}
.m3-labels :deep(.m3-label .al) {
  color: #ffc24a;
}
.m3-labels :deep(.m3-label.focus b) {
  font-size: 15px;
  color: #fff;
  text-shadow: 0 0 3px #000, 0 0 12px rgb(77 184 255 / 90%);
}
/* The numbers on a building's side: a small dark plate, one line per number. */
.m3-labels :deep(.m3-plaque) {
  position: absolute;
  left: 0;
  top: 0;
  display: grid;
  gap: 0;
  padding: 2px 5px 3px;
  font-family: 'JetBrains Mono Variable', 'SF Mono', Menlo, monospace;
  font-size: 9.5px;
  line-height: 1.25;
  white-space: nowrap;
  color: #f2f7fb;
  background: rgb(4 10 14 / 78%);
  border: 1px solid rgb(220 235 245 / 28%);
  border-radius: 3px;
  font-variant-numeric: tabular-nums;
  will-change: transform, opacity;
  transition: opacity 0.4s ease;
}
.m3-labels :deep(.m3-plaque i) {
  font-style: normal;
  color: #8fb3c4;
  margin-right: 4px;
}
.m3-status {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 2px 10px;
}
.m3-status b {
  display: inline-block;
  width: 10px;
  height: 10px;
  border-radius: 2px;
  margin-right: 5px;
  vertical-align: -1px;
}
.m3-key b.w {
  color: #ffb833;
}
.m3-key b.e {
  color: #ff4030;
}
.m3-hud {
  position: absolute;
  pointer-events: none;
  color: #6fe7ff;
  font-family: 'JetBrains Mono Variable', 'SF Mono', Menlo, monospace;
  text-shadow: 0 0 5px rgb(80 220 255 / 55%);
  letter-spacing: 0.04em;
  font-size: 11.5px;
}
.m3-tl {
  left: 12px;
  top: 10px;
}
.cur {
  display: inline-block;
  width: 7px;
  height: 13px;
  background: #6fe7ff;
  vertical-align: -2px;
  margin-left: 4px;
  animation: m3-blink 1s steps(1) infinite;
}
@keyframes m3-blink {
  50% {
    opacity: 0;
  }
}
.m3-key {
  left: 12px;
  bottom: 10px;
  max-width: calc(100% - 24px);
  box-sizing: border-box;
  background: rgb(2 12 16 / 72%);
  border: 1px solid rgb(90 220 255 / 30%);
  border-radius: 6px;
  padding: 6px 10px;
  color: #a9eefc;
  font-size: 10.5px;
}
/* Kiosk and full screen: read from across the room, sized with the view (as the layer key is). */
.m3-key.big {
  font-size: max(10.5px, 1.2cqh);
}
.m3-key .rows {
  display: grid;
  grid-template-columns: auto auto;
  gap: 1px 16px;
  margin-top: 4px;
  padding-top: 4px;
  border-top: 1px solid rgb(90 220 255 / 18%);
}
.m3-key .rows span {
  white-space: nowrap;
}
.m3-key .kt {
  pointer-events: auto;
  margin-left: 4px;
  background: none;
  border: 1px solid rgb(90 220 255 / 35%);
  border-radius: 999px;
  color: #a9eefc;
  font: inherit;
  padding: 0 8px;
  cursor: pointer;
}
.m3-key .kt:hover {
  color: #fff;
  border-color: rgb(90 220 255 / 70%);
}
.m3-key i.sc {
  color: #9fc6d6;
}
.m3-key i {
  font-style: normal;
  display: inline-block;
  width: 16px;
  text-align: center;
  margin-right: 4px;
  color: #6fe7ff;
}
/* The info panel. Sized in container units (1cqh = 1% of the view's height), so the kiosk at 1920x1080 gets
   type readable across a room and the same panel fits the smaller view on the page. Its width is what
   panelFrac() in the script reserves when it shifts the camera. */
.m3-info {
  position: absolute;
  z-index: 2;
  right: 12px;
  top: 12px;
  width: min(32cqw, 58cqh);
  max-height: calc(100% - 24px);
  overflow: hidden;
  box-sizing: border-box;
  pointer-events: none;
  padding: max(10px, 1.8cqh) max(12px, 2cqh);
  font-size: max(12px, 1.9cqh);
  line-height: 1.35;
  color: #a9eefc;
  background: rgb(2 12 16 / 92%);
  border: 1px solid rgb(90 220 255 / 32%);
  border-radius: 8px;
  box-shadow: 0 0 24px rgb(60 200 255 / 8%) inset;
}
/* Below the tour / full screen buttons when they are there; clear of the status line on the bare map. */
.m3-info.low {
  top: 46px;
  max-height: calc(100% - 58px);
}
.m3-info.bare {
  max-height: calc(100% - 64px);
}
.m3-info .cap {
  font-family: 'JetBrains Mono Variable', 'SF Mono', Menlo, monospace;
  font-size: max(10px, 1.35cqh);
  letter-spacing: 0.16em;
  color: #49b3cf;
}
.m3-info .title {
  margin-top: 0.3em;
  font-size: max(19px, 3.9cqh);
  font-weight: 750;
  line-height: 1.1;
  color: #fff;
}
/* A namespace stop: the selection blue (SEL_RGB in the script) on the panel's edge and the heading's bar, the
   same blue that lights the namespace's floor and its ripple. */
.m3-info.sel {
  border-color: rgb(77 184 255 / 75%);
  box-shadow:
    0 0 24px rgb(77 184 255 / 14%) inset,
    0 0 18px rgb(77 184 255 / 18%);
}
.m3-info.sel .title {
  border-left: 0.16em solid #4db8ff;
  padding-left: 0.4em;
  text-shadow: 0 0 14px rgb(77 184 255 / 55%);
}
.m3-info.sel .ns {
  color: #4db8ff;
  padding-left: 0.75em;
}
.m3-info .ns {
  font-family: 'JetBrains Mono Variable', 'SF Mono', Menlo, monospace;
  font-size: max(11px, 1.6cqh);
  color: #8ff0ff;
  margin-top: 0.2em;
}
.m3-info .desc {
  margin: 0.7em 0 0;
  font-size: max(13px, 2.15cqh);
  color: #dff7ff;
}
.m3-info .state {
  display: flex;
  align-items: center;
  gap: 0.5em;
  margin-top: 0.8em;
  font-size: max(13px, 2.2cqh);
  font-weight: 650;
  color: #5fe08a;
}
.m3-info .state i {
  width: 0.62em;
  height: 0.62em;
  border-radius: 50%;
  background: currentColor;
  box-shadow: 0 0 8px currentColor;
  flex: none;
}
.m3-info .state.warn,
.m3-info .warn {
  color: #ffc24a;
}
.m3-info .state.bad,
.m3-info .bad {
  color: #ff6b5a;
}
.m3-info dd.ok {
  color: #5fe08a;
}
.m3-info .grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 0.75em 1em;
  margin: 0.9em 0 0;
  padding-top: 0.8em;
  border-top: 1px solid rgb(90 220 255 / 18%);
}
.m3-info .grid > div {
  min-width: 0;
}
.m3-info .grid .wide {
  grid-column: 1 / -1;
}
.m3-info dt {
  font-family: 'JetBrains Mono Variable', 'SF Mono', Menlo, monospace;
  font-size: max(10px, 1.3cqh);
  letter-spacing: 0.12em;
  text-transform: uppercase;
  color: #49b3cf;
}
.m3-info dd {
  margin: 0.1em 0 0;
  font-size: max(15px, 2.6cqh);
  font-weight: 700;
  color: #fff;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.m3-info small {
  display: block;
  font-size: max(11px, 1.55cqh);
  color: #8fd8ff;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.m3-info .al {
  margin-top: 0.9em;
  padding-top: 0.8em;
  border-top: 1px solid rgb(255 194 74 / 30%);
}
.m3-info .al.none {
  border-top-color: rgb(90 220 255 / 18%);
}
.m3-info .al .k {
  font-family: 'JetBrains Mono Variable', 'SF Mono', Menlo, monospace;
  color: #ffc24a;
  font-size: max(10px, 1.35cqh);
  letter-spacing: 0.14em;
  margin-bottom: 0.3em;
}
.m3-info .al.none .k {
  color: #49b3cf;
}
.m3-info .al.none .st {
  color: #5fe08a;
}
.m3-info .al .it {
  padding: 0.45em 0;
  border-top: 1px solid rgb(255 194 74 / 16%);
}
.m3-info .al .it:first-of-type {
  border-top: 0;
  padding-top: 0;
}
.m3-info .al .it.row {
  display: flex;
  justify-content: space-between;
  gap: 1em;
  padding: 0.2em 0;
  border-top: 0;
}
.m3-info .al .it.row b {
  color: #ffc24a;
}
.m3-info .al .ti {
  font-size: max(13px, 2cqh);
  color: #fff;
  font-weight: 650;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}
.m3-info .al .st {
  margin-top: 0.15em;
  font-size: max(11px, 1.65cqh);
  font-variant-numeric: tabular-nums;
}
.m3-info .al .st b {
  font-weight: 700;
  letter-spacing: 0.08em;
  margin-right: 0.5em;
  color: #ffc24a;
}
.m3-info .al .st.firing b {
  color: #ff6b5a;
}
.m3-info .al .st.recovered b {
  color: #5fe08a;
}
.m3-info .al .rv {
  color: #8fd8ff;
}
.m3-info .al .nt {
  color: #e6fbff;
  font-style: italic;
  font-size: max(11px, 1.65cqh);
  margin-top: 0.15em;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}
.m3-info .al .more {
  color: #ffc24a;
  font-size: max(11px, 1.6cqh);
  margin-top: 0.2em;
}
/* A drone's panel: its name barred in its LED colour, a close button and the link to its session. */
.m3-info.agent {
  pointer-events: auto;
}
.m3-info.lite {
  left: 12px;
  right: 12px;
  top: auto;
  bottom: 12px;
  width: auto;
  max-height: 46%;
  overflow: auto;
  font-size: 12px;
}
.m3-info.lite .title {
  font-size: 18px;
}
.m3-info.lite dd {
  font-size: 14px;
}
.m3-info .cap .x {
  float: right;
  background: none;
  border: 0;
  color: #8fd8ff;
  font-size: 1.6em;
  line-height: 0.6;
  cursor: pointer;
  padding: 0 0 0 0.4em;
}
.m3-info .title.ag {
  border-left: 0.16em solid;
  padding-left: 0.4em;
  overflow-wrap: anywhere;
}
/* The session's caption: what it is working on, in larger type under its name. */
.m3-info .about {
  margin-top: 0.7em;
  font-size: max(14px, 2.1cqh);
  line-height: 1.3;
  color: #e6f6ff;
}
.m3-info .about span {
  display: block;
  font-family: 'JetBrains Mono Variable', 'SF Mono', Menlo, monospace;
  font-size: max(9px, 1.15cqh);
  letter-spacing: 0.14em;
  text-transform: uppercase;
  color: #49b3cf;
  margin-bottom: 0.25em;
}
.m3-info .about p {
  margin: 0;
  overflow-wrap: anywhere;
}
/* Not .hidden: Tailwind's utility of that name would hide it. */
.m3-info .about.off {
  color: #8aa0ad;
  font-style: italic;
}
.m3-info.lite .about {
  font-size: 14px;
  margin-top: 0.45em;
}
/* Phones: at most three lines. */
.m3-info.lite .about p {
  display: -webkit-box;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 3;
  line-clamp: 3;
  overflow: hidden;
}
.m3-info .go {
  display: inline-block;
  margin-top: 0.9em;
  color: #8ff0ff;
  font-weight: 650;
  text-decoration: none;
  border-bottom: 1px solid rgb(143 240 255 / 40%);
}
/* Fades between tour stops: out, then the next one in. */
.m3-info-enter-active,
.m3-info-leave-active {
  transition:
    opacity 0.45s ease,
    transform 0.45s ease;
}
.m3-info-enter-from,
.m3-info-leave-to {
  opacity: 0;
  transform: translateX(10px);
}
.m3-ctrl {
  position: absolute;
  right: 10px;
  top: 8px;
  display: flex;
  gap: 6px;
}
.m3-ctrl button {
  background: rgb(2 12 16 / 75%);
  color: #a9eefc;
  border: 1px solid rgb(90 220 255 / 35%);
  border-radius: 999px;
  padding: 4px 12px;
  font-size: 12px;
}
.m3-ctrl button:hover {
  color: #fff;
  border-color: rgb(90 220 255 / 70%);
}
.m3-ctrl button.on {
  background: rgb(60 200 255 / 18%);
  color: #fff;
}
@media (max-width: 640px) {
  .m3-root {
    height: 62vh;
    min-height: 360px;
  }
  .m3-tl {
    top: 44px;
    font-size: 10.5px;
  }
}
@media (prefers-reduced-motion: reduce) {
  .cur {
    animation: none;
  }
  .m3-info-enter-active,
  .m3-info-leave-active {
    transition: opacity 0.3s ease;
  }
  .m3-info-enter-from,
  .m3-info-leave-to {
    transform: none;
  }
}
</style>
