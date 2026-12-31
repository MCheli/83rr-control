"""lock.ops.markcheli.com: the page for the time-locked folders (timelock/ in this repo).

The same backend serves it, picked by the Host header. On the lock host only the lock page,
its API and its sign-in handoff answer; everything else redirects to /lock. The page talks to
the timelock service in-cluster only, each request HMAC-signed with the signed-in email
(the same scheme as control-actions, its own secret and version string).

Sign-in handoff (no change in the Google console: Google only knows server.ops's callback):

    lock.ops "Sign in"  ->  https://server.ops.markcheli.com/handoff/lock
        (signed out there: the usual Google sign-in first, then back to /handoff/lock)
    server.ops issues a single-use token, valid 60 s, bound to the lock host
        ->  https://lock.ops.markcheli.com/auth/lock/handoff?t=<token>
    lock.ops checks it (purpose, audience, expiry, allowlist, not used before) and sets its
    own host-only cookie lk_session (HttpOnly, Secure, SameSite=Lax, 7 days)

    GET  /api/lock/me         sign-in state + CSRF token for the lock page
    GET  /api/lock/status     the service's status (state, when it opens, settings, events count)
    GET  /api/lock/events     history: times and kinds only
    POST /api/lock/start      {"confirm": true}  (X-CSRF-Token); the service checks the time itself
    POST /api/lock/end        End now               (X-CSRF-Token)
    POST /api/lock/settings   {"period_s", "session_s"} (X-CSRF-Token) from the next session on
    POST /api/lock/recovery/reveal   setting up only: the optional recovery key, until confirmed
    POST /api/lock/recovery/confirm  "I wrote it down": never shown again
    POST /auth/lock/logout

Configuration: CONTROL_LOCK_HOST (default lock.ops.markcheli.com), TIMELOCK_URL (default the
Service's in-cluster URL), TIMELOCK_SIGNING_SECRET (Secret timelock-signing).
"""

import hashlib
import hmac
import html
import json
import os
import secrets
import threading
import time
from urllib.parse import quote

import httpx
from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from .auth import AuthSettings, current_session, seal, unseal

LOCK_COOKIE = "lk_session"
HANDOFF_TTL = 60
LOCK_SESSION_TTL = 7 * 24 * 3600
SIG_VERSION = "83rr-timelock-v1"
DEFAULT_URL = "http://timelock.timelock.svc.cluster.local:8080"
SERVER_HOST_DEFAULT = "server.ops.markcheli.com"

# What the lock host serves; everything else there redirects to the page.
_LOCK_PREFIXES = ("/api/lock/", "/auth/lock/", "/_nuxt/")
_LOCK_EXACT = {"/lock", "/lock/", "/healthz", "/favicon.ico", "/lock-icon.svg"}


def lock_host() -> str:
    return os.environ.get("CONTROL_LOCK_HOST", "lock.ops.markcheli.com").strip().lower()


def server_host() -> str:
    return os.environ.get("CONTROL_SERVER_HOST", SERVER_HOST_DEFAULT).strip().lower()


def request_host(request: Request) -> str:
    return (request.headers.get("host") or "").split(":")[0].strip().lower()


def on_lock_host(request: Request) -> bool:
    return request_host(request) == lock_host()


# ---- signing (Go side: timelock/api.go; shared vector in tests) -------------

def canonical(ts: str, nonce: str, method: str, path: str, user: str, body: bytes) -> bytes:
    return "\n".join([SIG_VERSION, ts, nonce, method.upper(), path, user,
                      hashlib.sha256(body).hexdigest()]).encode()


def sign(secret: bytes, method: str, path: str, user: str, body: bytes = b"",
         now: float | None = None, nonce: str | None = None) -> dict[str, str]:
    if len(secret) < 32:
        raise ValueError("no timelock signing secret configured")
    ts = str(int(time.time() if now is None else now))
    nonce = nonce or secrets.token_hex(16)
    mac = hmac.new(secret, canonical(ts, nonce, method, path, user, body), hashlib.sha256)
    return {"X-Timelock-User": user, "X-Timelock-Timestamp": ts, "X-Timelock-Nonce": nonce,
            "X-Timelock-Signature": mac.hexdigest()}


class TimelockClient:
    def __init__(self, base_url: str | None = None, secret: bytes | None = None,
                 http: httpx.Client | None = None) -> None:
        self.base_url = (base_url or os.environ.get("TIMELOCK_URL", DEFAULT_URL)).rstrip("/")
        self.secret = secret if secret is not None else os.environ.get(
            "TIMELOCK_SIGNING_SECRET", "").strip().encode()
        # A start re-keys two vaults (scrypt) and asks drand: allow it time.
        self.http = http or httpx.Client(timeout=httpx.Timeout(10, read=150))

    def call(self, method: str, path: str, user: str, body: bytes = b"") -> tuple[int, object]:
        headers = sign(self.secret, method, path, user, body)
        if body:
            headers["Content-Type"] = "application/json"
        resp = self.http.request(method, f"{self.base_url}{path}", content=body or None,
                                 headers=headers)
        try:
            return resp.status_code, resp.json()
        except ValueError:
            return resp.status_code, {"error": "bad response from the lock service"}


# ---- single-use handoff tokens ---------------------------------------------

class UsedTokens:
    """Token ids already redeemed, kept until they would have expired anyway."""

    def __init__(self) -> None:
        self._seen: dict[str, float] = {}
        self._lock = threading.Lock()

    def claim(self, jti: str, expires: float) -> bool:
        now = time.time()
        with self._lock:
            for k in [k for k, x in self._seen.items() if x < now]:
                del self._seen[k]
            if jti in self._seen:
                return False
            self._seen[jti] = expires
            return True


def lock_session(request: Request) -> dict | None:
    cfg: AuthSettings = request.app.state.auth_settings
    if not cfg.configured or not on_lock_host(request):
        return None
    sess = unseal(cfg.session_secret, "lock-session", request.cookies.get(LOCK_COOKIE))
    if not sess or not cfg.email_allowed(sess.get("e")) or sess.get("h") != lock_host():
        return None
    return sess


def require_lock_session(request: Request, csrf: bool = False) -> dict:
    sess = lock_session(request)
    if sess is None:
        raise HTTPException(status_code=401, detail="sign in required")
    if csrf:
        sent = request.headers.get("X-CSRF-Token") or ""
        if not sent or not hmac.compare_digest(sent, str(sess.get("c", ""))):
            raise HTTPException(status_code=403, detail="missing or wrong CSRF token")
    return sess


def sign_in_url() -> str:
    return f"https://{server_host()}/handoff/lock"


def _page(status: int, text: str) -> HTMLResponse:
    again = html.escape(sign_in_url())
    return HTMLResponse(
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        "<title>Lock: sign-in</title>"
        "<style>body{font:16px/1.5 system-ui,sans-serif;max-width:32rem;margin:3rem auto;"
        "padding:0 16px;color:#1c1c1e;background:#fff}"
        "@media (prefers-color-scheme:dark){body{color:#f2f2f7;background:#111}}"
        "a{display:inline-block;margin:.5rem .75rem 0 0;padding:.6rem 1rem;border-radius:.5rem;"
        "border:1px solid #8e8e93;color:inherit;text-decoration:none}"
        "a.primary{background:#0a84ff;border-color:#0a84ff;color:#fff}</style></head>"
        f"<body><h1>Sign-in</h1><p>{html.escape(text)}</p>"
        f'<p><a class="primary" href="{again}">Try again</a><a href="/lock">Back</a></p>'
        "</body></html>",
        status_code=status, headers={"Referrer-Policy": "no-referrer", "Cache-Control": "no-store"},
    )


router = APIRouter()


@router.get("/handoff/lock")
def handoff_start(request: Request):
    """On server.ops: turn its session into a one-time token for the lock host."""
    if on_lock_host(request):
        return RedirectResponse("/lock", status_code=302)
    cfg: AuthSettings = request.app.state.auth_settings
    if not cfg.configured:
        return _page(503, "Sign-in is not configured on this server.")
    sess = current_session(request)
    if sess is None:
        return RedirectResponse("/auth/login?next=" + quote("/handoff/lock"), status_code=302)
    now = time.time()
    token = seal(cfg.session_secret, "lock-handoff",
                 {"e": sess["e"], "a": lock_host(), "j": secrets.token_urlsafe(16),
                  "x": now + HANDOFF_TTL})
    resp = RedirectResponse(f"https://{lock_host()}/auth/lock/handoff?t={quote(token)}",
                            status_code=302)
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["Referrer-Policy"] = "no-referrer"
    return resp


@router.get("/auth/lock/handoff")
def handoff_finish(request: Request, t: str = ""):
    if not on_lock_host(request):
        return JSONResponse({"detail": "not found"}, status_code=404)
    cfg: AuthSettings = request.app.state.auth_settings
    if not cfg.configured:
        return _page(503, "Sign-in is not configured on this server.")
    payload = unseal(cfg.session_secret, "lock-handoff", t)
    if not payload or payload.get("a") != lock_host():
        return _page(400, "The sign-in link expired or is not valid; please sign in again.")
    if not cfg.email_allowed(payload.get("e")):
        return _page(403, "This account is not allowed here.")
    if not request.app.state.lock_used_tokens.claim(str(payload.get("j", "")),
                                                     float(payload.get("x", 0))):
        return _page(400, "This sign-in link was already used; please sign in again.")
    now = time.time()
    sess = {"e": str(payload["e"]).lower(), "c": secrets.token_urlsafe(32), "i": int(now),
            "h": lock_host(), "x": now + LOCK_SESSION_TTL}
    resp = RedirectResponse("/lock", status_code=302)
    resp.set_cookie(LOCK_COOKIE, seal(cfg.session_secret, "lock-session", sess),
                    max_age=LOCK_SESSION_TTL, expires=LOCK_SESSION_TTL, path="/", httponly=True,
                    secure=cfg.cookie_secure, samesite="lax")
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["Referrer-Policy"] = "no-referrer"
    return resp


@router.post("/auth/lock/logout")
def lock_logout(request: Request):
    if lock_session(request) is not None:
        require_lock_session(request, csrf=True)
    resp = JSONResponse({"signed_in": False})
    resp.delete_cookie(LOCK_COOKIE, path="/")
    return resp


@router.get("/api/lock/me")
def lock_me(request: Request, response: Response) -> dict:
    response.headers["Cache-Control"] = "no-store"
    cfg: AuthSettings = request.app.state.auth_settings
    sess = lock_session(request)
    if sess is None:
        return {"signed_in": False, "email": None, "csrf_token": None,
                "sign_in_url": sign_in_url(), "configured": cfg.configured}
    return {"signed_in": True, "email": sess["e"], "csrf_token": sess["c"],
            "sign_in_url": sign_in_url(), "configured": True}


def _proxy(request: Request, method: str, path: str, user: str, body: bytes = b""):
    client: TimelockClient = request.app.state.timelock_client
    try:
        status, data = client.call(method, path, user, body)
    except (httpx.HTTPError, ValueError) as exc:
        return JSONResponse({"error": f"lock service unavailable ({type(exc).__name__})"},
                            status_code=502, headers={"Cache-Control": "no-store"})
    return JSONResponse(data, status_code=status, headers={"Cache-Control": "no-store"})


@router.get("/api/lock/status")
def lock_status(request: Request):
    sess = require_lock_session(request)
    return _proxy(request, "GET", "/v1/status", sess["e"])


@router.get("/api/lock/events")
def lock_events(request: Request):
    sess = require_lock_session(request)
    return _proxy(request, "GET", "/v1/events", sess["e"])


@router.post("/api/lock/start")
async def lock_start(request: Request):
    sess = require_lock_session(request, csrf=True)
    try:
        params = json.loads(await request.body() or b"{}")
    except ValueError:
        params = {}
    if not isinstance(params, dict) or params.get("confirm") is not True:
        return JSONResponse({"error": "confirm must be true"}, status_code=400)
    return _proxy(request, "POST", "/v1/session/start", sess["e"], b'{"confirm":true}')


@router.post("/api/lock/end")
def lock_end(request: Request):
    sess = require_lock_session(request, csrf=True)
    return _proxy(request, "POST", "/v1/session/end", sess["e"])


@router.post("/api/lock/recovery/reveal")
def lock_recovery_reveal(request: Request):
    """Setting up only: the recovery key block, once, never cached or logged."""
    sess = require_lock_session(request, csrf=True)
    return _proxy(request, "POST", "/v1/recovery/reveal", sess["e"])


@router.post("/api/lock/recovery/confirm")
def lock_recovery_confirm(request: Request):
    sess = require_lock_session(request, csrf=True)
    return _proxy(request, "POST", "/v1/recovery/confirm", sess["e"])


@router.post("/api/lock/settings")
async def lock_settings(request: Request):
    sess = require_lock_session(request, csrf=True)
    try:
        params = json.loads(await request.body() or b"{}")
        period, session = int(params["period_s"]), int(params["session_s"])
    except (ValueError, KeyError, TypeError):
        return JSONResponse({"error": "period_s and session_s must be whole seconds"},
                            status_code=400)
    body = json.dumps({"period_s": period, "session_s": session}, separators=(",", ":")).encode()
    return _proxy(request, "PUT", "/v1/settings", sess["e"], body)


def register(app: FastAPI, client: TimelockClient | None = None) -> None:
    app.state.timelock_client = client or TimelockClient()
    app.state.lock_used_tokens = UsedTokens()
    app.include_router(router)

    @app.middleware("http")
    async def lock_host_only(request: Request, call_next):
        path = request.url.path
        if on_lock_host(request):
            allowed = path in _LOCK_EXACT or path.startswith(_LOCK_PREFIXES)
            if not allowed:
                if request.method in ("GET", "HEAD"):
                    return RedirectResponse("/lock", status_code=302)
                return JSONResponse({"detail": "not found"}, status_code=404)
            resp = await call_next(request)
            resp.headers.setdefault("X-Frame-Options", "DENY")
            resp.headers.setdefault("Referrer-Policy", "no-referrer")
            resp.headers.setdefault("X-Content-Type-Options", "nosniff")
            return resp
        # The lock page and its API exist only on the lock host.
        if path.startswith(("/api/lock/", "/auth/lock/")):
            return JSONResponse({"detail": "not found"}, status_code=404)
        if path in ("/lock", "/lock/"):
            return RedirectResponse(f"https://{lock_host()}/lock", status_code=302)
        return await call_next(request)
