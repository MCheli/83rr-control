"""Secret redaction for everything the network tools return, diff or audit.

Any field whose name looks like a secret (Wi-Fi passphrases, RADIUS secrets,
VPN keys and pre-shared keys, passwords, tokens, API keys) is replaced with
"[redacted]", wherever it sits, and so is any string value that looks like key
material (a PEM block). Null fields and empty containers are dropped to keep
answers small.
"""

from __future__ import annotations

import re
from typing import Any

REDACTED = "[redacted]"

# Field names that hold secrets, matched against the whole key with separators
# removed: "passphrase", "presharedKeys", "x_passphrase", "radiusSecret",
# "privateKey", "apiKey", "wireguardPsk", "authToken"...
_SECRET_KEY = re.compile(  # gitleaks:allow (a pattern of field names, no secret)
    r"(pass(word|phrase|wd)|pass$|secret|psk|presharedkey|privatekey|publickey|apikey|token|"
    r"credential|(^|[a-z])key$|keys$|^key|certificate|x509|sharedsecret|otp)",
    re.IGNORECASE,
)
# Keys that match the pattern above but carry no secret.
_NOT_SECRET = {"keepalive", "monkey", "turnkey"}
_PEM = re.compile(r"-----BEGIN [A-Z ]+-----")


def is_secret_key(key: str) -> bool:
    k = re.sub(r"[^a-z0-9]", "", str(key).lower())
    if k in _NOT_SECRET:
        return False
    return bool(_SECRET_KEY.search(k))


def redact(value: Any) -> Any:
    """A copy of `value` with secrets replaced and nulls / empty containers dropped."""
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if is_secret_key(k) and v not in (None, "", [], {}):
                out[k] = REDACTED
                continue
            r = redact(v)
            if r is None or r == [] or r == {}:
                continue
            out[k] = r
        return out
    if isinstance(value, list):
        return [redact(v) for v in value]
    if isinstance(value, str) and _PEM.search(value):
        return REDACTED
    return value
