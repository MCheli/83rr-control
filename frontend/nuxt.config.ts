// Statically generated single-page app; FastAPI serves .output/public and the /api routes.
export default defineNuxtConfig({
  ssr: false,
  devtools: { enabled: false },
  telemetry: false,
  compatibilityDate: '2025-07-15',
  css: ['~/assets/main.css'],
  app: {
    head: {
      title: '83rr control',
      htmlAttrs: { lang: 'en' },
      meta: [
        { name: 'viewport', content: 'width=device-width, initial-scale=1' },
        { name: 'color-scheme', content: 'light dark' },
        { name: 'robots', content: 'noindex' },
      ],
      link: [
        {
          rel: 'icon',
          href: "data:image/svg+xml,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 16 16'><rect width='16' height='16' rx='3' fill='%232563eb'/><path d='M4 11V5h2l2 3 2-3h2v6' stroke='white' fill='none' stroke-width='1.6'/></svg>",
        },
      ],
    },
  },
  nitro: {
    devProxy: { '/api': { target: 'http://127.0.0.1:8000/api', changeOrigin: true } },
  },
})
