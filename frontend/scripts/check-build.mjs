// CI build check: the generated site exists, its index loads the Nuxt bundle, and the app shell's
// pieces made it into the bundle (every tab route, the bundled fonts, the stylesheet).
import { existsSync, readFileSync, readdirSync } from 'node:fs'

const out = new URL('../.output/public/', import.meta.url)
const index = new URL('index.html', out)
const fail = (msg) => {
  console.error(msg)
  process.exit(1)
}

if (!existsSync(index)) fail('missing .output/public/index.html')
const html = readFileSync(index, 'utf8')
if (!html.includes('/_nuxt/')) fail('index.html does not reference /_nuxt/ assets')

const assetDir = new URL('_nuxt/', out)
const assets = readdirSync(assetDir)
if (!assets.some((f) => f.endsWith('.js'))) fail('no JS bundle in .output/public/_nuxt')
if (!assets.some((f) => f.endsWith('.css'))) fail('no stylesheet in .output/public/_nuxt')
if (!assets.some((f) => f.endsWith('.woff2'))) fail('fonts were not bundled (no .woff2 in _nuxt)')

// The new-build check (plugins/update-check.client.ts) compares this page's build id with the app
// manifest's; both must exist and agree, or the phone would never (or always) see a new build.
const buildId = html.match(/buildId:"([\w-]+)"/)?.[1]
const latestFile = new URL('_nuxt/builds/latest.json', out)
if (!buildId) fail('index.html has no app.buildId')
if (!existsSync(latestFile)) fail('missing _nuxt/builds/latest.json (Nuxt app manifest)')
if (JSON.parse(readFileSync(latestFile, 'utf8')).id !== buildId) fail('builds/latest.json id differs from index.html buildId')

// Route paths live in the router chunk (`path:"/apps"`); each tab must be routable for deep links. The
// minifier picks the quote: Vite 8 / Rolldown (Nuxt 4) writes template literals (path:`/apps`), older
// builds double quotes.
const js = assets.filter((f) => f.endsWith('.js')).map((f) => readFileSync(new URL(f, assetDir), 'utf8')).join('\n')
const routes = ['/overview', '/apps', '/apps/:name()', '/deploys', '/alerts', '/infrastructure', '/uptime', '/security', '/backups', '/logs', '/activity', '/mobile']
const escape = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
const missing = routes.filter((r) => !new RegExp('path:\\s*(["\'`])' + escape(r) + '\\1').test(js))
if (missing.length) fail(`routes missing from the bundle: ${missing.join(', ')}`)

// Home Screen web app: index.html links the manifest and touch icon; the manifest opens the phone
// summary standalone with scope / (so /auth/callback stays inside the app); every icon exists at its size.
for (const tag of [
  '<link rel="manifest" href="/manifest.webmanifest">',
  '<link rel="apple-touch-icon" href="/apple-touch-icon.png">',
  '<meta name="apple-mobile-web-app-capable" content="yes">',
  '<meta name="apple-mobile-web-app-title" content="83rr">',
]) {
  if (!html.includes(tag)) fail(`index.html is missing ${tag}`)
}
if (!/<meta name="viewport" content="[^"]*viewport-fit=cover/.test(html)) fail('viewport lacks viewport-fit=cover')
const manifest = JSON.parse(readFileSync(new URL('manifest.webmanifest', out), 'utf8'))
if (manifest.start_url !== '/mobile' || manifest.scope !== '/' || manifest.display !== 'standalone') {
  fail(`manifest start_url/scope/display wrong: ${manifest.start_url} ${manifest.scope} ${manifest.display}`)
}
const pngSize = (file) => {
  const buf = readFileSync(new URL(file.replace(/^\//, ''), out))
  if (buf.subarray(1, 4).toString('ascii') !== 'PNG') fail(`${file} is not a PNG`)
  // colour type 2 (RGB): iOS fills transparent icon pixels with black
  return { size: `${buf.readUInt32BE(16)}x${buf.readUInt32BE(20)}`, opaque: buf[25] === 2 || buf[25] === 0 }
}
for (const icon of manifest.icons) {
  if (pngSize(icon.src).size !== icon.sizes) fail(`${icon.src} is not ${icon.sizes}`)
}
if (!manifest.icons.some((i) => i.purpose === 'maskable')) fail('manifest has no maskable icon')
const touch = pngSize('/apple-touch-icon.png')
if (touch.size !== '180x180' || !touch.opaque) fail('apple-touch-icon.png must be an opaque 180x180 PNG')

console.log(`build ok: index.html + ${assets.length} assets, ${routes.length + 1} routes, manifest + ${manifest.icons.length + 1} icons`)
