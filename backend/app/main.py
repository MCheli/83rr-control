"""83rr control: status page for the R630 homelab (k3s + Argo CD).

The read API never writes anything: every source is read with get/list or a
plain HTTP GET, cached ~20 s, and reported as unavailable when it fails.
Actions (UI and the MCP connector, mcp_server.py) are signed and forwarded to
the action service, the only component with write rights.
"""

import logging
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from .agents3d import register as register_agents3d
from .alert_dispatch import AlertDispatch
from .auth import register as register_auth
from .config import settings
from .dashboard import Dashboard
from .data import DataBoard
from .incidents import IncidentBoard
from .issues import IssueBoard
from .lock import register as register_lock
from .mcp_server import mount as mount_mcp
from .network import NetBoard, network_router
from .routes_data import data_router
from .routes_incidents import incidents_router
from .scene3d import Scene3D
from .sessions_api import register as register_sessions

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")

# Files a Home Screen web app must re-check on every launch (it keeps its own cache), so a new
# release shows up without reinstalling; icons cache normally.
REVALIDATE = {".html": "text/html", ".webmanifest": "application/manifest+json"}
# /_nuxt holds content-hashed build files (a new build gets new names), except builds/: Nuxt's app
# manifest, whose latest.json names the live build (plugins/update-check.client.ts polls it).
IMMUTABLE = "public, max-age=31536000, immutable"


class NuxtAssets(StaticFiles):
    async def get_response(self, path: str, scope) -> Response:
        response = await super().get_response(path, scope)
        if response.status_code in (200, 304):
            builds = path.replace("\\", "/").startswith("builds/")
            response.headers["Cache-Control"] = "no-cache" if builds else IMMUTABLE
        return response


def create_app(dashboard: Dashboard | None = None, data: DataBoard | None = None,
               mcp: bool = True, static_dir: Path | None = None) -> FastAPI:
    app = FastAPI(title="83rr control", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.dashboard = dashboard or Dashboard(settings)
    # v2 data endpoints (cp2-data); the history collector runs only in the real app.
    app.state.data = data or DataBoard(app.state.dashboard, start_collector=dashboard is None)
    app.include_router(data_router(app.state.data))

    def board() -> Dashboard:
        return app.state.dashboard

    @app.get("/healthz")
    def healthz() -> dict:
        return {"status": "ok"}

    @app.get("/api/summary")
    def summary() -> dict:
        return board().summary()

    @app.get("/api/apps")
    def apps() -> dict:
        return board().apps()

    @app.get("/api/deploys")
    def deploys() -> dict:
        return board().deploys()

    @app.get("/api/workloads")
    def workloads() -> dict:
        return board().workloads()

    @app.get("/api/host")
    def host() -> dict:
        return board().host()

    @app.get("/api/alerts")
    def alerts() -> dict:
        return board().alerts()

    @app.get("/api/links")
    def links() -> dict:
        return board().links()

    @app.get("/api/map")
    def cluster_map() -> dict:
        return board().map()

    # The 3D map's host and network layers (scene3d.py).
    app.state.scene3d = Scene3D(app.state.dashboard, app.state.data.os)

    @app.get("/api/host3d")
    def host3d() -> dict:
        return app.state.scene3d.host3d()

    @app.get("/api/net3d")
    def net3d() -> dict:
        return app.state.scene3d.net3d()

    @app.get("/api/logs3d")
    def logs3d() -> dict:
        return app.state.scene3d.logs3d()

    # Google sign-in + the session-protected actions API (auth.py, actions_api.py).
    register_auth(app)

    # lock.ops.markcheli.com: the time-locked folders' page and its sign-in handoff (lock.py).
    register_lock(app)

    # The Sessions section: session-dispatch's status API, signed-in only (sessions_api.py).
    register_sessions(app)

    # The 3D map's agents layer: those sessions as drones, public and minimal (agents3d.py).
    register_agents3d(app, app.state.dashboard)

    # Alert incidents + triage (stored by the action service, so every change is audited).
    app.state.incidents = IncidentBoard(app.state.data, lambda: app.state.actions_client)
    app.include_router(incidents_router(app.state.incidents, app.state.data.settings.history_days))

    # Every problem the page shows (the status pill, the Sessions banners, the tabs' warnings),
    # computed once for the page and the MCP connector (issues.py). Public like /api/summary:
    # GET /api/issues returns only the pill's issues, never session data.
    app.state.issues = IssueBoard(app.state.dashboard, app.state.data, app.state.incidents,
                                  lambda: getattr(app.state, "sessions_client", None))

    @app.get("/api/issues")
    def issues() -> dict:
        return app.state.issues.health()

    # Alert dispatcher intake: ntfy live -> candidate incidents -> the action service, which
    # decides, caps and fires them to Claude (alert_dispatch.py; actions/app/dispatch.py).
    app.state.dispatch = AlertDispatch(app.state.data, lambda: app.state.actions_client)
    app.state.incidents.dispatch = app.state.dispatch.handled
    if dashboard is None:
        app.state.dispatch.start()

    @app.get("/api/alerts/dispatch")
    def alerts_dispatch() -> dict:
        return app.state.dispatch.status()

    # Network (UniFi) and Cloudflare panels, read through the action service (network.py).
    app.state.net = NetBoard(lambda: app.state.actions_client)
    app.include_router(network_router(app.state.net))

    # The MCP connector (control.markcheli.com/mcp); off until sign-in is configured.
    if mcp:
        mount_mcp(app, app.state.dashboard, app.state.data, app.state.auth_settings,
                  app.state.actions_client, incidents=app.state.incidents,
                  dispatch=app.state.dispatch, issues=app.state.issues)

    @app.get("/api/{rest:path}", include_in_schema=False)
    def api_not_found(rest: str) -> JSONResponse:
        return JSONResponse({"detail": "not found"}, status_code=404)

    static = static_dir or settings.static_dir
    if static.is_dir():
        app.mount("/_nuxt", NuxtAssets(directory=static / "_nuxt", check_dir=False), name="nuxt")

        @app.get("/{rest:path}", include_in_schema=False)
        def spa(rest: str) -> FileResponse:
            candidate = (static / rest).resolve()
            if rest and candidate.is_file() and static.resolve() in candidate.parents:
                if candidate.suffix not in REVALIDATE:
                    return FileResponse(candidate)
                return FileResponse(candidate, media_type=REVALIDATE[candidate.suffix],
                                    headers={"Cache-Control": "no-cache"})
            return FileResponse(static / "index.html", headers={"Cache-Control": "no-cache"})

    return app


app = create_app()
