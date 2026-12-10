"""GET /v1/health: the engine's state, for web's operator status."""
from __future__ import annotations

from fastapi import APIRouter, Request

import engine
from engine.db import ping
from engine.errors import EngineError
from qmemory_sim import calibration

router = APIRouter()
API_VERSION = "1"


@router.get("/health")
def health(request: Request) -> dict:
    if not ping(request.app.state.db):
        raise EngineError(503, "unavailable", "The database is not answering")
    return {
        "api_version": API_VERSION,
        "engine_version": engine.__version__,
        "git_commit": request.app.state.settings.git_commit,
        "db": "ok",
        "workers_alive": 0,   # counted from the worker table when the worker exists
        "queue_length": 0,    # counted from the job table when the queue exists
        "calibration_methods": calibration.available_methods(),  # built in or installed as a plug-in
    }
