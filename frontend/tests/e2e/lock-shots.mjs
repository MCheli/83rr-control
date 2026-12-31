// Screenshots of the lock page's move card with made-up numbers (no backend): running, just
// restarted, retry pending, paused, stopped at a problem, done; at 390 px and desktop, light and
// dark, each with its history. Also fails if the page is wider than the viewport.
//
//   pnpm build && node tests/e2e/lock-shots.mjs SHOTS=../docs/screenshots/lock
import { createReadStream, existsSync, mkdirSync, statSync } from 'node:fs'
import { createServer } from 'node:http'
import { extname, join, normalize } from 'node:path'
import { fileURLToPath } from 'node:url'
import { chromium } from 'playwright'

for (const a of process.argv.slice(2)) {
  const i = a.indexOf('=')
  if (i > 0) process.env[a.slice(0, i)] = a.slice(i + 1)
}
const ROOT = fileURLToPath(new URL('../../.output/public', import.meta.url))
const SHOTS = process.env.SHOTS || ''
const TYPES = { '.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css', '.json': 'application/json', '.svg': 'image/svg+xml', '.woff2': 'font/woff2' }

const now = Date.now()
const iso = (msFromNow) => new Date(now + msFromNow).toISOString()
const GB = 1e9
const base = {
  direction: 'in',
  files_total: 2140,
  bytes_total: 3180 * GB,
  folders: [
    { label: 'A', display: 'Folder A', state: 'done', files_total: 1260, files_done: 1260, bytes_total: 1410 * GB, bytes_done: 1410 * GB },
    { label: 'B', display: 'Folder B', state: 'moving', files_total: 880, files_done: 312, bytes_total: 1770 * GB, bytes_done: 702 * GB },
  ],
  files_done: 1572,
  bytes_done: 2112 * GB,
  percent: 66.6,
  speed_now_bps: 14.2e6,
  speed_1h_bps: 12.9e6,
  speed_6h_bps: 13.4e6,
  estimating: false,
  eta_low_s: 0.8 * 86400,
  eta_high_s: 1.2 * 86400,
  finish_at: iso(86400e3),
  checks_failed: 0,
  last_success: iso(-240e3),
  last_progress: iso(-2e3),
  started: iso(-3.1 * 86400e3),
  lock_when_done: true,
}
const STATES = {
  running: { ...base, state: 'running', current: { label: 'B', display: 'Folder B', index: 313, of: 880, size: 28.4 * GB, stage: 'checking', percent: 37.2 } },
  paused: { ...base, state: 'paused', paused_by: 'you' },
  'paused-array': { ...base, state: 'paused', paused_by: 'array_check' },
  stopped: { ...base, state: 'stopped', halted: 'checksum_mismatch', halted_at: iso(-3600e3), checks_failed: 1 },
  done: {
    ...base, state: 'done', lock_when_done: false, files_done: 2140, bytes_done: 3180 * GB, percent: 100,
    folders: base.folders.map((f) => ({ ...f, state: 'done', files_done: f.files_total, bytes_done: f.bytes_total })),
  },
}
STATES.locked = { ...STATES.done, locked: true, lock_when_done: true }
// Just after a pod restart: the service keeps the overall percent it showed before (72.4, which
// counted the big file in progress) while the bytes done went back to the finished files only.
STATES.restarted = { ...base, state: 'running', percent: 72.4, bytes_done: 2100 * GB, folders: [base.folders[0], { ...base.folders[1], bytes_done: 690 * GB }],
  estimating: true, speed_now_bps: 0, current: { label: 'B', display: 'Folder B', index: 313, of: 880, size: 28.4 * GB, stage: 'copying', percent: 0.4 } }
STATES.retry = { ...base, state: 'running', waiting_files: 3, next_retry_at: iso(9 * 60e3) }
const EV = (s, kind, detail) => ({ t: iso(-s * 1000), kind, ...(detail ? { detail } : {}) })
const EVENTS = {
  // newest first, as the service sends them
  restarted: [EV(55, 'migration_started', 'in'), EV(60, 'boot', 'setting_up'), EV(90, 'migration_ended', 'in paused'), EV(86400, 'migration_started', 'in')],
  paused: [EV(600, 'migration_paused'), EV(600, 'migration_ended', 'in paused'), EV(86400, 'migration_started', 'in')],
  running: [EV(86400, 'migration_started', 'in'), EV(86460, 'setup_started')],
}
function status(name) {
  const m = STATES[name]
  const done = name === 'locked'
  return {
    phase: done ? 'locked' : 'setting_up',
    vaults: 2,
    can_start: false,
    opens_at: done ? iso(6.9 * 86400e3) : undefined,
    settings: { period_s: 604800, session_s: 10800 },
    drand: { ok: true },
    migration: m,
    server_time: new Date(now).toISOString(),
  }
}

const server = createServer((req, res) => {
  const url = decodeURIComponent(new URL(req.url, 'http://x').pathname)
  let file = normalize(join(ROOT, url))
  if (!file.startsWith(ROOT)) return res.writeHead(403).end()
  if (existsSync(file) && statSync(file).isDirectory()) file = join(file, 'index.html')
  if (!existsSync(file)) file = join(ROOT, '200.html')
  res.writeHead(200, { 'Content-Type': TYPES[extname(file)] || 'application/octet-stream' })
  createReadStream(file).pipe(res)
})
await new Promise((r) => server.listen(0, '127.0.0.1', r))
const BASE = `http://127.0.0.1:${server.address().port}`
if (SHOTS) mkdirSync(SHOTS, { recursive: true })

const browser = await chromium.launch()
let bad = 0
for (const [w, h, size] of [[390, 844, 'phone'], [1280, 900, 'desktop']]) {
  for (const theme of ['light', 'dark']) {
    for (const name of Object.keys(STATES)) {
      const ctx = await browser.newContext({ viewport: { width: w, height: h }, deviceScaleFactor: 2, colorScheme: theme })
      await ctx.addInitScript((t) => localStorage.setItem('cp-theme', t), theme)
      const page = await ctx.newPage()
      await page.route('**/api/lock/me', (r) => r.fulfill({ json: { signed_in: true, email: 'me@example.com', csrf_token: 'x', sign_in_url: '#' } }))
      await page.route('**/api/lock/status', (r) => r.fulfill({ json: status(name) }))
      await page.route('**/api/lock/events', (r) => r.fulfill({ json: { events: EVENTS[name] || [] } }))
      await page.goto(`${BASE}/lock`)
      await page.waitForSelector(name === 'locked' ? '[data-testid=state]' : '[data-testid=migration]')
      const over = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)
      if (over > 0) {
        console.log(`OVERFLOW ${size} ${theme} ${name}: ${over}px`)
        bad++
      }
      if (SHOTS) await page.screenshot({ path: join(SHOTS, `${size}-${theme}-${name}.png`), fullPage: true })
      await ctx.close()
    }
  }
}
await browser.close()
server.close()
console.log(bad ? `${bad} layouts overflow` : 'lock page: no overflow at 390 px or desktop')
process.exit(bad ? 1 : 0)
