"""The problems the page shows, computed once (issues.py, session_checks.py), and the MCP tools
that return them (control_issues, control_permission_checks, control_summary's issues)."""

import json

import httpx
from conftest import make_dashboard
from fastapi.testclient import TestClient

from app import issues, session_checks
from app.main import create_app
from app.sessions_api import SessionsClient

GH = "ghp_" + "A" * 36


def _result(cid, ok=True, allowed=True, result="ok"):
    return {"id": cid, "what": cid, "allowed": allowed, "exit": 0 if ok else None,
            "result": result, "ok": ok}


# Shaped like session-dispatch's live state on 2026-12-13: the write check refused.
DISPATCH_STATE = {
    "at": "2026-12-13T15:30:00+00:00",
    "verdicts": {
        "dispatcher": {"level": "ok", "text": "Reaching the Mac mini over ssh."},
        "gateway": {"level": "ok", "text": "The gateway answers."},
        "claude_cli": {"level": "ok", "text": "bus_doctor passed."},
        "claude_health": {"level": "warn", "text": "1 check failed on the last run."},
        "permissions": {"level": "fail", "text": "Failed: write"},
    },
    "canary": {
        "running": False,
        "every_h": 6.0,
        "checks": [
            {"id": "server-ssh", "what": "ssh to the server", "how": "ssh 83rr-poweredge true"},
            {"id": "write", "what": "Write and Read a file in the session's worktree",
             "how": "Write tool: create perm-check.txt"},
        ],
        "runs": [
            # Deliberately not newest first: the rules sort by start time.
            {"id": 11, "name": "perm-check-11", "trigger": "schedule",
             "started_at": "2026-12-13T01:20:00+00:00", "finished_at": "2026-12-13T01:21:00+00:00",
             "state": "done", "summary": "All checks passed.",
             "results": [_result("server-ssh"), _result("write")]},
            {"id": 13, "name": "perm-check-13", "trigger": "schedule",
             "started_at": "2026-12-13T13:21:01+00:00", "finished_at": "2026-12-13T13:21:32+00:00",
             "state": "done", "summary": "Failed: write",
             "results": [_result("server-ssh"),
                         _result("write", ok=False, allowed=False,
                                 result=f"Write refused: bg isolation guard GH_TOKEN={GH}")]},
            {"id": 12, "name": "perm-check-12", "trigger": "manual",
             "started_at": "2026-12-13T07:20:57+00:00", "finished_at": "2026-12-13T07:21:59+00:00",
             "state": "done", "summary": "Failed: write",
             "results": [_result("server-ssh"),
                         _result("write", ok=False, allowed=True, result="exit 1")]},
        ],
    },
}


def dispatch_state_handler(request: httpx.Request) -> httpx.Response:
    if request.url.path == "/api/state":
        return httpx.Response(200, json=DISPATCH_STATE)
    return httpx.Response(404, json={"detail": "nope"})


# ---- session_checks ------------------------------------------------------------------


def test_session_problems_are_the_page_banners():
    probs = session_checks.problems(DISPATCH_STATE)
    assert [(p["key"], p["banner"], p["text"]) for p in probs] == [
        ("claude_health", "Needs a look", "1 check failed on the last run."),
        ("permissions", "Broken", "Failed: write"),
    ]
    assert probs[1]["name"] == "Permission check" and probs[1]["to"] == "/sessions/checks"
    assert "Permission checks page" in probs[1]["fix"]
    assert session_checks.areas({})[0]["level"] == "unknown"
    assert session_checks.problems(None) == []


def test_permission_checks_latest_run_and_streaks():
    pc = session_checks.permission_checks(DISPATCH_STATE)
    assert pc["verdict"] == {"level": "fail", "text": "Failed: write"}
    assert pc["latest"]["name"] == "perm-check-13"
    assert (pc["latest"]["passed"], pc["latest"]["total"]) == (1, 2)
    assert pc["latest"]["outcome"] == "some failed"
    assert pc["failing"] == ["write"]
    write = pc["checks"][0]
    assert write["id"] == "write" and write["outcome"] == "refused" and write["ok"] is False
    assert write["error"].startswith("Write refused")
    assert write["last_run_at"] == "2026-12-13T13:21:32+00:00"
    assert write["last_passed_at"] == "2026-12-13T01:21:00+00:00"
    assert write["failing_since"] == "2026-12-13T07:21:59+00:00"  # run 12 began the streak
    ssh = pc["checks"][1]
    assert ssh["outcome"] == "passed" and ssh["error"] is None and ssh["failing_since"] is None
    assert [r["id"] for r in pc["recent_runs"]] == [13, 12, 11]
    assert session_checks.failing_since(DISPATCH_STATE) == "2026-12-13T07:21:59+00:00"


def test_check_outcome_words_match_the_page():
    assert session_checks.check_outcome(None) == "not in this run"
    assert session_checks.check_outcome({"ok": True}) == "passed"
    assert session_checks.check_outcome({"ok": False, "allowed": False}) == "refused"
    assert session_checks.check_outcome({"ok": False, "allowed": None}) == "not run"
    assert session_checks.check_outcome({"ok": False, "allowed": True}) == "failed"
    assert session_checks.run_outcome({"state": "running"}) == "running"
    assert session_checks.run_outcome({"state": "failed"}) == "failed"


# ---- the status pill -----------------------------------------------------------------

SUMMARY = {
    "apps": {"available": True, "degraded": 2, "out_of_sync": 1, "progressing": 0},
    "pods": {"available": True, "restarting": 0, "not_ready": 1},
    "host": {"available": True, "disk_max_percent": 87.5, "disk_max_mount": "/storage",
             "memory_percent": 30, "cpu_percent": 95.2},
}
APPS = [{"name": "a", "health": "Degraded", "sync": "Synced"},
        {"name": "b", "health": "Missing", "sync": "OutOfSync"},
        {"name": "c", "health": "Healthy", "sync": "Synced"}]
PODS = [{"namespace": "x", "name": "x-1", "is_ready": False, "restarting": False,
         "phase": "Pending"}]


def test_health_issues_follow_the_pill_rules_bad_first():
    hot = {"attention": True, "recovered": False, "max_priority": 4, "last_epoch": 9_000,
           "first_epoch": 8_000, "title": "Backup failed"}
    cold = {**hot, "last_epoch": 1_000}
    host = {"host": {"ups": {"up": True, "on_battery": True}, "raid": [], "edac": {}}}
    out = issues.health_issues(SUMMARY, host, [hot, cold], 10_000, APPS, PODS)
    assert [(i["tone"], i["text"]) for i in out] == [
        ("bad", "2 apps degraded"),
        ("bad", "UPS on battery"),
        ("warn", "1 app out of sync"),
        ("warn", "1 pod not ready"),
        ("warn", "/storage is 88% full"),
        ("warn", "CPU at 95%"),
        ("warn", "1 high-priority alert in the last hour"),
    ]
    assert out[0]["to"] == "/apps?health=Degraded"
    assert out[0]["detail"] == "a (Degraded, Synced), b (Missing, OutOfSync)"
    assert out[3]["detail"] == "x/x-1"
    assert issues.verdict(out) == {"level": "bad", "headline": "2 apps degraded · +6 more"}
    assert issues.verdict([]) == {"level": "ok", "headline": "All systems healthy"}


def test_unavailable_argo_and_rounding():
    out = issues.health_issues({"apps": {"available": False}}, None, [], 0)
    assert out[0]["text"] == "Argo CD status unavailable" and out[0]["to"] is None
    assert issues.pct(84.5) == "85%" and issues.pct(90.0) == "90%"


def test_tab_warnings_use_the_tabs_thresholds():
    now = 1_000_000
    assert [i["tone"] for i in issues.cert_warnings({"certs": [
        {"host": "a", "days_left": 5}, {"host": "b", "days_left": 20},
        {"host": "c", "days_left": 40}, {"host": "d", "error": "handshake failed"}]}, now)] == [
        "bad", "warn", "bad"]
    tones = [i["tone"] for i in issues.backup_warnings({"backups": [
        {"name": "n", "result": "ok", "age_hours": 30}, {"name": "o", "result": "ok",
                                                          "age_hours": 50},
        {"name": "p", "result": "failed", "age_hours": 1}, {"name": "q", "result": "ok",
                                                             "age_hours": 3}]}, now)]
    assert tones == ["warn", "bad", "bad"]
    assert issues.uptime_warnings({"monitors": [{"id": 1, "name": "x", "status": "down"},
                                                {"id": 2, "name": "y", "status": "up"}]})[0][
        "text"] == "Uptime Kuma: x is down"
    sec = issues.security_warnings({"dependency_track": {"projects": [
        {"name": "grafana", "critical": 0, "high": 2}]}, "auth_failures": {"postgres_24h": 3}})
    assert [(i["key"], i["tone"]) for i in sec] == [("deptrack", "warn"), ("postgres_auth", "warn")]
    assert issues.source_warnings("Uptime", {"sources": {"kuma": {"available": False,
                                                                   "error": "timeout"}}})[0][
        "detail"] == "timeout"


# ---- the endpoints -------------------------------------------------------------------


def _app():
    app = create_app(make_dashboard(), mcp=False)
    app.state.sessions_client = SessionsClient(
        "http://dispatch.test", httpx.Client(transport=httpx.MockTransport(dispatch_state_handler)))
    return app


def test_api_issues_is_public_and_has_no_session_data():
    r = TestClient(_app()).get("/api/issues")
    assert r.status_code == 200
    d = r.json()
    assert {"level", "headline", "issues"} <= set(d)
    assert "Permission" not in r.text


def test_board_everything_has_the_session_banner_with_since_and_masks():
    board = _app().state.issues
    e = board.everything()
    perm = next(i for i in e["issues"] if i["key"] == "permissions")
    assert perm == {
        "area": "sessions", "key": "permissions", "severity": "bad",
        "title": "Broken: Permission check",
        "detail": "Failed: write A step that real sessions need was refused or failed. The "
                  "Permission checks page shows which and why.",
        "since": "2026-12-13T07:21:59+00:00",
        "link": "https://server.ops.markcheli.com/sessions/checks",
        "shown_on": "Sessions page banner",
    }
    assert e["count"] == len(e["issues"]) == e["bad"] + e["warn"]
    assert e["sessions_source"] == {"available": True, "stale": False, "error": None,
                                    "as_of": None}
    assert "sessions_source" not in {i["key"] for i in e["issues"]}
    assert "panel_warnings" in e and isinstance(e["panel_errors"], dict)
    assert GH not in json.dumps(board.session_state())
    c = board.counts()
    assert c["count"] == e["count"] and "Broken: Permission check" in c["titles"]


def test_board_without_session_dispatch_still_reports_health():
    app = create_app(make_dashboard(), mcp=False)

    def down(_request):
        raise httpx.ConnectError("no route")

    app.state.sessions_client = SessionsClient(
        "http://dispatch.test", httpx.Client(transport=httpx.MockTransport(down)))
    e = app.state.issues.everything(include_panels=False)
    assert e["sessions_source"]["available"] is False
    assert "ConnectError" in e["sessions_source"]["error"]
    # Missing session data is never shown as all clear: one warning says it can't be checked.
    assert [i for i in e["issues"] if i["area"] != "health"] == [{
        "area": "sessions", "key": "sessions_source", "severity": "warn",
        "title": "Session data unavailable",
        "detail": "session-dispatch unavailable: ConnectError. The session banners can't be "
                  "checked.",
        "since": None, "link": "https://server.ops.markcheli.com/sessions",
        "shown_on": "Sessions page"}]
    assert "panel_warnings" not in e
