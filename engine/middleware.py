"""The request id: taken from X-Request-ID or made here, written in every log line, returned on every answer.

It is also the last line of defence: an error nothing else handled is logged and answered as a 500 in the
engine's error shape, without its text.
"""
from __future__ import annotations

import re
import uuid

import structlog
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from engine.errors import error_body

ALLOWED = re.compile(r"[A-Za-z0-9._-]{1,64}")


class RequestId:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        sent = dict(scope["headers"]).get(b"x-request-id", b"").decode("latin-1")
        request_id = sent if ALLOWED.fullmatch(sent) else uuid.uuid4().hex
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(request_id=request_id)
        started = False

        async def send_with_id(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                message["headers"] = [*message.get("headers", []), (b"x-request-id", request_id.encode("latin-1"))]
            await send(message)

        try:
            await self.app(scope, receive, send_with_id)
        except Exception:
            structlog.get_logger().exception("request.failed", path=scope["path"])
            if started:
                raise
            await JSONResponse(error_body("internal", "Internal error"), status_code=500)(scope, receive, send_with_id)
