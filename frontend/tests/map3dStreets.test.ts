// Unit tests for the 3D map's Tron streets (utils/map3dStreets.ts; node --test).
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { slabLayout } from '../app/utils/map3dHost.ts'
import type { Vec3 } from '../app/utils/map3dNetwork.ts'
import { PATH_POINTS, STREET_Y, alleyX, laneOf, pathLengths, streetGrid, streetPath } from '../app/utils/map3dStreets.ts'

// Two rows of namespaces, the way the packer lays them out: row 0 at z -6..-2, row 1 at z 2..6, gaps between.
const block = (name: string, x0: number, x1: number, z0: number, z1: number) => {
  const cells = []
  for (let x = x0 + 1.12; x <= x1 - 1.12 + 1e-9; x += 1.5) for (let z = z0 + 1.12; z <= z1 - 1.12 + 1e-9; z += 1.5) cells.push({ x, z })
  const cx = cells.reduce((a, c) => a + c.x, 0) / cells.length
  const cz = cells.reduce((a, c) => a + c.z, 0) / cells.length
  return { ns: { name }, x: cx, z: cz, cells }
}
const CLUSTERS = [
  block('a', -14, -6, -6, -2),
  block('b', -4.4, 4, -6, -2.5),
  block('c', 5.6, 14, -6, -2),
  block('d', -10, 0, 2, 6),
  block('edge', 1.6, 10, 2, 6),
]
const slab = slabLayout(28, 12)
const grid = streetGrid(CLUSTERS, slab)

const inside = (p: Vec3, c: (typeof CLUSTERS)[number]) => {
  const xs = c.cells.map((q) => q.x)
  const zs = c.cells.map((q) => q.z)
  return p[0] > Math.min(...xs) - 0.9 && p[0] < Math.max(...xs) + 0.9 && p[2] > Math.min(...zs) - 0.9 && p[2] < Math.max(...zs) + 0.9
}
/** Every leg of a path is axis-aligned (x, y or z only), and no leg's middle runs through a namespace. */
function manhattan(p: Vec3[], ends: string[]) {
  for (let i = 1; i < p.length; i++) {
    const moved = [0, 1, 2].filter((k) => Math.abs(p[i][k] - p[i - 1][k]) > 1e-6)
    assert.ok(moved.length <= 1, `leg ${i} is a right-angle leg: ${JSON.stringify([p[i - 1], p[i]])}`)
    for (let k = 0.1; k < 0.9; k += 0.1) {
      const m: Vec3 = [p[i - 1][0] + (p[i][0] - p[i - 1][0]) * k, 0, p[i - 1][2] + (p[i][2] - p[i - 1][2]) * k]
      for (const c of CLUSTERS) if (!ends.includes(c.ns.name)) assert.ok(!inside(m, c), `leg ${i} crosses ${c.ns.name}`)
    }
  }
}

test('a path to a LAN pad in front goes round the CPU and the memory, not through them', () => {
  for (const [h0, h1] of slab.hw) {
    const p = streetPath(grid, 'd', { lan: [(h0 + h1) / 2, slab.z1 + 1.6] }, laneOf('route', 0))!
    // The leg that crosses the front bay (front street -> slab edge) stays outside the element's x range.
    const front = grid.streets[grid.streets.length - 1]
    for (let i = 1; i < p.length; i++)
      if (p[i][1] > 0 && p[i][2] > front + 0.5) assert.ok(p[i][0] <= h0 + 0.3 || p[i][0] >= h1 - 0.3, `crosses the bay at x ${p[i][0]}`)
  }
})

test('rows and streets from the layout', () => {
  assert.equal(grid.rows.length, 2)
  assert.deepEqual(
    grid.rows.map((r) => r.blocks.map((b) => b.name)),
    [
      ['a', 'b', 'c'],
      ['d', 'edge'],
    ],
  )
  assert.equal(grid.streets.length, 3)
  assert.ok(grid.streets[0] < grid.rows[0].z0 && grid.streets[1] > grid.rows[0].z1 && grid.streets[1] < grid.rows[1].z0)
  assert.ok(grid.streets[2] > grid.rows[1].z1 && grid.streets[2] < slab.z1)
})

test('an alley across a row runs in a gap between its namespaces or in the margin', () => {
  const x = alleyX(grid, 0, 1, 0)
  const row = grid.rows[0]
  assert.ok(row.blocks.every((b) => x < b.x0 || x > b.x1), `x ${x} in a gap`)
})

test('paths between namespaces are right-angle streets that avoid the other namespaces', () => {
  for (const [from, to] of [
    ['edge', 'a'],
    ['edge', 'd'],
    ['edge', 'c'],
    ['a', 'c'],
    ['b', 'edge'],
  ]) {
    const p = streetPath(grid, from, { ns: to }, laneOf('route', 0))!
    assert.ok(p && p.length >= 4 && p.length <= PATH_POINTS, `${from} → ${to}: ${p?.length} points`)
    assert.ok(p.every((q) => q[1] === STREET_Y), 'on the slab top')
    manhattan(p, [from, to])
  }
  assert.equal(streetPath(grid, 'edge', { ns: 'edge' }, 0.1), null)
  assert.equal(streetPath(grid, 'gone', { ns: 'a' }, 0.1), null)
  assert.equal(streetPath(grid, 'edge', { ns: 'gone' }, 0.1), null)
})

test('paths to a LAN pad leave the slab, drop down its side and cross the floor to the pad', () => {
  for (const pad of [
    [0, slab.z0 - 1.6],
    [slab.x1 + 1.6, 1],
    [-5, slab.z1 + 1.6],
  ] as [number, number][]) {
    const p = streetPath(grid, 'b', { lan: pad }, laneOf('allowed', 1))!
    assert.ok(p.length <= PATH_POINTS, `${p.length} points`)
    const end = p[p.length - 1]
    assert.ok(Math.abs(end[0] - pad[0]) < 1e-9 && Math.abs(end[2] - pad[1]) < 1e-9, 'ends at the pad')
    assert.ok(end[1] < 0, 'on the floor')
    manhattan(p, ['b'])
  }
})

test('lanes keep routes and allowed links on opposite sides of a street', () => {
  assert.ok(laneOf('route', 0) > 0 && laneOf('allowed', 0) < 0)
  assert.notEqual(laneOf('route', 0), laneOf('route', 1))
  const r = streetPath(grid, 'edge', { ns: 'a' }, laneOf('route', 0))!
  const al = streetPath(grid, 'edge', { ns: 'a' }, laneOf('allowed', 0))!
  assert.notDeepEqual(r, al)
})

test('path lengths add up', () => {
  assert.deepEqual(
    pathLengths([
      [0, 0, 0],
      [3, 0, 0],
      [3, 0, 4],
    ]),
    [0, 3, 7],
  )
})
