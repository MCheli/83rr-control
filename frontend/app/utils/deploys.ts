// Deploys from Argo CD (last 10 per app, /api/deploys) and the stored 90-day history
// (/api/history/deploys) as one newest-first list without duplicates.

export interface Deploy {
  app: string
  revision?: string | null
  deployed_at: string
  result?: string | null
  phase?: string | null
  status?: string | null
  [key: string]: any
}

export function mergeDeploys(live: Deploy[], stored: Deploy[], days: number, nowMs = Date.now()): Deploy[] {
  const seen = new Set<string>()
  const out: Deploy[] = []
  for (const d of [...live, ...stored]) {
    const k = `${d.app}-${d.revision}-${d.deployed_at}`
    if (seen.has(k)) continue
    seen.add(k)
    out.push(d)
  }
  const cutoff = nowMs - days * 86400_000
  return out.filter((d) => Date.parse(d.deployed_at) >= cutoff).sort((a, b) => Date.parse(b.deployed_at) - Date.parse(a.deployed_at))
}

export function deployResultLabel(d: Deploy): string {
  return d.result ?? d.phase ?? d.status ?? 'Succeeded'
}

/** ok / warn (still running) / bad (failed). */
export function deployTone(d: Deploy): 'ok' | 'warn' | 'bad' {
  const r = deployResultLabel(d).toString()
  return /fail|error/i.test(r) ? 'bad' : /run|progress|pending/i.test(r) ? 'warn' : 'ok'
}
