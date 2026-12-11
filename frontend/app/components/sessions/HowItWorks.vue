<script setup lang="ts">
import { Workflow } from '@lucide/vue'

const { state, status, error } = useSessions()
const checks = computed(() => state.value?.canary?.checks ?? [])
</script>

<template>
  <div class="flex flex-col gap-4">
    <Panel title="The path a request takes" :icon="Workflow" :status="state ? 'ok' : status" :error="error" pad>
      <SessionsDiagram :state="state" explain />
    </Panel>
    <section class="card prose-sessions max-w-4xl p-5 text-[13.5px] leading-relaxed text-fg-2">
      <h2>What this is</h2>
      <p>
        When Claude (in a chat, Duet or a Claude Code session) needs to do work on the Mac mini, it doesn't log in there. It asks the <b>dispatcher</b>, a small server on the R630, to start a
        Claude Code session on the Mac mini for it. The dispatcher watches every request as it passes through, and this section shows what it sees.
      </p>
      <h2>The five parts</h2>
      <ol>
        <li><b>Claude</b> calls the Session dispatch connector (<code>bus_spawn</code>, <code>bus_status</code>, <code>bus_wait</code>…) over MCP, signed in with OAuth.</li>
        <li><b>The dispatcher</b> (session-dispatch, a pod on the R630's k3s) checks the sign-in and passes each call on. It holds no power of its own on the Mac mini.</li>
        <li>It reaches the Mac mini over <b>ssh with a key that can run one fixed command</b> (relay.py). That key can't open a shell.</li>
        <li>
          <b>The gateway</b> (bus-gateway) is the Mac mini's gatekeeper. Every call is checked here: only known tools, only folders inside <code>~/repos</code>, never the repo that holds the gateway,
          only permission modes that keep checks on, a cap on running sessions, and a kill switch (<code>~/.session-bus/remote-off</code>). Every call is written to an audit log.
        </li>
        <li><b>session-bus</b> starts the Claude Code session in the background (<code>claude --bg</code>), saves its task text, and collects its report when it finishes.</li>
      </ol>
      <h2>What a session is allowed to do</h2>
      <p>
        Sessions started this way run in <b>dontAsk</b> mode: anything the Mac mini's allow list in <code>~/.claude/settings.json</code> permits runs straight away, and everything else is refused
        rather than asking anyone. A refused step shows in red on the session's Activity tab. That is why a permission check exists.
      </p>
      <h2>The permission check</h2>
      <p>
        Every few hours the dispatcher starts a session that tries each thing real work needs, once. If a later change to the allow list, a macOS permission, an expired login or a missing tool
        breaks one of them, it shows up on the <NuxtLink to="/sessions/checks">Permission checks</NuxtLink> page before a real task trips on it.
      </p>
      <ul v-if="checks.length">
        <li v-for="c in checks" :key="c.id"><b>{{ c.what }}</b> <span class="text-muted">({{ c.id }})</span></li>
      </ul>
      <h2>What the colours mean</h2>
      <ul>
        <li><b>Server reaches the Mac mini</b>: the last answer over ssh came in the last 5 minutes.</li>
        <li><b>Mac mini gateway</b>: the gateway answered its health call, isn't stuck on one call and isn't switched off.</li>
        <li><b>Claude Code</b>: its health call passed and it hasn't timed out in the last hour.</li>
        <li><b>Mac mini self-check</b>: claude-health, a 15-minute job on the Mac mini itself, passed.</li>
        <li><b>Permission check</b>: every step passed on the last run, and the run isn't older than twice its schedule.</li>
      </ul>
      <h2>What this section can see, and what it can't</h2>
      <p>
        It's shown only to the signed-in owner of 83rr control (Google sign-in), on the home network. 83rr control's server reads the dispatcher's status API inside the cluster, where only its pods
        may reach it. It can read session task text, reports, a summary of each session's steps and the git state of its folder. Tool output never leaves the Mac mini (only the first line of an
        error), and anything that looks like a token, key or password is masked on the Mac mini, again by the dispatcher and once more by 83rr control. The only things you can do from here are
        refresh and start a permission check.
      </p>
    </section>
  </div>
</template>

<style scoped>
.prose-sessions :deep(h2) {
  margin: 1.1rem 0 0.4rem;
  font-size: 15px;
  font-weight: 600;
  color: var(--fg);
}
.prose-sessions :deep(h2:first-child) {
  margin-top: 0;
}
.prose-sessions :deep(p) {
  margin: 0.4rem 0;
}
.prose-sessions :deep(ol),
.prose-sessions :deep(ul) {
  margin: 0.4rem 0;
  padding-left: 1.25rem;
  display: flex;
  flex-direction: column;
  gap: 0.3rem;
}
.prose-sessions :deep(ol) {
  list-style: decimal;
}
.prose-sessions :deep(ul) {
  list-style: disc;
}
.prose-sessions :deep(b) {
  color: var(--fg);
  font-weight: 600;
}
.prose-sessions :deep(code) {
  font-family: var(--font-mono);
  font-size: 12px;
  background: var(--surface-3);
  border-radius: 4px;
  padding: 0 4px;
}
.prose-sessions :deep(a) {
  color: var(--accent);
}
</style>
