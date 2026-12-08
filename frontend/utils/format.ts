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
    case 'True':
      return 'ok'
    case 'OutOfSync':
    case 'Progressing':
    case 'Pending':
    case 'Suspended':
    case 'Terminating':
      return 'warn'
    case 'Degraded':
    case 'Missing':
    case 'Failed':
    case 'Error':
    case 'CrashLoopBackOff':
    case 'ImagePullBackOff':
    case 'ErrImagePull':
      return 'bad'
    default:
      return 'muted'
  }
}

export function level(n?: number | null, warn = 75, bad = 90): string {
  if (n == null) return 'muted'
  return n >= bad ? 'bad' : n >= warn ? 'warn' : 'ok'
}
