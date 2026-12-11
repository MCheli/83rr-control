"""Alert dispatcher, backend half: follow ntfy live and offer real alerts to the
action service, which decides, caps and fires them to Claude (actions/app/dispatch.py).

- Intake: one long-lived ntfy JSON stream on topic homelab (read-only user
  claude-reader, the token the page already has), resumed with since=<last id> after
  any drop. Each push goes into the history store at once (the once-a-minute
  collector would see it up to a minute later), then wakes the offer loop.
- Candidates: a non-recovery push with priority >= 4 that is not deploy noise (the
  "deploy-noise" tag alerts_recent include_noise=false drops), not the weekly
  route tests (OpenSearch alert test, Uptime Kuma's "homelab [Uptime-Kuma]" test)
  and not the dispatcher's own notices (tag alert-dispatch). A title containing
  "[dispatch-test]" is always a candidate (end-to-end tests).
- Offer: the incidents (incidents.group, the same grouping the Alerts tab shows)
  that have a candidate in the last OFFER_WINDOW, every few seconds and right after
  a push, signed as "alert-dispatcher". The action service checks triage, debounce,
  recovery and caps, so offering the same incident again is harmless.

Its status (GET /v1/alert-dispatch/status, read as the page) is cached briefly for
/api/alerts/dispatch, the MCP tool alerts_dispatch_status and the Alerts tab's
"Sent to Claude" marks.
"""

import json
import logging
import os
import re
import threading
import time
from collections.abc import Callable
from typing import Any

import httpx

from . import signing
from .alerts import NOISE_TAG
from .incidents import PAGE_READER, RECOVERY_LINK_S, alert_record, classify, group

log = logging.getLogger(__name__)

USER = "alert-dispatcher"
NOTICE_TAG = "alert-dispatch"
TEST_MARK = "[dispatch-test]"
# The test of the responder's fix path (MCheli/session-dispatch app/responder.py).
TEST_MARKS = (TEST_MARK, "[dispatch-test-fix]")


def is_test(title: str) -> bool:
    return any(m in title for m in TEST_MARKS)
MIN_PRIORITY = 4
_ROUTE_TEST = re.compile(r"opensearch alert test|uptime kuma alert test|^homelab \[uptime-kuma\]$",
                         re.I)
_NS = re.compile(r"\bnamespace\s*[=:]\s*\"?([a-z0-9][a-z0-9.-]{0,62})", re.I)
_APP = re.compile(r"\b(?:app|container|name|service)\s*[=:]\s*\"?([a-z0-9][a-z0-9._-]{0,62})",
                  re.I)


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def is_candidate(alert: dict) -> bool:
    """Should this one push wake Claude (before triage, debounce and caps)?"""
    title = str(alert.get("title") or "")
    if is_test(title):
        return classify(alert).role != "recover"
    tags = [str(t) for t in alert.get("tags") or []]
    if NOTICE_TAG in tags or title.lower().startswith("alert dispatch"):
        return False
    if NOISE_TAG in tags:
        return False
    try:
        prio = int(alert.get("priority") or 3)
    except (TypeError, ValueError):
        prio = 3
    if prio < MIN_PRIORITY:
        return False
    if _ROUTE_TEST.search(title) or _ROUTE_TEST.search(str(alert.get("message") or "")[:300]):
        return False
    return classify(alert).role != "recover"


def where(inc: dict, alert: dict) -> tuple[str | None, str | None]:
    """Best-effort namespace and app from Grafana labels or the alert's text."""
    text = f"{alert.get('message') or ''}\n{' '.join(inc.get('labels') or [])}"
    ns = _NS.search(text)
    app = _APP.search(text)
    return (ns.group(1) if ns else None), (app.group(1) if app else None)


def offers(incidents: list[dict], since: float) -> list[dict]:
    """Incidents with a candidate push at or after `since`, shaped for the action service."""
    out = []
    for inc in incidents:
        cands = [a for a in inc["alerts"] if is_candidate(a) and (a.get("epoch") or 0) >= since]
        if not cands:
            continue
        latest = max(cands, key=lambda a: a["epoch"])
        ns, app = where(inc, latest)
        title = next((a["title"] for a in cands if is_test(str(a.get("title") or ""))),
                     inc["title"])
        out.append({
            "id": inc["id"],
            "alert_ids": [a["id"] for a in inc["alerts"]][:200],
            "title": str(title or "Alert")[:300],
            "source": inc["source"],
            "max_priority": max(int(a.get("priority") or 3) for a in cands),
            "message": str(latest.get("message") or "")[:4000],
            "first_epoch": inc["first_epoch"],
            "last_epoch": inc["last_epoch"],
            "last_candidate_epoch": latest["epoch"],
            "count": inc["count"],
            "namespace": ns,
            "app": app,
            "recovered": bool(inc["recovered"]),
            "recovered_epoch": next((a["epoch"] for a in inc["alerts"]
                                     if a["id"] == inc.get("recovery_id")), None),
        })
    out.sort(key=lambda o: o["last_candidate_epoch"], reverse=True)
    return out[:200]


class AlertDispatch:
    def __init__(self, data, actions: Callable[[], Any], *,
                 clock: Callable[[], float] = time.time,
                 stream_client: httpx.Client | None = None) -> None:
        self.data = data  # DataBoard: .store, .dashboard (.ntfy, .alerts())
        self.actions = actions
        self.clock = clock
        self.enabled = _env("CONTROL_ALERT_DISPATCH", "true").lower() not in ("0", "false", "no",
                                                                             "off")
        self.offer_every = float(_env("CONTROL_ALERT_DISPATCH_EVERY_S", "10") or 10)
        # Held incidents must keep being offered or the action service drops them; a day
        # covers the longest hold the daily cap can cause.
        self.offer_window = float(_env("CONTROL_ALERT_DISPATCH_WINDOW_S", "86400") or 86400)
        self._stream_client = stream_client
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._cursor: str | None = None
        self._status: tuple[float, dict] | None = None
        self._status_lock = threading.Lock()
        self.stream_state: dict[str, Any] = {"connected": False, "last_message_at": None,
                                             "last_error": None, "reconnects": 0}
        self.last_offer: dict[str, Any] = {"at": None, "count": 0, "error": None}

    # ---- intake: the ntfy stream -------------------------------------------------

    def ingest(self, msg: dict) -> None:
        """One streamed ntfy message: store it now and wake the offer loop."""
        if msg.get("event") != "message":
            return
        self._cursor = str(msg.get("id") or self._cursor or "")
        self.stream_state["last_message_at"] = self.clock()
        store = self.data.store
        if store is not None:
            a = alert_record(msg)
            if a["id"] and a["epoch"]:
                try:
                    store.add("alert", [(a["id"], float(a["epoch"]), None, a)])
                except Exception as exc:  # noqa: BLE001 - the collector stores it later anyway
                    log.warning("dispatch: storing a streamed alert failed: %s", exc)
        self._wake.set()

    def stream_once(self) -> None:
        ntfy = self.data.dashboard.ntfy
        client = self._stream_client or httpx.Client(
            timeout=httpx.Timeout(10.0, read=120.0))  # ntfy sends a keepalive every 45 s
        since = self._cursor or "15m"
        try:
            with client.stream("GET", f"{ntfy.url}/{ntfy.topic}/json", params={"since": since},
                               headers={"Authorization": f"Bearer {ntfy.token}"}) as resp:
                if resp.status_code >= 400:
                    raise RuntimeError(f"ntfy answered HTTP {resp.status_code}")
                self.stream_state.update(connected=True, last_error=None)
                for line in resp.iter_lines():
                    if self._stop.is_set():
                        return
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        msg = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(msg, dict):
                        self.ingest(msg)
        finally:
            self.stream_state["connected"] = False
            if self._stream_client is None:
                client.close()

    def _stream_loop(self) -> None:
        backoff = 1.0
        while not self._stop.is_set():
            started = self.clock()
            try:
                self.stream_once()
            except Exception as exc:  # noqa: BLE001 - reconnect whatever happened
                self.stream_state["last_error"] = f"{type(exc).__name__}: {exc}"[:300]
                log.warning("dispatch: ntfy stream dropped: %s", exc)
            self.stream_state["reconnects"] += 1
            if self.clock() - started > 60:
                backoff = 1.0
            self._stop.wait(backoff)
            backoff = min(backoff * 2, 60.0)

    # ---- offers ---------------------------------------------------------------

    def _alerts(self, since: float) -> list[dict]:
        store = self.data.store
        rows = store.query("alert", since, limit=20_000) if store is not None else []
        if store is None:
            for a in self.data.dashboard.alerts()["alerts"]:
                if (a.get("epoch") or 0) >= since:
                    rows.append(a)
        return rows

    def candidates(self) -> list[dict]:
        now = self.clock()
        window_start = now - self.offer_window
        incidents = group(self._alerts(window_start - RECOVERY_LINK_S), now)
        return offers(incidents, window_start)

    def offer_once(self) -> dict | None:
        items = self.candidates()
        if not items:
            self.last_offer.update(at=self.clock(), count=0, error=None)
            return None
        body = json.dumps({"incidents": items}, sort_keys=True).encode()
        try:
            code, out = self.actions().call("POST", "/v1/alert-dispatch/offer", USER, body)
        except (httpx.HTTPError, signing.SignatureError) as exc:
            self.last_offer.update(at=self.clock(), count=len(items),
                                   error=f"action service unavailable: {type(exc).__name__}")
            return None
        error = None if code == 200 else f"action service answered HTTP {code}"
        self.last_offer.update(at=self.clock(), count=len(items), error=error)
        if error:
            log.warning("dispatch: offer refused: %s %s", code, str(out)[:200])
        return out if isinstance(out, dict) else None

    def _offer_loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.offer_once()
            except Exception:  # noqa: BLE001 - keep the loop alive
                log.exception("dispatch: offer failed")
            self._wake.wait(self.offer_every)
            if self._wake.is_set():
                # A push just arrived: let a burst settle for a moment, then offer.
                self._stop.wait(2)
                self._wake.clear()

    # ---- status (read through the action service as the page) ------------------

    def status(self, ttl: float = 10.0) -> dict:
        with self._status_lock:
            now = self.clock()
            if self._status and now - self._status[0] < ttl:
                return self._status[1]
            try:
                code, body = self.actions().call("GET", "/v1/alert-dispatch/status", PAGE_READER)
                if code != 200 or not isinstance(body, dict):
                    raise RuntimeError(f"action service answered HTTP {code}")
                out = {"available": True, **body}
            except (httpx.HTTPError, signing.SignatureError, RuntimeError) as exc:
                out = {"available": False, "error": f"{type(exc).__name__}: {exc}"[:300]}
            out["intake"] = {"running": self.enabled and bool(self._threads),
                             "stream": dict(self.stream_state), "last_offer": dict(self.last_offer)}
            self._status = (now, out)
            return out

    def handled(self) -> dict[str, dict]:
        st = self.status()
        return (st.get("handled") or {}) if st.get("available") else {}

    # ---- threads --------------------------------------------------------------

    def start(self) -> None:
        if not self.enabled or self._threads:
            return
        if not self.data.dashboard.ntfy.configured:
            log.info("alert dispatch intake off: no ntfy read token")
            return
        for name, target in (("dispatch-stream", self._stream_loop),
                             ("dispatch-offer", self._offer_loop)):
            t = threading.Thread(target=target, name=name, daemon=True)
            t.start()
            self._threads.append(t)
        log.info("alert dispatch intake on (offers every %ss)", self.offer_every)

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
