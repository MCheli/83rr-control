// CI build check: the generated site exists and its index loads the Nuxt bundle.
import { existsSync, readFileSync, readdirSync } from 'node:fs'

const out = new URL('../.output/public/', import.meta.url)
const index = new URL('index.html', out)
if (!existsSync(index)) {
  console.error('missing .output/public/index.html')
  process.exit(1)
}
const html = readFileSync(index, 'utf8')
if (!html.includes('/_nuxt/')) {
  console.error('index.html does not reference /_nuxt/ assets')
  process.exit(1)
}
const assets = readdirSync(new URL('_nuxt/', out))
if (!assets.some((f) => f.endsWith('.js'))) {
  console.error('no JS bundle in .output/public/_nuxt')
  process.exit(1)
}
console.log(`build ok: index.html + ${assets.length} assets`)
