// Unit tests for the 3D view's rings and the Restarts colour (node --test; Node strips the TypeScript types).
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { DEPLOY_RING_S, countedRestarts, recentlyDeployed, ringKind } from '../app/utils/map3d.ts'

// As on Dec 9 2026: the node booted at 12:41:51, the map was read at 18:19.
const boot = { node_boot_at: '2026-12-09T12:41:51Z', boot_settle_seconds: 900 }
const at = (iso: string, nowIso = '2026-12-09T18:19:00Z') => ({
  deployed_at: iso,
  deploy_age_seconds: Math.round((Date.parse(nowIso) - Date.parse(iso)) / 1000),
})
const settled = { restarts: 1, boot_restart: true, restarting: false, health: 'ok', owner: 'Deployment/ntfy', ...at('2026-12-07T14:12:22Z') }

test('a healthy pod with no recent deploy has no ring, whatever restarted at the boot', () => {
  assert.equal(ringKind(settled, boot), null)
  assert.equal(ringKind({ ...settled, restarts: 3 }, boot), null)
  assert.equal(ringKind({ ...settled, restarts: 0, boot_restart: false }, boot), null)
  // An older API without the fields: no ring rather than a false alarm.
  assert.equal(ringKind({ restarts: 2 }, null), null)
})

test('a pod restarting now rings red, also when it was just deployed', () => {
  assert.equal(ringKind({ ...settled, restarts: 7, boot_restart: false, restarting: true }, boot), 'restarting')
  assert.equal(ringKind({ ...settled, restarting: true, ...at('2026-12-09T18:10:00Z') }, boot), 'restarting')
})

test('a workload rolled out in the last 30 minutes rings teal', () => {
  const fresh = { ...settled, restarts: 0, boot_restart: false, ...at('2026-12-09T17:52:22Z') }
  assert.equal(ringKind(fresh, boot), 'deployed')
  assert.equal(recentlyDeployed({ ...fresh, deploy_age_seconds: DEPLOY_RING_S + 1 }, boot), false)
  // Without boot data the age alone decides.
  assert.equal(recentlyDeployed(fresh, null), true)
})

test('pods the reboot recreated and finished Jobs are not deploys', () => {
  const recreated = at('2026-12-09T12:44:00Z', '2026-12-09T12:59:00Z') // inside the 15 min after the boot
  assert.equal(ringKind({ ...settled, ...recreated }, boot), null)
  const after = at('2026-12-09T12:58:00Z', '2026-12-09T13:10:00Z') // after the window: a real rollout
  assert.equal(ringKind({ ...settled, ...after }, boot), 'deployed')
  const job = { health: 'done', owner: 'Job/tasks-db-dump-29946330', ...at('2026-12-09T18:00:00Z') }
  assert.equal(ringKind(job, boot), null)
  // A boot time known but no deploy time to check it against: skipped.
  assert.equal(recentlyDeployed({ deploy_age_seconds: 60 }, boot), false)
})

test('the Restarts colour leaves out the restart a boot caused', () => {
  assert.equal(countedRestarts({ restarts: 1, boot_restart: true }), 0)
  assert.equal(countedRestarts({ restarts: 3, boot_restart: true }), 2)
  assert.equal(countedRestarts({ restarts: 0, boot_restart: true }), 0)
  assert.equal(countedRestarts({ restarts: 4, boot_restart: false }), 4)
  assert.equal(countedRestarts({}), 0)
})
