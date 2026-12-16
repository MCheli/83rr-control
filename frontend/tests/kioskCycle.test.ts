// Unit tests for the kiosk's mode cycle and the namespace alert panel (node --test; Node strips the TypeScript types).
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { DWELL_S, cycleSchedule, cycles, modeRound, parseCycle, slotAt, tick, type CycleClock } from '../app/utils/kioskCycle.ts'
import { alertLists, alertWhen } from '../app/utils/map3d.ts'

test('by default the kiosk stays in 3D, where colours are status and never change: nothing cycles', () => {
  const cfg = parseCycle({})
  assert.equal(cfg.enabled, true)
  assert.equal(cfg.dwellS, DWELL_S)
  assert.deepEqual(cfg.views, ['3d'])
  // The mode round itself is unchanged (the 2D rounds use it).
  const round = ['health', 'memory', 'health', 'cpu', 'health', 'network', 'health', 'restarts', 'health', 'deploy']
  assert.deepEqual(modeRound(cfg.modes), round)
  const s = cycleSchedule(cfg)
  assert.equal(s.length, 10)
  assert.deepEqual(s.map((x) => x.metric), Array(10).fill('health'))
  assert.deepEqual(s.map((x) => x.view), Array(10).fill('3d'))
  assert.equal(cycles(s), false)
  // Asking for other modes doesn't make 3D cycle either.
  assert.equal(cycles(cycleSchedule(parseCycle({ modes: 'cpu,memory', views: '3d' }))), false)
})

test('&views=3d,2d still adds a 2D round after each 3D round; only the 2D slots change colours', () => {
  const s = cycleSchedule(parseCycle({ views: '3d,2d' }))
  assert.equal(s.length, 20)
  assert.deepEqual(s.slice(0, 10).map((x) => x.view), Array(10).fill('3d'))
  assert.deepEqual(s.slice(0, 10).map((x) => x.metric), Array(10).fill('health'))
  assert.deepEqual(s.slice(10).map((x) => x.view), Array(10).fill('2d'))
  assert.deepEqual(s.slice(10).map((x) => x.metric), ['health', 'memory', 'health', 'cpu', 'health', 'network', 'health', 'restarts', 'health', 'deploy'])
  assert.equal(cycles(s), true)
})

test('URL parameters pick the modes, views and dwell; junk falls back to the defaults', () => {
  const cfg = parseCycle({ modes: 'health,cpu', views: '2d,3d', dwell: '30' })
  assert.deepEqual(cfg.modes, ['health', 'cpu'])
  assert.deepEqual(cfg.views, ['2d', '3d'])
  assert.equal(cfg.dwellS, 30)
  assert.deepEqual(cycleSchedule(cfg).map((x) => `${x.metric}/${x.view}`), ['health/2d', 'cpu/2d', 'health/3d', 'health/3d'])
  // Aliases, case, spaces, repeats and unknown words.
  assert.deepEqual(parseCycle({ modes: 'CPU, mem,since,cpu,bogus' }).modes, ['cpu', 'memory', 'deploy'])
  assert.deepEqual(parseCycle({ modes: 'bogus' }).modes.length, 6)
  assert.deepEqual(parseCycle({ views: '4d' }).views, ['3d'])
  // Vue Router hands repeated parameters over as arrays: the first one counts.
  assert.deepEqual(parseCycle({ views: ['3d', '2d'] }).views, ['3d'])
  // Dwell is clamped to 3..600 s; nonsense is the default.
  assert.equal(parseCycle({ dwell: '1' }).dwellS, 3)
  assert.equal(parseCycle({ dwell: '9999' }).dwellS, 600)
  for (const d of ['x', '-5', '0', '']) assert.equal(parseCycle({ dwell: d }).dwellS, DWELL_S, d)
})

test('without Health in the list the modes run in the order given; one mode alone does not interleave', () => {
  assert.deepEqual(modeRound(['cpu', 'memory']), ['cpu', 'memory'])
  assert.deepEqual(modeRound(['health']), ['health'])
  assert.deepEqual(modeRound(['memory', 'health']), ['health', 'memory'])
})

test('&cycle=0 turns it off; one view and one mode have nothing to cycle; no WebGL means 2D only', () => {
  assert.equal(parseCycle({ cycle: '0' }).enabled, false)
  assert.equal(parseCycle({ cycle: 'false' }).enabled, false)
  assert.equal(parseCycle({ cycle: '1' }).enabled, true)
  assert.equal(cycles(cycleSchedule(parseCycle({ modes: 'health', views: '3d' }))), false)
  assert.equal(cycles(cycleSchedule(parseCycle({ modes: 'health' }))), false) // 3D only by default
  assert.equal(cycles(cycleSchedule(parseCycle({ modes: 'health', views: '3d,2d' }))), true)
  assert.deepEqual(parseCycle({ views: '3d' }, false).views, ['2d'])
})

test('slots wrap around', () => {
  const s = cycleSchedule(parseCycle({ modes: 'health,cpu', views: '2d' }))
  assert.equal(slotAt(s, 0)?.metric, 'health')
  assert.equal(slotAt(s, 1)?.metric, 'cpu')
  assert.equal(slotAt(s, 2)?.metric, 'health')
  assert.equal(slotAt(s, 1001)?.metric, 'cpu')
  assert.equal(slotAt([], 3), null)
})

test('the clock moves on a slot per dwell and holds while paused (a tap, an open panel)', () => {
  let c: CycleClock = { step: 0, inSlot: 0 }
  for (let i = 0; i < 24; i++) c = tick(c, 1, false, 25)
  assert.deepEqual(c, { step: 0, inSlot: 24 })
  // Paused for a minute: same slot, same time in it.
  for (let i = 0; i < 60; i++) c = tick(c, 1, true, 25)
  assert.deepEqual(c, { step: 0, inSlot: 24 })
  c = tick(c, 1, false, 25)
  assert.deepEqual(c, { step: 1, inSlot: 0 })
  // Full screen starts at step -1 (what was on screen) and goes to slot 0 after one dwell.
  c = { step: -1, inSlot: 0 }
  for (let i = 0; i < 25; i++) c = tick(c, 1, false, 25)
  assert.equal(c.step, 0)
})

test('alert incidents land under the namespace they name, firing first, with the triage note', () => {
  const now = 1_765_300_000
  const namespaces = [
    { name: 'tallied', apps: ['tallied'], pods: [{ owner: 'Deployment/tallied-scheduler' }] },
    { name: 'grafana', apps: ['grafana'], pods: [] },
    { name: 'seafile', apps: [], pods: [] },
  ]
  const incidents = [
    { title: 'tallied-scheduler job failed', state: 'recovered', first_epoch: now - 7200, last_epoch: now - 3600, failures: 2, status: 'resolved',
      triage: { note: 'DB was still starting after the reboot' }, alerts: [{ epoch: now - 3600, recovery: true }, { epoch: now - 7200, recovery: false }] },
    { title: '🚨 [FIRING:1] Pod restarting Homelab alerts', state: 'firing', first_epoch: now - 600, last_epoch: now - 600, failures: 1, status: 'open',
      alerts: [{ epoch: now - 600, title: 'x', message: 'namespace=tallied pod tallied-abc', tags: ['grafana'] }] },
    { title: 'Seafile is down', state: 'firing', first_epoch: now - 90_000, last_epoch: now - 90_000, status: 'open', alerts: [] },
  ]
  const out = alertLists(incidents, namespaces, now - 86_400)
  assert.deepEqual(Object.keys(out), ['tallied'])
  assert.deepEqual(out.tallied.map((a) => a.state), ['firing', 'recovered'])
  assert.equal(out.tallied[0].title, 'Pod restarting') // Grafana's prefix and folder name go
  assert.equal(out.tallied[1].note, 'DB was still starting after the reboot')
  assert.equal(out.tallied[1].review, 'resolved')
  assert.equal(out.tallied[1].back, now - 3600)
  // The labelled Grafana alert does not count under "grafana" because of its source tag.
  assert.equal(out.grafana, undefined)
  assert.equal(alertWhen(out.tallied[0], now).word, 'FIRING')
  assert.match(alertWhen(out.tallied[0], now).when, /\(10 min ago\)$/)
  assert.match(alertWhen(out.tallied[1], now).when, / → .* · 2×$/)
})
