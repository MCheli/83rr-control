"""The 3D map's agents layer (frontend utils/map3dAgents.ts): Claude Code sessions as drones.

    GET /api/agents3d   the Mac mini's sessions, reduced to what the drones draw

The Sessions section (sessions_api.py) needs sign-in because prompts, reports and logs are private.
The 3D map is public on the LAN and the ambient display's kiosk is not signed in, so this answer is
public but minimal: per session only its name, phase, where it runs, its repo's name and the map
namespace it works on, the model family, when it started and, when session-dispatch has them, its
activity counters (last activity, tool calls, recent tool names, total tokens, refused and failed
calls). Never workdir paths, prompts, reports, task ids, branches or logs; mask() runs over the
answer anyway.

It reads session-dispatch's /api/state (without view=1: a kiosk looking at drones shouldn't make
the Mac mini poll faster), cached ~5 s. Shown: the live sessions, plus finished, stopped and ended
ones whose last activity (or start) was within the last 15 minutes; at most 48, live first.
Permission-check sessions (perm-check-*) are left out. When session-dispatch is down the answer is
{"available": false, "agents": []} with 200, so the map just shows no drones.
"""

import re
import time
from collections.abc import Callable
from datetime import datetime
from typing import Any

import httpx
from fastapi import Request

from .cache import SourceCache
from .sessions_api import SessionsClient, mask

TTL_S = 5.0
RECENT_S = 15 * 60
CAP = 48
RECENT_TOOLS_MAX = 8

# A repo (the workdir's folder under ~/repos) -> the namespace it runs as on the map. Repos with no
# app of their own (83rr-poweredge, homelab-k8s, mac-mini-collector, ambient-display, dotfiles,
# ...) map to None and their drones hover over the host slab. Anything not here falls back to a
# namespace with the repo's exact name.
REPO_APP: dict[str, str | None] = {
    "cookbook": "cookbook",
    "tasks": "tasks",
    "knowledge": "knowledge",
    "tallied": "tallied",
    "personalwebsite": "personal-website",
    "personal-website": "personal-website",
    "83rr-control": "control-page",
    "session-dispatch": "session-dispatch",
    "imessage-mcp": "imessage-mcp",
    "daily-report": "daily-report",
    "energy-monitor": "energy-monitor",
    "house-transcriber": "house-transcriber",
    "server-site": "server-site",
    "heyclawy": "openclaw",
    "basic-memory": "basic-memory",
    "83rr-poweredge": None,
    "homelab-k8s": None,
    "mac-mini-collector": None,
    "ambient-display": None,
    "dotfiles": None,
}

PLACES = ("mac-mini", "k3s", "cloud", "local")
LOCAL_MODEL = re.compile(r"ollama|llama|qwen|mistral|gemma|deepseek|phi-?\d|lmstudio|gguf", re.I)
FAMILIES = ("opus", "sonnet", "haiku", "fable")

# The same rules as the frontend's utils/sessions.ts sessionPhase().
RUNNING = {"working", "running", "busy", "starting", "active", "spawning", "thinking"}
WAITING = {"blocked", "waiting", "needs_input", "needs-input", "paused"}
FINISHED = {"done", "idle", "finished", "completed", "reported", "success"}
LIVE = ("running", "waiting")


def phase(state: Any) -> str:
    st = str(state or "").lower()
    if st in RUNNING:
        return "running"
    if st in WAITING:
        return "waiting"
    if st in FINISHED:
        return "finished"
    if st == "stopped":
        return "stopped"
    if st == "gone":
        return "ended"
    return "other" if st else "unknown"


def repo_name(workdir: Any) -> str | None:
    """The repo's folder name: the part after /repos/ (so a worktree under it counts as its
    repo), else the last part of the path."""
    if not isinstance(workdir, str) or not workdir.strip():
        return None
    parts = [p for p in workdir.strip().rstrip("/").split("/") if p]
    if "repos" in parts[:-1]:
        return parts[parts.index("repos") + 1]
    if ".claude" in parts and parts.index(".claude") > 0:
        return parts[parts.index(".claude") - 1]
    return parts[-1] if parts else None


def app_for(repo: str | None, namespaces: set[str]) -> str | None:
    """The map namespace a repo works on: the table, then a clone with a suffix (83rr-control-ui),
    then a namespace with the repo's exact name; None for infrastructure repos and the unknown."""
    if not repo:
        return None
    key = repo.lower()
    if key in REPO_APP:
        return REPO_APP[key]
    parts = key.split("-")
    for n in range(len(parts) - 1, 0, -1):
        base = "-".join(parts[:n])
        if base in REPO_APP:
            return REPO_APP[base]
    return key if key in namespaces else None


def model_family(model: Any) -> str:
    m = str(model or "").lower()
    for fam in FAMILIES:
        if fam in m:
            return fam
    if LOCAL_MODEL.search(m):
        return "local"
    return "other"


def place_of(row: dict) -> str:
    """Where it runs: the row's `place`, else session-dispatch's `where` (k3s Jobs), else a local
    model (`backend: local` or the model's name) on the Mac mini, else the Mac mini."""
    p = str(row.get("place") or "").lower()
    if p in PLACES:
        return p
    w = str(row.get("where") or "").lower()
    if w in ("k3s", "cloud"):
        return w
    if is_local_backend(row):
        return "local"
    return "mac-mini"


def is_local_backend(row: dict) -> bool:
    return str(row.get("backend") or "").lower() == "local" or bool(
        LOCAL_MODEL.search(str(row.get("model") or ""))
    )


def _epoch(iso: Any) -> float | None:
    if not isinstance(iso, str) or not iso:
        return None
    try:
        return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _int(v: Any) -> int | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)) and v >= 0:
        return int(v)
    return None


def tokens_total(v: Any) -> int | None:
    """A number, or the sum of a {input, output, cache_read, ...} dict's numbers."""
    if isinstance(v, dict):
        nums = [_int(x) for x in v.values()]
        nums = [x for x in nums if x is not None]
        return sum(nums) if nums else None
    return _int(v)


def recent_tools(v: Any) -> list[str] | int | None:
    """The last few tool names (short strings only), or a count when the row carries one."""
    if isinstance(v, list):
        return [str(x)[:40] for x in v if isinstance(x, str)][-RECENT_TOOLS_MAX:]
    return _int(v)


def agent(row: dict, namespaces: set[str]) -> dict:
    repo = repo_name(row.get("workdir"))
    out: dict[str, Any] = {
        "name": str(row.get("name")),
        "phase": phase(row.get("state")),
        "place": place_of(row),
        "repo": repo,
        "app": app_for(repo, namespaces),
        "model": "local"
        if str(row.get("backend") or "").lower() == "local"
        else model_family(row.get("model")),
        "started_at": row.get("at") if isinstance(row.get("at"), str) else None,
    }
    if isinstance(row.get("last_at"), str):
        out["last_at"] = row["last_at"]
    for k in ("tool_calls", "denied", "errors"):
        n = _int(row.get(k))
        if n is not None:
            out[k] = n
    rt = recent_tools(row.get("recent_tools"))
    if rt is not None:
        out["recent_tools"] = rt
    tok = tokens_total(row.get("tokens"))
    if tok is not None:
        out["tokens"] = tok
    return out


def agents_from_state(state: Any, namespaces: set[str], now: float) -> list[dict]:
    """The rows the map draws, from session-dispatch's /api/state."""
    cache = (state or {}).get("cache") if isinstance(state, dict) else None
    result = ((cache or {}).get("bus_sessions") or {}).get("result")
    rows = (result or {}).get("session_bus") if isinstance(result, dict) else None
    out = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or not row.get("name"):
            continue
        if str(row["name"]).startswith("perm-check-"):
            continue
        a = agent(row, namespaces)
        when = _epoch(a.get("last_at")) or _epoch(a.get("started_at"))
        live = a["phase"] in LIVE
        if not live and (when is None or now - when > RECENT_S):
            continue
        out.append((live, when or 0.0, a))
    out.sort(key=lambda t: (not t[0], -t[1]))
    return [a for _, _, a in out[:CAP]]


class Agents3D:
    def __init__(
        self,
        client: Callable[[], SessionsClient],
        namespaces: Callable[[], set[str]] = set,
        ttl: float = TTL_S,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.client = client
        self.namespaces = namespaces
        self.clock = clock
        self.cache = SourceCache(ttl, clock=clock)

    def _fetch(self) -> Any:
        status, data = self.client().call("GET", "/api/state")
        if status != 200 or not isinstance(data, dict):
            raise RuntimeError(f"session-dispatch answered {status}")
        return data

    def agents3d(self) -> dict:
        res = self.cache.get("agents.state", self._fetch)
        if not res.ok:
            return {"available": False, "agents": []}
        try:
            ns = set(self.namespaces())
        except Exception:  # noqa: BLE001 - the namespace fallback is a nicety
            ns = set()
        return mask({"available": True, "agents": agents_from_state(res.data, ns, self.clock())})


def namespaces_from(dashboard: Any) -> Callable[[], set[str]]:
    """The namespaces on the map now (the map's cached pod list), for the exact-name fallback."""

    def get() -> set[str]:
        pods = dashboard._map_pods_raw().data or []
        return {(p.get("metadata") or {}).get("namespace") for p in pods} - {None}

    return get


def register(app, dashboard: Any = None) -> None:
    app.state.agents3d = Agents3D(
        lambda: app.state.sessions_client,
        namespaces_from(dashboard) if dashboard is not None else set,
    )

    @app.get("/api/agents3d")
    def agents3d(request: Request) -> Any:
        try:
            return request.app.state.agents3d.agents3d()
        except httpx.HTTPError:
            return {"available": False, "agents": []}
