<script setup lang="ts">
// Status + note for one alert incident (desktop row and phone sheet). Signed-out viewers see the
// current review and a sign-in link instead. Saving goes through setTriage(): audited, toasted.
import { LogIn, RefreshCw } from '@lucide/vue'
import type { Incident, TriageStatus } from '~/utils/incidents'

const props = defineProps<{ incident: Incident; compact?: boolean }>()
const emit = defineEmits<{ saved: [] }>()

const { signedIn } = useAuth()
const loginHref = useLoginHref()
const now = useNow()
const status = ref<TriageStatus>(props.incident.status)
const note = ref(props.incident.triage?.note ?? '')
const busy = ref(false)

watch(
  () => [props.incident.id, props.incident.triage?.set_at],
  () => {
    status.value = props.incident.status
    note.value = props.incident.triage?.note ?? ''
  },
)

const changed = computed(() => status.value !== props.incident.status || note.value.trim() !== (props.incident.triage?.note ?? ''))
const missingNote = computed(() => needsNote(status.value) && note.value.trim().length < 3)
const ready = computed(() => !busy.value && changed.value && !missingNote.value)
const history = computed(() => props.incident.triage?.history ?? [])

async function save() {
  if (!ready.value) return
  busy.value = true
  try {
    const res = await setTriage(props.incident, status.value, note.value.trim())
    if (res.status === 'ok') emit('saved')
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <!-- data-unsaved: the new-build check (utils/updateCheck.ts) won't reload over a half-written review. -->
  <div class="flex flex-col gap-3" :data-unsaved="changed || busy ? '' : undefined">
    <div v-if="incident.triage" class="rounded-lg border border-line bg-surface px-3 py-2 text-[12.5px]">
      <div class="flex flex-wrap items-center gap-2">
        <Badge :tone="statusTone(incident.status)" :label="STATUS_LABEL[incident.status]" dot />
        <span class="text-muted">by {{ incident.triage.set_by }}<template v-if="incident.triage.via && incident.triage.via !== 'web'"> · {{ incident.triage.via }}</template> · {{ ago(incident.triage.set_at, now) }}</span>
      </div>
      <p v-if="incident.triage.note" class="mt-1.5 break-words whitespace-pre-line text-fg-2">{{ incident.triage.note }}</p>
      <details v-if="history.length > 1" class="mt-1.5">
        <summary class="cursor-pointer text-[12px] text-muted">{{ history.length }} changes</summary>
        <ol class="mt-1 flex flex-col gap-1 text-[12px] text-muted">
          <li v-for="h in history" :key="`${h.set_at}-${h.audit_id}`">
            <span class="tnum">{{ when(h.set_at) }}</span> · {{ h.from_status }} → <span class="text-fg-2">{{ h.status }}</span> · {{ h.set_by }}<template v-if="h.note"> · “{{ h.note }}”</template>
          </li>
        </ol>
      </details>
    </div>

    <template v-if="signedIn">
      <div role="radiogroup" aria-label="Review status" class="grid grid-cols-2 gap-1.5 sm:grid-cols-4">
        <button
          v-for="s in STATUSES"
          :key="s"
          type="button"
          role="radio"
          :aria-checked="status === s"
          class="flex min-h-[44px] items-center justify-center gap-1.5 rounded-lg border px-2 text-[13px] font-medium transition"
          :class="[`tone-${statusTone(s)}`, status === s ? '' : 'border-line text-fg-2 hover:bg-surface-2']"
          :style="status === s ? 'border-color: color-mix(in srgb, var(--tone) 55%, transparent); background: color-mix(in srgb, var(--tone) 14%, transparent); color: var(--tone)' : ''"
          @click="status = s"
        >
          <span class="h-1.5 w-1.5 rounded-full" style="background: var(--tone)" />{{ STATUS_LABEL[s] }}
        </button>
      </div>
      <p class="-mt-1 text-[12px] text-muted">{{ STATUS_HINT[status] }}</p>
      <label class="flex flex-col gap-1.5">
        <span class="text-[12px] text-muted">What happened, and how you checked <span v-if="needsNote(status)" class="text-warn">(required)</span><span v-else class="opacity-70">(optional)</span></span>
        <textarea
          v-model="note"
          class="input min-h-[88px] w-full resize-y py-2 text-[13px] leading-snug"
          maxlength="1000"
          :rows="compact ? 3 : 2"
          placeholder="e.g. ARK pod restarted for the image bump; the next run succeeded (checked the cron log)"
        />
      </label>
      <div class="flex flex-wrap items-center justify-end gap-2">
        <span class="mr-auto text-[11.5px] text-muted tnum">{{ note.length }}/1000 · saved to the audit log</span>
        <button class="btn btn-primary min-h-[44px] px-4" :disabled="!ready" @click="save">
          <RefreshCw v-if="busy" class="h-3.5 w-3.5 animate-spin" />
          {{ busy ? 'Saving…' : 'Save review' }}
        </button>
      </div>
    </template>
    <a v-else :href="loginHref" class="btn min-h-[44px] self-start"><LogIn class="h-3.5 w-3.5" /> Sign in to review</a>
  </div>
</template>
