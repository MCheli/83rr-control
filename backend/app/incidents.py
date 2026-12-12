"""Alert incidents and their triage.

Every ntfy alert is kept in the history store (sources_v2/history.py, 90 days).
Here the alerts are grouped into incidents: a failure and the recovery that
answers it are one incident, and repeats of the same alert are one incident
until it recovers or goes quiet for a day (a recovery still links to its failure
up to a week later: daily jobs recover on their next run). Recoveries are linked to their
failure by what each sender puts in the title:

- cron-notify.sh:  "cron job failed: <job>" / "cron job recovered: <job>"
- Uptime Kuma:     "<monitor> Down [Uptime-Kuma]" / "<monitor> Up [Uptime-Kuma]"
- Grafana:         "🚨 [FIRING:n] <rule> <folder> (<labels>)" / "✅ [RESOLVED] ..." (labels
                   may narrow or widen between pushes, so a subset or superset joins too)
- the UPS (NUT):   "UPS on battery" / "UPS back on mains", "UPS connection lost" or
                   "UPS unreachable" / "UPS connected"
- anything else:   the title with counts and failed/recovered words removed

An incident's id is the ntfy id of its first alert, which never changes once
stored. Triage (status + note) lives in the control-actions service next to its
audit log, so every change is audited there; this module only reads it
(GET /v1/triage) and sends changes (POST /v1/triage/{id}) with the caller's
identity.
"""

import json
import logging
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import httpx

from . import signing, views
from .alerts import guess_source

log = logging.getLogger(__name__)

STATUSES = ("open", "investigating", "resolved", "ignored")
REVIEWED = ("resolved", "ignored")
NOTE_MAX = 1000
# An incident without a recovery whose last alert is older than this is "quiet",
# and the next alert with the same key starts a new incident.
QUIET_AFTER_S = 24 * 3600
# A recovery still answers a failure (with the same key) up to this long after it.
RECOVERY_LINK_S = 7 * 86400
STORED_MESSAGE_CHARS = 4000
# Identity the page signs its own triage reads with (never allowed to write).
PAGE_READER = "control-page"

STATUS_HELP = (
    "Statuses: open (the default for an incident nobody has looked at), investigating "
    "(someone is on it), resolved (the cause is understood and fixed, or it fixed itself "
    "and that was checked), ignored (expected or harmless, e.g. deploy noise or a test). "
    "An incident whose recovery push arrived but that nobody triaged is still open: "
    "\"recovered, not reviewed\"."
)

_CRON = re.compile(r"^cron job (failed|recovered):\s*(.+?)\s*$", re.I)
_KUMA = re.compile(r"^(.*?)\s+(up|down)\s*\[uptime-kuma\]\s*$", re.I)
_GRAFANA = re.compile(r"^\W*\[(firing(?::\d+)?|resolved)\]\s*(.*?)\s*$", re.I)
_LABELS = re.compile(r"^(.*?)\s*\(([^()]*)\)\s*$")
_UPS = {
    "ups on battery": ("ups:power", "fail"),
    "ups back on mains": ("ups:power", "recover"),
    "ups connection lost": ("ups:comm", "fail"),
    "ups unreachable": ("ups:comm", "fail"),
    "ups connected": ("ups:comm", "recover"),
}
_RECOVERY = re.compile(r"\b(recovered|resolved|back up|is up|succeeded again|ok again)\b|✅", re.I)
_COUNTS = re.compile(r"\s+-\s+\d+\s+in\s+\d+\s*min\b.*$", re.I)
_NOISE = re.compile(
    r"\b(failed|failing|recovered|resolved|firing|alerting|down|up|again|is|back)\b|[✅❌⚠️🔥🚨]",
    re.I,
)


def alert_record(msg: dict) -> dict:
    """What the history store keeps per ntfy message (enough to show it later)."""
    a = views.alert_view(msg)
    tags = [str(t) for t in a["tags"]]
    return {
        **a,
        "tags": tags,
        "message": str(msg.get("message") or "")[:STORED_MESSAGE_CHARS],
        "source": guess_source(tags, str(a["title"] or "")),
    }


@dataclass
class Kind:
    key: str
    role: str  # "fail" or "recover"
    family: str  # cron, kuma, grafana, ups, generic
    name: str = ""
    labels: frozenset[str] = field(default_factory=frozenset)


def classify(alert: dict) -> Kind:
    title = str(alert.get("title") or "").strip()
    if m := _CRON.match(title):
        role = "recover" if m.group(1).lower() == "recovered" else "fail"
        return Kind(f"cron:{m.group(2).lower()}", role, "cron", m.group(2))
    if m := _KUMA.match(title):
        role = "recover" if m.group(2).lower() == "up" else "fail"
        return Kind(f"kuma:{m.group(1).strip().lower()}", role, "kuma", m.group(1).strip())
    if m := _GRAFANA.match(title):
        role = "recover" if m.group(1).lower() == "resolved" else "fail"
        rest = m.group(2)
        labels: frozenset[str] = frozenset()
        if lm := _LABELS.match(rest):
            rest, labels = lm.group(1), frozenset(lm.group(2).split())
        name = rest.strip().lower()
        return Kind(f"grafana:{name}|{' '.join(sorted(labels))}", role, "grafana", name, labels)
    if hit := _UPS.get(title.lower()):
        return Kind(hit[0], hit[1], "ups", title)
    role = "recover" if _RECOVERY.search(title) else "fail"
    base = _COUNTS.sub("", title or str(alert.get("message") or "")[:80])
    key = re.sub(r"\s+", " ", re.sub(r"[:\-–]+", " ", _NOISE.sub(" ", base))).strip().lower()
    return Kind(f"generic:{key or alert.get('id')}", role, "generic", key)


def _source(a: dict) -> str:
    return guess_source([str(t) for t in a.get("tags") or []], str(a.get("title") or ""))


def _iso(ts: float | None) -> str | None:
    return views.iso(datetime.fromtimestamp(ts, tz=UTC)) if ts else None


def group(alerts: list[dict], now: float) -> list[dict]:
    """Alerts (any order, duplicates dropped) -> incidents, newest activity first."""
    seen: set[str] = set()
    ordered = []
    for a in sorted(alerts, key=lambda x: (x.get("epoch") or 0, str(x.get("id")))):
        if not a.get("id") or a["id"] in seen or not a.get("epoch"):
            continue
        seen.add(a["id"])
        ordered.append(a)

    incidents: list[dict] = []
    latest: dict[str, dict] = {}  # key -> latest incident with that key
    grafana: dict[str, list[dict]] = {}  # rule name -> its incidents, oldest first

    def joinable(inc: dict, kind: Kind, epoch: float) -> bool:
        if kind.role == "fail":
            return not inc["recovered"] and epoch - inc["last_epoch"] <= QUIET_AFTER_S
        # A daily job recovers on its next run, a day or more after it failed.
        return epoch - inc["last_epoch"] <= RECOVERY_LINK_S

    for a in ordered:
        kind = classify(a)
        inc = latest.get(kind.key)
        if inc is not None and not joinable(inc, kind, a["epoch"]):
            inc = None
        if inc is None and kind.family == "grafana":
            for cand in reversed(grafana.get(kind.name, [])):
                labels = cand["_labels"]
                related = labels <= kind.labels or kind.labels <= labels
                if related and not cand["recovered"] and joinable(cand, kind, a["epoch"]):
                    inc = cand
                    break
        if inc is None:
            inc = {
                "id": a["id"],
                "key": kind.key,
                "family": kind.family,
                "title": a.get("title") or "Alert",
                "source": a.get("source") or _source(a),
                "first_epoch": a["epoch"],
                "last_epoch": a["epoch"],
                "count": 0,
                "max_priority": 0,
                "recovered": False,
                "recovered_at": None,
                "recovery_id": None,
                "failures": 0,
                "alerts": [],
                "_labels": kind.labels,
            }
            incidents.append(inc)
            if kind.family == "grafana":
                grafana.setdefault(kind.name, []).append(inc)
        latest[kind.key] = inc
        inc["alerts"].append({**a, "recovery": kind.role == "recover",
                              "source": a.get("source") or inc["source"]})
        inc["count"] += 1
        inc["last_epoch"] = a["epoch"]
        if kind.role == "recover":
            inc["recovered"] = True
            inc["recovered_at"] = a["epoch"]
            inc["recovery_id"] = a["id"]
        else:
            if inc["failures"] == 0:
                # A recovery seen first (its failure is older than the store) keeps the
                # incident's title until the failure that names it best arrives.
                inc["title"] = a.get("title") or inc["title"]
            inc["failures"] += 1
            inc["max_priority"] = max(inc["max_priority"], int(a.get("priority") or 3))
            if kind.family == "grafana" and len(kind.labels) > len(inc["_labels"]):
                inc["_labels"] = kind.labels

    out = []
    for inc in incidents:
        labels = inc.pop("_labels")
        if not inc["failures"]:
            inc["max_priority"] = max(int(x.get("priority") or 3) for x in inc["alerts"])
        if inc["recovered"]:
            state = "recovered"
        elif now - inc["last_epoch"] > QUIET_AFTER_S:
            state = "quiet"
        else:
            state = "firing"
        inc.update(
            state=state,
            recovery_only=inc["failures"] == 0,
            first_at=_iso(inc["first_epoch"]),
            last_at=_iso(inc["last_epoch"]),
            recovered_at=_iso(inc["recovered_at"]),
            labels=sorted(labels),
            alerts=list(reversed(inc["alerts"])),
        )
        out.append(inc)
    out.sort(key=lambda i: i["last_epoch"], reverse=True)
    return out


def _epoch(value: str | None) -> float:
    t = views.parse_time(value)
    return t.timestamp() if t else 0.0


ARGO_ID = re.compile(r"argo_[A-Za-z0-9-]{1,47}_[hs][0-9a-f]{10}")


def argo_incidents(records: list[dict] | None, since: float, now: float) -> list[dict]:
    """Argo CD incidents (alert_dispatch.ArgoWatch, source argocd) aren't ntfy pushes, so they
    exist only as the triage record the dispatcher writes when it sends one. Build an incident
    from each, so they list, show and can be triaged like any other."""
    out = []
    for rec in records or []:
        iid = str(rec.get("incident_id") or "")
        if not ARGO_ID.fullmatch(iid):
            continue
        times = [_epoch(h.get("set_at")) for h in rec.get("history") or []]
        times = [t for t in times + [_epoch(rec.get("set_at"))] if t]
        if not times or max(times) < since:
            continue
        first, last = min(times), max(times)
        title = str(rec.get("title") or f"Argo CD app {iid}")
        alert = {"id": iid, "epoch": first, "time": _iso(first), "title": title,
                 "message": "Argo CD app unhealthy for 20+ minutes (no ntfy push; see "
                            "control_apps).", "priority": 4, "tags": ["argocd"], "click": None,
                 "source": "argocd", "recovery": False}
        out.append({
            "id": iid, "key": f"argocd:{iid}", "family": "argocd", "title": title,
            "source": "argocd", "first_epoch": first, "last_epoch": last, "count": 1,
            "max_priority": 4, "recovered": False, "recovered_at": None, "recovery_id": None,
            "failures": 1, "alerts": [alert],
            "state": "quiet" if now - last > QUIET_AFTER_S else "firing",
            "recovery_only": False, "first_at": _iso(first), "last_at": _iso(last),
            "labels": [],
        })
    return out


def apply_triage(incidents: list[dict], records: list[dict] | None) -> None:
    """Attach each incident's triage record (matched by any of its alert ids)."""
    by_alert: dict[str, dict] = {}
    for rec in sorted(records or [], key=lambda r: r.get("set_at") or ""):
        for aid in [rec.get("incident_id"), *(rec.get("alert_ids") or [])]:
            if aid:
                by_alert[str(aid)] = rec
    for inc in incidents:
        hits = [by_alert[a["id"]] for a in inc["alerts"] if a["id"] in by_alert]
        rec = max(hits, key=lambda r: r.get("set_at") or "") if hits else None
        status = rec["status"] if rec else "open"
        set_epoch = _epoch(rec.get("set_at")) if rec else 0.0
        refired = bool(
            rec and status == "resolved"
            and any(not a["recovery"] and a["epoch"] > set_epoch for a in inc["alerts"])
        )
        inc["triage"] = rec
        inc["status"] = status
        inc["reviewed"] = status in REVIEWED and not refired
        inc["refired_after_review"] = refired
        # The fact and the review apart: recovered by itself, but nobody looked yet.
        inc["needs_review"] = status == "open" and inc["recovered"]
        inc["attention"] = status in ("open", "investigating") or refired


def review_label(inc: dict) -> str:
    if inc.get("refired_after_review"):
        return "fired again after it was resolved"
    if inc["status"] == "open":
        return "recovered, not reviewed" if inc["recovered"] else "not reviewed"
    return inc["status"]


class TriageError(Exception):
    """Refused input, or the action service failed; `http` is the status to answer with."""

    def __init__(self, detail: str, http: int = 400, body: Any = None) -> None:
        super().__init__(detail)
        self.detail, self.http, self.body = detail, http, body


class IncidentBoard:
    """Stored + live alerts -> incidents with triage; sends triage changes."""

    def __init__(self, data, actions: Callable[[], Any], clock: Callable[[], float] = time.time,
                 triage_ttl: float = 15.0) -> None:
        self.data = data  # DataBoard: .store (EventStore | None), .dashboard (live ntfy)
        self.actions = actions
        self.clock = clock
        self.triage_ttl = triage_ttl
        self._triage: tuple[float, list[dict] | None, str | None] | None = None
        self._lock = threading.Lock()
        # incident id -> what the alert dispatcher did with it (alert_dispatch.py), if wired.
        self.dispatch: Callable[[], dict[str, dict]] | None = None

    # ---- reads ---------------------------------------------------------

    def _alerts(self, since: float) -> tuple[list[dict], dict]:
        rows: list[dict] = []
        store = self.data.store
        if store is not None:
            rows = store.query("alert", since, limit=20_000)
        live = self.data.dashboard.alerts()
        # The store copies ntfy once a minute; the live poll fills the gap.
        for a in live["alerts"]:
            if (a.get("epoch") or 0) >= since:
                rows.append({**a, "source": _source(a)})
        src = live["source"] if store is None else {
            **live["source"], "available": True, "stored": True}
        for r in rows:
            if not r.get("source"):
                r["source"] = _source(r)
        return rows, src

    def triage_records(self, force: bool = False) -> tuple[list[dict] | None, str | None]:
        with self._lock:
            now = self.clock()
            if not force and self._triage and now - self._triage[0] < self.triage_ttl:
                return self._triage[1], self._triage[2]
            try:
                status, body = self.actions().call("GET", "/v1/triage", PAGE_READER)
                if status != 200 or not isinstance(body, dict):
                    raise RuntimeError(f"action service answered HTTP {status}")
                result: tuple[list[dict] | None, str | None] = (body.get("records") or [], None)
            except (httpx.HTTPError, signing.SignatureError, RuntimeError) as exc:
                log.warning("triage records unavailable: %s", exc)
                stale = self._triage[1] if self._triage else None
                result = (stale, f"triage unavailable: {exc}"[:300])
            self._triage = (now, *result)
            return result

    def incidents(self, since: float) -> tuple[list[dict], dict]:
        now = self.clock()
        # Look back one recovery window more so an incident that started earlier keeps its id.
        alerts, src = self._alerts(since - RECOVERY_LINK_S)
        incidents = [i for i in group(alerts, now) if i["last_epoch"] >= since]
        records, error = self.triage_records()
        incidents += argo_incidents(records, since, now)
        incidents.sort(key=lambda i: i["last_epoch"], reverse=True)
        apply_triage(incidents, records)
        return incidents, {"alerts": src, "triage": {"available": records is not None,
                                                    "error": error}}

    def listing(self, since: float, *, status: list[str] | None = None,
                include_reviewed: bool = True, source: str | None = None,
                limit: int = 200, max_alerts: int | None = None) -> dict:
        incidents, sources = self.incidents(since)
        counts = {s: 0 for s in STATUSES}
        for i in incidents:
            counts[i["status"]] += 1
        picked = []
        for i in incidents:
            if source and i["source"] != source:
                continue
            if status:
                if i["status"] not in status:
                    continue
            elif not include_reviewed and i["reviewed"]:
                continue
            picked.append(i)
        # Open and investigating first (highest priority, newest), then the reviewed ones.
        picked.sort(key=lambda i: (not i["attention"], -i["max_priority"] if i["attention"] else 0,
                                   -i["last_epoch"]))
        shown = picked[: max(1, limit)]
        handled: dict[str, dict] = {}
        if self.dispatch is not None:
            try:
                handled = self.dispatch() or {}
            except Exception as exc:  # noqa: BLE001 - the marks are optional
                log.warning("dispatch marks unavailable: %s", exc)
        shown = [{**i, "dispatch": handled.get(i["id"])} for i in shown]
        if max_alerts is not None:
            shown = [{**i, "alerts": i["alerts"][:max_alerts],
                      "alerts_omitted": max(0, len(i["alerts"]) - max_alerts)} for i in shown]
        return {
            "source": sources["alerts"],
            "triage_source": sources["triage"],
            "since": _iso(since),
            "counts": {
                **counts,
                "attention": sum(1 for i in incidents if i["attention"]),
                "needs_review": sum(1 for i in incidents if i["needs_review"]),
                "reviewed": sum(1 for i in incidents if i["reviewed"]),
                "total": len(incidents),
            },
            "matching": len(picked),
            "incidents": [{**i, "review_label": review_label(i)} for i in shown],
        }

    def find(self, any_id: str, lookback_days: int) -> dict | None:
        incidents, _ = self.incidents(self.clock() - lookback_days * 86400)
        for inc in incidents:
            if inc["id"] == any_id or any(a["id"] == any_id for a in inc["alerts"]):
                return inc
        return None

    # ---- writes --------------------------------------------------------

    def set(self, user: str, any_id: str, status: str, note: str | None, via: str,
            lookback_days: int) -> dict:
        status = (status or "").strip().lower()
        note = (note or "").strip()
        if status not in STATUSES:
            raise TriageError(f"status must be one of {', '.join(STATUSES)}")
        if len(note) > NOTE_MAX:
            raise TriageError(f"note is longer than {NOTE_MAX} characters")
        if status in REVIEWED and len(note) < 3:
            raise TriageError(f"a {status} incident needs a note: what happened and how it "
                              "was checked")
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", any_id or ""):
            raise TriageError("unknown incident id")
        inc = self.find(any_id, lookback_days)
        if inc is None:
            raise TriageError(f"no incident with id or alert id {any_id} in the last "
                              f"{lookback_days} days", 404)
        prefix = f"[{via}] " if via != "web" else ""
        body = {
            "status": status,
            "note": note,
            "via": via,
            "reason": f"{prefix}{note}".strip()[:500],
            "title": str(inc["title"])[:200],
            "source": inc["source"],
            "alert_ids": [a["id"] for a in inc["alerts"]][:200],
            "first_at": inc["first_at"],
            "last_at": inc["last_at"],
            "recovered": inc["recovered"],
        }
        try:
            code, out = self.actions().call(
                "POST", f"/v1/triage/{inc['id']}", user,
                json.dumps(body, sort_keys=True).encode(),
            )
        except (httpx.HTTPError, signing.SignatureError) as exc:
            raise TriageError(f"action service unavailable: {type(exc).__name__}", 502) from exc
        if code != 200 or not isinstance(out, dict):
            detail = out.get("detail") if isinstance(out, dict) else str(out)[:300]
            raise TriageError(str(detail or f"HTTP {code}"), code if code >= 400 else 502, out)
        self.triage_records(force=True)
        return {**out, "incident_id": inc["id"], "title": inc["title"]}
