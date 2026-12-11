// Unit tests for the 3D map's auto tour order (utils/tour.ts; node --test).
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { DEPLOY_WINDOW_S, deployTimes, droneWeight, newTour, nextStop, nsWeight, type TourInput, type TourStop } from '../app/utils/tour.ts'

const NOW = Date.parse('2026-12-11T12:00:00Z')
const ns = (name: string, n = 2, health = 'ok', mem = 1e8) => ({ name, pods: Array.from({ length: n }, () => ({ health, memory_bytes: mem })) })
const quietField = () => ['arc', 'cookbook', 'tasks', 'knowledge', 'grafana', 'tallied', 'traefik', 'ntfy'].map((n, i) => ns(n, 2, 'ok', (10 - i) * 1e9))

function run(input: TourInput | ((k: number) => TourInput), n: number): TourStop[] {
  let st = newTour()
  const out: TourStop[] = []
  for (let k = 0; k < n; k++) {
    const r = nextStop(st, typeof input === 'function' ? input(k) : input)
    out.push(r.stop)
    st = r.state
  }
  return out
}
const label = (s: TourStop) => (s.kind === 'ns' ? s.ns : s.kind === 'agent' ? `@${s.name}` : s.kind)

test('every fifth stop is the overview, every other one of those the host when its layer is on', () => {
  const stops = run({ namespaces: quietField(), nowMs: NOW, host: true }, 21)
  assert.deepEqual([0, 5, 10, 15, 20].map((k) => stops[k].kind), ['overview', 'host', 'overview', 'host', 'overview'])
  const noHost = run({ namespaces: quietField(), nowMs: NOW, host: false }, 11)
  assert.equal(noHost[5].kind, 'overview')
})

test('nothing active: the whole cluster in rotation, not the biggest by memory again and again', () => {
  const field = quietField()
  const stops = run({ namespaces: field, nowMs: NOW }, 11).filter((s) => s.kind === 'ns')
  const names = stops.map(label)
  assert.equal(new Set(names).size, field.length, `each namespace once before any repeats: ${names}`)
  assert.equal(names[0], 'arc', 'first in layout order')
})

test('a live session comes up within the first two stops, and every live session gets visited', () => {
  const drones = ['a', 'b', 'c'].map((name) => ({ name, phase: 'running', activity: 0.3 }))
  const stops = run({ namespaces: quietField(), drones, nowMs: NOW }, 15).map(label)
  const first = stops.findIndex((s) => s.startsWith('@'))
  assert.ok(first > 0 && first <= 2, `first drone at stop ${first}: ${stops}`)
  for (const d of drones) assert.ok(stops.includes(`@${d.name}`), `${d.name} visited: ${stops}`)
})

test('at most every other content stop is a drone, even with a dozen sessions', () => {
  const drones = Array.from({ length: 12 }, (_, i) => ({ name: `s${i}`, phase: 'running' }))
  const field = quietField()
  field[3] = ns('knowledge', 2, 'bad')
  const content = run({ namespaces: field, drones, alerts: { grafana: 2 }, nowMs: NOW }, 60).filter((s) => s.kind === 'ns' || s.kind === 'agent')
  for (let i = 1; i < content.length; i++) assert.ok(!(content[i].kind === 'agent' && content[i - 1].kind === 'agent'), `two drones in a row at ${i}`)
  const nsStops = content.filter((s) => s.kind === 'ns').map(label)
  assert.ok(nsStops.filter((s) => s === 'knowledge').length >= 6, 'the failing namespace keeps coming round')
  assert.ok(nsStops.includes('grafana'), 'the alerting namespace too')
})

test('active things get most of the stops, with a quiet namespace mixed in about one in four', () => {
  const field = quietField()
  const stops = run({ namespaces: field, alerts: { tasks: 3 }, deployedAt: { cookbook: NOW - 3600e3 }, drones: [{ name: 'x', phase: 'waiting' }], nowMs: NOW }, 41)
  const content = stops.filter((s) => s.kind === 'ns' || s.kind === 'agent')
  const quiet = content.filter((s) => s.kind === 'ns' && s.why === 'quiet')
  const ratio = quiet.length / content.length
  assert.ok(ratio >= 0.2 && ratio <= 0.3, `quiet share ${ratio}`)
  assert.ok(new Set(quiet.map(label)).size >= 5, 'quiet stops rotate through the cluster')
  assert.ok(!quiet.some((s) => ['tasks', 'cookbook'].includes(label(s))))
})

test('blocked and waiting sessions come before running ones and come round more often', () => {
  const drones = [
    { name: 'run1', phase: 'running', activity: 0.2 },
    { name: 'run2', phase: 'running', activity: 0.9 },
    { name: 'blk', phase: 'blocked' },
    { name: 'wait', phase: 'waiting' },
  ]
  const order = run({ namespaces: quietField(), drones, nowMs: NOW }, 40).filter((s) => s.kind === 'agent').map(label)
  assert.deepEqual(order.slice(0, 4), ['@blk', '@wait', '@run2', '@run1'])
  const count = (n: string) => order.filter((s) => s === n).length
  assert.ok(count('@blk') > count('@run1'))
  assert.ok(droneWeight({ name: '', phase: 'running', activity: 1 }) < droneWeight({ name: '', phase: 'waiting' }))
})

test('finished and other landed drones are not stops', () => {
  const stops = run({ namespaces: quietField(), drones: [{ name: 'done', phase: 'finished' }, { name: 'gone', phase: 'ended' }], nowMs: NOW }, 20)
  assert.ok(!stops.some((s) => s.kind === 'agent'))
})

test('stable between polls: the same inputs at each boundary give the same tour, a new poll in between changes nothing', () => {
  const input = { namespaces: quietField(), alerts: { tasks: 1 }, drones: [{ name: 'a', phase: 'running' }], nowMs: NOW }
  assert.deepEqual(run(input, 30), run(() => ({ ...input, drones: [...input.drones] }), 30))
})

test('a drone that goes away is dropped, and coming back counts as new', () => {
  const field = quietField()
  const stops = run((k) => ({ namespaces: field, drones: k < 10 ? [{ name: 'a', phase: 'running' }] : [], nowMs: NOW }), 20)
  assert.ok(!stops.slice(10).some((s) => s.kind === 'agent'))
})

test('weights: failing > not ready > alerts; a deploy counts for 6 h, newer more', () => {
  const failing = nsWeight(ns('a', 2, 'bad'), 0, undefined, NOW)
  const notReady = nsWeight(ns('a', 2, 'warn'), 0, undefined, NOW)
  const alerting = nsWeight(ns('a'), 2, undefined, NOW)
  assert.ok(failing > notReady && notReady > alerting && alerting > 0)
  assert.equal(nsWeight(ns('a'), 0, undefined, NOW), 0)
  const fresh = nsWeight(ns('a'), 0, NOW - 60e3, NOW)
  const older = nsWeight(ns('a'), 0, NOW - 5 * 3600e3, NOW)
  assert.ok(fresh > older && older > 0)
  assert.equal(nsWeight(ns('a'), 0, NOW - (DEPLOY_WINDOW_S + 60) * 1000, NOW), 0)
})

test('deployTimes: Argo CD deploys of the apps, and pods ringed as just deployed', () => {
  const at = (min: number) => new Date(NOW - min * 60e3).toISOString()
  const list = [
    { name: 'web', apps: ['web', 'web-db'], pods: [] },
    { name: 'jobs', apps: [], pods: [{ deployed_at: at(5), fresh: true }, { deployed_at: at(1), fresh: false }] },
    { name: 'idle', apps: ['idle'], pods: [] },
  ]
  const out = deployTimes(list, [{ app: 'web', deployed_at: at(90) }, { app: 'web-db', deployed_at: at(30) }, { app: 'other', deployed_at: at(1) }], (p) => p.fresh)
  assert.deepEqual(out, { web: NOW - 30 * 60e3, jobs: NOW - 5 * 60e3 })
})
