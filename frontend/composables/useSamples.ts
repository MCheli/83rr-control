// Client-side history for the KPI sparklines that have no server series: every /api/summary result
// is sampled into a ring buffer (kept in sessionStorage so a reload doesn't start from nothing).
// When /api/metrics/series is connected, CPU and memory use it instead.

export interface Sample {
  t: number
  cpu?: number | null
  mem?: number | null
  disk?: number | null
  pods?: number | null
  restarting?: number | null
  healthy?: number | null
  synced?: number | null
  alerts?: number | null
}

const KEY = 'cp-samples-v1'
const MAX = 240
const samples = ref<Sample[]>([])
let started = false

function load() {
  try {
    const raw = sessionStorage.getItem(KEY)
    if (raw) samples.value = JSON.parse(raw).filter((s: Sample) => Date.now() - s.t < 6 * 3600_000)
  } catch {}
}

export function useSamples() {
  if (!started && import.meta.client) {
    started = true
    load()
    const { entry } = useApi<any>('/api/summary', { interval: 15_000 })
    watch(
      () => entry.value.updatedAt,
      () => {
        const s = entry.value.data
        if (!s) return
        const next: Sample = {
          t: Date.now(),
          cpu: s.host?.cpu_percent ?? null,
          mem: s.host?.memory_percent ?? null,
          disk: s.host?.disk_max_percent ?? null,
          pods: s.pods?.total ?? null,
          restarting: s.pods?.restarting ?? null,
          healthy: s.apps?.healthy ?? null,
          synced: s.apps?.synced ?? null,
          alerts: s.alerts?.last_24h ?? null,
        }
        samples.value = [...samples.value, next].slice(-MAX)
        try {
          sessionStorage.setItem(KEY, JSON.stringify(samples.value))
        } catch {}
      },
    )
  }
  return samples
}

export function samplePoints(list: Sample[], key: keyof Sample): [number, number][] {
  return list.filter((s) => s[key] != null).map((s) => [s.t / 1000, s[key] as number])
}
