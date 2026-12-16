"""Preview -> confirm -> apply, shared by the UniFi and Cloudflare changes.

A preview returns a readable before/after diff and a one-time confirm token. The
token is bound to the caller, the provider, the exact request (method, path,
query, body, override flags) and a hash of the object's current state; it lasts
10 minutes and is spent on first use, even if the apply then fails. Apply
re-reads the object, refuses if anything changed since the preview, runs the
guards again on fresh data, then sends the request.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from ..errors import PublicError
from .redact import REDACTED, is_secret_key

TOKEN_TTL = 600
# Fields an API manages itself; left out of diffs.
READ_ONLY_FIELDS = {"id", "metadata", "index", "created_on", "modified_on", "meta",
                    "zone_id", "zone_name", "proxiable", "locked"}
# Changing fields that don't change the object (left out of the state hash).
VOLATILE_FIELDS = {"uptimeSec", "lastHeartbeatAt", "nextHeartbeatAt", "connectedAt", "state",
                   "statistics", "modified_on"}


class ChangeError(PublicError):
    """A preview or apply that was refused; the message says why."""


def canonical(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str)


def _strip_volatile(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {k: _strip_volatile(v) for k, v in obj.items() if k not in VOLATILE_FIELDS}
    if isinstance(obj, list):
        return [_strip_volatile(v) for v in obj]
    return obj


def state_hash(obj: Any) -> str:
    return hashlib.sha256(canonical(_strip_volatile(obj)).encode()).hexdigest()


def _flatten(obj: Any, prefix: str = "") -> dict[str, Any]:
    out: dict[str, Any] = {}
    if isinstance(obj, dict) and obj:
        for k, v in obj.items():
            out.update(_flatten(v, f"{prefix}.{k}" if prefix else str(k)))
    elif isinstance(obj, list) and obj:
        for i, v in enumerate(obj):
            out.update(_flatten(v, f"{prefix}[{i}]"))
    else:
        out[prefix or "(value)"] = obj
    return out


def _secret_path(path: str) -> bool:
    return any(is_secret_key(part.split("[")[0]) for part in path.split("."))


def _show(path: str, value: Any) -> str:
    if _secret_path(path):
        return REDACTED
    return json.dumps(value, default=str)


def _top(key: str) -> str:
    return key.split(".")[0].split("[")[0]


def diff_lines(before: Any, after: Any) -> list[str]:
    """Human-readable before/after; secrets are shown only as changed / unchanged."""
    b = {k: v for k, v in (_flatten(before) if before else {}).items()
         if _top(k) not in READ_ONLY_FIELDS}
    a = {k: v for k, v in (_flatten(after) if after else {}).items()
         if _top(k) not in READ_ONLY_FIELDS}
    lines = []
    for k in sorted(set(b) | set(a)):
        if k in b and k in a:
            if b[k] != a[k]:
                note = " (changed)" if _secret_path(k) else ""
                lines.append(f"~ {k}: {_show(k, b[k])} -> {_show(k, a[k])}{note}")
        elif k in a:
            lines.append(f"+ {k}: {_show(k, a[k])}")
        else:
            lines.append(f"- {k}: {_show(k, b[k])}")
    return lines or ["(no field changes)"]


@dataclass
class Pending:
    provider: str
    caller: str
    binding: str
    state: str
    expires: float
    summary: str
    request: Any
    extra: dict = field(default_factory=dict)


class TokenStore:
    """One-time confirm tokens, kept in memory (one replica; a restart voids them)."""

    def __init__(self, clock=time.time) -> None:
        self.clock = clock
        self._lock = threading.Lock()
        self._pending: dict[str, Pending] = {}

    def issue(self, pending: Pending) -> str:
        token = f"{pending.provider[0]}c_" + secrets.token_urlsafe(24)  # uc_ / cc_
        now = self.clock()
        with self._lock:
            self._pending = {t: p for t, p in self._pending.items() if p.expires > now}
            self._pending[token] = pending
        return token

    def take(self, provider: str, caller: str, token: str) -> Pending:
        """Spend a token: it can't be used again, whatever happens next."""
        with self._lock:
            pending = self._pending.pop(str(token or ""), None)
        if pending is None or pending.provider != provider:
            raise ChangeError(f"unknown or already used confirm token; run the {provider} "
                              "preview again")
        if self.clock() > pending.expires:
            raise ChangeError("the confirm token expired (10 minutes); run the preview again")
        if pending.caller != caller:
            raise ChangeError("this confirm token was issued to someone else")
        return pending


def binding(*parts: Any) -> str:
    return hashlib.sha256(canonical(list(parts)).encode()).hexdigest()
