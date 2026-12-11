// Phone layout check: every Sessions page (and a few other tabs for comparison) must fit the screen at
// phone widths, with no page wider than the viewport, a top bar that stays put while scrolling and no
// form field small enough for iOS to zoom into. Runs the built app (pnpm build) in Chromium and WebKit
// with the synthetic worst-case data in tests/fixtures/sessions-stress.mjs; every /api call is answered
// here, so no backend is needed.
//
//   pnpm build && pnpm test:mobile                                  # check, exit 1 on any overflow
//   pnpm test:mobile BROWSERS=chromium WIDTHS=390x844 SHOTS=../docs/screenshots/sessions   # also save screenshots
//   pnpm test:mobile SIGNED_OUT=1 PAGES=/sessions=signed-out          # the signed-out card
//   pnpm test:mobile MOCK=0 BASE_URL=https://server.ops.markcheli.com PAGES=/sessions   # the live page, signed out
import { createReadStream, existsSync, mkdirSync, statSync } from 'node:fs'
import { createServer } from 'node:http'
import { extname, join, normalize } from 'node:path'
import { fileURLToPath } from 'node:url'
import { chromium, webkit } from 'playwright'
import { LONG_NAME, stressDetail, stressState } from '../fixtures/sessions-stress.mjs'

// Settings come from the environment or as KEY=value arguments (pnpm test:mobile SHOTS=... BROWSERS=...).
for (const a of process.argv.slice(2)) {
  const i = a.indexOf('=')
  if (i > 0) process.env[a.slice(0, i)] = a.slice(i + 1)
}
const ROOT = fileURLToPath(new URL('../../.output/public', import.meta.url))
const BROWSERS = (process.env.BROWSERS || 'chromium,webkit').split(',')
const WIDTHS = (process.env.WIDTHS || '390x844,375x667').split(',').map((s) => s.split('x').map(Number))
const SHOTS = process.env.SHOTS || ''
const MOCK = process.env.MOCK !== '0'
const SIGNED_OUT = process.env.SIGNED_OUT === '1'

// [path, label, tabs to click on that page (detail page)]
const DEFAULT_PAGES = [
  ['/sessions', 'overview'],
  [`/sessions/${LONG_NAME}`, 'session-detail', ['Activity', 'Prompt', 'Report', 'Files', 'Logs']],
  ['/sessions/checks', 'checks'],
  ['/sessions/mac-mini', 'mac-mini'],
  ['/sessions/how-it-works', 'how-it-works'],
  ['/mobile', 'cmp-mobile'],
  ['/alerts', 'cmp-alerts'],
  ['/apps', 'cmp-apps'],
]
// PAGES=/a,/b=label: other paths; the label names the screenshot.
const PAGES = process.env.PAGES
  ? process.env.PAGES.split(',').map((p) => {
      const [path, label] = p.split('=')
      return [path, label || path.replace(/\W+/g, '-').replace(/^-|-$/g, '') || 'home']
    })
  : DEFAULT_PAGES

const TYPES = { '.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css', '.json': 'application/json', '.png': 'image/png', '.svg': 'image/svg+xml', '.woff2': 'font/woff2', '.webmanifest': 'application/manifest+json' }

function serve() {
  if (!existsSync(join(ROOT, '200.html'))) throw new Error('No build: run `pnpm build` first')
  const server = createServer((req, res) => {
    const url = decodeURIComponent(new URL(req.url, 'http://x').pathname)
    let file = normalize(join(ROOT, url))
    if (!file.startsWith(ROOT)) return res.writeHead(403).end()
    if (existsSync(file) && statSync(file).isDirectory()) file = join(file, 'index.html')
    if (!existsSync(file)) file = join(ROOT, '200.html') // SPA fallback, as FastAPI does
    res.writeHead(200, { 'Content-Type': TYPES[extname(file)] || 'application/octet-stream' })
    createReadStream(file).pipe(res)
  })
  return new Promise((resolve) => server.listen(0, '127.0.0.1', () => resolve(server)))
}

async function mockApi(context) {
  const state = stressState()
  await context.route('**/api/**', async (route) => {
    const path = new URL(route.request().url()).pathname
    const json = (body, status = 200) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) })
    if (path === '/api/me') return json(SIGNED_OUT ? { signed_in: false, configured: true } : { signed_in: true, configured: true, email: 'demo@example.com', name: 'Demo User', csrf_token: 'demo' })
    if (path === '/api/sessions') return json(state)
    const m = path.match(/^\/api\/sessions\/([a-z0-9-]+)$/)
    if (m) return json(stressDetail(m[1]))
    return json({ detail: 'not in the layout check' }, 404)
  })
}

// Everything that sticks out past the right edge of the screen and isn't inside its own scroll box.
const MEASURE = () => {
  const de = document.documentElement
  const vw = de.clientWidth
  const scrolls = (el) => {
    const s = getComputedStyle(el)
    return ['auto', 'scroll', 'hidden', 'clip'].includes(s.overflowX)
  }
  const offenders = []
  for (const el of document.body.querySelectorAll('*')) {
    const r = el.getBoundingClientRect()
    if (r.width === 0 || r.right <= vw + 0.5) continue
    if (getComputedStyle(el).position === 'fixed') continue // off-canvas drawer, toasts
    let p = el.parentElement
    let clipped = false
    while (p && p !== document.body) {
      if (scrolls(p) || getComputedStyle(p).position === 'fixed') {
        clipped = true
        break
      }
      p = p.parentElement
    }
    if (clipped) continue
    // Report only the outermost offender of each branch.
    if (offenders.some((o) => o.el.contains(el))) continue
    const cls = typeof el.className === 'string' ? el.className : el.getAttribute('class') || ''
    offenders.push({ el, desc: `${el.tagName.toLowerCase()}${cls ? '.' + cls.trim().split(/\s+/).slice(0, 4).join('.') : ''} right=${Math.round(r.right)} w=${Math.round(r.width)} "${(el.textContent || '').trim().slice(0, 40)}"` })
  }
  const small = [...document.querySelectorAll('input, select, textarea')].filter((el) => el.getClientRects().length && parseFloat(getComputedStyle(el).fontSize) < 16).map((el) => `${el.tagName.toLowerCase()}[${el.getAttribute('type') || ''}] ${getComputedStyle(el).fontSize}`)
  const metas = [...document.querySelectorAll('meta[name=viewport]')].map((m) => m.content)
  return { scrollWidth: de.scrollWidth, clientWidth: vw, offenders: offenders.map((o) => o.desc), small, metas }
}

async function headerStays(page) {
  const top0 = await page.evaluate(() => document.querySelector('.app-topbar')?.getBoundingClientRect().top ?? null)
  await page.evaluate(() => window.scrollTo(0, 600))
  await page.waitForTimeout(150)
  const r = await page.evaluate(() => ({ top: document.querySelector('.app-topbar')?.getBoundingClientRect().top ?? null, left: document.querySelector('.app-topbar')?.getBoundingClientRect().left ?? null, y: window.scrollY, x: window.scrollX }))
  await page.evaluate(() => window.scrollTo(0, 0))
  // Sideways too: a page that can't pan keeps scrollX at 0.
  await page.evaluate(() => window.scrollTo(500, 0))
  const x = await page.evaluate(() => window.scrollX)
  await page.evaluate(() => window.scrollTo(0, 0))
  return { ok: top0 === 0 && (r.y === 0 || r.top === 0) && r.left === 0 && x === 0, top0, ...r, panX: x }
}

const server = MOCK && !process.env.BASE_URL ? await serve() : null
const base = process.env.BASE_URL || `http://127.0.0.1:${server.address().port}`
if (SHOTS) mkdirSync(SHOTS, { recursive: true })
let failed = 0
const rows = []

for (const name of BROWSERS) {
  const type = { chromium, webkit }[name]
  const browser = await type.launch()
  for (const [w, h] of WIDTHS) {
    const context = await browser.newContext({ viewport: { width: w, height: h }, deviceScaleFactor: 2, isMobile: name !== 'firefox', hasTouch: true, colorScheme: 'dark' })
    // iPhones draw overlay scrollbars; desktop WebKit's 10 px classic ones (main.css styles them) shrink the
    // visual viewport and would read as a 10 px pan on every page, so hide them as iOS does.
    await context.addInitScript(() => {
      document.addEventListener('DOMContentLoaded', () => {
        const s = document.createElement('style')
        s.textContent = '::-webkit-scrollbar { width: 0 !important; height: 0 !important; }'
        document.head.append(s)
      })
    })
    if (MOCK) await mockApi(context)
    const page = await context.newPage()
    for (const [path, label, tabs] of PAGES) {
      await page.goto(base + path, { waitUntil: 'networkidle' })
      await page.waitForTimeout(700)
      for (const tab of tabs ?? [null]) {
        if (tab) {
          await page.getByRole('tab', { name: new RegExp(`^${tab}`) }).click()
          await page.waitForTimeout(250)
        }
        const m = await page.evaluate(MEASURE)
        const hdr = await headerStays(page)
        const where = `${name} ${w}x${h} ${path}${tab ? ` [${tab}]` : ''}`
        const ok = m.scrollWidth <= m.clientWidth && !m.offenders.length && !m.small.length && m.metas.length === 1 && hdr.ok
        rows.push({ where, scrollWidth: m.scrollWidth, clientWidth: m.clientWidth, ok })
        console.log(`${ok ? 'ok  ' : 'FAIL'} ${where}: scrollWidth ${m.scrollWidth} / clientWidth ${m.clientWidth}${hdr.ok ? '' : ` header moved ${JSON.stringify(hdr)}`}`)
        for (const o of m.offenders.slice(0, 12)) console.log(`       wider than the screen: ${o}`)
        for (const s of m.small) console.log(`       field under 16 px (iOS zooms on focus): ${s}`)
        if (m.metas.length !== 1) console.log(`       viewport metas: ${JSON.stringify(m.metas)}`)
        if (!ok) failed++
        if (SHOTS && name === 'chromium' && !label.startsWith('cmp-')) {
          const suffix = tab && tab !== 'Activity' ? `-${tab.toLowerCase()}` : ''
          await page.screenshot({ path: join(SHOTS, `mobile-${label}${suffix}-${w}x${h}.png`), fullPage: true })
        }
      }
    }
    await context.close()
  }
  await browser.close()
}
server?.close()
console.log(failed ? `\n${failed} of ${rows.length} page views don't fit a phone screen.` : `\nAll ${rows.length} page views fit the screen.`)
process.exit(failed ? 1 : 0)
