// Unit tests for the lock page's formatting (app/utils/lock.ts; node --test).
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { describeEvent, fmtDuration, fmtET, fmtRange, fmtRate, haltText, migrationState, settingsForm } from '../app/utils/lock.ts'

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
  assert.match(describeEvent({ t: '', kind: 'sealed', detail: 'until 2027-01-06T21:00:00Z' }), /^Next lock sealed, until .*Jan 6, 4:00:00 PM/)
})

test('settings in the form units', () => {
  assert.deepEqual(settingsForm({ period_s: 604800, session_s: 10800 }, false), { period: 7, periodUnit: 'days', session: 3, sessionUnit: 'hours' })
  assert.deepEqual(settingsForm({ period_s: 604800, session_s: 900 }, false), { period: 7, periodUnit: 'days', session: 15, sessionUnit: 'minutes' })
  assert.deepEqual(settingsForm({ period_s: 180, session_s: 60 }, true), { period: 3, periodUnit: 'minutes', session: 1, sessionUnit: 'minutes' })
})

test('move results read as counts', () => {
  assert.equal(describeEvent({ t: '', kind: 'migration_ended', detail: 'in files=4 bytes=11653078 skipped=0 conflicts=0 failed=0 ' }), 'Move in ended: 4 files, 11.7 MB, 0 skipped, 0 conflicts, 0 failed')
})

test('time remaining as a range in plain words', () => {
  assert.equal(fmtRange(2 * 86400 + 3600, 4 * 86400 - 3600), '2 to 4 days')
  assert.equal(fmtRange(5 * 3600, 8 * 3600), '5 to 8 hours')
  assert.equal(fmtRange(40 * 60, 55 * 60), '40 to 55 minutes')
  assert.equal(fmtRange(3 * 86400, 3 * 86400), 'about 3 days')
  assert.equal(fmtRange(undefined, 5), '')
})

test('speeds and stop reasons', () => {
  assert.equal(fmtRate(14.2e6), '14.2 MB/s')
  assert.equal(fmtRate(0), '–')
  assert.match(haltText('checksum_mismatch'), /original was kept/)
  assert.match(haltText('array_degraded'), /RAID/)
  assert.equal(haltText('something_new'), 'Stopped (something_new).')
  assert.match(describeEvent({ t: '', kind: 'migration_halted', detail: 'low_free_space' }), /STOPPED.*full/)
})

test('move states', () => {
  const m = { state: 'paused', paused_by: 'array_check' } as any
  assert.match(migrationState(m).title, /RAID array is being checked/)
  assert.equal(migrationState({ ...m, paused_by: 'you' }).title, 'Paused by you')
  assert.equal(migrationState({ state: 'stopped' } as any).tone, 'bad')
  assert.equal(migrationState({ state: 'done', locked: true } as any).title, 'Done, and locked')
})

test('a move stopped by a restart says so; a real pause stays a pause', () => {
  const ended = { t: '', kind: 'migration_ended', detail: 'in paused' }
  const restart = 'Move stopped for a restart (resumes by itself)'
  assert.equal(describeEvent(ended, { t: '', kind: 'boot', detail: 'setting_up' }), restart)
  assert.equal(describeEvent(ended, { t: '', kind: 'locked', detail: 'shutdown' }), restart)
  assert.equal(describeEvent({ t: '', kind: 'migration_ended', detail: 'shutdown' }), restart)
  assert.equal(describeEvent(ended, { t: '', kind: 'migration_paused' }), 'Move ended (paused)')
  // nothing after it yet: can't tell, so no claim either way
  assert.equal(describeEvent(ended), 'Move ended (paused)')
  // a finished move is never called a restart
  assert.equal(describeEvent({ t: '', kind: 'migration_ended', detail: 'in done' }, { t: '', kind: 'boot', detail: 'locked' }), 'Move ended (finished)')
})
