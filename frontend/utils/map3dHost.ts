// The 3D map's host layer (utils/map3dLayers.ts draws it): the honeycomb stands on a dark chassis slab for the
// R630, and the slab carries the server's own numbers from /api/host3d. Pure functions, so they can be unit tested.
//   rim        one small segment per CPU core around the slab's top edge, lit by that core's busy %
//   top grid   breathes very softly with the total CPU
//   front band memory: apps in use / cache + buffers / free
//   drums      /, /data and /storage at a back corner, filled to used % (amber from 85 %, red from 90 %), with
//              small ticks rising by read / write rate
//   bay lights RAID md0's disks (green active, red failed, dark missing); battery block = UPS charge
//   red spark  any ECC (EDAC) error

import { bytes, rate } from './format.ts'

/** Slab border around the honeycomb, its thickness, and where the drums stand. World units (hexagon radius 1). */
export const SLAB_MARGIN = 2.6
export const SLAB_T = 2.0
export const DRUM_R = 1.15
export const DRUM_H = 3.2
export const DRUM_GAP = 0.8

export interface Slab {
  /** Outer size of the slab (x, z) and its corners. */
  w: number
  d: number
  x0: number
  x1: number
  z0: number
  z1: number
  /** Where the three drums stand (x, z), outside the slab's back-left corner. */
  drums: [number, number][]
  /** The UPS block and the RAID bay strip, beside the drums. */
  ups: [number, number]
  bays: [number, number]
  /** Everything the overview stop should frame: slab and drums (x, z extents, centred like the field). */
  extentW: number
  extentD: number
}

/** The slab for a honeycomb field of width x height (centred on the origin). */
export function slabLayout(width: number, height: number): Slab {
  const w = Math.max(8, width) + 2 * SLAB_MARGIN
  const d = Math.max(8, height) + 2 * SLAB_MARGIN
  const x0 = -w / 2
  const x1 = w / 2
  const z0 = -d / 2
  const z1 = d / 2
  // Back = -z (the camera starts on the +x/+z side, so the front band faces it). The drums line up along the back
  // edge from the left corner, just behind the slab.
  const dz = z0 - DRUM_R - DRUM_GAP
  const step = 2 * DRUM_R + DRUM_GAP
  const drums: [number, number][] = [0, 1, 2].map((i) => [x0 + DRUM_R + 0.4 + i * step, dz])
  const ups: [number, number] = [x0 + DRUM_R + 0.4 + 3 * step, dz]
  const bays: [number, number] = [x0 + 1.2, z0]
  const extentW = w
  const extentD = d + 2 * (2 * DRUM_R + DRUM_GAP)
  return { w, d, x0, x1, z0, z1, drums, ups, bays, extentW, extentD }
}

/**
 * Points (x, z) and the edge direction (radians about y) of n segments spread evenly around the slab's top rim,
 * inset from the edge. Starts at the front-left corner and runs counter-clockwise seen from above.
 */
export function rimPoints(s: Slab, n: number, inset = 0.85): { x: number; z: number; rot: number; len: number }[] {
  const ax0 = s.x0 + inset
  const ax1 = s.x1 - inset
  const az0 = s.z0 + inset
  const az1 = s.z1 - inset
  const wx = ax1 - ax0
  const wz = az1 - az0
  const per = 2 * (wx + wz)
  const len = (per / Math.max(1, n)) * 0.72
  const out = []
  for (let i = 0; i < n; i++) {
    let t = ((i + 0.5) / n) * per
    if (t < wx) {
      out.push({ x: ax0 + t, z: az1, rot: 0, len })
      continue
    }
    t -= wx
    if (t < wz) {
      out.push({ x: ax1, z: az1 - t, rot: Math.PI / 2, len })
      continue
    }
    t -= wz
    if (t < wx) {
      out.push({ x: ax1 - t, z: az0, rot: 0, len })
      continue
    }
    t -= wx
    out.push({ x: ax0, z: az0 + t, rot: Math.PI / 2, len })
  }
  return out
}

export interface MemSplit {
  apps: number
  cache: number
  free: number
}

/** The memory band's three parts as fractions of the total (0..1, summing to 1), or null without data. */
export function memorySplit(m: { total_bytes?: number | null; apps_bytes?: number | null; cache_bytes?: number | null; free_bytes?: number | null } | null | undefined): MemSplit | null {
  const total = m?.total_bytes ?? 0
  if (!m || !(total > 0)) return null
  const clamp = (v: number | null | undefined) => Math.max(0, Math.min(1, (v ?? 0) / total))
  const apps = clamp(m.apps_bytes)
  const cache = Math.min(1 - apps, clamp(m.cache_bytes))
  return { apps, cache, free: Math.max(0, 1 - apps - cache) }
}

export type Tone = 'ok' | 'warn' | 'bad'

/** A disk's fill tone: amber from 85 % used, red from 90 % (/storage sits at ~83 % and stays calm). */
export function diskTone(usedPercent: number | null | undefined): Tone {
  const p = usedPercent ?? 0
  return p >= 90 ? 'bad' : p >= 85 ? 'warn' : 'ok'
}

/** 0..1 on a log scale from `lo` to `hi` (bytes/s or requests/min); 0 for nothing. */
export function logLevel(v: number | null | undefined, lo: number, hi: number): number {
  if (!v || v <= lo) return 0
  return Math.max(0, Math.min(1, Math.log(v / lo) / Math.log(hi / lo)))
}

/** RAID bay lights: one per required disk, 'ok' for each active one, 'bad' for failed, 'off' for the rest. */
export function bayLights(raid: { disks_required?: number | null; disks_active?: number | null; disks_failed?: number | null } | null | undefined): ('ok' | 'bad' | 'off')[] {
  if (!raid) return []
  const req = Math.max(0, Math.min(12, Math.round(raid.disks_required ?? 0)))
  const act = Math.max(0, Math.round(raid.disks_active ?? 0))
  const failed = Math.max(0, Math.round(raid.disks_failed ?? 0))
  const out: ('ok' | 'bad' | 'off')[] = []
  for (let i = 0; i < Math.max(req, act + failed); i++) out.push(i < act ? 'ok' : i < act + failed ? 'bad' : 'off')
  return out
}

/** UPS block state: 'battery' pulses amber, 'low' red; 'mains' stays calm; null = no UPS data. */
export function upsState(ups: { up?: boolean | null; on_battery?: boolean | null; low_battery?: boolean | null } | null | undefined): 'mains' | 'battery' | 'low' | null {
  if (!ups || ups.up === false) return null
  if (ups.low_battery) return 'low'
  return ups.on_battery ? 'battery' : 'mains'
}

export function edacErrors(edac: { correctable?: number | null; uncorrectable?: number | null } | null | undefined): number {
  return (edac?.correctable ?? 0) + (edac?.uncorrectable ?? 0)
}

/** The host lines for the info panel's overview stop. */
export function hostLines(h: any): { k: string; v: string; tone?: Tone }[] {
  if (!h) return []
  const out: { k: string; v: string; tone?: Tone }[] = []
  const cores: number[] = h.cpu?.cores ?? []
  if (cores.length) {
    const busy = cores.filter((c) => c >= 0.5).length
    const temp = h.cpu?.temp_c != null ? ` · ${Math.round(h.cpu.temp_c)} °C` : ''
    out.push({ k: 'CPU', v: `${Math.round((h.cpu?.busy ?? 0) * 100)} % of ${cores.length} cores${busy ? ` · ${busy} busy` : ''}${temp}` })
  }
  const m = h.memory
  if (m?.total_bytes) out.push({ k: 'Memory', v: `${bytes(m.apps_bytes)} apps · ${bytes(m.cache_bytes)} cache · ${bytes(m.free_bytes)} free` })
  const disks = (h.disks ?? []).filter((d: any) => d.used_percent != null)
  if (disks.length) {
    const worst = disks.reduce((t: Tone, d: any) => (diskTone(d.used_percent) === 'bad' || t === 'bad' ? 'bad' : diskTone(d.used_percent) === 'warn' || t === 'warn' ? 'warn' : 'ok'), 'ok' as Tone)
    out.push({ k: 'Disks', v: disks.map((d: any) => `${d.mount} ${Math.round(d.used_percent)} %`).join(' · '), tone: worst === 'ok' ? undefined : worst })
  }
  const parts: string[] = []
  let tone: Tone | undefined
  const r = h.raid
  if (r) {
    parts.push(`RAID ${Math.round(r.disks_active ?? 0)}/${Math.round(r.disks_required ?? 0)}${r.state && r.state !== 'active' ? ` ${r.state}` : ''}`)
    if ((r.disks_failed ?? 0) > 0 || (r.disks_active ?? 0) < (r.disks_required ?? 0)) tone = 'bad'
  }
  const u = upsState(h.ups)
  if (u) {
    parts.push(`UPS ${Math.round(h.ups.charge_percent ?? 0)} %${u === 'mains' ? '' : u === 'low' ? ' LOW BATTERY' : ' on battery'}`)
    if (u !== 'mains') tone = u === 'low' ? 'bad' : (tone ?? 'warn')
  }
  const e = edacErrors(h.edac)
  if (h.edac) parts.push(e ? `${e} ECC error${e === 1 ? '' : 's'}` : 'ECC clean')
  if (e) tone = 'bad'
  if (parts.length) out.push({ k: 'Hardware', v: parts.join(' · '), tone })
  if (h.nic) out.push({ k: 'LAN port', v: `↓ ${rate(h.nic.rx_bytes_per_s)} · ↑ ${rate(h.nic.tx_bytes_per_s)}` })
  return out
}
