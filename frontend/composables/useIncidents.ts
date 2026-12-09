// Alert incidents with their triage (/api/alerts/incidents), and the one way to change a triage:
// POST with the X-CSRF-Token from /api/me. The server forwards it to the action service, which
// stores it and writes the audit row (Activity tab).

import type { Src } from '~/composables/useApi'
import type { Incident, Triage, TriageStatus } from '~/utils/incidents'

export interface IncidentList {
  incidents: Incident[]
  counts: Record<string, number>
  source?: Src
  triage_source?: { available: boolean; error?: string | null }
  days: number
}

export function useIncidents(days: MaybeRefOrGetter<number> = 7, opts: { interval?: number } = {}) {
  const api = useApi<IncidentList>(() => `/api/alerts/incidents?days=${toValue(days)}`, { interval: opts.interval ?? 30_000 })
  const list = computed<Incident[]>(() => api.data.value?.incidents ?? [])
  return { ...api, list }
}

export interface TriageResult {
  status: 'ok' | 'error'
  detail?: string
  audit_id?: number
  record?: Triage
}

export async function setTriage(incident: Incident, status: TriageStatus, note: string): Promise<TriageResult> {
  const me = await fetch('/api/me', { cache: 'no-store', credentials: 'same-origin' }).then((r) => (r.ok ? r.json() : null))
  if (!me?.signed_in) {
    toast('bad', 'Not signed in', 'Sign in with Google to review alerts.')
    return { status: 'error', detail: 'Not signed in' }
  }
  let data: any = null
  try {
    const r = await fetch(`/api/alerts/incidents/${encodeURIComponent(incident.id)}/triage`, {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': me.csrf_token ?? '' },
      body: JSON.stringify({ status, note }),
    })
    try {
      data = await r.json()
    } catch {}
    if (!r.ok) {
      toast('bad', 'Review not saved', data?.detail || `HTTP ${r.status}`, 10_000)
      return { status: 'error', detail: data?.detail || `HTTP ${r.status}` }
    }
  } catch (e: any) {
    toast('bad', 'Review not saved', e?.message ?? 'network error', 10_000)
    return { status: 'error', detail: e?.message }
  }
  toast('ok', `Marked ${status}`, `${incident.title}${data?.audit_id ? ` · audit #${data.audit_id}` : ''}`)
  await refreshAll()
  return { status: 'ok', ...data }
}
