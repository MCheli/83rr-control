// What each namespace on the server is, in plain words for someone glancing at the kiosk: a friendly name and one
// or two sentences. Nothing else in the cluster carries this (Argo CD only describes its two projects), so it lives
// here. Wording from homelab-k8s's manifests, the app READMEs and Mark's homelab notes. A namespace that isn't
// listed gets a generic line (describeNamespace), so a new app never shows a blank.

export interface NamespaceDescription {
  /** What to call it on screen (the namespace name is shown beside it). */
  title: string
  text: string
}

export const NAMESPACE_DESCRIPTIONS: Record<string, NamespaceDescription> = {
  argocd: {
    title: 'Argo CD',
    text: 'Deploys everything else. It watches the homelab-k8s Git repo and makes the cluster match it; its Image Updater rolls out new app versions minutes after they are built.',
  },
  asa: {
    title: 'ARK server',
    text: 'A self-hosted ARK: Survival Ascended game server for friends and family. Its world is saved before any planned stop.',
  },
  'basic-memory': {
    title: 'Notes memory',
    text: 'Serves Mark’s AI Context notes to Claude over MCP. Every note an AI assistant writes goes through it.',
  },
  'cnpg-system': {
    title: 'Postgres operator',
    text: 'CloudNativePG: runs one Postgres database per app and takes their nightly backups.',
  },
  cookbook: {
    title: 'Cookbook',
    text: 'Mark’s recipe site and weekly meal planner, with a grocery list. Public at cookbook.markcheli.com.',
  },
  'cookbook-demo': {
    title: 'Cookbook demo',
    text: 'A public demo of the Cookbook with made-up data, reset every night.',
  },
  'control-page': {
    title: '83rr control',
    text: 'This page: live status of the server and its apps, plus sign-in actions to sync, restart or roll back an app.',
  },
  'daily-report': {
    title: 'Daily report',
    text: 'Builds a morning brief (tasks, weather, calendar, server health) for the thermal printer.',
  },
  deptrack: {
    title: 'Dependency-Track',
    text: 'Checks every running image for known security holes each night and flags new serious ones.',
  },
  edge: {
    title: 'Edge (NGINX)',
    text: 'The front door: every website and app comes in through this web server, which sends each request to the right app.',
  },
  'energy-monitor': {
    title: 'Energy monitor',
    text: 'Maps the house’s circuit breakers to the energy meter’s sensors, so power use can be tracked per circuit.',
  },
  'flask-api': {
    title: 'Flask API',
    text: 'The small API behind Mark’s personal website (health, weather and profile data).',
  },
  'fluent-bit': {
    title: 'Log shipper',
    text: 'Fluent Bit: collects the logs of every app and sends them to OpenSearch for searching and alerts.',
  },
  grafana: {
    title: 'Grafana',
    text: 'Dashboards and alert rules for the server: it pages Mark’s phone when something is down, full or restarting.',
  },
  'homelab-mcp': {
    title: 'Homelab connector',
    text: 'Lets Claude on claude.ai read the server’s status and notes through a secure connector.',
  },
  'house-transcriber': {
    title: 'House transcriber',
    text: 'Turns speech heard by the indoor cameras into text for Mark’s private notes, only while it is switched on in Home Assistant.',
  },
  'imessage-mcp': {
    title: 'iMessage connector',
    text: 'Lets Claude read Mark’s messages, and send one when he asks, through the Mac mini.',
  },
  knowledge: {
    title: 'Knowledge',
    text: 'A reader and editor for Mark’s notes vault, on the web at knowledge.markcheli.com.',
  },
  'knowledge-demo': {
    title: 'Knowledge demo',
    text: 'A public demo of Knowledge with a made-up notes vault that visitors may edit, reset every night.',
  },
  'kube-state-metrics': {
    title: 'Cluster metrics',
    text: 'Reports the state of every pod and deployment to Prometheus, so alerts can tell when something is unhealthy.',
  },
  'kube-system': {
    title: 'Kubernetes system',
    text: 'The cluster’s own machinery: internal DNS, networking and the disk provisioner.',
  },
  'mcp-directory': {
    title: 'Connector directory',
    text: 'A simple page listing the server’s Claude connectors and how to add each one.',
  },
  minecraft: {
    title: 'Minecraft',
    text: 'A Paper Minecraft server for friends and family at minecraft.markcheli.com.',
  },
  'node-exporter': {
    title: 'Host metrics',
    text: 'Reports the server’s own CPU, memory, disk and temperature to Prometheus.',
  },
  ntfy: {
    title: 'ntfy',
    text: 'The alert channel: every warning from the server lands here and is pushed to Mark’s phone.',
  },
  'obsidian-sync-notes': {
    title: 'Notes sync',
    text: 'Keeps Mark’s notes vault in step with Obsidian on his phone and laptops.',
  },
  'obsidian-sync-raw': {
    title: 'Raw notes sync',
    text: 'Keeps the raw notes vault (nightly data dumps) in step with Obsidian on Mark’s devices.',
  },
  openclaw: {
    title: 'OpenClaw',
    text: 'Mark’s AI assistant “Jarvis”, which he talks to on Discord and through the voice satellites.',
  },
  opensearch: {
    title: 'OpenSearch',
    text: 'Stores 90 days of logs from every app and raises alerts on errors.',
  },
  'opensearch-dashboards': {
    title: 'Log search',
    text: 'The web interface for searching and charting the logs in OpenSearch.',
  },
  'personal-website': {
    title: 'Personal website',
    text: 'Mark’s personal site, www.markcheli.com.',
  },
  plex: {
    title: 'Plex',
    text: 'The media server: streams the family’s movies and shows.',
  },
  prometheus: {
    title: 'Prometheus',
    text: 'Collects the numbers on this screen (memory, CPU, network) every few seconds and keeps 30 days of them.',
  },
  registry: {
    title: 'Image registry',
    text: 'A private store for the app images built on this server.',
  },
  seafile: {
    title: 'Seafile',
    text: 'The family’s file storage and sync, like a private Dropbox, at files.markcheli.com.',
  },
  'server-site': {
    title: 'Server site',
    text: 'A page explaining how this server is built, being prepared for server.markcheli.com.',
  },
  'session-dispatch': {
    title: 'Session dispatch',
    text: 'Lets Claude on claude.ai start and manage Claude Code sessions on the Mac mini.',
  },
  tallied: {
    title: 'Tallied',
    text: 'Mark’s personal finance dashboard: net worth, income, spending and accounts, behind Google sign-in.',
  },
  'tallied-demo': {
    title: 'Tallied demo',
    text: 'A public demo of Tallied with a made-up household, reset every night.',
  },
  tasks: {
    title: 'Tasks',
    text: 'Mark’s task manager, organised in cycles that carry open items forward, behind Google sign-in.',
  },
  'tasks-demo': {
    title: 'Tasks demo',
    text: 'A public demo of Tasks with made-up data, reset every night.',
  },
  'uptime-kuma': {
    title: 'Uptime Kuma',
    text: 'Checks every site every minute and runs the public status page, status.markcheli.com.',
  },
}

/** Shown on the tour's overview stops. */
export const CLUSTER_DESCRIPTION =
  'One Dell PowerEdge server at home runs every app below in Kubernetes. Each column is a pod (a running copy of an app), its height the memory it uses; pods are grouped by namespace, one per app.'

/** The namespace's description, or a generic line built from its name and apps. */
export function describeNamespace(name: string, apps: string[] = []): NamespaceDescription & { known: boolean } {
  const d = NAMESPACE_DESCRIPTIONS[name]
  if (d) return { ...d, known: true }
  const others = apps.filter((a) => a && a !== name)
  const what = others.length ? ` It runs ${others.join(', ')}.` : ''
  return { title: name, text: `One of the apps on this server.${what}`, known: false }
}
