// Unit tests for the Front door panel helpers (node --test; Node strips the TypeScript types).
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { bars, countryName, flag, frontDoorUnavailable, share } from '../app/utils/frontDoor.ts'

test('flags and country names, including Cloudflare special codes', () => {
  assert.equal(flag('us'), '🇺🇸')
  assert.equal(flag('XX'), '🌐')
  assert.equal(flag('T1'), '🌐')
  assert.equal(flag(null), '🌐')
  assert.equal(countryName('DE'), 'Germany')
  assert.equal(countryName('T1'), 'Tor network')
  assert.equal(countryName('XX'), 'Unknown')
})

test('bars are relative to the largest row', () => {
  const out = bars([{ n: 50 }, { n: 25 }, { n: 0 }], (r) => r.n)
  assert.deepEqual(out.map((r) => r.width), [100, 50, 0])
  assert.deepEqual(bars([], (r: any) => r.n), [])
})

test('shares', () => {
  assert.equal(share(0.42), '42%')
  assert.equal(share(0.0421), '4.2%')
  assert.equal(share(0.00001), '<0.1%')
  assert.equal(share(0), '0%')
  assert.equal(share(null), '—')
})

test('the unavailable line names the missing permission', () => {
  assert.equal(frontDoorUnavailable({ available: false, needs: 'Analytics Read' }), 'Needs “Analytics Read” on the Cloudflare API token.')
  assert.match(frontDoorUnavailable({ available: false, limit: true, error: 'plan limit: x' }), /plan/)
  assert.match(frontDoorUnavailable(null), /no Cloudflare API token/)
})
