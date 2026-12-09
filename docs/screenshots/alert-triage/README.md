# Alert triage screenshots (2026-12-09)

Taken with Playwright right after #19 rolled out.

Live page (https://server.ops.markcheli.com, signed out, so the review form shows "Sign in to review"):

- `alerts-1440x900.png`: Alerts tab, needs-attention list with "auto-recovered" / "recovered, not reviewed" badges
- `alerts-incident-1440x900.png`: one incident expanded (its alerts and the review panel)
- `alerts-reviewed-1440x900.png`: the Reviewed section opened, showing the note, who set it and how
- `mobile-alerts-390x844.png`: phone summary, alerts to review
- `mobile-incident-390x844.png`: phone incident sheet

Live page after the last 72 h were triaged (33 incidents: 7 resolved, 26 ignored; signed out, so read-only), with the phone fix from #21:

- `alerts-triaged-1440x900.png`: top of the Alerts tab (7 days: 12 older incidents still open, 33 reviewed)
- `alerts-triaged-reviewed-1440x900.png`: the Reviewed section expanded
- `alerts-triaged-notes-1440x900.png`: reviewed notes, among them the UPS and offsite-backup ones
- `alerts-triaged-reviewed-section-1440.png`: the whole Reviewed section (tall)
- `mobile-triaged-390x844.png`: phone summary with the Reviewed list expanded, newest incident first
- `mobile-triaged-ups-incident-390x844.png`: phone sheet for the UPS incident (0rcfJQnpDvMc) with its note

Signed in (a local run of this commit on a copy of the live alert history, since the live page needs Mark's Google sign-in):

- `alerts-incident-edit-signed-in-1440x900.png`: status buttons and note field on desktop
- `mobile-incident-edit-signed-in-390x844.png`: the same on the phone sheet (44 px controls)
