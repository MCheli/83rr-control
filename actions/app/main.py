"""83rr control action service: the only component with write rights.

Every /v1 request must carry an HMAC signature from the control-page backend
(signing.py) for an allowed email, inside the 60 s window and with a nonce it
has never seen. Its NetworkPolicy admits only the control-page pod. Requests
that fail any check get 401 and an audit row; action requests are audited
whatever the outcome.
"""

import json
import logging

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from . import signing
from .audit import AuditLog
from .config import Settings, settings
from .engine import Engine
from .kube import Kube

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("actions")


def create_app(cfg: Settings | None = None, engine: Engine | None = None,
               audit: AuditLog | None = None) -> FastAPI:
    cfg = cfg or settings
    if not cfg.signing_secret:
        log.error("CONTROL_ACTIONS_SIGNING_SECRET is empty: every request will be refused")
    audit = audit or (engine.audit if engine else AuditLog(cfg.db_path))
    engine = engine or Engine(cfg, Kube(cfg.argocd_namespace), audit)
    app = FastAPI(title="83rr control actions", docs_url=None, redoc_url=None, openapi_url=None)

    async def authenticate(request: Request, app_name: str = "-", action: str = "-"):
        body = await request.body()
        try:
            user, nonce = signing.verify(
                cfg.signing_secret, request.method, request.url.path, request.headers, body
            )
            if not cfg.email_allowed(user):
                raise signing.SignatureError(f"user {user} is not allowed")
            if not audit.use_nonce(nonce):
                raise signing.SignatureError("replayed request (nonce already used)")
        except signing.SignatureError as exc:
            claimed = (request.headers.get(signing.H_USER) or "")[:200]
            who = f"unverified:{claimed}" if claimed else "unverified"
            aid = audit.record(who, app_name, action, {}, "", "refused", str(exc))
            log.warning("refused %s %s: %s", request.method, request.url.path, exc)
            return None, body, JSONResponse(
                {"audit_id": aid, "status": "error", "detail": f"unauthorized: {exc}"},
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
            aid = audit.record(user, app_name, action, {}, "", "refused", "body is not a JSON object")
            return JSONResponse(
                {"audit_id": aid, "status": "error", "detail": "body is not a JSON object"},
                status_code=400,
            )
        result = engine.run(user, app_name, action, params)
        log.info("%s %s/%s -> %s %s", user, app_name, action, result.status, result.audit_id)
        return JSONResponse(result.body(), status_code=result.http)

    return app
