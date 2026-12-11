"""The engine service. Every route is under /v1 and needs the service token; no route is public.

Run: uvicorn engine.app:create_app --factory
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.openapi.docs import get_redoc_html, get_swagger_ui_html
from fastapi.responses import HTMLResponse, RedirectResponse

import engine
from engine import errors
from engine.api import archive, examples, health, jobs, packs, projects, registry, runs, tenants, workers
from engine.auth import require_token
from engine.config import Settings, load_settings
from engine.db import make_engine
from engine.log import configure_logging, init_error_reports
from engine.middleware import BodyLimit, RequestId

#: The published contract. The development docs pages show it; the image does not hold it, so there they would fall
#: back to the schema FastAPI makes from the code (and production serves no docs at all).
CONTRACT = Path(__file__).resolve().parent.parent / "contract" / "openapi.yaml"


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load_settings()
    configure_logging()
    init_error_reports(settings)
    development = settings.env == "development"
    app = FastAPI(
        title="q-twin engine",
        version=engine.__version__,
        # The docs pages are added below, in development only, so that they show the published contract.
        openapi_url=None,
        docs_url=None,
        redoc_url=None,
    )
    app.state.settings = settings
    app.state.db = make_engine(settings.database_url)
    errors.install(app)
    app.add_middleware(BodyLimit)   # inside RequestId, so a 413 carries the request id too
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
    if development:
        _docs_pages(app)
    return app


def _docs_pages(app: FastAPI) -> None:
    """``/openapi.json``, ``/docs`` (Swagger UI) and ``/redoc``: the published contract, ``contract/openapi.yaml``.
    ``/`` sends the browser on to ``/docs``.

    ``app.openapi()`` is left as FastAPI makes it from the code, because the tests walk the routes with it.
    """

    @app.get("/openapi.json", include_in_schema=False)
    def contract(request: Request) -> dict[str, Any]:
        schema = yaml.safe_load(CONTRACT.read_text(encoding="utf-8")) if CONTRACT.is_file() else app.openapi()
        # "Try it out" calls the engine that serves the page, not the address the contract names for web.
        return {**schema, "servers": [{"url": str(request.base_url).rstrip("/")}]}

    @app.get("/docs", include_in_schema=False)
    def swagger() -> HTMLResponse:
        return get_swagger_ui_html(openapi_url="/openapi.json", title=f"{app.title} — API")

    @app.get("/redoc", include_in_schema=False)
    def redoc() -> HTMLResponse:
        return get_redoc_html(openapi_url="/openapi.json", title=f"{app.title} — API")

    @app.get("/", include_in_schema=False)
    def root() -> RedirectResponse:
        return RedirectResponse("/docs")
