# Sessions section

Local build of the Sessions section (2026-12-11), headless Chrome (Playwright 1.66). The backend ran on
127.0.0.1 with a throwaway dev sign-in for a made-up address and read session-dispatch's
`scripts/preview.py` (its synthetic sample data: made-up sessions, prompts, transcripts and check
results; nothing from the real Mac mini). The "Argo CD status unavailable" pill is only because the local
backend has no cluster.

| File | What |
|---|---|
| `overview-1440x900.png` | `/sessions`: problems first, KPIs, the request path, running sessions, all sessions, health checks, the dispatcher's calls |
| `session-detail-1440x900.png` | `/sessions/<name>` for a running session: facts and the Activity tab with a refused and a failed step |
| `checks-1440x900.png` | `/sessions/checks`: latest check, history grid, all runs, "Run the check now" |
| `mac-mini-1440x900.png` | `/sessions/mac-mini`: gateway, self-check, Claude Code, gateway and dispatcher calls |
| `how-it-works-1440x900.png` | `/sessions/how-it-works` |
| `signed-out-1440x900.png` | signed out: the sign-in card, nothing fetched |

## Phone (390 px)

The `mobile-*-390x844.png` shots come from the phone layout check, `pnpm test:mobile` in `frontend/`
(`tests/e2e/mobile-layout.mjs`), which serves the built app and answers every `/api` call with the
synthetic worst-case data in `tests/fixtures/sessions-stress.mjs` (made-up names, very long session names,
paths, hashes, prompts and log lines). Regenerate them with
`pnpm build && pnpm test:mobile BROWSERS=chromium WIDTHS=390x844 SHOTS=../docs/screenshots/sessions` and
`pnpm test:mobile SIGNED_OUT=1 PAGES=/sessions=signed-out BROWSERS=chromium WIDTHS=390x844 SHOTS=../docs/screenshots/sessions`.

| File | What |
|---|---|
| `mobile-overview-390x844.png` | `/sessions` |
| `mobile-session-detail-390x844.png` | `/sessions/<name>`, Activity tab |
| `mobile-session-detail-{prompt,report,files,logs}-390x844.png` | the same session's other tabs |
| `mobile-checks-390x844.png` | `/sessions/checks`, with a history grid wider than the screen (it scrolls inside its card) |
| `mobile-mac-mini-390x844.png` | `/sessions/mac-mini` |
| `mobile-how-it-works-390x844.png` | `/sessions/how-it-works` |
| `mobile-signed-out-390x844.png` | signed out |
