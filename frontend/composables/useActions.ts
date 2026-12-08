// App actions (sync / restart / rollback / resume auto-sync), shared by the app page and the cluster
// map. One <ActionConfirm /> lives in the layout; anything can open it with request():
//
//   const { can, request, entry } = useActions(() => appName)
//   if (can('restart')) request('restart')
//
// Every action goes through that confirm dialog, sends the X-CSRF-Token from /api/me, toasts the
// result and refreshes all data. Buttons only show when signed in and the catalog lists the action.

import type { CatalogApp, Revision } from './useAuth'

export type ActionName = 'sync' | 'restart' | 'rollback' | 'resume_autosync'

export const ACTION_LABELS: Record<ActionName, string> = {
  sync: 'Sync',
  restart: 'Restart',
  rollback: 'Roll back',
  resume_autosync: 'Resume auto-sync',
}

export function actionSummary(action: ActionName, app: string, rev?: Revision | null): string {
  switch (action) {
    case 'sync':
      return `Argo CD syncs ${app} to the latest commit on main right now instead of waiting for its next poll. Nothing changes if it is already in sync.`
    case 'restart':
      return `Rolling restart of every Deployment and StatefulSet in ${app}. Pods are replaced one at a time; a single-replica app is briefly unavailable.`
    case 'rollback':
      return rev
        ? `Pins ${app} to revision ${short(rev.revision)}${rev.image ? ` (${shortImage(rev.image)})` : ''} and pauses auto-sync, so later commits and Image Updater bumps do not apply until you resume it.`
        : `Pins ${app} to an earlier revision and pauses auto-sync until you resume it.`
    case 'resume_autosync':
      return `Turns auto-sync back on for ${app}. Argo CD then moves it to the latest commit on main (and the newest image), undoing the rollback pin.`
  }
}

function short(r?: string | null) {
  return r ? r.slice(0, 7) : '?'
}

interface DialogState {
  open: boolean
  app: string
  action: ActionName
  revisions: Revision[]
  busy: boolean
}
const dialog = reactive<DialogState>({ open: false, app: '', action: 'sync', revisions: [], busy: false })

export function useActionDialog() {
  return dialog
}

export function useActions(app: MaybeRefOrGetter<string | null | undefined>) {
  const { signedIn, catalog } = useAuth()
  const entry = computed<CatalogApp | null>(() => {
    const a = toValue(app)
    return (a && catalog.value?.apps?.[a]) || null
  })
  function can(action: ActionName) {
    return signedIn.value && !!entry.value?.actions?.includes(action) && !entry.value?.protected
  }
  function request(action: ActionName) {
    const a = toValue(app)
    if (!a || !can(action)) return
    Object.assign(dialog, { open: true, app: a, action, revisions: entry.value?.revisions ?? [], busy: false })
  }
  return {
    entry,
    signedIn,
    can,
    request,
    // `pinned`: auto-sync was on and a rollback paused it (an app that never auto-synced is not pinned).
    autosync: computed(() => !(entry.value?.pinned ?? entry.value?.autosync === false)),
    revisions: computed(() => entry.value?.revisions ?? []),
    available: computed(() => (['sync', 'restart', 'rollback'] as ActionName[]).filter(can)),
  }
}

/** Called by <ActionConfirm /> once the user confirmed. */
export async function performAction(app: string, action: ActionName, opts: { revision_id?: string | number; reason?: string }) {
  dialog.busy = true
  try {
    const res = await runAction(app, action, opts)
    const label = `${ACTION_LABELS[action]} ${app}`
    if (res.status === 'ok') toast('ok', `${label}: done`, res.detail)
    else if (res.status === 'pending') toast('info', `${label}: started`, res.detail ?? 'Argo CD is working on it; the page refreshes by itself.')
    else toast('bad', `${label}: failed`, res.detail, 10_000)
    dialog.open = res.status === 'error' ? dialog.open : false
    await refreshAll()
    setTimeout(() => refreshAll(), 5000)
    return res
  } catch (e: any) {
    toast('bad', `${ACTION_LABELS[action]} ${app}: failed`, e?.message ?? 'network error', 10_000)
  } finally {
    dialog.busy = false
  }
}
