// The Sessions section: how session-dispatch's status data reads (pages/sessions/*). Pure functions,
// so node --test can check them with fixtures (tests/sessions.test.ts). The shapes are session-dispatch's
// status API (MCheli/session-dispatch app/status.py), proxied by the backend at /api/sessions*.

export type Level = 'ok' | 'warn' | 'fail' | 'unknown'
export interface Verdict {
  level: Level
  text: string
}
export interface SessionRow {
  name: string
  state?: string
  workdir?: string
  at?: string
  model?: string
  permission_mode?: string
  parent?: string
  task_id?: string
  bg_id?: string
  mode?: string
  stale_state?: string
  /** For a blocked session: the Tasks follow-up the Mac mini filed for it (bus-gateway blocked-followups). */
  followup?: Followup
  [k: string]: unknown
}
export interface Followup {
  item: number
  status: string
  note?: string
  filed_at?: string
}
export interface CheckResult {
  id: string
  what: string
  allowed: boolean | null
  exit: number | null
  result: string
  ok: boolean
}
export interface CanaryRun {
  id: number
  name: string
  trigger: 'schedule' | 'manual' | string
  started_at: string
  finished_at?: string | null
  state: 'running' | 'done' | 'failed' | string
  summary?: string | null
  results?: CheckResult[] | null
}
export interface CacheEntry {
  at?: string
  ok?: boolean
  ms?: number
  result?: any
  error?: string
  error_at?: string
}
export interface SessionsState {
  at?: string
  polling?: { watched?: boolean; health_s?: number; sessions_s?: number; doctor_s?: number }
  cache?: Record<string, CacheEntry>
  calls?: { at: string; tool: string; source: string; ok: boolean; ms: number; error?: string | null }[]
  canary?: { running: boolean; runs: CanaryRun[]; every_h: number; checks: { id: string; what: string; how: string }[] }
  verdicts?: Record<string, Verdict>
}

/** Polled every 5 s while a Sessions page is open and visible, as the old status page did. */
export const SESSIONS_POLL_MS = 5000

/** The API path, or null when signed out: then the section fetches nothing. */
export function sessionsPath(signedIn: boolean, name?: string | null): string | null {
  if (!signedIn) return null
  if (name === undefined) return '/api/sessions'
  return name && SESSION_NAME.test(name) ? `/api/sessions/${encodeURIComponent(name)}` : null
}

export const SESSION_NAME = /^[a-z0-9][a-z0-9-]{0,63}$/

/** Sign-in link that comes back to `path` (the server re-checks `next`). */
export function sessionsLoginHref(path: string): string {
  return `/auth/login?next=${encodeURIComponent(path || '/sessions')}`
}

// ── sessions ────────────────────────────────────────────────────────────

const RUNNING = new Set(['working', 'running', 'busy', 'starting', 'active', 'spawning', 'thinking'])
// Live and paused on a question (a person can answer it in the session).
const WAITING = new Set(['waiting', 'needs_input', 'needs-input', 'paused'])
const FINISHED = new Set(['done', 'idle', 'finished', 'completed', 'reported', 'success'])

// A blocked session has ended its turn with "STATUS: blocked": nothing runs, but someone has to act. It
// counts as needing attention until its Tasks follow-up is done (finished, superseded or handed to Mark),
// then it reads as resolved. Neither counts as running.
export type Phase = 'running' | 'waiting' | 'blocked' | 'resolved' | 'finished' | 'stopped' | 'ended' | 'other' | 'unknown'

const followupDone = (row?: { followup?: Followup | null } | null) => ['done', 'completed'].includes(String(row?.followup?.status ?? ''))

export function sessionPhase(row?: { state?: string; followup?: Followup | null } | null): Phase {
  const st = String(row?.state ?? '').toLowerCase()
  if (RUNNING.has(st)) return 'running'
  if (WAITING.has(st)) return 'waiting'
  if (st === 'blocked') return followupDone(row) ? 'resolved' : 'blocked'
  if (FINISHED.has(st)) return 'finished'
  if (st === 'stopped') return 'stopped'
  if (st === 'gone') return 'ended'
  return st ? 'other' : 'unknown'
}

/** Label and tone (83rr control's tone names) for a session's state. */
export function phaseBadge(row?: { state?: string; followup?: Followup | null } | null): { label: string; tone: string; live: boolean } {
  const p = sessionPhase(row)
  const map: Record<Phase, [string, string]> = {
    running: ['Running', 'accent'],
    waiting: ['Waiting', 'warn'],
    blocked: ['Blocked', 'bad'],
    resolved: ['Resolved', 'muted'],
    finished: ['Finished', 'ok'],
    ended: ['Ended', 'muted'],
    stopped: ['Stopped', 'muted'],
    other: [String(row?.state ?? ''), 'muted'],
    unknown: ['Unknown', 'muted'],
  }
  const [label, tone] = map[p]
  return { label, tone, live: p === 'running' }
}

export const isCheckSession = (row: { name?: string }) => String(row.name ?? '').startsWith('perm-check-')
/** A session session-dispatch runs as a Job on the server's k3s (bus_spawn where="k3s"), not on the Mac mini. */
export const isK3s = (row: { where?: unknown }) => row.where === 'k3s'
export const isLive = (row?: { state?: string } | null) => ['running', 'waiting'].includes(sessionPhase(row))
/** Blocked and not yet resolved: someone has to act. */
export const needsAttention = (row?: { state?: string; followup?: Followup | null } | null) => sessionPhase(row) === 'blocked'

/** What a blocked session's follow-up says, in a few words: "Tasks #412, open" or "Tasks #412, done: superseded by …". */
export function followupText(row?: { state?: string; followup?: Followup | null } | null): string {
  const p = sessionPhase(row)
  if (p !== 'blocked' && p !== 'resolved') return ''
  const f = row?.followup
  if (!f) return 'No follow-up filed yet'
  const word = followupDone(row) ? 'done' : String(f.status || 'open').replace(/_/g, ' ')
  return `Tasks #${f.item}, ${word}${f.note ? `: ${f.note}` : ''}`
}

const t = (iso?: string | null) => {
  const v = iso ? Date.parse(iso) : NaN
  return Number.isNaN(v) ? 0 : v
}

export function cached<T = any>(s: SessionsState | null | undefined, name: string): T | null {
  const e = s?.cache?.[name]
  return e && e.result !== undefined ? (e.result as T) : null
}

/** Sessions from bus_sessions: live ones first, then newest first. */
export function sessionRows(s: SessionsState | null | undefined): SessionRow[] {
  const r = cached<{ session_bus?: SessionRow[] }>(s, 'bus_sessions')
  const rows = (Array.isArray(r?.session_bus) ? r!.session_bus : []).filter((x) => x && x.name)
  const rank = (r: SessionRow) => (isLive(r) ? 2 : needsAttention(r) ? 1 : 0)
  return rows.slice().sort((a, b) => rank(b) - rank(a) || t(b.at) - t(a.at))
}

export const SESSION_FILTERS: { key: string; label: string; match: (r: SessionRow) => boolean }[] = [
  { key: 'all', label: 'All', match: () => true },
  { key: 'running', label: 'Running', match: (r) => sessionPhase(r) === 'running' },
  { key: 'waiting', label: 'Waiting', match: (r) => sessionPhase(r) === 'waiting' },
  { key: 'blocked', label: 'Blocked', match: needsAttention },
  { key: 'finished', label: 'Finished', match: (r) => ['finished', 'ended', 'resolved'].includes(sessionPhase(r)) },
  { key: 'stopped', label: 'Stopped', match: (r) => sessionPhase(r) === 'stopped' },
  { key: 'k3s', label: 'On k3s', match: isK3s },
  { key: 'checks', label: 'Permission checks', match: isCheckSession },
]

export function filterSessions(rows: SessionRow[], key: string, q: string): SessionRow[] {
  const f = SESSION_FILTERS.find((x) => x.key === key)?.match ?? (() => true)
  const n = q.trim().toLowerCase()
  return rows
    .filter(f)
    .filter((r) => !n || [r.name, r.workdir, r.model, r.task_id, r.parent, r.permission_mode, r.where, r.backend].some((x) => String(x ?? '').toLowerCase().includes(n)))
}

export const basename = (p?: unknown) => (typeof p === 'string' ? p.replace(/\/+$/, '').split('/').pop() ?? '' : '')

// ── health in plain words ───────────────────────────────────────────────

export const AREAS: { key: string; name: string; fix: string }[] = [
  { key: 'dispatcher', name: 'Server reaches the Mac mini', fix: "The server couldn't get an answer from the Mac mini over ssh. Check that the Mac mini is awake and on the network." },
  { key: 'gateway', name: 'Mac mini gateway', fix: "The gateway is the Mac mini's gatekeeper. If it's older than this page, run bus-gateway's install.sh on the Mac mini." },
  { key: 'claude_cli', name: 'Claude Code on the Mac mini', fix: "Claude Code didn't answer the health call or timed out recently. Sessions may fail to start until it does." },
  { key: 'claude_health', name: 'Mac mini self-check', fix: "The Mac mini's own 15-minute check found a problem. The Mac mini page shows which check." },
  { key: 'permissions', name: 'Permission check', fix: 'A step that real sessions need was refused or failed. The Permission checks page shows which and why.' },
]

export function verdict(s: SessionsState | null | undefined, key: string): Verdict {
  return s?.verdicts?.[key] ?? { level: 'unknown', text: 'Not checked yet.' }
}

/** 83rr control tone for a verdict level. */
export const levelTone = (l?: string) => ({ ok: 'ok', warn: 'warn', fail: 'bad' })[l ?? ''] ?? 'muted'
export const levelWord = (l?: string) => ({ ok: 'working', warn: 'needs a look', fail: 'broken' })[l ?? ''] ?? 'not checked yet'

export function problems(s: SessionsState | null | undefined) {
  return AREAS.map((a) => ({ ...a, ...verdict(s, a.key) })).filter((v) => v.level === 'fail' || v.level === 'warn')
}

export function sessionsHeadline(s: SessionsState | null | undefined): { level: Level; text: string } {
  if (!s) return { level: 'unknown', text: 'Loading…' }
  const p = problems(s)
  if (!p.length) {
    const n = sessionRows(s).filter((r) => sessionPhase(r) === 'running').length
    return { level: 'ok', text: 'All working' + (n ? ` · ${plural(n, 'session')} running` : '') }
  }
  const level: Level = p.some((x) => x.level === 'fail') ? 'fail' : 'warn'
  return { level, text: p.length === 1 ? `${p[0].name}: ${p[0].text}` : `${plural(p.length, 'problem')}: ${p.map((x) => x.name).join(', ')}` }
}

export const plural = (n: number, one: string, many?: string) => `${n} ${n === 1 ? one : (many ?? one + 's')}`

// ── permission checks ───────────────────────────────────────────────────

/** Permission-check runs, newest first by start time (not trusting the API's order). */
export function canaryRuns(s: SessionsState | null | undefined): CanaryRun[] {
  return (s?.canary?.runs ?? []).slice().sort((a, b) => t(b.started_at) - t(a.started_at) || b.id - a.id)
}

export function latestRun(s: SessionsState | null | undefined): CanaryRun | null {
  return canaryRuns(s).find((r) => r.state !== 'running') ?? null
}

export function checkScore(run: CanaryRun | null): { passed: number; total: number } | null {
  if (!run?.results) return null
  return { passed: run.results.filter((c) => c.ok).length, total: run.results.length }
}

/** How one check reads: passed, refused (by permissions), not run, failed. */
export function checkOutcome(c?: CheckResult | null): { word: string; tone: string } {
  if (!c) return { word: 'not in this run', tone: 'muted' }
  if (c.ok) return { word: 'passed', tone: 'ok' }
  if (c.allowed === false) return { word: 'refused', tone: 'bad' }
  if (c.allowed === null) return { word: 'not run', tone: 'muted' }
  return { word: 'failed', tone: 'warn' }
}

export function runOutcome(r: CanaryRun): { word: string; tone: string } {
  if (r.state === 'running') return { word: 'running', tone: 'accent' }
  if (r.state === 'failed') return { word: 'failed', tone: 'bad' }
  return r.results?.every((x) => x.ok) ? { word: 'all passed', tone: 'ok' } : { word: 'some failed', tone: 'bad' }
}

/** The history grid: one row per check id, one column per finished run (newest first, at most 14). */
export function checkMatrix(s: SessionsState | null | undefined) {
  const runs = canaryRuns(s).filter((r) => r.results).slice(0, 14)
  const checks = s?.canary?.checks ?? []
  return {
    runs,
    rows: checks.map((c) => ({ id: c.id, what: c.what, cells: runs.map((r) => checkOutcome(r.results!.find((x) => x.id === c.id))) })),
  }
}

// ── one session ─────────────────────────────────────────────────────────

export const gitWord = (st: string) => ({ M: 'modified', A: 'added', D: 'deleted', R: 'renamed', '??': 'new, untracked', U: 'conflict' })[st] ?? st

export const EVENT_FILTERS = [
  { key: 'all', label: 'Everything' },
  { key: 'tools', label: 'Tool calls' },
  { key: 'problems', label: 'Refused or failed' },
  { key: 'said', label: 'What it said' },
] as const

export function filterEvents(events: any[], key: string): any[] {
  const f: Record<string, (e: any) => boolean> = {
    all: () => true,
    tools: (e) => e.kind === 'tool',
    problems: (e) => e.outcome === 'denied' || e.outcome === 'error',
    said: (e) => e.kind === 'said',
  }
  return (events ?? []).filter(f[key] ?? f.all)
}

export const eventTone = (outcome?: string) => ({ ok: 'ok', denied: 'bad', error: 'warn', pending: 'accent' })[outcome ?? ''] ?? 'muted'

/** Everything the detail page shows at the top, merged from the list row, bus_status and the detail. */
export function sessionFacts(row: SessionRow, detail: any, fmt: { stamp: (iso: string) => string; ago: (iso: string) => string }) {
  const st = detail?.status ?? {}
  const det = detail?.detail ?? {}
  const r: SessionRow = { ...row, ...st, ...(det.row ?? {}) }
  const tr = det.transcript ?? null
  const git: any[] = Array.isArray(det.git) ? det.git : []
  const started = r.at || tr?.first_at
  const tools = tr ? Object.values(tr.tool_counts ?? {}).reduce((a: number, b: any) => a + Number(b || 0), 0) : null
  const took = tr?.first_at && tr?.last_at ? (t(tr.last_at) - t(tr.first_at)) / 1000 : null
  const n = (x?: number) => (typeof x === 'number' ? x.toLocaleString() : '—')
  const facts: [string, string][] = (
    [
      ['Repo', basename(r.workdir)],
      ['Runs on', isK3s(r) ? `k3s (${r.backend === 'local' ? 'local model' : 'Claude'}${r.job ? `, Job ${r.job}` : ''})` : ''],
      ['Branch', git[0]?.branch || (git.length ? '' : '—')],
      ['Permission mode', r.permission_mode],
      ['Model', [r.model, tr?.model].filter(Boolean).join(' · ')],
      ['Started', started ? `${fmt.stamp(started)} (${fmt.ago(started)})` : ''],
      ['Last activity', tr?.last_at ? `${fmt.stamp(tr.last_at)} (${fmt.ago(tr.last_at)})` : ''],
      ['Tool calls', tools === null ? '' : String(tools)],
      ['Refused by permissions', tr ? String(tr.denied ?? 0) : ''],
      ['Failed calls', tr ? String(tr.errors ?? 0) : ''],
      ['Tokens in · out', tr?.tokens ? `${n(tr.tokens.input)} · ${n(tr.tokens.output)}` : ''],
      ['Started by', r.parent],
      ['Task id', r.task_id],
      ['Background job', r.bg_id],
      ['Mode', r.mode],
    ] as [string, unknown][]
  )
    .filter(([, v]) => v)
    .map(([k, v]) => [k, String(v)])
  return { row: r, transcript: tr, git, started, took, facts }
}

/** bus_doctor's answer as label/value pairs (one level deep), for the Mac mini page. */
export function flattenPairs(obj: any, prefix = '', out: [string, string][] = []): [string, string][] {
  if (obj === null || typeof obj !== 'object') {
    out.push([prefix || 'value', String(obj)])
    return out
  }
  for (const [k, v] of Object.entries(obj)) {
    const key = prefix ? `${prefix} ${k}` : k
    if (v && typeof v === 'object' && !Array.isArray(v) && !prefix) flattenPairs(v, key, out)
    else
      out.push([
        key.replace(/_/g, ' '),
        Array.isArray(v) ? v.map((x) => (typeof x === 'object' ? JSON.stringify(x) : String(x))).join(', ') : typeof v === 'object' && v ? JSON.stringify(v) : String(v),
      ])
  }
  return out
}

/** A duration in the old page's words: "42 s", "3 min 05 s", "2 h 10 min", "3 days". */
export function longDur(sec?: number | null): string {
  if (sec === null || sec === undefined || Number.isNaN(sec)) return ''
  const s = Math.max(0, Math.round(sec))
  if (s < 60) return `${s} s`
  const m = Math.floor(s / 60)
  if (m < 60) return `${m} min ${String(s % 60).padStart(2, '0')} s`
  const h = Math.floor(m / 60)
  if (h < 48) return `${h} h ${String(m % 60).padStart(2, '0')} min`
  return `${Math.floor(h / 24)} days`
}

/** Today: "3:04 PM"; other days: "Dec 9, 3:04 PM". */
export function stamp(iso?: string | null, now: number = Date.now()): string {
  const v = t(iso)
  if (!v) return ''
  const d = new Date(v)
  const time = d.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })
  return new Date(now).toDateString() === d.toDateString() ? time : `${d.toLocaleDateString([], { month: 'short', day: 'numeric' })}, ${time}`
}

export function clockSec(iso?: string | null): string {
  const v = t(iso)
  return v ? new Date(v).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit', second: '2-digit' }) : ''
}

export function shortDay(iso?: string | null): string {
  const v = t(iso)
  if (!v) return ''
  const d = new Date(v)
  return `${d.toLocaleDateString([], { month: 'numeric', day: 'numeric' })} ${d.toLocaleTimeString([], { hour: 'numeric' }).replace(/\s/g, '').toLowerCase()}`
}

/** The Sessions section's own pages, for the sub-navigation and the ⌘K palette. */
export const SESSION_PAGES = [
  { to: '/sessions', label: 'Sessions', desc: "What's running on the Mac mini and k3s, and what's broken" },
  { to: '/sessions/checks', label: 'Permission checks', desc: 'Latest check, history, run one now' },
  { to: '/sessions/mac-mini', label: 'Mac mini', desc: 'Gateway, self-check, Claude Code, calls' },
  { to: '/sessions/how-it-works', label: 'How sessions work', desc: 'The request path, explained' },
] as const
