"""Client for the official UniFi Network Integration API on the gateway.

Base https://192.168.1.108/proxy/network/integration, paths /v1/..., header
X-API-KEY. The gateway's certificate is self-signed (CN unifi.local, SANs
unifi.local and localhost, no LAN address), so it is pinned rather than trusted
through a CA: TLS verification stays fully on, but the only trust anchor is the
gateway's own certificate (unifi_gateway.pem, or UNIFI_CA_FILE), and the
hostname checked is unifi.local (sent as SNI). Any other certificate fails the
handshake before an HTTP byte, and so the key, is sent.

Refresh the pin after the gateway renews its certificate:
    openssl s_client -connect 192.168.1.108:443 -servername unifi.local </dev/null \
      | openssl x509 > actions/app/net/unifi_gateway.pem
"""

from __future__ import annotations

import logging
import ssl
import threading
from pathlib import Path
from typing import Any

import httpx

from ..errors import PublicError

log = logging.getLogger(__name__)

PAGE_LIMIT = 200  # the API's maximum page size
MAX_LIST = 2000  # never pull more than this many rows for one answer
DEFAULT_BASE_URL = "https://192.168.1.108/proxy/network/integration"
DEFAULT_CA_FILE = Path(__file__).resolve().parent / "unifi_gateway.pem"
TLS_NAME = "unifi.local"

NOT_CONFIGURED = (
    "UniFi is not configured: the action service has no UNIFI_API_KEY, so it can't reach "
    "the gateway."
)


class UniFiError(PublicError):
    """`public` is the caller's message; TLS and transport detail stay in str(exc) and the log."""


class NotConfigured(UniFiError):
    pass


def pinned_context(ca_file: str | Path) -> ssl.SSLContext:
    """TLS 1.2+, CERT_REQUIRED, hostname checked, with the gateway certificate as the only CA."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)  # verify_mode CERT_REQUIRED, check_hostname
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_verify_locations(cafile=str(ca_file))
    return ctx


def _error_message(resp: httpx.Response) -> str:
    try:
        body = resp.json()
    except ValueError:
        body = None
    if isinstance(body, dict):
        msg = body.get("message") or body.get("error") or body.get("code")
        if msg:
            return str(msg)[:500]
    return (resp.text or resp.reason_phrase or "")[:300]


class UniFiClient:
    def __init__(self, base_url: str = DEFAULT_BASE_URL, api_key: str = "",
                 ca_file: str | Path = DEFAULT_CA_FILE, tls_name: str = TLS_NAME,
                 site_id: str = "", timeout: float = 15.0,
                 transport: httpx.BaseTransport | None = None):
        self.base_url = base_url.rstrip("/")
        self._key = api_key
        self._ca_file = ca_file
        self._tls_name = tls_name
        self._site_id = site_id
        self._site_lock = threading.Lock()
        self._transport = transport
        self._timeout = timeout
        self._client: httpx.Client | None = None

    @property
    def configured(self) -> bool:
        return bool(self._key)

    def _http(self) -> httpx.Client:
        if not self.configured:
            raise NotConfigured(NOT_CONFIGURED)
        if self._client is None:
            kwargs: dict[str, Any] = {
                "base_url": self.base_url,
                "timeout": self._timeout,
                "headers": {"X-API-KEY": self._key, "Accept": "application/json"},
                "follow_redirects": False,
            }
            if self._transport is not None:
                kwargs["transport"] = self._transport
            else:
                kwargs["verify"] = pinned_context(self._ca_file)
            self._client = httpx.Client(**kwargs)
        return self._client

    def close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None

    def request(self, method: str, path: str, *, params: dict | None = None, json: Any = None,
                allow_404: bool = False) -> Any:
        client = self._http()
        try:
            resp = client.request(method, path, params=params, json=json,
                                  extensions={"sni_hostname": self._tls_name})
        except ssl.SSLError as e:
            raise UniFiError("TLS to the gateway failed", detail=str(e)) from e
        except httpx.TransportError as e:
            cause = e.__cause__ or e.__context__
            if isinstance(cause, ssl.SSLError) or "CERTIFICATE" in str(e).upper():
                raise UniFiError("TLS to the gateway failed (pinned certificate)",
                                 detail=str(e)) from e
            raise UniFiError("gateway unreachable", detail=repr(e)) from e
        if resp.status_code == 404 and allow_404:
            return None
        if resp.status_code >= 400:
            hint = " (the API key was refused)" if resp.status_code == 401 else ""
            raise UniFiError(
                f"UniFi API {method} {path}: HTTP {resp.status_code}{hint}: "
                f"{_error_message(resp)}",
                resp.status_code,
            )
        if not resp.content:
            return None
        try:
            return resp.json()
        except ValueError:
            return None

    def get(self, path: str, params: dict | None = None, allow_404: bool = False) -> Any:
        return self.request("GET", path, params=params, allow_404=allow_404)

    def page(self, path: str, offset: int = 0, limit: int = 25, flt: str | None = None) -> dict:
        params: dict[str, Any] = {"offset": max(0, offset),
                                  "limit": max(1, min(limit, PAGE_LIMIT))}
        if flt:
            params["filter"] = flt
        data = self.get(path, params)
        if isinstance(data, list):  # a few endpoints answer with a bare list
            return {"offset": 0, "limit": len(data), "count": len(data),
                    "totalCount": len(data), "data": data}
        return data or {"data": [], "count": 0, "totalCount": 0, "offset": offset,
                        "limit": limit}

    def list_all(self, path: str, flt: str | None = None, max_items: int = MAX_LIST
                 ) -> list[dict]:
        out: list[dict] = []
        offset = 0
        while len(out) < max_items:
            page = self.page(path, offset, PAGE_LIMIT, flt)
            rows = page.get("data") or []
            out.extend(rows)
            total = page.get("totalCount")
            offset += len(rows)
            if not rows or (total is not None and offset >= total) or len(rows) < PAGE_LIMIT:
                break
        return out[:max_items]

    def site_id(self) -> str:
        if self._site_id:
            return self._site_id
        with self._site_lock:
            if not self._site_id:
                sites = self.list_all("/v1/sites")
                if not sites:
                    raise UniFiError("the gateway lists no sites")
                chosen = sites[0] if len(sites) == 1 else None
                for s in sites:
                    if str(s.get("internalReference", "")).lower() == "default":
                        chosen = chosen or s
                if chosen is None:
                    raise UniFiError("several sites and none is 'default'; set UNIFI_SITE_ID")
                self._site_id = chosen["id"]
        return self._site_id

    def site_path(self, suffix: str = "") -> str:
        return f"/v1/sites/{self.site_id()}{suffix}"
