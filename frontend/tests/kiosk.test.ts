// Unit tests for the kiosk URL and view (node --test; Node strips the TypeScript types). Rings: tests/rings.test.ts.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { initialView, isKiosk } from '../app/utils/mapView.ts'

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
