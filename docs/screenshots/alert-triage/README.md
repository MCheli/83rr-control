# Alert triage screenshots (2026-12-09)

Taken with Playwright right after #19 rolled out.

Live page (https://server.ops.markcheli.com, signed out, so the review form shows "Sign in to review"):

- `alerts-1440x900.png`: Alerts tab, needs-attention list with "auto-recovered" / "recovered, not reviewed" badges
- `alerts-incident-1440x900.png`: one incident expanded (its alerts and the review panel)
- `alerts-reviewed-1440x900.png`: the Reviewed section opened, showing the note, who set it and how
- `mobile-alerts-390x844.png`: phone summary, alerts to review
- `mobile-incident-390x844.png`: phone incident sheet

Signed in (a local run of this commit on a copy of the live alert history, since the live page needs Mark's Google sign-in):

- `alerts-incident-edit-signed-in-1440x900.png`: status buttons and note field on desktop
- `mobile-incident-edit-signed-in-390x844.png`: the same on the phone sheet (44 px controls)
