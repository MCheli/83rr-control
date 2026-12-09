// The 3D map's host layer (utils/map3dLayers.ts draws it): the honeycomb stands on a dark chassis slab for the
// R630, and the slab carries the server's own numbers from /api/host3d. Pure functions, so they can be unit tested.
// CPU and memory stand apart on a deeper front margin (the "front bay"), each with its own label over its middle,
// and they look nothing alike: the CPU is flat and square, the memory tall and thin.
//   CPU        the R630's two processors as two flat square chips (dark package, silver lid edge), one small
//              square tile per logical core in a grid on each, raised and lit ice-blue -> white -> amber by its busy %
//   top grid   breathes very softly with the total CPU
//   DIMM banks memory, right of the CPU: the R630's 24 DIMM slots in two banks of 12, upright; the four real
//              sticks (4 x 32 GiB, EDAC) fill bottom-up, one after another: apps (orange) / cache (blue) / free
//   drums      /, /data and /storage, centred along the back edge, each sized by its capacity (cube root, so the
//              5 TB array dominates and the 105 GB system disk stays visible), filled to used % (amber from 85 %,
//              red from 90 %), with small ticks rising by read / write rate
//   bay lights RAID md0's disks (green active, red failed, dark missing); battery block = UPS charge
//   red spark  any ECC (EDAC) error

import { bytes, bytesSI, rate } from './format.ts'

/** Slab border around the honeycomb, its thickness, and where the drums stand. World units (hexagon radius 1). */
export const SLAB_MARGIN = 2.6
export const SLAB_T = 2.0
export const DRUM_R = 1.75
export const DRUM_H = 5.2
export const DRUM_GAP = 1.0
/** The smallest drum's size as a share of the largest (radius and height), so a small system disk stays visible. */
export const DRUM_MIN = 0.4

/** One drum's radius and height (world units). */
export interface DrumDim {
  r: number
  h: number
}

/**
 * Each drum's size from its volume's capacity (bytes). The real volumes are about 1 : 10 : 50 (/ 105 GB, /data 1 TB,
 * /storage 4.96 TB), so the drums scale by the cube root of capacity relative to the largest: radius and height both
 * by k = cbrt(size / largest), which makes the drums' volumes proportional to the capacities until k reaches
 * DRUM_MIN, where it stops. The largest drum keeps the full size (DRUM_R x DRUM_H); a volume with no size (missing,
 * zero or not a number) keeps the old fixed full size.
 */
export function drumDims(sizes: (number | null | undefined)[]): DrumDim[] {
  const ok = (v: number | null | undefined): v is number => typeof v === 'number' && Number.isFinite(v) && v > 0
  const max = sizes.reduce<number>((t, v) => (ok(v) && v > t ? v : t), 0)
  return sizes.map((v) => {
    if (!ok(v)) return { r: DRUM_R, h: DRUM_H }
    const k = Math.max(DRUM_MIN, Math.min(1, Math.cbrt(v / max)))
    return { r: DRUM_R * k, h: DRUM_H * k }
  })
}

const DRUMS = 3
const fixedDrums = (): DrumDim[] => Array.from({ length: DRUMS }, () => ({ r: DRUM_R, h: DRUM_H }))

/**
 * Memory: the DIMM slots (two banks of 12, one per CPU socket) and which of them hold a stick. The R630 has four
 * 32 GiB DIMMs, slot 1 and 2 of each socket's bank (EDAC: mc0..mc3 dimm0, 32768 MiB each, 2026-12-09). The sticks
 * share the total memory equally and fill one after another, so their order is the reading order.
 */
export const DIMM_SLOTS_PER_BANK = 12
export const DIMM_POPULATED = [0, 1, 12, 13]
/** Each stick's size (GiB): the memory label shows the installed total, 128 GiB, not the kernel's usable total. */
export const DIMM_GIB = 32
export const DIMM_PITCH = 0.46
export const DIMM_LEN = 1.35
export const DIMM_H = 1.8
export const DIMM_T = 0.16
const DIMM_BANK_GAP = 0.8

/** Extra slab depth in front of the honeycomb for the CPU and memory, so the front street stays clear of them. */
export const FRONT_BAY = 3.4
/** How far in from the slab's front edge the CPU and memory stand (their centre line). */
const HW_INSET = 2.4
/** CPU: sockets, the core tiles' pitch and size, the package plate's padding and thickness, gap between chips. */
export const CPU_SOCKETS = 2
export const CORE_PITCH = 0.4
export const CORE_TILE = 0.31
export const CPU_PAD = 0.3
export const CPU_PLATE_H = 0.16
const CPU_GAP = 0.9
/** Width kept for the CPU (two chips of up to 36 cores each) and the gap between the CPU and the memory. */
const CPU_W = 2 * (6 * CORE_PITCH + 2 * CPU_PAD) + CPU_GAP
const MEM_W = 2 * (DIMM_SLOTS_PER_BANK - 1) * DIMM_PITCH + DIMM_BANK_GAP + DIMM_T
const HW_SEP = 6

export interface Slab {
  /** Outer size of the slab (x, z) and its corners. */
  w: number
  d: number
  x0: number
  x1: number
  z0: number
  z1: number
  /** Where the three drums stand (x, z), on the floor just behind the middle of the back edge, and their sizes. */
  drums: [number, number][]
  drumDims: DrumDim[]
  /** The middle of the drum row (x = 0), a full-size drum's distance behind the back edge: the host stop looks here. */
  drumMid: [number, number]
  /** The UPS block (right of the drums) and the RAID bay strip (its right end, on the back face left of them). */
  ups: [number, number]
  bays: [number, number]
  /** Every DIMM slot (x, z) in the front bay, left bank first; `stick` = the stick's place in the fill order, or -1 empty. */
  dimms: { x: number; z: number; stick: number }[]
  /** Middles of the CPU (left) and memory (right) groups in the front bay: where their labels stand. */
  cpu: [number, number]
  mem: [number, number]
  /** x ranges the CPU and the memory take (a little padded), for the street routing to keep clear of. */
  hw: [number, number][]
  /** The slab's middle in z (the front bay makes it deeper in front). */
  zMid: number
  /** Everything the overview stop should frame: slab and drums (x, z extents, centred like the field). */
  extentW: number
  extentD: number
}

/**
 * The slab for a honeycomb field of width x height (centred on the origin). `dims`: the drums' sizes (drumDims),
 * all full size when left out.
 */
export function slabLayout(width: number, height: number, dims?: DrumDim[]): Slab {
  const w = Math.max(8, width) + 2 * SLAB_MARGIN
  const d = Math.max(8, height) + 2 * SLAB_MARGIN + FRONT_BAY
  const x0 = -w / 2
  const x1 = w / 2
  const z0 = -Math.max(8, height) / 2 - SLAB_MARGIN
  const z1 = z0 + d
  // Back = -z (the camera starts on the +x/+z side, so the front margin and its DIMMs face it). The drums stand
  // side by side in the middle of the back edge, just behind the slab, so the overview sees them over the honeycomb.
  // Each drum's front stands DRUM_GAP behind the back edge and DRUM_GAP from the next; the row is centred on x = 0.
  const dd = fixedDrums().map((f, i) => dims?.[i] ?? f)
  const dz = z0 - DRUM_R - DRUM_GAP
  const row = dd.reduce((t, d) => t + 2 * d.r, 0) + DRUM_GAP * (dd.length - 1)
  let at = -row / 2
  const drums: [number, number][] = dd.map((d) => {
    const p: [number, number] = [at + d.r, z0 - d.r - DRUM_GAP]
    at += 2 * d.r + DRUM_GAP
    return p
  })
  const ups: [number, number] = [row / 2 + 1.6, dz]
  const bays: [number, number] = [-row / 2 - 1.0, z0]
  // The overview is centred on the origin, so it frames the farther of the front edge and the drums' back.
  const extentW = w
  const extentD = 2 * Math.max(z1, ...dd.map((d) => -(z0 - DRUM_GAP - 2 * d.r)))
  // Front bay: the CPU on the left, the memory on the right, HW_SEP apart (less on a narrow slab), centred.
  const sep = Math.max(2.5, Math.min(HW_SEP, w - 2 * SLAB_MARGIN - CPU_W - MEM_W))
  const left = -(CPU_W + sep + MEM_W) / 2
  const hz = z1 - HW_INSET
  const cpu: [number, number] = [left + CPU_W / 2, hz]
  const mem: [number, number] = [left + CPU_W + sep + MEM_W / 2, hz]
  const hw: [number, number][] = [
    [cpu[0] - CPU_W / 2 - 0.5, cpu[0] + CPU_W / 2 + 0.5],
    [mem[0] - MEM_W / 2 - 0.5, mem[0] + MEM_W / 2 + 0.5],
  ]
  return { w, d, x0, x1, z0, z1, drums, drumDims: dd, drumMid: [0, dz], ups, bays, dimms: dimmSlots(mem[0], hz), cpu, mem, hw, zMid: (z0 + z1) / 2, extentW, extentD }
}

/**
 * The DIMM slots centred on (cx, z), left to right: two banks side by side, mirrored so each bank's slot 1 is next
 * to the middle. The real sticks (slots 1 and 2 of each bank) then stand together in the middle, under the label;
 * they are numbered left to right, which is their fill order.
 */
export function dimmSlots(cx: number, z: number): { x: number; z: number; stick: number }[] {
  const out: { x: number; z: number; stick: number }[] = []
  for (let b = 0; b < 2; b++) {
    for (let i = 0; i < DIMM_SLOTS_PER_BANK; i++) {
      const off = DIMM_BANK_GAP / 2 + i * DIMM_PITCH
      out.push({ x: b === 0 ? cx - off : cx + off, z, stick: DIMM_POPULATED.includes(b * DIMM_SLOTS_PER_BANK + i) ? 0 : -1 })
    }
  }
  out.sort((a, b) => a.x - b.x)
  let k = 0
  for (const d of out) if (d.stick >= 0) d.stick = k++
  return out
}

/**
 * The CPU for n logical cores: CPU_SOCKETS square chips side by side round the CPU's middle, each a package plate
 * (centre x, z and size w, d) with its share of the cores as square tiles in a grid (rows front to back, left to
 * right), core 0 first. Fixed by n, so the tiles only change when the core count does.
 */
export function cpuLayout(s: Slab, n: number): { tiles: { x: number; z: number }[]; plates: { x: number; z: number; w: number; d: number }[] } {
  const tiles: { x: number; z: number }[] = []
  const plates: { x: number; z: number; w: number; d: number }[] = []
  if (n <= 0) return { tiles, plates }
  const per = Math.ceil(n / CPU_SOCKETS)
  const cols = Math.ceil(Math.sqrt(per))
  const rows = Math.ceil(per / cols)
  const pw = cols * CORE_PITCH + 2 * CPU_PAD
  const pd = rows * CORE_PITCH + 2 * CPU_PAD
  const [cx, cz] = s.cpu
  for (let k = 0; k < CPU_SOCKETS; k++) {
    const px = cx + (k - (CPU_SOCKETS - 1) / 2) * (pw + CPU_GAP)
    plates.push({ x: px, z: cz, w: pw, d: pd })
    for (let j = 0; j < per && tiles.length < n; j++) {
      const c = j % cols
      const r = Math.floor(j / cols)
      tiles.push({ x: px + (c - (cols - 1) / 2) * CORE_PITCH, z: cz + (r - (rows - 1) / 2) * CORE_PITCH })
    }
  }
  return { tiles, plates }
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

export interface DiskSpace {
  mount: string
  size: number | null
  used: number | null
  free: number | null
  pct: number | null
  tone: Tone
}

/**
 * One volume's space from /api/host3d's disks (node-exporter's size and avail bytes, used_percent =
 * 100 * (1 - avail / size)). Used = size - avail, so used + free = size and used / size = used_percent: the three
 * numbers always agree with each other. Like `df`, "free" is what a normal user can still write.
 */
export function diskSpace(d: { mount?: string; size_bytes?: number | null; avail_bytes?: number | null; used_percent?: number | null }): DiskSpace {
  const size = d.size_bytes != null && d.size_bytes > 0 ? d.size_bytes : null
  let free = d.avail_bytes != null ? Math.max(0, d.avail_bytes) : null
  let pct = d.used_percent ?? null
  if (size != null && free != null) free = Math.min(free, size)
  if (pct == null && size != null && free != null) pct = 100 * (1 - free / size)
  const used = size != null && free != null ? size - free : size != null && pct != null ? (size * pct) / 100 : null
  if (free == null && size != null && used != null) free = size - used
  return { mount: d.mount ?? '?', size, used, free, pct, tone: diskTone(pct) }
}

/** A drum's two-line label: "/storage · 4.96 TB" over "4.12 TB used · 842 GB free · 83 %". */
export function drumLabel(d: Parameters<typeof diskSpace>[0]): { head: string; sub: string; tone: Tone } {
  const s = diskSpace(d)
  const pct = s.pct != null ? `${Math.round(s.pct)} %` : '— %'
  const head = s.size != null ? `${s.mount} · ${bytesSI(s.size)}` : s.mount
  const sub = s.size != null ? `${bytesSI(s.used)} used · ${bytesSI(s.free)} free · ${pct}` : `${pct} used`
  return { head, sub, tone: s.tone }
}

/**
 * The info panel's storage table: one row per volume, then a total across them when there is more than one with
 * a known size (the percentage of the total is by bytes, so /storage dominates it).
 */
export function storageRows(disks: any[] | null | undefined): { rows: DiskSpace[]; total: DiskSpace | null } {
  const rows = (disks ?? []).map(diskSpace)
  const known = rows.filter((r) => r.size != null && r.used != null && r.free != null)
  if (known.length < 2) return { rows, total: null }
  const size = known.reduce((t, r) => t + r.size!, 0)
  const used = known.reduce((t, r) => t + r.used!, 0)
  const free = known.reduce((t, r) => t + r.free!, 0)
  const pct = size > 0 ? (100 * used) / size : null
  return { rows, total: { mount: 'Total', size, used, free, pct, tone: diskTone(pct) } }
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
