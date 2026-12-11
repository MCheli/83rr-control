// The 3D view's floor ripple: one blue ring across the floor that says "this is the stop now". It is armed when
// the tour moves to a stop or someone picks a pod, waits until the camera has arrived there, and then goes off
// once from the selected namespace's centre (the scene's centre at an overview stop). It never follows the
// camera's moving focus point, so a ripple can't go off half way between two namespaces.

export type XZ = { x: number; z: number }
export type CamXZ = XZ & { dist: number }

/** Ring speed (world units/s) and how far it runs before it is gone. */
export const RIPPLE_SPEED = 14
export const RIPPLE_REACH = 70
/** A ripple whose camera never arrives (the user took over, the stop was skipped) is dropped after this. */
export const RIPPLE_WAIT_S = 10

export interface Ripple {
  /** Waiting for the camera: where the ripple will start and where the camera is going. */
  armed: { ns: string | null; origin: XZ; view: CamXZ; since: number } | null
  /** The one going off now (sim seconds), or the last one. */
  fired: { ns: string | null; origin: XZ; at: number } | null
}

export function newRipple(): Ripple {
  return { armed: null, fired: null }
}

/** A new stop or pick: the ripple waits for the camera to get to `view`, then starts at `origin`. */
export function armRipple(r: Ripple, ns: string | null, origin: XZ, view: CamXZ, now: number): void {
  r.armed = { ns, origin: { x: origin.x, z: origin.z }, view: { x: view.x, z: view.z, dist: view.dist }, since: now }
}

export function cancelRipple(r: Ripple): void {
  r.armed = null
}

/** The camera has got there: its focus within a few percent of the view distance, and the zoom nearly done. */
export function arrived(cam: CamXZ, view: CamXZ): boolean {
  const near = Math.max(0.6, view.dist * 0.03)
  return Math.hypot(cam.x - view.x, cam.z - view.z) <= near && Math.abs(cam.dist - view.dist) <= view.dist * 0.15
}

/** One frame: fires the armed ripple once the camera has arrived. Returns true on the frame it fires. */
export function stepRipple(r: Ripple, cam: CamXZ, now: number): boolean {
  const a = r.armed
  if (!a) return false
  if (now - a.since > RIPPLE_WAIT_S) {
    r.armed = null
    return false
  }
  if (!arrived(cam, a.view)) return false
  r.fired = { ns: a.ns, origin: a.origin, at: now }
  r.armed = null
  return true
}

/** The ring's radius now, or null when none is running (for the floor shader's uniform). */
export function rippleRadius(r: Ripple, now: number): number | null {
  if (!r.fired) return null
  const d = (now - r.fired.at) * RIPPLE_SPEED
  return d >= 0 && d < RIPPLE_REACH ? d : null
}
