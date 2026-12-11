"""The request id: taken from X-Request-ID or made here, written in every log line, returned on every answer.

It is also the last line of defence: an error nothing else handled is logged and answered as a 500 in the
engine's error shape, without its text.

`BodyLimit` refuses a request body over `MAX_BODY_BYTES` with 413 `too_large` (G-07, the review's F5): from its
`Content-Length` before a byte is read, or, sent without one, as its bytes arrive.
"""
from __future__ import annotations

import re
import uuid

import structlog
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from engine.errors import error_body

ALLOWED = re.compile(r"[A-Za-z0-9._-]{1,64}")
#: The largest body the engine reads. It holds every valid request: six pack texts of 256 kB and a form state of
#: 256 kB, each JSON-escaped at the worst (a one-byte character written as six), come to about 9.3 MiB.
MAX_BODY_BYTES = 10 * 2**20
TOO_LARGE = f"The request body is over {MAX_BODY_BYTES // 2**20} MiB"


def _replay(messages: list[Message], receive: Receive) -> Receive:
    """The messages already read, in order, then the client's own."""
    queue = list(messages)

    async def replayed() -> Message:
        return queue.pop(0) if queue else await receive()

    return replayed


class BodyLimit:
    def __init__(self, app: ASGIApp, max_bytes: int = MAX_BODY_BYTES):
        self.app, self.max_bytes = app, max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        length = dict(scope["headers"]).get(b"content-length")
        if length is not None:
            if length.isdigit() and int(length) > self.max_bytes:
                await self._refuse(scope, receive, send)
                return
            await self.app(scope, receive, send)
            return
        # No length given (chunked): read the body here, up to the limit, then hand it on as one message.
        # Counting inside the app's own reading does not work: FastAPI turns an error there into its own 400.
        body, more = b"", True
        while more:
            message = await receive()
            if message["type"] != "http.request":       # the client went away
                await self.app(scope, _replay([message], receive), send)
                return
            body += message.get("body", b"")
            more = message.get("more_body", False)
            if len(body) > self.max_bytes:
                await self._refuse(scope, receive, send)
                return
        await self.app(scope, _replay([{"type": "http.request", "body": body, "more_body": False}], receive), send)

    @staticmethod
    async def _refuse(scope: Scope, receive: Receive, send: Send) -> None:
        await JSONResponse(error_body("too_large", TOO_LARGE), status_code=413)(scope, receive, send)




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
