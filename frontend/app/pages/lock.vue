<script setup lang="ts">
// lock.ops.markcheli.com: the time-locked folders. Served by the same backend on the lock host
// (backend/app/lock.py); every action is decided by the timelock service, never by this page.
import { Lock, LockOpen, Hourglass, Settings2, History, Sun, Moon, LogOut, TriangleAlert, Wrench, Pause, Play, HardDriveDownload } from '@lucide/vue'
import { describeEvent, fmtBytes, fmtDuration, fmtET, fmtETShort, fmtRange, fmtRate, haltText, migrationState, phaseInfo, settingsForm, type LockEvent, type LockStatus } from '~/utils/lock'

definePageMeta({ layout: false })
const theme = useTheme()
// nuxt.config sets data-theme="dark" as a head attribute; bind it here so light mode sticks.
useHead({ title: 'Lock', htmlAttrs: { 'data-theme': () => theme.value }, meta: [{ name: 'apple-mobile-web-app-title', content: 'Lock' }] })

interface LockMe {
  signed_in: boolean
  email?: string | null
  csrf_token?: string | null
  sign_in_url: string
  configured?: boolean
}

const me = ref<LockMe | null>(null)
const status = ref<LockStatus | null>(null)
const events = ref<LockEvent[]>([])
const error = ref<string | null>(null)
const busy = ref<string | null>(null)
const confirming = ref<'start' | 'end' | null>(null)
const notice = ref<string | null>(null)
const now = ref(Date.now())
const skew = ref(0) // server clock minus browser clock, ms

async function getJSON<T>(url: string): Promise<{ ok: boolean; status: number; data: T | any }> {
  const r = await fetch(url, { cache: 'no-store', credentials: 'same-origin' })
  let data: any = null
  try {
    data = await r.json()
  } catch {}
  return { ok: r.ok, status: r.status, data }
}

async function loadMe() {
  const r = await getJSON<LockMe>('/api/lock/me')
  if (r.ok) me.value = r.data
}
async function loadStatus() {
  if (!me.value?.signed_in) return
  const r = await getJSON<LockStatus>('/api/lock/status')
  if (r.status === 401) return loadMe()
  if (!r.ok) {
    error.value = r.data?.error || `The lock service did not answer (HTTP ${r.status}).`
    return
  }
  error.value = null
  status.value = r.data
  if (r.data?.server_time) skew.value = Date.parse(r.data.server_time) - Date.now()
}
async function loadEvents() {
  if (!me.value?.signed_in) return
  const r = await getJSON<{ events: LockEvent[] }>('/api/lock/events')
  if (r.ok) events.value = r.data.events || []
}

async function post(path: string, body?: object) {
  const r = await fetch(path, {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': me.value?.csrf_token || '' },
    body: body ? JSON.stringify(body) : undefined,
  })
  let data: any = null
  try {
    data = await r.json()
  } catch {}
  return { ok: r.ok, data, status: r.status }
}

async function startSession() {
  busy.value = 'Opening: checking the time beacon and re-sealing the next lock…'
  confirming.value = null
  notice.value = null
  const r = await post('/api/lock/start', { confirm: true })
  busy.value = null
  if (!r.ok) notice.value = r.data?.error || `Could not open (HTTP ${r.status}).`
  await Promise.all([loadStatus(), loadEvents()])
}
async function endSession() {
  busy.value = 'Locking…'
  confirming.value = null
  const r = await post('/api/lock/end')
  busy.value = null
  if (!r.ok) notice.value = r.data?.error || `Could not lock (HTTP ${r.status}).`
  await Promise.all([loadStatus(), loadEvents()])
}

const form = reactive({ period: 7, periodUnit: 'days', session: 3, sessionUnit: 'hours' })
const formDirty = ref(false)
const settingsMsg = ref<string | null>(null)
watch(
  () => status.value?.settings,
  (s) => {
    if (s && !formDirty.value) Object.assign(form, settingsForm(s, !!status.value?.test_mode))
  },
  { immediate: true },
)
const UNIT: Record<string, number> = { seconds: 1, minutes: 60, hours: 3600, days: 86400 }
async function saveSettings() {
  settingsMsg.value = null
  const body = { period_s: Math.round(form.period * UNIT[form.periodUnit]), session_s: Math.round(form.session * UNIT[form.sessionUnit]) }
  const r = await fetch('/api/lock/settings', {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': me.value?.csrf_token || '' },
    body: JSON.stringify(body),
  })
  const data = await r.json().catch(() => ({}))
  if (!r.ok) {
    settingsMsg.value = data?.error || 'Not saved.'
    return
  }
  formDirty.value = false
  settingsMsg.value = 'Saved. Takes effect from the next session on.'
  status.value = data
  loadEvents()
}

// Pause / resume the move into the vaults (a stop at a problem needs a person and the CLI).
const migBusy = ref(false)
const migMsg = ref<string | null>(null)
async function migration(action: 'pause' | 'resume') {
  migBusy.value = true
  migMsg.value = null
  const r = await post(`/api/lock/migration/${action}`)
  migBusy.value = false
  if (!r.ok) migMsg.value = r.data?.error || `Not possible (HTTP ${r.status}).`
  else if (r.data?.phase) status.value = r.data
  await Promise.all([loadStatus(), loadEvents()])
}

async function signOut() {
  await fetch('/auth/lock/logout', { method: 'POST', credentials: 'same-origin', headers: { 'X-CSRF-Token': me.value?.csrf_token || '' } })
  status.value = null
  await loadMe()
}

const serverNow = computed(() => now.value + skew.value)
const info = computed(() => phaseInfo(status.value?.phase))
const opensIn = computed(() => (status.value?.opens_at ? Date.parse(status.value.opens_at) - serverNow.value : null))
const endsIn = computed(() => (status.value?.session_ends_at ? Date.parse(status.value.session_ends_at) - serverNow.value : null))
const canPressStart = computed(() => status.value?.phase === 'locked' && opensIn.value !== null && opensIn.value <= 0 && !busy.value)
const sessionLen = computed(() => fmtDuration((status.value?.settings.session_s || 0) * 1000, true))
const lockUntil = computed(() => {
  const s = status.value
  if (!s) return ''
  return fmtET(new Date(serverNow.value + s.settings.period_s * 1000).toISOString())
})
const mig = computed(() => status.value?.migration || null)
// The move's card: while setting up, or while a move is not done.
const showMig = computed(() => !!mig.value && (status.value?.phase === 'setting_up' || mig.value.state !== 'done'))
const migInfo = computed(() => (mig.value ? migrationState(mig.value) : { title: '', tone: 'muted' }))
const migLeft = computed(() => {
  const m = mig.value
  if (!m) return ''
  if (m.state === 'done') return 'Finished'
  if (m.state === 'stopped') return 'Stopped'
  if (m.state === 'paused') return 'Paused'
  if (m.finishing) return 'Final check'
  if (m.estimating || !m.eta_low_s) return 'Estimating…'
  return `${fmtRange(m.eta_low_s, m.eta_high_s)} left`
})
const pct = (done: number, total: number) => (total > 0 ? Math.min(100, (done / total) * 100) : 0)
// The overall percent from the same numbers as the folder lines (finished files' bytes), not the
// service's percent: that one also counts the file in progress and, after a restart, keeps the
// highest value shown, so it could read 19% while the folders add up to 1.5%.
const migPct = computed(() => {
  const m = mig.value
  if (!m) return 0
  const fs = m.folders || []
  const done = fs.length ? fs.reduce((a, f) => a + f.bytes_done, 0) : m.bytes_done
  const total = fs.length ? fs.reduce((a, f) => a + f.bytes_total, 0) : m.bytes_total
  return total > 0 ? pct(done, total) : m.state === 'done' ? 100 : 0
})
const fmtPct = (p: number) => `${p >= 99.95 && p < 100 ? '99.9' : p < 10 ? p.toFixed(1) : Math.floor(p)}%`
const folderWord: Record<string, string> = { waiting: 'Waiting its turn', moving: 'Moving', done: 'Done' }
const periodWords = computed(() => fmtDuration((status.value?.settings.period_s || 0) * 1000, true))

let tick: ReturnType<typeof setInterval> | undefined
let poll: ReturnType<typeof setInterval> | undefined
onMounted(async () => {
  initTheme()
  await loadMe()
  await Promise.all([loadStatus(), loadEvents()])
  tick = setInterval(() => {
    now.value = Date.now()
    // the moment a countdown runs out, ask the server again
    if ((opensIn.value !== null && opensIn.value > -2000 && opensIn.value <= 0) || (endsIn.value !== null && endsIn.value > -2000 && endsIn.value <= 0)) loadStatus()
  }, 1000)
  // every 5 s while a move runs, else every 15 s
  let n = 0
  poll = setInterval(() => {
    n++
    const fast = mig.value?.state === 'running'
    if (fast || n % 3 === 0) loadStatus()
    if (n % 3 === 0) loadEvents()
  }, 5000)
  document.addEventListener('visibilitychange', () => document.visibilityState === 'visible' && loadStatus())
})
onBeforeUnmount(() => {
  clearInterval(tick)
  clearInterval(poll)
})
</script>

<template>
  <div class="min-h-dvh bg-bg text-fg">
    <div class="mx-auto flex max-w-2xl flex-col gap-4 px-4 pt-[max(1rem,env(safe-area-inset-top))] pb-10 sm:pt-8">
      <header class="flex items-center gap-3">
        <div class="grid h-9 w-9 place-items-center rounded-xl" style="background: linear-gradient(135deg, var(--accent), var(--accent-2))">
          <Lock class="h-5 w-5 text-white" />
        </div>
        <div class="min-w-0">
          <h1 class="text-[17px] leading-tight font-semibold">Lock</h1>
          <p class="text-[12.5px] text-muted">Time-locked folders on the server</p>
        </div>
        <div class="ml-auto flex items-center gap-1">
          <button class="btn" :aria-label="theme === 'dark' ? 'Light mode' : 'Dark mode'" @click="toggleTheme()">
            <Sun v-if="theme === 'dark'" class="h-4 w-4" /><Moon v-else class="h-4 w-4" />
          </button>
          <button v-if="me?.signed_in" class="btn" aria-label="Sign out" @click="signOut"><LogOut class="h-4 w-4" /></button>
        </div>
      </header>

      <!-- signed out -->
      <section v-if="me && !me.signed_in" class="card p-6 text-center">
        <Lock class="mx-auto mb-3 h-8 w-8 text-muted" />
        <p class="mb-4 text-fg-2">Sign in with the same Google account as the control page.</p>
        <a class="btn btn-primary inline-flex" :href="me.sign_in_url">Sign in</a>
        <p v-if="me.configured === false" class="mt-3 text-[12.5px] text-warn">Sign-in is not configured on this server.</p>
      </section>

      <template v-else-if="me?.signed_in">
        <p v-if="error" class="card tone-bad flex items-center gap-2 p-3 text-[13.5px]" style="color: var(--tone)">
          <TriangleAlert class="h-4 w-4 shrink-0" />{{ error }}
        </p>

        <!-- the move into the vaults: big at the top while it matters -->
        <section v-if="showMig && mig" class="card overflow-hidden" data-testid="migration">
          <div class="flex flex-col gap-3 p-5" :class="`tone-${migInfo.tone}`" style="background: color-mix(in srgb, var(--tone) 7%, transparent)">
            <div class="flex items-center gap-2 text-[13px] font-medium" style="color: var(--tone)">
              <HardDriveDownload class="h-4 w-4" />
              <span>{{ mig.direction === 'out' ? 'Moving the files back out' : 'Encrypting the folders' }} · {{ migInfo.title }}</span>
            </div>
            <div class="flex flex-wrap items-end justify-between gap-x-4 gap-y-1">
              <div class="tnum text-[44px] leading-none font-semibold" data-testid="mig-pct">{{ fmtPct(migPct) }}</div>
              <div class="text-right">
                <div class="text-[20px] leading-tight font-semibold" data-testid="mig-left">{{ migLeft }}</div>
                <div v-if="mig.state === 'running' && mig.finish_at && !mig.estimating" class="text-[12.5px] text-fg-2">
                  around {{ fmtETShort(mig.finish_at) }}
                </div>
              </div>
            </div>
            <div class="h-3 overflow-hidden rounded-full bg-surface-3" role="progressbar" :aria-valuenow="Math.floor(migPct)" aria-valuemin="0" aria-valuemax="100">
              <div class="h-full rounded-full bg-accent transition-[width] duration-700" :style="{ width: migPct + '%' }" />
            </div>
            <div class="tnum text-[13px] text-fg-2">
              {{ mig.files_done.toLocaleString('en-US') }} of {{ mig.files_total.toLocaleString('en-US') }} files ·
              {{ fmtBytes(mig.bytes_done) }} of {{ fmtBytes(mig.bytes_total) }}
            </div>
          </div>

          <div class="flex flex-col gap-4 p-5">
            <!-- stopped at a problem -->
            <div v-if="mig.state === 'stopped'" class="tone-bad rounded-lg border p-3" style="border-color: var(--tone)" data-testid="mig-halt">
              <div class="mb-1 flex items-center gap-2 text-[14px] font-semibold" style="color: var(--tone)">
                <TriangleAlert class="h-4 w-4 shrink-0" /> Stopped at a problem<span v-if="mig.halted_at" class="font-normal text-muted">· {{ fmtETShort(mig.halted_at) }}</span>
              </div>
              <p class="text-[13.5px]">{{ haltText(mig.halted) }}</p>
              <p class="mt-1 text-[12.5px] text-muted">
                Nothing more is moved and no original is deleted. It does not continue by itself, not even after a restart: once
                someone has looked, <code>timelock ctl migrate-in</code> continues where it stopped.
              </p>
            </div>
            <p v-else-if="mig.state === 'paused' && mig.paused_by === 'array_check'" class="text-[13.5px] text-fg-2">
              The server's RAID array is running its regular check. Moving waits and goes on by itself when the check is over.
            </p>
            <p v-else-if="mig.state === 'running' && mig.waiting_files" class="text-[13.5px] text-fg-2">
              {{ mig.waiting_files }} {{ mig.waiting_files === 1 ? 'file is' : 'files are' }} in use or changed recently; tries again
              {{ mig.next_retry_at ? 'at ' + fmtETShort(mig.next_retry_at) : 'soon' }}.
            </p>

            <!-- folders, in order -->
            <div class="flex flex-col gap-3">
              <div v-for="f in mig.folders" :key="f.label" :data-testid="`mig-folder-${f.label}`">
                <div class="flex items-baseline justify-between gap-2 text-[13.5px]">
                  <span class="min-w-0 truncate font-medium">{{ f.display }}</span>
                  <span class="tnum shrink-0 text-fg-2">{{ folderWord[f.state] }} · {{ fmtPct(pct(f.bytes_done, f.bytes_total)) }}</span>
                </div>
                <div class="mt-1 h-2 overflow-hidden rounded-full bg-surface-3">
                  <div class="h-full rounded-full" :class="f.state === 'done' ? 'bg-ok' : 'bg-accent'" :style="{ width: pct(f.bytes_done, f.bytes_total) + '%' }" />
                </div>
                <div class="tnum mt-0.5 text-[12px] text-muted">
                  {{ f.files_done.toLocaleString('en-US') }} of {{ f.files_total.toLocaleString('en-US') }} files · {{ fmtBytes(f.bytes_done) }} of {{ fmtBytes(f.bytes_total) }}
                </div>
              </div>
            </div>

            <!-- the current file: a number, never a name -->
            <div v-if="mig.current && mig.state === 'running'" data-testid="mig-current">
              <div class="flex items-baseline justify-between gap-2 text-[12.5px] text-fg-2">
                <span class="min-w-0">File {{ mig.current.index.toLocaleString('en-US') }} of {{ mig.current.of.toLocaleString('en-US') }} in {{ mig.current.display }} · {{ fmtBytes(mig.current.size) }}</span>
                <span class="tnum shrink-0">{{ mig.current.stage === 'checking' ? 'checking' : 'copying' }} {{ Math.floor(mig.current.percent) }}%</span>
              </div>
              <div class="mt-1 h-1 overflow-hidden rounded-full bg-surface-3">
                <div class="h-full rounded-full" :class="mig.current.stage === 'checking' ? 'bg-ok' : 'bg-accent'" :style="{ width: mig.current.percent + '%' }" />
              </div>
            </div>

            <dl class="tnum grid grid-cols-3 gap-2 text-[12.5px]">
              <div><dt class="text-muted">Speed now</dt><dd class="font-medium">{{ mig.state === 'running' ? fmtRate(mig.speed_now_bps) : '–' }}</dd></div>
              <div><dt class="text-muted">Last hour</dt><dd class="font-medium">{{ fmtRate(mig.speed_1h_bps) }}</dd></div>
              <div><dt class="text-muted">Last 6 hours</dt><dd class="font-medium">{{ fmtRate(mig.speed_6h_bps) }}</dd></div>
            </dl>
            <div class="text-[12.5px] text-muted">
              Speeds count copying and checking.
              Last file done: {{ mig.last_success ? fmtETShort(mig.last_success) : 'none yet' }} ·
              <span :class="mig.checks_failed ? 'font-semibold text-bad' : ''">{{ mig.checks_failed }} failed {{ mig.checks_failed === 1 ? 'check' : 'checks' }}</span>
            </div>

            <div v-if="mig.state === 'running' || (mig.state === 'paused' && mig.paused_by === 'you')" class="flex items-center gap-3">
              <button v-if="mig.state === 'running'" class="btn justify-center" :disabled="migBusy" data-testid="mig-pause" @click="migration('pause')">
                <Pause class="h-4 w-4" /> Pause
              </button>
              <button v-else class="btn btn-primary justify-center" :disabled="migBusy" data-testid="mig-resume" @click="migration('resume')">
                <Play class="h-4 w-4" /> Resume
              </button>
              <span class="text-[12.5px] text-muted">{{ mig.state === 'running' ? 'Stops within seconds; the file being copied is started again later.' : 'Paused: stays paused after a restart.' }}</span>
            </div>
            <p v-if="migMsg" class="text-[13px] text-warn">{{ migMsg }}</p>

            <p v-if="mig.direction === 'in' && mig.state === 'done'" class="text-[12.5px] leading-relaxed text-fg-2" data-testid="mig-explain">
              Every file is moved, read back from the disk and checked, and the old folders are removed.
              <strong>{{ mig.locked ? 'Locked.' : 'Not locked yet:' }}</strong>
              {{ mig.locked ? '' : 'the first lock is started by hand on the server.' }}
            </p>
            <p v-else-if="mig.direction === 'in'" class="text-[12.5px] leading-relaxed text-fg-2" data-testid="mig-explain">
              <strong>Nothing is locked until the encryption is done.</strong> Folders are done one after the other. Each copy is read
              back from the disk and compared before its original is deleted. Files already moved open at their usual place; files not
              moved yet wait in a hidden folder next to it and appear there one by one.
              <template v-if="mig.lock_when_done">
                When everything is moved and a final count matches, it locks by itself for {{ periodWords }}. After that the folders
                open from this page once per period.
              </template>
              <template v-else>When everything is moved, the first lock is started by hand on the server.</template>
            </p>
          </div>
        </section>

        <!-- state -->
        <section v-if="status" class="card overflow-hidden" data-testid="state">
          <div class="flex items-center gap-3 p-5" :class="`tone-${info.tone}`" style="background: color-mix(in srgb, var(--tone) 9%, transparent)">
            <component :is="status.phase === 'open' ? LockOpen : status.phase === 'setting_up' ? Wrench : status.phase === 'needs_attention' ? TriangleAlert : Lock" class="h-7 w-7 shrink-0" style="color: var(--tone)" />
            <div class="min-w-0">
              <div class="text-[22px] leading-tight font-semibold" style="color: var(--tone)">{{ info.title }}</div>
              <div class="text-[13px] text-fg-2">{{ info.sub }}</div>
            </div>
          </div>

          <div class="flex flex-col gap-4 p-5">
            <!-- locked -->
            <template v-if="status.phase === 'locked'">
              <div>
                <div class="text-[12px] tracking-wide text-muted uppercase">Opens next</div>
                <div class="text-[17px] font-medium">{{ fmtET(status.opens_at) }}</div>
                <div class="tnum mt-1 text-[28px] font-semibold" data-testid="countdown">
                  {{ opensIn !== null && opensIn > 0 ? fmtDuration(opensIn) : 'Ready to open' }}
                </div>
              </div>
              <button class="btn btn-primary justify-center py-3 text-[15px]" :disabled="!canPressStart" data-testid="start" @click="confirming = 'start'">
                <LockOpen class="h-4 w-4" /> Start a session
              </button>
              <p class="text-[12.5px] text-muted">
                The server checks the time itself against the drand time beacon; this button can't open anything early.
              </p>
            </template>

            <!-- open -->
            <template v-else-if="status.phase === 'open'">
              <div>
                <div class="text-[12px] tracking-wide text-muted uppercase">Time left</div>
                <div class="tnum text-[34px] font-semibold" data-testid="timeleft">{{ endsIn !== null ? fmtDuration(Math.max(endsIn, 0)) : '–' }}</div>
                <div class="text-[13px] text-fg-2">Locks at {{ fmtET(status.session_ends_at) }}, then stays locked until {{ fmtET(status.opens_at) }}.</div>
              </div>
              <button class="btn btn-danger justify-center py-3 text-[15px]" data-testid="end" @click="confirming = 'end'"><Lock class="h-4 w-4" /> End now</button>
            </template>

            <!-- setting up -->
            <template v-else-if="status.phase === 'setting_up'">
              <p class="text-[13.5px] text-fg-2">
                Setting up, not locked yet. While files are being moved in, the key is kept on the server so a restart can't lose
                them. It is destroyed at the first lock.
              </p>
            </template>

            <template v-else-if="status.phase === 'not_set_up'">
              <p class="text-[13.5px] text-fg-2">No folder is configured yet. Nothing is locked.</p>
            </template>

            <template v-else-if="status.phase === 'needs_attention'">
              <p class="text-[13.5px] text-fg-2">{{ status.note || 'The service needs a look.' }} Nothing is open.</p>
            </template>

            <p v-if="busy" class="flex items-center gap-2 text-[13px] text-info"><Hourglass class="h-4 w-4 animate-pulse" /> {{ busy }}</p>
            <p v-if="notice" class="text-[13.5px] text-warn" data-testid="notice">{{ notice }}</p>
            <p v-if="status.drand && !status.drand.ok" class="text-[12.5px] text-warn">The time beacon was not reachable at the last check.</p>
          </div>
        </section>
        <section v-else class="card skeleton h-48" />

        <!-- settings -->
        <section v-if="status" class="card">
          <header class="card-h"><Settings2 class="h-4 w-4 text-muted" /><span>Settings</span></header>
          <form class="flex flex-col gap-3 p-4" @submit.prevent="saveSettings" @input="formDirty = true">
            <label class="flex flex-wrap items-center gap-2 text-[14px]">
              <span class="w-full text-fg-2 sm:w-36">Locked for</span>
              <input v-model.number="form.period" type="number" min="1" step="1" class="field w-24" data-testid="period" />
              <select v-model="form.periodUnit" class="field">
                <option v-if="status.test_mode" value="seconds">seconds</option>
                <option v-if="status.test_mode" value="minutes">minutes</option>
                <option value="days">days</option>
              </select>
              <span class="text-[12px] text-muted">1 to 35 days</span>
            </label>
            <label class="flex flex-wrap items-center gap-2 text-[14px]">
              <span class="w-full text-fg-2 sm:w-36">Session length</span>
              <input v-model.number="form.session" type="number" min="1" step="any" class="field w-24" data-testid="session" />
              <select v-model="form.sessionUnit" class="field">
                <option v-if="status.test_mode" value="seconds">seconds</option>
                <option value="minutes">minutes</option>
                <option value="hours">hours</option>
              </select>
              <span class="text-[12px] text-muted">15 minutes to 12 hours</span>
            </label>
            <p class="text-[12.5px] text-muted">
              A change takes effect from the next session on. The current lock was sealed when it started and can't be shortened.
            </p>
            <div class="flex items-center gap-3">
              <button class="btn btn-primary" type="submit" data-testid="save">Save</button>
              <span v-if="settingsMsg" class="text-[13px] text-fg-2" data-testid="settings-msg">{{ settingsMsg }}</span>
            </div>
            <p v-if="status.test_mode" class="text-[12px] text-warn">Test mode: periods in seconds are allowed.</p>
          </form>
        </section>

        <!-- history -->
        <section v-if="status" class="card">
          <header class="card-h"><History class="h-4 w-4 text-muted" /><span>History</span></header>
          <ul class="divide-y divide-line">
            <li v-for="(e, i) in events.slice(0, 40)" :key="i" class="flex items-baseline gap-3 px-4 py-2 text-[13.5px]">
              <span class="tnum w-44 shrink-0 text-muted">{{ fmtET(e.t) }}</span>
              <span>{{ describeEvent(e, events[i - 1]) }}</span>
            </li>
            <li v-if="!events.length" class="px-4 py-3 text-[13px] text-muted">Nothing yet.</li>
          </ul>
        </section>
        <p class="text-center text-[12px] text-muted">Signed in as {{ me.email }} · times in New York time</p>
      </template>
    </div>

    <!-- confirm -->
    <div v-if="confirming" class="fixed inset-0 z-50 grid place-items-end bg-black/50 sm:place-items-center" role="dialog" aria-modal="true" @click.self="confirming = null">
      <div class="card w-full max-w-md rounded-b-none p-5 pb-[max(1.25rem,env(safe-area-inset-bottom))] sm:rounded-b-xl">
        <template v-if="confirming === 'start'">
          <h2 class="mb-2 text-[17px] font-semibold">Start a session?</h2>
          <p class="mb-4 text-[14px] text-fg-2" data-testid="confirm-text">You get {{ sessionLen }}, then it locks until {{ lockUntil }}.</p>
          <div class="flex gap-2">
            <button class="btn flex-1 justify-center" @click="confirming = null">Cancel</button>
            <button class="btn btn-primary flex-1 justify-center" data-testid="confirm-start" @click="startSession">Start</button>
          </div>
        </template>
        <template v-else>
          <h2 class="mb-2 text-[17px] font-semibold">End the session now?</h2>
          <p class="mb-4 text-[14px] text-fg-2">The folders lock at once (files being played stop) and stay locked until {{ fmtET(status?.opens_at) }}.</p>
          <div class="flex gap-2">
            <button class="btn flex-1 justify-center" @click="confirming = null">Cancel</button>
            <button class="btn btn-danger flex-1 justify-center" data-testid="confirm-end" @click="endSession">End now</button>
          </div>
        </template>
      </div>
    </div>
  </div>
</template>

<style scoped>
.field {
  border-radius: 0.5rem;
  border: 1px solid var(--line-2);
  background: var(--surface-2);
  padding: 0.4rem 0.6rem;
  font-size: 14px;
  color: var(--fg);
}
button:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}
</style>
