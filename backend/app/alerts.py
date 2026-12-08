"""alerts_recent: read the homelab alerts that reach Mark's phone, from ntfy.

Moved from homelab-mcp (83rr-poweredge infrastructure/homelab-mcp/app/alerts.py)
with the same name, parameters, description and behaviour. Every homelab alert
ends up as a message on the self-hosted ntfy's `homelab` topic. This polls that
topic in-cluster as the ntfy user `claude-reader` (read-only on `homelab`,
nothing else) with the token the control page already uses for its alerts panel
(CONTROL_NTFY_TOKEN). Only GET, only `poll=1`, so nothing is published,
acknowledged or deleted.

ntfy keeps messages for 72 hours, so older alerts can't be read here; OpenSearch
keeps the logs behind most of them.
"""

import json
import re
from collections import Counter
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx

DEFAULT_LIMIT, MAX_LIMIT = 50, 200
MAX_MESSAGE_CHARS = 1000
MAX_ANSWER_BYTES = 50_000
CACHE_HOURS = 72
NOISE_TAG = "deploy-noise"
# ntfy omits "priority" when it's the default.
DEFAULT_PRIORITY = 3

ALERTS_DESCRIPTION = (
    "Recent homelab alerts: the pushes that reach Mark's phone from his self-hosted ntfy "
    "(topic homelab). Read-only."
) + """

Covers everything the homelab alerts on: OpenSearch log monitors (error
bursts, nginx 5xx, crash loops, failing healthchecks, backup heartbeat,
security), Uptime Kuma (endpoint down/up), Grafana (Prometheus rules: disk,
memory, targets, certificates), cron job failures/recoveries, Dependency-Track
CVEs, Watchtower update reports, the UPS, and the website contact form.
ntfy keeps only the last 72 hours.

since: a duration (30m, 12h, 72h), a unix time, an ntfy message id (only
newer messages), or an ISO date/time (US Eastern unless it has an offset);
default 24h. min_priority 1-5 (5 urgent, 4 high, 3 default, 1-2 silent).
contains: case-insensitive text to match in title, message or tags.
include_noise=false drops OpenSearch "deploy noise" alerts (5xx during a
container restart). limit 1-200 (default 50).

Newest first; each alert has time (ISO, US Eastern), priority, title,
message (cut at 1,000 characters), tags, click (link, when given), a
best-guess source (opensearch, uptime-kuma, grafana, cron,
dependency-track, watchtower, ups, contact-form, other) and its ntfy id.
The summary counts the matching alerts by priority and source. Nothing
is sent, acknowledged or deleted.
"""

_DURATION = re.compile(r"^(\d+)\s*([smhd])$")
_UNITS = {"s": "seconds", "m": "minutes", "h": "hours", "d": "days"}
_MESSAGE_ID = re.compile(r"^[A-Za-z0-9]{12}$")


class AlertsError(Exception):
    """An ntfy request failed, or the caller's input was refused; the message says why."""


def ntfy_since(value: str | None, tz: ZoneInfo, now: datetime | None = None) -> str:
    """Turn the tool's `since` into ntfy's: a unix time, or a message id passed through."""
    raw = (value or "24h").strip()
    now = now or datetime.now(UTC)
    if m := _DURATION.match(raw.lower()):
        return str(int((now - timedelta(**{_UNITS[m.group(2)]: int(m.group(1))})).timestamp()))
    if raw.isdigit() and len(raw) >= 9:
        return raw
    if _MESSAGE_ID.match(raw) and not raw.isdigit():
        return raw
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError as e:
        raise AlertsError(
            "since must be a duration like 30m, 12h or 72h, a unix time, an ntfy message id, "
            "or an ISO date/time like 2026-12-05T06:00"
        ) from e
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz)
    return str(int(dt.timestamp()))


def guess_source(tags: list[str], title: str) -> str:
    t = set(tags)
    low = title.lower()
    if "whale" in t or low.startswith("watchtower"):
        return "watchtower"
    if "cron" in t or low.startswith("cron job"):
        return "cron"
    if "dependency-track" in t:
        return "dependency-track"
    if "grafana" in t:
        return "grafana"
    if "uptime-kuma" in low or "uptime kuma" in low:
        return "uptime-kuma"
    if t & {"electric_plug", "battery"} or low.startswith(("ups ", "r630 shutting")):
        return "ups"
    if "contact" in low or t & {"email", "envelope", "incoming_envelope", "contact-form"}:
        return "contact-form"
    if t & {"rotating_light", NOISE_TAG} or "opensearch" in low:
        return "opensearch"
    return "other"


def shape(m: dict, tz: ZoneInfo) -> dict:
    tags = [str(x) for x in m.get("tags") or []]
    title = str(m.get("title") or "")
    text = str(m.get("message") or "")
    out = {
        "time": datetime.fromtimestamp(int(m.get("time") or 0), tz).isoformat(timespec="seconds"),
        "priority": int(m.get("priority") or DEFAULT_PRIORITY),
        "title": title,
        "message": text if len(text) <= MAX_MESSAGE_CHARS else text[:MAX_MESSAGE_CHARS] + " […]",
        "tags": tags,
        "source": guess_source(tags, title),
        "id": m.get("id"),
    }
    if m.get("click"):
        out["click"] = m["click"]
    return out


class NtfyReader:
    def __init__(self, *, base_url: str, topic: str, token: str, timeout: float = 15.0,
                 transport: httpx.AsyncBaseTransport | None = None):
        if not token:
            raise ValueError("ntfy read token is empty")
        self.topic = topic
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/"), timeout=timeout, transport=transport,
            headers={"Authorization": f"Bearer {token}"},
        )

    async def poll(self, since: str) -> list[dict]:
        try:
            r = await self._client.get(f"/{self.topic}/json", params={"poll": "1", "since": since})
        except httpx.TimeoutException as e:
            raise AlertsError("ntfy didn't answer in time (is the ntfy pod up?)") from e
        except httpx.HTTPError as e:
            raise AlertsError(
                f"ntfy is unreachable ({type(e).__name__}); is the ntfy pod up?"
            ) from e
        if r.status_code in (401, 403):
            raise AlertsError(
                f"ntfy refused the read token (HTTP {r.status_code}): check CONTROL_NTFY_TOKEN "
                f"and that user claude-reader still has read access to {self.topic}"
            )
        if r.status_code >= 400:
            raise AlertsError(f"ntfy answered HTTP {r.status_code}")
        out = []
        for line in r.text.splitlines():
            if not line.strip():
                continue
            try:
                m = json.loads(line)
            except ValueError:
                continue
            if isinstance(m, dict) and m.get("event") == "message":
                out.append(m)
        return out


async def alerts_recent(reader: NtfyReader, tz: ZoneInfo, since: str = "24h",
                        min_priority: int = 1, limit: int = DEFAULT_LIMIT,
                        contains: str | None = None, include_noise: bool = True) -> dict:
    try:
        min_p = max(1, min(int(min_priority), 5))
    except (TypeError, ValueError):
        min_p = 1
    try:
        lim = max(1, min(int(limit), MAX_LIMIT))
    except (TypeError, ValueError):
        lim = DEFAULT_LIMIT
    raw = await reader.poll(ntfy_since(since, tz))
    needle = (contains or "").strip().lower()
    alerts = []
    for m in raw:
        a = shape(m, tz)
        if a["priority"] < min_p:
            continue
        if not include_noise and NOISE_TAG in a["tags"]:
            continue
        hay = " ".join([a["title"], str(m.get("message") or ""), *a["tags"]]).lower()
        if needle and needle not in hay:
            continue
        alerts.append((int(m.get("time") or 0), a))
    alerts.sort(key=lambda x: x[0], reverse=True)
    matched = [a for _, a in alerts]
    shown = matched[:lim]
    by_priority = Counter(a["priority"] for a in matched)
    answer = {
        "summary": {
            "matching": len(matched),
            "returned": len(shown),
            "by_priority": {str(p): n for p, n in sorted(by_priority.items(), reverse=True)},
            "by_source": dict(Counter(a["source"] for a in matched).most_common()),
            "since": since or "24h",
            "note": f"ntfy keeps only the last {CACHE_HOURS} hours of alerts; "
                    "older ones aren't here.",
        },
        "alerts": shown,
    }
    while (len(json.dumps(answer, ensure_ascii=False).encode()) > MAX_ANSWER_BYTES
           and answer["alerts"]):
        answer["alerts"] = answer["alerts"][: max(0, len(answer["alerts"]) * 3 // 4)]
        answer["summary"]["returned"] = len(answer["alerts"])
        answer["summary"]["cut_to_fit"] = (
            f"answer capped at about {MAX_ANSWER_BYTES // 1000} KB; narrow since/contains"
        )
    return answer
