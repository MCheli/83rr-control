"""Network tools of the action service: the UniFi gateway and Cloudflare DNS.

The action service is the only part of 83rr control that holds their
credentials (the UniFi API key, the Cloudflare token), so both the reads and
the writes run here; the control-page backend only signs and forwards. Writes
are two-step (preview -> Mark's explicit yes -> apply with a one-time token),
checked by the guards in this package, rate limited and audited like every
other action.
"""
