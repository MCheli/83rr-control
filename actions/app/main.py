"""83rr control action service: the only component with write rights.

Every /v1 request must carry an HMAC signature from the control-page backend
(signing.py) for an allowed email, inside the 60 s window and with a nonce it
has never seen. Its NetworkPolicy admits only the control-page pod. Requests
that fail any check get 401 and an audit row; action requests are audited
whatever the outcome.

/v1/triage holds the alert triage records (status + note per incident). A change
(POST) is audited as action "alert-triage" in the same transaction; reading
(GET) is also allowed to the page itself (user "control-page"), which shows triage
on its read-only view.
"""

import json
import logging
import re

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from . import signing
from .audit import TRIAGE_STATUSES, AuditLog
from .config import Settings, settings
from .dispatch import USER as DISPATCH_USER
from .dispatch import Dispatcher
from .engine import Engine
from .errors import PublicError
from .kube import Kube
from .net.cloudflare import CloudflareError
from .net.gate import ChangeError
from .net.service import PAGE_VIEWS, PROVIDERS, VIEWS, NetService
from .net.unifi import NotConfigured, UniFiError

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("actions")

# Alert triage is an audit-only action: it records a status and note for an alert
# incident (the control page groups ntfy alerts into incidents, the incident id is
# its first alert's ntfy id) and touches nothing in the cluster.
TRIAGE_ACTION = "alert-triage"
PAGE_READER = "control-page"
INCIDENT_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
NOTE_MAX = 1000


def create_app(cfg: Settings | None = None, engine: Engine | None = None,
               audit: AuditLog | None = None, net: NetService | None = None,
               dispatcher: Dispatcher | None = None) -> FastAPI:
    cfg = cfg or settings
    if not cfg.signing_secret:
        log.error("CONTROL_ACTIONS_SIGNING_SECRET is empty: every request will be refused")
    audit = audit or (engine.audit if engine else AuditLog(cfg.db_path))
    engine = engine or Engine(cfg, Kube(cfg.argocd_namespace), audit)
    net = net or NetService(audit)
    log.info("network tools: %s", net.status())
    own_dispatcher = dispatcher is None
    dispatcher = dispatcher or Dispatcher(audit)
    app = FastAPI(title="83rr control actions", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.dispatcher = dispatcher
    if own_dispatcher:
        @app.on_event("startup")
        def _start_dispatcher() -> None:
            dispatcher.start()

        @app.on_event("shutdown")
        def _stop_dispatcher() -> None:
            dispatcher.stop()

    async def authenticate(request: Request, app_name: str = "-", action: str = "-",
                           page_reader: bool = False, service: str | None = None):
        body = await request.body()
        try:
            user, nonce = signing.verify(
                cfg.signing_secret, request.method, request.url.path, request.headers, body
            )
            # The page itself may read triage records for its unauthenticated read view
            # (still signed with the shared secret); it never writes as itself.
            # The backend's alert dispatcher signs its offers as its own service identity,
            # accepted on that one endpoint only.
            if service is not None:
                if user != service:
                    raise signing.SignatureError(f"user {user} is not allowed here")
            elif not (cfg.email_allowed(user) or (page_reader and user == PAGE_READER)):
                raise signing.SignatureError(f"user {user} is not allowed")
            if not audit.use_nonce(nonce):
                raise signing.SignatureError("replayed request (nonce already used)")
        except signing.SignatureError as exc:
            claimed = (request.headers.get(signing.H_USER) or "")[:200]
            who = f"unverified:{claimed}" if claimed else "unverified"
            aid = audit.record(who, app_name, action, {}, "", "refused", str(exc))
            log.warning("refused %s %s: %s", request.method, request.url.path, exc)
            # The reason is in the log and the audit row (audit_id); the caller gets none.
            return None, body, JSONResponse(
                {"audit_id": aid, "status": "error", "detail": "unauthorized"},
                status_code=401,
            )
        return user, body, None

    @app.get("/healthz")
    def healthz() -> dict:
        return {"status": "ok"}

    @app.get("/v1/catalog")
    async def catalog(request: Request):
        user, _, denied = await authenticate(request, "-", "catalog")
        if denied:
            return denied
        return engine.catalog()

    @app.get("/v1/audit")
    async def audit_list(request: Request, limit: int = 50):
        user, _, denied = await authenticate(request, "-", "audit")
        if denied:
            return denied
        return audit.recent(limit)

    @app.get("/v1/audit/{audit_id}")
    async def audit_one(request: Request, audit_id: int):
        user, _, denied = await authenticate(request, "-", "audit")
        if denied:
            return denied
        row = audit.get(audit_id)
        if row is None:
            return JSONResponse({"detail": "not found"}, status_code=404)
        return row

    @app.post("/v1/actions/{app_name}/{action}")
    async def act(request: Request, app_name: str, action: str):
        user, body, denied = await authenticate(request, app_name, action)
        if denied:
            return denied
        try:
            params = json.loads(body or b"{}")
            if not isinstance(params, dict):
                raise ValueError
        except ValueError:
            detail = "body is not a JSON object"
            aid = audit.record(user, app_name, action, {}, "", "refused", detail)
            return JSONResponse(
                {"audit_id": aid, "status": "error", "detail": detail}, status_code=400
            )
        result = engine.run(user, app_name, action, params)
        log.info("%s %s/%s -> %s %s", user, app_name, action, result.status, result.audit_id)
        return JSONResponse(result.body(), status_code=result.http)

    # ---- alert triage (audit-only: no Kubernetes call) -----------------

    @app.get("/v1/triage")
    async def triage_list(request: Request, since: str | None = None):
        user, _, denied = await authenticate(request, "alerts", "triage-read", page_reader=True)
        if denied:
            return denied
        return {"records": audit.triage_list(since)}

    @app.get("/v1/triage/{incident_id}")
    async def triage_one(request: Request, incident_id: str):
        user, _, denied = await authenticate(request, "alerts", "triage-read", page_reader=True)
        if denied:
            return denied
        rec = audit.triage_get(incident_id)
        if rec is None:
            return JSONResponse({"detail": "not found"}, status_code=404)
        return rec

    @app.post("/v1/triage/{incident_id}")
    async def triage_set(request: Request, incident_id: str):
        user, body, denied = await authenticate(request, "alerts", TRIAGE_ACTION)
        if denied:
            return denied

        def refuse(detail: str, params: dict | None = None, reason: str = "") -> JSONResponse:
            aid = audit.record(user, "alerts", TRIAGE_ACTION, params or {}, reason, "refused",
                               detail)
            return JSONResponse({"audit_id": aid, "status": "error", "detail": detail},
                                status_code=400)

        try:
            params = json.loads(body or b"{}")
            if not isinstance(params, dict):
                raise ValueError
        except ValueError:
            return refuse("body is not a JSON object")
        status = str(params.get("status") or "")
        note = str(params.get("note") or "").strip()
        reason = str(params.get("reason") or note)[:500]
        echo = {"incident_id": incident_id[:80], "status": status[:20]}
        if not INCIDENT_ID.fullmatch(incident_id):
            return refuse("bad incident id", echo, reason)
        if status not in TRIAGE_STATUSES:
            return refuse(f"status must be one of {', '.join(TRIAGE_STATUSES)}", echo, reason)
        if len(note) > NOTE_MAX:
            return refuse(f"note is longer than {NOTE_MAX} characters", echo, reason)
        if status in ("resolved", "ignored") and len(note) < 3:
            return refuse(f"a {status} incident needs a note", echo, reason)
        ids = params.get("alert_ids") or []
        if not isinstance(ids, list):
            ids = []
        alert_ids = [str(x)[:64] for x in ids if INCIDENT_ID.fullmatch(str(x))]
        if incident_id not in alert_ids:
            alert_ids.insert(0, incident_id)
        rec = audit.triage_set(
            user, incident_id, status, note, str(params.get("via") or "web")[:80], reason,
            str(params.get("title") or "")[:200], str(params.get("source") or "")[:40],
            alert_ids,
        )
        log.info("%s triage %s -> %s (audit %s)", user, incident_id, status, rec.get("audit_id"))
        return {"audit_id": rec.get("audit_id"), "status": "ok",
                "detail": f"{rec['history'][0]['from_status']} → {status}", "record": rec}

    # ---- alert dispatcher (dispatch.py): alerts -> Claude routine --------------
    # The backend offers candidate incidents; this service decides, caps and fires.

    @app.post("/v1/alert-dispatch/offer")
    async def dispatch_offer(request: Request):
        user, body, denied = await authenticate(request, "alerts", "alert-dispatch-offer",
                                                service=DISPATCH_USER)
        if denied:
            return denied
        try:
            params = json.loads(body or b"{}")
            items = params.get("incidents") if isinstance(params, dict) else None
            if not isinstance(items, list):
                raise ValueError
        except ValueError:
            return JSONResponse({"detail": "body must be {\"incidents\": [...]}"},
                                status_code=400)
        return await run_in_threadpool(dispatcher.offer, items)

    @app.get("/v1/alert-dispatch/status")
    async def dispatch_status(request: Request, decisions: int = 50):
        user, _, denied = await authenticate(request, "alerts", "alert-dispatch-read",
                                             page_reader=True)
        if denied:
            return denied
        return await run_in_threadpool(dispatcher.status, decisions)

    # ---- network: UniFi and Cloudflare (app/net) --------------------------
    # Reads: GET /v1/net/{provider}/read/{view}?params (redacted; the page itself may
    # read the small "summary" views). Writes: POST .../preview then .../apply with
    # the confirm token; both audited (actions <provider>-preview / -apply).

    def net_error(exc: Exception) -> JSONResponse:
        status = getattr(exc, "status", None)
        if isinstance(exc, NotConfigured) or "not configured" in str(exc):
            code = 503
        elif isinstance(status, int) and status in (400, 401, 403, 404):
            code = 404 if status == 404 else 502 if status in (401, 403) else 400
        elif isinstance(exc, ChangeError):
            code = 400
        else:
            code = 502
        # The full text (transport and TLS detail included) goes to the log; the caller
        # gets the message written for it.
        log.warning("net error %s: %s", code, exc)
        public = exc.public if isinstance(exc, PublicError) else "network request failed"
        return JSONResponse({"detail": public[:1000]}, status_code=code)

    @app.get("/v1/net/status")
    async def net_status(request: Request):
        user, _, denied = await authenticate(request, "net", "net-read", page_reader=True)
        if denied:
            return denied
        return net.status()

    @app.get("/v1/net/{provider}/read/{view}")
    async def net_read(request: Request, provider: str, view: str):
        reader = provider in PROVIDERS and view in PAGE_VIEWS.get(provider, ())
        user, _, denied = await authenticate(request, provider, "net-read", page_reader=reader)
        if denied:
            return denied
        if provider not in PROVIDERS or view not in VIEWS[provider]:
            return JSONResponse({"detail": "unknown view"}, status_code=404)
        try:
            return await run_in_threadpool(net.read, provider, view,
                                           dict(request.query_params))
        except (ChangeError, UniFiError, CloudflareError) as exc:
            return net_error(exc)

    async def net_body(request: Request, user: str, provider: str, action: str):
        body = await request.body()
        try:
            params = json.loads(body or b"{}")
            if not isinstance(params, dict):
                raise ValueError
        except ValueError:
            aid = audit.record(user, provider, action, {}, "", "refused",
                               "body is not a JSON object")
            return None, JSONResponse({"audit_id": aid, "ok": False,
                                       "detail": "body is not a JSON object"}, status_code=400)
        return params, None

    @app.post("/v1/net/{provider}/preview")
    async def net_preview(request: Request, provider: str):
        user, _, denied = await authenticate(request, provider, f"{provider}-preview")
        if denied:
            return denied
        if provider not in PROVIDERS:
            return JSONResponse({"detail": "unknown provider"}, status_code=404)
        params, bad = await net_body(request, user, provider, f"{provider}-preview")
        if bad:
            return bad
        reason = str(params.pop("reason", "") or "")[:500]
        out = await run_in_threadpool(net.preview, user, provider, params, reason)
        return JSONResponse(out, status_code=200)

    @app.post("/v1/net/{provider}/apply")
    async def net_apply(request: Request, provider: str):
        user, _, denied = await authenticate(request, provider, f"{provider}-apply")
        if denied:
            return denied
        if provider not in PROVIDERS:
            return JSONResponse({"detail": "unknown provider"}, status_code=404)
        params, bad = await net_body(request, user, provider, f"{provider}-apply")
        if bad:
            return bad
        out = await run_in_threadpool(net.apply, user, provider,
                                      str(params.get("confirm_token") or ""),
                                      str(params.get("reason") or "")[:500])
        return JSONResponse(out, status_code=200 if out.get("ok") else 409)

    return app
