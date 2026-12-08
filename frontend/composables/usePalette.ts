const open = ref(false)

export function usePalette() {
  return open
}

/** Subsequence match: every query character appears in order. Lower score = better. */
export function fuzzy(query: string, text: string): number | null {
  const q = query.toLowerCase().trim()
  if (!q) return 0
  const t = text.toLowerCase()
  const direct = t.indexOf(q)
  if (direct >= 0) return direct
  let ti = 0
  let gaps = 0
  for (const ch of q) {
    const at = t.indexOf(ch, ti)
    if (at < 0) return null
    gaps += at - ti
    ti = at + 1
  }
  return 100 + gaps
}
