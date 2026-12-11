// Synthetic worst-case data for the phone layout check (tests/e2e/mobile-layout.mjs): the normal
// fixture plus very long session names, paths, hashes, prompts, reports and log lines. Every name and
// value here is made up; nothing comes from the real Mac mini.
import { readFileSync } from 'node:fs'

const base = JSON.parse(readFileSync(new URL('./sessions-state.json', import.meta.url), 'utf8'))

export const LONG_NAME = 'demo-session-with-a-really-long-name-for-the-phone-layout-check'
const LONG_DIR = '/Users/demo/repos/demo-repository-with-an-unusually-long-folder-name/packages/sub-package'
const HASH = '0123456789abcdef0123456789abcdef01234567'
const BLOB = 'QUJDREVGR0hJSktMTU5PUFFSU1RVVldYWVo'.repeat(8)
const URL_LONG = `https://example.com/a/very/long/path/that/never/breaks/${'segment-'.repeat(12)}end?query=${HASH}`
const FILE_LONG = `/Users/demo/repos/demo-app/src/components/deeply/nested/folder/structure/${'SomeVeryLongComponentName'.repeat(3)}.vue`

const at = (min) => new Date(Date.parse('2026-12-11T12:00:00Z') - min * 60_000).toISOString()

export function stressState() {
  const s = structuredClone(base)
  const now = new Date().toISOString()
  s.at = now
  const rows = s.cache.bus_sessions.result.session_bus
  rows.unshift(
    { name: LONG_NAME, state: 'working', workdir: LONG_DIR, at: new Date(Date.now() - 4 * 60_000).toISOString(), model: 'claude-opus-with-a-long-model-id', permission_mode: 'dontAsk', parent: 'claude.ai-thread-with-a-long-parent-name-that-goes-on', task_id: HASH },
    { name: 'demo-waiting-on-someone-with-a-long-name-too', state: 'blocked', workdir: LONG_DIR, at: at(30), model: 'sonnet', permission_mode: 'dontAsk', parent: 'claude.ai' },
  )
  s.cache.bus_sessions.at = now
  s.cache.bus_health.at = now
  s.cache.bus_health.result = {
    gateway: { pid: 1234, uptime_s: 3600, python: '3.9.6', started_at: at(60) },
    switches: { remote_off: false, imessage_send_off: false },
    policy: { allowed_root: LONG_DIR, deny_repos: ['demo-gateway-repo-with-a-long-name', 'another-denied-repository-name', HASH], permission_modes: ['dontAsk', 'acceptEdits'], max_active: 100 },
    claude_health: {
      last_run: {
        at: at(5),
        results: [
          { name: 'claude-cli-version-check-with-a-long-name', ok: true, detail: `claude ${HASH} at ${LONG_DIR}` },
          { name: 'tmux', ok: false, warn_only: true, detail: BLOB },
        ],
      },
    },
    audit: {
      by_tool: { bus_health: { ok: 40, failed: 0, deadline: 0 }, bus_spawn_with_a_long_tool_name: { ok: 3, failed: 1, deadline: 2 } },
      tail: [
        { at: at(1), tool: 'bus_spawn_with_a_long_tool_name', target: LONG_DIR, caller: 'demo-caller@example.com', ok: false, error: `refused: ${BLOB}` },
        { at: at(2), tool: 'bus_health', name: LONG_NAME, caller: 'status-page', ok: true },
      ],
    },
  }
  s.cache.bus_doctor = { at: now, ok: true, ms: 300, result: { claude: { path: LONG_DIR + '/bin/claude', version: HASH }, settings: { allow: [BLOB, URL_LONG] }, ok: true } }
  s.calls = [
    { at: at(0), tool: 'bus_health', source: 'status page', ok: true, ms: 90, error: null },
    { at: at(1), tool: 'bus_spawn_with_a_long_tool_name', source: 'claude.ai-thread-with-a-long-name', ok: false, ms: 12345, error: `gateway said: ${BLOB}` },
  ]
  // Twelve check runs so the history grid is wider than a phone.
  const results = (ok) => [
    { id: 'lan-https', what: 'Home network: HTTPS to the server', allowed: true, exit: 0, result: '200', ok: true },
    { id: 'pnpm-with-a-long-check-id-that-does-not-break', what: 'pnpm, with a long description of what this check shows on the page', allowed: ok, exit: ok ? 0 : 127, result: ok ? 'pnpm 10.0.0' : `refused: ${BLOB}`, ok },
  ]
  s.canary.checks = [
    { id: 'lan-https', what: 'Home network: HTTPS to the server', how: `curl -fsS ${URL_LONG}` },
    { id: 'pnpm-with-a-long-check-id-that-does-not-break', what: 'pnpm, with a long description of what this check shows on the page', how: `pnpm --version && ${BLOB}` },
  ]
  s.canary.runs = Array.from({ length: 12 }, (_, i) => ({
    id: 100 - i,
    name: i === 0 ? `perm-check-${HASH.slice(0, 20)}-long` : `perm-check-2026121${i % 10}-0${i % 10}0000`,
    trigger: i % 3 ? 'schedule' : 'manual',
    started_at: at(60 * 6 * i + 30),
    finished_at: at(60 * 6 * i + 26),
    state: 'done',
    summary: i % 2 ? 'All checks passed.' : `Failed: pnpm-with-a-long-check-id-that-does-not-break ${HASH}`,
    results: results(i % 2 === 1),
  }))
  return s
}

export function stressDetail(name) {
  const events = [
    { at: at(4), kind: 'said', text: `Starting on ${URL_LONG}. ${BLOB}` },
    { at: at(3.9), kind: 'tool', tool: 'Bash', input: `git -C ${LONG_DIR} log --oneline ${HASH}..HEAD -- ${FILE_LONG}`, outcome: 'ok' },
    { at: at(3.8), kind: 'tool', tool: 'Bash', input: `curl ${URL_LONG}`, outcome: 'denied', note: `Not on the allow list: ${BLOB}` },
    { at: at(3.7), kind: 'tool', tool: 'Read', input: FILE_LONG, outcome: 'error', note: `ENOENT ${FILE_LONG}` },
    { at: at(3.6), kind: 'tool', tool: 'Edit', input: FILE_LONG, outcome: 'pending' },
  ]
  return {
    status: { state: 'working', report: { text: `Report: ${URL_LONG}\n${BLOB}` } },
    detail: {
      brief: { text: `# Task\n\nDo the thing in ${LONG_DIR}.\nSee ${URL_LONG}\n${BLOB}\n\n    indented code line ${BLOB}` },
      result: { text: `STATUS: done — ${HASH}\nChanged ${FILE_LONG}\n${BLOB}` },
      transcript: {
        first_at: at(4),
        last_at: at(3.6),
        model: 'claude-model-with-a-long-identifier-0123456789',
        tokens: { input: 123456789, output: 98765432 },
        tool_counts: { Bash: 2, Read: 1, Edit: 1, VeryLongToolNameForTheCountsLine: 7 },
        denied: 1,
        errors: 1,
        events,
        events_total: events.length,
        files: [
          { path: FILE_LONG, actions: ['read', 'edit', 'write'], count: 3, last_at: at(3.6), denied: true },
          { path: `${LONG_DIR}/${BLOB}.json`, actions: ['read'], count: 1, last_at: at(3.7) },
        ],
      },
      git: [
        {
          folder: LONG_DIR,
          branch: `session-bus/${name}-with-an-extra-long-branch-suffix`,
          changes: [{ path: FILE_LONG, state: 'M' }, { path: `${BLOB}.txt`, state: '??' }],
          unpushed: [{ sha: HASH.slice(0, 7), subject: `A commit subject that is long and has a path in it ${FILE_LONG}`, at: at(3) }],
        },
      ],
    },
    logs: {
      source: `${LONG_DIR}/session.log`,
      lines: [
        { kind: 'user', text: `Do the thing: ${URL_LONG}` },
        { kind: 'assistant', text: BLOB },
        { kind: 'tool', text: `Bash(${FILE_LONG})` },
        { kind: 'text', text: `${HASH}${HASH}${HASH}` },
      ],
    },
  }
}
