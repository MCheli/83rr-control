// Unit tests for the storage numbers on the 3D map: decimal byte formatting (utils/format.ts) and each volume's
// size / used / free (utils/map3dHost.ts). node --test.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { bytesSI } from '../app/utils/format.ts'
import { diskSpace, drumLabel, storageRows } from '../app/utils/map3dHost.ts'

test('bytesSI: decimal units, three significant figures, like df -H', () => {
  assert.equal(bytesSI(4.96e12), '4.96 TB')
  assert.equal(bytesSI(4_957_000_000_000), '4.96 TB')
  assert.equal(bytesSI(842e9), '842 GB')
  assert.equal(bytesSI(842.4e9), '842 GB')
  assert.equal(bytesSI(98.4e9), '98.4 GB')
  assert.equal(bytesSI(1e12), '1.00 TB')
  assert.equal(bytesSI(12_345_678), '12.3 MB')
  assert.equal(bytesSI(1500), '1.50 kB')
  assert.equal(bytesSI(999), '999 B')
  assert.equal(bytesSI(0), '0 B')
  assert.equal(bytesSI(-2.5e9), '-2.50 GB')
})

test('bytesSI: a value that rounds up to 1000 moves to the next unit', () => {
  assert.equal(bytesSI(999.7e9), '1.00 TB')
  assert.equal(bytesSI(999_600), '1.00 MB')
  assert.equal(bytesSI(999.4e9), '999 GB')
  assert.equal(bytesSI(99.96e9), '100 GB')
})

test('bytesSI: nothing to show', () => {
  assert.equal(bytesSI(null), '—')
  assert.equal(bytesSI(undefined), '—')
  assert.equal(bytesSI(Number.NaN), '—')
})

// The R630's three volumes, as /api/host3d gives them (used_percent = 100 * (1 - avail / size)).
const disk = (mount: string, size: number, avail: number) => ({ mount, size_bytes: size, avail_bytes: avail, used_percent: 100 * (1 - avail / size) })
const ROOT = disk('/', 98.4e9, 73.5e9)
const DATA = disk('/data', 1.97e12, 1.52e12)
const STORAGE = disk('/storage', 4.96e12, 842e9)

test('diskSpace: used = size - avail, and the three numbers agree with used_percent', () => {
  const s = diskSpace(STORAGE)
  assert.equal(s.mount, '/storage')
  assert.equal(s.size, 4.96e12)
  assert.equal(s.free, 842e9)
  assert.ok(Math.abs(s.used! - 4.118e12) < 1)
  assert.ok(Math.abs(s.used! - (s.size! * s.pct!) / 100) < 1)
  assert.equal(s.tone, 'ok')
})

test('diskSpace: missing avail or percent is worked out from the other; nothing known stays null', () => {
  const fromPct = diskSpace({ mount: '/data', size_bytes: 2e12, used_percent: 25 })
  assert.equal(fromPct.used, 5e11)
  assert.equal(fromPct.free, 1.5e12)
  const fromAvail = diskSpace({ mount: '/data', size_bytes: 2e12, avail_bytes: 1e12 })
  assert.equal(fromAvail.pct, 50)
  assert.equal(fromAvail.used, 1e12)
  const none = diskSpace({ mount: '/' })
  assert.deepEqual([none.size, none.used, none.free, none.pct], [null, null, null, null])
  assert.equal(diskSpace({ mount: '/x', size_bytes: 100, avail_bytes: 9, used_percent: 91 }).tone, 'bad')
})

test('drumLabel: mount and size over used · free · used %', () => {
  assert.deepEqual(drumLabel(STORAGE), { head: '/storage · 4.96 TB', sub: '4.12 TB used · 842 GB free · 83 %', tone: 'ok' })
  assert.deepEqual(drumLabel(ROOT), { head: '/ · 98.4 GB', sub: '24.9 GB used · 73.5 GB free · 25 %', tone: 'ok' })
  assert.deepEqual(drumLabel({ mount: '/data', used_percent: 23.1 }), { head: '/data', sub: '23 % used', tone: 'ok' })
  assert.equal(drumLabel({ mount: '/storage', size_bytes: 100, avail_bytes: 12, used_percent: 88 }).tone, 'warn')
})

test('storageRows: one row per volume and a total across the known ones', () => {
  const { rows, total: t } = storageRows([ROOT, DATA, STORAGE])
  assert.deepEqual(rows.map((r) => r.mount), ['/', '/data', '/storage'])
  assert.ok(t)
  const total = t!
  assert.equal(total.mount, 'Total')
  assert.ok(Math.abs(total.size! - 7.0284e12) < 1)
  assert.ok(Math.abs(total.free! - 2.4355e12) < 1)
  assert.ok(Math.abs(total.used! + total.free! - total.size!) < 1)
  assert.equal(Math.round(total.pct!), 65)
  assert.equal(storageRows([STORAGE]).total, null)
  assert.equal(storageRows([STORAGE, { mount: '/data', used_percent: 20 }]).total, null)
  assert.deepEqual(storageRows(null), { rows: [], total: null })
})
