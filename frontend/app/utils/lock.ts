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
  migration?: LockMigration
  test_mode?: boolean
  server_time: string
}

export interface LockFolder {
  label: string
  display: string
  state: 'waiting' | 'moving' | 'done'
  files_total: number
  files_done: number
  bytes_total: number
  bytes_done: number
}

export interface LockMigration {
  direction: 'in' | 'out'
  state: 'running' | 'paused' | 'stopped' | 'done'
  paused_by?: 'you' | 'array_check' | 'not_running'
  halted?: string
  halted_at?: string
  waiting_files?: number
  next_retry_at?: string
  finishing?: boolean
  locked?: boolean
  files_total: number
  files_done: number
  bytes_total: number
  bytes_done: number
  percent: number
  folders: LockFolder[]
  current?: { label: string; display: string; index: number; of: number; size: number; stage: 'copying' | 'checking'; percent: number }
  speed_now_bps: number
  speed_1h_bps: number
  speed_6h_bps: number
  estimating: boolean
  eta_low_s?: number
  eta_high_s?: number
  finish_at?: string
  checks_failed: number
  last_success?: string
  last_progress?: string
  started: string
  lock_when_done: boolean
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

const ET_SHORT = new Intl.DateTimeFormat('en-US', {
  timeZone: 'America/New_York',
  weekday: 'short',
  month: 'short',
  day: 'numeric',
  hour: 'numeric',
  minute: '2-digit',
})

/** Like fmtET, without seconds ("Sat, Jan 3, 4:05 PM"). */
export function fmtETShort(iso?: string | null): string {
  if (!iso) return '–'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return '–'
  return ET_SHORT.format(d)
}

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
  setup_started: 'Setup started',
  setup_finished: 'Setup finished (first lock)',
  migration_started: 'Move started',
  migration_ended: 'Move ended',
  migration_paused: 'Move paused',
  migration_resumed: 'Move resumed',
  migration_halted: 'Move STOPPED at a problem',
  migration_halt_cleared: 'Move restarted after a stop',
  migration_folder_done: 'Folder finished',
  migration_final_check: 'Final check',
  folder_switched: 'Folder switched to its vault',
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
  passed: 'passed',
  'in done': 'finished',
  'in paused': 'paused',
  in: 'into the vaults',
  out: 'back out',
}

/** A move that ended because the service was stopped (pod restart, reboot), not paused by a person:
 *  the service says so ("shutdown"), or the next newer event is the service starting again (or the
 *  lock it does on the way down). A real pause is followed by "migration_paused" instead. */
function endedForRestart(e: LockEvent, newer?: LockEvent): boolean {
  if (e.detail === 'shutdown') return true
  if (!/^(in|out) paused$/.test(e.detail || '') || !newer) return false
  return newer.kind === 'boot' || (newer.kind === 'locked' && newer.detail === 'shutdown')
}

/** One history line. `newer` is the event right after it (the one above it in the newest-first list). */
export function describeEvent(e: LockEvent, newer?: LockEvent): string {
  if (e.kind === 'migration_ended' && endedForRestart(e, newer)) return 'Move stopped for a restart (resumes by itself)'
  if (e.kind === 'migration_halted' || e.kind === 'migration_halt_cleared') return `${EVENTS[e.kind]}: ${haltText(e.detail)}`
  if (e.kind === 'migration_folder_done' || e.kind === 'folder_switched') return `${EVENTS[e.kind]} (folder ${e.detail})`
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

/** Plain words for the reason a move stopped at a problem (the service's fixed codes). */
const HALTS: Record<string, string> = {
  checksum_mismatch: 'A copy did not match its original. The original was kept and the bad copy set aside for a look.',
  copy_read_error: 'A copy could not be read back. The original was kept and the copy set aside for a look.',
  copy_write_error: 'Writing a copy failed. The original was kept.',
  source_read_error: 'An original could not be read. It was kept as it is.',
  source_unlink_error: 'An original could not be removed after its copy checked out. Both are there.',
  name_conflict: 'The vault already has a different file under the same name. Both were kept.',
  low_free_space: 'The disk is getting full (below the safety margin). Nothing was lost.',
  array_degraded: 'A disk of the RAID array failed or is missing. Nothing more is moved until it is fixed.',
  array_unreadable: 'The RAID array’s state can’t be read, so nothing is moved.',
  vault_not_mounted: 'A vault is no longer mounted. The original files are kept.',
  cache_not_evicted: 'The check could not make sure it reads the copy from the disk itself, so the original was kept.',
  unsupported_file: 'A folder holds something that is not a file, folder or link (or another disk is mounted inside).',
  switch_inconsistent: 'Switching a folder to its vault found something unexpected. Nothing was moved.',
  final_check_failed: 'The final check found a difference in the counts. Nothing was locked.',
  first_lock_failed: 'Everything is moved, but the first lock could not be done (time beacon unreachable).',
  state_write_error: 'The service could not save its progress. It stopped to be safe.',
}

export function haltText(code?: string | null): string {
  if (!code) return ''
  return HALTS[code] || `Stopped (${code}).`
}

export function fmtRate(bps?: number | null): string {
  if (!bps || bps <= 0) return '–'
  return `${fmtBytes(bps)}/s`
}

/** "2 to 4 days", "5 to 8 hours", "about 3 days". */
export function fmtRange(lowS?: number | null, highS?: number | null): string {
  if (!lowS || !highS) return ''
  const units: [string, number][] = [['day', 86400], ['hour', 3600], ['minute', 60]]
  const [unit, k] = units.find(([, k]) => highS >= 2 * k) || units[units.length - 1]!
  const lo = Math.max(1, Math.floor(lowS / k))
  const hi = Math.max(1, Math.ceil(highS / k))
  const plural = (n: number) => `${unit}${n === 1 ? '' : 's'}`
  if (lo >= hi) return `about ${hi} ${plural(hi)}`
  return `${lo} to ${hi} ${plural(hi)}`
}

/** The move's state in plain words. */
export function migrationState(m: LockMigration): { title: string; tone: string } {
  switch (m.state) {
    case 'running':
      if (m.finishing) return { title: 'Final check', tone: 'info' }
      if (m.waiting_files) return { title: 'Waiting for files in use', tone: 'info' }
      return { title: 'Running', tone: 'ok' }
    case 'paused':
      if (m.paused_by === 'array_check') return { title: 'Paused: the RAID array is being checked', tone: 'warn' }
      if (m.paused_by === 'you') return { title: 'Paused by you', tone: 'warn' }
      return { title: 'Not running', tone: 'warn' }
    case 'stopped':
      return { title: 'Stopped at a problem', tone: 'bad' }
    case 'done':
      return { title: m.locked ? 'Done, and locked' : 'Done', tone: 'ok' }
  }
  return { title: '…', tone: 'muted' }
}
