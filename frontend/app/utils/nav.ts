import {
  Activity,
  BellRing,
  Boxes,
  DatabaseBackup,
  Hexagon,
  History,
  LayoutDashboard,
  Rocket,
  ScrollText,
  Server,
  ShieldCheck,
  SquareTerminal,
} from '@lucide/vue'
import type { Component } from 'vue'

export interface NavItem {
  to: string
  label: string
  icon: Component
  desc: string
  group: 'Monitor' | 'Operate' | 'Platform'
}

export const NAV: NavItem[] = [
  { to: '/', label: 'Map', icon: Hexagon, desc: 'Live cluster map of every pod', group: 'Monitor' },
  { to: '/overview', label: 'Overview', icon: LayoutDashboard, desc: 'Health, KPIs, live charts', group: 'Monitor' },
  { to: '/apps', label: 'Apps', icon: Boxes, desc: 'Every Argo CD application', group: 'Monitor' },
  { to: '/deploys', label: 'Deploys', icon: Rocket, desc: 'Deploy timeline across apps', group: 'Monitor' },
  { to: '/alerts', label: 'Alerts', icon: BellRing, desc: 'Current and past alerts', group: 'Monitor' },
  { to: '/infrastructure', label: 'Infrastructure', icon: Server, desc: 'Host, hardware, pods, events', group: 'Platform' },
  { to: '/uptime', label: 'Uptime', icon: Activity, desc: 'Uptime Kuma monitors', group: 'Platform' },
  { to: '/security', label: 'Security', icon: ShieldCheck, desc: 'Certificates, bans, CVEs', group: 'Platform' },
  { to: '/backups', label: 'Backups', icon: DatabaseBackup, desc: 'Backup jobs and restore tests', group: 'Platform' },
  { to: '/logs', label: 'Logs & metrics', icon: ScrollText, desc: 'Error counts and deep links', group: 'Operate' },
  { to: '/activity', label: 'Activity', icon: History, desc: 'Actions and audit log', group: 'Operate' },
  { to: '/sessions', label: 'Sessions', icon: SquareTerminal, desc: 'Claude Code sessions on the Mac mini (sign-in)', group: 'Operate' },
]

export const NAV_GROUPS: NavItem['group'][] = ['Monitor', 'Platform', 'Operate']
