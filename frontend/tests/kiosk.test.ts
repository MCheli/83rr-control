// Unit tests for the kiosk URL and the reboot-aware restart rings (node --test; Node strips the TypeScript types).
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { initialView, isKiosk } from '../utils/mapView.ts'
import { ringed } from '../utils/map3d.ts'

test('?kiosk=1 (or true) turns the kiosk page on, anything else leaves it off', () => {
  assert.equal(isKiosk('1'), true)
  assert.equal(isKiosk('true'), true)
  assert.equal(isKiosk(['1']), true)
  for (const v of [undefined, null, '', '0', 'yes', ['0']]) assert.equal(isKiosk(v), false, String(v))
})

test('the kiosk opens in 3D whatever this device remembered, and in 2D without WebGL', () => {
  assert.equal(initialView({ query: '3d', saved: '2d', webgl: true }), '3d')
  assert.equal(initialView({ query: '3d', saved: '3d', webgl: false }), '2d')
})

test('after a node boot only pods restarting now get a ring; the Restarts view rings every restart', () => {
  const booted = { restarts: 1, restarting: false } // restarted when the node booted, ready again
  const crashing = { restarts: 7, restarting: true }
  const never = { restarts: 0, restarting: false }
  assert.deepEqual([booted, crashing, never].map((p) => ringed(p, 'health')), [false, true, false])
  assert.deepEqual([booted, crashing, never].map((p) => ringed(p, 'memory')), [false, true, false])
  assert.deepEqual([booted, crashing, never].map((p) => ringed(p, 'restarts')), [true, true, false])
  // An older API without the field: no ring outside the Restarts view rather than a false alarm.
  assert.equal(ringed({ restarts: 2 }, 'health'), false)
})
