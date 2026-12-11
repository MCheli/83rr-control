// The kiosk page framed by the Mac mini's ambient display (MCheli/ambient-display, its Cluster 3D slide): the
// display is the 3D code's only other user, so it shows this page instead of keeping a copy.
//   ?privacy=1        start in privacy mode: the info panel's alerts show their count only (no titles or triage
//                     notes), as the display's privacy mode asks. Namespace names stay.
//   postMessage       from the parent frame only: {type: "privacy", value} turns privacy mode on or off without a
//                     reload; {type: "visible", value} pauses the 3D render loop while the slide is off screen
//                     (the frame stays alive between showings, so the tour carries on where it was).
// Messages from anything but window.parent are ignored, and a page that isn't framed never listens.

export interface EmbedState {
  privacy: boolean
  visible: boolean
}

const truthy = (v: unknown) => {
  const x = Array.isArray(v) ? v[0] : v
  return x === '1' || x === 'true'
}

/** The state a URL asks for (the query's `privacy`); visible until the parent says otherwise. */
export function embedFromQuery(query: Record<string, unknown>): EmbedState {
  return { privacy: truthy(query.privacy), visible: true }
}

/** The state after one message, or null when the message isn't one of ours or isn't from the parent frame. */
export function embedMessage(state: EmbedState, data: unknown, fromParent: boolean): EmbedState | null {
  if (!fromParent || !data || typeof data !== 'object') return null
  const m = data as { type?: unknown; value?: unknown }
  if (typeof m.value !== 'boolean') return null
  if (m.type === 'privacy') return { ...state, privacy: m.value }
  if (m.type === 'visible') return { ...state, visible: m.value }
  return null
}
