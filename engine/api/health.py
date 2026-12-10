"""GET /v1/health: the engine's state, for web's operator status."""
from __future__ import annotations

from fastapi import APIRouter, Request
from sqlalchemy.exc import SQLAlchemyError

import engine
from engine.errors import EngineError
from engine.queue import queue_length
from engine.worker_status import alive_count
from qmemory_sim import calibration

router = APIRouter()
API_VERSION = "1"


@router.get("/health")
def health(request: Request) -> dict:
    settings = request.app.state.settings
    # Counting is the database check: a database that does not answer, or has no engine tables, is a 503.
    try:
        with request.app.state.db.connect() as connection:
            workers_alive = alive_count(connection, settings.worker_lost_s)
            waiting = queue_length(connection)
    except SQLAlchemyError as error:
        raise EngineError(503, "unavailable", "The database is not answering") from error
    return {
        "api_version": API_VERSION,
        "engine_version": engine.__version__,
        "git_commit": settings.git_commit,
        "db": "ok",
        "workers_alive": workers_alive,  # workers heard from within QTWIN_WORKER_LOST_S
        "queue_length": waiting,         # jobs waiting to be claimed, over every tenant
        "calibration_methods": calibration.available_methods(),  # built in or installed as a plug-in
    }
