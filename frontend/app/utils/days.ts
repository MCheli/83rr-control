export interface DayBar {
  key: string
  label: string
  parts: { tone: string; n: number }[]
}

/** One bar per calendar day for the last `days` days, stacking `tones` in the given order. */
export function dayBuckets<T>(items: T[], days: number, iso: (x: T) => string | null | undefined, toneOf: (x: T) => string, tones: string[]): DayBar[] {
  const out: DayBar[] = []
  const today = new Date()
  for (let i = days - 1; i >= 0; i--) {
    const d = new Date(today.getFullYear(), today.getMonth(), today.getDate() - i)
    const key = dayKey(d.toISOString())
    out.push({ key, label: d.toLocaleDateString(undefined, { month: 'short', day: 'numeric' }), parts: tones.map((t) => ({ tone: t, n: 0 })) })
  }
  const byKey = new Map(out.map((b) => [b.key, b]))
  for (const x of items) {
    const b = byKey.get(dayKey(iso(x)))
    const part = b?.parts.find((p) => p.tone === toneOf(x))
    if (part) part.n++
  }
  return out
}
