// Which view the cluster map opens in: the flat 2D honeycomb (the default) or the 3D columns.
// A ?view= link wins, then the choice remembered on this device, then 2D.

export type MapView = '2d' | '3d'

/** localStorage key for the remembered choice. */
export const VIEW_KEY = 'map-view'

export function isView(v: unknown): v is MapView {
  return v === '2d' || v === '3d'
}

/** A phone-sized screen or a touch-first device (no fine pointer). */
export function isPhone(width: number, coarsePointer: boolean): boolean {
  return width <= 768 || coarsePointer
}

export interface ViewInputs {
  /** The ?view= query value, if any. */
  query?: unknown
  /** The remembered choice from localStorage, if any. */
  saved?: unknown
  /** Whether this browser can draw WebGL. */
  webgl: boolean
  /** Whether 3D is offered on this device (it can be turned off for phones). */
  allowed?: boolean
}

export function initialView({ query, saved, webgl, allowed = true }: ViewInputs): MapView {
  if (!webgl || !allowed) return '2d'
  if (isView(query)) return query
  if (isView(saved)) return saved
  return '2d'
}

/** The page's query with ?view= set for 3D and dropped for 2D (the default needs no parameter). */
export function viewQuery<Q extends Record<string, unknown>>(query: Q, view: MapView): Record<string, unknown> {
  const out: Record<string, unknown> = { ...query }
  if (view === '3d') out.view = '3d'
  else delete out.view
  return out
}
