// Shared, polled GET cache. Every page asks for the paths it needs; one poller per path runs while
// at least one component uses it, and the last result stays cached so navigating back is instant.
//
// A call that 404s, or answers {available:false} at the top level, is "not connected" (an endpoint
// another session has not shipped yet, or a source that is switched off): pages show a tidy empty
// state and light up by themselves once the endpoint exists.

export type Src = { available: boolean; stale?: boolean; error?: string | null; fetched_at?: number }
export type ApiStatus = 'loading' | 'ok' | 'notConnected' | 'error'

export interface ApiEntry<T = any> {
  data: T | null
  status: ApiStatus
  error: string | null
  httpStatus: number | null
  updatedAt: number | null
}

const DEFAULT_INTERVAL = 30_000
const entries = reactive<Record<string, ApiEntry>>({})
const pollers = new Map<string, { users: number; timer?: ReturnType<typeof setInterval>; inflight?: Promise<void> }>()

function entry(path: string): ApiEntry {
  if (!entries[path]) entries[path] = { data: null, status: 'loading', error: null, httpStatus: null, updatedAt: null }
  return entries[path]
}

export async function fetchPath(path: string): Promise<void> {
  const p = pollers.get(path)
  if (p?.inflight) return p.inflight
  const run = (async () => {
    const e = entry(path)
    try {
      const r = await fetch(path, { cache: 'no-store', credentials: 'same-origin', headers: { Accept: 'application/json' } })
      e.httpStatus = r.status
      if (r.status === 404 || r.status === 501) {
        e.status = 'notConnected'
        e.error = null
        e.data = null
        return
      }
      const type = r.headers.get('content-type') || ''
      if (!type.includes('json')) {
        // The SPA fallback answers unknown non-/api paths with index.html: not connected either.
        e.status = 'notConnected'
        e.data = null
        return
      }
      const body = await r.json()
      if (!r.ok) {
        e.status = 'error'
        e.error = (body && (body.detail || body.error)) || `HTTP ${r.status}`
        return
      }
      e.data = body
      e.status = body && typeof body === 'object' && !Array.isArray(body) && body.available === false ? 'notConnected' : 'ok'
      e.error = body?.error ?? null
      e.updatedAt = Date.now()
    } catch (err: any) {
      e.status = e.data ? 'ok' : 'error'
      e.error = err?.message || 'network error'
    }
  })()
  if (p) p.inflight = run
  try {
    await run
  } finally {
    if (p) p.inflight = undefined
  }
}

/** Poll `path` while the calling component is mounted. `path` may be a getter (re-subscribes on change). */
export function useApi<T = any>(path: MaybeRefOrGetter<string | null>, opts: { interval?: number } = {}) {
  const interval = opts.interval ?? DEFAULT_INTERVAL
  const current = ref<string | null>(null)

  function subscribe(p: string) {
    let s = pollers.get(p)
    if (!s) {
      s = { users: 0 }
      pollers.set(p, s)
    }
    s.users++
    if (!s.timer) {
      fetchPath(p)
      s.timer = setInterval(() => {
        if (document.visibilityState !== 'hidden') fetchPath(p)
      }, interval)
    }
  }
  function unsubscribe(p: string) {
    const s = pollers.get(p)
    if (!s) return
    s.users--
    if (s.users <= 0) {
      clearInterval(s.timer)
      pollers.delete(p)
    }
  }

  onMounted(() => {
    watch(
      () => toValue(path),
      (p, old) => {
        if (old) unsubscribe(old)
        current.value = p ?? null
        if (p) subscribe(p)
      },
      { immediate: true },
    )
  })
  onBeforeUnmount(() => {
    if (current.value) unsubscribe(current.value)
  })

  const e = computed<ApiEntry<T>>(() => {
    const p = current.value ?? toValue(path)
    return (p ? entry(p) : { data: null, status: 'loading', error: null, httpStatus: null, updatedAt: null }) as ApiEntry<T>
  })
  return {
    entry: e,
    data: computed(() => e.value.data as T | null),
    status: computed(() => e.value.status),
    loading: computed(() => e.value.status === 'loading' && !e.value.data),
    refresh: () => (current.value ? fetchPath(current.value) : Promise.resolve()),
  }
}

/** Re-fetch every path somebody is watching (the top bar's refresh button, after an action). */
export function refreshAll() {
  return Promise.all([...pollers.keys()].map((p) => fetchPath(p)))
}

export function lastUpdated(): number | null {
  let max: number | null = null
  for (const e of Object.values(entries)) if (e.updatedAt && (!max || e.updatedAt > max)) max = e.updatedAt
  return max
}

/** True when the endpoint is missing or its payload says its (only) source is not available. */
export function isDisconnected(e: { status: ApiStatus; data: any }): boolean {
  return e.status === 'notConnected' || (e.status === 'ok' && e.data?.source?.available === false)
}

export function sourceNote(src?: Src | null): string | null {
  if (!src) return null
  if (!src.available) return `Unavailable: ${src.error ?? 'unknown error'}`
  if (src.stale) return `Showing last good data (${src.error ?? 'source failing'})`
  return null
}
