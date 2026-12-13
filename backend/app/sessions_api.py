"""The Sessions section: Claude Code sessions on the Mac mini, read from session-dispatch.

session-dispatch (MCheli/session-dispatch, the Session dispatch connector) watches the Mac mini's
session bus and runs the permission check; its status JSON API listens in-cluster on port 8001
(Service session-dispatch-status, NetworkPolicy: only these pods and the edge). This module proxies
it, and unlike the rest of the read API every route here needs the signed-in owner, because session
prompts, reports and logs are private:

    GET  /api/sessions                 overview: polled bus answers, verdicts, recent calls, checks,
                                       plus `areas` and `problems` (the banners, session_checks.py)
    GET  /api/sessions/{name}          one session: status, detail (prompt, report, git), logs
    POST /api/sessions/checks/run      start the permission check now (X-CSRF-Token)
    POST /api/sessions/refresh         re-poll the Mac mini now (X-CSRF-Token)

Signed out, each answers 401 and nothing is fetched. session-dispatch already masks credentials;
`mask()` runs again over every string it returns (defence in depth).

Configuration: CONTROL_SESSIONS_URL (default the Service's in-cluster URL).
"""

import os
import re
from typing import Any

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from . import session_checks
from .auth import require_csrf, require_session

DEFAULT_URL = "http://session-dispatch-status.session-dispatch.svc.cluster.local:8001"
SESSION_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
STATE_TIMEOUT = 10.0
# One session's detail is three calls to the Mac mini over ssh on the other side.
DETAIL_TIMEOUT = 45.0


class SessionsClient:
    def __init__(self, base_url: str | None = None, http: httpx.Client | None = None) -> None:
        self.base_url = (base_url or os.environ.get("CONTROL_SESSIONS_URL", DEFAULT_URL)).rstrip(
            "/"
        )
        self.http = http or httpx.Client(timeout=STATE_TIMEOUT)

    def call(
        self, method: str, path: str, *, params: dict | None = None, timeout: float = STATE_TIMEOUT
    ) -> tuple[int, Any]:
        # session-dispatch refuses a POST without this header (a cross-site form can't send it).
        headers = {"Accept": "application/json"}
        if method == "POST":
            headers["X-Status-Page"] = "1"
        resp = self.http.request(
            method, f"{self.base_url}{path}", params=params, headers=headers, timeout=timeout
        )
        try:
            return resp.status_code, resp.json()
        except ValueError:
            return resp.status_code, {"detail": resp.text[:300]}


# ---- masking ---------------------------------------------------------------
# gitleaks:allow (patterns that find credentials; none is a credential)
_TOKENS = [
    re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})"),
    re.compile(r"\bsk-(?:ant-)?[A-Za-z0-9_\-]{20,}"),
    re.compile(r"\bxox[abposr]-[A-Za-z0-9\-]{10,}"),
    re.compile(r"\bops_[A-Za-z0-9_\-]{20,}"),
    re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_\-]{30,}"),
    re.compile(r"\bglpat-[A-Za-z0-9_\-]{20,}"),
    re.compile(r"\bnpm_[A-Za-z0-9]{30,}"),
    re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)"),
    re.compile(r"(?i)\b[a-z][a-z0-9+.\-]*://[^\s:/@]+:([^\s@/]{3,})@"),  # user:password@ in URLs
]
_AUTH_HEADER = re.compile(
    r"(?i)\b(authorization\s*[:=]\s*)?(bearer|basic|token)\s+[A-Za-z0-9._~+/=\-]{16,}"
)
_ASSIGNED = re.compile(
    r"(?i)\b([A-Z0-9_\-]*(?:token|secret|password|passwd|pwd|api[_-]?key|private[_-]?key|"
    r"credential|client[_-]?secret|session[_-]?key|access[_-]?key)s?[A-Z0-9_\-]*)"
    r"(\"?\s*[=:]\s*)([\"']?)([^\s\"',;]{8,})"
)
MASK = "[masked]"


def _url_password(m: re.Match) -> str:
    return m.group(0).replace(m.group(1), MASK)


def mask_text(text: str) -> str:
    """Hide anything that looks like a credential in one string."""
    for pat in _TOKENS[:-1]:
        text = pat.sub(MASK, text)
    text = _TOKENS[-1].sub(_url_password, text)
    text = _AUTH_HEADER.sub(lambda m: (m.group(1) or "") + m.group(2) + " " + MASK, text)
    return _ASSIGNED.sub(lambda m: m.group(1) + m.group(2) + m.group(3) + MASK, text)


def mask(obj: Any) -> Any:
    """mask_text over every string value (keys stay as they are) in a JSON-shaped value."""
    if isinstance(obj, str):
        return mask_text(obj)
    if isinstance(obj, dict):
        return {k: mask(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [mask(v) for v in obj]
    return obj


# ---- routes ----------------------------------------------------------------


def _client(request: Request) -> SessionsClient:
    return request.app.state.sessions_client


def _answer(status: int, data: Any) -> JSONResponse:
    body = mask(data) if isinstance(data, (dict, list)) else {"detail": "bad response"}
    if status >= 500:
        status = 502
    return JSONResponse(body, status_code=status, headers={"Cache-Control": "no-store"})


def _unavailable(exc: Exception) -> JSONResponse:
    return JSONResponse(
        {"detail": f"session-dispatch unavailable: {type(exc).__name__}", "available": False},
        status_code=502,
        headers={"Cache-Control": "no-store"},
    )


router = APIRouter()


@router.get("/api/sessions")
def overview(request: Request):
    require_session(request)
    try:
        # view=1 tells session-dispatch someone is watching, so it polls the Mac mini faster.
        status, data = _client(request).call("GET", "/api/state", params={"view": "1"})
    except httpx.HTTPError as exc:
        return _unavailable(exc)
    if status == 200 and isinstance(data, dict):
        # The banners, from the same rules as the MCP connector's control_issues.
        data = {**data, "areas": session_checks.areas(data),
                "problems": session_checks.problems(data)}
    return _answer(status, data)


@router.post("/api/sessions/checks/run")
def run_check(request: Request):
    sess = require_session(request)
    require_csrf(request, sess)
    try:
        status, data = _client(request).call("POST", "/api/canary")
    except httpx.HTTPError as exc:
        return _unavailable(exc)
    return _answer(status, data)


@router.post("/api/sessions/refresh")
def refresh(request: Request):
    sess = require_session(request)
    require_csrf(request, sess)
    try:
        status, data = _client(request).call("POST", "/api/refresh", timeout=DETAIL_TIMEOUT)
    except httpx.HTTPError as exc:
        return _unavailable(exc)
    return _answer(status, data)


@router.get("/api/sessions/{name}")
def session_detail(request: Request, name: str):
    require_session(request)
    if not SESSION_NAME.match(name):
        return JSONResponse({"detail": "bad session name"}, status_code=400)
    try:
        status, data = _client(request).call("GET", f"/api/session/{name}", timeout=DETAIL_TIMEOUT)
    except httpx.HTTPError as exc:
        return _unavailable(exc)
    return _answer(status, data)


def register(app, client: SessionsClient | None = None) -> None:
    app.state.sessions_client = client or SessionsClient()
    app.include_router(router)
