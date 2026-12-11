// Tolerant readers for payloads whose exact field names may still settle (cp2-data endpoints).

/** Percent from either a 0..1 fraction or a 0..100 number. */
export function asPct(v?: number | null): number | null {
  if (v == null || Number.isNaN(Number(v))) return null
  const n = Number(v)
  return n <= 1 ? n * 100 : n
}

/** [[ts, v]] | [{t|ts|time, v|value|ping}] | [v, v, …] → [ts, v][] */
export function asPoints(raw: any): [number, number][] {
  if (!Array.isArray(raw)) return []
  return raw
    .map((p: any, i: number): [number, number] | null => {
      if (Array.isArray(p)) return [Number(p[0]), Number(p[1])]
      if (typeof p === 'number') return [i, p]
      if (p && typeof p === 'object') {
        const t = p.t ?? p.ts ?? p.time ?? p.at ?? i
        const v = p.v ?? p.value ?? p.ping ?? p.latency_ms ?? p.ms
        if (v == null) return null
        return [typeof t === 'string' ? Date.parse(t) / 1000 : Number(t), Number(v)]
      }
      return null
    })
    .filter((p): p is [number, number] => !!p && Number.isFinite(p[1]))
}

/** First array found under any of `keys` (or the payload itself when it is an array). */
export function listOf(data: any, ...keys: string[]): any[] {
  if (Array.isArray(data)) return data
  for (const k of keys) if (Array.isArray(data?.[k])) return data[k]
  return []
}
