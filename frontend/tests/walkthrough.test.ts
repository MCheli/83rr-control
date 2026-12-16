// Unit tests for the 3D map's walkthrough route and timing (utils/walkthrough.ts; node --test).
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { worldLayout } from '../app/utils/map3d.ts'
import { DWELL_S, OVERVIEW_S, serpentine, timeAt, walkAt, walkPlan, walkRoute } from '../app/utils/walkthrough.ts'

const field = (sizes: number[]) =>
  worldLayout(sizes.map((n, k) => ({ name: `ns${k}`, pods: Array.from({ length: n }, (_, j) => ({ uid: `ns${k}-${j}` })) })))

test('every building exactly once, a namespace at a time', () => {
  const w = field([9, 7, 5, 4, 3, 3, 2, 2, 2, 1, 1, 1, 1, 1])
  const stops = walkRoute(w.clusters)
  const all = w.clusters.flatMap((c) => c.cells.map((q) => q.pod.uid))
  assert.equal(stops.length, all.length)
  assert.deepEqual(new Set(stops.map((s) => s.uid)), new Set(all))
  // A namespace's buildings come together: the namespace changes exactly (number of namespaces - 1) times.
  let changes = 0
  for (let i = 1; i < stops.length; i++) if (stops[i].ns !== stops[i - 1].ns) changes++
  assert.equal(changes, w.clusters.length - 1)
})

test('serpentine: rows alternate direction, so no glide crosses the whole field', () => {
  // Three rows of three at x = 0, 10, 20.
  const rows = [0, 1, 2].flatMap((r) => [0, 10, 20].map((x) => ({ x, z: r * 10, name: `${r}-${x}` })))
  assert.deepEqual(serpentine(rows).map((c) => c.name), ['0-0', '0-10', '0-20', '1-20', '1-10', '1-0', '2-0', '2-10', '2-20'])
  const w = field([9, 7, 5, 4, 3, 3, 2, 2, 2, 1, 1, 1, 1, 1, 6, 4, 3, 2, 2, 1, 1, 1])
  const stops = walkRoute(w.clusters)
  let longest = 0
  for (let i = 1; i < stops.length; i++) longest = Math.max(longest, Math.hypot(stops[i].x - stops[i - 1].x, stops[i].z - stops[i - 1].z))
  assert.ok(longest < w.width * 0.6, `longest hop ${longest.toFixed(1)} of a ${w.width.toFixed(1)} wide field`)
})

test('inside a namespace each step goes to a neighbouring building', () => {
  const w = field([19])
  const stops = walkRoute(w.clusters)
  let far = 0
  for (let i = 1; i < stops.length; i++) if (Math.hypot(stops[i].x - stops[i - 1].x, stops[i].z - stops[i - 1].z) > 1.8) far++
  // Greedy nearest-next on a 19-cell hexagon: nearly every step is to an adjacent cell (√3 apart).
  assert.ok(far <= 3, `${far} non-adjacent steps`)
})

test('timing: glide, linger, and an overview at the end of each lap', () => {
  const w = field([3, 2, 1])
  const plan = walkPlan(walkRoute(w.clusters))
  assert.equal(plan.segs.length, 7)
  assert.equal(plan.segs.at(-1)!.i, -1)
  assert.equal(plan.segs.at(-1)!.dwell, OVERVIEW_S)
  // While lingering at stop 2 the camera is on it and it is the nearest building.
  const s2 = plan.segs[2]
  const p = walkAt(plan, s2.start + s2.travel + DWELL_S / 2)!
  assert.equal(p.i, 2)
  assert.equal(p.near, 2)
  assert.equal(p.arrive, 1)
  assert.ok(Math.abs(p.x - plan.stops[2].x) < 1e-9 && Math.abs(p.z - plan.stops[2].z) < 1e-9)
  // Early in the glide to stop 3 the nearest is still stop 2.
  assert.equal(walkAt(plan, plan.segs[3].start + 0.1)!.near, 2)
  // Laps repeat; the overview is risen at the end and gone once at the first building.
  const end = walkAt(plan, plan.lapS - 0.5)!
  assert.equal(end.i, -1)
  assert.equal(end.overview, 1)
  assert.equal(walkAt(plan, plan.lapS + plan.segs[0].travel + 0.1)!.overview, 0)
  assert.equal(walkAt(plan, plan.lapS + 0.01)!.i, 0)
})

test('the walk position never jumps: small steps in time are small steps in space', () => {
  const w = field([6, 4, 3, 2, 1, 1])
  const plan = walkPlan(walkRoute(w.clusters))
  let prev = walkAt(plan, 0)!
  for (let t = 0.05; t < plan.lapS * 2; t += 0.05) {
    const p = walkAt(plan, t)!
    assert.ok(Math.hypot(p.x - prev.x, p.z - prev.z) < 1.5, `jump at t=${t.toFixed(2)}`)
    prev = p
  }
})

test('after a rebuild the walk carries on at the same building', () => {
  const w = field([4, 3, 2])
  const plan = walkPlan(walkRoute(w.clusters))
  const uid = plan.stops[5].uid
  const t = timeAt(plan, uid)!
  assert.equal(walkAt(plan, t + 0.1)!.near, 5)
  assert.equal(timeAt(plan, 'gone'), null)
  assert.equal(walkAt(walkPlan([]), 3), null)
})
