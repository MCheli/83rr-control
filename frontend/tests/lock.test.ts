// Unit tests for the lock page's formatting (app/utils/lock.ts; node --test).
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { describeEvent, fmtDuration, fmtET, settingsForm } from '../app/utils/lock.ts'

test('times are New York time', () => {
  assert.equal(fmtET('2027-01-06T21:00:00Z'), 'Wed, Jan 6, 4:00:00 PM')
  assert.equal(fmtET('2027-07-06T21:00:00Z'), 'Tue, Jul 6, 5:00:00 PM')
  assert.equal(fmtET(null), '–')
})

test('durations', () => {
  assert.equal(fmtDuration(3 * 3600e3, true), '3 hours')
  assert.equal(fmtDuration(15 * 60e3, true), '15 minutes')
  assert.equal(fmtDuration(7 * 86400e3 + 3600e3 + 60e3), '7d 1h 01m')
  assert.equal(fmtDuration(65e3), '1m 05s')
  assert.equal(fmtDuration(-5), '0m 00s')
})

test('events read as plain words, never more than the service sent', () => {
  assert.equal(describeEvent({ t: '', kind: 'locked', detail: 'timer' }), 'Locked (session time up)')
  assert.equal(describeEvent({ t: '', kind: 'start_refused', detail: 'too_early' }), 'Start refused (too early)')
  assert.match(describeEvent({ t: '', kind: 'sealed', detail: 'until 2027-01-06T21:00:00Z' }), /Jan 6, 4:00:00 PM/)
})

test('settings in the form units', () => {
  assert.deepEqual(settingsForm({ period_s: 604800, session_s: 10800 }, false), { period: 7, periodUnit: 'days', session: 3, sessionUnit: 'hours' })
  assert.deepEqual(settingsForm({ period_s: 604800, session_s: 900 }, false), { period: 7, periodUnit: 'days', session: 15, sessionUnit: 'minutes' })
  assert.deepEqual(settingsForm({ period_s: 180, session_s: 60 }, true), { period: 3, periodUnit: 'minutes', session: 1, sessionUnit: 'minutes' })
})

test('move results read as counts', () => {
  assert.equal(describeEvent({ t: '', kind: 'migration_ended', detail: 'in files=4 bytes=11653078 skipped=0 conflicts=0 failed=0 ' }), 'Move in ended: 4 files, 11.7 MB, 0 skipped, 0 conflicts, 0 failed')
})
