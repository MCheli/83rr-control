// Unit tests for the 3D view's floor ripple (node --test; Node strips the TypeScript types).
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { RIPPLE_REACH, RIPPLE_SPEED, RIPPLE_WAIT_S, armRipple, arrived, newRipple, rippleRadius, stepRipple } from '../app/utils/ripple.ts'

// The camera eases toward its goal as ClusterMap3D.vue's advance() does (rates 0.75 for x/z, 0.6 for distance).
const smooth = (cur: number, target: number, rate: number, dt: number) => cur + (target - cur) * (1 - Math.exp(-rate * dt))
function fly(cam: { x: number; z: number; dist: number }, goal: { x: number; z: number; dist: number }, dt: number) {
  cam.x = smooth(cam.x, goal.x, 0.75, dt)
  cam.z = smooth(cam.z, goal.z, 0.75, dt)
  cam.dist = smooth(cam.dist, goal.dist, 0.6, dt)
}

test('the ripple waits for the camera and starts at the selected namespace, not the moving focus', () => {
  const r = newRipple()
  const cam = { x: -30, z: 12, dist: 60 } // the overview, far from the next stop
  const nsCentre = { x: 18, z: -9 }
  const goal = { ...nsCentre, dist: 30 }
  armRipple(r, 'tasks', nsCentre, goal, 0)
  let t = 0
  let firedAt: { x: number; z: number } | null = null
  const passed: { x: number; z: number; dist: number }[] = []
  while (t < 9) {
    t += 1 / 60
    fly(cam, goal, 1 / 60)
    if (stepRipple(r, cam, t)) {
      firedAt = { x: cam.x, z: cam.z }
      break
    }
    passed.push({ ...cam })
  }
  assert.ok(firedAt, 'it fired once the camera arrived')
  // Not while it was moving: every frame before the shot was still on its way.
  assert.ok(passed.length > 60, 'no ripple during the first second of the move')
  assert.ok(passed.every((p) => !arrived(p, goal)))
  // It flew over the halfway point (x = -6) without going off there.
  assert.ok(passed.some((p) => Math.abs(p.x - -6) < 1))
  // The ring's origin is the namespace's centre exactly, while the camera's focus is still a little off it.
  assert.deepEqual(r.fired!.origin, nsCentre)
  assert.equal(r.fired!.ns, 'tasks')
  assert.notDeepEqual(r.fired!.origin, firedAt)
  assert.ok(Math.hypot(firedAt!.x - nsCentre.x, firedAt!.z - nsCentre.z) > 0, 'the interpolated focus is not where it starts')
})

test('a stop that changes mid-flight never ripples at the halfway point', () => {
  const r = newRipple()
  const cam = { x: 0, z: 0, dist: 30 }
  const a = { x: 40, z: 0, dist: 30 }
  const b = { x: -40, z: 0, dist: 30 }
  armRipple(r, 'a', a, a, 0)
  for (let t = 0; t < 1.5; t += 1 / 60) {
    fly(cam, a, 1 / 60)
    assert.equal(stepRipple(r, cam, t), false)
  }
  // The user picks something else while the camera is between the two.
  armRipple(r, 'b', b, b, 1.5)
  let fired = false
  for (let t = 1.5; t < 12 && !fired; t += 1 / 60) {
    fly(cam, b, 1 / 60)
    fired = stepRipple(r, cam, t)
  }
  assert.ok(fired)
  assert.deepEqual(r.fired!.origin, { x: -40, z: 0 })
  assert.equal(r.fired!.ns, 'b')
})

test('an overview stop ripples from the scene centre', () => {
  const r = newRipple()
  armRipple(r, null, { x: 0, z: 0 }, { x: 0, z: 0, dist: 60 }, 0)
  assert.equal(stepRipple(r, { x: 0.2, z: -0.1, dist: 62 }, 0.1), true)
  assert.deepEqual(r.fired!.origin, { x: 0, z: 0 })
  assert.equal(r.fired!.ns, null)
})

test('it goes off once, runs out, and a camera that never arrives drops it', () => {
  const r = newRipple()
  const view = { x: 5, z: 5, dist: 24 }
  armRipple(r, 'x', view, view, 0)
  assert.equal(stepRipple(r, view, 1), true)
  assert.equal(stepRipple(r, view, 1.1), false, 'one shot per stop')
  assert.equal(rippleRadius(r, 1), 0)
  assert.equal(rippleRadius(r, 2), RIPPLE_SPEED)
  assert.equal(rippleRadius(r, 1 + RIPPLE_REACH / RIPPLE_SPEED + 0.01), null)

  const s = newRipple()
  armRipple(s, 'y', view, view, 0)
  assert.equal(stepRipple(s, { x: 50, z: 50, dist: 24 }, RIPPLE_WAIT_S + 0.1), false)
  assert.equal(s.armed, null)
  assert.equal(stepRipple(s, view, RIPPLE_WAIT_S + 0.2), false, 'the user took over; nothing goes off later')
  assert.equal(rippleRadius(s, 20), null)
})
