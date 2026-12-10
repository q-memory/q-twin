"""GET /v1/registry: the studies, adapters, pack keys and calibration methods, for web's builder (K-03).

It names no tenant and reads no database: the answer is the key registry of `studies/registry.py` and the
adapters and calibration methods installed in this engine. Web keeps it for 60 seconds.
"""
from __future__ import annotations

from fastapi import APIRouter

from studies import registry

router = APIRouter()


@router.get("/registry")
def get_registry() -> dict:
    return registry.answer()
