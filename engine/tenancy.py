"""The tenant: web's workspace id, a UUID, or the reserved `_examples`.

The engine knows a tenant only as this string. Every call that touches workflow data takes one, and an
id that exists under another tenant answers 404.
"""
from __future__ import annotations

import re
from typing import Annotated

from fastapi import Depends, Path, Query
from pydantic import AfterValidator

from engine.errors import EngineError

EXAMPLES = "_examples"
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def valid_tenant(value: str) -> str:
    """The tenant as the engine stores it, or a 400. The value is safe as one path segment."""
    if value == EXAMPLES:
        return value
    lowered = value.lower()
    if _UUID.fullmatch(lowered):
        return lowered
    raise EngineError(400, "bad_request", "tenant must be a workspace id")


def _from_query(tenant: Annotated[str, Query()]) -> str:
    return valid_tenant(tenant)


def _from_path(tenant: Annotated[str, Path()]) -> str:
    return valid_tenant(tenant)


def writable(tenant: str) -> str:
    """The tenant, or a 400 when it is `_examples`, which no call can write (B§3.6). Call it before any read, so
    the answer is the same whatever `_examples` holds."""
    if tenant == EXAMPLES:
        raise EngineError(400, "bad_request", "The example projects are read-only")
    return tenant


TenantQuery = Annotated[str, Depends(_from_query)]
TenantPath = Annotated[str, Depends(_from_path)]
# The tenant as a field of a JSON body: a model declares it first, so a bad tenant is the answer's first word.
TenantField = Annotated[str, AfterValidator(valid_tenant)]
