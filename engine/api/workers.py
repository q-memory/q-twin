"""GET /v1/workers: what each worker is doing, for the operator's status. It reads no tenant's data."""
from __future__ import annotations

from fastapi import APIRouter, Request
from sqlalchemy.exc import SQLAlchemyError

from engine.errors import EngineError
from engine.worker_status import listing

router = APIRouter()


@router.get("/workers")
def workers(request: Request) -> list[dict]:
    try:
        with request.app.state.db.connect() as connection:
            return listing(connection)
    except SQLAlchemyError as error:
        raise EngineError(503, "unavailable", "The database is not answering") from error
