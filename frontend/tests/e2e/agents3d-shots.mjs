// Screenshots of the 3D map's agents layer (the drones). Opens /?view=3d on BASE_URL in headless Chromium and,
// with MOCK=1 (the default), answers /api/agents3d with the synthetic sessions below (made-up names), so the
// drones show whatever the real session list is. Saves desktop and phone-width shots to OUT.
//
//   pnpm dev:live &   node tests/e2e/agents3d-shots.mjs BASE_URL=http://127.0.0.1:3300 OUT=/tmp/shots
//   node tests/e2e/agents3d-shots.mjs MOCK=0 BASE_URL=https://server.ops.markcheli.com OUT=~/Desktop
import { mkdirSync } from 'node:fs'
import { join } from 'node:path'
import { chromium } from 'playwright'

for (const a of process.argv.slice(2)) {
  const i = a.indexOf('=')
  if (i > 0) process.env[a.slice(0, i)] = a.slice(i + 1)
}
const BASE = process.env.BASE_URL || 'http://127.0.0.1:3300'
const OUT = (process.env.OUT || '/tmp/agents3d-shots').replace(/^~/, process.env.HOME)
const MOCK = process.env.MOCK !== '0'
const WAIT = Number(process.env.WAIT || 9000)
const PREFIX = process.env.PREFIX || 'agents3d'
mkdirSync(OUT, { recursive: true })

const ago = (min) => new Date(Date.now() - min * 60_000).toISOString()
export const AGENTS = [
  { name: 'drones-demo', phase: 'running', place: 'mac-mini', repo: '83rr-control', app: 'control-page', model: 'opus', started_at: ago(40), last_at: ago(0.1), tool_calls: 120, recent_tools: ['Bash', 'Edit', 'Read', 'Bash', 'Edit', 'Bash'], tokens: 4_200_000 },
  { name: 'cookbook-fix', phase: 'waiting', place: 'mac-mini', repo: 'cookbook', app: 'cookbook', model: 'sonnet', started_at: ago(25), last_at: ago(3), tool_calls: 30, tokens: 400_000 },
  { name: 'tasks-sweep', phase: 'running', place: 'k3s', repo: 'tasks', app: 'tasks', model: 'opus', started_at: ago(12), tool_calls: 12, recent_tools: ['Read'] },
  { name: 'tasks-review', phase: 'running', place: 'cloud', repo: 'tasks', app: 'tasks', model: 'fable', started_at: ago(8) },
  { name: 'infra-check', phase: 'running', place: 'mac-mini', repo: 'homelab-k8s', app: null, model: 'haiku', started_at: ago(5) },
  { name: 'local-notes', phase: 'running', place: 'local', repo: 'knowledge', app: 'knowledge', model: 'local', started_at: ago(4), tokens: 20_000 },
  { name: 'beam-busy', phase: 'running', place: 'mac-mini', repo: 'cookbook', app: 'cookbook', model: 'opus', started_at: ago(9), tool_calls: 80, recent_tools: 9 },
  // Finished today: on the landing pad by the slab's front right corner, in the order they finished.
  { name: 'tallied-done', phase: 'finished', place: 'mac-mini', repo: 'tallied', app: 'tallied', model: 'opus', started_at: ago(30), last_at: ago(4) },
  { name: 'tasks-stopped', phase: 'stopped', place: 'k3s', repo: 'tasks', app: 'tasks', model: 'sonnet', started_at: ago(90), last_at: ago(50) },
  { name: 'old-fix', phase: 'resolved', place: 'mac-mini', repo: 'cookbook', app: 'cookbook', model: 'opus', started_at: ago(200), last_at: ago(120) },
  { name: 'morning-run', phase: 'ended', place: 'cloud', repo: 'knowledge', app: 'knowledge', model: 'haiku', started_at: ago(300), last_at: ago(240) },
]

const browser = await chromium.launch({ args: ['--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--ignore-gpu-blocklist'] })
const shots = [
  ['desktop', { width: 1440, height: 900 }, '/?view=3d'],
  ['phone', { width: 390, height: 844, isMobile: true, hasTouch: true, deviceScaleFactor: 2 }, '/?view=3d'],
  ['kiosk-privacy', { width: 1440, height: 900 }, '/?view=3d&kiosk=1&privacy=1'],
  // The first drone picked (its info panel), then the camera close to it.
  ['picked', { width: 1440, height: 900 }, '/?view=3d', 'pick'],
  ['closeup', { width: 1440, height: 900 }, '/?view=3d', 'close'],
  ['phone-picked', { width: 390, height: 844, isMobile: true, hasTouch: true, deviceScaleFactor: 2 }, '/?view=3d', 'pick'],
]
const only = process.env.ONLY ? process.env.ONLY.split(',') : null
let failed = false
for (const [label, vp, path, act] of shots) {
  if (only && !only.includes(label)) continue
  const { width, height, ...rest } = vp
  const ctx = await browser.newContext({ viewport: { width, height }, ...rest })
  const page = await ctx.newPage()
  const errors = []
  page.on('pageerror', (e) => errors.push(String(e)))
  page.on('console', (m) => m.type() === 'error' && errors.push(m.text()))
  if (MOCK) await page.route('**/api/agents3d', (r) => r.fulfill({ json: { available: true, agents: AGENTS } }))
  await page.goto(BASE + path, { waitUntil: 'networkidle' })
  await page.waitForTimeout(WAIT)
  if (act) {
    await page.evaluate((act) => {
      const name = window.__map3dAgents?.list()[0]?.name
      if (!name) return
      if (act === 'pick') return window.__map3dAgents.pick(name)
      const p = window.__map3dAgents.position(name)
      if (p) window.__map3dLook(p.x, p.z, 6, 0.3, 0.9, p.y)
    }, act)
    await page.waitForTimeout(6000)
  }
  const state = await page.evaluate(() => ({
    agents: window.__map3dAgents?.list().map((a) => a.name) ?? null,
    stats: window.__map3d ? { fps: window.__map3d.fps, draws: window.__map3d.draws, geometries: window.__map3d.geometries } : null,
    names: [...document.querySelectorAll('.m3-agent-label')].filter((d) => Number(d.style.opacity) > 0.05).map((d) => d.textContent),
  }))
  // NAME_<label>=file.png overrides a shot's file name (dashes in the label become underscores).
  const file = join(OUT, process.env[`NAME_${label.replace(/-/g, '_')}`] || `${PREFIX}-${label}.png`)
  await page.screenshot({ path: file })
  console.log(label, JSON.stringify(state), errors.length ? `ERRORS: ${errors.slice(0, 3).join(' | ')}` : 'no errors', file)
  if (errors.some((e) => !e.startsWith('Failed to load resource'))) {
    console.log('FAIL: errors on the page')
    failed = true
  }
  if (label === 'kiosk-privacy' && state.names.length) {
    console.log('FAIL: names shown in privacy mode')
    failed = true
  }
  await ctx.close()
}
await browser.close()
process.exit(failed ? 1 : 0)
