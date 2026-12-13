"""How session-dispatch's state reads: the Sessions banners and the Permission checks.

One place for these rules, used by the page (sessions_api adds `areas` and `problems` to
/api/sessions, and the frontend only draws them) and by the MCP connector (control_issues,
control_permission_checks), so the two can't disagree. The input is session-dispatch's
GET /api/state (MCheli/session-dispatch app/status.py): `verdicts` per area and `canary`
(the permission check's runs and checks).
"""

from datetime import datetime
from typing import Any

# The Sessions section's health areas, in the order the page lists them.
AREAS: list[dict[str, str]] = [
    {"key": "dispatcher", "name": "Server reaches the Mac mini",
     "fix": "The server couldn't get an answer from the Mac mini over ssh. Check that the Mac "
            "mini is awake and on the network."},
    {"key": "gateway", "name": "Mac mini gateway",
     "fix": "The gateway is the Mac mini's gatekeeper. If it's older than this page, run "
            "bus-gateway's install.sh on the Mac mini."},
    {"key": "claude_cli", "name": "Claude Code on the Mac mini",
     "fix": "Claude Code didn't answer the health call or timed out recently. Sessions may fail "
            "to start until it does."},
    {"key": "claude_health", "name": "Mac mini self-check",
     "fix": "The Mac mini's own 15-minute check found a problem. The Mac mini page shows which "
            "check."},
    {"key": "permissions", "name": "Permission check",
     "fix": "A step that real sessions need was refused or failed. The Permission checks page "
            "shows which and why."},
]
# Where each area's details are on the page.
AREA_PAGES = {"dispatcher": "/sessions/mac-mini", "gateway": "/sessions/mac-mini",
              "claude_cli": "/sessions/mac-mini", "claude_health": "/sessions/mac-mini",
              "permissions": "/sessions/checks"}
HISTORY_RUNS = 14  # the page's history grid


def _verdict(state: dict | None, key: str) -> dict:
    v = ((state or {}).get("verdicts") or {}).get(key)
    if isinstance(v, dict) and v.get("level"):
        return {"level": str(v["level"]), "text": str(v.get("text") or "")}
    return {"level": "unknown", "text": "Not checked yet."}


def areas(state: dict | None) -> list[dict]:
    """Every area with its verdict (level ok, warn, fail or unknown, and text)."""
    return [{**a, **_verdict(state, a["key"]), "to": AREA_PAGES[a["key"]]} for a in AREAS]


def problems(state: dict | None) -> list[dict]:
    """The banners the Sessions page shows: "Broken" (fail) or "Needs a look" (warn)."""
    out = []
    for a in areas(state):
        if a["level"] in ("fail", "warn"):
            out.append({**a, "banner": "Broken" if a["level"] == "fail" else "Needs a look"})
    return out


# ---- permission checks ------------------------------------------------------


def _t(iso: Any) -> float:
    try:
        return datetime.fromisoformat(str(iso).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return 0.0


def runs(state: dict | None) -> list[dict]:
    """Runs newest first by start time (not trusting the API's order)."""
    rs = [r for r in (((state or {}).get("canary") or {}).get("runs") or []) if isinstance(r, dict)]
    return sorted(rs, key=lambda r: (_t(r.get("started_at")), r.get("id") or 0), reverse=True)


def check_outcome(c: dict | None) -> str:
    """passed, refused (by permissions), not run, failed; or not in this run."""
    if not c:
        return "not in this run"
    if c.get("ok"):
        return "passed"
    if c.get("allowed") is False:
        return "refused"
    if c.get("allowed") is None:
        return "not run"
    return "failed"


def run_outcome(r: dict) -> str:
    if r.get("state") == "running":
        return "running"
    if r.get("state") == "failed":
        return "failed"
    res = r.get("results") or []
    return "all passed" if all(x.get("ok") for x in res) else "some failed"


def permission_checks(state: dict | None) -> dict:
    """The Permission checks page: latest finished run, each check (with when it last passed and
    since when it has been failing) and the recent runs."""
    canary = (state or {}).get("canary") or {}
    all_runs = runs(state)
    finished = [r for r in all_runs if r.get("state") != "running"]
    latest = finished[0] if finished else None
    running = next((r for r in all_runs if r.get("state") == "running"), None)
    with_results = [r for r in finished if r.get("results")]
    how = {c.get("id"): c for c in canary.get("checks") or [] if isinstance(c, dict)}

    def at(r: dict) -> Any:
        return r.get("finished_at") or r.get("started_at")

    checks = []
    ids = list(how) or [c.get("id") for c in (latest or {}).get("results") or []]
    for cid in ids:
        in_latest = next((c for c in (latest or {}).get("results") or [] if c.get("id") == cid),
                         None)
        last_passed = next((r for r in with_results
                            if any(c.get("id") == cid and c.get("ok") for c in r["results"])),
                           None)
        # The oldest run of the current failing streak for this check.
        failing_since = None
        for r in with_results:
            c = next((x for x in r["results"] if x.get("id") == cid), None)
            if c is None or c.get("ok"):
                break
            failing_since = at(r)
        meta = how.get(cid) or {}
        ok = bool(in_latest and in_latest.get("ok"))
        checks.append({
            "id": cid,
            "what": meta.get("what") or (in_latest or {}).get("what"),
            "how": meta.get("how"),
            "outcome": check_outcome(in_latest),
            "ok": ok if in_latest else None,
            "allowed": (in_latest or {}).get("allowed"),
            "exit": (in_latest or {}).get("exit"),
            "result": (in_latest or {}).get("result"),
            "error": None if ok or not in_latest else (in_latest.get("result") or None),
            "last_run_at": at(latest) if latest and in_latest else None,
            "last_passed_at": at(last_passed) if last_passed else None,
            "failing_since": None if ok else failing_since,
        })
    checks.sort(key=lambda c: c["ok"] is not False)  # failing first, otherwise page order

    latest_out = None
    if latest:
        res = latest.get("results") or []
        latest_out = {
            "id": latest.get("id"), "name": latest.get("name"), "trigger": latest.get("trigger"),
            "started_at": latest.get("started_at"), "finished_at": latest.get("finished_at"),
            "state": latest.get("state"), "summary": latest.get("summary"),
            "outcome": run_outcome(latest),
            "passed": sum(1 for c in res if c.get("ok")) if res else None,
            "total": len(res) if res else None,
        }
    return {
        "verdict": _verdict(state, "permissions"),
        "every_h": canary.get("every_h"),
        "running_now": ({"name": running.get("name"), "started_at": running.get("started_at")}
                        if running else None),
        "latest": latest_out,
        "checks": checks,
        "failing": [c["id"] for c in checks if c["ok"] is False],
        "recent_runs": [{
            "id": r.get("id"), "name": r.get("name"), "trigger": r.get("trigger"),
            "started_at": r.get("started_at"), "finished_at": r.get("finished_at"),
            "outcome": run_outcome(r), "summary": r.get("summary"),
        } for r in all_runs[:HISTORY_RUNS]],
    }


def failing_since(state: dict | None) -> str | None:
    """When the permission check started failing: the oldest finished run of the current streak
    of runs that didn't all pass (or None when the latest passed)."""
    since = None
    for r in runs(state):
        if r.get("state") == "running":
            continue
        if run_outcome(r) == "all passed":
            break
        since = r.get("finished_at") or r.get("started_at")
    return since
