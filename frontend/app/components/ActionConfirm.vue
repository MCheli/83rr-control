<script setup lang="ts">
// The one confirm dialog for every app action. Mounted once in the layout; open it with
// useActions(app).request(action). Rollback needs a revision picked and the app name typed.
import { RotateCcw, Play, RefreshCw, Undo2, X } from '@lucide/vue'
import type { ActionName } from '~/composables/useActions'

const d = useActionDialog()
const revisionId = ref<string | number | null>(null)
const typed = ref('')
const reason = ref('')
const now = useNow()

const icons: Record<ActionName, any> = { sync: RefreshCw, restart: RotateCcw, rollback: Undo2, resume_autosync: Play }
const rev = computed(() => d.revisions.find((r) => r.id === revisionId.value) ?? null)
const needsTyping = computed(() => d.action === 'rollback')
const ready = computed(() => {
  if (d.busy) return false
  if (d.action === 'rollback') return revisionId.value != null && typed.value.trim() === d.app
  return true
})
const danger = computed(() => d.action === 'rollback' || d.action === 'restart')

watch(
  () => d.open,
  (o) => {
    if (o) {
      revisionId.value = null
      typed.value = ''
      reason.value = ''
    }
  },
)

function close() {
  if (!d.busy) d.open = false
}
async function confirm() {
  if (!ready.value) return
  await performAction(d.app, d.action, {
    ...(d.action === 'rollback' && revisionId.value != null ? { revision_id: revisionId.value } : {}),
    ...(reason.value.trim() ? { reason: reason.value.trim() } : {}),
  })
}
function onKey(e: KeyboardEvent) {
  if (e.key === 'Escape') close()
}
</script>

<template>
  <Teleport to="body">
    <Transition name="fade">
      <div v-if="d.open" class="fixed inset-0 z-50 bg-black/60 backdrop-blur-sm" @click="close" />
    </Transition>
    <Transition name="pop">
      <div
        v-if="d.open"
        class="fixed inset-x-3 top-[max(10vh,calc(env(safe-area-inset-top)+8px))] z-50 mx-auto max-h-[calc(90vh-env(safe-area-inset-bottom)-8px)] max-w-lg overflow-y-auto rounded-2xl border border-line-2 bg-surface shadow-2xl"
        role="dialog"
        aria-modal="true"
        @keydown="onKey"
      >
        <div class="flex items-start gap-3 border-b border-line p-5" :class="danger ? 'tone-bad' : 'tone-accent'">
          <span class="grid h-9 w-9 shrink-0 place-items-center rounded-xl" style="background: color-mix(in srgb, var(--tone) 15%, transparent); color: var(--tone)">
            <component :is="icons[d.action]" class="h-4.5 w-4.5" />
          </span>
          <div class="min-w-0 flex-1">
            <div class="text-[15px] font-semibold">{{ ACTION_LABELS[d.action] }} <span class="font-mono">{{ d.app }}</span>?</div>
            <p class="mt-1 text-[13px] text-fg-2">{{ actionSummary(d.action, d.app, rev) }}</p>
          </div>
          <button class="tap -m-1 rounded-md p-1 text-muted hover:text-fg" aria-label="Close" @click="close"><X class="h-4 w-4" /></button>
        </div>

        <div class="flex flex-col gap-4 p-5">
          <div v-if="d.action === 'rollback'">
            <div class="mb-2 text-[12px] font-medium text-muted">Roll back to</div>
            <div v-if="d.revisions.length" class="max-h-56 overflow-y-auto rounded-lg border border-line">
              <label
                v-for="(r, i) in d.revisions"
                :key="r.id"
                class="flex cursor-pointer items-center gap-3 border-b border-line/60 px-3 py-2 last:border-0 hover:bg-surface-2"
                :class="revisionId === r.id ? 'bg-surface-2' : ''"
              >
                <input v-model="revisionId" type="radio" :value="r.id" class="accent-[var(--accent)]" />
                <div class="min-w-0 flex-1">
                  <div class="flex items-center gap-2 text-[13px]">
                    <code class="font-mono">{{ (r.revision ?? '').slice(0, 7) || r.id }}</code>
                    <Badge v-if="i === 0" tone="ok" label="current" />
                  </div>
                  <div class="truncate font-mono text-[11.5px] text-muted">{{ r.image ? shortImage(r.image) : 'no image recorded' }}</div>
                </div>
                <span class="shrink-0 text-[12px] text-muted">{{ ago(r.deployed_at, now) }}</span>
              </label>
            </div>
            <EmptyState v-else compact detail="The catalog lists no earlier revisions for this app." />
          </div>

          <div v-if="needsTyping">
            <label class="mb-1.5 block text-[12px] text-muted">Type <code class="font-mono text-fg">{{ d.app }}</code> to confirm</label>
            <input v-model="typed" class="input w-full font-mono" :placeholder="d.app" autocomplete="off" spellcheck="false" @keydown.enter="confirm" />
          </div>

          <div>
            <label class="mb-1.5 block text-[12px] text-muted">Reason <span class="opacity-70">(optional, goes in the audit log)</span></label>
            <input v-model="reason" class="input w-full" placeholder="e.g. bad image after deploy" maxlength="200" @keydown.enter="!needsTyping && confirm()" />
          </div>
        </div>

        <div class="flex items-center justify-end gap-2 border-t border-line bg-bg-2 px-5 py-3">
          <button class="btn" :disabled="d.busy" @click="close">Cancel</button>
          <button class="btn" :class="danger ? 'btn-danger' : 'btn-primary'" :disabled="!ready" @click="confirm">
            <RefreshCw v-if="d.busy" class="h-3.5 w-3.5 animate-spin" />
            {{ d.busy ? 'Working…' : `${ACTION_LABELS[d.action]} ${d.app}` }}
          </button>
        </div>
      </div>
    </Transition>
  </Teleport>
</template>
