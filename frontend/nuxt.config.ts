import tailwindcss from '@tailwindcss/vite'

// Statically generated single-page app; FastAPI serves .output/public and the /api routes.
// `pnpm dev` proxies /api and /auth to CONTROL_API_TARGET (default: a local backend on :8000;
// point it at the live page with CONTROL_API_TARGET=http://192.168.1.179:30220).
const apiTarget = (process.env.CONTROL_API_TARGET || 'http://127.0.0.1:8000').replace(/\/$/, '')

export default defineNuxtConfig({
  ssr: false,
  devtools: { enabled: false },
  telemetry: false,
  compatibilityDate: '2025-07-15',
  // Nuxt 4 turns on noUncheckedIndexedAccess; keep Nuxt 3's typing (it flags ~300 array/record
  // lookups, mostly in the 3D map) and tighten it in its own change.
  typescript: { tsConfig: { compilerOptions: { noUncheckedIndexedAccess: false } } },
  css: ['uplot/dist/uPlot.min.css', '~/assets/main.css'],
  vite: { plugins: [tailwindcss()] },
  // plugins/update-check.client.ts replaces Nuxt's hourly outdated-build check (the app manifest it
  // reads, /_nuxt/builds/latest.json, stays on).
  experimental: { checkOutdatedBuildInterval: false },
  app: {
    pageTransition: { name: 'page', mode: 'out-in' },
    head: {
      title: '83rr control',
      htmlAttrs: { lang: 'en', 'data-theme': 'dark' },
      meta: [
        // maximum-scale stops iOS zooming into a field on focus; pinch zoom still works.
        { name: 'viewport', content: 'width=device-width, initial-scale=1, maximum-scale=1, viewport-fit=cover' },
        { name: 'color-scheme', content: 'dark light' },
        { name: 'theme-color', content: '#0a0b0f' },
        { name: 'robots', content: 'noindex' },
        // Home Screen web app (iPhone: Share > Add to Home Screen) opening the phone summary.
        // The top bar runs up under the status bar (black-translucent); the shell pads by the safe area.
        { name: 'apple-mobile-web-app-capable', content: 'yes' },
        { name: 'mobile-web-app-capable', content: 'yes' },
        { name: 'apple-mobile-web-app-status-bar-style', content: 'black-translucent' },
        { name: 'apple-mobile-web-app-title', content: '83rr' },
      ],
      link: [
        { rel: 'manifest', href: '/manifest.webmanifest' },
        { rel: 'apple-touch-icon', href: '/apple-touch-icon.png' },
        {
          rel: 'icon',
          href: "data:image/svg+xml,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 16 16'><defs><linearGradient id='g' x1='0' y1='0' x2='1' y2='1'><stop offset='0' stop-color='%238b5cf6'/><stop offset='1' stop-color='%2306b6d4'/></linearGradient></defs><rect width='16' height='16' rx='4' fill='url(%23g)'/><path d='M4 11V5h2l2 3 2-3h2v6' stroke='white' fill='none' stroke-width='1.6'/></svg>",
        },
      ],
    },
  },
  nitro: {
    devProxy: {
      '/api': { target: `${apiTarget}/api`, changeOrigin: true },
      '/auth': { target: `${apiTarget}/auth`, changeOrigin: true },
    },
  },
})
