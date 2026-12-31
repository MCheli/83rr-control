<script setup lang="ts">
// lock.ops.markcheli.com: the time-locked folders. Served by the same backend on the lock host
// (backend/app/lock.py); every action is decided by the timelock service, never by this page.
import { Lock, LockOpen, Hourglass, Settings2, History, Sun, Moon, LogOut, TriangleAlert, Wrench } from '@lucide/vue'
import { describeEvent, fmtBytes, fmtDuration, fmtET, phaseInfo, settingsForm, type LockEvent, type LockStatus } from '~/utils/lock'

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
// The optional recovery key: only in "setting up", shown until "I wrote it down".
const recoveryKey = ref<string | null>(null)
const recoveryMsg = ref<string | null>(null)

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

async function revealRecovery() {
  recoveryMsg.value = null
  const r = await post('/api/lock/recovery/reveal')
  if (!r.ok) recoveryMsg.value = r.data?.error || 'Not available.'
  else recoveryKey.value = r.data.recovery_key
}
async function confirmRecovery() {
  const r = await post('/api/lock/recovery/confirm')
  recoveryKey.value = null
  if (r.ok && status.value) status.value.recovery_available = false
  recoveryMsg.value = r.ok ? 'Done. It can never be shown again.' : r.data?.error || 'Not saved.'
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
const migrationPct = computed(() => {
  const m = status.value?.migration
  if (!m || !m.bytes_total) return 0
  return Math.min(100, Math.round((m.bytes_done / m.bytes_total) * 100))
})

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
  poll = setInterval(() => {
    loadStatus()
    loadEvents()
  }, 15000)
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
              <div v-if="status.migration" class="flex flex-col gap-2">
                <div class="flex justify-between text-[13px]">
                  <span>{{ status.migration.direction === 'out' ? 'Moving out' : 'Moving in' }} · {{ status.migration.running ? 'running' : status.migration.finished ? 'finished' : 'paused' }}</span>
                  <span class="tnum">{{ migrationPct }}%</span>
                </div>
                <div class="h-2 overflow-hidden rounded-full bg-surface-3"><div class="h-full bg-accent" :style="{ width: migrationPct + '%' }" /></div>
                <div class="tnum text-[12.5px] text-muted">
                  {{ status.migration.files_done }} / {{ status.migration.files_total }} files · {{ fmtBytes(status.migration.bytes_done) }} / {{ fmtBytes(status.migration.bytes_total) }}
                  <span v-if="status.migration.skipped_open + status.migration.skipped_young"> · {{ status.migration.skipped_open + status.migration.skipped_young }} skipped (in use or recently changed)</span>
                  <span v-if="status.migration.conflicts"> · {{ status.migration.conflicts }} name conflicts (left alone)</span>
                  <span v-if="status.migration.failed"> · {{ status.migration.failed }} failed</span>
                </div>
              </div>
              <div v-if="status.recovery_available || recoveryKey || recoveryMsg" class="rounded-lg border border-line-2 p-3" data-testid="recovery">
                <div class="mb-1 text-[14px] font-medium">Recovery key (optional)</div>
                <p class="mb-2 text-[12.5px] text-muted">
                  If the drand time beacon ever shut down for good while locked, the folders could not be opened again. This key opens
                  them without it, at any time, so write it on paper and keep it away from the server. It can be shown only now, while
                  setting up, and only until you confirm. Locking works without it.
                </p>
                <template v-if="recoveryKey">
                  <pre class="mb-2 overflow-x-auto rounded-md bg-surface-3 p-3 font-mono text-[12.5px] leading-relaxed whitespace-pre" data-testid="recovery-key">{{ recoveryKey }}</pre>
                  <button class="btn btn-primary" data-testid="recovery-confirm" @click="confirmRecovery">I wrote it down</button>
                </template>
                <button v-else-if="status.recovery_available" class="btn" data-testid="recovery-reveal" @click="revealRecovery">Show the recovery key</button>
                <p v-if="recoveryMsg" class="mt-2 text-[13px] text-fg-2">{{ recoveryMsg }}</p>
              </div>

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
              <span>{{ describeEvent(e) }}</span>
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
