"""Session-protected actions API. The backend holds no write rights: it signs
each request with the signed-in user's email (signing.py) and forwards it to
the action service (MCheli/83rr-control actions/), which alone can patch
Argo CD Applications and Deployments.

    GET  /api/actions/catalog        allowlisted apps with revisions + every other app as protected
    POST /api/actions/{app}/{action}  body {revision_id?, reason?}, header X-CSRF-Token
    GET  /api/audit?limit=            the action service's audit log, newest first
"""

import json
import os
import re

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from . import signing
from .auth import require_csrf, require_session

NAME = re.compile(r"^[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?$")
ACTIONS = ("sync", "restart", "rollback", "resume_autosync")


class ActionsClient:
    def __init__(self, base_url: str | None = None, secret: bytes | None = None,
                 http: httpx.Client | None = None) -> None:
        self.base_url = (base_url or os.environ.get(
            "CONTROL_ACTIONS_URL", "http://control-actions.control-page.svc.cluster.local:8001"
        )).rstrip("/")
        self.secret = secret if secret is not None else os.environ.get(
            "CONTROL_ACTIONS_SIGNING_SECRET", ""
        ).strip().encode()
        self.http = http or httpx.Client(timeout=15)

    def call(self, method: str, path: str, user: str, body: bytes = b"",
             params: dict | None = None) -> tuple[int, object]:
        headers = signing.sign(self.secret, method, path, user, body)
        if body:
            headers["Content-Type"] = "application/json"
        resp = self.http.request(method, f"{self.base_url}{path}", content=body or None,
                                 headers=headers, params=params)
        try:
            return resp.status_code, resp.json()
        except ValueError:
            return resp.status_code, {"detail": resp.text[:300]}


def _client(request: Request) -> ActionsClient:
    return request.app.state.actions_client


def _unavailable(exc: Exception) -> JSONResponse:
    return JSONResponse(
        {"audit_id": None, "status": "error",
         "detail": f"action service unavailable: {type(exc).__name__}"},
        status_code=502,
    )


router = APIRouter()


@router.get("/api/actions/catalog")
def catalog(request: Request):
    sess = require_session(request)
    try:
        status, data = _client(request).call("GET", "/v1/catalog", sess["e"])
    except (httpx.HTTPError, signing.SignatureError) as exc:
        return _unavailable(exc)
    if status != 200 or not isinstance(data, dict):
        return JSONResponse(data if isinstance(data, dict) else {"detail": "bad response"},
                            status_code=502 if status < 400 else status)
    apps = dict(data.get("apps") or {})
    board = request.app.state.dashboard
    listing = board.apps()
    for app in listing.get("apps") or []:
        name = app.get("name")
        if name and name not in apps:
            apps[name] = {"actions": [], "revisions": [], "autosync": None, "protected": True}
    return {"apps": dict(sorted(apps.items())), "source": listing.get("source")}


@router.post("/api/actions/{app_name}/{action}")
async def run_action(request: Request, app_name: str, action: str):
    sess = require_session(request)
    require_csrf(request, sess)
    if not NAME.match(app_name) or action not in ACTIONS:
        return JSONResponse({"audit_id": None, "status": "error",
                             "detail": "unknown app or action"}, status_code=400)
    raw = await request.body()
    try:
        params = json.loads(raw or b"{}")
        if not isinstance(params, dict):
            raise ValueError
    except ValueError:
        return JSONResponse({"audit_id": None, "status": "error",
                             "detail": "body must be a JSON object"}, status_code=400)
    body: dict = {}
    if params.get("revision_id") is not None:
        if not isinstance(params["revision_id"], int) or isinstance(params["revision_id"], bool):
            return JSONResponse({"audit_id": None, "status": "error",
                                 "detail": "revision_id must be an integer"}, status_code=400)
        body["revision_id"] = params["revision_id"]
    if params.get("reason"):
        body["reason"] = str(params["reason"])[:500]
    try:
        status, data = _client(request).call(
            "POST", f"/v1/actions/{app_name}/{action}", sess["e"],
            json.dumps(body, sort_keys=True).encode(),
        )
    except (httpx.HTTPError, signing.SignatureError) as exc:
        return _unavailable(exc)
    return JSONResponse(data, status_code=status)


@router.get("/api/audit")
def audit(request: Request, limit: int = 50):
    sess = require_session(request)
    limit = max(1, min(limit, 500))
    try:
        status, data = _client(request).call("GET", "/v1/audit", sess["e"],
                                             params={"limit": limit})
    except (httpx.HTTPError, signing.SignatureError) as exc:
        return _unavailable(exc)
    return JSONResponse(data, status_code=status)
