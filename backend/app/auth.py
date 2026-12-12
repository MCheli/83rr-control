"""Google sign-in for the actions, limited to Mark's own address.

OAuth 2.0 / OpenID Connect authorization-code flow with PKCE (S256), `state`
and `nonce`. The ID token from Google's token endpoint is verified: RS256
signature against Google's published keys, issuer, audience (our client id),
expiry, `email_verified`, the nonce, and the email against the allowlist.

The session is a signed cookie (HMAC-SHA256, CONTROL_SESSION_SECRET):
HttpOnly, Secure, SameSite=Lax, Path=/, host-only, persistent (Max-Age) for
30 days and sliding: /api/me, which the page loads on every open and polls
every minute, re-issues it with a fresh 30 days once it is a day old, up to 90
days after the Google sign-in. A persistent cookie is what keeps an iPhone
(Safari or a home-screen web app, which has its own cookie jar) signed in
after the app is closed. The allowlist is re-checked on every request. It
carries a random CSRF token (kept across renewals) that every POST must send
back in X-CSRF-Token. Read-only endpoints don't look at the session at all;
/api/actions/* and /api/audit (actions_api.py) require it.

Sign-in is a same-window top-level navigation (<a href="/auth/login">, no
popup), and state, nonce and the PKCE verifier travel in the signed cp_oauth
cookie, so the round trip through Google comes back to the window (or iOS
web app) that started it.

Configuration (Secret control-page-auth): CONTROL_GOOGLE_CLIENT_ID,
CONTROL_GOOGLE_CLIENT_SECRET, CONTROL_ALLOWED_EMAILS, CONTROL_SESSION_SECRET;
CONTROL_OAUTH_REDIRECT_URI defaults to https://server.ops.markcheli.com/auth/callback.

The MCP connector's sign-ins (mcp_server.py, https://control.markcheli.com)
return to the same /auth/callback route; mcp_oauth handles those first.
"""

import base64
import hashlib
import hmac
import html
import json
import logging
import os
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlencode, urlsplit

import httpx
import jwt
from fastapi import APIRouter, FastAPI, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

from .vendor.mcp_oauth import handle_google_callback_if_mcp

log = logging.getLogger(__name__)

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_JWKS_URL = "https://www.googleapis.com/oauth2/v3/certs"
GOOGLE_ISSUERS = ("https://accounts.google.com", "accounts.google.com")
SESSION_COOKIE = "cp_session"
OAUTH_COOKIE = "cp_oauth"
OAUTH_TTL = 600
DAY = 24 * 3600


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


@dataclass(frozen=True)
class AuthSettings:
    client_id: str = field(default_factory=lambda: _env("CONTROL_GOOGLE_CLIENT_ID"))
    client_secret: str = field(default_factory=lambda: _env("CONTROL_GOOGLE_CLIENT_SECRET"))
    allowed_emails: tuple[str, ...] = field(
        default_factory=lambda: tuple(
            e.strip().lower() for e in _env("CONTROL_ALLOWED_EMAILS").split(",") if e.strip()
        )
    )
    session_secret: bytes = field(default_factory=lambda: _env("CONTROL_SESSION_SECRET").encode())
    redirect_uri: str = field(
        default_factory=lambda: _env(
            "CONTROL_OAUTH_REDIRECT_URI", "https://server.ops.markcheli.com/auth/callback"
        )
    )
    session_ttl: int = field(
        default_factory=lambda: int(_env("CONTROL_SESSION_TTL", str(30 * DAY)))
    )
    # Renew once the cookie is this old; never past session_max_age after sign-in.
    session_renew_after: int = field(
        default_factory=lambda: int(_env("CONTROL_SESSION_RENEW_AFTER", str(DAY)))
    )
    session_max_age: int = field(
        default_factory=lambda: int(_env("CONTROL_SESSION_MAX_AGE", str(90 * DAY)))
    )
    cookie_secure: bool = field(
        default_factory=lambda: _env("CONTROL_COOKIE_SECURE", "true").lower() != "false"
    )

    @property
    def configured(self) -> bool:
        return bool(
            self.client_id and self.client_secret and self.allowed_emails
            and len(self.session_secret) >= 32
        )

    def email_allowed(self, email: str | None) -> bool:
        return bool(email) and email.lower() in self.allowed_emails


# ---- signed cookies -------------------------------------------------------

def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def seal(secret: bytes, purpose: str, payload: dict) -> str:
    body = _b64(json.dumps({**payload, "_p": purpose}, separators=(",", ":")).encode())
    mac = hmac.new(secret, f"{purpose}.{body}".encode(), hashlib.sha256).digest()
    return f"{body}.{_b64(mac)}"


def unseal(secret: bytes, purpose: str, token: str | None, now: float | None = None) -> dict | None:
    """The payload if the token is ours, for this purpose and not expired; else None."""
    if not token or not secret or token.count(".") != 1:
        return None
    body, mac = token.split(".")
    expected = hmac.new(secret, f"{purpose}.{body}".encode(), hashlib.sha256).digest()
    try:
        if not hmac.compare_digest(expected, _unb64(mac)):
            return None
        payload = json.loads(_unb64(body))
    except (ValueError, TypeError):
        return None
    if not isinstance(payload, dict) or payload.get("_p") != purpose:
        return None
    if float(payload.get("x", 0)) < (time.time() if now is None else now):
        return None
    return payload


def pkce_challenge(verifier: str) -> str:
    return _b64(hashlib.sha256(verifier.encode()).digest())


# ---- Google ---------------------------------------------------------------

class GoogleOIDC:
    """Token exchange and ID-token verification; swapped for a fake in tests."""

    def __init__(self, cfg: AuthSettings, http: httpx.Client | None = None,
                 key_for: Callable[[str], Any] | None = None) -> None:
        self.cfg = cfg
        self.http = http or httpx.Client(timeout=10)
        self._jwks = None
        self.key_for = key_for or self._google_key

    def _google_key(self, token: str):
        if self._jwks is None:
            self._jwks = jwt.PyJWKClient(GOOGLE_JWKS_URL, cache_keys=True, lifespan=3600)
        return self._jwks.get_signing_key_from_jwt(token).key

    def exchange(self, code: str, verifier: str) -> str:
        resp = self.http.post(
            GOOGLE_TOKEN_URL,
            data={
                "code": code,
                "client_id": self.cfg.client_id,
                "client_secret": self.cfg.client_secret,
                "redirect_uri": self.cfg.redirect_uri,
                "grant_type": "authorization_code",
                "code_verifier": verifier,
            },
            headers={"Accept": "application/json"},
        )
        if resp.status_code != 200:
            try:
                err = resp.json().get("error", "")
            except ValueError:
                err = ""
            raise ValueError(f"token exchange failed (HTTP {resp.status_code} {err})".strip())
        token = resp.json().get("id_token")
        if not token:
            raise ValueError("token response has no id_token")
        return token

    def verify(self, token: str, nonce: str) -> dict:
        try:
            claims = jwt.decode(
                token,
                self.key_for(token),
                algorithms=["RS256"],
                audience=self.cfg.client_id,
                issuer=list(GOOGLE_ISSUERS),
                options={"require": ["exp", "iat", "iss", "aud", "sub"]},
                leeway=30,
            )
        except jwt.PyJWTError as exc:
            raise ValueError(f"ID token rejected: {exc}") from exc
        if claims.get("email_verified") is not True:
            raise ValueError("Google says the email is not verified")
        if not hmac.compare_digest(str(claims.get("nonce", "")), nonce):
            raise ValueError("ID token nonce does not match")
        return claims


# ---- sessions -------------------------------------------------------------

def current_session(request: Request) -> dict | None:
    cfg: AuthSettings = request.app.state.auth_settings
    if not cfg.configured:
        return None
    sess = unseal(cfg.session_secret, "session", request.cookies.get(SESSION_COOKIE))
    if not sess or not cfg.email_allowed(sess.get("e")):
        return None
    return sess


def require_session(request: Request) -> dict:
    sess = current_session(request)
    if sess is None:
        raise HTTPException(status_code=401, detail="sign in required")
    return sess


def require_csrf(request: Request, sess: dict) -> None:
    sent = request.headers.get("X-CSRF-Token") or ""
    if not sent or not hmac.compare_digest(sent, str(sess.get("c", ""))):
        raise HTTPException(status_code=403, detail="missing or wrong CSRF token")


def _cookie(resp, cfg: AuthSettings, name: str, value: str, max_age: int, path: str) -> None:
    # Max-Age plus Expires, no Domain (host-only).
    resp.set_cookie(name, value, max_age=max_age, expires=max_age, path=path, httponly=True,
                    secure=cfg.cookie_secure, samesite="lax")


def _set_session(resp, cfg: AuthSettings, sess: dict, now: float) -> dict:
    """Seal `sess` with a fresh expiry (capped at session_max_age after sign-in) into resp."""
    expires = min(now + cfg.session_ttl, float(sess.get("i", now)) + cfg.session_max_age)
    sess = {**sess, "r": int(now), "x": expires}
    _cookie(resp, cfg, SESSION_COOKIE, seal(cfg.session_secret, "session", sess),
            max(int(expires - now), 0), "/")
    return sess


def renew_session(resp, cfg: AuthSettings, sess: dict, now: float | None = None) -> dict:
    """Sliding renewal: re-issue the cookie once it is session_renew_after old."""
    now = time.time() if now is None else now
    issued = float(sess.get("r", sess.get("i", 0)))
    if now - issued < cfg.session_renew_after:
        return sess
    return _set_session(resp, cfg, sess, now)


def safe_next(value: str | None) -> str:
    """`value` if it is a same-origin path to come back to after sign-in, else "/".

    Only printable ASCII without spaces or backslashes (the frontend sends the
    URL-encoded route), a single leading "/", no scheme or host once parsed,
    and nothing under /auth/ (no sign-in loops).
    """
    if not value or len(value) > 1024 or not value.startswith("/") or value.startswith("//"):
        return "/"
    if any(not 0x21 <= ord(ch) <= 0x7E or ch == "\\" for ch in value):
        return "/"
    parts = urlsplit(value)
    if parts.scheme or parts.netloc or not parts.path.startswith("/"):
        return "/"
    if parts.path == "/auth" or parts.path.startswith("/auth/"):
        return "/"
    return value


def _error_page(status: int, text: str, next_path: str = "/") -> HTMLResponse:
    # Plain HTML, no JS: the iOS home-screen app has no browser chrome, so the
    # page itself offers the way back.
    safe = html.escape(text, quote=False)
    back = html.escape(safe_next(next_path))
    again = html.escape("/auth/login?" + urlencode({"next": safe_next(next_path)}))
    return HTMLResponse(
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        "<title>83rr control: sign-in</title>"
        "<style>body{font:16px/1.5 system-ui,sans-serif;max-width:32rem;margin:3rem auto;"
        "padding:0 16px;color:#1c1c1e;background:#fff}"
        "@media (prefers-color-scheme:dark){body{color:#f2f2f7;background:#111}}"
        "a{display:inline-block;margin:.5rem .75rem 0 0;padding:.6rem 1rem;border-radius:.5rem;"
        "border:1px solid #8e8e93;color:inherit;text-decoration:none}"
        "a.primary{background:#0a84ff;border-color:#0a84ff;color:#fff}</style></head>"
        f"<body><h1>Sign-in</h1><p>{safe}</p>"
        f'<p><a class="primary" href="{again}">Try again</a>'
        f'<a href="{back}">Back to the page</a></p></body></html>',
        status_code=status,
    )


router = APIRouter()


@router.get("/auth/login")
def login(request: Request, next: str = "/"):
    cfg: AuthSettings = request.app.state.auth_settings
    next_path = safe_next(next)
    if not cfg.configured:
        return _error_page(503, "Sign-in is not configured on this server.", next_path)
    state, nonce = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(64)
    params = {
        "client_id": cfg.client_id,
        "redirect_uri": cfg.redirect_uri,
        "response_type": "code",
        "scope": "openid email profile",
        "state": state,
        "nonce": nonce,
        "code_challenge": pkce_challenge(verifier),
        "code_challenge_method": "S256",
        "prompt": "select_account",
    }
    if len(cfg.allowed_emails) == 1:
        params["login_hint"] = cfg.allowed_emails[0]
    resp = RedirectResponse(f"{GOOGLE_AUTH_URL}?{urlencode(params)}", status_code=302)
    sealed = seal(cfg.session_secret, "oauth",
                  {"s": state, "v": verifier, "n": nonce, "t": next_path,
                   "x": time.time() + OAUTH_TTL})
    _cookie(resp, cfg, OAUTH_COOKIE, sealed, OAUTH_TTL, "/auth")
    return resp


@router.get("/auth/callback")
async def callback(request: Request, code: str = "", state: str = "", error: str = ""):
    # The MCP connector's Google sign-ins (control.markcheli.com) come back here
    # too; mcp_oauth finishes those and returns None for the page's own login.
    if (resp := await handle_google_callback_if_mcp(request)) is not None:
        return resp
    return await run_in_threadpool(page_callback, request, code, state, error)


def page_callback(request: Request, code: str, state: str, error: str):
    cfg: AuthSettings = request.app.state.auth_settings
    if not cfg.configured:
        return _error_page(503, "Sign-in is not configured on this server.")
    pending = unseal(cfg.session_secret, "oauth", request.cookies.get(OAUTH_COOKIE))
    # Re-checked here too, so only a path that passed safe_next is ever followed.
    next_path = safe_next(str(pending.get("t", "/"))) if pending else "/"
    if error:
        return _error_page(400, f"Google returned an error: {error[:100]}", next_path)
    if not pending or not state or not hmac.compare_digest(state, str(pending.get("s", ""))):
        return _error_page(400, "Sign-in expired or the state did not match; please try again.",
                           next_path)
    if not code:
        return _error_page(400, "No authorization code in the callback.", next_path)
    oidc: GoogleOIDC = request.app.state.oidc
    try:
        claims = oidc.verify(oidc.exchange(code, pending["v"]), pending["n"])
    except (ValueError, httpx.HTTPError) as exc:
        log.warning("sign-in failed: %s", exc)
        # The reason stays in the log; the page gets a fixed message.
        return _error_page(400, "Sign-in failed; please try again.", next_path)
    email = str(claims.get("email", "")).lower()
    if not cfg.email_allowed(email):
        log.warning("sign-in refused for an address not on the allowlist")
        return _error_page(403, "This Google account is not allowed to use 83rr control actions.",
                           next_path)
    now = time.time()
    sess = {
        "e": email,
        "n": str(claims.get("name", ""))[:100],
        "p": str(claims.get("picture", ""))[:500],
        "c": secrets.token_urlsafe(32),
        "i": int(now),
    }
    log.info("signed in: %s", email)
    resp = RedirectResponse(next_path, status_code=302)
    _set_session(resp, cfg, sess, now)
    resp.delete_cookie(OAUTH_COOKIE, path="/auth")
    return resp


@router.post("/auth/logout")
def logout(request: Request):
    sess = current_session(request)
    if sess is not None:
        require_csrf(request, sess)
    resp = JSONResponse({"signed_in": False})
    resp.delete_cookie(SESSION_COOKIE, path="/")
    return resp


@router.get("/api/me")
def me(request: Request, response: Response) -> dict:
    cfg: AuthSettings = request.app.state.auth_settings
    response.headers["Cache-Control"] = "no-store"
    sess = current_session(request)
    if sess is None:
        return {"signed_in": False, "email": None, "name": None, "picture": None,
                "csrf_token": None, "configured": cfg.configured}
    sess = renew_session(response, cfg, sess)
    return {"signed_in": True, "email": sess["e"], "name": sess.get("n") or None,
            "picture": sess.get("p") or None, "csrf_token": sess["c"],
            "expires_at": int(sess["x"]), "configured": True}


def register(app: FastAPI, cfg: AuthSettings | None = None, oidc: GoogleOIDC | None = None,
             actions=None) -> None:
    """Sign-in routes plus the session-protected actions API (actions_api.py)."""
    from . import actions_api

    app.state.auth_settings = cfg or AuthSettings()
    app.state.oidc = oidc or GoogleOIDC(app.state.auth_settings)
    app.state.actions_client = actions or actions_api.ActionsClient()
    app.include_router(router)
    app.include_router(actions_api.router)
