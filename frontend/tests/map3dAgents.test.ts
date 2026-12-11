// Unit tests for the 3D map's agents layer (utils/map3dAgents.ts; node --test).
import { test } from 'node:test'
import assert from 'node:assert/strict'
import {
  AGENT_CAP,
  AGENT_CAP_LITE,
  FADE_S,
  HOVER_ABOVE,
  HUB_Y,
  PHASE_RGB,
  activity,
  agentFacts,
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
  raySphere,
  tintRgb,
  toolBursts,
  type Agent,
} from '../utils/map3dAgents.ts'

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
  assert.equal(ledLevel('running', 1.3), 1)
})

test('landed drones fade out over 15 minutes from their last activity', () => {
  assert.equal(fadeOf(agent({}), NOW), 1)
  assert.ok(isLanded({ phase: 'ended' }) && isLanded({ phase: 'stopped' }) && !isLanded({ phase: 'waiting' }))
  assert.equal(fadeOf(agent({ phase: 'finished', last_at: iso(0) }), NOW), 1)
  assert.ok(Math.abs(fadeOf(agent({ phase: 'finished', last_at: iso(7.5) }), NOW) - 0.5) < 1e-9)
  assert.equal(fadeOf(agent({ phase: 'stopped', started_at: iso(FADE_S / 60 + 1) }), NOW), 0)
})

test('hover spots: over the app, above its tallest column, evenly round one ring; no app -> the hub', () => {
  const anchors = new Map([
    ['tasks', { x: 10, z: -4, radius: 3, top: 4 }],
    ['cookbook', { x: -8, z: 6, radius: 2, top: 2 }],
  ])
  const list = [agent({ name: 'a' }), agent({ name: 'b' }), agent({ name: 'c' }), agent({ name: 'd', app: 'cookbook' }), agent({ name: 'e', app: null }), agent({ name: 'f', app: 'not-on-map' })]
  const s = hoverSpots(list, anchors, { x: 0, z: 1 })
  for (const k of [0, 1, 2]) {
    assert.equal(s[k].cx, 10)
    assert.equal(s[k].y, 4 + HOVER_ABOVE)
    assert.equal(s[k].app, 'tasks')
  }
  assert.equal(s[0].r, s[1].r)
  const gap = (s[1].angle - s[0].angle + 4 * Math.PI) % (2 * Math.PI)
  assert.ok(Math.abs(gap - (2 * Math.PI) / 3) < 1e-9, 'spaced evenly')
  assert.equal(s[3].cx, -8)
  assert.equal(s[3].y, 2 + HOVER_ABOVE)
  for (const k of [4, 5]) {
    assert.equal(s[k].app, null)
    assert.equal(s[k].cx, 0)
    assert.equal(s[k].cz, 1)
    assert.equal(s[k].y, HUB_Y)
  }
  // A crowd widens its ring so drones don't touch (2.4 units of arc each at least).
  const many = hoverSpots(Array.from({ length: 12 }, (_, i) => agent({ name: `n${i}` })), anchors, { x: 0, z: 0 })
  assert.ok((2 * Math.PI * many[0].r) / 12 >= 2.4 - 1e-9)
})

test('landing: the nearest column top, else the slab', () => {
  const cells = [
    { x: 0, z: 0, h: 3 },
    { x: 2, z: 0, h: 1 },
  ]
  assert.deepEqual(landingSpot(1.8, 0.3, cells), { x: 2, y: 1.15, z: 0 })
  assert.deepEqual(landingSpot(40, 40, cells), { x: 40, y: 0.15, z: 40 })
  assert.deepEqual(landingSpot(1, 1, []), { x: 1, y: 0.15, z: 1 })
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
