// The host and network layers inside the 3D map's one scene (components/ClusterMap3D.vue): the chassis slab
// under the honeycomb with the R630's own numbers (utils/map3dHost.ts) and the links between apps
// (utils/map3dNetwork.ts). Data: /api/host3d every 10 s, /api/net3d every 60 s, fetched only while the view runs.
//
// Everything here is made once, when the view opens: a new layout or new data only rewrites the contents of
// fixed-size buffers (setDrawRange / instanceCount), so a kiosk running for days allocates no new GPU objects
// and nothing per frame. dispose() frees it all.
import {
  CORE_TILE,
  CPU_PLATE_H,
  CPU_SOCKETS,
  DIMM_GIB,
  DIMM_H,
  DIMM_LEN,
  DIMM_POPULATED,
  DIMM_SLOTS_PER_BANK,
  DIMM_T,
  DRUM_H,
  DRUM_R,
  SLAB_T,
  bayLights,
  cpuLayout,
  diskTone,
  drumDims,
  drumLabel,
  edacErrors,
  logLevel,
  memorySplit,
  slabLayout,
  upsState,
  type DrumDim,
  type Slab,
} from './map3dHost.ts'
import { bytes, rate } from './format.ts'
import { RIPPLE_REACH } from './ripple.ts'
import { CLOUD_UNDER, CLOUD_Y, RING_OFF, lanSpan, netScene, particleCounts, PARTICLE_CAP, PARTICLE_CAP_LITE, type Arc, type NetScene, type Vec3 } from './map3dNetwork.ts'
import { PATH_POINTS, laneOf, pathLengths, streetGrid, streetPath } from './map3dStreets.ts'
import { AgentsLayer } from './map3dAgentsLayer.ts'
import type { Agent } from './map3dAgents.ts'

const SLAB_VS = `
varying vec3 vW; varying vec3 vN;
void main() { vec4 w = modelMatrix * vec4(position, 1.0); vW = w.xyz; vN = normal; gl_Position = projectionMatrix * viewMatrix * w; }`
const SLAB_FS = `
uniform float uCpu; uniform float uTime; uniform vec3 uCam; uniform vec3 uFog; uniform vec2 uFogRange; uniform float uTop;
uniform vec3 uRipple; uniform vec3 uSelCol;
varying vec3 vW; varying vec3 vN;
float grid(vec2 p) { vec2 g = abs(fract(p - 0.5) - 0.5) / fwidth(p); return 1.0 - min(min(g.x, g.y), 1.0); }
void main() {
  vec3 c;
  if (vN.y > 0.5) {
    // The chassis top: dark, with a fine grid that brightens and breathes (slowly, a little) with total CPU.
    float breathe = 0.85 + 0.15 * sin(uTime * 0.7);
    float g = grid(vW.xz / 2.0) * 0.6 + grid(vW.xz / 10.0);
    c = vec3(0.022, 0.04, 0.05) + vec3(0.05, 0.36, 0.42) * g * (0.16 + 0.5 * uCpu * breathe);
    // The map's one-shot blue ripple (ClusterMap3D, utils/ripple.ts) runs across the slab, where the pods stand.
    if (uRipple.z >= 0.0) {
      float r = uRipple.z;
      float ring = (1.0 - smoothstep(0.0, 2.2, abs(length(vW.xz - uRipple.xy) - r))) * (1.0 - r / ${RIPPLE_REACH.toFixed(1)});
      c += uSelCol * ring * (0.32 + 0.4 * g);
    }
  } else {
    // Sides: brushed dark metal, lighter towards the top edge, one faint seam.
    float h = clamp((vW.y - uTop) / ${SLAB_T.toFixed(2)} + 1.0, 0.0, 1.0);
    c = vec3(0.07, 0.1, 0.12) * (0.55 + 0.6 * h);
    c += vec3(0.05, 0.3, 0.36) * (1.0 - smoothstep(0.0, 0.035, abs(h - 0.82))) * 0.35;
  }
  float fog = smoothstep(uFogRange.x, uFogRange.y, length(uCam - vW));
  gl_FragColor = vec4(mix(c, uFog, fog), 1.0);
}`
// CPU: one square tile per logical core on its chip's package (aCore = x, z), raised and lit by its busy % (aVal):
// an idle core is a dim ice-blue tile, a busy one rises white, a pegged one turns amber.
const CORE_VS = `
attribute vec2 aCore; attribute float aVal;
uniform vec3 uCam; uniform vec2 uFogRange; uniform float uTop;
varying vec3 vCol; varying float vFog;
void main() {
  vec3 p = position * vec3(${CORE_TILE.toFixed(2)}, 0.06 + aVal * 0.6, ${CORE_TILE.toFixed(2)});
  vec3 w = vec3(p.x + aCore.x, p.y + uTop + ${CPU_PLATE_H.toFixed(2)}, p.z + aCore.y);
  vec3 dim = vec3(0.16, 0.34, 0.5), hot = vec3(0.82, 0.96, 1.0);
  vCol = mix(dim, hot, smoothstep(0.0, 0.9, aVal)) * (0.7 + 0.3 * step(0.5, normal.y));
  vCol = mix(vCol, vec3(1.0, 0.72, 0.3), smoothstep(0.85, 1.0, aVal));
  vFog = smoothstep(uFogRange.x, uFogRange.y, length(uCam - w));
  gl_Position = projectionMatrix * viewMatrix * vec4(w, 1.0);
}`
const TINT_FS = `
uniform vec3 uFog; varying vec3 vCol; varying float vFog;
void main() { gl_FragColor = vec4(mix(vCol, uFog, vFog), 1.0); }`
// Memory: one instance per DIMM slot (aSlot = x, z, the stick's place in the fill order or -1 for an empty slot).
// A stick lights from the bottom up: apps (orange), then cache (blue), the rest dark board with faint chips.
const DIMM_VS = `
attribute vec3 aSlot;
uniform float uTop;
varying vec3 vW; varying vec3 vN; varying float vH; varying float vU; varying float vStick;
void main() {
  vec3 p = position;
  float empty = step(aSlot.z, -0.5);
  p *= vec3(${DIMM_T.toFixed(2)} * (1.0 + empty * 1.2), mix(${DIMM_H.toFixed(2)}, 0.14, empty), ${DIMM_LEN.toFixed(2)});
  vW = vec3(p.x + aSlot.x, p.y + uTop, p.z + aSlot.y);
  vN = normal; vH = position.y; vU = position.z + 0.5; vStick = aSlot.z;
  gl_Position = projectionMatrix * viewMatrix * vec4(vW, 1.0);
}`
const DIMM_FS = `
uniform float uApps; uniform float uCache; uniform float uTime; uniform vec3 uCam; uniform vec3 uFog; uniform vec2 uFogRange;
varying vec3 vW; varying vec3 vN; varying float vH; varying float vU; varying float vStick;
void main() {
  vec3 c;
  float side = abs(vN.x) > 0.5 ? 1.0 : 0.0;
  if (vStick < -0.5) {
    // An empty slot: a low dark socket with a faint lit lip.
    c = vec3(0.025, 0.06, 0.07) + vec3(0.05, 0.25, 0.3) * step(0.75, vH) * 0.6;
  } else {
    float n = ${DIMM_POPULATED.length.toFixed(1)};
    float apps = clamp(uApps * n - vStick, 0.0, 1.0), cache = clamp((uApps + uCache) * n - vStick, 0.0, 1.0);
    float lv = vN.y > 0.5 ? 0.995 : vH;
    float chip = side * step(0.14, fract(vU * 8.0)) * step(fract(vU * 8.0), 0.86) * step(0.3, vH) * step(vH, 0.84);
    float shimmer = 0.88 + 0.12 * sin(vH * 14.0 - uTime * 2.2 + vStick * 1.7);
    if (lv < apps) c = vec3(1.0, 0.56, 0.2) * shimmer;
    else if (lv < cache) c = vec3(0.3, 0.5, 1.0) * shimmer;
    else c = vec3(0.05, 0.15, 0.15);
    c *= 0.62 + 0.5 * chip + 0.25 * step(0.5, vN.y);
    // Free memory: dark board, its chips and its top edge faintly lit so an empty stick still reads as a stick.
    if (lv >= cache) c += vec3(0.04, 0.2, 0.22) * (chip + 0.8 * step(0.95, vH) * side);
    // Gold contacts along the foot.
    c = mix(c, vec3(0.55, 0.42, 0.14), step(vH, 0.07) * side);
  }
  float fog = smoothstep(uFogRange.x, uFogRange.y, length(uCam - vW));
  gl_FragColor = vec4(mix(c, uFog, fog), 1.0);
}`
const BAY_VS = `
attribute vec3 aPos; attribute vec3 aCol;
uniform vec3 uCam; uniform vec2 uFogRange;
varying vec3 vCol; varying float vFog;
void main() {
  vec3 w = position * vec3(0.42, 0.24, 0.08) + aPos;
  vCol = aCol; vFog = smoothstep(uFogRange.x, uFogRange.y, length(uCam - w));
  gl_Position = projectionMatrix * viewMatrix * vec4(w, 1.0);
}`
const LINE_VS = `
attribute float aS; attribute vec3 aCol; attribute float aA; attribute float aDash;
uniform vec3 uCam; uniform vec2 uFogRange;
varying vec3 vCol; varying float vS; varying float vDash;
void main() {
  float fog = smoothstep(uFogRange.x, uFogRange.y, length(uCam - position));
  vCol = aCol * aA * (1.0 - fog); vS = aS; vDash = aDash;
  gl_Position = projectionMatrix * viewMatrix * vec4(position, 1.0);
}`
const LINE_FS = `
varying vec3 vCol; varying float vS; varying float vDash;
void main() { if (vDash > 0.5 && fract(vS * 1.1) > 0.55) discard; gl_FragColor = vec4(vCol, 1.0); }`
const FLOW_VS = `
attribute vec3 aP1; attribute vec3 aP2; attribute vec3 aCol; attribute vec3 aRun;
uniform float uTime; uniform float uPx; uniform vec3 uCam; uniform vec2 uFogRange;
varying vec3 vCol; varying float vA; varying float vBit;
void main() {
  float k = fract(uTime * aRun.y + aRun.x), u = 1.0 - k;
  vec3 p = u * u * position + 2.0 * u * k * aP1 + k * k * aP2;
  vec4 mv = viewMatrix * vec4(p, 1.0);
  gl_Position = projectionMatrix * mv;
  // A negative size marks the uplink's bits: drawn as small upright bars that flicker, not round dots.
  vBit = step(aRun.z, 0.0);
  gl_PointSize = abs(aRun.z) * uPx / max(1.0, -mv.z);
  vA = (1.0 - smoothstep(uFogRange.x, uFogRange.y, length(uCam - p))) * smoothstep(0.0, 0.06, k) * smoothstep(1.0, 0.94, k);
  vA *= 1.0 - vBit * 0.45 * step(0.5, fract(aRun.x * 37.0 + uTime * 2.5));
  vCol = aCol;
}`
const FLOW_FS = `
varying vec3 vCol; varying float vA; varying float vBit;
void main() {
  vec2 c = gl_PointCoord - 0.5;
  if (vBit > 0.5) { if (abs(c.x) > 0.17 || abs(c.y) > 0.45) discard; gl_FragColor = vec4(vCol * vA, 1.0); return; }
  float d = dot(c, c); if (d > 0.25) discard; float a = 1.0 - d * 4.0; gl_FragColor = vec4(vCol * a * a * vA, 1.0);
}`
const TICK_VS = `
attribute vec3 aTick;
uniform float uTime; uniform float uPx; uniform vec3 uCam; uniform vec2 uFogRange;
varying vec3 vCol; varying float vA;
void main() {
  float seed = aTick.x;
  float k = fract(uTime * (0.3 + 0.25 * fract(seed * 5.3)) + seed * 13.7);
  vec3 p = position + vec3(0.0, k * 2.4, 0.0);
  vec4 mv = viewMatrix * vec4(p, 1.0);
  gl_Position = projectionMatrix * mv;
  float on = step(fract(seed * 3.7), aTick.z);
  gl_PointSize = on * 0.3 * uPx / max(1.0, -mv.z);
  vA = on * (1.0 - k) * (1.0 - smoothstep(uFogRange.x, uFogRange.y, length(uCam - p)));
  vCol = aTick.y > 0.5 ? vec3(0.82, 0.74, 1.0) : vec3(0.4, 0.9, 1.0);
}`
const DOT_FS = `
varying vec3 vCol; varying float vA;
void main() { vec2 c = gl_PointCoord - 0.5; float d = dot(c, c); if (d > 0.25) discard; float a = 1.0 - d * 4.0; gl_FragColor = vec4(vCol * a * a * vA, 1.0); }`
// Streets (utils/map3dStreets.ts): light-cycle trails along each link's street path. The paths are rows of a
// small float texture (PATH_POINTS corners: x, y, z and the length so far); every trail is one instance, a flat
// ribbon of TRAIL_SEG pieces that follows its head round the corners and fades towards the tail.
//   aRun: path row, phase 0..1, speed (units/s), tail length   aLook: colour, half width
const TRAIL_VS = `
uniform highp sampler2D uPaths; uniform float uTime; uniform float uPx; uniform vec3 uCam; uniform vec2 uFogRange;
attribute vec4 aRun; attribute vec4 aLook; attribute vec2 aSeg;
varying vec3 vCol; varying float vA;
vec3 along(int row, float s) {
  vec4 prev = texelFetch(uPaths, ivec2(0, row), 0);
  for (int i = 1; i < ${PATH_POINTS}; i++) {
    vec4 p = texelFetch(uPaths, ivec2(i, row), 0);
    if (s <= p.w) return mix(prev.xyz, p.xyz, clamp((s - prev.w) / max(1e-4, p.w - prev.w), 0.0, 1.0));
    prev = p;
  }
  return prev.xyz;
}
void main() {
  int row = int(aRun.x + 0.5);
  float total = texelFetch(uPaths, ivec2(${PATH_POINTS - 1}, row), 0).w;
  float cyc = total + aRun.w;
  float s = mod(uTime * aRun.z + aRun.y * cyc, cyc) - aSeg.x * aRun.w;
  float sc = clamp(s, 0.0, total);
  vec3 p = along(row, sc);
  vec3 q = along(row, min(total, sc + 0.06)) - along(row, max(0.0, sc - 0.06));
  vec2 d = dot(q.xz, q.xz) > 1e-6 ? normalize(q.xz) : vec2(1.0, 0.0);
  p.xz += vec2(-d.y, d.x) * aSeg.y * aLook.w;
  vec4 mv = viewMatrix * vec4(p, 1.0);
  gl_Position = projectionMatrix * mv;
#ifdef HEAD
  gl_PointSize = aLook.w * 5.0 * uPx / max(1.0, -mv.z);
#endif
  float fade = pow(1.0 - aSeg.x, 1.7);
  vA = step(0.0, s) * step(s, total) * fade * (1.0 - smoothstep(uFogRange.x, uFogRange.y, length(uCam - p)));
  vCol = mix(aLook.rgb, vec3(1.0), 0.35 * (1.0 - aSeg.x) * (1.0 - aSeg.x));
}`
const TRAIL_FS = `
varying vec3 vCol; varying float vA;
void main() { gl_FragColor = vec4(vCol * vA, 1.0); }`
const PAD_VS = `
attribute vec2 aPos; uniform float uY; uniform vec3 uCam; uniform vec2 uFogRange;
varying vec3 vCol; varying float vFog;
void main() {
  vec3 w = vec3(position.x + aPos.x, uY, position.z + aPos.y);
  vCol = vec3(0.32, 0.28, 0.6); vFog = smoothstep(uFogRange.x, uFogRange.y, length(uCam - w));
  gl_Position = projectionMatrix * viewMatrix * vec4(w, 1.0);
}`

const COL = {
  rx: [0.37, 0.83, 1.0],
  tx: [1.0, 0.71, 0.33],
  route: [0.45, 0.95, 1.0],
  allowed: [0.62, 0.55, 1.0],
} as const
const DISK_COL = { ok: [0.18, 0.7, 0.86], warn: [1.0, 0.7, 0.16], bad: [1.0, 0.3, 0.22] } as const
/** Label colours: the CPU's ice blue and the memory's orange match their elements. */
const LABEL_TONE: Record<string, string> = { '': '#8fe3f5', warn: '#ffc24a', bad: '#ff6b5a', net: '#b7adff', cpu: '#cfeaff', mem: '#ffb06a' }
const ARC_SEG = 20
const MAX_ARCS = 160
const MAX_CORES = 128
const MAX_BAYS = 12
const MAX_LAN = 16
const TICKS_PER = 16
const TRAIL_SEG = 6
const TRAIL_SEG_LITE = 4
/** The uplink cloud's size (its puffs are scaled by this) and its puffs: offset (x, y, z) from its centre and radius. */
const CLOUD_SCALE = 0.6
const CLOUD_PUFFS = [
  [0, 0.3, 0, 1.9],
  [2.0, -0.15, 0.2, 1.4],
  [-2.0, -0.2, -0.15, 1.45],
  [0.8, 1.1, -0.6, 1.25],
  [-0.85, 0.9, 0.75, 1.2],
  [3.5, -0.55, 0, 0.9],
  [-3.5, -0.5, 0.05, 0.9],
  [0, -0.45, 1.3, 1.1],
  [0.2, -0.45, -1.3, 1.1],
] as const

export interface LayerData {
  host: any | null
  net: any | null
}

export interface LayerOptions {
  lite: boolean
  /** The view is drawing (not hidden, tab visible): fetch only then. */
  active: () => boolean
  onData?: (d: LayerData) => void
  /** The floor's ripple uniform (origin x, z and radius), so the ripple shows on the slab too. */
  ripple?: { value: any }
  /** The agents layer (utils/map3dAgentsLayer.ts): little motion (reduced-motion), privacy mode (no names), the
   *  picked drone, and its data. */
  calm?: boolean
  privacy?: () => boolean
  selectedAgent?: () => string | null
  /** The drone under the mouse (a landed drone's name shows only then or when picked). */
  hoveredAgent?: () => string | null
  onAgents?: (agents: Agent[], available: boolean, stale: boolean) => void
}

const ease = (cur: number, target: number, rate: number, dt: number) => cur + (target - cur) * (1 - Math.exp(-rate * dt))

export class SceneLayers {
  readonly host: any
  readonly net: any
  /** The drones: Claude Code sessions over the apps they work on. */
  readonly agents: AgentsLayer
  data: LayerData = { host: null, net: null }
  private T: any
  private scene: any
  private common: any
  private opts: LayerOptions
  private geos: any[] = []
  private mats: any[] = []
  private world: any = null
  private slab: Slab | null = null
  private ns: NetScene | null = null
  private timers: ReturnType<typeof setInterval>[] = []
  private disposed = false
  private top: { value: number }
  private cpu = { value: 0 }
  private cpuTarget = 0
  private memU: { apps: { value: number }; cache: { value: number } }
  private memTarget = { apps: 0, cache: 0 }
  private px = { value: 400 }

  // parts
  private slabMesh: any
  private slabEdges: any
  private cores: any
  private coreAttr: any
  private coreN = -1
  private plates: any[] = []
  private valAttr: any
  private coreVal = new Float32Array(MAX_CORES)
  private coreTarget = new Float32Array(MAX_CORES)
  private dimms: any
  private dimmAttr: any
  private drums: { shell: any; fill: any; mat: any; fillH: number; fillTarget: number; r: number; h: number }[] = []
  /** The drums' sizes from the volumes' capacities (drumDims), and a key that changes when they do. */
  private dims: DrumDim[] | undefined
  private dimsKey = ''
  private ticks: any
  private tickAttr: any
  private bays: any
  private bayAttr: { pos: any; col: any }
  private upsShell: any
  private upsBar: any
  private upsMat: any
  private upsCharge = 0
  private upsMode: string | null = null
  private spark: any
  private arcs: any
  private arcAttr: Record<string, any> = {}
  private flow: any
  private flowAttr: Record<string, any> = {}
  private pathTex: any
  private trails: any
  private heads: any
  private trailAttr: { run: any; look: any }
  private ring: any
  private ringAttr: any
  private lanPads: any
  private lanAttr: any
  private mast: any
  private mastAttr: any
  private cloud: any

  // labels (HTML, desktop only)
  private labelBox: HTMLElement | null = null
  /** `nudge`: kept clear of the other nudged labels on screen (the drums', UPS and RAID), moved up if they would
   *  overlap; w, h = its measured size (-1 = measure again), sx, sy, op2 = this frame's place and opacity. */
  private labels: { div: HTMLElement; x: number; y: number; z: number; group: 'host' | 'net'; on: boolean; op: number; nudge: boolean; w: number; h: number; sx: number; sy: number; op2: number }[] = []
  private v: any

  constructor(T: any, scene: any, common: any, root: HTMLElement, opts: LayerOptions) {
    this.T = T
    this.scene = scene
    this.common = common
    this.opts = opts
    this.v = new T.Vector3()
    this.top = { value: -0.005 }
    this.memU = { apps: { value: 0 }, cache: { value: 0 } }
    this.host = new T.Group()
    this.net = new T.Group()
    scene.add(this.host, this.net)
    const g = <X>(x: X) => (this.geos.push(x), x)
    const m = <X>(x: X) => (this.mats.push(x), x)
    const fogU = { uCam: common.uCam, uFog: common.uFog, uFogRange: common.uFogRange }
    const additive = { transparent: true, blending: T.AdditiveBlending, depthWrite: false }
    const add = (grp: any, o: any) => ((o.frustumCulled = false), grp.add(o), o)

    // ------------------------------------------------ host
    const box = g(new T.BoxGeometry(1, 1, 1))
    this.slabMesh = add(this.host, new T.Mesh(box, m(new T.ShaderMaterial({
      vertexShader: SLAB_VS,
      fragmentShader: SLAB_FS,
      uniforms: {
        ...fogU,
        uTime: common.uTime,
        uCpu: this.cpu,
        uTop: this.top,
        uRipple: opts.ripple ?? { value: new T.Vector3(0, 0, -1) },
        uSelCol: common.uSelCol ?? { value: new T.Vector3(0.3, 0.72, 1) },
      },
    }))))
    this.slabEdges = add(this.host, new T.LineSegments(g(new T.EdgesGeometry(box)), m(new T.LineBasicMaterial({ color: 0x2a9fb8, transparent: true, opacity: 0.8 }))))

    // CPU: a package plate per chip (dark, with a silver lid edge) and the core tiles on top, instanced.
    const upBox = g(new T.BoxGeometry(1, 1, 1).translate(0, 0.5, 0))
    const plateMat = m(new T.MeshBasicMaterial({ color: 0x101c26 }))
    const plateEdge = g(new T.EdgesGeometry(upBox))
    const lidMat = m(new T.LineBasicMaterial({ color: 0xc8dcea, transparent: true, opacity: 0.85 }))
    for (let k = 0; k < CPU_SOCKETS; k++) {
      const p = add(this.host, new T.Mesh(upBox, plateMat))
      p.add(new T.LineSegments(plateEdge, lidMat))
      p.visible = false
      this.plates.push(p)
    }
    const coreGeo = g(new T.InstancedBufferGeometry().copy(upBox))
    this.coreAttr = new T.InstancedBufferAttribute(new Float32Array(MAX_CORES * 2), 2)
    this.valAttr = new T.InstancedBufferAttribute(this.coreVal, 1)
    coreGeo.setAttribute('aCore', this.coreAttr)
    coreGeo.setAttribute('aVal', this.valAttr)
    coreGeo.instanceCount = 0
    this.cores = add(this.host, new T.Mesh(coreGeo, m(new T.ShaderMaterial({ vertexShader: CORE_VS, fragmentShader: TINT_FS, uniforms: { ...fogU, uTop: this.top } }))))

    const dimmGeo = g(new T.InstancedBufferGeometry().copy(upBox))
    this.dimmAttr = new T.InstancedBufferAttribute(new Float32Array(2 * DIMM_SLOTS_PER_BANK * 3), 3)
    dimmGeo.setAttribute('aSlot', this.dimmAttr)
    dimmGeo.instanceCount = 0
    this.dimms = add(this.host, new T.Mesh(dimmGeo, m(new T.ShaderMaterial({
      vertexShader: DIMM_VS,
      fragmentShader: DIMM_FS,
      uniforms: { ...fogU, uTop: this.top, uTime: common.uTime, uApps: this.memU.apps, uCache: this.memU.cache },
    }))))

    // Unit drums (radius 1, height 1) shared by all three, scaled to each volume's size in layoutHost.
    const shellGeo = g(new T.CylinderGeometry(1, 1, 1, 40, 1, true).translate(0, 0.5, 0))
    const solid = new T.CylinderGeometry(1, 1, 1, 40, 1).translate(0, 0.5, 0)
    const capGeo = g(new T.EdgesGeometry(solid, 40))
    solid.dispose()
    const fillGeo = g(new T.CylinderGeometry(0.84, 0.84, 1, 40, 1).translate(0, 0.5, 0))
    const shellMat = m(new T.MeshBasicMaterial({ color: 0x0b3a46, ...additive, side: T.DoubleSide, opacity: 0.5 }))
    const capMat = m(new T.LineBasicMaterial({ color: 0x2aa9c4, transparent: true, opacity: 0.6 }))
    for (let i = 0; i < 3; i++) {
      const mat = m(new T.MeshBasicMaterial({ color: 0x2db3db }))
      const fill = add(this.host, new T.Mesh(fillGeo, mat))
      const shell = add(this.host, new T.Mesh(shellGeo, shellMat))
      shell.add(new T.LineSegments(capGeo, capMat))
      fill.scale.y = 0.001
      this.drums.push({ shell, fill, mat, fillH: 0, fillTarget: 0, r: DRUM_R, h: DRUM_H })
    }
    const tickGeo = g(new T.BufferGeometry())
    const nT = 3 * 2 * TICKS_PER
    const tp = new Float32Array(nT * 3)
    const tk = new Float32Array(nT * 3)
    for (let i = 0; i < nT; i++) {
      tk[i * 3] = ((i * 0.6180339) % 1) + 0.001
      tk[i * 3 + 1] = Math.floor(i / TICKS_PER) % 2
    }
    tickGeo.setAttribute('position', new T.BufferAttribute(tp, 3))
    this.tickAttr = new T.BufferAttribute(tk, 3)
    tickGeo.setAttribute('aTick', this.tickAttr)
    this.ticks = add(this.host, new T.Points(tickGeo, m(new T.ShaderMaterial({ vertexShader: TICK_VS, fragmentShader: DOT_FS, uniforms: { ...fogU, uTime: common.uTime, uPx: this.px }, ...additive }))))

    const bayGeo = g(new T.InstancedBufferGeometry().copy(box))
    this.bayAttr = {
      pos: new T.InstancedBufferAttribute(new Float32Array(MAX_BAYS * 3), 3),
      col: new T.InstancedBufferAttribute(new Float32Array(MAX_BAYS * 3), 3),
    }
    bayGeo.setAttribute('aPos', this.bayAttr.pos)
    bayGeo.setAttribute('aCol', this.bayAttr.col)
    bayGeo.instanceCount = 0
    this.bays = add(this.host, new T.Mesh(bayGeo, m(new T.ShaderMaterial({ vertexShader: BAY_VS, fragmentShader: TINT_FS, uniforms: fogU }))))

    this.upsShell = add(this.host, new T.Mesh(box, m(new T.MeshBasicMaterial({ color: 0x0c1a20 }))))
    this.upsShell.add(new T.LineSegments(this.slabEdges.geometry, m(new T.LineBasicMaterial({ color: 0x2aa9c4, transparent: true, opacity: 0.6 }))))
    this.upsMat = m(new T.MeshBasicMaterial({ color: 0x3ad07a }))
    this.upsBar = add(this.host, new T.Mesh(upBox, this.upsMat))
    this.spark = add(this.host, new T.Mesh(g(new T.OctahedronGeometry(0.45)), m(new T.MeshBasicMaterial({ color: 0xff3b2e, ...additive }))))
    this.spark.visible = false

    // ------------------------------------------------ network
    const nV = MAX_ARCS * ARC_SEG * 2
    const arcGeo = g(new T.BufferGeometry())
    for (const [k, n] of [['position', 3], ['aS', 1], ['aCol', 3], ['aA', 1], ['aDash', 1]] as const) {
      this.arcAttr[k] = new T.BufferAttribute(new Float32Array(nV * n), n)
      arcGeo.setAttribute(k, this.arcAttr[k])
    }
    arcGeo.setDrawRange(0, 0)
    this.arcs = add(this.net, new T.LineSegments(arcGeo, m(new T.ShaderMaterial({ vertexShader: LINE_VS, fragmentShader: LINE_FS, uniforms: fogU, ...additive }))))

    const cap = opts.lite ? PARTICLE_CAP_LITE : PARTICLE_CAP
    const flowGeo = g(new T.BufferGeometry())
    for (const [k, n] of [['position', 3], ['aP1', 3], ['aP2', 3], ['aCol', 3], ['aRun', 3]] as const) {
      this.flowAttr[k] = new T.BufferAttribute(new Float32Array(cap * n), n)
      flowGeo.setAttribute(k, this.flowAttr[k])
    }
    flowGeo.setDrawRange(0, 0)
    this.flow = add(this.net, new T.Points(flowGeo, m(new T.ShaderMaterial({ vertexShader: FLOW_VS, fragmentShader: FLOW_FS, uniforms: { ...fogU, uTime: common.uTime, uPx: this.px }, ...additive }))))

    // Streets: the path texture, one ribbon instance per trail and a bright dot at each head (same instances).
    {
      this.pathTex = new T.DataTexture(new Float32Array(PATH_POINTS * MAX_ARCS * 4), PATH_POINTS, MAX_ARCS, T.RGBAFormat, T.FloatType)
      this.pathTex.magFilter = this.pathTex.minFilter = T.NearestFilter
      this.pathTex.needsUpdate = true
      const seg = opts.lite ? TRAIL_SEG_LITE : TRAIL_SEG
      const ribbon = g(new T.InstancedBufferGeometry())
      const sv = new Float32Array((seg + 1) * 2 * 2)
      const idx: number[] = []
      for (let j = 0; j <= seg; j++) {
        sv.set([j / seg, -1, j / seg, 1], j * 4)
        if (j < seg) idx.push(2 * j, 2 * j + 1, 2 * j + 2, 2 * j + 1, 2 * j + 3, 2 * j + 2)
      }
      // three.js wants a position attribute to size the draw; aSeg does the work.
      ribbon.setAttribute('position', new T.BufferAttribute(new Float32Array((seg + 1) * 2 * 3), 3))
      ribbon.setAttribute('aSeg', new T.BufferAttribute(sv, 2))
      ribbon.setIndex(idx)
      this.trailAttr = {
        run: new T.InstancedBufferAttribute(new Float32Array(cap * 4), 4),
        look: new T.InstancedBufferAttribute(new Float32Array(cap * 4), 4),
      }
      ribbon.setAttribute('aRun', this.trailAttr.run)
      ribbon.setAttribute('aLook', this.trailAttr.look)
      ribbon.instanceCount = 0
      const tu = { ...fogU, uTime: common.uTime, uPx: this.px, uPaths: { value: this.pathTex } }
      this.trails = add(this.net, new T.Mesh(ribbon, m(new T.ShaderMaterial({ vertexShader: TRAIL_VS, fragmentShader: TRAIL_FS, uniforms: tu, side: T.DoubleSide, ...additive }))))
      const head = g(new T.InstancedBufferGeometry())
      head.setAttribute('position', new T.BufferAttribute(new Float32Array(3), 3))
      head.setAttribute('aSeg', new T.BufferAttribute(new Float32Array(2), 2))
      head.setAttribute('aRun', this.trailAttr.run)
      head.setAttribute('aLook', this.trailAttr.look)
      head.instanceCount = 0
      this.heads = add(this.net, new T.Points(head, m(new T.ShaderMaterial({ vertexShader: TRAIL_VS, fragmentShader: DOT_FS, uniforms: tu, defines: { HEAD: '' }, ...additive }))))
    }

    const ringGeo = g(new T.BufferGeometry())
    this.ringAttr = new T.BufferAttribute(new Float32Array(8 * 3), 3)
    ringGeo.setAttribute('position', this.ringAttr)
    this.ring = add(this.net, new T.LineSegments(ringGeo, m(new T.LineBasicMaterial({ color: 0x5a4fb0, transparent: true, opacity: 0.55 }))))
    const padBase = g(new T.CircleGeometry(0.75, 6, Math.PI / 2).rotateX(-Math.PI / 2))
    const padGeo = g(new T.InstancedBufferGeometry().copy(padBase))
    this.lanAttr = new T.InstancedBufferAttribute(new Float32Array(MAX_LAN * 2), 2)
    padGeo.setAttribute('aPos', this.lanAttr)
    padGeo.instanceCount = 0
    this.lanPads = add(this.net, new T.Mesh(padGeo, m(new T.ShaderMaterial({ vertexShader: PAD_VS, fragmentShader: TINT_FS, uniforms: { ...fogU, uY: { value: -SLAB_T + 0.03 } }, ...additive }))))
    const mastGeo = g(new T.BufferGeometry())
    this.mastAttr = new T.BufferAttribute(new Float32Array(6), 3)
    mastGeo.setAttribute('position', this.mastAttr)
    this.mast = add(this.net, new T.LineSegments(mastGeo, m(new T.LineBasicMaterial({ color: 0x3fb6d8, transparent: true, opacity: 0.35 }))))
    // The uplink's cloud: a few low-poly puffs sharing one geometry, a faint glow inside a wire shell.
    this.cloud = new T.Group()
    const puff = g(new T.IcosahedronGeometry(1, 1))
    const wire = m(new T.MeshBasicMaterial({ color: 0x6fe7ff, wireframe: true, transparent: true, opacity: 0.55 }))
    const glow = m(new T.MeshBasicMaterial({ color: 0x0f3b4c, ...additive, opacity: 0.9 }))
    for (const [x, y, z, r] of CLOUD_PUFFS) {
      for (const [mat, k] of [[glow, 0.94], [wire, 1]] as const) {
        const o = new T.Mesh(puff, mat)
        const q = r * k * CLOUD_SCALE
        o.position.set(x * CLOUD_SCALE, y * CLOUD_SCALE, z * CLOUD_SCALE)
        o.scale.set(q, q * 0.72, q)
        o.frustumCulled = false
        this.cloud.add(o)
      }
    }
    this.net.add(this.cloud)
    this.mast.visible = this.cloud.visible = false

    this.agents = new AgentsLayer(T, scene, common, root, {
      lite: opts.lite,
      calm: !!opts.calm,
      active: opts.active,
      privacy: opts.privacy ?? (() => false),
      selected: opts.selectedAgent ?? (() => null),
      hovered: opts.hoveredAgent,
      onData: opts.onAgents,
      px: this.px,
    })

    if (!opts.lite) {
      this.labelBox = document.createElement('div')
      this.labelBox.className = 'm3-host-labels'
      this.labelBox.style.cssText = 'position:absolute;inset:0;pointer-events:none;overflow:hidden'
      root.appendChild(this.labelBox)
    }
    this.load()
    this.timers.push(setInterval(() => this.load('host'), 10_000), setInterval(() => this.load('net'), 60_000))
  }

  // ------------------------------------------------------------------ data
  private async load(which: 'host' | 'net' | 'both' = 'both') {
    if (this.disposed || (which !== 'both' && !this.opts.active())) return
    const get = async (url: string) => {
      try {
        const r = await fetch(url, { cache: 'no-store' })
        return r.ok ? await r.json() : null
      } catch {
        return null
      }
    }
    const [h, n] = await Promise.all([which === 'net' ? null : get('/api/host3d'), which === 'host' ? null : get('/api/net3d')])
    if (this.disposed) return
    if (h) this.data = { ...this.data, host: h }
    if (n) this.data = { ...this.data, net: n }
    if (h) this.applyHost()
    if (n || (h && this.data.net)) this.applyNet()
    if (h || n) this.opts.onData?.(this.data)
  }

  /** The honeycomb was laid out again (ClusterMap3D's build()): move the slab and the links with it. */
  setWorld(world: any) {
    if (world === this.world) return
    this.world = world
    this.setVisible(this.show.host, this.show.net, this.show.agents)
    if (!world) return this.agents.setWorld(null, { x: 0, z: 0 })
    this.slab = slabLayout(world.width, world.height, this.dims)
    // Drones with no app of their own circle over the slab's centre; finished ones land on a pad by its front
    // right corner.
    this.agents.setWorld(world, { x: 0, z: this.slab.zMid }, this.slab)
    this.layoutHost()
    this.applyHost()
    this.applyNet()
  }

  /**
   * The tour's host stop: the middle of the slab's back edge seen from behind, so the drums, the bay lights and the UPS
   * stand in front of the honeycomb. `az` is the camera's current turn (the nearest equivalent angle is used, so
   * the camera doesn't spin round); with the info panel the camera sits a little further out.
   */
  hostView(az: number, panel: boolean): { x: number; z: number; dist: number; el: number; az: number } | null {
    const s = this.slab
    if (!s) return null
    const base = Math.PI + 0.35
    const turn = base + 2 * Math.PI * Math.round((az - base) / (2 * Math.PI))
    return { x: s.drumMid[0] + 2, z: s.drumMid[1] + 1.5, dist: panel ? 30 : 34, el: 0.36, az: turn }
  }

  /** What the overview stop frames: the slab, the drums and the drones' landing pad (width, depth), or null before
   *  the first layout. */
  extent(): { w: number; d: number } | null {
    if (!this.slab) return null
    const pad = this.agents.padRight()
    return { w: Math.max(this.slab.extentW, pad == null ? 0 : 2 * pad + 0.5), d: this.slab.extentD }
  }

  private layoutHost() {
    const s = this.slab!
    this.slabMesh.scale.set(s.w, SLAB_T, s.d)
    this.slabMesh.position.set(0, -SLAB_T / 2 + this.top.value, s.zMid)
    this.coreN = -1
    this.slabEdges.scale.copy(this.slabMesh.scale)
    this.slabEdges.position.copy(this.slabMesh.position)
    const da = this.dimmAttr.array as Float32Array
    s.dimms.forEach((d, i) => da.set([d.x, d.z, d.stick], i * 3))
    this.dimmAttr.needsUpdate = true
    this.dimms.geometry.instanceCount = s.dimms.length
    s.drums.forEach(([x, z], i) => {
      const d = this.drums[i]
      d.r = s.drumDims[i].r
      d.h = s.drumDims[i].h
      d.shell.position.set(x, -SLAB_T, z)
      d.shell.scale.set(d.r, d.h, d.r)
      d.fill.position.set(x, -SLAB_T + 0.02, z)
      d.fill.scale.set(d.r, Math.max(0.001, d.fillH * (d.h - 0.04)), d.r)
    })
    // Ticks start on their drum's top, scattered over 70 % of its radius (each by its seed).
    const tp = this.ticks.geometry.attributes.position.array as Float32Array
    const tk = this.tickAttr.array as Float32Array
    for (let i = 0; i < tp.length / 3; i++) {
      const k = Math.floor(i / (2 * TICKS_PER))
      const [x, z] = s.drums[k]
      const seed = tk[i * 3]
      const ang = seed * 41
      const r = s.drumDims[k].r * 0.7 * ((seed * 7.1) % 1)
      tp.set([x + Math.cos(ang) * r, -SLAB_T + s.drumDims[k].h, z + Math.sin(ang) * r], i * 3)
    }
    this.ticks.geometry.attributes.position.needsUpdate = true
    const [ux, uz] = s.ups
    this.upsShell.scale.set(1.1, 1.9, 1.4)
    this.upsShell.position.set(ux, -SLAB_T + 0.95, uz)
    this.spark.position.set(s.x1 - 1.2, 0.6, s.z1 - 1.2)
    // The home network's rail: along the slab's left side, where the LAN devices stand (utils/map3dNetwork.ts
    // lanSide), bracketed back to the slab at both ends of their span. Four segments in the fixed buffer.
    const o = RING_OFF
    const y = -SLAB_T + 0.04
    const [za, zb] = lanSpan(s)
    const xr = s.x0 - o
    const r = this.ringAttr.array as Float32Array
    r.set([xr, y, za - 1, xr, y, zb + 1], 0)
    r.set([xr, y, za - 1, s.x0, y, za - 1], 6)
    r.set([xr, y, zb + 1, s.x0, y, zb + 1], 12)
    r.set([xr, y, za - 1, xr, y, za - 1], 18)
    this.ringAttr.needsUpdate = true
    this.ring.geometry.computeBoundingSphere()
  }

  private applyHost() {
    const s = this.slab
    const h = this.data.host
    if (!s) return
    const cores: number[] = h?.cpu?.cores ?? []
    const n = Math.min(MAX_CORES, cores.length)
    // The chips and their tiles move only when the layout or the core count changes.
    if (n !== this.coreN) {
      this.coreN = n
      const cpu = cpuLayout(s, n)
      const a = this.coreAttr.array as Float32Array
      cpu.tiles.forEach((p, i) => a.set([p.x, p.z], i * 2))
      this.coreAttr.needsUpdate = true
      this.cores.geometry.instanceCount = n
      this.plates.forEach((p, k) => {
        const pl = cpu.plates[k]
        p.visible = !!pl
        if (!pl) return
        p.scale.set(pl.w, CPU_PLATE_H, pl.d)
        p.position.set(pl.x, this.top.value, pl.z)
      })
    }
    for (let i = 0; i < n; i++) this.coreTarget[i] = cores[i]
    this.cpuTarget = h?.cpu?.busy ?? 0
    const mem = memorySplit(h?.memory)
    this.memTarget = mem ? { apps: mem.apps, cache: mem.cache } : { apps: 0, cache: 0 }
    const disks: any[] = h?.disks ?? []
    // Each drum sized by its volume's capacity; the drums move (and the slab's extent with them) only when that changes.
    const dims = drumDims(this.drums.map((_, i) => disks[i]?.size_bytes))
    const key = dims.map((d) => d.r.toFixed(3)).join()
    if (key !== this.dimsKey && this.world) {
      this.dims = dims
      this.dimsKey = key
      this.slab = slabLayout(this.world.width, this.world.height, dims)
      this.layoutHost()
      this.applyHost()
      return
    }
    this.drums.forEach((d, i) => {
      const disk = disks[i]
      d.fillTarget = Math.max(0.02, Math.min(1, (disk?.used_percent ?? 0) / 100))
      d.mat.color.setRGB(...DISK_COL[diskTone(disk?.used_percent)])
    })
    // Ticks: read (cyan) and write (lavender) per drum, density by rate (1 KB/s .. 200 MB/s, log).
    const tk = this.tickAttr.array as Float32Array
    for (let i = 0; i < tk.length / 3; i++) {
      const disk = disks[Math.floor(i / (2 * TICKS_PER))]
      const write = tk[i * 3 + 1] > 0.5
      tk[i * 3 + 2] = logLevel(write ? disk?.write_bytes_per_s : disk?.read_bytes_per_s, 1024, 2e8)
    }
    this.tickAttr.needsUpdate = true
    // RAID bay lights along the back face, ending just left of the drums.
    const lights = bayLights(h?.raid).slice(0, MAX_BAYS)
    const pos = this.bayAttr.pos.array as Float32Array
    const col = this.bayAttr.col.array as Float32Array
    lights.forEach((l, i) => {
      pos.set([s.bays[0] - (lights.length - 1 - i) * 0.62, -SLAB_T * 0.5, s.bays[1] - 0.05], i * 3)
      col.set(l === 'ok' ? [0.25, 0.95, 0.55] : l === 'bad' ? [1, 0.25, 0.2] : [0.08, 0.1, 0.12], i * 3)
    })
    this.bayAttr.pos.needsUpdate = this.bayAttr.col.needsUpdate = true
    this.bays.geometry.instanceCount = lights.length
    this.upsMode = upsState(h?.ups)
    this.upsCharge = Math.max(0.03, Math.min(1, (h?.ups?.charge_percent ?? 0) / 100))
    this.upsShell.visible = this.upsBar.visible = !!this.upsMode
    this.spark.visible = edacErrors(h?.edac) > 0
    this.updateLabels()
  }

  private applyNet() {
    const s = this.slab
    const w = this.world
    if (!s || !w || !this.data.net) return
    const heights = new Map<string, number>(w.cells.map((c: any, i: number) => [c.pod.uid, w.hTarget[i]]))
    this.ns = netScene(this.data.net, this.data.host, w.clusters, s, (uid) => heights.get(uid) ?? 0.5)
    const arcs = this.ns.arcs.slice(0, MAX_ARCS)
    const A = this.arcAttr
    const P = A.position.array as Float32Array
    let v = 0
    const bez = (a: Arc, k: number, out: number[]) => {
      const u = 1 - k
      for (let j = 0; j < 3; j++) out[j] = u * u * a.p0[j] + 2 * u * k * a.p1[j] + k * k * a.p2[j]
    }
    const p = [0, 0, 0]
    const q = [0, 0, 0]
    const measured = this.data.net.routes_measured !== false
    // Links between namespaces (they have a `from`) follow their street path (its row in the path texture), or are
    // left out when no street reaches them; the uplink's streams and the links inside a namespace are arcs.
    const paths = this.streetPaths(arcs, w.clusters, s)
    arcs.forEach((a, ai) => {
      const col = COL[a.kind]
      const alpha = a.kind === 'allowed' ? 0.16 + 0.12 * a.level : a.kind === 'route' ? (measured ? 0.1 + 0.4 * a.level : 0.22) : 0.3
      const path = paths[ai]?.pts
      if (a.from && !path) return
      if (path) {
        const at = pathLengths(path)
        for (let i = 1; i < path.length; i++) {
          for (const k of [i - 1, i]) {
            P.set(path[k], v * 3)
            A.aS.array[v] = at[k]
            ;(A.aCol.array as Float32Array).set(col, v * 3)
            A.aA.array[v] = alpha * 0.8
            A.aDash.array[v] = a.dashed ? 1 : 0
            v++
          }
        }
        return
      }
      let sLen = 0
      bez(a, 0, p)
      for (let i = 0; i < ARC_SEG; i++) {
        bez(a, (i + 1) / ARC_SEG, q)
        const len = Math.hypot(q[0] - p[0], q[1] - p[1], q[2] - p[2])
        for (const [pt, sv] of [[p, sLen], [q, sLen + len]] as const) {
          P.set(pt, v * 3)
          A.aS.array[v] = sv
          ;(A.aCol.array as Float32Array).set(col, v * 3)
          A.aA.array[v] = alpha
          A.aDash.array[v] = a.dashed ? 1 : 0
          v++
        }
        sLen += len
        p[0] = q[0]
        p[1] = q[1]
        p[2] = q[2]
      }
    })
    for (const k in A) A[k].needsUpdate = true
    this.arcs.geometry.setDrawRange(0, v)
    // Particles: each arc's share of the budget, spread evenly along it; speed in world units per second.
    const counts = particleCounts(arcs, this.opts.lite)
    const F = this.flowAttr
    const cap = (F.position.array as Float32Array).length / 3
    let n = 0
    let nt = 0
    arcs.forEach((a, i) => {
      if (a.from && !paths[i]) return
      if (paths[i]) {
        // A light-cycle trail per packet: routes faster and wider than allowed links, phases spread evenly.
        const T = this.trailAttr
        const row = paths[i]!.row
        const speed = a.kind === 'allowed' ? 1.8 : 3 + 6 * a.level
        const tail = a.kind === 'allowed' ? 1.6 : 2.6
        const half = a.kind === 'allowed' ? 0.045 : 0.07
        const c = COL[a.kind]
        for (let j = 0; j < counts[i] && nt < cap; j++, nt++) {
          T.run.array.set([row, (j / counts[i] + i * 0.137) % 1, speed, tail], nt * 4)
          T.look.array.set([c[0], c[1], c[2], half], nt * 4)
        }
        return
      }
      const len = Math.hypot(a.p2[0] - a.p0[0], a.p2[2] - a.p0[2]) + Math.abs(a.p1[1] - a.p0[1]) * 1.5 + 1
      const speed = (a.kind === 'allowed' ? 2.2 : 4 + 8 * a.level) / len
      // The uplink's in/out streams are bits (negative size: FLOW_VS draws them as bars).
      const size = a.kind === 'allowed' ? 0.28 : a.kind === 'route' ? 0.36 : -0.5
      for (let j = 0; j < counts[i] && n < cap; j++, n++) {
        F.position.array.set(a.p0, n * 3)
        F.aP1.array.set(a.p1, n * 3)
        F.aP2.array.set(a.p2, n * 3)
        F.aCol.array.set(COL[a.kind], n * 3)
        F.aRun.array.set([(j / counts[i] + i * 0.137) % 1, speed, size], n * 3)
      }
    })
    for (const k in F) F[k].needsUpdate = true
    this.flow.geometry.setDrawRange(0, n)
    this.trailAttr.run.needsUpdate = this.trailAttr.look.needsUpdate = true
    this.trails.geometry.instanceCount = this.heads.geometry.instanceCount = nt
    // LAN devices, and the uplink: a faint guide line from the edge namespace up to its cloud.
    const lan = this.ns.lan.slice(0, MAX_LAN)
    const la = this.lanAttr.array as Float32Array
    lan.forEach((l, i) => la.set([l.x, l.z], i * 2))
    this.lanAttr.needsUpdate = true
    this.lanPads.geometry.instanceCount = lan.length
    const up = this.ns.uplink
    this.mast.visible = this.cloud.visible = !!up
    if (up) {
      const ma = this.mastAttr.array as Float32Array
      ma.set(up.base, 0)
      ma.set(up.cloud, 3)
      ma[4] -= CLOUD_UNDER
      this.mastAttr.needsUpdate = true
      this.mast.geometry.computeBoundingSphere()
      this.cloud.position.set(up.cloud[0], up.cloud[1], up.cloud[2])
    }
    this.updateLabels()
  }

  /** Each link's street path (null: no street, or not a link between namespaces), one path texture row per path. */
  private streetPaths(arcs: Arc[], clusters: any[], s: Slab): ({ pts: Vec3[]; row: number } | null)[] {
    const grid = streetGrid(clusters, s)
    const tex = this.pathTex.image.data as Float32Array
    const lanes = { route: 0, allowed: 0 }
    let row = 0
    const out = arcs.map((a) => {
      if (!a.from || !a.to || (a.kind !== 'route' && a.kind !== 'allowed')) return null
      const pts = streetPath(grid, a.from, a.to, laneOf(a.kind, lanes[a.kind]++))
      if (!pts || pts.length < 2 || pts.length > PATH_POINTS) return null
      const at = pathLengths(pts)
      for (let k = 0; k < PATH_POINTS; k++) {
        const i = Math.min(k, pts.length - 1)
        tex.set([pts[i][0], pts[i][1], pts[i][2], at[i]], (row * PATH_POINTS + k) * 4)
      }
      return { pts, row: row++ }
    })
    this.pathTex.needsUpdate = true
    return out
  }

  // ------------------------------------------------------------------ labels
  private label(i: number, group: 'host' | 'net', html: string, x: number, y: number, z: number, tone = '', nudge = false) {
    if (!this.labelBox) return
    let l = this.labels[i]
    if (!l) {
      const div = document.createElement('div')
      div.style.cssText =
        "position:absolute;left:0;top:0;white-space:nowrap;text-align:center;font:600 11px/1.25 'JetBrains Mono Variable','SF Mono',Menlo,monospace;letter-spacing:.06em;color:#8fe3f5;text-shadow:0 0 3px #000,0 0 8px rgb(0 0 0 / 80%);opacity:0;transition:opacity .5s;will-change:transform,opacity"
      this.labelBox.appendChild(div)
      l = this.labels[i] = { div, x, y, z, group, on: true, op: 0, nudge, w: -1, h: -1, sx: 0, sy: 0, op2: 0 }
    }
    if (l.div.innerHTML !== html) {
      l.div.innerHTML = html
      l.w = -1
    }
    l.div.style.color = LABEL_TONE[tone] ?? LABEL_TONE['']
    Object.assign(l, { x, y, z, group, on: true, nudge })
  }

  private updateLabels() {
    if (!this.labelBox || !this.slab) return
    const s = this.slab
    const h = this.data.host
    for (const l of this.labels) l.on = false
    let i = 0
    if (h) {
      // CPU and memory: a two-line label centred over the middle of each, in that element's own colour.
      const sub = (t: string) => `<br><span style="font-size:10px;font-weight:500;opacity:.78">${t}</span>`
      const cores = h.cpu?.cores?.length ?? 0
      if (cores) {
        const temp = h.cpu.temp_c != null ? ` · ${Math.round(h.cpu.temp_c)} °C` : ''
        this.label(i++, 'host', `<b style="font-size:13px">CPU</b> · ${cores} CORES · ${Math.round((h.cpu.busy ?? 0) * 100)} %${sub(`${CPU_SOCKETS} chips · a tile per core${temp}`)}`, s.cpu[0], CPU_PLATE_H + 1.1, s.cpu[1], 'cpu')
      }
      const mem = memorySplit(h.memory)
      if (mem)
        this.label(
          i++,
          'host',
          `<b style="font-size:13px">MEMORY</b> · ${DIMM_POPULATED.length * DIMM_GIB} GiB · ${Math.round(mem.apps * 100)} % USED${sub(`${bytes(h.memory.apps_bytes)} apps · ${bytes(h.memory.cache_bytes)} cache · ${bytes(h.memory.free_bytes)} free`)}`,
          s.mem[0],
          DIMM_H + 0.45,
          s.mem[1],
          'mem',
        )
      // Each drum: its mount and size, then used · free · used % (decimal units, like df -H). A faint dark backing
      // keeps the numbers readable where the label crosses the lit pods behind the drums.
      ;(h.disks ?? []).slice(0, 3).forEach((d: any, k: number) => {
        const [x, z] = s.drums[k]
        const t = drumLabel(d)
        const html = `<div style="background:rgb(2 12 18 / 62%);padding:2px 6px;border-radius:3px"><b style="font-size:13px">${t.head}</b>${sub(t.sub)}</div>`
        this.label(i++, 'host', html, x, -SLAB_T + s.drumDims[k].h + 0.5, z,t.tone === 'ok' ? '' : t.tone, true)
      })
      const lights = bayLights(h.raid)
      if (lights.length)
        // Over the middle of the lights (they run left from bays[0], 0.62 apart), clear of the smaller drums.
        this.label(i++, 'host', `RAID ${lights.filter((x) => x === 'ok').length}/${lights.length}`, s.bays[0] - ((Math.min(lights.length, MAX_BAYS) - 1) * 0.62) / 2, -SLAB_T * 0.15, s.z0, lights.includes('bad') ? 'bad' : '', true)
      if (this.upsMode)
        this.label(i++, 'host', `UPS ${Math.round(h.ups.charge_percent ?? 0)} %${this.upsMode === 'mains' ? '' : ' · ON BATTERY'}`, s.ups[0], -SLAB_T + 2.4, s.ups[1], this.upsMode === 'mains' ? '' : this.upsMode === 'low' ? 'bad' : 'warn', true)
      if (edacErrors(h.edac)) this.label(i++, 'host', `ECC ERRORS ${edacErrors(h.edac)}`, s.x1 - 1.2, 1.4, s.z1 - 1.2, 'bad')
    }
    const ns = this.ns
    if (ns?.uplink && h?.nic) this.label(i++, 'net', `LAN PORT ↓ ${rate(h.nic.rx_bytes_per_s)} ↑ ${rate(h.nic.tx_bytes_per_s)}`, ns.uplink.cloud[0], ns.uplink.cloud[1] + 1.3, ns.uplink.cloud[2])
    for (const l of ns?.lan ?? []) this.label(i++, 'net', l.name.toUpperCase(), l.x, -SLAB_T + 0.6, l.z, 'net')
    for (const l of this.labels) if (!l.on) l.div.style.opacity = '0'
  }

  // ------------------------------------------------------------------ per frame
  private show = { host: true, net: true, agents: true }
  setVisible(host: boolean, net: boolean, agents = this.show.agents) {
    this.show = { host, net, agents }
    this.host.visible = host && !!this.world
    this.net.visible = net && !!this.world
    this.agents.setVisible(agents && !!this.world)
  }

  /** Ease the values towards the data and place the labels. No allocations. */
  update(dt: number, camera: any, w: number, h: number, labelFar: number) {
    this.px.value = h / (2 * Math.tan((camera.fov * Math.PI) / 360))
    this.cpu.value = ease(this.cpu.value, this.cpuTarget, 1.5, dt)
    this.memU.apps.value = ease(this.memU.apps.value, this.memTarget.apps, 1.5, dt)
    this.memU.cache.value = ease(this.memU.cache.value, this.memTarget.cache, 1.5, dt)
    const n = this.cores.geometry.instanceCount
    let moved = false
    for (let i = 0; i < n; i++) {
      const next = ease(this.coreVal[i], this.coreTarget[i], 2, dt)
      if (Math.abs(next - this.coreVal[i]) > 1e-4) moved = true
      this.coreVal[i] = next
    }
    if (moved) this.valAttr.needsUpdate = true
    for (const d of this.drums) {
      d.fillH = ease(d.fillH, d.fillTarget, 1.2, dt)
      d.fill.scale.set(d.r, Math.max(0.001, d.fillH * (d.h - 0.04)), d.r)
    }
    const t = this.common.uTime.value
    if (this.upsBar.visible) {
      const [ux, uz] = this.slab!.ups
      this.upsBar.scale.set(0.32, 1.6 * this.upsCharge, 1.44)
      this.upsBar.position.set(ux + 0.2, -SLAB_T + 0.15, uz)
      const pulse = this.upsMode === 'mains' ? 1 : 0.55 + 0.45 * Math.sin(t * 4)
      if (this.upsMode === 'mains') this.upsMat.color.setRGB(0.2, 0.75, 0.45)
      else if (this.upsMode === 'low') this.upsMat.color.setRGB(pulse, 0.2 * pulse, 0.15 * pulse)
      else this.upsMat.color.setRGB(pulse, 0.65 * pulse, 0.15 * pulse)
    }
    if (this.spark.visible) {
      const k = 0.8 + 0.4 * Math.abs(Math.sin(t * 5))
      this.spark.scale.set(k, k, k)
      this.spark.rotation.y = t * 2
    }
    if (this.cloud.visible) {
      this.cloud.rotation.y = t * 0.12
      this.cloud.position.y = CLOUD_Y + 0.25 * Math.sin(t * 0.6)
    }
    this.placeLabels(camera, w, h, labelFar)
    this.agents.update(dt, camera, w, h)
  }

  private placeLabels(camera: any, w: number, h: number, labelFar: number) {
    const L = this.labels
    for (const l of L) {
      l.op2 = 0
      if (!l.on) continue
      const shown = l.group === 'host' ? this.host.visible : this.net.visible
      if (!shown) continue
      this.v.set(l.x, l.y, l.z).project(camera)
      if (this.v.z <= 1 && Math.abs(this.v.x) <= 1.1 && Math.abs(this.v.y) <= 1.1) {
        l.sx = (this.v.x * 0.5 + 0.5) * w
        l.sy = (-this.v.y * 0.5 + 0.5) * h
        this.v.set(l.x, l.y, l.z)
        l.op2 = Math.max(0, Math.min(0.9, 1.3 - camera.position.distanceTo(this.v) / labelFar))
      }
    }
    // The drum, UPS and RAID labels stand close together: each one that would overlap another label on screen (any
    // that is showing and stays put, or an earlier one of these) moves up until it is clear, so the drums' two-line
    // labels stack instead of covering each other or the LAN devices' names. Sizes are measured once per text.
    const GAP_X = 10
    const GAP_Y = 5
    for (let i = 0; i < L.length; i++) {
      const a = L[i]
      if (!a.nudge || a.op2 <= 0.05) continue
      for (let pass = 0; pass < 6; pass++) {
        let moved = false
        for (let j = 0; j < L.length; j++) {
          const b = L[j]
          if (j === i || b.op2 <= 0.05 || (b.nudge && j > i)) continue
          if (a.w <= 0) {
            a.w = a.div.offsetWidth
            a.h = a.div.offsetHeight
          }
          if (b.w <= 0) {
            b.w = b.div.offsetWidth
            b.h = b.div.offsetHeight
          }
          if (Math.abs(a.sx - b.sx) < (a.w + b.w) / 2 + GAP_X && a.sy > b.sy - b.h - GAP_Y && a.sy - a.h < b.sy + GAP_Y) {
            a.sy = b.sy - b.h - GAP_Y
            moved = true
          }
        }
        if (!moved) break
      }
    }
    for (const l of L) {
      if (l.op2 > 0) l.div.style.transform = `translate(${l.sx.toFixed(1)}px, ${l.sy.toFixed(1)}px) translate(-50%, -100%)`
      if (Math.abs(l.op2 - l.op) > 0.02) {
        l.op = l.op2
        l.div.style.opacity = l.op2.toFixed(2)
      }
    }
  }

  dispose() {
    this.disposed = true
    for (const t of this.timers) clearInterval(t)
    this.scene.remove(this.host, this.net)
    for (const g of this.geos) g.dispose()
    for (const m of this.mats) m.dispose()
    this.pathTex.dispose()
    this.agents.dispose()
    this.labelBox?.remove()
    this.labels = []
  }
}
