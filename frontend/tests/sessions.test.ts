// The Sessions section (utils/sessions.ts) against a synthetic fixture shaped like session-dispatch's
// status API (tests/fixtures/sessions-state.json: made-up names and values only). Its `areas` and
// `problems` are what the server adds (backend/app/session_checks.py; backend/tests/test_issues.py).
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import {
  checkMatrix,
  checkOutcome,
  checkScore,
  filterEvents,
  filterSessions,
  followupText,
  isK3s,
  latestRun,
  needsAttention,
  phaseBadge,
  problems,
  runOutcome,
  sessionFacts,
  sessionPhase,
  sessionRows,
  sessionsHeadline,
  sessionsLoginHref,
  sessionsPath,
  verdict,
  type SessionsState,
} from '../app/utils/sessions.ts'

const S: SessionsState = JSON.parse(readFileSync(new URL('./fixtures/sessions-state.json', import.meta.url), 'utf8'))

test('signed out: no path, so the section fetches nothing; the sign-in link comes back here', () => {
  assert.equal(sessionsPath(false), null)
  assert.equal(sessionsPath(false, 'demo-working-1211'), null)
  assert.equal(sessionsLoginHref('/sessions/checks'), '/auth/login?next=%2Fsessions%2Fchecks')
  assert.equal(sessionsLoginHref(''), '/auth/login?next=%2Fsessions')
})

test('signed in: the overview and a checked session name', () => {
  assert.equal(sessionsPath(true), '/api/sessions')
  assert.equal(sessionsPath(true, 'demo-working-1211'), '/api/sessions/demo-working-1211')
  assert.equal(sessionsPath(true, '../etc'), null)
  assert.equal(sessionsPath(true, 'Bad Name'), null)
})

test('sessions: live first, then newest first', () => {
  const names = sessionRows(S).map((r) => r.name)
  // live, then blocked ones that need someone, then newest first (a resolved blocked session sorts by time)
  assert.deepEqual(names, ['demo-working-1211', 'demo-blocked-1211', 'demo-done-1211', 'perm-check-20261211-110000', 'demo-resolved-1210', 'demo-old-1210', 'demo-stopped-1210'])
  assert.deepEqual(sessionRows(null), [])
})

test('state words and badges', () => {
  assert.equal(sessionPhase({ state: 'working' }), 'running')
  assert.equal(sessionPhase({ state: 'blocked' }), 'blocked')
  assert.equal(sessionPhase({ state: 'blocked', followup: { item: 1, status: 'open' } }), 'blocked')
  assert.equal(sessionPhase({ state: 'blocked', followup: { item: 1, status: 'done' } }), 'resolved')
  assert.equal(sessionPhase({ state: 'waiting' }), 'waiting')
  assert.deepEqual(phaseBadge({ state: 'blocked' }), { label: 'Blocked', tone: 'bad', live: false })
  assert.deepEqual(phaseBadge({ state: 'blocked', followup: { item: 1, status: 'done' } }), { label: 'Resolved', tone: 'muted', live: false })
  assert.equal(sessionPhase({ state: 'done' }), 'finished')
  assert.equal(sessionPhase({ state: 'gone' }), 'ended')
  assert.equal(sessionPhase({}), 'unknown')
  assert.deepEqual(phaseBadge({ state: 'working' }), { label: 'Running', tone: 'accent', live: true })
  assert.equal(phaseBadge({ state: 'weird' }).label, 'weird')
})

test('filters and search', () => {
  const rows = sessionRows(S)
  assert.equal(filterSessions(rows, 'running', '').length, 1)
  assert.equal(filterSessions(rows, 'waiting', '').length, 0)
  assert.deepEqual(filterSessions(rows, 'blocked', '').map((r) => r.name), ['demo-blocked-1211'])
  assert.equal(filterSessions(rows, 'finished', '').length, 4)
  assert.equal(filterSessions(rows, 'checks', '').length, 1)
  assert.deepEqual(filterSessions(rows, 'all', 'demo-api').map((r) => r.name), ['demo-working-1211'])
  assert.deepEqual(filterSessions(rows, 'all', 'T-0001').map((r) => r.name), ['demo-working-1211'])
})

test('k3s sessions: tagged, filtered and described next to the Mac ones', () => {
  const pod = { name: 'demo-pod-1211', where: 'k3s', backend: 'local', job: 'agent-demo-pod-1211-1', state: 'running', workdir: 'k3s:/work/workspace/demo-app', at: '2026-12-11T12:00:00+00:00' }
  const s: SessionsState = structuredClone(S)
  s.cache!.bus_sessions.result.session_bus.push(pod)
  const rows = sessionRows(s)
  assert.equal(rows[0].name, 'demo-pod-1211')
  assert.ok(isK3s(rows[0]) && !isK3s(rows[1]))
  assert.deepEqual(filterSessions(rows, 'k3s', '').map((r) => r.name), ['demo-pod-1211'])
  assert.deepEqual(filterSessions(rows, 'all', 'k3s').map((r) => r.name), ['demo-pod-1211'])
  const facts = Object.fromEntries(sessionFacts(pod, null, { stamp: (x) => x, ago: (x) => x }).facts)
  assert.equal(facts['Runs on'], 'k3s (local model, Job agent-demo-pod-1211-1)')
  assert.equal(facts.Repo, 'demo-app')
})

test("what's broken: problems and the headline", () => {
  const p = problems(S)
  assert.deepEqual(p.map((x) => [x.key, x.level]), [['claude_health', 'warn'], ['permissions', 'fail']])
  assert.deepEqual(sessionsHeadline(S), { level: 'fail', text: '2 problems: Mac mini self-check, Permission check' })
  assert.equal(p[1].banner, 'Broken')
  assert.equal(p[1].name, 'Permission check')
  const ok: SessionsState = { ...S, verdicts: { dispatcher: { level: 'ok', text: '' } }, problems: [] }
  assert.deepEqual(sessionsHeadline(ok), { level: 'ok', text: 'All working · 1 session running' })
  assert.equal(sessionsHeadline(null).text, 'Loading…')
  assert.equal(verdict(S, 'nope').level, 'unknown')
})

test('permission checks: latest, score, outcomes, history grid', () => {
  const run = latestRun(S)!
  assert.equal(run.name, 'perm-check-20261211-110000')
  assert.deepEqual(checkScore(run), { passed: 1, total: 2 })
  assert.deepEqual(run.results!.map((c) => checkOutcome(c).word), ['passed', 'refused'])
  assert.deepEqual(checkOutcome({ id: 'x', what: '', allowed: true, exit: 1, result: '', ok: false }), { word: 'failed', tone: 'warn' })
  assert.deepEqual(checkOutcome({ id: 'x', what: '', allowed: null, exit: null, result: '', ok: false }), { word: 'not run', tone: 'muted' })
  assert.deepEqual(S.canary!.runs.map((r) => runOutcome(r).word), ['some failed', 'failed', 'all passed'])
  // Order comes from start times, whatever order the API lists them in.
  const reversed: SessionsState = { ...S, canary: { ...S.canary!, runs: S.canary!.runs.slice().reverse() } }
  assert.equal(latestRun(reversed)!.id, 3)
  assert.deepEqual(checkMatrix(reversed).runs.map((r) => r.id), [3, 1])
  const m = checkMatrix(S)
  assert.deepEqual(m.runs.map((r) => r.id), [3, 1]) // the run without results has no column
  assert.deepEqual(m.rows.map((r) => [r.id, r.cells.map((c) => c.word)]), [['lan-https', ['passed', 'passed']], ['pnpm', ['refused', 'passed']]])
})

test('one session: facts merged from the row, status and detail; activity filters', () => {
  const detail = {
    status: { state: 'working' },
    detail: {
      transcript: {
        first_at: '2026-12-11T11:53:00+00:00',
        last_at: '2026-12-11T11:57:00+00:00',
        model: 'claude-model',
        tokens: { input: 1200, output: 300 },
        tool_counts: { Bash: 2, Read: 1 },
        denied: 1,
        errors: 0,
        events: [
          { kind: 'said', text: 'Starting.' },
          { kind: 'tool', tool: 'Bash', outcome: 'ok' },
          { kind: 'tool', tool: 'Bash', outcome: 'denied' },
          { kind: 'tool', tool: 'Read', outcome: 'error' },
        ],
      },
      git: [{ folder: '/x', branch: 'demo/branch', changes: [] }],
    },
  }
  const row = sessionRows(S)[0]
  const f = sessionFacts(row, detail, { stamp: () => 'T', ago: () => 'A' })
  const facts = Object.fromEntries(f.facts)
  assert.equal(facts.Repo, 'demo-api')
  assert.equal(facts.Branch, 'demo/branch')
  assert.equal(facts['Tool calls'], '3')
  assert.equal(facts['Refused by permissions'], '1')
  assert.equal(facts.Model, 'opus · claude-model')
  assert.equal(facts['Task id'], 't-0001')
  assert.equal(f.took, 240)
  const ev = detail.detail.transcript.events
  assert.equal(filterEvents(ev, 'tools').length, 3)
  assert.equal(filterEvents(ev, 'problems').length, 2)
  assert.equal(filterEvents(ev, 'said').length, 1)
  // Before the detail arrives the list row alone still gives the basics.
  assert.equal(Object.fromEntries(sessionFacts(row, null, { stamp: () => 'T', ago: () => 'A' }).facts).Repo, 'demo-api')
})

test('blocked sessions: not running, counted as needing someone until their follow-up is done', () => {
  const rows = sessionRows(S)
  assert.deepEqual(rows.filter(needsAttention).map((r) => r.name), ['demo-blocked-1211'])
  assert.equal(rows.filter((r) => sessionPhase(r) === 'running').length, 1)
  const byName = Object.fromEntries(rows.map((r) => [r.name, r]))
  assert.equal(followupText(byName['demo-blocked-1211']), 'Tasks #901, open')
  assert.equal(followupText(byName['demo-resolved-1210']), 'Tasks #900, done: Superseded by demo-done-1211')
  assert.equal(followupText({ state: 'blocked' }), 'No follow-up filed yet')
  assert.equal(followupText({ state: 'working', followup: { item: 3, status: 'open' } }), '')
  assert.equal(followupText({ state: 'blocked', followup: { item: 4, status: 'in_progress' } }), 'Tasks #4, in progress')
})
