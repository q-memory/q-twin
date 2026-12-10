"""The service token. Every /v1 call carries `Authorization: Bearer <token>`.

Two tokens are accepted at once, the current one and the next, so the token can be changed without
downtime: set the next one on the engine, switch web to it, then make it the only token.
"""
from __future__ import annotations

import hmac

from fastapi import Request

from engine.errors import EngineError


def require_token(request: Request) -> None:
    settings = request.app.state.settings
    scheme, _, given = request.headers.get("Authorization", "").partition(" ")
    accepted = [token for token in (settings.token, settings.token_next) if token]
    ok = False
    for token in accepted:  # every token is compared, in constant time, whatever the earlier result
        ok |= hmac.compare_digest(given.encode(), token.encode())
    if scheme != "Bearer" or not ok:
        raise EngineError(401, "unauthorized", "Missing or wrong service token")
