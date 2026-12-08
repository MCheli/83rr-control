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

// Route paths live in the router chunk; each tab must be routable for deep links.
const js = assets.filter((f) => f.endsWith('.js')).map((f) => readFileSync(new URL(f, assetDir), 'utf8')).join('\n')
const routes = ['/overview', '/apps', '/apps/:name()', '/deploys', '/alerts', '/infrastructure', '/uptime', '/security', '/backups', '/logs', '/activity']
const missing = routes.filter((r) => !js.includes(`"${r}"`))
if (missing.length) fail(`routes missing from the bundle: ${missing.join(', ')}`)

console.log(`build ok: index.html + ${assets.length} assets, ${routes.length + 1} routes`)
