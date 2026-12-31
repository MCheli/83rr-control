// The lock page's formatting (pages/lock.vue). Times are shown in New York time.

export type LockPhase = 'not_set_up' | 'setting_up' | 'locked' | 'open' | 'needs_attention'

export interface LockStatus {
  phase: LockPhase
  note?: string
  vaults: number
  opens_at?: string
  can_start: boolean
  session_ends_at?: string
  settings: { period_s: number; session_s: number }
  drand?: { ok: boolean; latest_round?: number; latest_time?: string; error?: string }
  migration?: {
    direction: 'in' | 'out'
    running: boolean
    finished: boolean
    files_total: number
    bytes_total: number
    files_done: number
    bytes_done: number
    skipped_open: number
    skipped_young: number
    skipped_other: number
    failed: number
    conflicts?: number
  }
  test_mode?: boolean
  recovery_available?: boolean
  server_time: string
}

export interface LockEvent {
  t: string
  kind: string
  detail?: string
}

const ET = new Intl.DateTimeFormat('en-US', {
  timeZone: 'America/New_York',
  weekday: 'short',
  month: 'short',
  day: 'numeric',
  hour: 'numeric',
  minute: '2-digit',
  second: '2-digit',
})

export function fmtET(iso?: string | null): string {
  if (!iso) return '–'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return '–'
  return ET.format(d)
}

/** "2d 3h 04m 05s"; `words` gives "3 hours", "15 minutes", "1 hour 30 minutes". */
export function fmtDuration(ms: number, words = false): string {
  const s = Math.max(0, Math.round(ms / 1000))
  const d = Math.floor(s / 86400)
  const h = Math.floor((s % 86400) / 3600)
  const m = Math.floor((s % 3600) / 60)
  const sec = s % 60
  if (words) {
    const parts: string[] = []
    const add = (n: number, unit: string) => n && parts.push(`${n} ${unit}${n === 1 ? '' : 's'}`)
    add(d, 'day')
    add(h, 'hour')
    add(m, 'minute')
    add(sec, 'second')
    return parts.join(' ') || '0 seconds'
  }
  const p2 = (n: number) => String(n).padStart(2, '0')
  if (d) return `${d}d ${h}h ${p2(m)}m`
  if (h) return `${h}h ${p2(m)}m ${p2(sec)}s`
  return `${m}m ${p2(sec)}s`
}

export function fmtBytes(n: number): string {
  if (!n) return '0 B'
  const u = ['B', 'KB', 'MB', 'GB', 'TB']
  const i = Math.min(u.length - 1, Math.floor(Math.log(n) / Math.log(1000)))
  return `${(n / 1000 ** i).toFixed(i ? 1 : 0)} ${u[i]}`
}

export function phaseInfo(p?: LockPhase): { title: string; sub: string; tone: string } {
  switch (p) {
    case 'locked':
      return { title: 'Locked', sub: 'Nothing on the server can open the folders until the time below.', tone: 'accent' }
    case 'open':
      return { title: 'Open', sub: 'A session is running; it locks again by itself.', tone: 'ok' }
    case 'setting_up':
      return { title: 'Setting up', sub: 'Not locked yet.', tone: 'warn' }
    case 'not_set_up':
      return { title: 'Not set up', sub: 'No folder is configured.', tone: 'muted' }
    case 'needs_attention':
      return { title: 'Needs attention', sub: 'Locked, but the service reports a problem.', tone: 'bad' }
  }
  return { title: '…', sub: '', tone: 'muted' }
}

const EVENTS: Record<string, string> = {
  opened: 'Session started',
  sealed: 'Next lock sealed',
  start_refused: 'Start refused',
  start_failed: 'Start failed',
  relock_failed: 'Relock FAILED',
  settings_changed: 'Settings changed',
  recovery_key_shown: 'Recovery key shown',
  recovery_key_confirmed: 'Recovery key written down',
  recovery_failed: 'Recovery key refused',
  setup_started: 'Setup started',
  setup_finished: 'Setup finished (first lock)',
  migration_started: 'Move started',
  migration_ended: 'Move ended',
  needs_attention: 'Needs attention',
}
const REASONS: Record<string, string> = {
  timer: 'session time up',
  end_now: 'End now',
  shutdown: 'service stopped',
  gocryptfs_exited: 'mount process ended',
  first_lock: 'first lock',
  too_early: 'too early',
  too_early_crypto: 'too early (beacon round not published)',
  drand_unreachable: 'time beacon unreachable',
  not_set_up: 'not set up',
  setting_up: 'setting up',
  locked: 'locked',
  setup_incomplete: 'setup incomplete',
  recovery_key: 'with the recovery key',
}

export function describeEvent(e: LockEvent): string {
  if (e.kind === 'locked') return `Locked (${REASONS[e.detail || ''] || e.detail || 'locked'})`
  if (e.kind === 'boot') return `Service started: ${REASONS[e.detail || ''] || e.detail || ''}`
  if (e.kind === 'sealed') return `Next lock sealed, ${(e.detail || '').replace(/^until /, 'until ').replace(/(\d{4}-\d\d-\d\dT[\d:]+Z)/, (m) => fmtET(m))}`
  if (e.kind === 'migration_ended') {
    const m = /^(in|out) files=(\d+) bytes=(\d+) skipped=(\d+) conflicts=(\d+) failed=(\d+)/.exec(e.detail || '')
    if (m) return `Move ${m[1] === 'in' ? 'in' : 'out'} ended: ${m[2]} files, ${fmtBytes(+m[3])}, ${m[4]} skipped, ${m[5]} conflicts, ${m[6]} failed`
  }
  const base = EVENTS[e.kind] || e.kind
  const d = e.detail ? REASONS[e.detail] || e.detail : ''
  return d ? `${base} (${d})` : base
}

/** Settings in the units the form shows. */
export function settingsForm(s: { period_s: number; session_s: number }, test: boolean) {
  const pick = (sec: number, units: [string, number][]) => {
    for (const [u, k] of units) if (sec % k === 0) return { v: sec / k, u }
    const [u, k] = units[units.length - 1]!
    return { v: sec / k, u }
  }
  const p = pick(s.period_s, test ? [['days', 86400], ['minutes', 60], ['seconds', 1]] : [['days', 86400]])
  const q = pick(s.session_s, test ? [['hours', 3600], ['minutes', 60], ['seconds', 1]] : [['hours', 3600], ['minutes', 60]])
  return { period: p.v, periodUnit: p.u, session: q.v, sessionUnit: q.u }
}
