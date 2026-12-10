"""One error shape for every answer that is not 2xx: {"error": {"code", "message", "details"}}.

Web shows the message of a 400 to the user, so messages are written in plain words. A database that does not
answer is a 503 `unavailable` on every call that reads it (B§3); any other error of the database is a fault, the
500 of `engine.middleware`.
"""
from __future__ import annotations

import structlog
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException

from engine.db import unanswered

CODES = {400: "bad_request", 401: "unauthorized", 404: "not_found", 405: "method_not_allowed",
         409: "conflict", 422: "pack_invalid", 503: "unavailable"}
MESSAGES = {404: "Not found", 405: "Method not allowed"}
NOT_ANSWERING = "The database is not answering"
# Where FastAPI found a value. Left out of the path web sees: "seeds", not "query.seeds".
PLACES = {"body", "query", "path", "header", "cookie"}


class EngineError(Exception):
    """Raise anywhere in a request to answer with this status and error body."""

    def __init__(self, status: int, code: str, message: str, details: list[dict] | None = None):
        super().__init__(message)
        self.status, self.code, self.message, self.details = status, code, message, details


def error_body(code: str, message: str, details: list[dict] | None = None) -> dict:
    error: dict = {"code": code, "message": message}
    if details:
        error["details"] = details
    return {"error": error}


def install(app: FastAPI) -> None:
    @app.exception_handler(EngineError)
    async def engine_error(request: Request, exc: EngineError) -> JSONResponse:
        return JSONResponse(error_body(exc.code, exc.message, exc.details), status_code=exc.status)

    @app.exception_handler(SQLAlchemyError)
    async def database_error(request: Request, exc: SQLAlchemyError) -> JSONResponse:
        if not unanswered(exc):
            raise exc                 # a query that failed: the middleware's 500
        structlog.get_logger().warning("database.unavailable", path=request.url.path, error=type(exc).__name__)
        return JSONResponse(error_body("unavailable", NOT_ANSWERING), status_code=503)

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException) -> JSONResponse:
        message = MESSAGES.get(exc.status_code) or str(exc.detail)
        return JSONResponse(error_body(CODES.get(exc.status_code, "error"), message), status_code=exc.status_code)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, exc: RequestValidationError) -> JSONResponse:
        details = [{"file": "request",
                    "path": ".".join(str(part) for part in problem["loc"] if part not in PLACES),
                    "message": problem["msg"]} for problem in exc.errors()]
        first = details[0]
        message = f"{first['path']}: {first['message']}" if first["path"] else first["message"]
        return JSONResponse(error_body("bad_request", message, details), status_code=400)
