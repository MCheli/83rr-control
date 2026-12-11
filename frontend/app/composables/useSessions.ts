// The Sessions section's data (utils/sessions.ts for how it reads). Signed out, the paths are null, so
// nothing is fetched; signed in, the overview polls every 5 s while the tab is visible (useApi skips
// hidden tabs) and one session's detail polls while that session is live.

export function useSessions() {
  const { signedIn, me, meStatus, authAvailable } = useAuth()
  const api = useApi<SessionsState>(() => sessionsPath(signedIn.value), { interval: SESSIONS_POLL_MS })
  return {
    signedIn,
    me,
    meStatus,
    authAvailable,
    /** /api/me has answered (so the signed-out card doesn't flash while it loads). */
    authKnown: computed(() => meStatus.value !== 'loading'),
    state: api.data,
    status: api.status,
    error: computed(() => api.entry.value.error),
    loading: api.loading,
    refresh: api.refresh,
  }
}

/** One session; polls every 5 s while it runs, every 60 s otherwise. */
export function useSessionDetail(name: MaybeRefOrGetter<string>, liveRef: MaybeRefOrGetter<boolean>) {
  const { signedIn } = useAuth()
  const path = computed(() => sessionsPath(signedIn.value, toValue(name)))
  const data = ref<any>(null)
  const error = ref<string | null>(null)
  const loading = ref(false)
  let at = 0
  let timer: ReturnType<typeof setInterval> | undefined

  async function load(force = false) {
    const p = path.value
    if (!p || loading.value) return
    if (!force && Date.now() - at < (toValue(liveRef) ? SESSIONS_POLL_MS - 500 : 60_000)) return
    loading.value = true
    try {
      const r = await fetch(p, { cache: 'no-store', credentials: 'same-origin', headers: { Accept: 'application/json' } })
      const body = await r.json().catch(() => null)
      if (p !== path.value) return // navigated to another session meanwhile
      if (!r.ok) throw new Error(body?.detail || `HTTP ${r.status}`)
      data.value = body
      error.value = null
    } catch (e: any) {
      error.value = e?.message || 'network error'
    } finally {
      loading.value = false
      at = Date.now()
    }
  }

  onMounted(() => {
    watch(path, () => {
      data.value = null
      error.value = null
      at = 0
      load(true)
    }, { immediate: true })
    timer = setInterval(() => {
      if (document.visibilityState !== 'hidden') load()
    }, 1000)
  })
  onBeforeUnmount(() => clearInterval(timer))
  return { data, error, loading, reload: () => load(true) }
}

/** Now, ticking every second while the component is mounted (running sessions count up live). */
export function useSecondClock() {
  const now = ref(Date.now())
  let timer: ReturnType<typeof setInterval> | undefined
  onMounted(() => (timer = setInterval(() => (now.value = Date.now()), 1000)))
  onBeforeUnmount(() => clearInterval(timer))
  return now
}

/** Elapsed since `iso` in the section's words ("3 min 05 s"). */
export const since = (iso: string | null | undefined, now: number) => {
  const v = iso ? Date.parse(iso) : NaN
  return Number.isNaN(v) ? '' : longDur((now - v) / 1000)
}

async function post(path: string): Promise<{ ok: boolean; status: number; body: any }> {
  const me = await fetch('/api/me', { cache: 'no-store', credentials: 'same-origin' }).then((r) => (r.ok ? r.json() : null))
  if (!me?.signed_in) return { ok: false, status: 401, body: { message: 'Not signed in' } }
  const r = await fetch(path, { method: 'POST', credentials: 'same-origin', headers: { 'X-CSRF-Token': me.csrf_token ?? '' } })
  const body = await r.json().catch(() => ({}))
  return { ok: r.ok, status: r.status, body }
}

/** Start the permission check now (session-dispatch keeps a 30-minute cooldown). */
export function runPermissionCheck() {
  return post('/api/sessions/checks/run')
}

/** Ask session-dispatch to re-poll the Mac mini now, then refresh what's on screen. */
export async function refreshSessions() {
  await post('/api/sessions/refresh')
  await fetchPath('/api/sessions')
}
