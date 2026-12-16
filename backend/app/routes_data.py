"""Routes for the v2 read-only data endpoints (session cp2-data). All GET."""

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from .data import BadRequest, DataBoard


def data_router(board: DataBoard) -> APIRouter:
    router = APIRouter(prefix="/api")

    def bad(exc: BadRequest) -> JSONResponse:
        return JSONResponse({"detail": exc.public}, status_code=400)

    @router.get("/metrics/series", response_model=None)
    def metrics_series(
        metric: str, range_: str = Query("1h", alias="range"), app: str | None = None
    ):
        try:
            return board.metrics_series(metric, range_, app or None)
        except BadRequest as exc:
            return bad(exc)

    @router.get("/uptime")
    def uptime() -> dict:
        return board.uptime()

    @router.get("/certs")
    def certs() -> dict:
        return board.certs()

    @router.get("/backups")
    def backups() -> dict:
        return board.backups()

    @router.get("/security")
    def security() -> dict:
        return board.security()

    @router.get("/logs/summary")
    def logs_summary() -> dict:
        return board.logs_summary()

    @router.get("/logs/spikes")
    def logs_spikes() -> dict:
        return board.log_spikes()

    def history(kind: str, days: int):
        try:
            return board.history(kind, days)
        except BadRequest as exc:
            return bad(exc)

    @router.get("/history/alerts", response_model=None)
    def history_alerts(days: int = 7):
        return history("alerts", days)

    @router.get("/history/deploys", response_model=None)
    def history_deploys(days: int = 7):
        return history("deploys", days)

    @router.get("/history/restarts", response_model=None)
    def history_restarts(days: int = 7):
        return history("restarts", days)

    return router
