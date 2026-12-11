<script setup lang="ts">
import { History, LogIn, LogOut, Search, User } from '@lucide/vue'

const now = useNow()
const { me, signedIn, meStatus, authAvailable } = useAuth()
const loginHref = useLoginHref()
// The audit log needs a session (401 otherwise).
const audit = useApi<any>(() => (signedIn.value ? '/api/audit?limit=200' : null), { interval: 30_000 })
const auditStatus = computed(() => (signedIn.value ? audit.status.value : 'ok'))
const q = ref('')
const result = ref('')

const rows = computed(() => listOf(audit.data.value, 'entries', 'audit', 'items'))
const filtered = computed(() => {
  const n = q.value.toLowerCase()
  return rows.value.filter(
    (r: any) => (!result.value || String(r.result).toLowerCase() === result.value) && (!n || `${r.user} ${r.app} ${r.action} ${r.detail ?? ''}`.toLowerCase().includes(n)),
  )
})
const results = computed(() => [...new Set(rows.value.map((r: any) => String(r.result ?? '').toLowerCase()).filter(Boolean))])
function params(p: any): string {
  if (!p || typeof p !== 'object') return p ? String(p) : ''
  return Object.entries(p)
    .filter(([, v]) => v != null && v !== '')
    .map(([k, v]) => `${k}=${typeof v === 'object' ? JSON.stringify(v) : v}`)
    .join(' · ')
}
const actionLabel = (a: string) => (a === 'alert-triage' ? 'Alert review' : (ACTION_LABELS[a as keyof typeof ACTION_LABELS] ?? a))
// Alert reviews point at the incident on the Alerts tab, app actions at the app page.
const target = (r: any) => (r.action === 'alert-triage' && r.params?.incident_id ? `/alerts?incident=${encodeURIComponent(r.params.incident_id)}&reviewed=1` : `/apps/${r.app}`)
</script>

<template>
  <div class="flex flex-col gap-4">
    <div>
      <h1 class="text-[22px] font-semibold tracking-tight">Activity</h1>
      <p class="text-[13px] text-muted">Every sync, restart, rollback and alert review started from this console or its connector, who started it and what happened.</p>
    </div>

    <!-- Sign-in state -->
    <section class="card flex flex-wrap items-center gap-4 p-4">
      <template v-if="signedIn">
        <img v-if="me?.picture" :src="me.picture" alt="" class="h-10 w-10 rounded-full" referrerpolicy="no-referrer" />
        <span v-else class="grid h-10 w-10 place-items-center rounded-full bg-accent font-semibold text-white">{{ (me?.name || me?.email || '?').charAt(0) }}</span>
        <div>
          <div class="font-medium">Signed in as {{ me?.name ?? me?.email }}</div>
          <div class="text-[12.5px] text-muted">{{ me?.email }} · actions are enabled for the apps the catalog lists</div>
        </div>
        <button class="btn ml-auto" @click="signOut().then(() => toast('info', 'Signed out'))"><LogOut class="h-3.5 w-3.5" /> Sign out</button>
      </template>
      <template v-else-if="authAvailable">
        <span class="grid h-10 w-10 place-items-center rounded-full bg-surface-3 text-muted"><User class="h-5 w-5" /></span>
        <div>
          <div class="font-medium">Not signed in</div>
          <div class="text-[12.5px] text-muted">The console is read-only until you sign in with the allowed Google account.</div>
        </div>
        <a :href="loginHref" class="btn btn-primary ml-auto"><LogIn class="h-3.5 w-3.5" /> Sign in with Google</a>
      </template>
      <template v-else>
        <span class="grid h-10 w-10 place-items-center rounded-full bg-surface-3 text-muted"><User class="h-5 w-5" /></span>
        <div>
          <div class="font-medium">{{ meStatus === 'ok' ? 'Sign-in not configured' : 'Sign-in not connected yet' }}</div>
          <div class="text-[12.5px] text-muted">{{ meStatus === 'ok' ? 'The server has no Google OAuth client configured, so the console stays read-only.' : 'Google sign-in is not reachable on the server; the console stays read-only.' }}</div>
        </div>
      </template>
    </section>

    <Panel title="Audit log" :icon="History" :status="auditStatus" :src="audit.data.value?.source" :error="audit.entry.value.error" :rows="8" not-connected-detail="The audit log appears once the action service ships. Every action will be recorded here with who, what and the result.">
      <template #actions>
        <div class="relative">
          <Search class="pointer-events-none absolute top-1/2 left-2.5 h-3.5 w-3.5 -translate-y-1/2 text-muted" />
          <input v-model="q" class="input w-44 py-1 pl-8 font-normal" placeholder="Filter…" />
        </div>
        <select v-model="result" class="input py-1 font-normal">
          <option value="">All results</option>
          <option v-for="r in results" :key="r" :value="r">{{ r }}</option>
        </select>
      </template>
      <div class="overflow-x-auto">
        <table class="tbl">
          <thead><tr><th>When</th><th>User</th><th>App</th><th>Action</th><th>Result</th><th class="hidden md:table-cell">Details</th></tr></thead>
          <tbody>
            <tr v-for="r in filtered" :key="r.id">
              <td class="whitespace-nowrap"><div>{{ when(r.at) }}</div><div class="text-[11px] text-muted">{{ ago(r.at, now) }}</div></td>
              <td class="max-w-[180px] truncate text-fg-2">{{ r.user }}</td>
              <td><NuxtLink :to="target(r)" class="font-medium hover:text-accent">{{ r.app }}</NuxtLink></td>
              <td>{{ actionLabel(r.action) }}<div v-if="params(r.params)" class="font-mono text-[11px] text-muted">{{ params(r.params) }}</div></td>
              <td><Badge :status="String(r.result ?? '').toLowerCase()" :label="r.result" dot /></td>
              <td class="hidden max-w-[360px] text-[12px] break-words text-muted md:table-cell">{{ r.detail }}</td>
            </tr>
          </tbody>
        </table>
        <EmptyState v-if="!signedIn" compact title="Sign in to see the audit log" detail="The audit log is only shown to the signed-in owner." />
        <EmptyState v-else-if="!filtered.length" compact title="No actions yet" detail="Nothing has been run from the console." />
      </div>
    </Panel>
  </div>
</template>
