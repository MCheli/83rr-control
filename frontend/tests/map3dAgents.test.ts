// Unit tests for the 3D map's agents layer (utils/map3dAgents.ts; node --test).
import { test } from 'node:test'
import assert from 'node:assert/strict'
import {
  AGENT_CAP,
  AGENT_CAP_LITE,
  BEAM_LIFE,
  BEAM_MAX,
  BOB_MAX,
  CELL_R,
  CLEARANCE,
  DRONE_BELOW,
  DRONE_REACH,
  DRONE_SIZE,
  HUB_Y,
  LED_LANDED,
  PAD_PITCH,
  PAD_SCALE,
  PHASE_RGB,
  activity,
  agentFacts,
  agentScale,
  assignSlots,
  beamEvery,
  beamFoot,
  busiestApp,
  clearY,
  droneReach,
  hoverSpots,
  hoverY,
  isLanded,
  ledLevel,
  ledRgb,
  motion,
  padLayout,
  padOrder,
  raySphere,
  tintRgb,
  toolBursts,
  topWithin,
  type Agent,
  type Columns,
} from '../app/utils/map3dAgents.ts'

const NOW = Date.parse('2026-12-11T12:00:00Z')
const iso = (minAgo: number) => new Date(NOW - minAgo * 60_000).toISOString()
const agent = (o: Partial<Agent>): Agent => ({ name: 'a', phase: 'running', place: 'mac-mini', repo: 'tasks', app: 'tasks', model: 'opus', started_at: iso(5), ...o })

test('caps', () => {
  assert.equal(AGENT_CAP, 48)
  assert.equal(AGENT_CAP_LITE, 16)
})

test('size follows tokens on a log scale, 0.7..1.4, 1 without them', () => {
  assert.equal(agentScale(undefined), 1)
  assert.equal(agentScale(null), 1)
  assert.equal(agentScale(0), 0.7)
  assert.equal(agentScale(5_000), 0.7)
  assert.ok(Math.abs(agentScale(1e6) - 1.05) < 1e-9)
  assert.ok(Math.abs(agentScale(1e8) - 1.4) < 1e-9)
  assert.ok(Math.abs(agentScale(1e12) - 1.4) < 1e-9)
  assert.ok(agentScale(2e6) > agentScale(1e6))
})

test('activity: recent tools when there, else running steady and waiting slow; landed 0', () => {
  assert.equal(activity(agent({})), 0.6)
  assert.equal(activity(agent({ phase: 'waiting' })), 0.15)
  assert.equal(activity(agent({ recent_tools: ['Bash', 'Edit', 'Read', 'Bash'] })), 0.5)
  assert.equal(activity(agent({ recent_tools: 20 })), 1)
  assert.equal(activity(agent({ recent_tools: [] })), 0.15)
  assert.equal(activity(agent({ phase: 'finished', recent_tools: ['Bash'] })), 0)
  // Tool calls a minute from the backend: 8 or more is flat out, 4 half; a blocked session idles.
  assert.equal(activity(agent({ recent_tools: 4 })), 0.5)
  assert.equal(activity(agent({ recent_tools: 0 })), 0.15)
  assert.equal(activity(agent({ phase: 'blocked', recent_tools: 9 })), 0.05)
  assert.ok(!isLanded({ phase: 'blocked' }) && isLanded({ phase: 'resolved' }))
  assert.ok(ledLevel('blocked', 0.4) !== ledLevel('blocked', 1.2), 'blocked blinks')
  assert.deepEqual(ledRgb({ phase: 'blocked' }), PHASE_RGB.blocked)
  const m = motion(1, false)
  assert.ok(m.spin > motion(0.2, false).spin && m.bobAmp > 0)
  assert.deepEqual(motion(1, true), { spin: 0, bobAmp: 0, bobRate: 0 })
})

test('colours: LED by phase, tint by place, unknowns fall back', () => {
  assert.deepEqual(ledRgb({ phase: 'waiting' }), PHASE_RGB.waiting)
  assert.deepEqual(ledRgb({ phase: 'other' }), PHASE_RGB.running)
  assert.notDeepEqual(tintRgb({ place: 'k3s' }), tintRgb({ place: 'local' }))
  assert.deepEqual(tintRgb({ place: 'mars' }), tintRgb({ place: 'mac-mini' }))
  assert.ok(ledLevel('waiting', 0.7) !== ledLevel('waiting', 2.1), 'waiting blinks')
  assert.equal(ledLevel('waiting', 0.7, true), 1, 'not with calm motion')
  assert.ok(ledLevel('running', 0.3) === 1 && ledLevel('running', 1.8) < 1, 'running blinks gently')
})

test('the LED blinks by phase: running gently, waiting slowly, blocked quicker; landed dim and steady', () => {
  const range = (phase: string, period: number) => {
    let lo = 1
    let hi = 0
    let flips = 0
    let prev = ledLevel(phase, 0) > 0.6
    for (let t = 0; t < period * 4; t += 0.01) {
      const v = ledLevel(phase, t)
      lo = Math.min(lo, v)
      hi = Math.max(hi, v)
      const on = v > 0.6
      if (on !== prev) flips++
      prev = on
    }
    return { lo, hi, flips }
  }
  const run = range('running', 2.4)
  const wait = range('waiting', 3.1)
  const blk = range('blocked', 1.1)
  assert.ok(run.hi === 1 && run.lo >= 0.5, 'running never goes dark')
  assert.ok(wait.hi === 1 && wait.lo < 0.2 && blk.lo < 0.2, 'waiting and blocked go nearly off')
  // Over the same 10 s, blocked blinks more often than running, running more than waiting.
  const per10 = (phase: string) => range(phase, 2.5).flips
  assert.ok(per10('blocked') > per10('running') && per10('running') > per10('waiting'))
  for (const p of ['finished', 'resolved', 'stopped', 'ended']) {
    assert.equal(ledLevel(p, 0.3), LED_LANDED)
    assert.equal(ledLevel(p, 1.7), LED_LANDED)
  }
  assert.equal(ledLevel('blocked', 0.7, true), 1, 'steady with calm motion')
  assert.equal(ledLevel('finished', 0.7, true), LED_LANDED)
})

test('hover spots: over the app, evenly round one ring; no app -> the hub', () => {
  const anchors = new Map([
    ['tasks', { x: 10, z: -4, radius: 3 }],
    ['cookbook', { x: -8, z: 6, radius: 2 }],
  ])
  const list = [agent({ name: 'a' }), agent({ name: 'b' }), agent({ name: 'c' }), agent({ name: 'd', app: 'cookbook' }), agent({ name: 'e', app: null }), agent({ name: 'f', app: 'not-on-map' })]
  const s = hoverSpots(list, anchors, { x: 0, z: 1 })
  for (const k of [0, 1, 2]) {
    assert.equal(s[k].cx, 10)
    assert.equal(s[k].app, 'tasks')
  }
  assert.equal(s[0].r, s[1].r)
  const gap = (s[1].angle - s[0].angle + 4 * Math.PI) % (2 * Math.PI)
  assert.ok(Math.abs(gap - (2 * Math.PI) / 3) < 1e-9, 'spaced evenly')
  assert.equal(s[3].cx, -8)
  for (const k of [4, 5]) {
    assert.equal(s[k].app, null)
    assert.equal(s[k].cx, 0)
    assert.equal(s[k].cz, 1)
  }
  // A crowd widens its ring so drones don't touch (2.4 units of arc each at least).
  const many = hoverSpots(Array.from({ length: 12 }, (_, i) => agent({ name: `n${i}` })), anchors, { x: 0, z: 0 })
  assert.ok((2 * Math.PI * many[0].r) / 12 >= 2.4 - 1e-9)
})

// A small field: the app's columns round (0, 0), a taller neighbour's at x = 4..5, far columns at x = 30.
function field(): Columns & { h: Float32Array; hTarget: Float32Array } {
  const x = [0, 1.7, -1.7, 0.85, -0.85, 4, 5, 30]
  const z = [0, 0, 0, 1.5, -1.5, 0, 1.5, 0]
  const h = Float32Array.from([2, 1, 1.5, 2.2, 0.5, 5, 4, 6])
  return { n: x.length, x, z, h, hTarget: Float32Array.from(h) }
}

/** The lowest point of a drone centred at y (bobbing down its most) minus the tallest column under any part of it. */
function gapUnder(x: number, y: number, z: number, scale: number, cols: Columns): number {
  let top = -Infinity
  for (let i = 0; i < cols.n; i++) {
    // Any part of the hexagon within the drone's span (rotor rims included).
    if (Math.hypot(cols.x[i] - x, cols.z[i] - z) <= DRONE_REACH * DRONE_SIZE * scale + CELL_R) top = Math.max(top, cols.h[i], cols.hTarget?.[i] ?? 0)
  }
  return top === -Infinity ? Infinity : y - BOB_MAX - DRONE_BELOW * DRONE_SIZE * scale - top
}

test('clearance: a drone hovers CLEARANCE above every column anywhere under its orbit, at the live heights', () => {
  const cols = field()
  const anchors = new Map([['tasks', { x: 0, z: 0, radius: 2.5 }]])
  const crowd = Array.from({ length: 5 }, (_, i) => agent({ name: `d${i}` }))
  const spots = hoverSpots(crowd, anchors, { x: 0, z: 0 })
  const check = (label: string) => {
    for (const scale of [0.7, 1, 1.4]) {
      const sp = spots[0]
      const y = hoverY(sp.cx, sp.cz, sp.r, true, scale, cols)
      // Round the whole orbit, every 2 degrees: never closer than CLEARANCE (rotors, body and bob included).
      for (let a = 0; a < Math.PI * 2; a += Math.PI / 90) {
        const g = gapUnder(sp.cx + Math.cos(a) * sp.r, y, sp.cz + Math.sin(a) * sp.r, scale, cols)
        assert.ok(g >= CLEARANCE - 1e-6, `${label}: ${g} under scale ${scale} at ${a.toFixed(2)}`)
      }
    }
  }
  check('as laid out')
  // The ring is wide enough to pass over the taller neighbour: that column counts, not just the app's own.
  const y0 = hoverY(spots[0].cx, spots[0].cz, spots[0].r, true, 1, cols)
  assert.ok(y0 >= 5 + CLEARANCE, 'over the neighbour at 5')
  // Heights change after the layout (a refresh in place): the app's column grows to the tallest there is.
  cols.hTarget[0] = 6
  check('after a column grows (target)')
  assert.ok(hoverY(spots[0].cx, spots[0].cz, spots[0].r, true, 1, cols) > y0, 'it rises with it')
  // ...and while it is still easing up (drawn height behind the target), and once it got there.
  cols.h[0] = 3.5
  check('while it grows')
  cols.h[0] = 6
  check('grown')
  // Shrinking lets it come down again, still clear.
  cols.h.fill(0.3)
  cols.hTarget.fill(0.3)
  check('everything short')
  assert.ok(Math.abs(hoverY(spots[0].cx, spots[0].cz, spots[0].r, true, 1, cols) - clearY(0.3, 1)) < 1e-6)
})

test('clearance: the rule itself, the hub, and nothing near', () => {
  const cols = field()
  // clearY: the lowest point, bobbing down its most, is CLEARANCE above the top.
  for (const sc of [0.6, 1, 1.4]) assert.ok(Math.abs(clearY(4, sc) - BOB_MAX - DRONE_BELOW * DRONE_SIZE * sc - 4 - CLEARANCE) < 1e-9)
  // topWithin counts a column whose hexagon edge comes within reach, not only its centre.
  assert.equal(topWithin(30 + 1.0 + CELL_R - 0.01, 0, 1.0, cols), 6)
  assert.equal(topWithin(30 + 1.0 + CELL_R + 0.01, 0, 1.0, cols), 0)
  assert.equal(topWithin(0, 0, 1, null), 0)
  // The hub flies at least HUB_Y, higher if a column under it needs it (HUB_Y alone was the old rule).
  assert.equal(hoverY(100, 100, 2, false, 1, cols), HUB_Y)
  const tall: Columns = { n: 1, x: [0], z: [0], h: [9] }
  assert.ok(hoverY(0, 0, 2, false, 1.4, tall) >= 9 + CLEARANCE)
  // The tallest column (HEIGHT_MAX 6) under the biggest drone still leaves the hub's drones clear.
  assert.ok(HUB_Y >= clearY(6, 1.4))
  assert.ok(droneReach(1.4) > droneReach(1) && Math.abs(droneReach(1) - DRONE_REACH * DRONE_SIZE) < 1e-9)
})

test('beams: every 2-6 s while making tool calls, busier more often; none otherwise; a few at once at most', () => {
  assert.equal(beamEvery(agent({ recent_tools: 1 })), 6)
  assert.equal(beamEvery(agent({ recent_tools: 8 })), 2)
  assert.equal(beamEvery(agent({ recent_tools: 40 })), 2)
  assert.ok(beamEvery(agent({ recent_tools: 4 }))! < 6 && beamEvery(agent({ recent_tools: 4 }))! > 2)
  assert.equal(beamEvery(agent({ recent_tools: ['Bash', 'Edit'] })), 6 - 4 / 7)
  assert.equal(beamEvery(agent({ recent_tools: 0 })), null)
  assert.equal(beamEvery(agent({})), null, 'no numbers yet: only on tool-call bursts')
  assert.equal(beamEvery(agent({ phase: 'waiting', recent_tools: 5 })), null)
  assert.equal(beamEvery(agent({ phase: 'blocked', recent_tools: 5 })), null)
  assert.equal(beamEvery(agent({ phase: 'finished', recent_tools: 5 })), null)
  assert.ok(BEAM_LIFE >= 2 && BEAM_LIFE <= 3 && BEAM_MAX <= 8)
  // Where it lands: the app's nearest column top (cluster 0 here), else the nearest column, else the slab.
  const cols = field()
  const cluster = [0, 0, 0, 0, 0, 1, 1, 2]
  const out = { x: 0, y: 0, z: 0 }
  assert.deepEqual(beamFoot(4.2, 0, 0, cols, cluster, out), { x: 1.7, y: 1, z: 0 })
  assert.deepEqual(beamFoot(4.2, 0, -1, cols, cluster, out), { x: 4, y: 5, z: 0 })
  assert.deepEqual(beamFoot(15, 15, -1, cols, cluster, out), { x: 15, y: 0, z: 15 })
})

test('landing pad: beside the slab, out of the honeycomb, spots in reading order from the front corner', () => {
  const slab = { x1: 20, z1: 14 }
  const pad = padLayout(slab)
  assert.equal(pad.spots.length, 24)
  assert.equal(padLayout(slab, true).spots.length, 18)
  assert.ok(pad.x0 > slab.x1, 'outside the slab: never over a namespace or column')
  assert.equal(pad.z1, slab.z1, 'flush with its front')
  // Spot 0 at the front, nearest the slab; then along the row, then the next row back.
  assert.ok(pad.spots[0].z > pad.spots[pad.cols].z && pad.spots[0].x < pad.spots[1].x)
  assert.equal(pad.spots[1].z, pad.spots[0].z)
  for (const p of pad.spots) assert.ok(p.x > pad.x0 && p.x < pad.x1 && p.z > pad.z0 && p.z < pad.z1)
  // Landed drones fit their spots without touching.
  assert.ok(2 * droneReach(PAD_SCALE) < PAD_PITCH)
  // The pad's landed drones are clear of any column of a honeycomb inside the slab (its margin is 2.6).
  const edge: Columns = { n: 1, x: [slab.x1 - 2.6], z: [pad.spots[0].z], h: [6] }
  for (const p of pad.spots) assert.equal(topWithin(p.x, p.z, droneReach(PAD_SCALE), edge), 0)
})

test('landing pad order: in the order they finished, a new one takes the next spot; full: the oldest are +N', () => {
  const list = [
    agent({ name: 'live' }),
    agent({ name: 'old', phase: 'finished', last_at: iso(300) }),
    agent({ name: 'new', phase: 'stopped', last_at: iso(1) }),
    agent({ name: 'mid', phase: 'resolved', started_at: iso(60) }),
    agent({ name: 'gone', phase: 'ended', last_at: iso(30) }),
  ]
  const all = padOrder(list, 24)
  assert.deepEqual([...all.spot.entries()], [
    ['old', 0],
    ['mid', 1],
    ['gone', 2],
    ['new', 3],
  ])
  assert.equal(all.extra, 0)
  assert.ok(!all.spot.has('live'))
  // One more finishes: the others keep their spots.
  const more = padOrder([...list, agent({ name: 'newer', phase: 'finished', last_at: iso(0) })], 24)
  for (const [k, v] of all.spot) assert.equal(more.spot.get(k), v)
  assert.equal(more.spot.get('newer'), 4)
  // A full pad shows the newest; the oldest only count.
  const o = padOrder(list, 3)
  assert.deepEqual([...o.spot.entries()], [
    ['mid', 0],
    ['gone', 1],
    ['new', 2],
  ])
  assert.equal(o.landed, 4)
  assert.equal(o.extra, 1)
})

test('beams fire when tool calls go up, not on first sight', () => {
  const prev = new Map([
    ['a', 3],
    ['b', 5],
  ])
  assert.deepEqual(toolBursts(prev, [agent({ name: 'a', tool_calls: 4 }), agent({ name: 'b', tool_calls: 5 }), agent({ name: 'c', tool_calls: 9 }), agent({ name: 'd' })]), ['a'])
})

test('slots: names keep their slot, gone ones free it, new ones fill holes, never over the cap', () => {
  let s = assignSlots([null, null, null], ['a', 'b'])
  assert.deepEqual(s, ['a', 'b', null])
  s = assignSlots(s, ['b', 'c', 'd'])
  assert.deepEqual(s, ['c', 'b', 'd'])
  s = assignSlots(s, ['b', 'e', 'f', 'g'])
  assert.deepEqual(s, ['e', 'b', 'f'])
})

test('the busiest app has the most live drones', () => {
  const list = [agent({ app: 'tasks' }), agent({ app: 'cookbook' }), agent({ app: 'cookbook', phase: 'waiting' }), agent({ app: 'knowledge', phase: 'finished' }), agent({ app: null })]
  assert.equal(busiestApp(list), 'cookbook')
  assert.equal(busiestApp(list, (a) => a !== 'cookbook'), 'tasks')
  assert.equal(busiestApp([agent({ phase: 'ended' })]), null)
})

test('picking: a ray through a drone hits it', () => {
  assert.ok(Math.abs(raySphere([0, 0, -10], [0, 0, 1], [0, 0, 0], 1)! - 9) < 1e-9)
  assert.equal(raySphere([0, 0, -10], [0, 0, 1], [3, 0, 0], 1), null)
  assert.equal(raySphere([0, 0, 10], [0, 0, 1], [0, 0, 0], 1), null, 'behind')
})

test('info panel facts leave out what is missing', () => {
  const f = agentFacts(agent({ tool_calls: 1234, tokens: 5_000_000, last_at: iso(1), denied: 1 }), (x) => `ago(${x.slice(11, 16)})`)
  const m = Object.fromEntries(f)
  assert.equal(m.Phase, 'Running')
  assert.equal(m['Runs on'], 'Mac mini')
  assert.equal(m.Model, 'Opus')
  assert.equal(m['Tool calls'], '1,234')
  assert.equal(m.Tokens, '5,000,000')
  assert.equal(m['Refused · failed'], '1 · 0')
  const bare = Object.fromEntries(agentFacts(agent({ app: null, repo: '83rr-poweredge', model: 'other' }), () => 'x'))
  assert.equal(bare.App, 'none (infrastructure)')
  assert.ok(!('Model' in bare) && !('Tool calls' in bare) && !('Last activity' in bare))
})
