<script setup lang="ts">
// The 3D map's legend for its host and network layers (utils/map3dLayers.ts), with a toggle per layer on the
// normal page (the kiosk always shows both). One short row per cue.
defineProps<{
  showHost: boolean
  showNet: boolean
  kiosk?: boolean
  /** /api/net3d could count the edge's requests per route (else the trails are the configured routes only). */
  measured?: boolean | null
  /** The agents layer (utils/map3dAgents.ts): on or off, and how many drones it shows. */
  showAgents?: boolean
  agentCount?: number
}>()
const emit = defineEmits<{ toggle: [layer: 'host' | 'net' | 'agents'] }>()
</script>

<template>
  <div class="m3-lk" :class="{ kiosk }">
    <div class="hd">
      <span>HOST · THE R630</span>
      <button v-if="!kiosk" :class="{ on: showHost }" :aria-pressed="showHost" @click="emit('toggle', 'host')">{{ showHost ? 'on' : 'off' }}</button>
    </div>
    <template v-if="showHost">
      <span><i style="color: #7ff3ff">▦</i>CPU: 2 chips, a tile per core, lit = busy</span>
      <span><i style="color: #ff944a">▮</i>MEMORY: 4 sticks fill up: apps · <b style="color: #6f8ff5">cache</b> · free</span>
      <span><i style="color: #2db3db">◯</i>drums: disks filled = used · ticks = I/O</span>
      <span><i style="color: #40f28c">▪</i>bay lights = RAID disks · block = UPS</span>
    </template>
    <div class="hd">
      <span>NETWORK</span>
      <button v-if="!kiosk" :class="{ on: showNet }" :aria-pressed="showNet" @click="emit('toggle', 'net')">{{ showNet ? 'on' : 'off' }}</button>
    </div>
    <template v-if="showNet">
      <span><i style="color: #5fd4ff">☁</i>cloud over edge: LAN port, <b style="color: #5fd4ff">in ↓</b> / <b style="color: #ffb454">out ↑</b> (log)</span>
      <span v-if="measured !== false"><i style="color: #73f2ff">┗</i>edge → app trails: requests/min, measured</span>
      <span v-else><i style="color: #73f2ff">┗</i>edge → app: configured routes</span>
      <span><i style="color: #9d8cff">┅</i>allowed route; trails = the app's own traffic</span>
      <span><i style="color: #4f8fa0">╋</i>streets between namespaces: drawn, not wiring</span>
      <span><i style="color: #7a6fd6">⬡</i>floor ring: home network devices</span>
    </template>
    <div class="hd">
      <span>AGENTS<template v-if="showAgents && agentCount"> · {{ agentCount }}</template></span>
      <button v-if="!kiosk" :class="{ on: showAgents }" :aria-pressed="!!showAgents" @click="emit('toggle', 'agents')">{{ showAgents ? 'on' : 'off' }}</button>
    </div>
    <template v-if="showAgents">
      <span><i style="color: #4db8ff">●</i>LED on top, blinking: <b style="color: #4db8ff">running</b> · <b style="color: #fbbf24">waiting</b> · <b style="color: #ff6b5a">blocked</b></span>
      <span><i style="color: #c7d1db">✣</i>tint = where it runs: <b style="color: #c7d1db">Mac</b> · <b style="color: #2fd9bf">k3s</b> · <b style="color: #a68cff">cloud</b> · <b style="color: #ff944a">local</b></span>
      <span><i style="color: #a9eefc">◇</i>size = tokens · spin = busy</span>
      <span><i style="color: #4db8ff">┃</i>beam onto its app = making tool calls</span>
      <span><i style="color: #34d399">▭</i>landing pad (front right) = finished today</span>
    </template>
  </div>
</template>

<style scoped>
.m3-lk {
  position: absolute;
  left: 12px;
  top: 32px;
  display: grid;
  gap: 1px;
  pointer-events: none;
  background: rgb(2 12 16 / 68%);
  border: 1px solid rgb(90 220 255 / 24%);
  border-radius: 6px;
  padding: 6px 9px;
  color: #a9eefc;
  font-family: 'JetBrains Mono Variable', 'SF Mono', Menlo, monospace;
  font-size: 10.5px;
  letter-spacing: 0.03em;
  text-shadow: 0 0 4px rgb(0 0 0 / 80%);
}
.m3-lk.kiosk {
  font-size: max(10.5px, 1.15cqh);
}
.hd {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  margin-top: 3px;
  color: #49b3cf;
  letter-spacing: 0.14em;
  font-size: 0.92em;
}
.hd:first-child {
  margin-top: 0;
}
i {
  font-style: normal;
  display: inline-block;
  width: 15px;
  text-align: center;
  margin-right: 4px;
}
b {
  font-weight: 600;
}
button {
  pointer-events: auto;
  background: rgb(2 12 16 / 75%);
  color: #6d8c96;
  border: 1px solid rgb(90 220 255 / 25%);
  border-radius: 999px;
  padding: 0 8px;
  font: inherit;
  letter-spacing: 0.06em;
  cursor: pointer;
}
button.on {
  color: #fff;
  background: rgb(60 200 255 / 18%);
  border-color: rgb(90 220 255 / 55%);
}
</style>
