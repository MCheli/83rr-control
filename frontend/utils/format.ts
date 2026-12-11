export function ago(iso?: string | null, now: number = Date.now()): string {
  if (!iso) return '—'
  const t = Date.parse(iso)
  if (Number.isNaN(t)) return '—'
  return duration(Math.max(0, (now - t) / 1000)) + ' ago'
}

export function duration(seconds?: number | null): string {
  if (seconds == null) return '—'
  const s = Math.round(seconds)
  if (s < 60) return `${s}s`
  const m = Math.floor(s / 60)
  if (m < 60) return `${m}m`
  const h = Math.floor(m / 60)
  if (h < 48) return `${h}h ${m % 60}m`
  return `${Math.floor(h / 24)}d ${h % 24}h`
}

export function bytes(n?: number | null): string {
  if (n == null) return '—'
  const units = ['B', 'KiB', 'MiB', 'GiB', 'TiB']
  let i = 0
  let v = n
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024
    i++
  }
  return `${v >= 100 || i === 0 ? v.toFixed(0) : v.toFixed(1)} ${units[i]}`
}

/**
 * Bytes in decimal units (1000-based: kB, MB, GB, TB), three significant figures, the way `df -H` and disk
 * makers count: 4.96e12 -> "4.96 TB", 842e9 -> "842 GB", 99.96e9 -> "100 GB", 999.7e9 -> "1.00 TB".
 */
export function bytesSI(n?: number | null): string {
  if (n == null || !Number.isFinite(n)) return '—'
  const units = ['B', 'kB', 'MB', 'GB', 'TB', 'PB']
  let i = 0
  let v = Math.abs(n)
  while (v >= 1000 && i < units.length - 1) {
    v /= 1000
    i++
  }
  // 999.7 rounds to "1.00e+3" at three figures: carry it into the next unit.
  if (i > 0 && i < units.length - 1 && Number(v.toPrecision(3)) >= 1000) {
    v /= 1000
    i++
  }
  const s = i === 0 ? String(Math.round(v)) : v.toPrecision(3)
  return `${n < 0 ? '-' : ''}${s} ${units[i]}`
}

export function rate(n?: number | null): string {
  return n == null ? '—' : `${bytes(n)}/s`
}

export function pct(n?: number | null): string {
  return n == null ? '—' : `${n.toFixed(0)}%`
}

export function cores(n?: number | null): string {
  if (n == null) return '—'
  return n < 0.01 ? `${(n * 1000).toFixed(1)}m` : n < 1 ? `${(n * 1000).toFixed(0)}m` : n.toFixed(2)
}

export function when(iso?: string | null): string {
  if (!iso) return '—'
  const d = new Date(iso)
  return d.toLocaleString(undefined, {
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  })
}

// Tone for a status word: ok / warn / bad / muted.
export function tone(status?: string | null): string {
  switch (status) {
    case 'Synced':
    case 'Healthy':
    case 'Running':
    case 'Succeeded':
    case 'Finished': // a finished agent run whose pod failed (its result is on the Sessions page)
    case 'True':
    case 'up':
    case 'ok':
    case 'success':
    case 'succeeded':
    case 'passed':
      return 'ok'
    case 'OutOfSync':
    case 'Progressing':
    case 'Pending':
    case 'Suspended':
    case 'Terminating':
    case 'pending':
    case 'paused':
    case 'running':
    case 'warning':
    case 'stale':
    case 'never ran':
      return 'warn'
    case 'maintenance':
      return 'info'
    case 'Degraded':
    case 'Missing':
    case 'Failed':
    case 'Error':
    case 'CrashLoopBackOff':
    case 'ImagePullBackOff':
    case 'ErrImagePull':
    case 'down':
    case 'error':
    case 'failed':
    case 'failure':
      return 'bad'
    default:
      return 'muted'
  }
}

export function worst(...tones: string[]): string {
  if (tones.includes('bad')) return 'bad'
  if (tones.includes('warn')) return 'warn'
  if (tones.includes('ok')) return 'ok'
  return 'muted'
}

export function num(n?: number | null, digits = 0): string {
  if (n == null || Number.isNaN(n)) return '—'
  return n.toLocaleString(undefined, { maximumFractionDigits: digits, minimumFractionDigits: digits })
}

/** "ghcr.io/mcheli/app=ghcr.io/mcheli/app:latest@sha256:abcd…" → "app:latest@abcd123" */
export function shortImage(img?: string | null): string {
  if (!img) return '—'
  const ref = img.includes('=') ? img.split('=').pop()! : img
  const last = ref.split('/').pop()!
  const [nameTag, digest] = last.split('@')
  return digest ? `${nameTag}@${digest.replace('sha256:', '').slice(0, 7)}` : nameTag
}

export function dayKey(iso?: string | null): string {
  if (!iso) return ''
  const d = new Date(iso)
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
}

export function dayLabel(key: string): string {
  const today = dayKey(new Date().toISOString())
  const y = new Date(Date.now() - 86400_000)
  if (key === today) return 'Today'
  if (key === dayKey(y.toISOString())) return 'Yesterday'
  const [yy, mm, dd] = key.split('-').map(Number)
  return new Date(yy, mm - 1, dd).toLocaleDateString(undefined, { weekday: 'long', month: 'short', day: 'numeric' })
}

export function clock(iso?: string | null): string {
  if (!iso) return '—'
  return new Date(iso).toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' })
}

/** Accepts ISO strings or unix seconds/millis. */
export function toIso(v?: string | number | null): string | null {
  if (v == null || v === '') return null
  if (typeof v === 'number') return new Date(v < 1e12 ? v * 1000 : v).toISOString()
  return v
}

export function upper(s?: string | null): string {
  return s ? s.charAt(0).toUpperCase() + s.slice(1) : ''
}

export function level(n?: number | null, warn = 75, bad = 90): string {
  if (n == null) return 'muted'
  return n >= bad ? 'bad' : n >= warn ? 'warn' : 'ok'
}
