<script setup lang="ts">
// The 3D map's info panel at the tour's host stop (ClusterMap3D): the R630 itself, from /api/host3d and
// /api/net3d. Sized like the rest of the panel (container units), so it reads from across the room.
import { bytes, rate } from '~/utils/format'
import { diskTone, hostLines } from '~/utils/map3dHost'
import { busiestRoutes } from '~/utils/map3dNetwork'

const props = defineProps<{ host: any; net: any }>()
const lines = computed(() => hostLines(props.host).filter((l) => l.k !== 'CPU' && l.k !== 'LAN port'))
const routes = computed(() => busiestRoutes(props.net))
const storage = computed(() => (props.host?.disks ?? []).find((d: any) => d.mount === '/storage') ?? null)
const fmt = (rpm: number) => (rpm >= 10 ? Math.round(rpm) : rpm.toFixed(1))
const links = computed(() => props.net?.links?.length ?? 0)
const fromSnapshot = computed(() => props.net?.sources?.policies?.from === 'snapshot')
</script>

<template>
  <div class="hp">
    <div class="cap">THE SERVER ITSELF · AUTO TOUR</div>
    <div class="title">The R630</div>
    <div class="ns">Dell PowerEdge · {{ host?.cpu?.count ?? '—' }} cores · {{ bytes(host?.memory?.total_bytes) }}</div>
    <p class="desc">
      The slab under the apps is the server. At its front, the two CPU chips light a tile per core by how busy it
      is and, to their right, the four memory sticks fill with what the apps and the cache use. The drums are the
      disks and the cloud is its network port.
    </p>
    <dl class="grid">
      <div>
        <dt>CPU</dt>
        <dd>{{ host?.cpu?.busy != null ? `${Math.round(host.cpu.busy * 100)} %` : '—' }}</dd>
        <small>{{ host?.cpu?.temp_c != null ? `${Math.round(host.cpu.temp_c)} °C package` : 'of all cores' }}</small>
      </div>
      <div>
        <dt>Memory</dt>
        <dd>{{ bytes(host?.memory?.apps_bytes) }}</dd>
        <small>apps, + {{ bytes(host?.memory?.cache_bytes) }} cache</small>
      </div>
      <div>
        <dt>/storage</dt>
        <dd :class="diskTone(storage?.used_percent)">{{ storage?.used_percent != null ? `${Math.round(storage.used_percent)} %` : '—' }}</dd>
        <small>RAID md0, used</small>
      </div>
      <div>
        <dt>LAN port</dt>
        <dd>↓ {{ rate(host?.nic?.rx_bytes_per_s) }}</dd>
        <small>↑ {{ rate(host?.nic?.tx_bytes_per_s) }} out</small>
      </div>
    </dl>
    <div class="rows">
      <div v-for="l in lines" :key="l.k" class="row">
        <span class="kk">{{ l.k }}</span><span class="vv" :class="l.tone">{{ l.v }}</span>
      </div>
      <div v-if="routes.length" class="row">
        <span class="kk">Busiest</span>
        <span class="vv wrap">{{ routes.map((r) => `${r.host} ${fmt(r.rpm)}/min`).join(' · ') }}</span>
      </div>
      <div v-if="links" class="row">
        <span class="kk">Routes</span>
        <span class="vv wrap">{{ links }} allowed by NetworkPolicies{{ fromSnapshot ? ` (snapshot ${net.sources.policies.snapshot_date})` : '' }}; no pod-to-pod traffic data</span>
      </div>
    </div>
  </div>
</template>

<style scoped>
/* The same sizes as ClusterMap3D's .m3-info panel (its scoped styles don't reach into this component). */
.cap {
  font-family: 'JetBrains Mono Variable', 'SF Mono', Menlo, monospace;
  font-size: max(10px, 1.35cqh);
  letter-spacing: 0.16em;
  color: #49b3cf;
}
.title {
  margin-top: 0.3em;
  font-size: max(19px, 3.9cqh);
  font-weight: 750;
  line-height: 1.1;
  color: #fff;
}
.ns {
  font-family: 'JetBrains Mono Variable', 'SF Mono', Menlo, monospace;
  font-size: max(11px, 1.6cqh);
  color: #8ff0ff;
  margin-top: 0.2em;
}
.desc {
  margin: 0.7em 0 0;
  font-size: max(13px, 2.15cqh);
  color: #dff7ff;
}
.grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 0.75em 1em;
  margin: 0.9em 0 0;
  padding-top: 0.8em;
  border-top: 1px solid rgb(90 220 255 / 18%);
}
.grid > div {
  min-width: 0;
}
dt {
  font-family: 'JetBrains Mono Variable', 'SF Mono', Menlo, monospace;
  font-size: max(10px, 1.3cqh);
  letter-spacing: 0.12em;
  text-transform: uppercase;
  color: #49b3cf;
}
dd {
  margin: 0.1em 0 0;
  font-size: max(15px, 2.6cqh);
  font-weight: 700;
  color: #fff;
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
small {
  display: block;
  font-size: max(11px, 1.55cqh);
  color: #8fd8ff;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.rows {
  margin-top: 0.9em;
  padding-top: 0.7em;
  border-top: 1px solid rgb(90 220 255 / 18%);
}
.row {
  display: grid;
  grid-template-columns: 5.4em 1fr;
  gap: 0.6em;
  font-size: max(11px, 1.65cqh);
  line-height: 1.4;
  padding: 0.1em 0;
}
.kk {
  color: #8fd8ff;
}
.vv {
  color: #fff;
  font-variant-numeric: tabular-nums;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.vv.wrap {
  white-space: normal;
}
.warn {
  color: #ffc24a;
}
.bad {
  color: #ff6b5a;
}
</style>
