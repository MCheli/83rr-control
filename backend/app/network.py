"""The page's Network and Cloudflare panels.

    GET /api/network     UniFi: version, device and client counts, access points with
                         their client counts, WANs, gateway load (no client names)
    GET /api/cloudflare  every zone's DNS records with proxied state and whether the
                         record is guarded
    GET /api/cloudflare/front-door
                         the last 24 hours at Cloudflare: requests, how many it blocked
                         or challenged and why, where requests come from (aggregates only:
                         no IPs, paths or user agents); {"available": false, "needs":
                         "Analytics Read"} until the token may read analytics

Read through the action service's small "summary" views, signed as the page itself
(user "control-page", which may read nothing else and change nothing). Cached a
minute (the front door five, since it runs several GraphQL queries). When the
service has no UniFi key or Cloudflare token the answer is
{"available": false}, which the page shows as "not connected".
"""

from __future__ import annotations

from collections.abc import Callable

import httpx
from fastapi import APIRouter

from . import signing
from .actions_api import ActionsClient
from .cache import SourceCache

PAGE_USER = "control-page"


class NotConnected(Exception):
    pass


class NetBoard:
    def __init__(self, actions: Callable[[], ActionsClient], ttl: float = 60.0,
                 front_door_ttl: float = 300.0):
        self.actions = actions
        self.cache = SourceCache(ttl)
        self.slow_cache = SourceCache(front_door_ttl)

    def _fetch(self, provider: str, view: str = "summary") -> dict:
        status, out = self.actions().call("GET", f"/v1/net/{provider}/read/{view}", PAGE_USER)
        detail = out.get("detail") if isinstance(out, dict) else str(out)[:200]
        if status == 503:
            raise NotConnected(detail or "not configured")
        if status != 200 or not isinstance(out, dict):
            raise RuntimeError(f"action service HTTP {status}: {detail}")
        return out

    def summary(self, provider: str, view: str = "summary") -> dict:
        cache = self.cache if view == "summary" else self.slow_cache
        try:
            res = cache.get(f"{provider}/{view}", lambda: self._fetch(provider, view))
        except (httpx.HTTPError, signing.SignatureError) as exc:  # pragma: no cover - cache catches
            return {"available": False, "error": type(exc).__name__}
        if not res.ok and not res.stale and res.error and res.error.startswith("NotConnected"):
            return {"available": False, "error": res.error.split(": ", 1)[-1]}
        return {**(res.data or {}), "source": res.meta()}


def network_router(board: NetBoard) -> APIRouter:
    router = APIRouter(prefix="/api")

    @router.get("/network")
    def network() -> dict:
        return board.summary("unifi")

    @router.get("/cloudflare")
    def cloudflare() -> dict:
        return board.summary("cloudflare")

    @router.get("/cloudflare/front-door")
    def cloudflare_front_door() -> dict:
        return board.summary("cloudflare", "front_door")

    return router
