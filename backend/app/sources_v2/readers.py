"""Raw readers for the v2 sources. Each raises on failure.

- Uptime Kuma: the public status page JSON (`/api/status-page/<slug>` and
  `/api/status-page/heartbeat/<slug>`) and the 30-day uptime badge. Both are
  what the public status page already shows: no login, no API key.
- Certificates: a TLS handshake with SNI to the edge nginx, notAfter read
  from the certificate it presents. Never from Kubernetes Secrets.
- OpenSearch: `_search` with size 0 / small aggregations only.
- Dependency-Track: `GET /api/v1/project` with a VIEW_PORTFOLIO key.
"""

import os
import re
import socket
import ssl
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from typing import Any

import httpx

from .settings import DataSettings

BADGE_PERCENT_RE = re.compile(r"(\d+(?:\.\d+)?)%")


class KumaSource:
    def __init__(self, settings: DataSettings, client: httpx.Client) -> None:
        self.url = settings.kuma_url.rstrip("/")
        self.slug = settings.kuma_slug
        self.client = client

    def _get(self, path: str) -> httpx.Response:
        resp = self.client.get(f"{self.url}{path}")
        resp.raise_for_status()
        return resp

    def status_page(self) -> dict:
        """Monitor ids, names and groups on the status page."""
        return self._get(f"/api/status-page/{self.slug}").json()

    def heartbeats(self) -> dict:
        """{heartbeatList: {id: [beats]}, uptimeList: {"<id>_24": ratio}}."""
        return self._get(f"/api/status-page/heartbeat/{self.slug}").json()

    def uptime_30d(self, monitor_ids: list[int]) -> dict[int, float | None]:
        """30-day uptime per monitor (percent), parsed from Kuma's badge SVG."""

        def one(mid: int) -> tuple[int, float | None]:
            try:
                text = self._get(f"/api/badge/{mid}/uptime/720").text
            except httpx.HTTPError:
                return mid, None
            m = BADGE_PERCENT_RE.search(text)
            return mid, float(m.group(1)) if m else None

        with ThreadPoolExecutor(max_workers=8) as pool:
            return dict(pool.map(one, monitor_ids))


def _decode_der(der: bytes) -> dict:
    """The stdlib's certificate decoder wants a PEM file; /tmp is writable."""
    pem = ssl.DER_cert_to_PEM_cert(der)
    fd, path = tempfile.mkstemp(suffix=".pem")
    try:
        with os.fdopen(fd, "w") as fh:
            fh.write(pem)
        # CPython's own decoder (private, stable since 3.x); saves a dependency.
        return ssl._ssl._test_decode_cert(path)
    finally:
        os.unlink(path)


def _name(rdns: Any) -> str | None:
    """issuer/subject tuples -> 'CN=..., O=...' (CN and O only)."""
    parts = {}
    for rdn in rdns or ():
        for key, value in rdn:
            parts[key] = value
    out = [f"{k}={parts[k]}" for k in ("commonName", "organizationName") if k in parts]
    return ", ".join(out).replace("commonName", "CN").replace("organizationName", "O") or None


class CertSource:
    def __init__(self, settings: DataSettings, timeout: float) -> None:
        self.connect_host = settings.cert_connect_host
        self.port = settings.cert_port
        self.hosts = list(settings.cert_hosts)
        self.timeout = timeout

    def probe(self, host: str) -> dict:
        ctx = ssl.create_default_context()
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        # We only read the certificate; trust is reported separately (the
        # public names carry a Cloudflare Origin certificate, which only
        # Cloudflare trusts).
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        with socket.create_connection((self.connect_host, self.port), timeout=self.timeout) as raw:
            with ctx.wrap_socket(raw, server_hostname=host) as tls:
                der = tls.getpeercert(binary_form=True)
        if not der:
            raise RuntimeError("no certificate presented")
        cert = _decode_der(der)
        not_after = datetime.strptime(cert["notAfter"], "%b %d %H:%M:%S %Y %Z").replace(tzinfo=UTC)
        sans = [v for k, v in cert.get("subjectAltName", ()) if k == "DNS"]
        return {
            "host": host,
            "issuer": _name(cert.get("issuer")),
            "subject": _name(cert.get("subject")),
            "not_after": not_after,
            "names": sans,
            "covers_host": any(_matches(host, san) for san in sans),
        }

    def all(self) -> list[dict]:
        def one(host: str) -> dict:
            try:
                return self.probe(host)
            except Exception as exc:  # noqa: BLE001 - one bad host is a row, not a failure
                return {"host": host, "error": f"{type(exc).__name__}: {exc}"[:200]}

        with ThreadPoolExecutor(max_workers=8) as pool:
            rows = list(pool.map(one, self.hosts))
        if rows and all("error" in r for r in rows):
            raise RuntimeError(f"no TLS handshake succeeded ({rows[0]['error']})")
        return rows


def _matches(host: str, pattern: str) -> bool:
    if pattern.startswith("*."):
        head, _, rest = host.partition(".")
        return bool(head) and rest == pattern[2:]
    return host == pattern


class OpenSearchSource:
    """Read-only: every request is a `_search` (the cluster has no auth)."""

    def __init__(self, settings: DataSettings, client: httpx.Client) -> None:
        self.url = settings.opensearch_url.rstrip("/")
        self.index = settings.opensearch_index
        self.client = client

    def search(self, body: dict, index: str | None = None) -> dict:
        resp = self.client.post(
            f"{self.url}/{index or self.index}/_search",
            params={"ignore_unavailable": "true", "allow_no_indices": "true"},
            json=body,
        )
        resp.raise_for_status()
        out = resp.json()
        if out.get("error"):
            raise RuntimeError(str(out["error"])[:200])
        # A shard that fails answers 200 with partial (or no) aggregations:
        # report it instead of showing zeros.
        shards = out.get("_shards") or {}
        if shards.get("failed"):
            reason = ((shards.get("failures") or [{}])[0].get("reason") or {}).get("reason", "")
            raise RuntimeError(f"{shards['failed']} shard(s) failed: {reason}"[:300])
        return out


class DeptrackSource:
    def __init__(self, settings: DataSettings, client: httpx.Client) -> None:
        self.url = settings.deptrack_url.rstrip("/")
        self.key = settings.deptrack_api_key
        self.client = client

    @property
    def configured(self) -> bool:
        return bool(self.key)

    def projects(self) -> list[dict]:
        if not self.key:
            raise RuntimeError("not connected: no Dependency-Track API key configured")
        out: list[dict] = []
        page = 1
        while True:
            resp = self.client.get(
                f"{self.url}/api/v1/project",
                params={"excludeInactive": "true", "pageSize": "100", "pageNumber": str(page)},
                headers={"X-Api-Key": self.key},
            )
            if resp.status_code in (401, 403):
                raise RuntimeError(
                    f"Dependency-Track refused the API key (HTTP {resp.status_code})"
                )
            resp.raise_for_status()
            batch = resp.json()
            out.extend(batch)
            total = int(resp.headers.get("X-Total-Count", len(out)))
            if not batch or len(out) >= total or page >= 20:
                return out
            page += 1
