// Unit tests for the auto tour's info panel (utils/nsInfo.ts) and the namespace descriptions (node --test).
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { argoState, clusterInfo, healthLine, lastDeploy, namespaceInfo } from '../app/utils/nsInfo.ts'
import { NAMESPACE_DESCRIPTIONS, describeNamespace } from '../app/utils/namespaceDescriptions.ts'

const NOW = Date.parse('2026-12-09T16:00:00Z')
const argo = { sync: 'Synced', health: 'Healthy', last_deployed: '2026-12-08T14:31:42Z' }
const pod = (over: any = {}) => ({
  app: 'cookbook',
  argocd: argo,
  health: 'ok',
  restarts: 0,
  restarting: false,
  boot_restart: false,
  memory_bytes: 100,
  memory_limit_bytes: 500,
  cpu_cores: 0.01,
  created: '2026-12-09T12:00:00Z',
  deployed_at: '2026-12-08T14:31:42Z',
  ...over,
})

const deploys = [
  { app: 'cookbook', revision: 'b90bfe4aaa', revision_short: 'b90bfe4', deployed_at: '2026-12-08T14:31:42Z',
    images: ['ghcr.io/mcheli/cookbook=ghcr.io/mcheli/cookbook:latest@sha256:6536bcc453b2'] },
  { app: 'grafana', revision: '414d549bbb', revision_short: '414d549', deployed_at: '2026-12-09T11:48:48Z', images: [] },
  { app: 'root', revision: '414d549bbb', revision_short: '414d549', deployed_at: '2026-12-09T11:48:49Z', images: [] },
  { app: 'cookbook', revision: 'b90bfe4aaa', revision_short: 'b90bfe4', deployed_at: '2026-12-08T14:25:40Z',
    images: ['ghcr.io/mcheli/cookbook=ghcr.io/mcheli/cookbook:latest@sha256:b75a8d4e9f6f'] },
  { app: 'grafana', revision: '1111111ccc', revision_short: '1111111', deployed_at: '2026-12-07T10:00:00Z', images: [] },
  { app: 'edge', revision: 'aaa', revision_short: 'aaa', deployed_at: '2026-12-07T09:00:00Z', images: [] },
  { app: 'edge', revision: 'aaa', revision_short: 'aaa', deployed_at: '2026-12-06T09:00:00Z', images: [] },
]

test('a namespace stop: description, pods and health, usage, restarts, last deploy with what changed, Argo CD, age', () => {
  const ns = {
    name: 'cookbook',
    apps: ['cookbook'],
    pods: [
      pod({ memory_bytes: 300, cpu_cores: 0.02, created: '2026-12-07T16:00:00Z' }),
      pod({ health: 'warn', restarts: 2, restarting: true, created: '2026-12-09T15:00:00Z' }),
      pod({ health: 'done', memory_bytes: null, cpu_cores: null, memory_limit_bytes: null }),
    ],
  }
  const alerts = [{ title: 'Cookbook is down', state: 'firing', first: 1, last: 2, back: null, count: 1, review: 'investigating', note: 'looking' }] as any
  const i = namespaceInfo(ns, { deploys, alerts, alertCount: 1, nowMs: NOW })
  assert.equal(i.kind, 'ns')
  assert.equal(i.title, 'Cookbook')
  assert.match(i.description, /recipe/)
  assert.equal(i.pods, 3)
  assert.deepEqual(i.health, { ok: 1, warn: 1, bad: 0, done: 1 })
  assert.equal(i.healthLine, '1 not ready · 1 healthy · 1 completed job')
  assert.equal(i.tone, 'warn')
  assert.equal(i.memoryBytes, 400)
  assert.equal(i.memoryLimitBytes, 1000) // the completed job's missing limit doesn't count
  assert.equal(i.cpuCores, 0.03)
  assert.equal(i.restarts, 2)
  assert.equal(i.restartingNow, 1)
  assert.equal(i.bootOnly, false)
  assert.equal(i.deploy?.at, '2026-12-08T14:31:42Z')
  assert.equal(i.deploy?.what, 'new image cookbook:latest@6536bcc')
  assert.deepEqual(i.argo, { sync: 'Synced', health: 'Healthy', tone: 'ok', apps: 1 })
  assert.equal(i.newestAgeS, 3600)
  assert.equal(i.oldestAgeS, 2 * 86400)
  assert.equal(i.alerts.length, 1)
  assert.equal(i.moreAlerts, 0)
})

test('what changed: a new Git revision without an image is a config change; the same again is a re-sync', () => {
  assert.equal(lastDeploy(['grafana'], deploys)?.what, 'config change 414d549')
  assert.equal(lastDeploy(['edge'], deploys)?.what, 're-sync, nothing changed')
  // A single entry: the image it deployed, or just its revision.
  assert.equal(lastDeploy(['x'], [{ app: 'x', revision: 'r', revision_short: 'abc1234', deployed_at: '2026-12-01T00:00:00Z', images: [] }])?.what, 'revision abc1234')
  // No deploy entry: the newest Argo CD sync or pod rollout from the map, nothing said about what changed.
  const d = lastDeploy(['argocd'], deploys, [{ health: 'ok', deployed_at: '2026-12-07T12:45:54Z' }, { health: 'done', deployed_at: '2026-12-09T00:00:00Z' }])
  assert.deepEqual(d, { at: '2026-12-07T12:45:54Z', app: null, what: null })
  assert.equal(lastDeploy(['nothing'], []), null)
})

test('restarts all from the node boot are said so; health lines read naturally', () => {
  const i = namespaceInfo({ name: 'seafile', apps: ['seafile'], pods: [pod({ restarts: 1, boot_restart: true }), pod()] }, { nowMs: NOW })
  assert.equal(i.bootOnly, true)
  assert.equal(i.healthLine, 'All 2 pods healthy')
  assert.equal(healthLine({ ok: 1, warn: 0, bad: 0, done: 0 }), 'Healthy, 1 pod')
  assert.equal(healthLine({ ok: 2, warn: 0, bad: 1, done: 0 }), '1 failing · 2 healthy')
  assert.equal(healthLine({ ok: 0, warn: 0, bad: 0, done: 0 }), 'No pods')
  // No metrics: no numbers rather than zeros.
  const n = namespaceInfo({ name: 'x', apps: [], pods: [pod({ memory_bytes: null, cpu_cores: null })] }, { nowMs: NOW })
  assert.equal(n.memoryBytes, null)
  assert.equal(n.cpuCores, null)
})

test('Argo CD state is the worst of the namespace apps; none for namespaces Argo CD does not manage', () => {
  const pods = [pod({ app: 'a' }), pod({ app: 'b', argocd: { sync: 'OutOfSync', health: 'Progressing' } })]
  assert.deepEqual(argoState(pods), { sync: 'OutOfSync', health: 'Progressing', tone: 'warn', apps: 2 })
  assert.equal(argoState([pod({ app: 'c', argocd: { sync: 'Synced', health: 'Degraded' } })])?.tone, 'bad')
  assert.equal(argoState([{ app: 'kube-system', argocd: null }]), null)
})

test('alerts past the first three are counted as more', () => {
  const a = (t: string) => ({ title: t, state: 'firing', first: 1, last: 1, back: null, count: 1, review: null, note: null }) as any
  const i = namespaceInfo({ name: 'tallied', apps: ['tallied'], pods: [pod({ app: 'tallied' })] }, { alerts: ['1', '2', '3', '4', '5'].map(a), alertCount: 5, nowMs: NOW })
  assert.equal(i.alerts.length, 3)
  assert.equal(i.moreAlerts, 2)
  // Raw mention counts (no incidents): the count without a list.
  const j = namespaceInfo({ name: 'tallied', apps: [], pods: [] }, { alertCount: 2 })
  assert.equal(j.alertCount, 2)
  assert.equal(j.moreAlerts, 2)
})

test('an overview stop sums up the whole server', () => {
  const map = {
    node_boot_at: '2026-12-09T12:41:51Z',
    metrics_available: true,
    totals: { pods: 4, memory_bytes: 5000, cpu_cores: 1.5 },
    namespaces: [
      { name: 'cookbook', apps: ['cookbook'], pods: [pod(), pod({ health: 'bad', restarting: true, restarts: 3 })] },
      { name: 'grafana', apps: ['grafana'], pods: [pod({ app: 'grafana', argocd: { sync: 'OutOfSync', health: 'Healthy' } })] },
      { name: 'kube-system', apps: ['kube-system'], pods: [pod({ app: 'kube-system', argocd: null })] },
      { name: 'empty', apps: [], pods: [] },
    ],
  }
  const c = clusterInfo(map, { deploys, alertsByNs: { cookbook: 1, tallied: 3, grafana: 0 } })
  assert.equal(c.kind, 'cluster')
  assert.equal(c.namespaces, 3)
  assert.equal(c.pods, 4)
  assert.equal(c.healthLine, '1 failing · 3 healthy')
  assert.equal(c.tone, 'bad')
  assert.equal(c.memoryBytes, 5000)
  assert.equal(c.cpuCores, 1.5)
  assert.equal(c.restarts, 3)
  assert.equal(c.restartingNow, 1)
  assert.equal(c.bootOnly, false)
  assert.equal(c.moreAlertNamespaces, 0)
  assert.equal(clusterInfo(map, { alertsByNs: { a: 1, b: 1, c: 1, d: 1, e: 1, f: 1 } }).moreAlertNamespaces, 2)
  assert.deepEqual(c.argo, { apps: 2, synced: 1, healthy: 2, tone: 'warn' })
  // The app-of-apps "root" is left out: the app that changed is the news.
  assert.equal(c.deploy?.app, 'grafana')
  assert.equal(c.deploy?.what, 'config change 414d549')
  assert.equal(c.bootAt, '2026-12-09T12:41:51Z')
  assert.equal(c.alertCount, 4)
  assert.deepEqual(c.alertNamespaces, [{ name: 'tallied', count: 3 }, { name: 'cookbook', count: 1 }])
  assert.equal(clusterInfo({ ...map, metrics_available: false }).memoryBytes, null)
})

test('every namespace on the server has a description; unknown ones get a generic line', () => {
  const live = [
    'argocd', 'asa', 'basic-memory', 'cnpg-system', 'control-page', 'cookbook', 'cookbook-demo', 'daily-report', 'deptrack', 'edge',
    'energy-monitor', 'flask-api', 'fluent-bit', 'grafana', 'house-transcriber', 'imessage-mcp', 'knowledge', 'knowledge-demo',
    'kube-state-metrics', 'kube-system', 'mcp-directory', 'minecraft', 'node-exporter', 'ntfy', 'obsidian-sync-notes',
    'obsidian-sync-raw', 'openclaw', 'opensearch', 'opensearch-dashboards', 'personal-website', 'plex', 'prometheus', 'registry',
    'seafile', 'server-site', 'session-dispatch', 'tallied', 'tallied-demo', 'tasks', 'tasks-demo', 'uptime-kuma',
  ]
  for (const ns of live) {
    const d = describeNamespace(ns)
    assert.equal(d.known, true, ns)
    assert.ok(d.title && d.text.length > 20 && d.text.length <= 220, ns)
  }
  for (const d of Object.values(NAMESPACE_DESCRIPTIONS)) assert.doesNotMatch(d.text, /\.ops\b|192\.168|password|token/i)
  const g = describeNamespace('brand-new', ['brand-new', 'brand-new-worker'])
  assert.equal(g.known, false)
  assert.equal(g.title, 'brand-new')
  assert.equal(g.text, 'One of the apps on this server. It runs brand-new-worker.')
})
