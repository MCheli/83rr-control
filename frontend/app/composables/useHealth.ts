// One verdict for the whole server, used by the top-bar pill and the Overview hero.

export interface Issue {
  key: string
  tone: 'bad' | 'warn'
  text: string
  to?: string | null
  detail?: string | null
  since?: string | null
}

export interface IssuesAnswer {
  level: 'ok' | 'warn' | 'bad'
  headline: string
  issues: Issue[]
}

// The issues, their order, the level and the headline are the server's (GET /api/issues,
// backend/app/issues.py): the same code answers the MCP connector's control_issues, so what Claude
// reads is what this pill shows.
export function useHealth() {
  const summary = useApi<any>('/api/summary', { interval: 15_000 })
  const answer = useApi<IssuesAnswer>('/api/issues', { interval: 15_000 })

  const issues = computed<Issue[]>(() => answer.data.value?.issues ?? [])
  const level = computed<'ok' | 'warn' | 'bad' | 'muted'>(() => {
    if (!answer.data.value) return answer.status.value === 'error' ? 'bad' : 'muted'
    return answer.data.value.level
  })
  const headline = computed(() => {
    if (!answer.data.value) return answer.status.value === 'error' ? 'Control API unreachable' : 'Checking…'
    return answer.data.value.headline
  })
  return { summary, issues, level, headline }
}

const nowRef = ref(Date.now())
let nowTimer: ReturnType<typeof setInterval> | undefined
/** A clock that ticks every 5 s, for "x ago" labels. */
export function useNow() {
  if (!nowTimer && import.meta.client) nowTimer = setInterval(() => (nowRef.value = Date.now()), 5_000)
  return nowRef
}
