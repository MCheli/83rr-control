"""The 3D map's agents layer (frontend utils/map3dAgents.ts): Claude Code sessions as drones.

    GET /api/agents3d   the Mac mini's sessions, reduced to what the drones draw

The Sessions section (sessions_api.py) needs sign-in because prompts, reports and logs are private.
The 3D map is public on the LAN and the ambient display's kiosk is not signed in, so this answer is
public but minimal: per session only its name, phase, where it runs, its repo's name and the map
namespace it works on, the model family, when it started, its activity numbers (last activity,
tool calls, tool calls a minute, total tokens, refused and failed calls) and `about`: one line
(at most ABOUT_MAX characters) saying what it is working on, which the tour's caption shows. `about`
is the first sentence of its task brief's Task section (about_from_detail below: boilerplate like
"Task:" dropped, anything that looks like a file path removed, cut on a word boundary); a session
with no brief has none. Never more of the prompt than that, never workdir paths, reports, task ids,
branches, tool names or logs; mask() runs over the answer anyway. The map hides `about` (and the
name) on screen in privacy mode, but the answer itself is public on the LAN like the rest.

It reads session-dispatch's /api/state (without view=1: a kiosk looking at drones shouldn't make
the Mac mini poll faster), cached ~5 s. The activity numbers come from a background worker
(Activity, below) that reads each live session's transcript summary. Shown: the live and blocked
sessions, plus the finished, resolved, stopped and ended ones whose last activity (or start) was
today (since local midnight, CONTROL_TZ, America/New_York by default): the map lands those on its
landing pad, which so empties at midnight. At most CAP rows: every live one first (newest first),
then the newest finished ones, at most LANDED_CAP of them. session-dispatch's /api/state only lists
the sessions it still keeps, so a finished session it has already dropped is simply not on the pad.
Permission-check sessions (perm-check-*) are left out.
When session-dispatch is down the answer is {"available": false, "agents": []} with 200, so the map
just shows no drones.
"""

import os
import re
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from fastapi import Request

from .cache import WAIT_S, SourceCache
from .sessions_api import DETAIL_TIMEOUT, SESSION_NAME, SessionsClient, mask

TTL_S = 5.0
# After a failed /api/state call, wait this long before calling session-dispatch again (#559).
RETRY_S = 30.0
CAP = 48
# Finished sessions on the landing pad at most (the newest; the map shows "+N" past its spots).
LANDED_CAP = 24
RECENT_TOOLS_MAX = 8
ABOUT_MAX = 140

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

# The same rules as the frontend's utils/sessions.ts sessionPhase(): a blocked session (its turn
# ended with "STATUS: blocked") needs attention until its Tasks follow-up is done (then: resolved).
RUNNING = {"working", "running", "busy", "starting", "active", "spawning", "thinking"}
WAITING = {"waiting", "needs_input", "needs-input", "paused"}
FINISHED = {"done", "idle", "finished", "completed", "reported", "success"}
# Always shown, however long ago they last did anything; the rest only when they finished today.
LIVE = ("running", "waiting", "blocked")
# Sessions the activity worker reads the transcript of: the running ones and unknown states.
ACTIVE = ("running", "waiting", "other")


def phase(state: Any, followup: Any = None) -> str:
    st = str(state or "").lower()
    if st in RUNNING:
        return "running"
    if st in WAITING:
        return "waiting"
    if st == "blocked":
        done = isinstance(followup, dict) and str(followup.get("status")) in ("done", "completed")
        return "resolved" if done else "blocked"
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


def agent(row: dict, namespaces: set[str], extra: dict | None = None) -> dict:
    """One drone's row. `extra`: the numbers the activity worker derived from the session's
    transcript; the same fields on the row itself win."""
    repo = repo_name(row.get("workdir"))
    out: dict[str, Any] = {
        "name": str(row.get("name")),
        "phase": phase(row.get("state"), row.get("followup")),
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
    for k, v in (extra or {}).items():
        out.setdefault(k, v)
    return out


def session_rows(state: Any) -> list[dict]:
    """bus_sessions' rows in session-dispatch's /api/state, without the permission checks."""
    cache = (state or {}).get("cache") if isinstance(state, dict) else None
    result = ((cache or {}).get("bus_sessions") or {}).get("result")
    rows = (result or {}).get("session_bus") if isinstance(result, dict) else None
    return [
        r
        for r in (rows if isinstance(rows, list) else [])
        if isinstance(r, dict) and r.get("name") and not str(r["name"]).startswith("perm-check-")
    ]


def local_tz() -> ZoneInfo:
    try:
        return ZoneInfo(os.environ.get("CONTROL_TZ") or "America/New_York")
    except Exception:  # noqa: BLE001 - a bad CONTROL_TZ falls back to Mark's
        return ZoneInfo("America/New_York")


def local_midnight(now: float, tz: ZoneInfo | None = None) -> float:
    """The epoch of the start of `now`'s local day (DST-safe: midnight is built in the zone)."""
    tz = tz or local_tz()
    d = datetime.fromtimestamp(now, tz)
    return d.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


def agents_from_state(
    state: Any,
    namespaces: set[str],
    now: float,
    extra: dict[str, dict] | None = None,
    tz: ZoneInfo | None = None,
) -> list[dict]:
    """The rows the map draws, from session-dispatch's /api/state (and the worker's numbers): the
    live ones, then the ones that finished today (the landing pad), each newest first."""
    since = local_midnight(now, tz)
    live: list[tuple[float, dict]] = []
    landed: list[tuple[float, dict]] = []
    for row in session_rows(state):
        a = agent(row, namespaces, (extra or {}).get(str(row["name"])))
        when = _epoch(a.get("last_at")) or _epoch(a.get("started_at"))
        if a["phase"] in LIVE:
            live.append((when or 0.0, a))
        elif when is not None and since <= when <= now + 60:
            landed.append((when, a))
    live.sort(key=lambda t: -t[0])
    landed.sort(key=lambda t: -t[0])
    out = [a for _, a in live[:CAP]]
    out += [a for _, a in landed[: min(LANDED_CAP, CAP - len(out))]]
    return out


# ---- about: one line on what the session is doing ------------------------------------------------
# session-dispatch's detail (bus_session_detail) has no title or summary today, so the line comes
# from the task brief: the "## Task" section of the session-bus brief when there is one, else the
# text without its headings and "- key: value" lines. A title/summary field, if one appears, wins.
_PATH = re.compile(r"(?<![\w:/.])(?:~|\.{1,2})?/(?:[\w.@+-]+/)*[\w.@+-]*")
_HEADING = re.compile(r"^\s*#{1,6}\s")
_META = re.compile(r"^\s*[-*]\s+[\w ]{1,40}:\s")
_PREFIX = re.compile(r"^(?:task|goal|prompt|request|todo|context|summary)\s*[:\-–—]\s*", re.I)
_SENTENCE = re.compile(r"^(.{12,}?[.!?])(?=\s|$)")


def _task_section(text: str) -> str:
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if re.match(r"^\s*#{1,6}\s*task\b", line, re.I):
            body = []
            for nxt in lines[i + 1 :]:
                if _HEADING.match(nxt):
                    break
                body.append(nxt)
            return "\n".join(body)
    return "\n".join(ln for ln in lines if not _HEADING.match(ln) and not _META.match(ln))


def about_line(text: Any) -> str | None:
    """One short line from a task's text: its first sentence (or line), no paths, at most
    ABOUT_MAX characters cut on a word boundary with an ellipsis, masked."""
    if not isinstance(text, str) or not text.strip():
        return None
    body = _task_section(text)
    para = next((p for p in re.split(r"\n\s*\n", body) if p.strip()), "")
    line = next((ln for ln in para.splitlines() if ln.strip()), "")
    # A paragraph wrapped over several lines reads as one; a list item stops at its line.
    if not re.match(r"^\s*([-*]|\d+[.)])\s", line):
        line = para
    line = _PATH.sub(" ", line)
    line = re.sub(r"[`*_]{1,3}", "", line)
    line = re.sub(r"^\s*(?:[-*>]|\d+[.)])\s*", "", line)
    line = " ".join(line.split())
    prev = None
    while prev != line:
        prev, line = line, _PREFIX.sub("", line).strip()
    m = _SENTENCE.match(line)
    if m:
        line = m.group(1)
    line = re.sub(r"\s+([,.;:!?)])", r"\1", line).strip(" ,;:-")
    if not line:
        return None
    if len(line) > ABOUT_MAX:
        cut = line[: ABOUT_MAX - 1]
        if " " in cut:
            cut = cut[: cut.rindex(" ")]
        line = cut.rstrip(" ,;:-(") + "…"
    line = line[0].upper() + line[1:]
    return mask(line)


def about_from_detail(detail: Any) -> str | None:
    """`about` from session-dispatch's GET /api/session/{name}: a title or summary if the detail
    has one, else the task brief's first sentence; None without either."""
    det = detail.get("detail") if isinstance(detail, dict) else None
    if not isinstance(det, dict):
        return None
    for k in ("title", "summary"):
        if isinstance(det.get(k), str) and det[k].strip():
            return about_line(det[k])
    brief = det.get("brief")
    text = brief.get("text") if isinstance(brief, dict) else brief
    return about_line(text)


# ---- activity: tool calls, tokens and last activity from each session's transcript ---------------
# session-dispatch's bus_sessions rows carry none of these, so a background worker reads them from
# its existing per-session detail call (GET /api/session/{name}, the one the Sessions page uses:
# three ssh calls to the Mac mini each), gently: only for live sessions, at most one fetch per
# session every EVERY_S, at most MAX_INFLIGHT at a time, BACKOFF_S after an error for that name. A
# request never waits for it: it serves whatever the worker has. Only numbers and a time are kept.
EVERY_S = 30.0
BACKOFF_S = 120.0
MAX_INFLIGHT = 2


def transcript_numbers(detail: Any) -> dict | None:
    """last_at, tool_calls (sum of tool_counts), tokens (input + output), denied, errors from one
    session's detail; None when it has no transcript summary."""
    det = detail.get("detail") if isinstance(detail, dict) else None
    tr = det.get("transcript") if isinstance(det, dict) else None
    if not isinstance(tr, dict):
        return None
    out: dict[str, Any] = {}
    if isinstance(tr.get("last_at"), str) and _epoch(tr["last_at"]) is not None:
        out["last_at"] = tr["last_at"]
    counts = tr.get("tool_counts")
    if isinstance(counts, dict):
        out["tool_calls"] = sum(n for n in (_int(v) for v in counts.values()) if n is not None)
    tok = tr.get("tokens")
    if isinstance(tok, dict):
        io = [_int(tok.get(k)) for k in ("input", "output")]
        if any(n is not None for n in io):
            out["tokens"] = sum(n or 0 for n in io)
    elif _int(tok) is not None:
        out["tokens"] = _int(tok)
    for k in ("denied", "errors"):
        n = _int(tr.get(k))
        if n is not None:
            out[k] = n
    return out


class Activity:
    """The derived numbers per session name, kept up to date by a small background pool."""

    def __init__(
        self,
        client: Callable[[], SessionsClient],
        clock: Callable[[], float] = time.time,
        submit: Callable[[Callable[[], None]], Any] | None = None,
        every: float = EVERY_S,
        backoff: float = BACKOFF_S,
        max_inflight: int = MAX_INFLIGHT,
    ) -> None:
        self.client = client
        self.clock = clock
        self.every = every
        self.backoff = backoff
        self.max_inflight = max_inflight
        self._pool: ThreadPoolExecutor | None = None
        self._submit = submit or self._pool_submit
        self._lock = threading.Lock()
        self.numbers: dict[str, dict] = {}
        self._prev: dict[str, tuple[float, int]] = {}
        self._next: dict[str, float] = {}
        self._inflight: set[str] = set()
        self._once_done: set[str] = set()

    def _pool_submit(self, fn: Callable[[], None]) -> Any:
        if self._pool is None:
            self._pool = ThreadPoolExecutor(self.max_inflight, thread_name_prefix="agents3d")
        return self._pool.submit(fn)

    def snapshot(self) -> dict[str, dict]:
        with self._lock:
            return {k: dict(v) for k, v in self.numbers.items()}

    def schedule(self, active: list[str], known: set[str], once: list[str] = ()) -> None:
        """Start the fetches that are due, without waiting for them. `active`: the live sessions to
        read, most wanted first; `known`: every session in the list now (the rest are forgotten);
        `once`: sessions to read a single time (blocked ones: idle, but the tour visits them and
        wants their `about`), after the active ones."""
        now = self.clock()
        due: list[str] = []
        with self._lock:
            for d in (self.numbers, self._prev, self._next):
                for name in [n for n in d if n not in known]:
                    del d[name]
            self._once_done &= known
            wanted = [(n, False) for n in active] + [(n, True) for n in once]
            for name, single in wanted:
                if len(self._inflight) + len(due) >= self.max_inflight:
                    break
                if not SESSION_NAME.match(name) or name in self._inflight or name in due:
                    continue
                if single and (name in self._once_done or name in self.numbers):
                    continue
                if self._next.get(name, 0.0) > now:
                    continue
                due.append(name)
            self._inflight.update(due)
        for name in due:
            try:
                self._submit(lambda name=name: self._fetch(name))
            except Exception:  # noqa: BLE001 - a pool that won't take work just means no numbers
                with self._lock:
                    self._inflight.discard(name)

    def _fetch(self, name: str) -> None:
        ok = False
        nums = None
        try:
            status, data = self.client().call("GET", f"/api/session/{name}", timeout=DETAIL_TIMEOUT)
            if status == 200:
                ok = True
                nums = transcript_numbers(data) or {}
                about = about_from_detail(data)
                if about:
                    nums["about"] = about
        except Exception:  # noqa: BLE001 - an unreachable Mac mini is an error like any other
            ok = False
        now = self.clock()
        with self._lock:
            self._inflight.discard(name)
            self._next[name] = now + (self.every if ok else self.backoff)
            if ok:
                self._once_done.add(name)
            if not nums:
                return
            calls = nums.get("tool_calls")
            if calls is not None:
                prev = self._prev.get(name)
                if prev and now > prev[0]:
                    # Tool calls a minute since the last fetch: how busy it is now.
                    nums["recent_tools"] = int(
                        round(max(0, calls - prev[1]) * 60.0 / (now - prev[0]))
                    )
                self._prev[name] = (now, calls)
            self.numbers[name] = nums


class Agents3D:
    def __init__(
        self,
        client: Callable[[], SessionsClient],
        namespaces: Callable[[], set[str]] = set,
        ttl: float = TTL_S,
        clock: Callable[[], float] = time.time,
        activity: Activity | None = None,
    ) -> None:
        self.client = client
        self.namespaces = namespaces
        self.clock = clock
        self.cache = SourceCache(ttl, clock=clock, retry_after=RETRY_S, wait=WAIT_S)
        self.activity = activity or Activity(client, clock=clock)

    def _fetch(self) -> Any:
        status, data = self.client().call("GET", "/api/state")
        if status != 200 or not isinstance(data, dict):
            raise RuntimeError(f"session-dispatch answered {status}")
        return data

    def agents3d(self) -> dict:
        res = self.cache.get("agents.state", self._fetch)
        if res.data is None:
            return {"available": False, "agents": []}
        # Slow or down: the last good drones, said to be stale (with when they were read).
        stale = {"stale": False} if res.ok else {
            "stale": True,
            "as_of": datetime.fromtimestamp(res.data_at or 0, ZoneInfo("UTC")).isoformat(
                timespec="seconds"),
        }
        try:
            ns = set(self.namespaces())
        except Exception:  # noqa: BLE001 - the namespace fallback is a nicety
            ns = set()
        rows = session_rows(res.data)
        # Newest first, so with many live sessions the latest get their numbers first.
        rows.sort(key=lambda r: -(_epoch(r.get("at")) or 0.0))
        active = [
            str(r["name"]) for r in rows if phase(r.get("state"), r.get("followup")) in ACTIVE
        ]
        blocked = [
            str(r["name"]) for r in rows if phase(r.get("state"), r.get("followup")) == "blocked"
        ]
        self.activity.schedule(active, {str(r["name"]) for r in rows}, blocked)
        extra = self.activity.snapshot()
        agents = agents_from_state(res.data, ns, self.clock(), extra)
        return mask({"available": True, **stale, "agents": agents})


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
