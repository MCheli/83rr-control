// Helpers for the Front door panel (Cloudflare, last 24 hours).

/** Two-letter country code -> flag emoji; Cloudflare's special codes get a neutral globe. */
export function flag(code?: string | null): string {
  const c = (code ?? '').toUpperCase()
  if (!/^[A-Z]{2}$/.test(c) || c === 'XX' || c === 'T1') return '🌐'
  return String.fromCodePoint(...[...c].map((ch) => 0x1f1e6 + ch.charCodeAt(0) - 65))
}

let names: Intl.DisplayNames | null | undefined
/** "US" -> "United States"; Cloudflare's XX (unknown) and T1 (Tor) spelled out. */
export function countryName(code?: string | null): string {
  const c = (code ?? '').toUpperCase()
  if (!c || c === 'XX') return 'Unknown'
  if (c === 'T1') return 'Tor network'
  if (names === undefined) {
    try {
      names = new Intl.DisplayNames(['en'], { type: 'region' })
    } catch {
      names = null
    }
  }
  try {
    return names?.of(c) ?? c
  } catch {
    return c
  }
}

/** Rows with a 0-100 width relative to the largest value, for simple bar lists. */
export function bars<T>(rows: T[], value: (r: T) => number): (T & { width: number })[] {
  const max = Math.max(0, ...rows.map(value))
  return rows.map((r) => ({ ...r, width: max > 0 ? (value(r) / max) * 100 : 0 }))
}

/** 0.0421 -> "4.2%"; tiny but non-zero shares keep one significant digit. */
export function share(n?: number | null): string {
  if (n == null || Number.isNaN(n)) return '—'
  const p = n * 100
  if (p === 0) return '0%'
  if (p < 0.1) return '<0.1%'
  return `${p < 10 ? p.toFixed(1) : p.toFixed(0)}%`
}

/** The one-line state for a front door answer that isn't available yet. */
export function frontDoorUnavailable(d: any): string {
  if (d?.needs) return `Needs “${d.needs}” on the Cloudflare API token.`
  if (d?.limit) return `Not available on this Cloudflare plan: ${d.error ?? ''}`.trim()
  return d?.error ?? 'The action service has no Cloudflare API token yet.'
}
