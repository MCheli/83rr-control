// Alert incidents from /api/alerts/incidents: the server groups ntfy alerts (a failure and its
// recovery are one incident) and attaches the triage record the action service keeps for it.

export type TriageStatus = 'open' | 'investigating' | 'resolved' | 'ignored'

export interface TriageChange {
  status: TriageStatus
  from_status: TriageStatus
  note?: string
  set_by: string
  via?: string
  set_at: string
  audit_id?: number
}

export interface Triage extends Omit<TriageChange, 'from_status'> {
  incident_id: string
  history?: TriageChange[]
}

export interface IncidentAlert {
  id: string
  time: string
  epoch: number
  title?: string | null
  message?: string | null
  priority: number
  tags?: string[]
  click?: string | null
  source?: string
  recovery: boolean
}

export interface Incident {
  id: string
  title: string
  source: string
  first_at: string
  last_at: string
  first_epoch: number
  last_epoch: number
  count: number
  max_priority: number
  state: 'firing' | 'recovered' | 'quiet'
  recovered: boolean
  recovered_at?: string | null
  recovery_only?: boolean
  status: TriageStatus
  triage: Triage | null
  reviewed: boolean
  needs_review: boolean
  attention: boolean
  refired_after_review: boolean
  review_label: string
  alerts: IncidentAlert[]
  /** What the alert dispatcher did with it (null/absent: never sent to Claude). */
  dispatch?: IncidentDispatch | null
}

export interface IncidentDispatch {
  state: 'sent' | 'would_send' | 'held'
  mode: 'live' | 'dry'
  reason?: string
  at?: string | null
  session_url?: string | null
  fire_id?: number | null
}

/** The small "Sent to Claude" mark on an incident the dispatcher handled, or null. */
export function dispatchMark(i: Incident): { label: string; tone: string; title: string; href: string | null } | null {
  const d = i.dispatch
  if (!d) return null
  const when = d.at ? ` at ${d.at}` : ''
  if (d.state === 'sent') return { label: 'Sent to Claude', tone: 'accent', title: `Sent to the Alert responder routine${when}`, href: d.session_url || null }
  if (d.state === 'would_send') return { label: 'Would send', tone: 'muted', title: `Dry run: would have gone to Claude${when} (no routine configured yet)`, href: null }
  if (d.state === 'held') return { label: 'Held for Claude', tone: 'warn', title: `Waiting to go to Claude: ${d.reason || 'cap reached'}`, href: null }
  return null
}

export const STATUSES: TriageStatus[] = ['open', 'investigating', 'resolved', 'ignored']

export const STATUS_LABEL: Record<TriageStatus, string> = {
  open: 'Open',
  investigating: 'Investigating',
  resolved: 'Resolved',
  ignored: 'Ignored',
}

export const STATUS_HINT: Record<TriageStatus, string> = {
  open: 'Nobody has looked at it yet.',
  investigating: 'Someone is on it.',
  resolved: 'The cause is understood and fixed (or it fixed itself and that was checked).',
  ignored: 'Expected or harmless: deploy noise, a test, a known quirk.',
}

export function statusTone(s: TriageStatus): string {
  return { open: 'warn', investigating: 'info', resolved: 'ok', ignored: 'muted' }[s] ?? 'muted'
}

/** What happened by itself (firing / recovered / quiet), apart from whether anyone reviewed it. */
export function stateLabel(i: Incident): string {
  if (i.recovered) return i.recovery_only ? 'recovery only' : 'auto-recovered'
  return i.state === 'quiet' ? 'no recovery seen' : 'firing'
}

export function stateTone(i: Incident): string {
  if (i.recovered) return 'ok'
  return i.state === 'quiet' ? 'muted' : 'bad'
}

/** The newest failure's message (a recovery's "OK" says little about what went wrong). */
export function failureMessage(i: Incident): string {
  return (i.alerts.find((a) => !a.recovery) ?? i.alerts[0])?.message ?? ''
}

/** Needs a note before it can be saved with this status. */
export function needsNote(s: TriageStatus): boolean {
  return s === 'resolved' || s === 'ignored'
}

export function splitIncidents(list: Incident[]): { attention: Incident[]; reviewed: Incident[] } {
  const attention = list.filter((i) => i.attention)
  const reviewed = list
    .filter((i) => !i.attention)
    .sort((a, b) => (b.triage?.set_at ?? '').localeCompare(a.triage?.set_at ?? '') || b.last_epoch - a.last_epoch)
  return { attention, reviewed }
}

/**
 * The phone's alert list: incidents needing attention (priority ≥ 3, active in the last `hours`), still
 * firing first, then highest priority, then newest; and the reviewed ones, newest incident first (reviews
 * often land in one batch, so their review time says little about what to show first).
 */
export function phoneTriage(list: Incident[], nowMs = Date.now(), limit = 8, hours = 72) {
  const cutoff = nowMs / 1000 - hours * 3600
  const recent = list.filter((i) => i.last_epoch >= cutoff && i.max_priority >= 3)
  const { attention, reviewed } = splitIncidents(recent)
  const rank = (i: Incident) => (i.state === 'firing' && !i.recovered ? 0 : 1)
  attention.sort((a, b) => rank(a) - rank(b) || b.max_priority - a.max_priority || b.last_epoch - a.last_epoch)
  reviewed.sort((a, b) => b.last_epoch - a.last_epoch)
  return {
    open: attention.slice(0, limit),
    more: Math.max(0, attention.length - limit),
    reviewed: reviewed.slice(0, limit),
    reviewedTotal: reviewed.length,
  }
}

/** High-priority incidents still firing, active in the last hour and not reviewed (the status pill). */
export function recentHighIncidents(list: Incident[], nowMs = Date.now()): Incident[] {
  return list.filter((i) => i.attention && !i.recovered && i.max_priority >= 4 && nowMs / 1000 - i.last_epoch < 3600)
}
