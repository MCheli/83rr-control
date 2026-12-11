// Unit tests for the incident/triage helpers (node --test; Node strips the TypeScript types).
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { dispatchMark, needsNote, phoneTriage, recentHighIncidents, splitIncidents, stateLabel, type Incident } from '../app/utils/incidents.ts'

const NOW = Date.parse('2026-12-09T12:00:00Z')
const at = (hoursAgo: number) => NOW / 1000 - hoursAgo * 3600

function inc(id: string, hoursAgo: number, over: Partial<Incident> = {}): Incident {
  const status = over.status ?? 'open'
  const reviewed = status === 'resolved' || status === 'ignored'
  return {
    id,
    title: id,
    source: 'cron',
    first_at: '',
    last_at: new Date(at(hoursAgo) * 1000).toISOString(),
    first_epoch: at(hoursAgo),
    last_epoch: at(hoursAgo),
    count: 1,
    max_priority: 4,
    state: 'firing',
    recovered: false,
    status,
    triage: reviewed ? { incident_id: id, status, set_by: 'mark@example.com', set_at: new Date(NOW - hoursAgo * 1000).toISOString(), note: 'checked' } : null,
    reviewed,
    needs_review: false,
    attention: !reviewed,
    refired_after_review: false,
    review_label: '',
    alerts: [],
    ...over,
  }
}

test('reviewed incidents never count as needing attention', () => {
  const list = [inc('a', 1), inc('b', 2, { status: 'resolved' }), inc('c', 3, { status: 'investigating' }), inc('d', 4, { status: 'ignored' })]
  const { attention, reviewed } = splitIncidents(list)
  assert.deepEqual(attention.map((i) => i.id), ['a', 'c'])
  assert.deepEqual(reviewed.map((i) => i.id), ['b', 'd'])
})

test('phone list: still firing first, then by priority and age; low priority and old ones left out', () => {
  const list = [
    inc('recovered-high', 1, { recovered: true, state: 'recovered', needs_review: true, max_priority: 5 }),
    inc('firing-default', 2, { max_priority: 3 }),
    inc('firing-urgent', 5, { max_priority: 5 }),
    inc('low', 1, { max_priority: 2 }),
    inc('old', 100),
    inc('done', 1, { status: 'resolved' }),
  ]
  const out = phoneTriage(list, NOW)
  assert.deepEqual(out.open.map((i) => i.id), ['firing-urgent', 'firing-default', 'recovered-high'])
  assert.deepEqual(out.reviewed.map((i) => i.id), ['done'])
  assert.equal(out.more, 0)
})

test('phone reviewed list: newest incident first, capped, with the total', () => {
  // Reviewed in one batch (same review time), so the incident's own age decides the order.
  const list = Array.from({ length: 10 }, (_, n) => inc(`r${n}`, 10 - n, { status: 'ignored' }))
  for (const i of list) i.triage!.set_at = '2026-12-09T12:00:00Z'
  const out = phoneTriage(list, NOW, 8)
  assert.deepEqual(out.reviewed.slice(0, 2).map((i) => i.id), ['r9', 'r8'])
  assert.equal(out.reviewed.length, 8)
  assert.equal(out.reviewedTotal, 10)
})

test('phone list is capped and says how many more', () => {
  const list = Array.from({ length: 12 }, (_, n) => inc(`i${n}`, n / 10))
  const out = phoneTriage(list, NOW, 8)
  assert.equal(out.open.length, 8)
  assert.equal(out.more, 4)
})

test('status pill counts only unreviewed high-priority incidents still firing in the last hour', () => {
  const list = [
    inc('hot', 0.2),
    inc('hot-but-ignored', 0.2, { status: 'ignored' }),
    inc('recovered', 0.2, { recovered: true, state: 'recovered' }),
    inc('stale', 3),
    inc('default', 0.1, { max_priority: 3 }),
  ]
  assert.deepEqual(recentHighIncidents(list, NOW).map((i) => i.id), ['hot'])
})

test('labels and note rule', () => {
  assert.equal(stateLabel(inc('x', 1, { recovered: true, state: 'recovered' })), 'auto-recovered')
  assert.equal(stateLabel(inc('x', 30, { state: 'quiet' })), 'no recovery seen')
  assert.equal(needsNote('resolved'), true)
  assert.equal(needsNote('investigating'), false)
})

test('dispatch mark: sent, would send (dry run), held, none', () => {
  assert.equal(dispatchMark(inc('x', 1)), null)
  assert.equal(dispatchMark(inc('x', 1, { dispatch: null })), null)
  const sent = dispatchMark(inc('x', 1, { dispatch: { state: 'sent', mode: 'live', at: '2026-12-11 12:31:05 EST', session_url: 'https://claude.ai/code/session_1' } }))
  assert.equal(sent?.label, 'Sent to Claude')
  assert.equal(sent?.href, 'https://claude.ai/code/session_1')
  const dry = dispatchMark(inc('x', 1, { dispatch: { state: 'would_send', mode: 'dry' } }))
  assert.equal(dry?.label, 'Would send')
  assert.match(dry!.title, /Dry run/)
  assert.equal(dispatchMark(inc('x', 1, { dispatch: { state: 'held', mode: 'live', reason: 'cap reached: 4 fires in the last hour' } }))?.label, 'Held for Claude')
})
