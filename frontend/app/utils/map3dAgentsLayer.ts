// Draws the 3D map's agents layer (utils/map3dAgents.ts says what each cue means): Claude Code sessions as small
// low-poly quadcopters over the apps they work on. Owned by SceneLayers (utils/map3dLayers.ts) like the host and
// network layers; data from /api/agents3d every 5 s, only while the view is drawing.
//
// Every drone is an instance of a few draws made once: the hull (body, canopy, four arms in an X, motor pods and
// the LED: a small dome on top of the canopy), the four rotor discs (translucent, spinning blades, a rim tinted by
// where it runs) and the LED's halo (a small point sprite over the dome, a few pixels at least so it reads from
// across the room). Then a fixed pool of tool-call beams (a camera-facing ribbon with a bright core and a soft glow,
// and a splash ring where it hits the column top) and the landing pad (a deck by the slab's front right corner, its
// spots drawn by one shader). Polls and frames only rewrite the contents of fixed-size buffers (instanceCount /
// draw range): nothing is allocated on the GPU after the view opens, and dispose() frees it all.
//
// Heights: the layer reads the map's own column arrays (aH, drawn now, and hTarget, the latest data) every frame,
// so a refresh that changes heights in place (ClusterMap3D's namespaces watch) moves the drones too.
import {
  AGENT_CAP,
  AGENT_CAP_LITE,
  AGENTS_POLL_MS,
  BEAM_LIFE,
  BEAM_MAX,
  BEAM_MAX_LITE,
  DRONE_BELOW,
  DRONE_SIZE,
  LED_LANDED,
  PAD_SCALE,
  activity,
  agentScale,
  assignSlots,
  beamEvery,
  beamFoot,
  busiestApp,
  clearY,
  droneReach,
  hash,
  hoverSpots,
  hoverY,
  isLanded,
  ledLevel,
  ledRgb,
  motion,
  orbitRate,
  padLayout,
  padOrder,
  raySphere,
  tintRgb,
  toolBursts,
  topWithin,
  PHASE_CSS,
  type Agent,
  type AppAnchor,
  type Columns,
  type Pad,
} from './map3dAgents.ts'

const HULL_VS = `
attribute vec4 aP; attribute vec4 aLook; attribute vec3 aTint; attribute vec3 aLed; attribute float aLedV;
uniform vec3 uCam; uniform vec2 uFogRange;
varying vec3 vN; varying vec3 vTint; varying vec3 vLed; varying float vA; varying float vFog; varying float vLedV; varying float vLedAmt;
void main() {
  float c = cos(aLook.x), s = sin(aLook.x);
  vec3 p = position * aP.w;
  p = vec3(c * p.x + s * p.z, p.y, -s * p.x + c * p.z);
  vec3 w = p + aP.xyz;
  vN = vec3(c * normal.x + s * normal.z, normal.y, -s * normal.x + c * normal.z);
  vTint = aTint; vLed = aLed; vA = aLook.y; vLedAmt = aLook.z;
  // Only the LED dome on top of the canopy carries the LED colour; the rest is the hull.
  vLedV = aLedV;
  vFog = smoothstep(uFogRange.x, uFogRange.y, length(uCam - w));
  gl_Position = projectionMatrix * viewMatrix * vec4(w, 1.0);
}`
const HULL_FS = `
uniform vec3 uFog;
varying vec3 vN; varying vec3 vTint; varying vec3 vLed; varying float vA; varying float vFog; varying float vLedV; varying float vLedAmt;
void main() {
  if (vA < 0.01) discard;
  vec3 n = normalize(vN);
  float diff = 0.42 + 0.58 * max(dot(n, normalize(vec3(0.45, 0.85, 0.3))), 0.0);
  vec3 c = mix(vec3(0.42, 0.47, 0.53), vTint, 0.38) * diff;
  c += vTint * 0.25 * pow(1.0 - abs(n.y), 2.0);
  // The LED: lit by its level (blinking), a white-hot top when on; a dark lens when off.
  vec3 led = vLed * (0.18 + 1.25 * vLedAmt) + vec3(0.55) * vLedAmt * vLedAmt * max(n.y, 0.0);
  c = mix(c, led, vLedV);
  gl_FragColor = vec4(mix(c, uFog, vFog * (1.0 - 0.6 * vLedV * vLedAmt)), vA);
}`
// aRot: the vertex's place on its rotor disc (x, z from the rotor's hub) and the turn direction.
const ROTOR_VS = `
attribute vec4 aP; attribute vec4 aLook; attribute vec3 aTint; attribute vec3 aRot;
uniform vec3 uCam; uniform vec2 uFogRange;
varying vec2 vR; varying float vAng; varying vec3 vTint; varying float vA; varying float vBlur;
void main() {
  float c = cos(aLook.x), s = sin(aLook.x);
  vec3 p = position * aP.w;
  p = vec3(c * p.x + s * p.z, p.y, -s * p.x + c * p.z);
  vec3 w = p + aP.xyz;
  vR = aRot.xy; vAng = aRot.z * aLook.w; vTint = aTint;
  vBlur = clamp(aLook.z, 0.0, 1.0);
  vA = aLook.y * (1.0 - smoothstep(uFogRange.x, uFogRange.y, length(uCam - w)));
  gl_Position = projectionMatrix * viewMatrix * vec4(w, 1.0);
}`
const ROTOR_FS = `
varying vec2 vR; varying float vAng; varying vec3 vTint; varying float vA; varying float vBlur;
void main() {
  float r = length(vR) / 0.30;
  float a = atan(vR.y, vR.x) + vAng;
  float blades = pow(abs(cos(a)), 18.0) * smoothstep(1.0, 0.85, r);
  float disc = 0.12 * smoothstep(1.0, 0.7, r);
  float rim = 1.0 - smoothstep(0.0, 0.08, abs(r - 0.94));
  float k = mix(blades * 0.9, 0.22, vBlur) + disc;
  vec3 col = mix(vec3(0.85, 0.95, 1.0), vTint, 0.35) * k + vTint * rim * 0.75;
  gl_FragColor = vec4(col * vA, 1.0);
}`
// The LED's halo: a small sprite over the dome. aGlow = size (world units), brightness, at least this many pixels.
const GLOW_VS = `
attribute vec3 aCol; attribute vec3 aGlow;
uniform float uPx; uniform vec3 uCam; uniform vec2 uFogRange;
varying vec3 vCol; varying float vA;
void main() {
  vec4 mv = viewMatrix * vec4(position, 1.0);
  gl_Position = projectionMatrix * mv;
  gl_PointSize = max(aGlow.x * uPx / max(1.0, -mv.z), aGlow.z);
  vA = aGlow.y * (1.0 - 0.6 * smoothstep(uFogRange.x, uFogRange.y, length(uCam - position)));
  vCol = aCol;
}`
const GLOW_FS = `
varying vec3 vCol; varying float vA;
void main() {
  vec2 c = gl_PointCoord - 0.5; float d = dot(c, c) * 4.0; if (d > 1.0) discard;
  float core = exp(-d * 14.0), halo = (1.0 - d) * (1.0 - d);
  gl_FragColor = vec4((vCol * (0.3 * halo + 1.1 * core) + vec3(core * 0.55)) * vA, 1.0);
}`
// A tool-call beam: a ribbon from the drone (aA, kept on it every frame) down to a column top (aB), turned to face
// the camera; aT = start time, half width, life. It flashes on, holds, fades; a bright packet runs down it.
const BEAM_VS = `
attribute vec3 aA; attribute vec3 aB; attribute vec3 aT; attribute vec3 aCol;
uniform float uTime; uniform vec3 uCam;
varying vec3 vCol; varying float vU; varying float vY; varying float vA; varying float vAge;
void main() {
  float age = uTime - aT.x;
  vA = age >= 0.0 && age < aT.z ? smoothstep(0.0, 0.12, age) * (1.0 - smoothstep(aT.z * 0.55, aT.z, age)) : 0.0;
  vU = position.x; vY = position.y; vCol = aCol; vAge = age;
  vec3 p = mix(aB, aA, position.y);
  vec3 dir = aA - aB;
  vec3 side = cross(dir, uCam - p);
  float l = length(side);
  side = l > 1e-5 ? side / l : vec3(1.0, 0.0, 0.0);
  p += side * position.x * aT.y * (1.0 + 0.15 * sin(age * 9.0));
  gl_Position = vA > 0.0 ? projectionMatrix * viewMatrix * vec4(p, 1.0) : vec4(0.0, 0.0, -2.0, 1.0);
}`
const BEAM_FS = `
varying vec3 vCol; varying float vU; varying float vY; varying float vA; varying float vAge;
void main() {
  float u2 = vU * vU;
  float core = exp(-u2 * 60.0);
  float glow = exp(-u2 * 5.0) * (1.0 - u2);
  // A packet of light running from the drone down to the column, about twice a second.
  float run = 1.0 - fract(vAge * 1.8);
  float packet = exp(-pow((vY - run) * 7.0, 2.0));
  float along = 0.55 + 0.45 * vY;
  vec3 col = vCol * glow * (0.55 + 0.6 * packet) * along + mix(vCol, vec3(1.0), 0.65) * core * (0.9 + 0.6 * packet);
  gl_FragColor = vec4(col * vA, 1.0);
}`
// Where a beam hits: a flat ring growing out over the column top, and a short flash in its middle.
const SPLASH_VS = `
attribute vec3 aB; attribute vec3 aT; attribute vec3 aCol;
uniform float uTime;
varying vec2 vP; varying vec3 vCol; varying float vK; varying float vA;
void main() {
  float age = uTime - aT.x;
  float k = clamp(age / aT.z, 0.0, 1.0);
  vA = age >= 0.0 && age < aT.z ? 1.0 - k : 0.0;
  vK = k; vP = position.xz; vCol = aCol;
  float R = 2.4 * aT.y / 0.42;
  vec3 p = vec3(position.x * R + aB.x, aB.y + 0.04, position.z * R + aB.z);
  gl_Position = vA > 0.0 ? projectionMatrix * viewMatrix * vec4(p, 1.0) : vec4(0.0, 0.0, -2.0, 1.0);
}`
const SPLASH_FS = `
varying vec2 vP; varying vec3 vCol; varying float vK; varying float vA;
void main() {
  float d = length(vP);
  if (d > 1.0) discard;
  float r = 0.15 + 0.8 * sqrt(vK);
  float ring = exp(-pow((d - r) * 16.0, 2.0));
  float flash = exp(-d * d * 30.0) * (1.0 - smoothstep(0.0, 0.3, vK));
  gl_FragColor = vec4((vCol * ring * 1.1 + mix(vCol, vec3(1.0), 0.5) * flash) * vA, 1.0);
}`
// The landing pad's top: a border and a ring per spot (cols x rows, PAD_PITCH apart, PAD_MARGIN in), the taken
// spots a little brighter, spot 1 (the front corner by the slab, the first to fill) marked with a dot.
const PAD_VS = `
varying vec2 vUv; varying vec3 vW;
void main() { vUv = uv; vec4 w = modelMatrix * vec4(position, 1.0); vW = w.xyz; gl_Position = projectionMatrix * viewMatrix * w; }`
const PAD_FS = `
uniform vec2 uSize; uniform vec2 uGrid; uniform float uPitch; uniform float uMargin; uniform float uUsed;
uniform vec3 uCam; uniform vec2 uFogRange;
varying vec2 vUv; varying vec3 vW;
void main() {
  // x from the slab's side, y from the front (the plane's uv.y runs front to back once laid flat).
  vec2 p = vec2(vUv.x * uSize.x, vUv.y * uSize.y);
  vec3 col = vec3(0.012, 0.05, 0.065);
  float edge = min(min(p.x, uSize.x - p.x), min(p.y, uSize.y - p.y));
  col += vec3(0.1, 0.55, 0.68) * (1.0 - smoothstep(0.03, 0.09, edge));
  vec2 g = (p - uMargin) / uPitch;
  vec2 cell = floor(g);
  if (cell.x >= 0.0 && cell.y >= 0.0 && cell.x < uGrid.x && cell.y < uGrid.y) {
    float k = cell.y * uGrid.x + cell.x;
    float d = length((fract(g) - 0.5) * uPitch);
    float ring = 1.0 - smoothstep(0.03, 0.07, abs(d - 0.82));
    float used = k < uUsed ? 1.0 : 0.0;
    col += vec3(0.2, 0.75, 0.62) * ring * (0.32 + 0.4 * used);
    if (k < 0.5) col += vec3(0.2, 0.75, 0.62) * (1.0 - smoothstep(0.1, 0.16, d)) * 0.6;
  }
  float fog = smoothstep(uFogRange.x, uFogRange.y, length(uCam - vW));
  gl_FragColor = vec4(col * (1.0 - 0.8 * fog), 1.0);
}`

/** The beam pool: more than BEAM_MAX, so a beam still fading never blocks a new one. */
const BEAMS = 8
/** Rotor hubs at the arm ends (the X's corners), in the drone's own units. */
const ARM = 0.56
const HUBS: [number, number][] = [
  [ARM, ARM],
  [-ARM, ARM],
  [-ARM, -ARM],
  [ARM, -ARM],
]
const ROTOR_R = 0.3
const ROTOR_Y = 0.12
/** The top of the LED dome over the drone's centre, in its own units. */
const LED_TOP = 0.215
/** The pad deck's thickness (its top is level with the slab's, y = 0). */
const PAD_T = 0.3

export interface AgentsOptions {
  lite: boolean
  /** Motion kept to a minimum (prefers-reduced-motion, not on the kiosk): no orbit, bob, blink, spin or beams. */
  calm: boolean
  active: () => boolean
  /** Privacy mode (the kiosk's): no names. */
  privacy: () => boolean
  /** The picked drone (its name tag shows on phones and on the landing pad). */
  selected: () => string | null
  /** The drone under the mouse (a landed drone's name tag shows only then, or when picked). */
  hovered?: () => string | null
  /** stale: the last known sessions, session-dispatch being slow or down (/api/agents3d's `stale`). */
  onData?: (agents: Agent[], available: boolean, stale: boolean) => void
  px: { value: number }
}

const ease = (cur: number, target: number, rate: number, dt: number) => cur + (target - cur) * (1 - Math.exp(-rate * dt))

/** Non-indexed copies of the parts, joined into one geometry (position + normal, and any extra per-vertex data). */
function merge(T: any, parts: { geo: any; extra?: (x: number, y: number, z: number) => number[] }[], extraSize = 0, extraName = 'aRot'): any {
  const flat = parts.map((p) => ({ g: p.geo.index ? p.geo.toNonIndexed() : p.geo, extra: p.extra }))
  const n = flat.reduce((s, p) => s + p.g.attributes.position.count, 0)
  const pos = new Float32Array(n * 3)
  const nor = new Float32Array(n * 3)
  const ext = extraSize ? new Float32Array(n * extraSize) : null
  let o = 0
  for (const p of flat) {
    const P = p.g.attributes.position.array
    const N = p.g.attributes.normal?.array
    pos.set(P, o * 3)
    if (N) nor.set(N, o * 3)
    if (ext && p.extra) for (let i = 0; i < p.g.attributes.position.count; i++) ext.set(p.extra(P[i * 3], P[i * 3 + 1], P[i * 3 + 2]), (o + i) * extraSize)
    o += p.g.attributes.position.count
  }
  for (const p of parts) p.geo.dispose()
  for (const p of flat) p.g.dispose()
  const g = new T.BufferGeometry()
  g.setAttribute('position', new T.BufferAttribute(pos, 3))
  g.setAttribute('normal', new T.BufferAttribute(nor, 3))
  if (ext) g.setAttribute(extraName, new T.BufferAttribute(ext, extraSize))
  return g
}

export class AgentsLayer {
  readonly group: any
  agents: Agent[] = []
  available = false
  stale = false
  private T: any
  private opts: AgentsOptions
  private cap: number
  private beamMax: number
  private geos: any[] = []
  private mats: any[] = []
  private timer: ReturnType<typeof setInterval> | undefined
  private disposed = false
  private time = 0
  // Per-instance GPU data (fixed size).
  private attr: Record<string, any> = {}
  private hull: any
  private rotors: any
  private glow: any
  private glowAttr: Record<string, any> = {}
  private beam: any
  private splash: any
  private beamAttr: Record<string, any> = {}
  // Per-beam state: the drone slot it hangs from (-1 = free) and when it started.
  private beamSlot: Int16Array
  private beamT0: Float32Array
  // Per-slot state.
  private slots: (string | null)[]
  private bySlot: (Agent | null)[]
  private cur: Float32Array // x, y, z (y without the bob)
  private drawn: Float32Array // x, y, z as drawn this frame (bob included)
  private yaw: Float32Array
  private scale: Float32Array
  private scaleTarget: Float32Array
  private alpha: Float32Array
  private led: Float32Array // rgb now
  private ledTarget: Float32Array
  private spin: Float32Array
  private spinRate: Float32Array
  private spot: Float32Array // cx, cz, r, angle, app's cluster index (-1 = the hub)
  private padSpot: Int16Array // the landing pad spot of a landed drone, -1 = none
  private born: Float32Array
  private nextBeam: Float32Array
  private lastBeam: Float32Array
  private toolsSeen = new Map<string, number>()
  private mo = { spin: 0, bobAmp: 0, bobRate: 0 }
  private foot = { x: 0, y: 0, z: 0 }
  // The map's layout: apps' anchors and cluster indices, the columns (live heights), the hub, the landing pad.
  private anchors = new Map<string, AppAnchor>()
  private appIndex = new Map<string, number>()
  private cols: Columns | null = null
  private colCluster: Int16Array | null = null
  private hub = { x: 0, z: 0 }
  private pad: Pad | null = null
  private padDeck: any
  private padEdges: any
  private padTop: any
  private padU: Record<string, any>
  private padLanded = 0
  private padExtra = 0
  // Name tags, and the pad's caption.
  private labelBox: HTMLElement
  private labels: { div: HTMLElement; text: string; op: number; w: number; h: number }[] = []
  private padLabel: { div: HTMLElement; text: string; op: number; w: number; h: number }
  private v: any
  private placed: number[] = []

  constructor(T: any, parent: any, common: any, root: HTMLElement, opts: AgentsOptions) {
    this.T = T
    this.opts = opts
    this.cap = opts.lite ? AGENT_CAP_LITE : AGENT_CAP
    this.beamMax = opts.lite ? BEAM_MAX_LITE : BEAM_MAX
    const n = this.cap
    this.v = new T.Vector3()
    this.group = new T.Group()
    parent.add(this.group)
    this.slots = new Array(n).fill(null)
    this.bySlot = new Array(n).fill(null)
    this.cur = new Float32Array(n * 3)
    this.drawn = new Float32Array(n * 3)
    this.yaw = new Float32Array(n)
    this.scale = new Float32Array(n)
    this.scaleTarget = new Float32Array(n)
    this.alpha = new Float32Array(n)
    this.led = new Float32Array(n * 3)
    this.ledTarget = new Float32Array(n * 3)
    this.spin = new Float32Array(n)
    this.spinRate = new Float32Array(n)
    this.spot = new Float32Array(n * 5)
    this.padSpot = new Int16Array(n).fill(-1)
    this.born = new Float32Array(n)
    this.nextBeam = new Float32Array(n)
    this.lastBeam = new Float32Array(n).fill(-100)
    this.beamSlot = new Int16Array(BEAMS).fill(-1)
    this.beamT0 = new Float32Array(BEAMS).fill(-100)
    this.placed = new Array((n + 1) * 4).fill(0)
    const g = <X>(x: X) => (this.geos.push(x), x)
    const m = <X>(x: X) => (this.mats.push(x), x)
    const fogU = { uCam: common.uCam, uFog: common.uFog, uFogRange: common.uFogRange }
    const add = (o: any) => ((o.frustumCulled = false), this.group.add(o), o)

    // Shared per-instance attributes: aP = x, y, z, scale; aLook = yaw, alpha, LED level (rotors: blur), rotor angle.
    for (const [k, size] of [['aP', 4], ['aLook', 4], ['aTint', 3], ['aLed', 3]] as const) {
      this.attr[k] = new T.InstancedBufferAttribute(new Float32Array(n * size), size)
      this.attr[k].setUsage?.(T.DynamicDrawUsage)
    }
    const instanced = (base: any, names: string[]) => {
      const ig = g(new T.InstancedBufferGeometry().copy(base))
      for (const k of names) ig.setAttribute(k, this.attr[k])
      ig.instanceCount = 0
      base.dispose()
      return ig
    }

    // Hull: an octagonal body, a low canopy with the LED dome on top (aLedV = 1 there), four arms in an X, a motor
    // pod at each arm's end.
    const hullPart = (geo: any, led = 0) => ({ geo, extra: () => [led] })
    const parts = [
      hullPart(new T.CylinderGeometry(0.3, 0.36, 0.13, 8)),
      hullPart(new T.CylinderGeometry(0.14, 0.26, 0.09, 8).translate(0, 0.11, 0)),
      hullPart(new T.CylinderGeometry(0.075, 0.085, 0.02, 10).translate(0, 0.162, 0)),
      hullPart(new T.SphereGeometry(0.065, 10, 5, 0, Math.PI * 2, 0, Math.PI / 2).translate(0, LED_TOP - 0.065, 0), 1),
      hullPart(new T.BoxGeometry(ARM * 2 * Math.SQRT2, 0.05, 0.075).rotateY(Math.PI / 4)),
      hullPart(new T.BoxGeometry(ARM * 2 * Math.SQRT2, 0.05, 0.075).rotateY(-Math.PI / 4)),
      ...HUBS.map(([x, z]) => hullPart(new T.CylinderGeometry(0.075, 0.085, 0.13, 6).translate(x, 0.03, z))),
    ]
    const hullGeo = instanced(merge(T, parts, 1, 'aLedV'), ['aP', 'aLook', 'aTint', 'aLed'])
    this.hull = add(new T.Mesh(hullGeo, m(new T.ShaderMaterial({ vertexShader: HULL_VS, fragmentShader: HULL_FS, uniforms: fogU, transparent: true }))))

    // Rotors: four flat discs at the hubs; aRot = the vertex's offset from its hub and the turn direction.
    const discs = HUBS.map(([x, z], i) => ({
      geo: new T.CircleGeometry(ROTOR_R, 18).rotateX(-Math.PI / 2).translate(x, ROTOR_Y, z),
      extra: (px: number, _py: number, pz: number) => [px - x, pz - z, i % 2 ? -1 : 1],
    }))
    const rotorGeo = instanced(merge(T, discs, 3), ['aP', 'aLook', 'aTint'])
    const additive = { transparent: true, blending: T.AdditiveBlending, depthWrite: false }
    this.rotors = add(new T.Mesh(rotorGeo, m(new T.ShaderMaterial({ vertexShader: ROTOR_VS, fragmentShader: ROTOR_FS, uniforms: fogU, side: T.DoubleSide, ...additive }))))
    // The rotors' own copy of aLook: blur in z, spin angle in w (the hull's has the LED level in z).
    this.rotors.geometry.setAttribute('aLook', (this.attr.aLookR = new T.InstancedBufferAttribute(new Float32Array(n * 4), 4)))

    // The LED's halo: one small point sprite over each drone's dome.
    const glowGeo = g(new T.BufferGeometry())
    for (const [k, size] of [['position', 3], ['aCol', 3], ['aGlow', 3]] as const) {
      this.glowAttr[k] = new T.BufferAttribute(new Float32Array(n * size), size)
      glowGeo.setAttribute(k, this.glowAttr[k])
    }
    glowGeo.setDrawRange(0, 0)
    this.glow = add(new T.Points(glowGeo, m(new T.ShaderMaterial({ vertexShader: GLOW_VS, fragmentShader: GLOW_FS, uniforms: { ...fogU, uPx: opts.px }, ...additive }))))
    this.glow.renderOrder = 2

    // Beams: a fixed pool of ribbons (x across -1..1, y along 0..1) and their splash rings, sharing the
    // per-beam attributes.
    for (const [k, size] of [['aA', 3], ['aB', 3], ['aT', 3], ['aCol', 3]] as const) {
      this.beamAttr[k] = new T.InstancedBufferAttribute(new Float32Array(BEAMS * size), size)
      this.beamAttr[k].setUsage?.(T.DynamicDrawUsage)
    }
    const bt = this.beamAttr.aT.array as Float32Array
    for (let i = 0; i < BEAMS; i++) bt[i * 3] = -100
    const ribbon = new T.PlaneGeometry(2, 1, 1, 8).translate(0, 0.5, 0)
    const beamGeo = g(new T.InstancedBufferGeometry().copy(ribbon))
    ribbon.dispose()
    for (const k of ['aA', 'aB', 'aT', 'aCol']) beamGeo.setAttribute(k, this.beamAttr[k])
    beamGeo.instanceCount = BEAMS
    const beamU = { uTime: common.uTime, uCam: common.uCam }
    this.beam = add(new T.Mesh(beamGeo, m(new T.ShaderMaterial({ vertexShader: BEAM_VS, fragmentShader: BEAM_FS, uniforms: beamU, side: T.DoubleSide, ...additive }))))
    this.beam.renderOrder = 3
    const disc = new T.PlaneGeometry(2, 2).rotateX(-Math.PI / 2)
    const splashGeo = g(new T.InstancedBufferGeometry().copy(disc))
    disc.dispose()
    for (const k of ['aB', 'aT', 'aCol']) splashGeo.setAttribute(k, this.beamAttr[k])
    splashGeo.instanceCount = BEAMS
    this.splash = add(new T.Mesh(splashGeo, m(new T.ShaderMaterial({ vertexShader: SPLASH_VS, fragmentShader: SPLASH_FS, uniforms: { uTime: common.uTime }, side: T.DoubleSide, ...additive }))))

    // The landing pad: a deck (a box with edges, like the slab's) and its top with the spots; placed by setWorld().
    const box = g(new T.BoxGeometry(1, 1, 1))
    this.padDeck = add(new T.Mesh(box, m(new T.MeshBasicMaterial({ color: 0x041218 }))))
    this.padEdges = add(new T.LineSegments(g(new T.EdgesGeometry(box)), m(new T.LineBasicMaterial({ color: 0x2a9fb8, transparent: true, opacity: 0.8 }))))
    this.padU = { uSize: { value: new T.Vector2(1, 1) }, uGrid: { value: new T.Vector2(1, 1) }, uPitch: { value: 1 }, uMargin: { value: 0 }, uUsed: { value: 0 }, uCam: common.uCam, uFogRange: common.uFogRange }
    this.padTop = add(new T.Mesh(g(new T.PlaneGeometry(1, 1).rotateX(-Math.PI / 2)), m(new T.ShaderMaterial({ vertexShader: PAD_VS, fragmentShader: PAD_FS, uniforms: this.padU }))))
    this.padDeck.visible = this.padEdges.visible = this.padTop.visible = false

    // Name tags (HTML, like the namespace labels), one per slot, made once; and the pad's caption.
    this.labelBox = document.createElement('div')
    this.labelBox.className = 'm3-agent-labels'
    this.labelBox.style.cssText = 'position:absolute;inset:0;pointer-events:none;overflow:hidden'
    root.appendChild(this.labelBox)
    const font = "font:600 10.5px/1.2 'JetBrains Mono Variable','SF Mono',Menlo,monospace;letter-spacing:.04em"
    for (let i = 0; i < n; i++) {
      const div = document.createElement('div')
      div.className = 'm3-agent-label'
      div.style.cssText = `position:absolute;left:0;top:0;white-space:nowrap;${font};color:#e6f6ff;text-shadow:0 0 3px #000,0 0 6px #000;opacity:0;will-change:transform,opacity;padding:1px 5px;border-radius:3px;background:rgb(2 12 18 / 55%)`
      this.labelBox.appendChild(div)
      this.labels.push({ div, text: '', op: 0, w: 0, h: 0 })
    }
    const pl = document.createElement('div')
    pl.className = 'm3-agent-pad'
    pl.style.cssText = `position:absolute;left:0;top:0;white-space:nowrap;${font};color:#8ff0cf;text-shadow:0 0 3px #000,0 0 8px rgb(0 0 0 / 80%);opacity:0;will-change:transform,opacity`
    this.labelBox.appendChild(pl)
    this.padLabel = { div: pl, text: '', op: 0, w: 0, h: 0 }

    this.load(true)
    this.timer = setInterval(() => this.load(), AGENTS_POLL_MS)
  }

  // ------------------------------------------------------------------ data
  private async load(first = false) {
    if (this.disposed || (!first && !this.opts.active())) return
    let d: any = null
    try {
      const r = await fetch('/api/agents3d', { cache: 'no-store' })
      d = r.ok ? await r.json() : null
    } catch {}
    if (this.disposed || !d) return
    this.apply(Array.isArray(d.agents) ? d.agents : [], d.available !== false, d.stale === true)
  }

  /** New data (also for tests and screenshot scripts through window.__map3dAgents). */
  apply(list: Agent[], available = true, stale = false) {
    const all = list.filter((a) => a && typeof a.name === 'string')
    const agents = all.slice(0, this.cap)
    this.agents = agents
    this.available = available
    this.stale = stale
    // Beams for the tool calls since the last poll (unless one just went), then remember the counts.
    for (const name of toolBursts(this.toolsSeen, agents)) {
      const i = this.slots.indexOf(name)
      if (i >= 0 && this.time - this.lastBeam[i] > 1.5) this.fire(i)
    }
    this.toolsSeen.clear()
    for (const a of agents) if (typeof a.tool_calls === 'number') this.toolsSeen.set(a.name, a.tool_calls)
    // Today's finished sessions on the pad in the order they finished; past its spots the oldest only count ("+N").
    const order = padOrder(agents, this.pad?.spots.length ?? 0)
    this.padLanded = all.filter(isLanded).length
    this.padExtra = this.padLanded - order.spot.size
    const prev = this.slots
    this.slots = assignSlots(this.slots, agents.map((a) => a.name))
    const byName = new Map(agents.map((a) => [a.name, a]))
    for (let i = 0; i < this.cap; i++) {
      const name = this.slots[i]
      const a = name ? byName.get(name)! : null
      this.bySlot[i] = a
      if (!a) continue
      const landed = isLanded(a)
      this.padSpot[i] = landed ? (order.spot.get(a.name) ?? -1) : -1
      this.scaleTarget[i] = landed ? PAD_SCALE : agentScale(a.tokens)
      this.ledTarget.set(ledRgb(a), i * 3)
      const fresh = prev[i] !== name
      if (fresh) {
        // A new drone fades in where it will be, dropping in from a little higher up.
        this.born[i] = this.time
        this.alpha[i] = 0
        this.scale[i] = this.scaleTarget[i]
        this.led.set(ledRgb(a), i * 3)
        this.spin[i] = Math.random() * 6
        this.nextBeam[i] = this.time + 1 + hash(a.name) * 2
        this.lastBeam[i] = -100
      }
      const tl = this.labels[i]
      const text = a.name
      if (tl.text !== text) {
        tl.div.textContent = text
        tl.text = text
        tl.w = 0
      }
      tl.div.style.borderLeft = `2px solid ${PHASE_CSS[a.phase] ?? PHASE_CSS.running}`
    }
    this.layout(prev)
    this.setPadCaption()
    this.opts.onData?.(this.agents, available, stale)
  }

  /**
   * The map was laid out again (ClusterMap3D's build()): the apps' anchors, the columns (the map's own live height
   * arrays, read every frame), the hub over the slab and the landing pad by the slab's front right corner.
   */
  setWorld(world: any, hub: { x: number; z: number }, slab: { x1: number; z1: number } | null = null) {
    this.anchors.clear()
    this.appIndex.clear()
    this.cols = null
    this.colCluster = null
    this.hub = hub
    if (world) {
      const n = world.cells.length
      const x = new Float32Array(n)
      const z = new Float32Array(n)
      const cl = new Int16Array(n)
      world.cells.forEach((c: any, i: number) => {
        x[i] = c.x
        z[i] = c.z
        cl[i] = world.clusters.indexOf(c.cluster)
      })
      this.cols = { n, x, z, h: world.aH ?? world.hTarget, hTarget: world.hTarget }
      this.colCluster = cl
      world.clusters.forEach((c: any, k: number) => {
        this.anchors.set(c.ns.name, { x: c.x, z: c.z, radius: c.radius })
        this.appIndex.set(c.ns.name, k)
      })
    }
    this.pad = slab ? padLayout(slab, this.opts.lite) : null
    this.placePad()
    // The pad's spots may have changed: hand them out again.
    if (this.agents.length) this.apply(this.agents, this.available, this.stale)
    else this.layout(this.slots)
  }

  /** The pad's right edge (x), for the overview's framing; null without one. */
  padRight(): number | null {
    return this.pad ? this.pad.x1 : null
  }

  private placePad() {
    const p = this.pad
    this.padDeck.visible = this.padEdges.visible = this.padTop.visible = !!p
    this.padLabel.w = 0
    if (!p) return
    const w = p.x1 - p.x0
    const d = p.z1 - p.z0
    const cx = (p.x0 + p.x1) / 2
    const cz = (p.z0 + p.z1) / 2
    this.padDeck.scale.set(w, PAD_T, d)
    this.padDeck.position.set(cx, -PAD_T / 2, cz)
    this.padEdges.scale.copy(this.padDeck.scale)
    this.padEdges.position.copy(this.padDeck.position)
    this.padTop.scale.set(w, 1, d)
    this.padTop.position.set(cx, 0.004, cz)
    this.padU.uSize.value.set(w, d)
    this.padU.uGrid.value.set(p.cols, p.rows)
    this.padU.uPitch.value = (p.spots.length > 1 ? Math.abs(p.spots[1].x - p.spots[0].x) : w) || 1
    this.padU.uMargin.value = p.spots.length ? p.spots[0].x - p.x0 - this.padU.uPitch.value / 2 : 0
  }

  private setPadCaption() {
    const shown = this.padLanded - this.padExtra
    this.padU.uUsed.value = shown
    // "+N": landed today but past the pad's spots (or the drone cap), so not drawn.
    const text = this.padLanded ? `LANDED TODAY · ${shown}${this.padExtra > 0 ? ` +${this.padExtra}` : ''}` : 'LANDING PAD'
    if (text !== this.padLabel.text) {
      this.padLabel.text = text
      this.padLabel.div.textContent = text
      this.padLabel.w = 0
    }
  }

  private layout(prev: (string | null)[]) {
    const idx: number[] = []
    const list: Agent[] = []
    for (let i = 0; i < this.cap; i++) {
      const a = this.bySlot[i]
      if (a) {
        idx.push(i)
        list.push(a)
      }
    }
    const spots = hoverSpots(list, this.anchors, this.hub)
    spots.forEach((s, k) => {
      const i = idx[k]
      const app = s.app ? (this.appIndex.get(s.app) ?? -1) : -1
      this.spot.set([s.cx, s.cz, s.r, s.angle, app], i * 5)
      const pk = this.padSpot[i]
      // A drone already on screen carries on from where it is; a new one (or a landed one not drawn yet, say
      // before the pad was laid out) starts over its spot, a little higher up.
      if (prev[i] === this.slots[i] && this.born[i] !== this.time && !(pk >= 0 && this.alpha[i] < 0.02)) return
      if (pk >= 0 && this.pad) {
        const p = this.pad.spots[pk]
        this.cur.set([p.x, 2.5, p.z], i * 3)
        this.yaw[i] = Math.PI / 4
      } else {
        const ang = s.angle + (this.opts.calm ? 0 : this.time * orbitRate(s.r))
        const y = hoverY(s.cx, s.cz, s.r, app >= 0, this.scale[i] || 1, this.cols)
        this.cur.set([s.cx + Math.cos(ang) * s.r, y + 3, s.cz + Math.sin(ang) * s.r], i * 3)
        this.yaw[i] = ang + Math.PI / 4
      }
    })
  }

  /** A beam from drone slot i onto its app's nearest column top, if one is free and the cap allows. */
  private fire(i: number) {
    const a = this.bySlot[i]
    if (this.opts.calm || !a || isLanded(a) || this.alpha[i] < 0.5 || !this.group.visible) return false
    let live = 0
    let free = -1
    for (let j = 0; j < BEAMS; j++) {
      if (this.time - this.beamT0[j] < BEAM_LIFE) live++
      else if (free < 0) free = j
    }
    if (live >= this.beamMax || free < 0) return false
    const k = i * 3
    const f = beamFoot(this.drawn[k], this.drawn[k + 2], this.spot[i * 5 + 4], this.cols, this.colCluster, this.foot)
    const j = free
    const col = ledRgb(a)
    this.beamSlot[j] = i
    this.beamT0[j] = this.time
    const sc = this.scale[i] * DRONE_SIZE
    ;(this.beamAttr.aA.array as Float32Array).set([this.drawn[k], this.drawn[k + 1] - DRONE_BELOW * sc, this.drawn[k + 2]], j * 3)
    ;(this.beamAttr.aB.array as Float32Array).set([f.x, f.y, f.z], j * 3)
    ;(this.beamAttr.aT.array as Float32Array).set([this.time, this.opts.lite ? 0.5 : 0.42, BEAM_LIFE], j * 3)
    ;(this.beamAttr.aCol.array as Float32Array).set(col, j * 3)
    for (const key in this.beamAttr) this.beamAttr[key].needsUpdate = true
    this.lastBeam[i] = this.time
    return true
  }

  /** The app with the most live drones (for the kiosk tour), or null. */
  busiest(): string | null {
    return busiestApp(this.agents, (a) => this.anchors.has(a))
  }

  /** The drone under a ray (its name and distance), or null. */
  pick(o: [number, number, number], d: [number, number, number]): { name: string; t: number } | null {
    if (!this.group.visible) return null
    let best: { name: string; t: number } | null = null
    const c: [number, number, number] = [0, 0, 0]
    for (let i = 0; i < this.cap; i++) {
      const a = this.bySlot[i]
      if (!a || this.alpha[i] < 0.08) continue
      c[0] = this.drawn[i * 3]
      c[1] = this.drawn[i * 3 + 1]
      c[2] = this.drawn[i * 3 + 2]
      const t = raySphere(o, d, c, Math.max(0.8, 1.0 * DRONE_SIZE * (this.scale[i] || 1)))
      if (t != null && (!best || t < best.t)) best = { name: a.name, t }
    }
    return best
  }

  /** Where a drone is now (for the camera), or null (not on the map, or a landed one past the pad's spots). */
  position(name: string): { x: number; y: number; z: number } | null {
    const i = this.slots.indexOf(name)
    if (i < 0) return null
    const a = this.bySlot[i]
    if (a && isLanded(a) && this.padSpot[i] < 0) return null
    return { x: this.drawn[i * 3], y: this.drawn[i * 3 + 1], z: this.drawn[i * 3 + 2] }
  }

  // ------------------------------------------------------------------ per frame
  /** Move, spin and light every drone, keep the beams on their drones, place the name tags. No allocations. */
  update(dt: number, camera: any, w: number, h: number) {
    this.time += dt
    const t = this.time
    const calm = this.opts.calm
    const cols = this.cols
    const P = this.attr.aP.array as Float32Array
    const L = this.attr.aLook.array as Float32Array
    const LR = this.attr.aLookR.array as Float32Array
    const Ti = this.attr.aTint.array as Float32Array
    const Le = this.attr.aLed.array as Float32Array
    const G = this.glowAttr.position.array as Float32Array
    const GC = this.glowAttr.aCol.array as Float32Array
    const GA = this.glowAttr.aGlow.array as Float32Array
    let n = 0
    for (let i = 0; i < this.cap; i++) {
      const a = this.bySlot[i]
      if (!a) continue
      const landed = isLanded(a)
      const k = i * 3
      const s = i * 5
      const pk = this.padSpot[i]
      const sc0 = this.scale[i] || 1
      // Target: on the orbit ring (turning slowly), CLEARANCE above every column under it; or a spot on the pad.
      let tx: number
      let ty: number
      let tz: number
      let yawTo: number
      let down = false
      if (landed && pk >= 0 && this.pad) {
        const p = this.pad.spots[pk]
        tx = p.x
        tz = p.z
        const rest = DRONE_BELOW * DRONE_SIZE * sc0 + 0.01
        const far = Math.hypot(this.cur[k] - tx, this.cur[k + 2] - tz)
        // Fly over at its height (or hop up a little, moving along the pad), then set down.
        ty = far > 0.6 ? Math.max(this.cur[k + 1], rest + 1.5) : rest
        down = far < 0.3 && this.cur[k + 1] - rest < 0.2
        yawTo = Math.PI / 4
      } else {
        const ang = this.spot[s + 3] + (calm ? 0 : t * orbitRate(this.spot[s + 2]))
        tx = this.spot[s] + Math.cos(ang) * this.spot[s + 2]
        tz = this.spot[s + 1] + Math.sin(ang) * this.spot[s + 2]
        ty = hoverY(this.spot[s], this.spot[s + 1], this.spot[s + 2], this.spot[s + 4] >= 0, sc0, cols)
        yawTo = ang + Math.PI / 4
      }
      const rate = landed ? 0.6 : 1.2
      this.cur[k] = ease(this.cur[k], tx, rate, dt)
      this.cur[k + 2] = ease(this.cur[k + 2], tz, rate, dt)
      // On its way somewhere (another app, the pad): look ahead, so it climbs before it gets to a taller column.
      if (Math.hypot(this.cur[k] - tx, this.cur[k + 2] - tz) > 1) {
        const ahead = topWithin(this.cur[k], this.cur[k + 2], droneReach(sc0) + 2.5, cols)
        if (ahead > 0) ty = Math.max(ty, clearY(ahead, sc0))
      }
      this.cur[k + 1] = ease(this.cur[k + 1], ty, landed ? 0.8 : 1.0, dt)
      // Never inside a column, whatever the easing: its lowest point (bob included) stays CLEARANCE above the top
      // of every column under any part of it, at the columns' live heights.
      const under = topWithin(this.cur[k], this.cur[k + 2], droneReach(sc0), cols)
      if (under > 0) this.cur[k + 1] = Math.max(this.cur[k + 1], clearY(under, sc0))
      const dy = Math.atan2(Math.sin(yawTo - this.yaw[i]), Math.cos(yawTo - this.yaw[i]))
      this.yaw[i] += dy * (1 - Math.exp(-2 * dt))

      const mo = motion(calm ? 0 : activity(a), down, this.mo)
      const bob = calm || down ? 0 : Math.sin(t * mo.bobRate + i * 1.7) * Math.min(mo.bobAmp, 0.3)
      this.drawn[k] = this.cur[k]
      this.drawn[k + 1] = this.cur[k + 1] + bob
      this.drawn[k + 2] = this.cur[k + 2]
      // A landed drone past the pad's spots isn't drawn.
      this.alpha[i] = ease(this.alpha[i], landed && pk < 0 ? 0 : 1, t - this.born[i] < 3 ? 1.2 : 0.8, dt)
      this.scale[i] = ease(this.scale[i], this.scaleTarget[i], 1, dt)
      for (let j = k; j < k + 3; j++) this.led[j] = ease(this.led[j], this.ledTarget[j], 2, dt)
      // Rotors turn until it has set down (on the way to the pad too), then stop.
      this.spinRate[i] = ease(this.spinRate[i], calm || down ? 0 : Math.max(mo.spin, 5), down ? 0.6 : 2, dt)
      this.spin[i] = (this.spin[i] + this.spinRate[i] * dt) % (Math.PI * 200)

      // Regular beams while it works (spaced by how busy it is), only once it is on its ring.
      const every = calm || landed ? null : beamEvery(a)
      if (every == null) this.nextBeam[i] = Math.max(this.nextBeam[i], t + 0.5)
      else if (t >= this.nextBeam[i] && Math.hypot(this.cur[k] - tx, this.cur[k + 2] - tz) < 1.5) {
        // Busy pool or cap: try again shortly.
        this.nextBeam[i] = t + (this.fire(i) ? every * (0.85 + 0.3 * Math.random()) : 0.4)
      }

      if (this.alpha[i] < 0.004 && landed && pk < 0) continue
      const level = landed ? LED_LANDED : ledLevel(a.phase, t + i * 0.61, calm)
      const sc = this.scale[i] * DRONE_SIZE
      // Written element by element: nothing is allocated per frame.
      const n3 = n * 3
      const n4 = n * 4
      P[n4] = this.drawn[k]
      P[n4 + 1] = this.drawn[k + 1]
      P[n4 + 2] = this.drawn[k + 2]
      P[n4 + 3] = sc
      L[n4] = LR[n4] = this.yaw[i]
      L[n4 + 1] = this.alpha[i]
      L[n4 + 2] = level
      LR[n4 + 1] = this.alpha[i] * 0.9
      LR[n4 + 2] = Math.min(1, this.spinRate[i] / 18)
      LR[n4 + 3] = this.spin[i]
      const tint = tintRgb(a)
      for (let j = 0; j < 3; j++) {
        Ti[n3 + j] = tint[j]
        Le[n3 + j] = this.led[k + j]
        GC[n3 + j] = this.led[k + j]
        G[n3 + j] = this.drawn[k + j]
      }
      // The halo sits on the dome: small up close, a few pixels at least from across the room.
      G[n3 + 1] += (LED_TOP + 0.02) * sc
      GA[n3] = 0.5 * sc
      GA[n3 + 1] = this.alpha[i] * (landed ? 0.5 : 0.25 + 0.75 * level)
      GA[n3 + 2] = landed ? 3 : this.opts.lite ? 5 : 6
      n++
    }
    for (const k of ['aP', 'aLook', 'aLookR', 'aTint', 'aLed']) this.attr[k].needsUpdate = true
    for (const k in this.glowAttr) this.glowAttr[k].needsUpdate = true
    this.hull.geometry.instanceCount = n
    this.rotors.geometry.instanceCount = n
    this.glow.geometry.setDrawRange(0, n)
    this.followBeams()
    this.placeLabels(camera, w, h)
  }

  /** Keep each live beam's top on its drone as it orbits and bobs. */
  private followBeams() {
    const A = this.beamAttr.aA.array as Float32Array
    let any = false
    for (let j = 0; j < BEAMS; j++) {
      const i = this.beamSlot[j]
      if (i < 0) continue
      if (this.time - this.beamT0[j] >= BEAM_LIFE || !this.bySlot[i]) {
        this.beamSlot[j] = -1
        continue
      }
      const k = i * 3
      A[j * 3] = this.drawn[k]
      A[j * 3 + 1] = this.drawn[k + 1] - DRONE_BELOW * DRONE_SIZE * this.scale[i]
      A[j * 3 + 2] = this.drawn[k + 2]
      any = true
    }
    if (any) this.beamAttr.aA.needsUpdate = true
  }

  /** Name tags over the drones; where two would overlap, the live and nearer one wins. Hidden in privacy mode and,
   *  on a phone, for all but the picked drone; a landed drone's only while it is picked or under the mouse. */
  private placeLabels(camera: any, w: number, h: number) {
    const privacy = this.opts.privacy()
    const sel = this.opts.selected()
    const hov = this.opts.hovered?.() ?? null
    const visible = this.group.visible
    let np = 0
    const R = this.placed
    for (let pass = 0; pass < 2; pass++) {
      for (let i = 0; i < this.cap; i++) {
        const a = this.bySlot[i]
        const l = this.labels[i]
        // First pass: the picked one and the live ones; second: the landed ones.
        if (pass === 0 && a && isLanded(a) && a.name !== sel) continue
        if (pass === 1 && (!a || !isLanded(a) || a.name === sel)) continue
        let op = 0
        const landed = !!a && isLanded(a)
        const show = visible && a && !privacy && (!this.opts.lite || a.name === sel) && (!landed || a.name === sel || a.name === hov) && this.alpha[i] > 0.05
        if (show) {
          this.v.set(this.drawn[i * 3], this.drawn[i * 3 + 1] + 0.55 * DRONE_SIZE * (this.scale[i] || 1), this.drawn[i * 3 + 2]).project(camera)
          if (this.v.z <= 1 && Math.abs(this.v.x) <= 1.1 && Math.abs(this.v.y) <= 1.1) {
            if (!l.w) {
              l.w = l.div.offsetWidth
              l.h = l.div.offsetHeight
            }
            const x = (this.v.x * 0.5 + 0.5) * w
            const y = (-this.v.y * 0.5 + 0.5) * h
            const x0 = x - l.w / 2 - 3
            const y0 = y - l.h - 2
            const x1 = x + l.w / 2 + 3
            let clear = true
            for (let q = 0; q < np && clear; q++) {
              if (x0 < R[q * 4 + 2] && R[q * 4] < x1 && y0 < R[q * 4 + 3] && R[q * 4 + 1] < y) clear = false
            }
            if (clear || a!.name === sel || a!.name === hov) {
              if (np < this.cap) {
                R[np * 4] = x0
                R[np * 4 + 1] = y0
                R[np * 4 + 2] = x1
                R[np * 4 + 3] = y
                np++
              }
              op = Math.min(1, this.alpha[i])
              l.div.style.transform = `translate(${x.toFixed(1)}px, ${y.toFixed(1)}px) translate(-50%, -100%)`
            }
          }
        }
        if (!a && l.op === 0) continue
        if (Math.abs(op - l.op) > 0.02 || (op === 0 && l.op !== 0)) {
          l.op = op
          l.div.style.opacity = op.toFixed(2)
        }
      }
    }
    // The pad's caption, under its front edge (a count only: fine in privacy mode).
    const pl = this.padLabel
    let op = 0
    if (visible && this.pad) {
      this.v.set((this.pad.x0 + this.pad.x1) / 2, 0, this.pad.z1 + 0.2).project(camera)
      if (this.v.z <= 1 && Math.abs(this.v.x) <= 1.05 && Math.abs(this.v.y) <= 1.05) {
        if (!pl.w) {
          pl.w = pl.div.offsetWidth
          pl.h = pl.div.offsetHeight
        }
        const x = (this.v.x * 0.5 + 0.5) * w
        const y = (-this.v.y * 0.5 + 0.5) * h
        op = this.padLanded ? 0.95 : 0.6
        pl.div.style.transform = `translate(${x.toFixed(1)}px, ${y.toFixed(1)}px) translate(-50%, 4px)`
      }
    }
    if (Math.abs(op - pl.op) > 0.02 || (op === 0 && pl.op !== 0)) {
      pl.op = op
      pl.div.style.opacity = op.toFixed(2)
    }
  }

  setVisible(on: boolean) {
    this.group.visible = on
    this.labelBox.style.display = on ? '' : 'none'
  }

  dispose() {
    this.disposed = true
    clearInterval(this.timer)
    this.group.parent?.remove(this.group)
    for (const g of this.geos) g.dispose()
    for (const m of this.mats) m.dispose()
    this.labelBox.remove()
    this.labels = []
  }
}
