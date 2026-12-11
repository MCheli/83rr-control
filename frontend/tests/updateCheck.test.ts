// Unit tests for the new-build check (node --test; Node strips the TypeScript types).
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { buildIdFrom, createUpdateCheck, UPDATE_GUARD_KEY, UPDATE_MIN_GAP_MS, type UpdateEnv } from '../app/utils/updateCheck.ts'

const OLD = '313a02cc-2cac-46ae-8d07-a2fc5e5eeed9'
const NEW = '9f0e1d2c-3b4a-4596-8778-695a4b3c2d1e'

function fakeEnv(over: Partial<UpdateEnv> & { live?: string | null } = {}) {
  const store = new Map<string, string>()
  const state = { t: 1_000_000, reloads: 0, fetches: 0, pending: false, live: over.live === undefined ? NEW : over.live, safe: true, visible: true }
  const env: UpdateEnv = {
    latest: async () => {
      state.fetches++
      return state.live
    },
    safe: () => state.safe,
    visible: () => state.visible,
    reload: () => state.reloads++,
    now: () => state.t,
    storage: { getItem: (k) => store.get(k) ?? null, setItem: (k, v) => void store.set(k, v) },
    onPending: (p) => (state.pending = p),
    ...over,
  }
  return { env, state, store }
}

const res = (status: number, type = 'application/json', redirected = false) => ({ ok: status >= 200 && status < 300, status, redirected, headers: { get: (n: string) => (n === 'content-type' ? type : null) } })

test('a newer build reloads at once when nothing is in progress', async () => {
  const { env, state } = fakeEnv()
  await createUpdateCheck(OLD, env).check()
  assert.equal(state.reloads, 1)
  assert.equal(state.pending, false)
})

test('the same build does nothing', async () => {
  const { env, state } = fakeEnv({ live: OLD })
  await createUpdateCheck(OLD, env).check()
  assert.equal(state.reloads, 0)
  assert.equal(state.pending, false)
})

test('errors and unrecognisable answers do nothing', async () => {
  for (const latest of [async () => null, async () => Promise.reject(new Error('offline'))]) {
    const { env, state } = fakeEnv({ latest })
    await createUpdateCheck(OLD, env).check()
    assert.equal(state.reloads, 0)
    assert.equal(state.pending, false)
  }
})

test('with a sheet open it shows the banner, then reloads at the next safe moment', async () => {
  const { env, state } = fakeEnv()
  state.safe = false
  const u = createUpdateCheck(OLD, env)
  await u.check()
  assert.equal(state.reloads, 0)
  assert.equal(state.pending, true)
  assert.equal(u.pending(), NEW)
  await u.check() // still busy: no reload, and no new fetch is needed
  assert.equal(state.reloads, 0)
  assert.equal(state.fetches, 1)
  state.safe = true
  state.t += 1000 // pending reloads aren't throttled
  await u.check()
  assert.equal(state.reloads, 1)
})

test('hidden pages never check', async () => {
  const { env, state } = fakeEnv()
  state.visible = false
  await createUpdateCheck(OLD, env).check()
  assert.equal(state.fetches, 0)
})

test('at most one fetch per 30 s', async () => {
  const { env, state } = fakeEnv({ live: OLD })
  const u = createUpdateCheck(OLD, env)
  await u.check()
  await u.check()
  state.t += UPDATE_MIN_GAP_MS - 1
  await u.check()
  assert.equal(state.fetches, 1)
  state.t += 1
  await u.check()
  assert.equal(state.fetches, 2)
})

test('never reloads twice for the same build within 60 s (stale HTML loop guard)', async () => {
  const first = fakeEnv()
  await createUpdateCheck(OLD, first.env).check()
  assert.equal(first.state.reloads, 1)
  assert.equal(JSON.parse(first.store.get(UPDATE_GUARD_KEY)!).id, NEW)

  // The reload came back with the old build again (a cache served old HTML): banner, no loop.
  const second = fakeEnv({ storage: first.env.storage, now: () => first.state.t + 10_000 })
  await createUpdateCheck(OLD, second.env).check()
  assert.equal(second.state.reloads, 0)
  assert.equal(second.state.pending, true)

  // A minute later it may try again.
  const third = fakeEnv({ storage: first.env.storage, now: () => first.state.t + 61_000 })
  await createUpdateCheck(OLD, third.env).check()
  assert.equal(third.state.reloads, 1)
})

test('no sessionStorage still works', async () => {
  const { env, state } = fakeEnv({ storage: null })
  await createUpdateCheck(OLD, env).check()
  assert.equal(state.reloads, 1)
})

test('only a 200 JSON manifest with a build id counts', () => {
  assert.equal(buildIdFrom(res(200), { id: NEW, timestamp: 1 }), NEW)
  assert.equal(buildIdFrom(res(304), { id: NEW }), null)
  assert.equal(buildIdFrom(res(404), { id: NEW }), null)
  assert.equal(buildIdFrom(res(500), null), null)
  assert.equal(buildIdFrom(res(200, 'text/html'), null), null) // a sign-in page
  assert.equal(buildIdFrom(res(200, 'application/json', true), { id: NEW }), null) // redirected
  assert.equal(buildIdFrom(res(200), {}), null)
  assert.equal(buildIdFrom(res(200), { id: 42 }), null)
  assert.equal(buildIdFrom(res(200), { id: '<script>' }), null)
})
