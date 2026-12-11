<script setup lang="ts">
// The request path: Claude → dispatcher → gateway → session-bus → sessions, each coloured by its verdict.
// Wide screens draw it left to right; phones stack it top to bottom.
import { NuxtLink } from '#components'

const props = defineProps<{ state: SessionsState | null; explain?: boolean }>()

const running = computed(() => sessionRows(props.state).filter((r) => sessionPhase(r) === 'running').length)
const lv = (k: string) => verdict(props.state, k).level
const nodes = computed(() => [
  { t: 'Claude', s: 'claude.ai, Duet, Code', st: 'asks for a session', l: 'ok', to: null, zone: 'Anywhere' },
  { t: 'Dispatcher', s: 'session-dispatch on k3s', st: levelWord(lv('dispatcher')), l: lv('dispatcher'), to: '/sessions/mac-mini', zone: 'R630 server' },
  { t: 'Gateway', s: 'bus-gateway: the rules', st: levelWord(lv('gateway')), l: lv('gateway'), to: '/sessions/mac-mini', zone: 'Mac mini' },
  { t: 'session-bus', s: 'starts Claude Code', st: levelWord(lv('claude_cli')), l: lv('claude_cli'), to: '/sessions/mac-mini', zone: 'Mac mini' },
  {
    t: 'Sessions',
    s: running.value ? plural(running.value, 'running now', 'running now') : 'none running',
    st: `permissions ${levelWord(lv('permissions'))}`,
    l: lv('permissions'),
    to: '/sessions/checks',
    zone: 'Mac mini',
  },
])
const links = computed(() => [
  { label: 'MCP over HTTPS', l: 'ok' },
  { label: 'ssh, one fixed command', l: lv('dispatcher') },
  { label: 'local, same machine', l: lv('gateway') },
  { label: 'claude --bg', l: lv('claude_cli') },
])
const W = 170
const H = 78
const Y = 58
const xs = [10, 215, 420, 625, 830]
</script>

<template>
  <div>
    <!-- Wide: one row, zones behind. -->
    <svg class="hidden w-full sm:block" viewBox="0 0 1000 180" role="img" aria-label="Claude to dispatcher to gateway to session-bus to sessions">
      <g class="zones">
        <rect x="2" y="22" width="186" height="126" rx="10" />
        <rect x="205" y="22" width="190" height="126" rx="10" />
        <rect x="410" y="22" width="588" height="126" rx="10" />
      </g>
      <g class="zone-t">
        <text x="12" y="38">ANYWHERE</text>
        <text x="215" y="38">R630 SERVER · LAN</text>
        <text x="420" y="38">MAC MINI · ~/repos</text>
      </g>
      <g v-for="(k, i) in links" :key="k.label" :class="`tone-${levelTone(k.l)}`">
        <path class="link" :d="`M${xs[i] + W} ${Y + H / 2}H${xs[i + 1] - 4}`" />
        <path class="link" :d="`M${xs[i + 1] - 9} ${Y + H / 2 - 4}L${xs[i + 1] - 3} ${Y + H / 2}L${xs[i + 1] - 9} ${Y + H / 2 + 4}`" />
        <path v-if="running && k.l === 'ok'" class="flow" :d="`M${xs[i] + W} ${Y + H / 2}H${xs[i + 1] - 6}`" />
        <path class="link faint" :d="`M${(xs[i] + W + xs[i + 1]) / 2} ${Y + H / 2 + 6}V${Y + H + 18}`" />
        <text class="lbl" :x="(xs[i] + W + xs[i + 1]) / 2" :y="Y + H + 30" text-anchor="middle">{{ k.label }}</text>
      </g>
      <a v-for="(n, i) in nodes" :key="n.t" :href="n.to ?? undefined" :class="n.to ? 'cursor-pointer' : ''" @click.prevent="n.to && navigateTo(n.to)">
        <g class="node" :class="`tone-${levelTone(n.l)}`">
          <rect :x="xs[i]" :y="Y" :width="W" :height="H" rx="10" />
          <text class="t" :x="xs[i] + 14" :y="Y + 24">{{ n.t }}</text>
          <text class="s" :x="xs[i] + 14" :y="Y + 42">{{ n.s }}</text>
          <circle :cx="xs[i] + 18" :cy="Y + 60" r="3.5" />
          <text class="st" :x="xs[i] + 28" :y="Y + 64">{{ n.st }}</text>
        </g>
      </a>
    </svg>

    <!-- Phones: a vertical list. -->
    <ol class="flex flex-col sm:hidden">
      <li v-for="(n, i) in nodes" :key="n.t" class="flex flex-col">
        <component :is="n.to ? NuxtLink : 'div'" :to="n.to ?? undefined" class="flex items-center gap-3 rounded-lg border border-line bg-surface-2 px-3 py-2.5" :class="`tone-${levelTone(n.l)}`">
          <span class="h-2 w-2 shrink-0 rounded-full" style="background: var(--tone)" />
          <div class="min-w-0 flex-1">
            <div class="text-[13px] font-semibold">{{ n.t }} <span class="font-normal text-muted">· {{ n.zone }}</span></div>
            <div class="truncate text-[12px] text-muted">{{ n.s }}</div>
          </div>
          <span class="text-[12px]" style="color: var(--tone)">{{ n.st }}</span>
        </component>
        <div v-if="i < links.length" class="flex items-center gap-2 py-1 pl-[15px] text-[11px] text-muted" :class="`tone-${levelTone(links[i].l)}`">
          <span class="h-4 w-px" style="background: var(--tone)" />{{ links[i].label }}
        </div>
      </li>
    </ol>

    <div class="mt-2 flex flex-wrap items-center gap-x-4 gap-y-1 text-[11.5px] text-muted">
      <span class="flex items-center gap-1.5"><span class="h-2 w-2 rounded-full bg-ok" />working</span>
      <span class="flex items-center gap-1.5"><span class="h-2 w-2 rounded-full bg-warn" />needs a look</span>
      <span class="flex items-center gap-1.5"><span class="h-2 w-2 rounded-full bg-bad" />broken</span>
      <span class="flex items-center gap-1.5"><span class="h-2 w-2 rounded-full bg-muted" />not checked yet</span>
      <NuxtLink v-if="!explain" to="/sessions/how-it-works" class="ml-auto hover:text-fg">What each part does</NuxtLink>
    </div>
  </div>
</template>

<style scoped>
.zones rect {
  fill: var(--surface-2);
  stroke: var(--line);
}
.zone-t text {
  fill: var(--muted);
  font-size: 10px;
  font-weight: 600;
  letter-spacing: 0.08em;
}
.node rect {
  fill: var(--surface);
  stroke: color-mix(in srgb, var(--tone) 55%, var(--line));
  stroke-width: 1.2;
}
a .node:hover rect {
  fill: var(--surface-3);
}
.node circle {
  fill: var(--tone);
}
.node .t {
  fill: var(--fg);
  font-size: 14px;
  font-weight: 600;
}
.node .s {
  fill: var(--muted);
  font-size: 11px;
}
.node .st {
  fill: var(--tone);
  font-size: 11px;
}
.link {
  stroke: var(--tone);
  stroke-width: 1.6;
  fill: none;
}
.link.faint {
  stroke: var(--line-2);
  stroke-width: 1;
}
.lbl {
  fill: var(--muted);
  font-size: 10.5px;
}
.flow {
  stroke: var(--accent-2);
  stroke-width: 2;
  fill: none;
  stroke-dasharray: 4 10;
  animation: flow 1.2s linear infinite;
}
@keyframes flow {
  to {
    stroke-dashoffset: -28;
  }
}
</style>
