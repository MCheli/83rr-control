// Geometry and colour scales for the cluster map.

export type Metric = 'health' | 'memory' | 'cpu' | 'network' | 'restarts' | 'deploy'

// Axial neighbour directions for pointy-top hexagons.
const DIRS: [number, number][] = [
  [1, 0],
  [1, -1],
  [0, -1],
  [-1, 0],
  [-1, 1],
  [0, 1],
]

/** The first n cells of a hex spiral around (0, 0): ring 0, then ring 1, ... */
export function spiral(n: number): [number, number][] {
  const out: [number, number][] = n > 0 ? [[0, 0]] : []
  for (let k = 1; out.length < n; k++) {
    let q = -k
    let r = k
    for (let d = 0; d < 6; d++) {
      for (let j = 0; j < k; j++) {
        if (out.length >= n) return out
        out.push([q, r])
        q += DIRS[d][0]
        r += DIRS[d][1]
      }
    }
  }
  return out
}

/** Centre of axial cell (q, r) for hexagons of circumradius size. */
export function cellCenter(q: number, r: number, size: number): [number, number] {
  return [size * Math.sqrt(3) * (q + r / 2), size * 1.5 * r]
}

/** SVG points for a pointy-top hexagon. */
export function hexPoints(cx: number, cy: number, size: number): string {
  const pts: string[] = []
  for (let i = 0; i < 6; i++) {
    const a = (Math.PI / 180) * (60 * i - 30)
    pts.push(`${(cx + size * Math.cos(a)).toFixed(1)},${(cy + size * Math.sin(a)).toFixed(1)}`)
  }
  return pts.join(' ')
}

// One-hue ramps, dim (near the dark stage) to bright, so the biggest values
// stand out. Usage metrics use orange "heat"; time since deploy uses blue,
// with the most recent deploys brightest.
export const HEAT = ['#2b2420', '#4b2b1d', '#76341b', '#a6411c', '#d4561f', '#f27a3a', '#ffa66e', '#ffd3b0']
export const FRESH = ['#1c2330', '#17304f', '#184170', '#1c5cab', '#2a78d6', '#5598e7', '#9ec5f4', '#d6e8fd']
export const NO_DATA = '#23272e'
export const STATUS: Record<string, string> = {
  ok: '#0ca30c',
  warn: '#fab219',
  bad: '#d03b3b',
  done: '#4a505a',
}

function hexToRgb(h: string): [number, number, number] {
  const n = parseInt(h.slice(1), 16)
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255]
}

/** Colour at t in [0, 1] along a ramp, interpolated between its stops. */
export function rampColor(ramp: string[], t: number): string {
  const x = Math.min(1, Math.max(0, t)) * (ramp.length - 1)
  const i = Math.min(ramp.length - 2, Math.floor(x))
  const f = x - i
  const a = hexToRgb(ramp[i])
  const b = hexToRgb(ramp[i + 1])
  const c = a.map((v, k) => Math.round(v + (b[k] - v) * f))
  return `rgb(${c[0]}, ${c[1]}, ${c[2]})`
}

// Every scale is logarithmic: memory, CPU and traffic span several orders of
// magnitude here (a few MiB to tens of GiB), so a linear scale would leave all
// but the one or two biggest pods dark. Restarts are shifted by one so that
// zero restarts sits at the bottom of the scale.
export type Scale = { lo: number; hi: number; shift: number; invert: boolean }

export function makeScale(values: number[], metric: Metric): Scale {
  const shift = metric === 'restarts' ? 1 : 0
  const invert = metric === 'deploy'
  const usable = values.map((v) => v + shift).filter((v) => v > 0)
  if (!usable.length) return { lo: 1, hi: 10, shift, invert }
  const lo = shift ? 1 : Math.min(...usable)
  let hi = Math.max(...usable)
  if (hi <= lo) hi = lo * 10
  return { lo, hi, shift, invert }
}

/** Position of v on the scale, 0..1 (1 = stands out most). */
export function position(v: number, s: Scale): number {
  const x = v + s.shift
  let t = x <= 0 ? 0 : (Math.log(x) - Math.log(s.lo)) / (Math.log(s.hi) - Math.log(s.lo))
  t = Math.min(1, Math.max(0, t))
  return s.invert ? 1 - t : t
}

/** Value at position t (for legend ticks); inverse of position(). */
export function valueAt(t: number, s: Scale): number {
  const u = s.invert ? 1 - t : t
  return Math.exp(Math.log(s.lo) + u * (Math.log(s.hi) - Math.log(s.lo))) - s.shift
}
