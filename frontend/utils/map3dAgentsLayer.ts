// Draws the 3D map's agents layer (utils/map3dAgents.ts says what each cue means): Claude Code sessions as small
// low-poly quadcopters over the apps they work on. Owned by SceneLayers (utils/map3dLayers.ts) like the host and
// network layers; data from /api/agents3d every 5 s, only while the view is drawing.
//
// Every drone is an instance of four draws made once: the hull (body, canopy, four arms in an X, motor pods),
// the four rotor discs (translucent, spinning blades, a rim tinted by where it runs), the glow under it (a point
// sprite in the LED colour, big enough to read from the tour's distance) and a fixed pool of tool-call beams.
// Polls and frames only rewrite the contents of fixed-size buffers (instanceCount / draw range): nothing is
// allocated on the GPU after the view opens, and dispose() frees it all.
import {
  AGENT_CAP,
  AGENT_CAP_LITE,
  AGENTS_POLL_MS,
  activity,
  agentScale,
  assignSlots,
  busiestApp,
  fadeOf,
  hoverSpots,
  isLanded,
  landingSpot,
  ledLevel,
  ledRgb,
  motion,
  orbitRate,
  raySphere,
  tintRgb,
  toolBursts,
  PHASE_CSS,
  type Agent,
  type AppAnchor,
} from './map3dAgents.ts'

const HULL_VS = `
attribute vec4 aP; attribute vec4 aLook; attribute vec3 aTint; attribute vec3 aLed;
uniform vec3 uCam; uniform vec2 uFogRange;
varying vec3 vN; varying vec3 vTint; varying vec3 vLed; varying float vA; varying float vFog; varying float vUnder; varying float vLedAmt;
void main() {
  float c = cos(aLook.x), s = sin(aLook.x);
  vec3 p = position * aP.w;
  p = vec3(c * p.x + s * p.z, p.y, -s * p.x + c * p.z);
  vec3 w = p + aP.xyz;
  vN = vec3(c * normal.x + s * normal.z, normal.y, -s * normal.x + c * normal.z);
  vTint = aTint; vLed = aLed; vA = aLook.y; vLedAmt = aLook.z;
  // The body's underside (and the canopy's dome) carry the LED colour.
  vUnder = step(normal.y, -0.5) * step(length(position.xz), 0.45);
  vFog = smoothstep(uFogRange.x, uFogRange.y, length(uCam - w));
  gl_Position = projectionMatrix * viewMatrix * vec4(w, 1.0);
}`
const HULL_FS = `
uniform vec3 uFog;
varying vec3 vN; varying vec3 vTint; varying vec3 vLed; varying float vA; varying float vFog; varying float vUnder; varying float vLedAmt;
void main() {
  if (vA < 0.01) discard;
  vec3 n = normalize(vN);
  float diff = 0.42 + 0.58 * max(dot(n, normalize(vec3(0.45, 0.85, 0.3))), 0.0);
  vec3 c = mix(vec3(0.42, 0.47, 0.53), vTint, 0.38) * diff;
  c += vTint * 0.25 * pow(1.0 - abs(n.y), 2.0);
  c = mix(c, vLed * (0.6 + 0.9 * vLedAmt), vUnder);
  gl_FragColor = vec4(mix(c, uFog, vFog), vA);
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
const GLOW_VS = `
attribute vec3 aCol; attribute vec2 aGlow;
uniform float uPx; uniform vec3 uCam; uniform vec2 uFogRange;
varying vec3 vCol; varying float vA;
void main() {
  vec4 mv = viewMatrix * vec4(position, 1.0);
  gl_Position = projectionMatrix * mv;
  gl_PointSize = aGlow.x * uPx / max(1.0, -mv.z);
  vA = aGlow.y * (1.0 - 0.7 * smoothstep(uFogRange.x, uFogRange.y, length(uCam - position)));
  vCol = aCol;
}`
const GLOW_FS = `
varying vec3 vCol; varying float vA;
void main() {
  vec2 c = gl_PointCoord - 0.5; float d = dot(c, c) * 4.0; if (d > 1.0) discard;
  float core = exp(-d * 18.0), halo = (1.0 - d) * (1.0 - d);
  gl_FragColor = vec4((vCol * (0.55 * halo + 1.2 * core) + vec3(core * 0.5)) * vA, 1.0);
}`
// A tool-call beam: from the drone down onto the app's columns, bright for a moment, then gone (aB2.y = start time).
const BEAM_VS = `
attribute vec3 aB; attribute vec3 aB2; attribute vec3 aCol;
uniform float uTime;
varying vec3 vCol; varying float vY; varying float vA;
void main() {
  float age = uTime - aB2.y;
  vA = age >= 0.0 && age < 1.4 ? pow(1.0 - age / 1.4, 2.0) : 0.0;
  vY = position.y; vCol = aCol;
  float r = aB2.z * (1.0 + 0.6 * clamp(age, 0.0, 1.4));
  vec3 p = vec3(position.x * r + aB.x, mix(aB2.x, aB.y, position.y), position.z * r + aB.z);
  gl_Position = vA > 0.0 ? projectionMatrix * viewMatrix * vec4(p, 1.0) : vec4(0.0, 0.0, -2.0, 1.0);
}`
const BEAM_FS = `
varying vec3 vCol; varying float vY; varying float vA;
void main() { gl_FragColor = vec4(vCol * vA * (0.25 + 0.75 * vY), 1.0); }`

const BEAMS = 12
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
/** Drones are drawn this much bigger than their unit model, so they read from the tour's distance. */
const DRONE_SIZE = 1.5

export interface AgentsOptions {
  lite: boolean
  /** Motion kept to a minimum (prefers-reduced-motion, not on the kiosk): no orbit, bob, blink, spin or beams. */
  calm: boolean
  active: () => boolean
  /** Privacy mode (the kiosk's): no names. */
  privacy: () => boolean
  /** The picked drone (its name tag shows on phones). */
  selected: () => string | null
  onData?: (agents: Agent[], available: boolean) => void
  px: { value: number }
}

const ease = (cur: number, target: number, rate: number, dt: number) => cur + (target - cur) * (1 - Math.exp(-rate * dt))

/** Non-indexed copies of the parts, joined into one geometry (position + normal, and any extra per-vertex data). */
function merge(T: any, parts: { geo: any; extra?: (x: number, y: number, z: number) => number[] }[], extraSize = 0): any {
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
  if (ext) g.setAttribute('aRot', new T.BufferAttribute(ext, extraSize))
  return g
}

export class AgentsLayer {
  readonly group: any
  agents: Agent[] = []
  available = false
  private T: any
  private opts: AgentsOptions
  private cap: number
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
  private beamAttr: Record<string, any> = {}
  private beamNext = 0
  // Per-slot state.
  private slots: (string | null)[]
  private bySlot: (Agent | null)[]
  private cur: Float32Array // x, y, z
  private scale: Float32Array
  private scaleTarget: Float32Array
  private alpha: Float32Array
  private led: Float32Array // rgb now
  private ledTarget: Float32Array
  private spin: Float32Array
  private spinRate: Float32Array
  private spot: Float32Array // cx, cz, r, angle, y
  private land: Float32Array // x, y, z
  private born: Float32Array
  private toolsSeen = new Map<string, number>()
  private mo = { spin: 0, bobAmp: 0, bobRate: 0 }
  // The map's layout: apps' anchors, every column's top, the hub.
  private anchors = new Map<string, AppAnchor>()
  private cells: { x: number; z: number; h: number }[] = []
  private hub = { x: 0, z: 0 }
  // Name tags.
  private labelBox: HTMLElement
  private labels: { div: HTMLElement; text: string; op: number; w: number; h: number }[] = []
  private v: any
  private placed: number[] = []

  constructor(T: any, parent: any, common: any, root: HTMLElement, opts: AgentsOptions) {
    this.T = T
    this.opts = opts
    this.cap = opts.lite ? AGENT_CAP_LITE : AGENT_CAP
    const n = this.cap
    this.v = new T.Vector3()
    this.group = new T.Group()
    parent.add(this.group)
    this.slots = new Array(n).fill(null)
    this.bySlot = new Array(n).fill(null)
    this.cur = new Float32Array(n * 3)
    this.scale = new Float32Array(n)
    this.scaleTarget = new Float32Array(n)
    this.alpha = new Float32Array(n)
    this.led = new Float32Array(n * 3)
    this.ledTarget = new Float32Array(n * 3)
    this.spin = new Float32Array(n)
    this.spinRate = new Float32Array(n)
    this.spot = new Float32Array(n * 5)
    this.land = new Float32Array(n * 3)
    this.born = new Float32Array(n)
    this.placed = new Array(n * 4).fill(0)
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

    // Hull: an octagonal body, a low canopy, four arms in an X, a motor pod at each arm's end.
    const parts: { geo: any }[] = [
      { geo: new T.CylinderGeometry(0.3, 0.36, 0.13, 8) },
      { geo: new T.CylinderGeometry(0.14, 0.26, 0.09, 8).translate(0, 0.11, 0) },
      { geo: new T.BoxGeometry(ARM * 2 * Math.SQRT2, 0.05, 0.075).rotateY(Math.PI / 4) },
      { geo: new T.BoxGeometry(ARM * 2 * Math.SQRT2, 0.05, 0.075).rotateY(-Math.PI / 4) },
      ...HUBS.map(([x, z]) => ({ geo: new T.CylinderGeometry(0.075, 0.085, 0.13, 6).translate(x, 0.03, z) })),
    ]
    const hullGeo = instanced(merge(T, parts), ['aP', 'aLook', 'aTint', 'aLed'])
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

    // Glow: one point sprite under each drone.
    const glowGeo = g(new T.BufferGeometry())
    for (const [k, size] of [['position', 3], ['aCol', 3], ['aGlow', 2]] as const) {
      this.glowAttr[k] = new T.BufferAttribute(new Float32Array(n * size), size)
      glowGeo.setAttribute(k, this.glowAttr[k])
    }
    glowGeo.setDrawRange(0, 0)
    this.glow = add(new T.Points(glowGeo, m(new T.ShaderMaterial({ vertexShader: GLOW_VS, fragmentShader: GLOW_FS, uniforms: { ...fogU, uPx: opts.px }, ...additive }))))
    this.glow.renderOrder = 2

    // Beams: a fixed pool, each an open cylinder from the drone down to the columns.
    const beamBase = new T.CylinderGeometry(1, 1, 1, 8, 1, true).translate(0, 0.5, 0)
    const beamGeo = g(new T.InstancedBufferGeometry().copy(beamBase))
    beamBase.dispose()
    for (const [k, size] of [['aB', 3], ['aB2', 3], ['aCol', 3]] as const) {
      this.beamAttr[k] = new T.InstancedBufferAttribute(new Float32Array(BEAMS * size), size)
      beamGeo.setAttribute(k, this.beamAttr[k])
    }
    const b2 = this.beamAttr.aB2.array as Float32Array
    for (let i = 0; i < BEAMS; i++) b2[i * 3 + 1] = -100
    beamGeo.instanceCount = BEAMS
    this.beam = add(new T.Mesh(beamGeo, m(new T.ShaderMaterial({ vertexShader: BEAM_VS, fragmentShader: BEAM_FS, uniforms: { uTime: common.uTime }, side: T.DoubleSide, ...additive }))))

    // Name tags (HTML, like the namespace labels), one per slot, made once.
    this.labelBox = document.createElement('div')
    this.labelBox.className = 'm3-agent-labels'
    this.labelBox.style.cssText = 'position:absolute;inset:0;pointer-events:none;overflow:hidden'
    root.appendChild(this.labelBox)
    for (let i = 0; i < n; i++) {
      const div = document.createElement('div')
      div.className = 'm3-agent-label'
      div.style.cssText =
        "position:absolute;left:0;top:0;white-space:nowrap;font:600 10.5px/1.2 'JetBrains Mono Variable','SF Mono',Menlo,monospace;letter-spacing:.04em;color:#e6f6ff;text-shadow:0 0 3px #000,0 0 6px #000;opacity:0;will-change:transform,opacity;padding:1px 5px;border-radius:3px;background:rgb(2 12 18 / 55%)"
      this.labelBox.appendChild(div)
      this.labels.push({ div, text: '', op: 0, w: 0, h: 0 })
    }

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
    this.apply(Array.isArray(d.agents) ? d.agents : [], d.available !== false)
  }

  /** New data (also for tests and screenshot scripts through window.__map3dAgents). */
  apply(list: Agent[], available = true) {
    const agents = list.filter((a) => a && typeof a.name === 'string').slice(0, this.cap)
    this.agents = agents
    this.available = available
    // Beams for the tool calls since the last poll, then remember the counts.
    if (!this.opts.calm) for (const name of toolBursts(this.toolsSeen, agents)) this.fire(name)
    this.toolsSeen.clear()
    for (const a of agents) if (typeof a.tool_calls === 'number') this.toolsSeen.set(a.name, a.tool_calls)
    const prev = this.slots
    this.slots = assignSlots(this.slots, agents.map((a) => a.name))
    const byName = new Map(agents.map((a) => [a.name, a]))
    for (let i = 0; i < this.cap; i++) {
      const name = this.slots[i]
      const a = name ? byName.get(name)! : null
      this.bySlot[i] = a
      if (!a) continue
      this.scaleTarget[i] = agentScale(a.tokens)
      this.ledTarget.set(ledRgb(a), i * 3)
      const fresh = prev[i] !== name
      if (fresh) {
        // A new drone fades in where it will hover, dropping in from a little higher up.
        this.born[i] = this.time
        this.alpha[i] = 0
        this.scale[i] = this.scaleTarget[i]
        this.led.set(ledRgb(a), i * 3)
        this.spin[i] = Math.random() * 6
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
    this.opts.onData?.(this.agents, available)
  }

  /** The map was laid out again (ClusterMap3D's build()): new anchors over the apps. */
  setWorld(world: any, hub: { x: number; z: number }) {
    this.anchors.clear()
    this.cells = []
    this.hub = hub
    if (world) {
      const tops = new Map<any, number>()
      world.cells.forEach((c: any, i: number) => {
        const h = world.hTarget[i]
        this.cells.push({ x: c.x, z: c.z, h })
        tops.set(c.cluster, Math.max(tops.get(c.cluster) ?? 0, h))
      })
      for (const cl of world.clusters) this.anchors.set(cl.ns.name, { x: cl.x, z: cl.z, radius: cl.radius, top: tops.get(cl) ?? 1 })
    }
    this.layout(this.slots)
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
      this.spot.set([s.cx, s.cz, s.r, s.angle, s.y], i * 5)
      const ang = s.angle + (this.opts.calm ? 0 : this.time * orbitRate(s.r))
      const hx = s.cx + Math.cos(ang) * s.r
      const hz = s.cz + Math.sin(ang) * s.r
      const l = landingSpot(hx, hz, this.cells)
      this.land.set([l.x, l.y, l.z], i * 3)
      if (prev[i] !== this.slots[i] || this.born[i] === this.time) this.cur.set([hx, s.y + 3, hz], i * 3)
    })
  }

  private fire(name: string) {
    const i = this.slots.indexOf(name)
    if (i < 0) return
    const j = this.beamNext++ % BEAMS
    const x = this.cur[i * 3]
    const y = this.cur[i * 3 + 1]
    const z = this.cur[i * 3 + 2]
    const bottom = landingSpot(x, z, this.cells).y - 0.15
    ;(this.beamAttr.aB.array as Float32Array).set([x, y - 0.1, z], j * 3)
    ;(this.beamAttr.aB2.array as Float32Array).set([bottom, this.time + 0.05 * (j % 3), 0.25 * (this.scale[i] || 1)], j * 3)
    ;(this.beamAttr.aCol.array as Float32Array).set(ledRgb(this.bySlot[i] ?? {}).map((c) => c * 0.9), j * 3)
    for (const k in this.beamAttr) this.beamAttr[k].needsUpdate = true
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
      c[0] = this.cur[i * 3]
      c[1] = this.cur[i * 3 + 1]
      c[2] = this.cur[i * 3 + 2]
      const t = raySphere(o, d, c, 1.0 * DRONE_SIZE * (this.scale[i] || 1))
      if (t != null && (!best || t < best.t)) best = { name: a.name, t }
    }
    return best
  }

  /** Where a drone is now (for the camera), or null. */
  position(name: string): { x: number; y: number; z: number } | null {
    const i = this.slots.indexOf(name)
    return i < 0 ? null : { x: this.cur[i * 3], y: this.cur[i * 3 + 1], z: this.cur[i * 3 + 2] }
  }

  // ------------------------------------------------------------------ per frame
  /** Move, spin and fade every drone; place the name tags. No allocations. */
  update(dt: number, camera: any, w: number, h: number) {
    this.time += dt
    const t = this.time
    const calm = this.opts.calm
    const now = Date.now()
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
      const act = activity(a)
      const mo = motion(calm ? 0 : act, landed, this.mo)
      const fade = fadeOf(a, now)
      // Target: on the orbit ring (turning slowly), bobbing with activity; or set down on a column top.
      const s = i * 5
      const ang = this.spot[s + 3] + (calm ? 0 : t * orbitRate(this.spot[s + 2]))
      let tx = this.spot[s] + Math.cos(ang) * this.spot[s + 2]
      let tz = this.spot[s + 1] + Math.sin(ang) * this.spot[s + 2]
      let ty = this.spot[s + 4] + (calm ? 0 : Math.sin(t * mo.bobRate + i * 1.7) * mo.bobAmp)
      if (landed) {
        tx = this.land[i * 3]
        ty = this.land[i * 3 + 1]
        tz = this.land[i * 3 + 2]
      }
      const k = i * 3
      const rate = landed ? 0.45 : 1.2
      this.cur[k] = ease(this.cur[k], tx, rate, dt)
      this.cur[k + 1] = ease(this.cur[k + 1], ty, landed ? 0.35 : 1.0, dt)
      this.cur[k + 2] = ease(this.cur[k + 2], tz, rate, dt)
      this.alpha[i] = ease(this.alpha[i], fade, t - this.born[i] < 3 ? 1.2 : 0.8, dt)
      this.scale[i] = ease(this.scale[i], this.scaleTarget[i], 1, dt)
      for (let j = k; j < k + 3; j++) this.led[j] = ease(this.led[j], this.ledTarget[j], 2, dt)
      this.spinRate[i] = ease(this.spinRate[i], calm ? 0 : mo.spin, landed ? 0.5 : 2, dt)
      this.spin[i] = (this.spin[i] + this.spinRate[i] * dt) % (Math.PI * 200)
      if (this.alpha[i] < 0.004 && landed && fade === 0) continue
      const level = landed ? 0.35 : ledLevel(a.phase, t, calm)
      const yaw = ang + Math.PI / 4
      const sc = this.scale[i] * DRONE_SIZE
      // Written element by element: nothing is allocated per frame.
      const n3 = n * 3
      const n4 = n * 4
      P[n4] = this.cur[k]
      P[n4 + 1] = this.cur[k + 1]
      P[n4 + 2] = this.cur[k + 2]
      P[n4 + 3] = sc
      L[n4] = LR[n4] = yaw
      L[n4 + 1] = this.alpha[i]
      L[n4 + 2] = level
      LR[n4 + 1] = this.alpha[i] * 0.9
      LR[n4 + 2] = Math.min(1, this.spinRate[i] / 18)
      LR[n4 + 3] = this.spin[i]
      const tint = tintRgb(a)
      for (let j = 0; j < 3; j++) {
        Ti[n3 + j] = tint[j]
        Le[n3 + j] = this.led[k + j]
        GC[n3 + j] = this.led[k + j] * level
        G[n3 + j] = this.cur[k + j]
      }
      G[n3 + 1] -= 0.12 * sc
      // The glow is what reads from across the room: bigger than the drone itself.
      GA[n * 2] = (landed ? 1.4 : 3.4) * sc
      GA[n * 2 + 1] = this.alpha[i] * (landed ? 0.5 : 1)
      n++
    }
    for (const k of ['aP', 'aLook', 'aLookR', 'aTint', 'aLed']) this.attr[k].needsUpdate = true
    for (const k in this.glowAttr) this.glowAttr[k].needsUpdate = true
    this.hull.geometry.instanceCount = n
    this.rotors.geometry.instanceCount = n
    this.glow.geometry.setDrawRange(0, n)
    this.placeLabels(camera, w, h)
  }

  /** Name tags over the drones; where two would overlap, the live and nearer one wins. Hidden in privacy mode and,
   *  on a phone, for all but the picked drone. */
  private placeLabels(camera: any, w: number, h: number) {
    const privacy = this.opts.privacy()
    const sel = this.opts.selected()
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
        const show = visible && a && !privacy && (!this.opts.lite || a.name === sel) && this.alpha[i] > 0.05
        if (show) {
          this.v.set(this.cur[i * 3], this.cur[i * 3 + 1] + 0.55 * DRONE_SIZE * (this.scale[i] || 1), this.cur[i * 3 + 2]).project(camera)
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
            if (clear || a!.name === sel) {
              if (np < this.cap) {
                R[np * 4] = x0
                R[np * 4 + 1] = y0
                R[np * 4 + 2] = x1
                R[np * 4 + 3] = y
                np++
              }
              op = Math.min(1, this.alpha[i] * (isLanded(a!) ? 0.7 : 1))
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
