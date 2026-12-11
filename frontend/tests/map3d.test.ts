// Unit tests for the cluster map's 2D/3D view choice and the 3D layout helpers (node --test).
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { initialView, isPhone, viewQuery } from '../app/utils/mapView.ts'
import {
  HEIGHT_MAX,
  HEIGHT_MIN,
  alertCounts,
  cameraStops,
  columnHeight,
  cssRgb,
  rayColumn,
  sortNamespaces,
  worldLayout,
} from '../app/utils/map3d.ts'

const pod = (name: string, extra: Record<string, unknown> = {}) => ({ uid: name, name, health: 'ok', memory_bytes: 1e8, ...extra })
const ns = (name: string, n: number, extra: Record<string, unknown> = {}) => ({
  name,
  apps: [name],
  pods: Array.from({ length: n }, (_, i) => pod(`${name}-${i}`)),
  ...extra,
})

test('the map opens in 2D unless a link or a remembered choice says 3D', () => {
  assert.equal(initialView({ webgl: true }), '2d')
  assert.equal(initialView({ saved: '3d', webgl: true }), '3d')
  assert.equal(initialView({ saved: '3d', query: '2d', webgl: true }), '2d')
  assert.equal(initialView({ query: '3d', webgl: true }), '3d')
  assert.equal(initialView({ saved: 'banana', webgl: true }), '2d')
})

test('no WebGL, or 3D switched off for the device, always means 2D', () => {
  assert.equal(initialView({ query: '3d', saved: '3d', webgl: false }), '2d')
  assert.equal(initialView({ query: '3d', webgl: true, allowed: false }), '2d')
})

test('phones are narrow screens or touch-first devices', () => {
  assert.equal(isPhone(390, true), true)
  assert.equal(isPhone(700, false), true)
  assert.equal(isPhone(1440, false), false)
  assert.equal(isPhone(1180, true), true) // a tablet
})

test('?view=3d is kept in links, and 2D drops it while other parameters stay', () => {
  assert.deepEqual(viewQuery({ pod: 'a/b', metric: 'cpu' }, '3d'), { pod: 'a/b', metric: 'cpu', view: '3d' })
  assert.deepEqual(viewQuery({ pod: 'a/b', view: '3d' }, '2d'), { pod: 'a/b' })
})

test('every pod gets one cell, clusters are centred on the origin and do not overlap', () => {
  const list = sortNamespaces([ns('small', 1), ns('big', 12), ns('mid', 5), ns('empty', 0)])
  assert.deepEqual(list.map((n) => n.name), ['big', 'mid', 'small', 'empty'])
  const w = worldLayout(list)
  assert.equal(w.clusters.length, 3) // the empty namespace has nothing to draw
  const cells = w.clusters.flatMap((c) => c.cells)
  assert.equal(cells.length, 18)
  const cx = (Math.min(...cells.map((c) => c.x)) + Math.max(...cells.map((c) => c.x))) / 2
  assert.ok(Math.abs(cx) < w.width / 2)
  for (let i = 0; i < cells.length; i++) {
    for (let j = i + 1; j < cells.length; j++) {
      assert.ok(Math.hypot(cells[i].x - cells[j].x, cells[i].z - cells[j].z) > 1.7, 'cells overlap')
    }
  }
})

test('the tour visits failing, then not-ready, then alerted, then the biggest namespaces', () => {
  const list = [
    ns('quiet', 3),
    ns('hungry', 1, { pods: [pod('h', { memory_bytes: 9e9 })] }),
    ns('alerted', 1),
    ns('starting', 1, { pods: [pod('s', { health: 'warn' })] }),
    ns('broken', 1, { pods: [pod('b', { health: 'bad' })] }),
  ]
  const stops = cameraStops(worldLayout(list).clusters, { alerted: 2 })
  assert.deepEqual(stops.map((c) => c.ns.name), ['broken', 'starting', 'alerted', 'hungry', 'quiet'])
})

test('alerts count for a namespace when they name it, an app or a workload in it as a whole word', () => {
  const list = [
    { name: 'media', apps: ['plex'], pods: [{ name: 'jellyfin-0', owner: 'StatefulSet/jellyfin' }] },
    { name: 'monitoring', apps: ['grafana'], pods: [] },
    { name: 'db', apps: [], pods: [] },
  ]
  const now = 1_000_000
  const alerts = [
    { epoch: now - 60, title: 'cron job failed: plex-backup' }, // "plex-backup" is not "plex"
    { epoch: now - 60, title: 'Plex is down' },
    { epoch: now - 60, title: 'jellyfin restarted', tags: ['warning'] },
    { epoch: now - 60, message: 'grafana: datasource error' },
    { epoch: now - 90_000, title: 'grafana old news' }, // older than the window
    { epoch: now - 60, title: 'dbx sync' }, // "db" is too short to match on its own
  ]
  assert.deepEqual(alertCounts(alerts, list, now - 86_400), { media: 2, monitoring: 1 })
})

test('alertCounts: a namespace label decides where a Grafana alert counts', () => {
  const now = 1_700_000_000
  const list = [{ name: 'media', apps: ['plex'], pods: [] }, { name: 'monitoring', apps: ['grafana'], pods: [] }]
  const alerts = [{ epoch: now - 60, title: 'k3s pod restarting', message: 'Labels:\n - namespace = media', tags: ['grafana'] }]
  assert.deepEqual(alertCounts(alerts, list, now - 86_400), { media: 1 })
})

test('column heights run from the shortest stub to the tallest column', () => {
  assert.equal(columnHeight(null), HEIGHT_MIN)
  assert.ok(Math.abs(columnHeight(1) - HEIGHT_MAX) < 1e-9)
  assert.ok(columnHeight(0) > HEIGHT_MIN && columnHeight(0) < columnHeight(0.5))
})

test('map colours read from both forms the 2D map uses', () => {
  assert.deepEqual(cssRgb('#ff0000'), [1, 0, 0])
  assert.deepEqual(cssRgb('rgb(0, 255, 0)').map((v) => Math.round(v * 255)), [0, 255, 0])
})

test('a ray from above hits a column top; one beside it misses', () => {
  const down: [number, number, number] = [0, -1, 0]
  assert.equal(rayColumn([0, 10, 0], down, 0, 0, 0.8, 3), 7)
  assert.equal(rayColumn([2, 10, 0], down, 0, 0, 0.8, 3), null)
  const side = rayColumn([-10, 1, 0], [1, 0, 0], 0, 0, 0.8, 3)
  assert.ok(side != null && Math.abs(side - 9.2) < 1e-9)
  assert.equal(rayColumn([-10, 5, 0], [1, 0, 0], 0, 0, 0.8, 3), null) // passes over the top
})
