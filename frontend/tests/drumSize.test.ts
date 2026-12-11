// Unit tests for the storage drums' sizes by capacity (utils/map3dHost.ts drumDims and slabLayout; node --test).
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { DRUM_GAP, DRUM_H, DRUM_MIN, DRUM_R, drumDims, slabLayout } from '../app/utils/map3dHost.ts'

// The R630's volumes (Dec 2026): / 105 GB, /data 1.0 TB, /storage 4.96 TB.
const REAL = [105e9, 1.0e12, 4.96e12]
const near = (a: number, b: number, eps = 1e-9) => Math.abs(a - b) < eps

test('the largest volume gets the full drum, the others scale by the cube root of their share', () => {
  const [root, data, storage] = drumDims(REAL)
  assert.deepEqual(storage, { r: DRUM_R, h: DRUM_H })
  const k = Math.cbrt(1.0e12 / 4.96e12)
  assert.ok(near(data.r, DRUM_R * k) && near(data.h, DRUM_H * k))
  // / is 2 % of /storage: cbrt gives 0.28, below the floor, so it stops at DRUM_MIN.
  assert.ok(Math.cbrt(105e9 / 4.96e12) < DRUM_MIN)
  assert.ok(near(root.r, DRUM_R * DRUM_MIN) && near(root.h, DRUM_H * DRUM_MIN))
  // The array clearly dominates: about 2.5x the system drum's radius, 1.7x /data's.
  assert.ok(storage.r / root.r >= 2.4 && storage.r / data.r > 1.6)
})

test('monotonic: a bigger volume never gets a smaller drum', () => {
  const sizes = [1, 1e6, 5e9, 1e10, 1e11, 3e11, 1e12, 2e12, 4.96e12, 5e12]
  const dims = drumDims(sizes)
  for (let i = 1; i < dims.length; i++) {
    assert.ok(dims[i].r >= dims[i - 1].r && dims[i].h >= dims[i - 1].h, `size ${sizes[i]}`)
  }
})

test('clamped between DRUM_MIN and the full size, whatever the sizes', () => {
  for (const sizes of [[1, 1e15], [1e15, 1e15, 1e15], [3, 2, 1], [1e-3, 7e12]]) {
    for (const d of drumDims(sizes)) {
      assert.ok(d.r >= DRUM_R * DRUM_MIN - 1e-12 && d.r <= DRUM_R + 1e-12)
      assert.ok(d.h >= DRUM_H * DRUM_MIN - 1e-12 && d.h <= DRUM_H + 1e-12)
      assert.ok(near(d.r / DRUM_R, d.h / DRUM_H), 'radius and height scale together')
    }
  }
})

test('a missing, zero or broken size keeps the old fixed size', () => {
  const dims = drumDims([undefined, null, 0, -5, NaN, Infinity, 1e12])
  for (const d of dims.slice(0, 6)) assert.deepEqual(d, { r: DRUM_R, h: DRUM_H })
  assert.deepEqual(dims[6], { r: DRUM_R, h: DRUM_H }, 'the only real size is the largest')
  assert.deepEqual(drumDims([]), [])
})

test('one volume alone gets the full size', () => {
  assert.deepEqual(drumDims([105e9]), [{ r: DRUM_R, h: DRUM_H }])
  assert.deepEqual(drumDims([null, 105e9, undefined]), [
    { r: DRUM_R, h: DRUM_H },
    { r: DRUM_R, h: DRUM_H },
    { r: DRUM_R, h: DRUM_H },
  ])
})

test('the sized drums stand behind the back edge, clear of each other, the UPS and the RAID lights', () => {
  for (const [w, hgt] of [[40, 30], [28, 12], [8, 8]]) {
    const full = slabLayout(w, hgt)
    const s = slabLayout(w, hgt, drumDims(REAL))
    assert.deepEqual(s.drumDims, drumDims(REAL))
    s.drums.forEach(([x, z], i) => {
      const { r } = s.drumDims[i]
      assert.ok(near(z + r, s.z0 - DRUM_GAP), 'each front DRUM_GAP behind the back edge')
      if (i) {
        const [px] = s.drums[i - 1]
        assert.ok(near(x - r - (px + s.drumDims[i - 1].r), DRUM_GAP), 'DRUM_GAP between neighbours')
      }
    })
    const left = s.drums[0][0] - s.drumDims[0].r
    const right = s.drums[2][0] + s.drumDims[2].r
    assert.ok(near(left, -right), 'the row is centred')
    assert.ok(s.ups[0] - 0.55 > right + 0.5, 'the UPS block (1.1 wide) stands clear right of the row')
    assert.ok(s.bays[0] + 0.2 < left, 'the RAID lights end left of the row')
    // The largest drum's footprint and depth are what they were with three full drums, so the overview's
    // depth doesn't change; the row only gets narrower.
    assert.equal(s.extentD, full.extentD)
    assert.ok(right - left < full.drums[2][0] - full.drums[0][0] + 2 * DRUM_R)
    assert.deepEqual(s.drumMid, full.drums[1], 'the host stop looks at the same place')
  }
})

test('without sizes the layout is the old one: three full drums, 2 r + gap apart, the middle one at x = 0', () => {
  const s = slabLayout(40, 30)
  assert.deepEqual(s.drumDims, [{ r: DRUM_R, h: DRUM_H }, { r: DRUM_R, h: DRUM_H }, { r: DRUM_R, h: DRUM_H }])
  const step = 2 * DRUM_R + DRUM_GAP
  assert.deepEqual(s.drums.map(([x]) => x), [-step, 0, step])
  assert.equal(s.ups[0], step + DRUM_R + 1.6)
  assert.equal(s.bays[0], -step - DRUM_R - 1.0)
})
