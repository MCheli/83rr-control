// Unit tests for the 3D city's building details (node --test; Node strips the TypeScript types).
import { test } from 'node:test'
import assert from 'node:assert/strict'
import {
  ANTENNA_MAX,
  ANTENNA_MIN,
  STATUS_3D,
  STATUS_ORDER,
  antennaHeight,
  buildingStatus,
  cpuScale,
  crownLevel,
  logIndex,
  memoryScale,
  netOf,
  plaqueLines,
  podLogsOf,
  restartPips,
  statusCounts,
  tipKind,
  windowLevel,
} from '../app/utils/map3dCity.ts'
import { makeScale } from '../app/utils/honeycomb.ts'

test('status: one colour per status, from the API health word and the pod status', () => {
  assert.equal(buildingStatus({ health: 'ok', status: 'Running' }), 'healthy')
  assert.equal(buildingStatus({ health: 'bad', status: 'CrashLoopBackOff' }), 'failing')
  assert.equal(buildingStatus({ health: 'done', status: 'Succeeded' }), 'completed')
  // "warn" splits into starting and not ready.
  assert.equal(buildingStatus({ health: 'warn', phase: 'Pending', status: 'Pending' }), 'starting')
  assert.equal(buildingStatus({ health: 'warn', phase: 'Pending', status: 'ContainerCreating' }), 'starting')
  assert.equal(buildingStatus({ health: 'warn', phase: 'Running', status: 'PodInitializing' }), 'starting')
  assert.equal(buildingStatus({ health: 'warn', phase: 'Pending', status: 'Init:0/2' }), 'starting')
  assert.equal(buildingStatus({ health: 'warn', phase: 'Running', status: 'Running', age_seconds: 40 }), 'starting')
  assert.equal(
    buildingStatus({ health: 'warn', phase: 'Running', status: 'Running', age_seconds: 4000, containers: [{ state: 'waiting', reason: 'ContainerCreating' }] }),
    'starting',
  )
  assert.equal(buildingStatus({ health: 'warn', phase: 'Running', status: 'Running', age_seconds: 4000 }), 'notready')
  assert.equal(buildingStatus({ health: 'warn', phase: 'Running', status: 'Terminating', age_seconds: 10 }), 'notready')
  assert.equal(buildingStatus({ health: 'warn', phase: 'Unknown', status: 'Unknown' }), 'notready')
  // Every status has its own colour, and the legend lists all five.
  assert.equal(new Set(Object.values(STATUS_3D).map((s) => s.color)).size, 5)
  assert.deepEqual(STATUS_ORDER, ['healthy', 'starting', 'notready', 'failing', 'completed'])
})

test('status counts list every status, zeros included', () => {
  const c = statusCounts([{ health: 'ok' }, { health: 'ok' }, { health: 'bad' }, { health: 'warn', status: 'Pending', phase: 'Pending' }])
  assert.deepEqual(c, { healthy: 2, starting: 1, notready: 0, failing: 1, completed: 0 })
})

test('windows: none without CPU, a few for any, more for more (log scale)', () => {
  const s = makeScale([0.001, 0.01, 0.1, 1], 'cpu')
  assert.equal(windowLevel(null, s), 0)
  assert.equal(windowLevel(0, s), 0)
  const lo = windowLevel(0.001, s)
  const mid = windowLevel(0.03, s)
  const hi = windowLevel(1, s)
  assert.ok(lo > 0 && lo < mid && mid < hi && hi <= 1, `${lo} ${mid} ${hi}`)
})

test('windows scale from 1 millicore to the busiest pod or 1 core: an idle pod stays nearly dark', () => {
  const s = cpuScale([{ cpu_cores: 0.0001 }, { cpu_cores: 0.004 }, { cpu_cores: null }])
  assert.deepEqual([s.lo, s.hi], [0.001, 1])
  assert.ok(windowLevel(0.0005, s) < 0.06)
  assert.ok(windowLevel(0.004, s) < 0.3)
  assert.equal(cpuScale([{ cpu_cores: 3 }]).hi, 3)
  assert.ok(Math.abs(windowLevel(1, s) - 0.95) < 1e-9)
  assert.ok(windowLevel(0.003, s) < 0.15 && windowLevel(0.3, s) > 0.5)
})

test('memory scale takes in limits, so a scaffold never runs off the top', () => {
  const s = memoryScale([{ memory_bytes: 1e7, memory_limit_bytes: 1e9 }, { memory_bytes: 1e8 }])
  assert.equal(s.lo, 1e7)
  assert.equal(s.hi, 1e9)
})

test('restart pips: one tier each up to 5, then a spire; the node boot restart does not count', () => {
  assert.deepEqual(restartPips({ restarts: 0 }), { tiers: 0, spire: false })
  assert.deepEqual(restartPips({ restarts: 1, boot_restart: true }), { tiers: 0, spire: false })
  assert.deepEqual(restartPips({ restarts: 3 }), { tiers: 3, spire: false })
  assert.deepEqual(restartPips({ restarts: 5 }), { tiers: 5, spire: false })
  assert.deepEqual(restartPips({ restarts: 40 }), { tiers: 5, spire: true })
})

test('antenna: a stub for a quiet pod, taller for chattier ones, capped', () => {
  assert.equal(antennaHeight(0), ANTENNA_MIN)
  assert.ok(antennaHeight(1) > ANTENNA_MIN)
  assert.ok(antennaHeight(100) > antennaHeight(10))
  assert.equal(antennaHeight(1e9), ANTENNA_MAX)
  assert.equal(tipKind({ lines: 0, warnings: 0, errors: 0 }), 'off')
  assert.equal(tipKind({ lines: 9, warnings: 0, errors: 0 }), 'normal')
  assert.equal(tipKind({ lines: 9, warnings: 2, errors: 0 }), 'warn')
  assert.equal(tipKind({ lines: 9, warnings: 2, errors: 1 }), 'error')
})

test('crown: network on a log scale; host-network pods (node-wide numbers) stay dark', () => {
  const s = makeScale([10, 1e6], 'network')
  assert.equal(netOf({ net_rx_bytes_per_s: 5, net_tx_bytes_per_s: 5 }), 10)
  assert.equal(netOf({ net_rx_bytes_per_s: 5e5, host_network: true }), null)
  assert.equal(netOf({}), null)
  assert.equal(crownLevel(null, s), 0)
  assert.equal(crownLevel(1e6, s), 1)
  assert.ok(crownLevel(1000, s) > 0 && crownLevel(1000, s) < 1)
})

test('log counts index by namespace/pod; an unmeasured answer is no data, not zeros', () => {
  const idx = logIndex({ measured: true, pods: [{ namespace: 'a', pod: 'p', lines: 30, warnings: 1, errors: 0, lines_per_min: 2 }, { bogus: 1 }] })
  assert.equal(idx?.size, 1)
  assert.deepEqual(idx?.get('a/p'), { lines: 30, warnings: 1, errors: 0, lines_per_min: 2 })
  assert.equal(logIndex({ measured: false, pods: [] }), null)
  assert.equal(logIndex(null), null)
})

test('plaque numbers', () => {
  const fmt = { cores: (v: number) => `${v}c`, bytes: (v: number) => `${v}B` }
  assert.deepEqual(
    plaqueLines({ cpu_cores: 0.5, memory_bytes: 10, memory_limit_bytes: 20, restarts: 2, boot_restart: true }, { lines: 1, warnings: 0, errors: 0, lines_per_min: 2.34 }, fmt),
    [
      ['CPU', '0.5c'],
      ['MEM', '10B / 20B'],
      ['RST', '1'],
      ['LOG', '2.3/min'],
    ],
  )
  assert.deepEqual(plaqueLines({ restarts: 0 }, null, fmt).map((x) => x[1]), ['—', '—', '0', '—'])
})

test('a pod that logged nothing in the window shows 0/min, not "no data"', () => {
  const idx = logIndex({ measured: true, pods: [{ namespace: 'a', pod: 'p', lines: 3, warnings: 0, errors: 0, lines_per_min: 0.2 }] })
  assert.equal(podLogsOf(idx, 'a', 'p')?.lines, 3)
  assert.deepEqual(podLogsOf(idx, 'a', 'quiet'), { lines: 0, warnings: 0, errors: 0, lines_per_min: 0 })
  assert.equal(podLogsOf(null, 'a', 'p'), null)
  const fmt = { cores: String, bytes: String }
  assert.equal(plaqueLines({ restarts: 0 }, podLogsOf(idx, 'a', 'quiet'), fmt)[3][1], '0.0/min')
})
