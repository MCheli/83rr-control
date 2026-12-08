"""83rr control: read-only status page for the R630 homelab (k3s + Argo CD).

The API never writes anything: every source is read with get/list or a plain
HTTP GET, cached ~20 s, and reported as unavailable when it fails.
"""

import logging

from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .config import settings
from .dashboard import Dashboard

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")


def create_app(dashboard: Dashboard | None = None) -> FastAPI:
    app = FastAPI(title="83rr control", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.dashboard = dashboard or Dashboard(settings)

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

    @app.get("/api/{rest:path}", include_in_schema=False)
    def api_not_found(rest: str) -> JSONResponse:
        return JSONResponse({"detail": "not found"}, status_code=404)

    static = settings.static_dir
    if static.is_dir():
        app.mount("/_nuxt", StaticFiles(directory=static / "_nuxt", check_dir=False), name="nuxt")

        @app.get("/{rest:path}", include_in_schema=False)
        def spa(rest: str) -> FileResponse:
            candidate = (static / rest).resolve()
            if rest and candidate.is_file() and static.resolve() in candidate.parents:
                return FileResponse(candidate)
            return FileResponse(static / "index.html")

    return app


app = create_app()
