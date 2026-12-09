// The 3D map's host layer (utils/map3dLayers.ts draws it): the honeycomb stands on a dark chassis slab for the
// R630, and the slab carries the server's own numbers from /api/host3d. Pure functions, so they can be unit tested.
//   rim        one small segment per CPU core around the slab's top edge, lit by that core's busy %
//   top grid   breathes very softly with the total CPU
//   DIMM banks memory: the R630's 24 DIMM slots in two banks of 12 (one per CPU) on the front margin; the four
//              real sticks (4 x 32 GiB, EDAC) fill bottom-up, one after another: apps in use / cache + buffers / free
//   drums      /, /data and /storage, big, centred along the back edge, filled to used % (amber from 85 %, red
//              from 90 %), with small ticks rising by read / write rate
//   bay lights RAID md0's disks (green active, red failed, dark missing); battery block = UPS charge
//   red spark  any ECC (EDAC) error

import { bytes, rate } from './format.ts'

/** Slab border around the honeycomb, its thickness, and where the drums stand. World units (hexagon radius 1). */
export const SLAB_MARGIN = 2.6
export const SLAB_T = 2.0
export const DRUM_R = 1.75
export const DRUM_H = 5.2
export const DRUM_GAP = 1.0

/**
 * Memory: the DIMM slots (two banks of 12, one per CPU socket) and which of them hold a stick. The R630 has four
 * 32 GiB DIMMs, slot 1 and 2 of each socket's bank (EDAC: mc0..mc3 dimm0, 32768 MiB each, 2026-12-09). The sticks
 * share the total memory equally and fill one after another, so their order is the reading order.
 */
export const DIMM_SLOTS_PER_BANK = 12
export const DIMM_POPULATED = [0, 1, 12, 13]
export const DIMM_PITCH = 0.46
export const DIMM_LEN = 1.35
export const DIMM_H = 1.8
export const DIMM_T = 0.16

export interface Slab {
  /** Outer size of the slab (x, z) and its corners. */
  w: number
  d: number
  x0: number
  x1: number
  z0: number
  z1: number
  /** Where the three drums stand (x, z), on the floor just behind the middle of the back edge. */
  drums: [number, number][]
  /** The UPS block (right of the drums) and the RAID bay strip (its right end, on the back face left of them). */
  ups: [number, number]
  bays: [number, number]
  /** Every DIMM slot (x, z) on the front margin, left bank first; `stick` = the stick's place in the fill order, or -1 empty. */
  dimms: { x: number; z: number; stick: number }[]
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
  // Back = -z (the camera starts on the +x/+z side, so the front margin and its DIMMs face it). The drums stand
  // side by side in the middle of the back edge, just behind the slab, so the overview sees them over the honeycomb.
  const dz = z0 - DRUM_R - DRUM_GAP
  const step = 2 * DRUM_R + DRUM_GAP
  const drums: [number, number][] = [-1, 0, 1].map((i) => [i * step, dz])
  const ups: [number, number] = [step + DRUM_R + 1.6, dz]
  const bays: [number, number] = [-step - DRUM_R - 1.0, z0]
  const extentW = w
  const extentD = d + 2 * (2 * DRUM_R + DRUM_GAP)
  return { w, d, x0, x1, z0, z1, drums, ups, bays, dimms: dimmSlots(z1), extentW, extentD }
}

/** The DIMM slots on the front margin: two banks either side of the middle, sticks numbered in fill order. */
export function dimmSlots(z1: number): { x: number; z: number; stick: number }[] {
  const bankW = (DIMM_SLOTS_PER_BANK - 1) * DIMM_PITCH
  const gap = 2.4
  const z = z1 - 1.8
  const out: { x: number; z: number; stick: number }[] = []
  for (let b = 0; b < 2; b++) {
    const start = b === 0 ? -gap / 2 - bankW : gap / 2
    for (let i = 0; i < DIMM_SLOTS_PER_BANK; i++) {
      const slot = b * DIMM_SLOTS_PER_BANK + i
      out.push({ x: start + i * DIMM_PITCH, z, stick: DIMM_POPULATED.indexOf(slot) })
    }
  }
  return out
}

/**
 * How far up stick `i` of `n` is lit by each part (0..1 of its height, cumulative): the sticks share the memory
 * equally and fill one after another, apps first, then cache. { apps: 1, cache: 1 } = all apps; { 0.4, 1 } = 40 %
 * apps then cache to the top; { 0, 0 } = free.
 */
export function stickFill(m: MemSplit | null, i: number, n: number): { apps: number; cache: number } {
  if (!m || n <= 0) return { apps: 0, cache: 0 }
  const part = (v: number) => Math.max(0, Math.min(1, v * n - i))
  return { apps: part(m.apps), cache: part(m.apps + m.cache) }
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

/** Memory's three parts as fractions of the total (0..1, summing to 1), or null without data. */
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
