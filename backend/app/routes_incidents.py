"""Alert incidents with triage (incidents.py).

    GET  /api/alerts/incidents?days=&status=&include_reviewed=&source=&limit=   no sign-in
    POST /api/alerts/incidents/{id}/triage  body {status, note}, session + X-CSRF-Token

The POST goes to the action service (signed with the signed-in email), which
stores the record and writes the audit row (Activity tab) in one transaction.
"""

import json

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from .auth import require_csrf, require_session
from .incidents import STATUSES, IncidentBoard, TriageError


def incidents_router(board: IncidentBoard, max_days: int) -> APIRouter:
    router = APIRouter(prefix="/api/alerts")

    @router.get("/incidents", response_model=None)
    def incidents(days: int = 7, status: str | None = None, include_reviewed: bool = True,
                  source: str | None = None, limit: int = 500):
        if not 1 <= days <= max_days:
            return JSONResponse({"detail": f"days must be between 1 and {max_days}"},
                                status_code=400)
        wanted = [s for s in (status or "").split(",") if s]
        if any(s not in STATUSES for s in wanted):
            return JSONResponse({"detail": f"status must be among {', '.join(STATUSES)}"},
                                status_code=400)
        out = board.listing(board.clock() - days * 86400, status=wanted or None,
                            include_reviewed=include_reviewed, source=source or None,
                            limit=max(1, min(limit, 2000)))
        return {**out, "days": days}

    @router.post("/incidents/{incident_id}/triage", response_model=None)
    async def triage(request: Request, incident_id: str):
        sess = require_session(request)
        require_csrf(request, sess)
        try:
            body = json.loads(await request.body() or b"{}")
            if not isinstance(body, dict):
                raise ValueError
        except ValueError:
            return JSONResponse({"status": "error", "detail": "body must be a JSON object"},
                                status_code=400)
        try:
            out = await run_in_threadpool(
                board.set, sess["e"], incident_id, str(body.get("status") or ""),
                body.get("note"), "web", max_days,
            )
        except TriageError as exc:
            extra = exc.body if isinstance(exc.body, dict) else {}
            return JSONResponse({**extra, "status": "error", "detail": exc.detail},
                                status_code=exc.http)
        return out

    return router
