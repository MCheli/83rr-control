// New-build check for the Home Screen web app (plugins/update-check.client.ts wires it to the page).
// iOS resumes the app where it left off and freezes timers in the background, so after a deploy the
// phone can keep running the old build for days. On resume (and every few minutes while visible)
// fetch Nuxt's app manifest, /_nuxt/builds/latest.json, and compare its id with the build this page
// runs. A newer build reloads the page at once when nothing is in progress; otherwise a banner offers
// the refresh and the reload waits for the next safe moment.

export const UPDATE_MIN_GAP_MS = 30_000 // never fetch the manifest more often than this
export const UPDATE_INTERVAL_MS = 5 * 60_000 // poll while the page is visible
export const UPDATE_LOOP_GUARD_MS = 60_000 // never auto-reload twice for one build within this
export const UPDATE_GUARD_KEY = 'update-check:reloaded'

export interface UpdateEnv {
  /** The live build id, or null when it can't be told (offline, error, sign-in page, no id). */
  latest: () => Promise<string | null>
  /** True when a reload would lose nothing: no open sheet/dialog, focused field or typed input. */
  safe: () => boolean
  visible: () => boolean
  reload: () => void
  now: () => number
  /** sessionStorage, or null where it is unavailable. */
  storage: Pick<Storage, 'getItem' | 'setItem'> | null
  /** Called with true when the banner should show. */
  onPending: (pending: boolean) => void
}

/** The build id out of a manifest response; anything unexpected (HTML, a redirect, no id) is null. */
export function buildIdFrom(res: { ok: boolean; status: number; redirected?: boolean; headers: { get(name: string): string | null } }, body: unknown): string | null {
  if (!res.ok || res.status !== 200 || res.redirected) return null
  if (!(res.headers.get('content-type') ?? '').includes('json')) return null
  const id = (body as { id?: unknown } | null)?.id
  return typeof id === 'string' && /^[\w-]{6,}$/.test(id) ? id : null
}

export function createUpdateCheck(current: string, env: UpdateEnv) {
  let lastFetch = -Infinity
  let pending: string | null = null
  let inFlight = false

  function recentlyReloadedFor(id: string): boolean {
    try {
      const raw = env.storage?.getItem(UPDATE_GUARD_KEY)
      if (!raw) return false
      const { id: last, at } = JSON.parse(raw)
      return last === id && env.now() - at < UPDATE_LOOP_GUARD_MS
    } catch {
      return false
    }
  }

  /** Reload for the pending build if nothing is in progress; else keep (or show) the banner. */
  function tryReload(): boolean {
    if (!pending) return false
    if (env.safe() && !recentlyReloadedFor(pending)) {
      try {
        env.storage?.setItem(UPDATE_GUARD_KEY, JSON.stringify({ id: pending, at: env.now() }))
      } catch {}
      env.reload()
      return true
    }
    env.onPending(true)
    return false
  }

  /** One trigger (visibilitychange, pageshow, focus, the interval). */
  async function check(): Promise<void> {
    if (!env.visible()) return
    if (pending) {
      tryReload()
      return
    }
    if (inFlight || env.now() - lastFetch < UPDATE_MIN_GAP_MS) return
    lastFetch = env.now()
    inFlight = true
    let live: string | null = null
    try {
      live = await env.latest()
    } catch {
      live = null
    } finally {
      inFlight = false
    }
    if (!live || live === current) return
    pending = live
    tryReload()
  }

  /** The banner's Refresh button: the user asked, so no safety check and no loop guard. */
  function reloadNow() {
    env.reload()
  }

  return { check, reloadNow, pending: () => pending }
}

const NOT_TEXT = ['button', 'submit', 'reset', 'checkbox', 'radio', 'range', 'color', 'file']

/**
 * What counts as "something in progress" (the DOM side of UpdateEnv.safe): an open sheet, dialog,
 * palette or details panel (role="dialog"), a focused text field, or a form with unsaved changes
 * (it marks itself data-unsaved, as TriageEditor does).
 */
export function pageIsSafe(doc: Document): boolean {
  if (doc.querySelector('[role="dialog"], [aria-modal="true"], dialog[open], [data-unsaved]')) return false
  const active = doc.activeElement as HTMLElement | null
  if (active?.isContentEditable) return false
  if (active && /^(INPUT|TEXTAREA|SELECT)$/.test(active.tagName) && !NOT_TEXT.includes((active as HTMLInputElement).type)) return false
  return true
}
