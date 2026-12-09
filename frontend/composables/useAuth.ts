// Sign-in state (/api/me) and the action catalog (/api/actions/catalog), both from cp2-actions.
// Until those endpoints exist the UI simply shows "Sign in" as unavailable and hides every action.

export interface Me {
  signed_in: boolean
  email?: string | null
  name?: string | null
  picture?: string | null
  csrf_token?: string | null
  configured?: boolean
}
export interface Revision {
  id: string | number
  revision?: string | null
  image?: string | null
  deployed_at?: string | null
}
export interface CatalogApp {
  actions: string[]
  revisions?: Revision[]
  autosync?: boolean | null
  pinned?: boolean
  protected?: boolean
  pinned_revision?: string | null
  error?: string
}
export interface ActionResult {
  audit_id?: string | number
  status: 'ok' | 'error' | 'pending'
  detail?: string
}

export function useAuth() {
  const me = useApi<Me>('/api/me', { interval: 60_000 })
  const signedIn = computed(() => !!me.data.value?.signed_in)
  const catalog = useApi<{ apps: Record<string, CatalogApp> }>(() => (signedIn.value ? '/api/actions/catalog' : null), {
    interval: 30_000,
  })
  return {
    me: me.data,
    meStatus: me.status,
    signedIn,
    /** /api/me answers and Google sign-in is configured on the server. */
    authAvailable: computed(() => me.status.value === 'ok' && me.data.value?.configured !== false),
    catalog: catalog.data,
    refreshCatalog: catalog.refresh,
  }
}

/** Same-window link to Google sign-in that comes back to the current page (the server checks `next`). */
export function useLoginHref() {
  const route = useRoute()
  return computed(() => `/auth/login?next=${encodeURIComponent(route.fullPath || '/')}`)
}

export async function runAction(app: string, action: string, body: { revision_id?: string | number; reason?: string } = {}) {
  const me = await fetch('/api/me', { cache: 'no-store', credentials: 'same-origin' }).then((r) => (r.ok ? r.json() : null))
  if (!me?.signed_in) return { status: 'error', detail: 'Not signed in' } as ActionResult
  const r = await fetch(`/api/actions/${encodeURIComponent(app)}/${encodeURIComponent(action)}`, {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': me.csrf_token ?? '' },
    body: JSON.stringify(body),
  })
  let data: any = null
  try {
    data = await r.json()
  } catch {}
  if (!r.ok) return { status: 'error', detail: data?.detail || `HTTP ${r.status}`, audit_id: data?.audit_id } as ActionResult
  return (data ?? { status: 'ok' }) as ActionResult
}

export async function signOut() {
  const me = await fetch('/api/me', { cache: 'no-store', credentials: 'same-origin' }).then((r) => (r.ok ? r.json() : null))
  await fetch('/auth/logout', {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'X-CSRF-Token': me?.csrf_token ?? '' },
  })
  await fetchPath('/api/me')
}
