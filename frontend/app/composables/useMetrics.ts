// /api/metrics/series (cp2-data): {series:[{name, points:[[unix_ts, value]]}], unit}

export interface Series {
  name: string
  points: [number, number | null][]
}
export type Range = '1h' | '6h' | '24h' | '7d'
export const RANGES: Range[] = ['1h', '6h', '24h', '7d']

export function useSeries(metric: MaybeRefOrGetter<string>, range: MaybeRefOrGetter<Range>, app?: MaybeRefOrGetter<string | null | undefined>) {
  const path = computed(() => {
    const q = new URLSearchParams({ metric: toValue(metric), range: toValue(range) })
    const a = app ? toValue(app) : null
    if (a) q.set('app', a)
    return `/api/metrics/series?${q}`
  })
  const interval = computed(() => (toValue(range) === '1h' ? 30_000 : 120_000))
  const api = useApi<{ series?: Series[]; unit?: string; source?: any }>(path, { interval: interval.value })
  const series = computed<Series[]>(() => (api.data.value?.series ?? []).filter((s) => s.points?.length))
  return {
    ...api,
    series,
    unit: computed(() => api.data.value?.unit ?? ''),
    /** First series as sparkline points (nulls dropped). */
    spark: computed(() => (series.value[0]?.points ?? []).filter((p) => p[1] != null) as [number, number][]),
  }
}
