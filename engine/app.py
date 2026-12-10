"""The engine service. Every route is under /v1 and needs the service token; no route is public.

Run: uvicorn engine.app:create_app --factory
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, FastAPI

import engine
from engine import errors
from engine.api import archive, examples, health, jobs, packs, projects, registry, runs, tenants, workers
from engine.auth import require_token
from engine.config import Settings, load_settings
from engine.db import make_engine
from engine.log import configure_logging, init_error_reports
from engine.middleware import RequestId


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load_settings()
    configure_logging()
    init_error_reports(settings)
    development = settings.env == "development"
    app = FastAPI(
        title="q-twin engine",
        version=engine.__version__,
        openapi_url="/openapi.json" if development else None,
        docs_url="/docs" if development else None,
        redoc_url="/redoc" if development else None,
    )
    app.state.settings = settings
    app.state.db = make_engine(settings.database_url)
    errors.install(app)
    app.add_middleware(RequestId)

    # The token check sits on the router itself, so a route cannot be added without it.
    v1 = APIRouter(prefix="/v1", dependencies=[Depends(require_token)])
    v1.include_router(health.router)
    v1.include_router(workers.router)
    v1.include_router(registry.router)
    v1.include_router(packs.router)
    v1.include_router(projects.router)
    v1.include_router(jobs.router)
    v1.include_router(runs.router)
    v1.include_router(examples.router)
    v1.include_router(tenants.router)
    v1.include_router(archive.router)
    app.include_router(v1)
    return app
