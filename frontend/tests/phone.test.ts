// Unit tests for the phone summary's pure helpers (node --test; Node strips the TypeScript types).
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { phoneIncidents, type Alert } from '../app/utils/alerts.ts'
import { deployTone, mergeDeploys } from '../app/utils/deploys.ts'

const NOW = Date.parse('2026-12-09T02:30:00Z')
const at = (hoursAgo: number) => NOW / 1000 - hoursAgo * 3600
let n = 0
function alert(title: string, hoursAgo: number, priority = 4, tags: string[] = []): Alert {
  const epoch = at(hoursAgo)
  return { id: `a${n++}`, title, epoch, time: new Date(epoch * 1000).toISOString(), priority, tags }
}

test('firing incidents come first, highest priority then newest, then recently resolved ones', () => {
  const list = [
    alert('cron job failed: backup', 3, 4),
    alert('cron job recovered: backup', 1, 3), // backup resolved 1 h ago
    alert('[FIRING:1] disk almost full', 5, 3),
    alert('cron job failed: sbom-scan', 2, 5),
    alert('cron job failed: offsite-backup', 0.5, 4),
    alert('cron job failed: low-noise', 1, 2), // under priority 3: never listed
    alert('cron job failed: ancient', 40, 5), // quiet for more than 24 h: dropped
  ]
  const out = phoneIncidents(list, NOW)
  assert.deepEqual(
    out.map((x) => [x.group.title, x.state]),
    [
      ['cron job failed: sbom-scan', 'open'],
      ['cron job failed: offsite-backup', 'open'],
      ['[FIRING:1] disk almost full', 'open'],
      ['cron job failed: backup', 'resolved'],
    ],
  )
})

test('the list is capped', () => {
  const list = Array.from({ length: 20 }, (_, i) => alert(`cron job failed: job-${i}`, i / 10))
  assert.equal(phoneIncidents(list, NOW, 8).length, 8)
})

test('deploys merge live and stored rows once, newest first, inside the window', () => {
  const live = [
    { app: 'tasks', revision: 'r2', deployed_at: '2026-12-09T01:00:00Z' },
    { app: 'cookbook', revision: 'r1', deployed_at: '2026-12-08T20:00:00Z' },
  ]
  const stored = [
    { app: 'tasks', revision: 'r2', deployed_at: '2026-12-09T01:00:00Z', result: 'Succeeded' },
    { app: 'tallied', revision: 'r9', deployed_at: '2026-12-08T22:00:00Z', result: 'Failed' },
    { app: 'old', revision: 'r0', deployed_at: '2026-11-01T00:00:00Z' },
  ]
  const out = mergeDeploys(live, stored, 7, NOW)
  assert.deepEqual(out.map((d) => d.app), ['tasks', 'tallied', 'cookbook'])
  assert.deepEqual(out.map(deployTone), ['ok', 'bad', 'ok'])
})
