// Loads a new build when the Home Screen app comes back after a deploy (utils/updateCheck.ts).
// Replaces Nuxt's own outdated-build check (off in nuxt.config.ts), which polls hourly, stalls while
// iOS has the app suspended and only swaps builds on the next route change. The kiosk's daily
// reload (ClusterMap.vue) stays as a backstop.
export default defineNuxtPlugin(() => {
  const app = useRuntimeConfig().app
  const available = useState('update-available', () => false)
  const current = app.buildId
  if (!current) return

  const manifest = `${app.buildAssetsDir.replace(/\/?$/, '/')}builds/latest.json`
  let storage: Storage | null = null
  try {
    storage = window.sessionStorage
  } catch {}

  const updates = createUpdateCheck(current, {
    async latest() {
      const res = await fetch(manifest, { cache: 'no-store', credentials: 'same-origin' })
      return buildIdFrom(res, await res.json().catch(() => null))
    },
    safe: () => pageIsSafe(document),
    visible: () => document.visibilityState === 'visible',
    reload: () => window.location.reload(),
    now: () => Date.now(),
    storage,
    onPending: (pending) => (available.value = pending),
  })

  const run = () => void updates.check()
  document.addEventListener('visibilitychange', run)
  window.addEventListener('pageshow', run) // also a back-forward-cache restore (event.persisted)
  window.addEventListener('focus', run)
  setInterval(run, UPDATE_INTERVAL_MS)
})
