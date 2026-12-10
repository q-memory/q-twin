"""One error shape for every answer that is not 2xx: {"error": {"code", "message", "details"}}.

Web shows the message of a 400 to the user, so messages are written in plain words.
"""
from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

CODES = {400: "bad_request", 401: "unauthorized", 404: "not_found", 405: "method_not_allowed",
         409: "conflict", 422: "pack_invalid", 503: "unavailable"}
MESSAGES = {404: "Not found", 405: "Method not allowed"}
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
