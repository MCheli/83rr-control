"""HMAC request signing between the control-page backend and the action service.

The same file lives in backend/app/signing.py (the signer) and
actions/app/signing.py (the verifier); keep them identical.

A request carries four headers:

    X-Control-User       the signed-in user's email (the only identity the action service trusts)
    X-Control-Timestamp  unix seconds
    X-Control-Nonce      random, single use
    X-Control-Signature  hex HMAC-SHA256(secret, canonical string)

The canonical string binds the user, the method and path (so the app and the
verb), the body (so the parameters and reason), the time and the nonce:

    83rr-control-v1\n<ts>\n<nonce>\n<METHOD>\n<path>\n<user>\n<sha256 hex of body>
"""

import hashlib
import hmac
import secrets
import time

VERSION = "83rr-control-v1"
MAX_SKEW = 60  # seconds either side
H_USER = "X-Control-User"
H_TS = "X-Control-Timestamp"
H_NONCE = "X-Control-Nonce"
H_SIG = "X-Control-Signature"


class SignatureError(Exception):
    pass


def canonical(ts: str, nonce: str, method: str, path: str, user: str, body: bytes) -> bytes:
    return "\n".join(
        [VERSION, ts, nonce, method.upper(), path, user, hashlib.sha256(body).hexdigest()]
    ).encode()


def sign(secret: bytes, method: str, path: str, user: str, body: bytes = b"",
         now: float | None = None, nonce: str | None = None) -> dict[str, str]:
    if not secret:
        raise SignatureError("no signing secret configured")
    ts = str(int(time.time() if now is None else now))
    nonce = nonce or secrets.token_hex(16)
    mac = hmac.new(secret, canonical(ts, nonce, method, path, user, body), hashlib.sha256)
    return {H_USER: user, H_TS: ts, H_NONCE: nonce, H_SIG: mac.hexdigest()}


def verify(secret: bytes, method: str, path: str, headers, body: bytes = b"",
           now: float | None = None) -> tuple[str, str]:
    """Check a request's signature and freshness. Returns (user, nonce).

    The caller must still reject a nonce it has seen before (replay)."""
    if not secret:
        raise SignatureError("no signing secret configured")
    user = headers.get(H_USER) or ""
    ts = headers.get(H_TS) or ""
    nonce = headers.get(H_NONCE) or ""
    sig = headers.get(H_SIG) or ""
    if not (user and ts and nonce and sig):
        raise SignatureError("unsigned request")
    if len(nonce) < 16 or len(nonce) > 64:
        raise SignatureError("bad nonce")
    try:
        ts_val = int(ts)
    except ValueError as exc:
        raise SignatureError("bad timestamp") from exc
    current = time.time() if now is None else now
    if abs(current - ts_val) > MAX_SKEW:
        raise SignatureError("timestamp outside the replay window")
    expected = hmac.new(secret, canonical(ts, nonce, method, path, user, body), hashlib.sha256)
    if not hmac.compare_digest(expected.hexdigest(), sig):
        raise SignatureError("bad signature")
    return user, nonce
